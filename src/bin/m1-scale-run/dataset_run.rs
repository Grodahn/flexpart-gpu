//! A declared deterministic simulation on any verified prepared dataset (#612).
//!
//! The modes `plan` and `simulate` take a workload and the `dataset.json` of #578. They need no
//! `preparation.json` and no `member.f32`. This module declares, plans and reports. Weather, release,
//! cohorts, ledger and cache are the production components that the mode `cohorts` also uses, and both
//! go through [`run_batches`]. `docs/dataset-simulations.md` owns the format and the memory policy.
//! [`HostWeatherPlan`] decides from the budgets on the lookahead and the host cache, and
//! [`batch_loop_residency`] says which device memory can coincide. A workload cannot select either.
//!
//! `receipt.json` is written last, and only for a run that [`CohortRun::finish`] has confirmed. Every
//! error leaves `failure.json`. A process that a panic or the system ends leaves no report.

use super::{
    cohorts::{batch_loop_residency, run_batches, AllocatorObserver, AllocatorPeak},
    device_limits,
    host_memory::{self, PhysicalMemory},
    milliseconds, sha256_hex, write_checkpoint, BoxRelease, PointRelease, ProvisionalOutput,
    RunDeclaration, RunInputs,
};
use anyhow::{ensure, Context, Result};
use flexpart_gpu::{
    config::SpeciesConfig,
    coords::GridDomain,
    gpu::{GpuAdapterClass, GpuAdapterEvidence, GpuContext},
    meteorology::{vertical::GeometryWorkers, HorizontalGrid},
    release::ReleaseTime,
    release_injection::ReleaseAllocationInput,
    simulation::{
        cohort_plan::{
            CohortDeviceLimits, CohortPlan, CohortPlanError, CohortPlanRequest, CohortRunFeatures,
            HostMemory, MemoryBudget, SafetyMargin, BUFFER_POLICY_CEILING_BYTES,
        },
        cohorts::{CohortOutput, CohortRun, CohortRunResult, CohortRunSetup},
        weather::{
            HostWeatherDemand, HostWeatherPlan, PreparedDatasetSource, WeatherBracket,
            WeatherMemory, WeatherSource, WeatherStream,
        },
        ForwardTimeLoopConfig, ForwardTimeLoopMode, TransportRunFacts, TransportSamplingOrder,
    },
    validation::mass_ledger::{LedgerPhase, LedgerStep},
};
use serde::{Deserialize, Serialize};
use serde_json::{json, Map, Value};
use std::{
    fs,
    path::{Path, PathBuf},
    sync::Arc,
    time::Instant,
};

pub(super) const WORKLOAD_SCHEMA: &str = "flexpart-gpu.deterministic-workload.v1";
const RECEIPT_SCHEMA: &str = "flexpart-gpu.deterministic-run.v1";

/// Particle record on the device and on the host [bytes].
const PARTICLE_BYTES: u64 = 96;
/// Particle record of `particles.bin` [bytes].
const PARTICLE_FILE_BYTES: u64 = 24;
const VALUE_BYTES: u64 = 4;
/// Planes of a canonical snapshot at the surface, and its fields on model levels (T, U, V, q).
const SURFACE_PLANES: u64 = 6;
const MODEL_LEVEL_FIELDS: u64 = 4;

/// A complete declaration. Everything that can change a result is in `simulation`.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Workload {
    schema: String,
    id: String,
    simulation: Simulation,
    resources: Resources,
    output: Output,
}

