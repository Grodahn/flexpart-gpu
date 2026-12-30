//! Declaration, memory plan, time loop and receipt of `standard-run`.

use crate::host_memory;
use anyhow::{ensure, Context, Result};
use flexpart_gpu::{
    config::{ReleaseConfig, SpeciesConfig},
    content_digest::sha256_hex,
    coords::GridDomain,
    gpu::{buffers::observe_submissions, GpuAdapterClass, GpuAdapterEvidence, GpuContext},
    io::{prepared_flex_extract::SurfaceFluxes, TimeBoundsBehavior},
    meteorology::HorizontalGrid,
    particles::Particle,
    physics::VelocityToGridScale,
    release::{ReleaseSpec, ReleaseTime},
    simulation::{
        cohort_plan::{
            CohortPlan, CohortPlanRequest, CohortRunFeatures, HostMemory, MemoryBudget,
            MeteorologyResidency, SafetyMargin,
        },
        weather::{PreparedDatasetSource, PreparedWeather, WeatherSource, WeatherStream},
        CanonicalMeteorologySlot, ForwardDepositionOperators, ForwardStepForcing,
        ForwardTimeLoopConfig, ForwardTimeLoopDriver, ForwardTimeLoopMode,
        ForwardXDisplacementScaling, ProvisionalOutput, TransportSettlingConfig,
    },
    validation::mass_ledger::{
        LedgerBalance, MassLedger, MassLedgerSchema, SpeciesRequest, MASS_LEDGER_RELATIVE_TOLERANCE,
    },
};
use serde::{Deserialize, Serialize};
use serde_json::{json, Map, Value};
use std::{
    cell::RefCell,
    fs,
    path::{Path, PathBuf},
    rc::Rc,
    sync::Arc,
};

pub(super) const WORKLOAD_SCHEMA: &str = "flexpart-gpu.standard-workload.v1";
const RECEIPT_SCHEMA: &str = "flexpart-gpu.standard-run.v1";
/// Sphere radius of the original grid conversion [m] (`par_mod.f90`, `r_earth`).
const EARTH_RADIUS_M: f32 = 6_371_000.0;
const VALUE_BYTES: u64 = 4;
/// Record of a particle on the device, on the host and in `particles.bin` [bytes].
const PARTICLE_BYTES: u64 = size_of::<Particle>() as u64;
/// Surface planes of a snapshot with fluxes, and its fields on model levels (T, U, V, q).
const SURFACE_PLANES: u64 = 10;
const MODEL_LEVEL_FIELDS: u64 = 4;
/// Prepared analyses that the host holds together: those of one bracket.
const HOST_ANALYSES: u64 = 2;

/// Parts of the turbulence of FLEXPART 11.2 that this run does not have or does in another way,
/// with their state and owners.
pub(super) const MISSING: [(&str, &str, &str); 9] = [
    (
        "turbulence_above_the_boundary_layer_and_mesoscale_part",
        "missing",
        "#642, #643",
    ),
    (
        "particle_above_the_boundary_layer_is_moved_into_it",
        "differs",
        "#642, #643",
    ),
    (
        "tropopause_height_as_input_of_the_transport",
        "missing",
        "#651",
    ),
    ("turbulent_velocity_at_the_release", "missing", "#650"),
    ("adaptive_turbulence_time_step", "missing", "#630"),
    (
        "horizontal_turbulent_displacement_along_the_mean_wind",
        "missing",
        "#757",
    ),
    (
        "normal_numbers_limited_to_three_standard_deviations",
        "missing",
        "#739",
    ),
    (
        "first_profile_uses_the_height_after_the_transport",
        "differs",
        "#642",
    ),
    (
        "corrector_in_every_step_and_displacement_with_the_previous_turbulent_velocity",
        "differs",
        "#630",
    ),
];