/// The physical definition. Its digest names equal simulations with other resources.
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Simulation {
    dataset: Dataset,
    start_utc: String,
    end_utc: String,
    dt_seconds: i64,
    physics: Physics,
    /// Complete logical population.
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

/// Supported physics. Every other name is refused when the workload is read.
#[derive(Deserialize, Serialize)]
#[serde(rename_all = "snake_case")]
enum Physics {
    /// Resolved winds only: no turbulence, convection, settling, deposition or decay.
    DeterministicAdvection,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct SpeciesFile {
    file: PathBuf,
    sha256: String,
}

/// The one release. All particles start at one instant.
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Release {
    id: String,
    time_utc: String,
    geometry: Geometry,
}

#[derive(Deserialize, Serialize)]
#[serde(rename_all = "snake_case", deny_unknown_fields)]
enum Geometry {
    Point {
        lon_deg: f64,
        lat_deg: f64,
        z_m_agl: f64,
    },
    /// Uniform box. The seed and the logical index give each position.
    Spread {
        lon_deg: [f64; 2],
        lat_deg: [f64; 2],
        z_m_agl: [f64; 2],
        sampling_seed: u64,
    },
}

impl Geometry {
    /// The syntax of the release file, from the same code as the historical modes.
    fn text(&self) -> String {
        match *self {
            Self::Point {
                lon_deg,
                lat_deg,
                z_m_agl,
            } => PointRelease {
                id: String::new(),
                lon_deg,
                lat_deg,
                z_m_agl,
            }
            .geometry(),
            Self::Spread {
                lon_deg,
                lat_deg,
                z_m_agl,
                sampling_seed,
            } => BoxRelease {
                id: String::new(),
                lon_deg,
                lat_deg,
                z_m_agl,
                sampling_seed,
            }
            .geometry(),
        }
    }
}

/// Memory and execution policy. No result depends on it.
#[derive(Deserialize, Serialize, Clone, Copy)]
#[serde(deny_unknown_fields)]
struct Resources {
    host_budget_bytes: u64,
    host_reserve_bytes: u64,
    gpu_budget_bytes: u64,
    gpu_reserve_bytes: u64,
    /// Absent or null: every batch prepares all analyses.
    weather_cache: Option<CacheBudget>,
    /// Absent or null: the automatic plan of #575.
    partition: Option<Partition>,
}

#[derive(Deserialize, Serialize, Clone, Copy)]
#[serde(deny_unknown_fields)]
struct CacheBudget {
    host_bytes: u64,
    gpu_bytes: u64,
}

/// Diagnostic limits below those of the automatic plan.
#[derive(Deserialize, Serialize, Clone, Copy)]
#[serde(deny_unknown_fields)]
struct Partition {
    max_cohort_particles: u64,
    max_resident_cohorts: u64,
}

#[derive(Deserialize, Serialize, Clone, Copy, PartialEq)]
#[serde(rename_all = "snake_case")]
enum Output {
    LedgerOnly,
    FinalParticles,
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

    /// Whether `time` is a synchronization boundary.
    fn is_boundary(self, time: i64) -> bool {
        (time - self.start) % self.dt == 0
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
            period.dt > 0 && period.start < period.end && period.is_boundary(period.end),
            "the period must be a positive multiple of the time step"
        );
        let release = time(&s.release.time_utc)?;
        ensure!(
            (period.start..period.end).contains(&release) && period.is_boundary(release),
            "the release must be at a time step of the period, before its end"
        );
        ensure!(
            s.particles > 0 && s.mass_kg.is_finite() && s.mass_kg > 0.0,
            "particles and mass must be positive"
        );
        let r = &self.resources;
        ensure!(
            r.weather_cache
                .is_none_or(|cache| cache.host_bytes > 0 && cache.gpu_bytes > 0),
            "a weather cache needs two positive budgets; null disables it"
        );
        ensure!(
            r.partition
                .is_none_or(|p| p.max_cohort_particles > 0 && p.max_resident_cohorts > 0),
            "a partition needs positive limits; null selects the automatic plan"
        );
        Ok(period)
    }
}

/// What the plan needs to know about the weather.
struct WeatherShape {
    nx: u32,
    ny: u32,
    levels: u32,
    /// Analyses of one pass over the period.
    horizon: u32,
    /// Largest `complete.grib`, which the decoder reads as a whole [bytes].
    largest_file_bytes: u64,
}

impl WeatherShape {
    fn columns(&self) -> u64 {
        u64::from(self.nx) * u64::from(self.ny)
    }

    /// Host bytes of one [`PreparedWeather`](flexpart_gpu::simulation::weather::PreparedWeather):
    /// the snapshot, and pressure and two heights on levels and interfaces, terrain and W.
    fn analysis_host_bytes(&self) -> u64 {
        let (full, interfaces) = (u64::from(self.levels), u64::from(self.levels) + 1);
        let snapshot = SURFACE_PLANES + MODEL_LEVEL_FIELDS * full;
        let geometry = 3 * full + 4 * interfaces + 1;
        (snapshot + geometry) * self.columns() * VALUE_BYTES
    }

    /// Host memory of the run that the planner cannot know, without prepared analyses [bytes].
    fn declared_host_bytes(&self, particles: u64, output: Output) -> u64 {
        let motion = (u64::from(self.levels) + 1) * self.columns() * VALUE_BYTES;
        let result = match output {
            Output::LedgerOnly => 0,
            // The result can move once to a buffer of twice its size. Then the file is formatted.
            Output::FinalParticles => particles * (3 * PARTICLE_BYTES + PARTICLE_FILE_BYTES),
        };
        motion + self.largest_file_bytes + result
    }

    /// Common heights of the prepared fields. The ground is one of its own.
    fn heights(&self) -> u32 {
        self.levels + 1
    }
}

/// Order of the transport sampler of a run, and why (#618).
#[derive(Debug, Serialize)]
struct TransportOrder {
    effective: TransportSamplingOrder,
    reason: String,
}

/// The one plan of a run, with the order of its transport sampler.
///
/// The partition comes first. The cell index order is the normal one if it is qualified for the run in
/// one cohort, and if the run still has one with its buffers. Otherwise the run is direct. This is
/// decided once, before any allocation, and an error of the run later never changes it.
fn plan_with_order(
    limits: CohortDeviceLimits,
    shape: &WeatherShape,
    facts: &TransportRunFacts,
    output: Output,
    resources: &Resources,
) -> Result<(CohortPlan, HostWeatherPlan, TransportOrder)> {
    use TransportSamplingOrder::{CellIndex, Slot};
    let planned = |order| {
        let (particles, intervals) = (facts.particles, facts.intervals);
        plan(
            limits, shape, particles, intervals, output, resources, order,
        )
    };
    let (direct, weather) = planned(Slot)?;
    let reason = match facts.require_cell_index_qualification(direct.cohort_count) {
        Err(reason) => reason.to_owned(),
        Ok(()) => match planned(CellIndex) {
            Ok((indexed, weather)) if indexed.cohort_count == 1 => {
                let order = TransportOrder {
                    effective: CellIndex,
                    reason: "qualified for this run".into(),
                };
                return Ok((indexed, weather, order));
            }
            Ok(_) => "its buffers would need a second cohort".into(),
            Err(error) => format!("its buffers have no plan: {error:#}"),
        },
    };
    let order = TransportOrder {
        effective: Slot,
        reason,
    };
    Ok((direct, weather, order))
}

/// The cohorts for one order of the sampler, and what the host budget admits for the weather.
fn plan(
    limits: CohortDeviceLimits,
    shape: &WeatherShape,
    particles: u64,
    intervals: u64,
    output: Output,
    resources: &Resources,
    order: TransportSamplingOrder,
) -> Result<(CohortPlan, HostWeatherPlan)> {
    let analysis_host_bytes = shape.analysis_host_bytes();
    let request = |weather_host_bytes| {
        let mut request = plan_request(
            limits,
            shape,
            particles,
            intervals,
            output,
            resources,
            weather_host_bytes,
        )?;
        request.features.sampling_order = order;
        anyhow::Ok(request)
    };
    let demand = HostWeatherDemand {
        analysis_host_bytes,
        analyses_per_pass: shape.horizon,
        complete_cache_entries: request(0)?.meteorology.complete_cache_entries(
            resources.cache(),
            analysis_host_bytes,
            shape.horizon,
        )?,
    };
    HostWeatherPlan::admit(demand, |weather_host_bytes| {
        cohort_plan(&request(weather_host_bytes)?, resources)
    })
}

/// The complete budgets of `resources` for the population with the direct order, beside prepared
/// analyses of `weather_host_bytes`.
fn plan_request(
    limits: CohortDeviceLimits,
    shape: &WeatherShape,
    particles: u64,
    intervals: u64,
    output: Output,
    resources: &Resources,
    weather_host_bytes: u64,
) -> Result<CohortPlanRequest> {
    Ok(CohortPlanRequest {
        logical_particles: particles,
        transport_intervals: intervals,
        features: CohortRunFeatures::DETERMINISTIC,
        meteorology: batch_loop_residency(
            [shape.nx, shape.ny, shape.heights()],
            shape.horizon,
            resources.cache(),
        )?,
        device_limits: limits,
        per_buffer_margin: SafetyMargin::DEFAULT_PER_BUFFER,
        gpu_budget: MemoryBudget {
            configured_bytes: resources.gpu_budget_bytes,
            reserve: SafetyMargin::Bytes(resources.gpu_reserve_bytes),
        },
        host: HostMemory {
            declared_fixed_bytes: shape
                .declared_host_bytes(u64::from(u32::try_from(particles)?), output)
                .checked_add(weather_host_bytes)
                .ok_or(CohortPlanError::SizeOverflow("host weather"))?,
            budget: Some(MemoryBudget {
                configured_bytes: resources.host_budget_bytes,
                reserve: SafetyMargin::Bytes(resources.host_reserve_bytes),
            }),
        },
    })
}

/// The automatic plan of #575 for `request`, or the smaller partition of it that `resources` declares.
fn cohort_plan(request: &CohortPlanRequest, resources: &Resources) -> Result<CohortPlan> {
    let (particles, limits) = (request.logical_particles, request.device_limits);
    let automatic = CohortPlan::new(request)?;
    let Some(partition) = resources.partition else {
        return Ok(automatic);
    };
    let cohort = partition.max_cohort_particles.min(particles);
    ensure!(
        cohort <= automatic.cohort_capacity,
        "the budgets admit cohorts of {} particles, not of {cohort}: {:?}",
        automatic.cohort_capacity,
        automatic.capacity_limit
    );
    let resident = partition
        .max_resident_cohorts
        .min(particles.div_ceil(cohort));
    // One resident cohort is bounded by its budget. Several would merge into a larger one, so the
    // largest buffer bounds them. This margin is never smaller than the ordinary one.
    let per_buffer_margin = if resident == 1 {
        request.per_buffer_margin
    } else {
        let allocation = BUFFER_POLICY_CEILING_BYTES.min(limits.max_buffer_size);
        let binding = allocation.min(limits.max_storage_buffer_binding_size);
        let above = binding.saturating_sub(cohort.saturating_mul(PARTICLE_BYTES));
        SafetyMargin::Bytes(above.max(allocation.div_ceil(20)))
    };
    // The peak of exactly these cohorts. A sum of the parts in the report would be larger if some of
    // them never meet, and would admit more cohorts.
    let together = cohort.checked_mul(resident).context("resident cohorts")?;
    let exact = CohortPlanRequest {
        logical_particles: together,
        per_buffer_margin,
        host: HostMemory::default(),
        ..*request
    };
    let exact = CohortPlan::new(&exact)
        .context("the weather buffers of this grid need larger cohorts than the partition has")?;
    ensure!(
        exact.batch_count == 1,
        "the device budget does not admit the resident cohorts of the partition: {:?}",
        exact.residency_limit
    );
    let gpu_bytes = exact
        .gpu
        .batch_peak_bytes
        .checked_add(resources.gpu_reserve_bytes)
        .context("partition budget")?;
    let mut partitioned = CohortPlanRequest {
        per_buffer_margin,
        ..*request
    };
    partitioned.gpu_budget.configured_bytes = gpu_bytes;
    let plan = CohortPlan::new(&partitioned)
        .context("the weather buffers of this grid need larger cohorts than the partition has")?;
    ensure!(
        plan.cohort_capacity == cohort && plan.max_resident_cohorts <= resident,
        "the partition is not possible within the budgets: {:?}, {:?}",
        plan.capacity_limit,
        plan.residency_limit
    );
    Ok(plan)
}

impl Resources {
    fn cache(&self) -> WeatherMemory {
        self.weather_cache
            .map_or(WeatherMemory::NONE, |cache| WeatherMemory {
                host_bytes: cache.host_bytes,
                gpu_bytes: cache.gpu_bytes,
            })
    }

    /// The declared host budget must exist on this computer, and the planned peak must be free.
    fn require_host(&self, memory: PhysicalMemory, planned_bytes: u64) -> Result<()> {
        ensure!(
            self.host_budget_bytes <= memory.total_bytes,
            "the host budget of {} bytes exceeds the physical memory of {} bytes",
            self.host_budget_bytes,
            memory.total_bytes
        );
        ensure!(
            planned_bytes <= memory.available_bytes,
            "the plan needs {planned_bytes} bytes on the host, {} are available",
            memory.available_bytes
        );
        Ok(())
    }

    /// Refuse to go on beyond a budget. The plan counts requested bytes; this is what they became.
    fn require_observed(&self, host_peak_bytes: u64, device_reserved_bytes: u64) -> Result<()> {
        for (name, observed, budget) in [
            ("host", host_peak_bytes, self.host_budget_bytes),
            ("device", device_reserved_bytes, self.gpu_budget_bytes),
        ] {
            ensure!(
                observed <= budget,
                "the {name} memory of the run reached {observed} bytes, its budget is {budget}: \
                 declare a larger reserve"
            );
        }
        Ok(())
    }
}

/// Particle counts over time, from the audited ledger.
///
/// All particles of one release have the same binary32 mass, and the ledger is an exact sum. So a
/// mass divided by it is the number of particles.
#[derive(Debug, Serialize)]
struct Population {
    /// Active particles at the start of each transport interval, after the release.
    active_by_interval: Vec<u64>,
    /// Particles that left the domain in each interval.
    exits_by_interval: Vec<u64>,
    released: u64,
    final_active: u64,
}

impl Population {
    fn of(steps: &[LedgerStep], particle_mass_kg: f64) -> Result<Self> {
        let count = |mass_kg: f64| -> Result<u64> {
            let ratio = mass_kg / particle_mass_kg;
            ensure!(
                (0.0..=f64::from(u32::MAX)).contains(&ratio)
                    && (ratio - ratio.round()).abs() < 0.01,
                "{mass_kg} kg is no whole number of particles"
            );
            #[allow(clippy::cast_possible_truncation, clippy::cast_sign_loss)] // checked above
            Ok(ratio.round() as u64)
        };
        let mut population = Self {
            active_by_interval: Vec::new(),
            exits_by_interval: Vec::new(),
            released: 0,
            final_active: 0,
        };
        for step in steps {
            let [observations] = step.species.as_slice() else {
                anyhow::bail!("the run has one species");
            };
            for observation in observations {
                match observation.phase {
                    LedgerPhase::Release => population.released += count(observation.transfer_kg)?,
                    LedgerPhase::Sample => {
                        population.final_active = count(observation.airborne_kg)?;
                    }
                    // The closing boundary has no transport and no such row.
                    LedgerPhase::HorizontalExit => {
                        population.active_by_interval.push(population.final_active);
                        population
                            .exits_by_interval
                            .push(count(observation.transfer_kg)?);
                    }
                    _ => {}
                }
            }
        }
        let exits: u64 = population.exits_by_interval.iter().sum();
        ensure!(
            population.released == population.final_active + exits,
            "released, active and exited particles do not agree"
        );
        Ok(population)
    }
}

/// Arguments of one process.
pub(super) struct Request {
    pub(super) plan_only: bool,
    pub(super) workload: PathBuf,
    pub(super) dataset: PathBuf,
    pub(super) folder: PathBuf,
    pub(super) geometry_workers: Option<GeometryWorkers>,
    /// Report the peak of the device allocator by phase. Diagnostic: its times are no measurement.
    pub(super) observe_allocator: bool,
    /// False in tests only.
    pub(super) hardware_only: bool,
}

/// What is known about the run so far, for the receipt and for a failure.
struct Progress {
    stage: &'static str,
    facts: Map<String, Value>,
    prepared_brackets: usize,
}

impl Progress {
    fn fact(&mut self, name: &str, value: Value) {
        self.facts.insert(name.to_string(), value);
    }
}

/// Write a report under a provisional name first, so that an interrupted write leaves no report.
pub(super) fn publish(path: &Path, report: &Value) -> Result<()> {
    let mut bytes = serde_json::to_vec(report)?;
    bytes.push(b'\n');
    let file = ProvisionalOutput::write(path, &bytes)?;
    fs::rename(file.provisional_path(), path)?;
    Ok(())
}

/// Run the request and leave exactly one of `plan.json`, `receipt.json` and `failure.json`.
///
/// The folder must be new. An earlier run therefore keeps its report.
pub(super) async fn execute(request: &Request) -> Result<()> {
    let process = Instant::now();
    fs::create_dir(&request.folder).with_context(|| request.folder.display().to_string())?;
    let mut progress = Progress {
        stage: "admission",
        facts: Map::new(),
        prepared_brackets: 0,
    };
    progress.fact("schema", json!(RECEIPT_SCHEMA));
    let outcome = run(request, &mut progress).await;
    progress.fact("process_wall_ms", json!(milliseconds(process)));
    let (name, state) = match (&outcome, request.plan_only) {
        (Ok(()), true) => ("plan.json", "PLANNED"),
        (Ok(()), false) => ("receipt.json", "COMPLETE"),
        (Err(error), _) => {
            progress.fact("stage", json!(progress.stage));
            progress.fact("error", json!(format!("{error:#}")));
            progress.fact("prepared_brackets", json!(progress.prepared_brackets));
            ("failure.json", "FAILED")
        }
    };
    progress.fact("state", json!(state));
    let written = publish(&request.folder.join(name), &Value::Object(progress.facts))
        .with_context(|| format!("{name} was not written"));
    outcome.and(written)
}

/// The dataset of the workload. Its files are verified when they are read.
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

fn largest_file_bytes(source: &PreparedDatasetSource) -> Result<u64> {
    let mut largest = 0;
    for analysis in source.analyses() {
        largest = largest.max(fs::metadata(&analysis.path)?.len());
    }
    Ok(largest)
}

fn run_inputs(
    workload: &Workload,
    species: &SpeciesConfig,
    grid: &HorizontalGrid,
) -> Result<RunInputs> {
    let s = &workload.simulation;
    let [start, end, release_time] =
        [&s.start_utc, &s.end_utc, &s.release.time_utc].map(|time| compact(time));
    RunDeclaration {
        workload_id: &workload.id,
        start: &start,
        end: &end,
        dt_seconds: s.dt_seconds,
        release_id: &s.release.id,
        release_time: &release_time,
        geometry: &s.release.geometry.text(),
        count: usize::try_from(s.particles)?,
        mass_kg: s.mass_kg,
        sync: false,
    }
    .inputs(
        species,
        GridDomain {
            xlon0: grid.xlon0_deg,
            ylat0: grid.ylat0_deg,
            dx: grid.dx_deg,
            dy: grid.dy_deg,
            nx: grid.nx,
            ny: grid.ny,
        },
    )
}

/// What decides the order of the transport sampler.
fn run_facts(
    adapter: GpuAdapterEvidence,
    simulation: &Simulation,
    period: Period,
    shape: &WeatherShape,
    grid: GridDomain,
) -> Result<TransportRunFacts> {
    let release = &simulation.release;
    Ok(TransportRunFacts {
        adapter,
        grid,
        heights: shape.heights(),
        timestep_seconds: period.dt,
        intervals: period.intervals(),
        particles: u64::from(simulation.particles),
        release_box: match release.geometry {
            Geometry::Point { .. } => None,
            Geometry::Spread {
                lon_deg,
                lat_deg,
                z_m_agl,
                ..
            } => Some([lon_deg, lat_deg, z_m_agl]),
        },
        released_at_start: ReleaseTime::parse_utc(&release.time_utc)?.unix_seconds()
            == period.start,
    })
}

async fn open_device(hardware_only: bool, progress: &mut Progress) -> Result<Arc<GpuContext>> {
    let ctx = Arc::new(GpuContext::new().await?);
    let adapter = GpuAdapterEvidence::from_context(&ctx);
    ensure!(
        !hardware_only
            || (adapter.adapter_class == GpuAdapterClass::HardwareGpu
                && adapter.backend == "vulkan"),
        "hardware Vulkan required: {adapter:?}"
    );
    progress.fact("adapter", json!(adapter));
    progress.fact("device_limits", device_limits(&ctx));
    Ok(ctx)
}

#[allow(clippy::too_many_lines)] // one linear sequence from the declaration to the confirmed result
async fn run(request: &Request, progress: &mut Progress) -> Result<()> {
    let bytes = fs::read(&request.workload)
        .with_context(|| format!("workload {}", request.workload.display()))?;
    let workload: Workload = serde_json::from_slice(&bytes).context("workload")?;
    let simulation = &workload.simulation;
    progress.fact(
        "workload",
        json!({"id": workload.id, "sha256": sha256_hex(&bytes),
            "simulation_sha256": sha256_hex(&serde_json::to_vec(simulation)?),
            "simulation": simulation, "resources": workload.resources, "output": workload.output}),
    );
    let executable = fs::read(std::env::current_exe()?)?;
    progress.fact("executable_sha256", json!(sha256_hex(&executable)));
    drop(executable);
    let period = workload.period()?;
    let species_bytes = fs::read(&simulation.species.file)
        .with_context(|| simulation.species.file.display().to_string())?;
    ensure!(
        sha256_hex(&species_bytes) == simulation.species.sha256,
        "species file differs from the workload"
    );
    let species = SpeciesConfig::from_file(&simulation.species.file)?;
    let source = open_dataset(&request.dataset, &simulation.dataset)?;
    let aligned = |epoch: &&i64| (period.start..period.end).contains(*epoch);
    ensure!(
        source
            .timeline()
            .epochs()
            .iter()
            .filter(aligned)
            .all(|epoch| period.is_boundary(*epoch)),
        "every analysis inside the period must be at a time step"
    );
    let inputs = run_inputs(&workload, &species, source.grid())?;

    progress.stage = "device";
    let timer = Instant::now();
    let ctx = open_device(request.hardware_only, progress).await?;
    let context_ms = milliseconds(timer);

    progress.stage = "plan";
    let files = source.analyses().len();
    let grid = source.grid().clone();
    let interfaces = source.analyses()[0].declaration.hybrid_a_interface_pa.len();
    let levels = u32::try_from(interfaces)?
        .checked_sub(1)
        .context("no model levels")?;
    let largest_file_bytes = largest_file_bytes(&source)?;
    let timer = Instant::now();
    // `new` also checks that the analyses cover the period. It reads nothing.
    let mut weather =
        WeatherStream::new(Arc::clone(&ctx), source, period.start, period.end).await?;
    if let Some(workers) = request.geometry_workers {
        weather = weather.with_geometry_workers(workers);
    }
    let preparer_ms = milliseconds(timer);
    let shape = WeatherShape {
        nx: u32::try_from(grid.nx)?,
        ny: u32::try_from(grid.ny)?,
        levels,
        horizon: u32::try_from(weather.analyses_per_pass())?,
        largest_file_bytes,
    };
    let facts = run_facts(
        GpuAdapterEvidence::from_context(&ctx),
        simulation,
        period,
        &shape,
        inputs.grid.clone(),
    )?;
    let (plan, host_weather, order) = plan_with_order(
        (&ctx.device.limits()).into(),
        &shape,
        &facts,
        workload.output,
        &workload.resources,
    )?;
    let physical = host_memory::physical()?;
    weather = weather.with_host_plan(&host_weather);
    progress.fact("plan", json!(plan));
    progress.fact("host_weather_plan", json!(host_weather));
    progress.fact("transport_order", json!(order));
    progress.fact(
        "dataset",
        json!({"identity": simulation.dataset, "grid": grid, "model_levels": shape.levels,
            "declared_analyses": files, "analyses_per_pass": shape.horizon}),
    );
    progress.fact("host_memory_before_run", json!(physical));
    workload
        .resources
        .require_host(physical, plan.host.batch_peak_bytes)?;
    // The scheduler also refuses an unsupported species, a release outside of the grid and a plan
    // that does not cover the population. The mode `plan` therefore admits the run, too.
    let model = Instant::now();
    let mut cohorts = CohortRun::admit(
        Arc::clone(&ctx),
        CohortRunSetup {
            config: ForwardTimeLoopConfig {
                transport_sampling_order: order.effective,
                ..inputs.config
            },
            releases: inputs.releases,
            species: inputs.species,
            release_grid: inputs.grid,
            mode: ForwardTimeLoopMode::DeterministicAdvectionOnly,
            output: match workload.output {
                Output::LedgerOnly => CohortOutput::LedgerOnly,
                Output::FinalParticles => CohortOutput::FinalParticles,
            },
        },
        ReleaseAllocationInput::Fresh,
        plan.clone(),
    )?;
    if request.plan_only {
        return Ok(());
    }

    progress.stage = "simulation";
    weather.set_cache_budget(workload.resources.cache())?;
    let brackets = usize::try_from(plan.batch_count)? * (weather.analyses_per_pass() - 1);
    let mut allocator = AllocatorPeak::default();
    let phases = request
        .observe_allocator
        .then(|| AllocatorObserver::new(&ctx));
    let mut observe = |bracket: &WeatherBracket| {
        progress.prepared_brackets += 1;
        eprintln!(
            "bracket {} of {brackets}, {:.0} s",
            progress.prepared_brackets,
            model.elapsed().as_secs_f64()
        );
        for analysis in bracket.analyses() {
            ensure!(
                analysis.memory().host_bytes <= shape.analysis_host_bytes(),
                "an analysis needs more host memory than planned"
            );
        }
        allocator.sample(&ctx);
        if let Some(phases) = &phases {
            allocator.raise_to(phases.peak());
        }
        workload.resources.require_observed(
            host_memory::peak_resident_bytes()?,
            allocator.reserved_bytes,
        )
    };
    let batches = run_batches(
        &mut cohorts,
        &mut weather,
        period.end,
        &mut observe,
        phases.as_ref(),
    )
    .await?;
    if let Some(phases) = phases {
        allocator.raise_to(phases.peak());
    }

    progress.stage = "confirmation";
    let timer = Instant::now();
    let result = cohorts.finish()?;
    let audit_ms = milliseconds(timer);
    let model_wall_ms = milliseconds(model);
    let host_peak = host_memory::peak_resident_bytes()?;
    workload
        .resources
        .require_observed(host_peak, allocator.reserved_bytes)?;

    progress.stage = "output";
    report_result(progress, &result, period, workload.output, &request.folder)?;
    progress.fact("batches", json!(batches));
    let records = weather.records();
    let sum = |part: fn(&flexpart_gpu::simulation::weather::WeatherRecord) -> f64| -> f64 {
        records.iter().map(part).sum()
    };
    let batch_sum = |name: &str| -> f64 { batches.iter().filter_map(|b| b[name].as_f64()).sum() };
    progress.fact(
        "timing",
        json!({
            "model_wall_ms": model_wall_ms,
            "startup": {"context_ms": context_ms, "weather_pipelines_ms": preparer_ms},
            "stages_ms": {
                "weather": batch_sum("weather_ms"),
                "bracket_adoption": batch_sum("adoption_ms"),
                "transport_with_ledger_readback": batch_sum("transport_with_ledger_readback_ms"),
                "cohort_allocation": batch_sum("allocation_ms"),
                "confirmation_and_particle_readback": batch_sum("confirmation_and_particle_readback_ms"),
                "merged_audit": audit_ms},
            "weather_parts_ms": {
                "read_verify_decode": sum(|r| r.read_ms), "identity": sum(|r| r.identity_ms),
                "geometry": sum(|r| r.geometry_ms),
                "upload_encode_submit": sum(|r| r.upload_encode_submit_ms),
                "device_wait_and_status": sum(|r| r.device_wait_and_status_ms)}}),
    );
    progress.fact(
        "weather",
        json!({"file_class": "complete.grib", "preparations": records.len(),
            "cache": weather.cache_statistics(), "records": records,
            "provenance": weather.source().provenance(),
            "geometry_workers": weather.geometry_workers().used_for(grid.nx, grid.ny, shape.levels as usize),
            "heights_m_agl": weather.heights().await?}),
    );
    if let Some(statistics) = weather.lookahead_statistics() {
        let ahead: Vec<_> = records.iter().filter_map(|r| r.lookahead).collect();
        let worker_ms: f64 = ahead.iter().map(|time| time.worker_ms).sum();
        let wait_ms: f64 = ahead.iter().map(|time| time.wait_ms).sum();
        progress.fact(
            "weather_lookahead",
            json!({"statistics": statistics, "worker_ms": worker_ms, "wait_ms": wait_ms,
                "overlapped_ms": worker_ms - wait_ms}),
        );
    }
    if let Some(statistics) = weather.host_cache_statistics() {
        progress.fact(
            "weather_host_cache",
            json!({"statistics": statistics, "avoided_host_preparations": statistics.total.hits}),
        );
    }
    progress.fact(
        "memory",
        json!({"host_peak_resident_bytes": host_peak, "device_allocator_peak": allocator,
            "planned_host_peak_bytes": plan.host.batch_peak_bytes,
            "planned_device_peak_bytes": plan.gpu.batch_peak_bytes}),
    );
    progress.fact(
        "unmeasured",
        unmeasured(allocator.samples, request.observe_allocator),
    );
    Ok(())
}

/// Write the confirmed files and record population, work and ledger.
fn report_result(
    progress: &mut Progress,
    result: &CohortRunResult,
    period: Period,
    output: Output,
    folder: &Path,
) -> Result<()> {
    let allocation = result.admission.allocation();
    let lane = &allocation.releases[0].lanes[0];
    let population = Population::of(&result.ledger.steps, f64::from(lane.particle_mass_kg))?;
    ensure!(
        population.released == allocation.total_logical_particles,
        "the ledger does not contain the complete population"
    );
    let slots: u64 = result
        .batches
        .iter()
        .flat_map(|batch| &batch.cohorts)
        .map(|cohort| cohort.end - cohort.start)
        .sum();
    let intervals = period.intervals();
    let boundaries = result.ledger.steps.len() as u64;
    let cohorts: u64 = result.batches.iter().map(|b| b.cohorts.len() as u64).sum();
    progress.fact(
        "particle_steps",
        json!({"transport_intervals": intervals,
            "logical": allocation.total_logical_particles * intervals,
            "active": population.active_by_interval.iter().sum::<u64>(),
            // Without compaction every step runs over all slots of a cohort.
            "dispatched": slots * intervals}),
    );
    progress.fact(
        "cohort_execution",
        json!({"cohorts": cohorts, "batches": result.batches.len(),
            "completed_batches": result.batches,
            "adopted_brackets": result.batches.iter().map(|b| b.adopted_brackets).sum::<u64>(),
            "ledger_readbacks": cohorts * boundaries}),
    );
    // The file has the bytes that the mode `cohorts` hashes, so both digests can be compared.
    let ledger = serde_json::to_vec(&result.ledger)?;
    fs::write(folder.join("ledger.json"), &ledger)?;
    progress.fact(
        "ledger",
        json!({"state": "PASS", "file": "ledger.json", "sha256": sha256_hex(&ledger),
            "boundaries": boundaries, "terminal": result.balances.last()}),
    );
    if output == Output::FinalParticles {
        let live = result.particles.iter().filter(|p| p.is_active()).count() as u64;
        ensure!(
            live == population.final_active,
            "the final particles and the ledger count differently"
        );
        let path = folder.join("particles.bin");
        let (file, sha256) = write_checkpoint(&result.particles, &path)?;
        // The scheduler returns particles of a confirmed run only.
        fs::rename(file.provisional_path(), &path)?;
        progress.fact(
            "final_particles",
            json!({"file": "particles.bin", "sha256": sha256, "epoch_s": period.end}),
        );
    }
    progress.fact("population", json!(population));
    Ok(())
}

/// Metrics that a reader could expect, and why the receipt does not have them.
fn unmeasured(allocator_samples: usize, by_phase: bool) -> Value {
    let mut missing = json!({
        "wind_sampling_ms": "one device submission contains sampling and both Petterssen stages; it is part of transport_with_ledger_readback",
        "ledger_synchronization_ms": "the scheduler reads the ledger inside the step; it is part of transport_with_ledger_readback",
        "process_device_memory": "dedicated and shared memory of the process are visible from outside only; the allocator is sampled once per bracket and can miss a short peak",
        "file_cache": "whether the operating system had the weather files in memory is not known",
        "offline_preparation_ms": "download and flex_extract ran before this process and are in no time of this receipt",
        "source_revision": "the program is identified by executable_sha256",
    });
    if by_phase {
        missing["process_device_memory"] =
            json!("dedicated and shared memory of the process are visible from outside only");
        missing["undisturbed_times"] = json!("the allocator was read before every submission, so the times of this receipt are no timing evidence");
    }
    if allocator_samples == 0 {
        missing["device_allocator_peak"] = json!("this backend reports no allocator state");
    }
    missing
}

/// Plans for several memory classes (#664). Test builds only.
#[cfg(test)]
#[path = "memory_class_plans.rs"]
mod memory_class_plans;

/// One batch, so no cache: the point release of #573.
#[cfg(test)]
pub(super) const CANONICAL_POINT: &str = "fixtures/scale/deterministic-stage-b-point-v1.json";

/// One batch within the device budget of #663, in which overlapping uploads would need two.
#[cfg(test)]
pub(super) const CANONICAL_DEVICE_BUDGET: &str =
    "fixtures/scale/deterministic-stage-b-spread-device-budget-v1.json";

/// Three sequential batches: the spread release of #662.
#[cfg(test)]
pub(super) const CANONICAL_BATCHES: &str =
    "fixtures/scale/deterministic-stage-b-spread-batches-v1.json";

/// One batch: the accepted spread release of stage B.
#[cfg(test)]
pub(super) const CANONICAL_SPREAD: &str = "fixtures/scale/deterministic-stage-b-spread-v1.json";

#[cfg(test)]
mod tests {
    use super::*;

    const GIB: u64 = 1 << 30;

    fn declaration() -> Value {
        let text =
            fs::read("fixtures/scale/deterministic-stage-b-spread-v1.json").expect("workload");
        serde_json::from_slice(&text).expect("workload")
    }

    fn period(declaration: Value) -> Result<Period> {
        serde_json::from_value::<Workload>(declaration)?.period()
    }

    /// Stage B: 121 x 81 columns, 137 levels, nine analyses.
    const STAGE_B: WeatherShape = WeatherShape {
        nx: 121,
        ny: 81,
        levels: 137,
        horizon: 9,
        largest_file_bytes: 14_500_000,
    };
    const LIMITS: CohortDeviceLimits = CohortDeviceLimits {
        max_buffer_size: 2_147_483_647,
        max_storage_buffer_binding_size: 2_147_483_647,
        max_storage_buffers_per_shader_stage: 16,
        max_compute_workgroups_per_dimension: 65_535,
    };
    const RESOURCES: Resources = Resources {
        host_budget_bytes: 8 * GIB,
        host_reserve_bytes: GIB,
        gpu_budget_bytes: 2 * GIB,
        gpu_reserve_bytes: GIB / 2,
        weather_cache: None,
        partition: None,
    };

    fn planned(particles: u64, output: Output, resources: Resources) -> Result<CohortPlan> {
        planned_weather(particles, output, resources).map(|(plan, _)| plan)
    }

    fn planned_weather(
        particles: u64,
        output: Output,
        resources: Resources,
    ) -> Result<(CohortPlan, HostWeatherPlan)> {
        let order = TransportSamplingOrder::Slot;
        plan(LIMITS, &STAGE_B, particles, 96, output, &resources, order)
    }

    #[test]
    fn test_dataset_run_workload_is_complete_and_strict() {
        let accepted = period(declaration()).expect("committed workload");
        assert_eq!((accepted.intervals(), accepted.dt), (96, 900));
        for (pointer, value) in [
            ("/schema", json!("flexpart-gpu.m1-scale-workload.v1")),
            ("/id", json!("a,PARTICLES=1")),
            ("/output", json!("concentration")),
            ("/simulation/physics", json!("full")),
            ("/simulation/particles", json!(0)),
            ("/simulation/particles", json!(1.5)),
            ("/simulation/mass_kg", json!(0.0)),
            ("/simulation/dt_seconds", json!(0)),
            ("/simulation/dt_seconds", json!(7000)),
            ("/simulation/end_utc", json!("1994-10-23T18:00:00Z")),
            ("/simulation/end_utc", json!("1994-10-24 18:00")),
            ("/simulation/release/id", json!("")),
            (
                "/simulation/release/time_utc",
                json!("1994-10-23T18:01:00Z"),
            ),
            (
                "/simulation/release/time_utc",
                json!("1994-10-24T18:00:00Z"),
            ),
            ("/simulation/release/geometry", json!({"line": {}})),
            (
                "/resources/weather_cache",
                json!({"host_bytes": 0, "gpu_bytes": 1}),
            ),
            (
                "/resources/partition",
                json!({"max_cohort_particles": 1, "max_resident_cohorts": 0}),
            ),
        ] {
            let mut changed = declaration();
            *changed.pointer_mut(pointer).expect(pointer) = value.clone();
            assert!(period(changed).is_err(), "{pointer} {value}");
        }
        for parent in [
            "",
            "/simulation",
            "/simulation/release",
            "/simulation/release/geometry/spread",
            "/resources",
        ] {
            let mut changed = declaration();
            changed.pointer_mut(parent).expect(parent)["turbulence"] = json!(true);
            assert!(period(changed).is_err(), "unknown key in {parent}");
        }
    }

    #[test]
    fn test_dataset_run_plan_keeps_every_byte_within_the_budgets() {
        let automatic = planned(1_000_000, Output::LedgerOnly, RESOURCES).expect("plan");
        assert_eq!(automatic.cohort_count, 1);
        // One analysis of stage B needs 59.5 MB on the host (docs/weather-cache.md).
        assert_eq!(STAGE_B.analysis_host_bytes(), 59_511_672);
        assert!(automatic.host.shared_bytes > 3 * STAGE_B.analysis_host_bytes());
        // The winds of the first analysis stay, in addition to the bracket and the loading one.
        assert_eq!(automatic.meteorology.resident_analyses, 3);

        let large = planned(50_000_000, Output::LedgerOnly, RESOURCES).expect("ledger only");
        assert!(large.batch_count > 1);
        assert!(
            large.gpu.batch_peak_bytes <= RESOURCES.gpu_budget_bytes - RESOURCES.gpu_reserve_bytes
        );
        // The complete final population does not fit into the host budget and is refused.
        assert!(planned(50_000_000, Output::FinalParticles, RESOURCES).is_err());

        let tight = |change: fn(&mut Resources)| {
            let mut resources = RESOURCES;
            change(&mut resources);
            planned(1_000_000, Output::LedgerOnly, resources)
        };
        assert!(tight(|r| r.gpu_budget_bytes = 600_000_000).is_err());
        assert!(tight(|r| r.gpu_reserve_bytes = r.gpu_budget_bytes).is_err());
        assert!(tight(|r| r.host_budget_bytes = GIB + 200_000_000).is_err());
        let cache = |host_bytes, gpu_bytes| {
            Some(CacheBudget {
                host_bytes,
                gpu_bytes,
            })
        };
        let mut cached = RESOURCES;
        cached.weather_cache = cache(540_000_000, 147_600_000);
        let cached = planned(1_000_000, Output::LedgerOnly, cached).expect("cache");
        assert_eq!(cached.meteorology.cached_analyses, 5);
        assert_eq!(
            cached.host.batch_peak_bytes,
            automatic.host.batch_peak_bytes + 540_000_000
        );
        let mut oversized = RESOURCES;
        oversized.weather_cache = cache(7 * GIB, 147_600_000);
        assert!(planned(1_000_000, Output::LedgerOnly, oversized).is_err());
    }

    /// The canonical workloads have no option. Their plans admit what the registered runs of #573 and
    /// #662 had, with the partition of those runs. The removed keys of these runs are refused.
    #[test]
    fn test_dataset_run_canonical_workloads_admit_the_qualified_options() {
        let read = |path: &str| -> Value {
            serde_json::from_slice(&fs::read(path).expect(path)).expect(path)
        };
        let analysis = STAGE_B.analysis_host_bytes();
        for (path, registered, batches, entries) in [
            (
                CANONICAL_POINT,
                "fixtures/scale/deterministic-stage-b-point-573-lookahead-v1.json",
                1,
                0,
            ),
            (
                CANONICAL_BATCHES,
                "fixtures/scale/deterministic-stage-b-spread-662-both-v1.json",
                3,
                9,
            ),
        ] {
            let found = read(path);
            let workload: Workload = serde_json::from_value(found.clone()).expect(path);
            assert_eq!(workload.period().expect(path).intervals(), 96);
            let (plan, weather) =
                planned_weather(1_000_000, workload.output, workload.resources).expect(path);
            assert_eq!(plan.batch_count, batches, "{path}");
            assert_eq!(weather.lookahead.host_bytes, analysis, "{path}");
            assert_eq!(weather.lookahead.expected_analyses, 7, "{path}");
            assert_eq!(weather.host_cache.entries, entries, "{path}");
            assert_eq!(weather.host_cache.host_bytes, entries * analysis, "{path}");

            let mut registered = read(registered);
            let old = serde_json::from_value::<Workload>(registered.clone()).err();
            let old = old.expect("a removed key").to_string();
            assert!(old.contains("unknown field `weather_"), "{old}");
            let resources = registered["resources"].as_object_mut().expect("resources");
            assert!(resources.remove("weather_lookahead").is_some());
            assert_eq!(
                resources.remove("weather_host_cache").is_some(),
                entries > 0
            );
            registered["id"] = found["id"].clone();
            assert_eq!(found, registered, "{path}");
        }
    }

    /// Facts of a canonical workload on the adapter of the measurements.
    fn facts_of(workload: &Workload) -> TransportRunFacts {
        let adapter = json!({"name": "NVIDIA GeForce MX150", "backend": "vulkan",
            "device_type": "discrete_gpu", "vendor_id": 0x10de, "device_id": 0x1c90,
            "driver": "NVIDIA", "driver_info": "582.42", "adapter_class": "hardware_gpu",
            "software_fallback_requested": false});
        let grid = GridDomain {
            xlon0: -10.0,
            ylat0: 40.0,
            dx: 0.25,
            dy: 0.25,
            nx: 121,
            ny: 81,
        };
        run_facts(
            serde_json::from_value(adapter).expect("adapter"),
            &workload.simulation,
            workload.period().expect("period"),
            &STAGE_B,
            grid,
        )
        .expect("facts")
    }

    /// The order of the sampler follows from the run (#618): the cell index order for the accepted
    /// spread release, the direct one in three batches, where its buffers would need a second cohort,
    /// for the point release and on every other adapter. It changes nothing else in the plan.
    #[test]
    fn test_dataset_run_order_follows_from_the_run() {
        use TransportSamplingOrder::{CellIndex, Slot};
        for (path, effective, reason, added) in [
            (CANONICAL_SPREAD, CellIndex, "qualified", 4_040_260),
            (CANONICAL_BATCHES, Slot, "one cohort only", 0),
            (CANONICAL_DEVICE_BUDGET, Slot, "need a second cohort", 0),
            (CANONICAL_POINT, Slot, "release box", 0),
        ] {
            let bytes = fs::read(path).expect(path);
            let workload: Workload = serde_json::from_slice(&bytes).expect(path);
            let decide = |facts: &TransportRunFacts| {
                let resources = &workload.resources;
                plan_with_order(LIMITS, &STAGE_B, facts, workload.output, resources).expect(path)
            };
            let mut facts = facts_of(&workload);
            let (plan, weather, order) = decide(&facts);
            assert_eq!(order.effective, effective, "{path}: {}", order.reason);
            assert!(order.reason.contains(reason), "{path}: {}", order.reason);
            facts.adapter.device_id += 1;
            let (direct, direct_weather, order) = decide(&facts);
            assert_eq!(order.effective, Slot, "{path}");
            assert!(order.reason.contains("adapter"), "{path}: {}", order.reason);
            let peaks = [&plan, &direct].map(|plan| plan.gpu.batch_peak_bytes);
            assert_eq!(peaks[0] - peaks[1], added, "{path}");
            assert_eq!(plan.cohort_capacity, direct.cohort_capacity, "{path}");
            assert_eq!(plan.batch_count, direct.batch_count, "{path}");
            assert_eq!(plan.host, direct.host, "{path}");
            assert_eq!(weather, direct_weather, "{path}");
        }
    }

    /// The registered indexed arm of #618 had the removed key. It is refused, and without the key it is
    /// the accepted workload.
    #[test]
    fn test_dataset_run_registered_arm_of_618_is_refused() {
        let path = "fixtures/scale/deterministic-stage-b-spread-618-cell-index-v1.json";
        let mut indexed: Value = serde_json::from_slice(&fs::read(path).expect(path)).expect(path);
        let old = serde_json::from_value::<Workload>(indexed.clone()).err();
        let old = old.expect("a removed key").to_string();
        assert!(old.contains("unknown field `transport_order`"), "{old}");
        let resources = indexed["resources"].as_object_mut().expect("resources");
        let removed = resources.remove("transport_order");
        assert_eq!(removed, Some(json!("cell_index")));
        let direct = declaration();
        indexed["id"] = direct["id"].clone();
        assert_eq!(indexed, direct);
    }

    /// Calculated plans of the host cache for Europe in docs/weather-cache.md. No run.
    #[test]
    fn test_dataset_run_host_cache_plans_for_europe() {
        const EUROPE: WeatherShape = WeatherShape {
            nx: 281,
            ny: 169,
            levels: 137,
            horizon: 17,
            largest_file_bytes: 66_759_798,
        };
        const ENTRY: u64 = 288_353_208;
        /// Planned host peak without a cache. The accepted run of #613 had smaller cohorts and
        /// 2,146,891,062 bytes.
        const WITHOUT_CACHE: u64 = 2_401_119_334;
        assert_eq!(EUROPE.analysis_host_bytes(), ENTRY);
        for (host_budget_bytes, affordable) in [
            (8_000_000_000, 15),
            (12_000_000_000, 29),
            (16_000_000_000, 42),
        ] {
            // Budgets of #613 with another host budget.
            let resources = Resources {
                host_budget_bytes,
                host_reserve_bytes: 1_200_000_000,
                gpu_budget_bytes: 2_147_483_648,
                gpu_reserve_bytes: 429_496_730,
                weather_cache: None,
                partition: None,
            };
            for horizon in [17, 169] {
                let shape = WeatherShape { horizon, ..EUROPE };
                let output = Output::LedgerOnly;
                let order = TransportSamplingOrder::Slot;
                let (plan, weather) =
                    plan(LIMITS, &shape, 50_000_000, 192, output, &resources, order).expect("plan");
                let entries = affordable.min(u64::from(horizon));
                println!(
                    "HOST-CACHE-662 budget {host_budget_bytes}, horizon {horizon}: {} batches, {} bytes",
                    plan.batch_count, plan.host.batch_peak_bytes
                );
                // The cache takes nothing from the particles.
                assert_eq!(plan.batch_count, 23);
                assert_eq!(plan.cohort_capacity, 2_269_112);
                assert_eq!(plan.gpu.batch_peak_bytes, 1_717_986_900);
                assert_eq!(plan.host.batch_peak_bytes, WITHOUT_CACHE + entries * ENTRY);
                assert_eq!(weather.lookahead.host_bytes, ENTRY);
                assert_eq!(weather.host_cache.entries, entries);
                assert_eq!(weather.free_before_cache_bytes / ENTRY, affordable);
            }
        }
    }

    #[test]
    fn test_dataset_run_partition_only_lowers_the_automatic_plan() {
        let partitioned = |cohort, resident| {
            let mut resources = RESOURCES;
            resources.partition = Some(Partition {
                max_cohort_particles: cohort,
                max_resident_cohorts: resident,
            });
            planned(1_000_000, Output::LedgerOnly, resources)
        };
        for (cohort, resident, sizes) in [
            (400_000, 1, vec![1, 1, 1]),
            (400_000, 3, vec![3]),
            (1000, 1, vec![1; 1000]),
            (2_000_000, 5, vec![1]),
        ] {
            let plan = partitioned(cohort, resident).expect("partition");
            let batches: Vec<_> = (0..plan.batch_count)
                .map(|batch| plan.batch(batch).expect("batch"))
                .map(|batch| batch.end - batch.start)
                .collect();
            assert_eq!(batches, sizes, "{cohort} {resident}");
            assert!(
                plan.gpu.batch_peak_bytes
                    <= RESOURCES.gpu_budget_bytes - RESOURCES.gpu_reserve_bytes
            );
        }
        // Several small cohorts are below the size of the weather buffers.
        assert!(partitioned(1000, 2).is_err());
        let mut small = RESOURCES;
        small.gpu_budget_bytes = GIB;
        small.partition = Some(Partition {
            max_cohort_particles: 1_000_000,
            max_resident_cohorts: 1,
        });
        assert!(planned(1_000_000, Output::LedgerOnly, small).is_err());
    }

    /// The plan of the batch loop, and the one that would add the uploads of a release and of a
    /// preparation. Both are plans of the same request.
    fn canonical_and_overlapping(resources: &Resources) -> [CohortPlan; 2] {
        let output = Output::LedgerOnly;
        let request = plan_request(LIMITS, &STAGE_B, 1_000_000, 96, output, resources, 0);
        let canonical = request.expect("request");
        let mut overlapping = canonical;
        overlapping.meteorology.preparation_between_steps = false;
        [canonical, overlapping].map(|r| cohort_plan(&r, resources).expect("plan"))
    }

    /// Every plan of the runner uses the lifetimes of its batch loop. This changes the device peak only:
    /// a declared partition keeps its cohorts, and host, reserve and resident analyses stay.
    #[test]
    fn test_dataset_run_plan_uses_the_lifetimes_of_the_batch_loop() {
        for (cohort, resident) in [(400_000, 1), (400_000, 2), (400_000, 3), (230_000, 2)] {
            let resources = Resources {
                partition: Some(Partition {
                    max_cohort_particles: cohort,
                    max_resident_cohorts: resident,
                }),
                ..RESOURCES
            };
            let plans = canonical_and_overlapping(&resources);
            let batches = plans.each_ref().map(|plan| {
                (0..plan.batch_count)
                    .map(|index| plan.batch(index).expect("batch"))
                    .collect::<Vec<_>>()
            });
            assert_eq!(batches[0], batches[1], "{cohort} {resident}");
            assert!(plans.iter().all(|plan| plan.cohort_capacity == cohort));
            assert_eq!(plans[0].host, plans[1].host);
            let [budget, larger] = plans
                .each_ref()
                .map(|plan| plan.gpu.configured_bytes.expect("budget"));
            let peak = plans[0].gpu.batch_peak_bytes;
            // The smaller last cohort leaves a part of the budget free if it is in the only batch.
            assert!(budget >= peak + RESOURCES.gpu_reserve_bytes);
            if cohort * resident <= 1_000_000 {
                assert_eq!(budget, peak + RESOURCES.gpu_reserve_bytes);
            }
            // The sum of the parts of the report is the budget for overlapping uploads only.
            let gpu = &plans[1].gpu;
            let parts = gpu.shared_bytes + resident * gpu.cohort_peak_bytes;
            assert_eq!(larger, parts + RESOURCES.gpu_reserve_bytes);
            assert!(budget < larger);
        }
        let [canonical, overlapping] = canonical_and_overlapping(&RESOURCES);
        assert!(canonical.meteorology.preparation_between_steps);
        // Fewer resident analyses are a hypothesis of their own (docs/cohort-resource-lifetimes.md).
        assert_eq!(canonical.meteorology.resident_analyses, 3);
        assert_eq!(canonical.host, overlapping.host);
        assert_eq!(canonical.gpu.reserve_bytes, RESOURCES.gpu_reserve_bytes);
        assert!(canonical.gpu.batch_peak_bytes < overlapping.gpu.batch_peak_bytes);
    }

    /// The canonical workload has the registered plan of the qualified arm of #663 without its key.
    /// With overlapping uploads the same budget admits the two batches of the other arm.
    #[test]
    fn test_dataset_run_device_budget_admits_the_qualified_plan() {
        let read = |path: &str| -> Value {
            serde_json::from_slice(&fs::read(path).expect(path)).expect(path)
        };
        let found = read(CANONICAL_DEVICE_BUDGET);
        let workload: Workload = serde_json::from_value(found.clone()).expect("workload");
        assert_eq!(workload.period().expect("period").intervals(), 96);
        let (plan, weather) =
            planned_weather(1_000_000, workload.output, workload.resources).expect("plan");
        assert_eq!((plan.cohort_count, plan.batch_count), (1, 1));
        assert_eq!(plan.gpu.batch_peak_bytes, 681_284_020);
        assert_eq!(weather.lookahead.expected_analyses, 7);
        // One batch uses nothing again.
        assert_eq!(weather.host_cache.entries, 0);
        let [canonical, overlapping] = canonical_and_overlapping(&workload.resources);
        assert_eq!(canonical.gpu, plan.gpu);
        assert_eq!(
            (overlapping.cohort_capacity, overlapping.batch_count),
            (895_382, 2)
        );
        assert_eq!(overlapping.gpu.batch_peak_bytes, 681_999_928);

        let arm = "fixtures/scale/deterministic-stage-b-spread-663-phase-aware-v1.json";
        let mut registered = read(arm);
        let refused = serde_json::from_value::<Workload>(registered.clone()).err();
        let refused = refused.expect("a removed key").to_string();
        assert!(
            refused.contains("unknown field `preparation_between_steps`"),
            "{refused}"
        );
        let resources = registered["resources"].as_object_mut().expect("resources");
        assert_eq!(
            resources.remove("preparation_between_steps"),
            Some(json!(true))
        );
        registered["id"] = found["id"].clone();
        assert_eq!(found, registered);
    }

    #[test]
    fn test_dataset_run_refuses_memory_that_the_computer_does_not_have() {
        let memory = PhysicalMemory {
            total_bytes: 16 * GIB,
            available_bytes: 4 * GIB,
        };
        assert!(RESOURCES.require_host(memory, 4 * GIB).is_ok());
        assert!(RESOURCES.require_host(memory, 4 * GIB + 1).is_err());
        let small = PhysicalMemory {
            total_bytes: 8 * GIB - 1,
            ..memory
        };
        assert!(RESOURCES.require_host(small, 1).is_err());
        assert!(RESOURCES.require_observed(8 * GIB, 2 * GIB).is_ok());
        assert!(RESOURCES.require_observed(8 * GIB + 1, 0).is_err());
        assert!(RESOURCES.require_observed(0, 2 * GIB + 1).is_err());
    }

    #[test]
    fn test_dataset_run_population_follows_from_the_exact_ledger() {
        let mass = f64::from(0.1_f32);
        let row = |phase, transfer: f64, airborne: f64| json!({"phase": phase, "transfer_kg": transfer * mass, "airborne_kg": airborne * mass});
        let step = |time: u64, rows: Vec<Value>| -> LedgerStep {
            serde_json::from_value(json!({"time_seconds": time, "species": [rows]})).expect("step")
        };
        let steps = [
            step(
                0,
                vec![
                    row("release", 50e6, 50e6),
                    row("sample", 0.0, 50e6),
                    row("horizontal_exit", 1.0, 49_999_999.0),
                ],
            ),
            step(
                900,
                vec![
                    row("release", 0.0, 49_999_999.0),
                    row("sample", 0.0, 49_999_999.0),
                    row("horizontal_exit", 9.0, 49_999_990.0),
                ],
            ),
            step(
                1800,
                vec![
                    row("release", 0.0, 49_999_990.0),
                    row("sample", 0.0, 49_999_990.0),
                ],
            ),
        ];
        let population = Population::of(&steps, mass).expect("population");
        assert_eq!(population.active_by_interval, [50_000_000, 49_999_999]);
        assert_eq!(population.exits_by_interval, [1, 9]);
        assert_eq!(
            (population.released, population.final_active),
            (50_000_000, 49_999_990)
        );
        assert!(
            Population::of(&steps[..2], mass).is_err(),
            "no closing boundary"
        );
        assert!(Population::of(&steps, mass * 1.5).is_err(), "another mass");
    }
}