/// A complete declaration. Everything that can change a result is in `simulation`.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Workload {
    schema: String,
    id: String,
    simulation: Simulation,
    resources: Resources,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Simulation {
    dataset: Dataset,
    start_utc: String,
    end_utc: String,
    dt_seconds: i64,
    physics: Physics,
    particles: u32,
    /// Mass of the complete release [kg].
    mass_kg: f64,
    species: SpeciesFile,
    release: Release,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Dataset {
    id: String,
    dataset_sha256: String,
}

/// The one supported physics. Every choice is explicit, and every other value is refused.
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Physics {
    model: Model,
    x_displacement_scaling: XScaling,
    density_drift: DensityDrift,
    /// Vertical turbulence substeps of one step (#630).
    vertical_substeps: u32,
    philox_key: [u32; 2],
}

#[derive(Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
enum Model {
    /// Resolved wind and Gaussian turbulence in the boundary layer (`CBLFLAG=0`). No convection,
    /// settling, deposition or decay.
    GaussianPblTurbulence,
}

#[derive(Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
enum XScaling {
    /// Latitude of the particle at each stage (#286, #743).
    StageLocalLatitude,
}

/// Density term of the vertical drift (#625).
#[derive(Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
enum DensityDrift {
    /// Density and gradient at the start position of each particle in each step.
    SampledAtParticle,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct SpeciesFile {
    file: PathBuf,
    sha256: String,
}

/// Uniform box at the start of the run. The seed and the logical index give each position.
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Release {
    id: String,
    lon_deg: [f64; 2],
    lat_deg: [f64; 2],
    z_m_agl: [f64; 2],
    sampling_seed: u64,
}

/// Memory limits. No result depends on them.
#[derive(Deserialize, Serialize, Clone, Copy)]
#[serde(deny_unknown_fields)]
#[allow(clippy::struct_field_names)] // The unit belongs to each key of the workload.
struct Resources {
    host_budget_bytes: u64,
    host_reserve_bytes: u64,
    gpu_budget_bytes: u64,
    gpu_reserve_bytes: u64,
}

/// Simulation period [s since 1970].
#[derive(Clone, Copy)]
struct Period {
    start: i64,
    end: i64,
    dt: i64,
}

impl Period {
    fn intervals(self) -> u64 {
        ((self.end - self.start) / self.dt).unsigned_abs()
    }
}

/// `YYYYMMDDHHMMSS`, the form of the driver, of a checked UTC time.
fn compact(utc: &str) -> String {
    utc.chars().filter(char::is_ascii_digit).collect()
}

impl Workload {
    /// Check what no later owner checks. Geometry, mass and species belong to the release admission.
    fn period(&self) -> Result<Period> {
        ensure!(
            self.schema == WORKLOAD_SCHEMA,
            "the workload schema is not {WORKLOAD_SCHEMA}"
        );
        let s = &self.simulation;
        for id in [&self.id, &s.release.id] {
            let plain = |c: char| c.is_ascii_alphanumeric() || "._-".contains(c);
            ensure!(
                !id.is_empty() && id.chars().all(plain),
                "an identifier needs letters, digits, '.', '_' or '-': {id:?}"
            );
        }
        let time = |text: &str| ReleaseTime::parse_utc(text).map(ReleaseTime::unix_seconds);
        let period = Period {
            start: time(&s.start_utc)?,
            end: time(&s.end_utc)?,
            dt: s.dt_seconds,
        };
        ensure!(
            period.dt > 0
                && period.start < period.end
                && (period.end - period.start) % period.dt == 0,
            "the period must be a positive multiple of the time step"
        );
        ensure!(
            s.particles > 0 && s.mass_kg.is_finite() && s.mass_kg > 0.0,
            "particles and mass must be positive"
        );
        ensure!(
            s.physics.vertical_substeps > 0,
            "the turbulence needs at least one substep"
        );
        Ok(period)
    }
}

/// Input of the production driver.
struct Inputs {
    config: ForwardTimeLoopConfig,
    releases: Vec<ReleaseSpec>,
    species: Vec<SpeciesConfig>,
    grid: GridDomain,
}

impl Inputs {
    fn new(workload: &Workload, species: SpeciesConfig, grid: &HorizontalGrid) -> Result<Self> {
        let s = &workload.simulation;
        let [start, end] = [&s.start_utc, &s.end_utc].map(|time| compact(time));
        let ([west, east], [south, north], [bottom, top]) =
            (s.release.lon_deg, s.release.lat_deg, s.release.z_m_agl);
        let declared = format!(
            "NAME={},START={start},END={start},LON_MIN={west},LON_MAX={east},LAT_MIN={south},\
             LAT_MAX={north},Z1={bottom},Z2={top},SAMPLING_SEED={},VERTICAL_REF=agl,MASS_KG={},\
             PARTICLES={},SPECIES={}",
            s.release.id, s.release.sampling_seed, s.mass_kg, s.particles, species.name,
        );
        let species = vec![species];
        let declared = ReleaseConfig::parse_many(&declared, Path::new(&workload.id))?;
        let releases = ReleaseConfig::normalize_forward_mass(&declared, &species)?;
        #[allow(clippy::cast_possible_truncation)] // grid spacings are exact in binary32
        let dy_deg = grid.dy_deg as f32;
        let config = ForwardTimeLoopConfig {
            transport_settling: Some(TransportSettlingConfig {
                species: species.clone(),
                ..TransportSettlingConfig::default()
            }),
            start_timestamp: start,
            end_timestamp: end,
            timestep_seconds: s.dt_seconds,
            time_bounds_behavior: TimeBoundsBehavior::Strict,
            x_displacement_scaling: match s.physics.x_displacement_scaling {
                XScaling::StageLocalLatitude => ForwardXDisplacementScaling::StageLocalLatitude,
            },
            velocity_to_grid_scale: VelocityToGridScale {
                // windfields_mod.f90:547 uses binary32 for the regional Y conversion.
                y_grid_per_meter: 180.0 / (dy_deg * EARTH_RADIUS_M * std::f32::consts::PI),
                ..VelocityToGridScale::IDENTITY
            },
            deposition: ForwardDepositionOperators::NONE,
            langevin_vertical_substeps: s.physics.vertical_substeps,
            philox_key: s.physics.philox_key,
            sync_particle_store_each_step: false,
            collect_deposition_probabilities_each_step: false,
            ..ForwardTimeLoopConfig::default()
        };
        Ok(Self {
            config,
            releases,
            species,
            grid: GridDomain {
                xlon0: grid.xlon0_deg,
                ylat0: grid.ylat0_deg,
                dx: grid.dx_deg,
                dy: grid.dy_deg,
                nx: grid.nx,
                ny: grid.ny,
            },
        })
    }
}

/// What the plan needs to know about the weather.
struct WeatherShape {
    nx: u32,
    ny: u32,
    levels: u32,
    /// Analyses that the run reads.
    analyses: u32,
    /// Largest file, which the decoder reads as a whole [bytes].
    largest_file_bytes: u64,
}

impl WeatherShape {
    fn of(source: &PreparedDatasetSource, period: Period) -> Result<Self> {
        let interfaces = source.analyses()[0].declaration.hybrid_a_interface_pa.len();
        let mut largest_file_bytes = 0;
        for analysis in source.analyses() {
            largest_file_bytes = largest_file_bytes.max(fs::metadata(&analysis.path)?.len());
        }
        let epochs = source.timeline().epochs();
        ensure!(
            epochs
                .iter()
                .filter(|epoch| (period.start..period.end).contains(*epoch))
                .all(|epoch| (epoch - period.start) % period.dt == 0),
            "every analysis inside the period must be at a time step"
        );
        // The two around the period and all between them. The stream checks the coverage itself.
        let before = epochs.iter().filter(|epoch| **epoch <= period.start);
        let first = before.count().saturating_sub(1);
        let last = epochs.iter().filter(|epoch| **epoch < period.end).count();
        Ok(Self {
            nx: u32::try_from(source.grid().nx)?,
            ny: u32::try_from(source.grid().ny)?,
            levels: u32::try_from(interfaces)?
                .checked_sub(1)
                .context("no model levels")?,
            analyses: u32::try_from(last + 1 - first)?,
            largest_file_bytes,
        })
    }

    fn columns(&self) -> u64 {
        u64::from(self.nx) * u64::from(self.ny)
    }

    /// Host bytes of one [`PreparedWeather`]: the snapshot, pressure and two heights on levels and
    /// interfaces, terrain and W. The run compares every analysis with it.
    fn analysis_host_bytes(&self) -> u64 {
        let (full, interfaces) = (u64::from(self.levels), u64::from(self.levels) + 1);
        let snapshot = SURFACE_PLANES + MODEL_LEVEL_FIELDS * full;
        let geometry = 3 * full + 4 * interfaces + 1;
        (snapshot + geometry) * self.columns() * VALUE_BYTES
    }

    /// Host memory that the planner cannot know: weather, one file with its native motion, and the
    /// particles of the host store and of the output [bytes].
    fn declared_host_bytes(&self, particles: u64) -> u64 {
        let motion = (u64::from(self.levels) + 1) * self.columns() * VALUE_BYTES;
        HOST_ANALYSES * self.analysis_host_bytes()
            + motion
            + self.largest_file_bytes
            + 2 * particles * PARTICLE_BYTES
    }
}

/// The one plan of the run. It must be complete before the first buffer exists.
fn plan(
    ctx: &GpuContext,
    shape: &WeatherShape,
    period: Period,
    config: &ForwardTimeLoopConfig,
    particles: u32,
    resources: &Resources,
) -> Result<CohortPlan> {
    // The ground is a common height of its own.
    let bracket = MeteorologyResidency::shared_bracket(shape.nx, shape.ny, shape.levels + 1);
    let meteorology = MeteorologyResidency {
        // The driver keeps U and V of the first analysis, so a third one can stay resident.
        resident_analyses: shape
            .analyses
            .saturating_sub(1)
            .clamp(bracket.resident_analyses, bracket.resident_analyses + 1),
        ..bracket.with_pbl_surface().with_air_density()
    };
    let plan = CohortPlan::new(&CohortPlanRequest {
        logical_particles: u64::from(particles),
        transport_intervals: period.intervals(),
        features: CohortRunFeatures::of_run(config, ForwardTimeLoopMode::Standard, false),
        meteorology,
        device_limits: (&ctx.device.limits()).into(),
        per_buffer_margin: SafetyMargin::DEFAULT_PER_BUFFER,
        gpu_budget: MemoryBudget {
            configured_bytes: resources.gpu_budget_bytes,
            reserve: SafetyMargin::Bytes(resources.gpu_reserve_bytes),
        },
        host: HostMemory {
            declared_fixed_bytes: shape.declared_host_bytes(u64::from(particles)),
            budget: Some(MemoryBudget {
                configured_bytes: resources.host_budget_bytes,
                reserve: SafetyMargin::Bytes(resources.host_reserve_bytes),
            }),
        },
    })?;
    let physical = host_memory::physical()?;
    ensure!(
        plan.host.batch_peak_bytes <= physical.available_bytes,
        "the plan needs {} bytes on the host, {} are available",
        plan.host.batch_peak_bytes,
        physical.available_bytes
    );
    Ok(plan)
}

/// Largest state of the device allocator right before each submission. No sample if the backend has none.
#[derive(Clone, Copy, Debug, Default, Serialize)]
struct AllocatorPeak {
    samples: usize,
    allocated_bytes: u64,
    reserved_bytes: u64,
}

impl AllocatorPeak {
    fn sample(&mut self, ctx: &GpuContext) {
        if let Some(report) = ctx.device.generate_allocator_report() {
            self.samples += 1;
            self.allocated_bytes = self.allocated_bytes.max(report.total_allocated_bytes);
            self.reserved_bytes = self.reserved_bytes.max(report.total_reserved_bytes);
        }
    }
}

/// Which adapter the run requires. Another one is an error and never a fallback.
#[derive(Clone, Copy, PartialEq, Debug)]
pub(super) enum Adapter {
    HardwareVulkan,
    /// For checks of the composition. Its receipt is no hardware evidence.
    Software,
}

impl Adapter {
    fn admits(self, found: &GpuAdapterEvidence) -> bool {
        let is_hardware = found.adapter_class == GpuAdapterClass::HardwareGpu;
        match self {
            Self::HardwareVulkan => is_hardware && found.backend == "vulkan",
            Self::Software => !is_hardware,
        }
    }
}

/// Arguments of one process.
pub(super) struct Request {
    pub(super) plan_only: bool,
    pub(super) workload: PathBuf,
    pub(super) dataset: PathBuf,
    pub(super) folder: PathBuf,
    pub(super) adapter: Adapter,
}

/// What is known about the run so far, for the receipt and for a failure.
struct Progress {
    stage: &'static str,
    facts: Map<String, Value>,
}

impl Progress {
    fn fact(&mut self, name: &str, value: Value) {
        self.facts.insert(name.to_string(), value);
    }
}

/// Write a report under a provisional name first, so that an interrupted write leaves no report.
fn publish(path: &Path, report: &Value) -> Result<()> {
    let mut bytes = serde_json::to_vec_pretty(report)?;
    bytes.push(b'\n');
    let file = ProvisionalOutput::write(path, &bytes)?;
    fs::rename(file.provisional_path(), path)?;
    Ok(())
}

/// Run the request and leave exactly one of `plan.json`, `receipt.json` and `failure.json`.
///
/// The folder must be new. An earlier run therefore keeps its report.
pub(super) async fn execute(request: &Request) -> Result<()> {
    fs::create_dir(&request.folder).with_context(|| request.folder.display().to_string())?;
    let mut progress = Progress {
        stage: "admission",
        facts: Map::new(),
    };
    progress.fact("schema", json!(RECEIPT_SCHEMA));
    progress.fact("missing_physics", missing_physics());
    let outcome = run(request, &mut progress).await;
    let (name, state) = match (&outcome, request.plan_only) {
        (Ok(()), true) => ("plan.json", "PLANNED"),
        (Ok(()), false) => ("receipt.json", "COMPLETE"),
        (Err(error), _) => {
            progress.fact("stage", json!(progress.stage));
            progress.fact("error", json!(format!("{error:#}")));
            ("failure.json", "FAILED")
        }
    };
    progress.fact("state", json!(state));
    let written = publish(&request.folder.join(name), &Value::Object(progress.facts))
        .with_context(|| format!("{name} was not written"));
    outcome.and(written)
}

fn missing_physics() -> Value {
    let part = |(part, status, owner)| json!({"part": part, "owner": owner, "status": status});
    json!({"parts": MISSING.map(part),
        "consequence": "no well-mixed claim, no comparison with FLEXPART 11.2"})
}

fn open_dataset(path: &Path, declared: &Dataset) -> Result<PreparedDatasetSource> {
    let source = PreparedDatasetSource::open(path)?;
    let found = source.identity().context("dataset without identity")?;
    ensure!(
        found.id == declared.id && found.dataset_sha256 == declared.dataset_sha256,
        "the workload declares dataset {} {}, the manifest is {} {}",
        declared.id,
        declared.dataset_sha256,
        found.id,
        found.dataset_sha256
    );
    Ok(source)
}

async fn run(request: &Request, progress: &mut Progress) -> Result<()> {
    let bytes = fs::read(&request.workload)
        .with_context(|| format!("workload {}", request.workload.display()))?;
    let workload: Workload = serde_json::from_slice(&bytes).context("workload")?;
    let simulation = &workload.simulation;
    progress.fact(
        "workload",
        json!({"id": workload.id, "sha256": sha256_hex(&bytes), "simulation": simulation,
            "resources": workload.resources}),
    );
    let executable = fs::read(std::env::current_exe()?)?;
    progress.fact("executable_sha256", json!(sha256_hex(&executable)));
    drop(executable);
    let period = workload.period()?;
    let species = &simulation.species;
    let species_bytes =
        fs::read(&species.file).with_context(|| species.file.display().to_string())?;
    ensure!(
        sha256_hex(&species_bytes) == species.sha256,
        "species file differs from the workload"
    );
    let source = open_dataset(&request.dataset, &simulation.dataset)?;
    let analyses = source.analyses().iter();
    ensure!(
        analyses
            .map(|analysis| analysis.declaration.surface_fluxes)
            .all(|fluxes| fluxes == SurfaceFluxes::PointValues),
        "the dataset has no surface fluxes, which the PBL grids need"
    );
    let shape = WeatherShape::of(&source, period)?;
    let grid = source.grid().clone();
    let inputs = Inputs::new(&workload, SpeciesConfig::from_file(&species.file)?, &grid)?;

    progress.stage = "device";
    let ctx = Arc::new(GpuContext::new().await?);
    let adapter = GpuAdapterEvidence::from_context(&ctx);
    progress.fact("adapter", json!(adapter));
    ensure!(
        request.adapter.admits(&adapter),
        "{:?} required: {adapter:?}",
        request.adapter
    );

    progress.stage = "plan";
    let planned = plan(
        &ctx,
        &shape,
        period,
        &inputs.config,
        simulation.particles,
        &workload.resources,
    )?;
    progress.fact("plan", json!(planned));
    progress.fact(
        "dataset",
        json!({"identity": simulation.dataset, "grid": grid, "model_levels": shape.levels,
            "analyses_of_the_run": shape.analyses}),
    );
    if request.plan_only {
        return Ok(());
    }

    progress.stage = "simulation";
    let result = simulate(&ctx, source, period, inputs, &shape, simulation).await?;

    progress.stage = "confirmation";
    let host_peak = host_memory::peak_resident_bytes()?;
    let memory = check_memory(&planned, result.allocator, host_peak, &workload.resources);
    progress.fact("memory", memory?);
    progress.fact("steps", json!(result.steps));
    progress.fact("weather", result.weather);
    // The type of the step input has no host field (`ForwardStepMeteorology::CanonicalOnly`).
    progress.fact("step_input", json!("canonical weather alone"));
    let last = result.balances.last().context("terminal ledger")?;
    let state = check_particles(&result.particles, last, result.top_m, &grid);
    progress.fact("final_state", state?);

    progress.stage = "output";
    write_file(
        &request.folder,
        "particles.bin",
        &result.particles,
        progress,
    )?;
    let ledger = serde_json::to_vec(&result.ledger)?;
    write_file(&request.folder, "ledger.json", &ledger, progress)?;
    progress.fact("mass_balance_at_the_end", json!(last));
    Ok(())
}

/// Write a file of the confirmed run and record its digest.
fn write_file<T: bytemuck::NoUninit>(
    folder: &Path,
    name: &str,
    content: &[T],
    progress: &mut Progress,
) -> Result<()> {
    let bytes: &[u8] = bytemuck::cast_slice(content);
    fs::write(folder.join(name), bytes).with_context(|| name.to_string())?;
    progress.fact(
        name,
        json!({"sha256": sha256_hex(bytes), "bytes": bytes.len()}),
    );
    Ok(())
}

struct Outcome {
    ledger: MassLedger,
    balances: Vec<LedgerBalance>,
    /// Every slot, in the order of the logical index.
    particles: Vec<Particle>,
    /// Highest common height of the run [m AGL].
    top_m: f32,
    steps: u64,
    allocator: AllocatorPeak,
    weather: Value,
}

/// The time loop. It ends only with a confirmed device verdict and an audited ledger.
async fn simulate(
    ctx: &Arc<GpuContext>,
    source: PreparedDatasetSource,
    period: Period,
    inputs: Inputs,
    shape: &WeatherShape,
    simulation: &Simulation,
) -> Result<Outcome> {
    let peak = Rc::new(RefCell::new(AllocatorPeak::default()));
    let observed = Rc::clone(&peak);
    let observation = observe_submissions(move |ctx| observed.borrow_mut().sample(ctx));
    let mut driver = ForwardTimeLoopDriver::new_on_context(
        Arc::clone(ctx),
        inputs.config,
        &inputs.releases,
        &inputs.species,
        inputs.grid,
        usize::try_from(simulation.particles)?,
        ForwardTimeLoopMode::Standard,
    )
    .await?;
    let mut weather = WeatherStream::new(Arc::clone(ctx), source, period.start, period.end)
        .await?
        .with_pbl_surface()?
        .with_air_density()
        .await?;
    ensure!(
        weather.analyses_per_pass() == usize::try_from(shape.analyses)?,
        "the stream needs {} analyses, the plan has {}",
        weather.analyses_per_pass(),
        shape.analyses
    );
    // No host value for the density drift: the driver samples the pair of each particle.
    let forcing = ForwardStepForcing::default();
    let mut steps = Vec::new();
    while let Some(bracket) = weather.next_bracket().await? {
        let [_, later] = bracket.analyses().map(PreparedWeather::epoch);
        for analysis in bracket.analyses() {
            ensure!(
                analysis.memory().host_bytes <= shape.analysis_host_bytes(),
                "an analysis needs more host memory than planned"
            );
        }
        let mut slot = CanonicalMeteorologySlot::default();
        let prepared = driver.prepare_canonical_meteorology(bracket.canonical()?, &mut slot)?;
        let owners = Arc::clone(prepared.resources());
        drop(prepared);
        // The last bracket also has the inclusive boundary at the end, which only closes the ledger.
        while driver.has_remaining_steps()
            && (driver.current_time_seconds() < later || later >= period.end)
        {
            driver.run_timestep(owners.as_ref(), &forcing).await?;
            steps.push(driver.download_mass_ledger_step().await?);
        }
    }
    weather.require_complete()?;
    ensure!(!driver.has_remaining_steps(), "the weather ended too early");
    driver.finalize().await?;
    let ledger = MassLedger {
        schema: MassLedgerSchema::ForwardStableV1,
        species: vec![SpeciesRequest {
            id: inputs.species[0].name.clone(),
            requested_kg: simulation.mass_kg,
        }],
        sync_interval_seconds: period.dt.unsigned_abs(),
        end_seconds: (period.end - period.start).unsigned_abs(),
        steps,
    };
    let balances = ledger.audit()?;
    driver.sync_particle_store().await?;
    let heights = weather.heights().await?.context("heights of the run")?;
    drop(observation);
    peak.borrow_mut().sample(ctx);
    let allocator = *peak.borrow();
    Ok(Outcome {
        steps: ledger.steps.len() as u64 - 1,
        ledger,
        balances,
        particles: driver.particle_store().as_slice().to_vec(),
        top_m: heights.iter().copied().fold(0.0, f32::max),
        allocator,
        weather: json!({"pbl_derivations": weather.records().len(), "records": weather.records(),
            "provenance": weather.source().provenance(), "heights_m_agl": heights}),
    })
}

/// The run must stay within its plan on the device and within the budgets.
fn check_memory(
    plan: &CohortPlan,
    allocator: AllocatorPeak,
    host_peak_bytes: u64,
    resources: &Resources,
) -> Result<Value> {
    let planned = plan.gpu.batch_peak_bytes;
    ensure!(
        host_peak_bytes <= resources.host_budget_bytes
            && allocator.reserved_bytes <= resources.gpu_budget_bytes,
        "the run reached {host_peak_bytes} bytes on the host and {} reserved bytes on the device",
        allocator.reserved_bytes
    );
    // Some adapters round each buffer to large blocks, so only the receipt states the comparison.
    let comparison = if allocator.samples == 0 {
        "missing: this backend reports no allocator state"
    } else if allocator.allocated_bytes <= planned {
        "allocated within the plan"
    } else {
        "allocated more than the plan"
    };
    Ok(
        json!({"device": {"planned_peak_bytes": planned, "allocator_peak": allocator,
            "comparison": comparison},
        "host": {"planned_peak_bytes": plan.host.batch_peak_bytes,
            "peak_resident_bytes": host_peak_bytes}}),
    )
}

/// Smallest, middle and largest value.
fn distribution(mut values: Vec<f32>) -> Value {
    values.sort_by(f32::total_cmp);
    let at = |index: usize| values.get(index);
    json!({"minimum": at(0), "median": at(values.len() / 2), "maximum": values.last()})
}

/// All particles are finite, and the active ones lie in the domain and carry the mass of the ledger.
fn check_particles(
    particles: &[Particle],
    end: &LedgerBalance,
    top_m: f32,
    grid: &HorizontalGrid,
) -> Result<Value> {
    #[allow(clippy::cast_precision_loss)] // grid sizes are far below 2^52
    let [east, north] = [grid.nx, grid.ny].map(|n| (n - 1) as f64);
    for (slot, p) in particles.iter().enumerate() {
        let values = [
            p.pos_x, p.pos_y, p.pos_z, p.mass[0], p.vel_u, p.vel_v, p.vel_w, p.turb_u, p.turb_v,
            p.turb_w,
        ];
        ensure!(
            values.iter().all(|value| value.is_finite()),
            "particle {slot} is not finite: {p:?}"
        );
        ensure!(
            !p.is_active()
                || ((0.0..=east).contains(&p.grid_x())
                    && (0.0..=north).contains(&p.grid_y())
                    && (0.0..=top_m).contains(&p.pos_z)
                    && p.mass[0] > 0.0),
            "active particle {slot} is outside of the domain: {p:?}"
        );
    }
    let live: Vec<_> = particles.iter().filter(|p| p.is_active()).collect();
    let mass: f64 = live.iter().map(|p| f64::from(p.mass[0])).sum();
    let airborne = end.total.airborne_kg;
    ensure!(
        (mass - airborne).abs() <= MASS_LEDGER_RELATIVE_TOLERANCE * end.total.injected_kg,
        "the active particles carry {mass} kg, the ledger has {airborne} kg"
    );
    let turbulent = live.iter().filter(|p| p.turb_w != 0.0).count();
    ensure!(
        live.is_empty() || turbulent > 0,
        "no active particle has a turbulent velocity"
    );
    Ok(
        json!({"particles": particles.len(), "active": live.len(), "active_mass_kg": mass,
        "with_turbulent_velocity": turbulent,
        "height_m_agl": distribution(live.iter().map(|p| p.pos_z).collect())}),
    )
}

#[cfg(test)]
#[path = "tests.rs"]
mod tests;
