//! A declared deterministic simulation on any verified prepared dataset (#612).
//!
//! The modes `plan` and `simulate` take a workload and the `dataset.json` of #578. They need no
//! `preparation.json` and no `member.f32`. This module declares, plans and reports. Weather, release,
//! cohorts, ledger and cache are the production components that the mode `cohorts` also uses, and both
//! go through [`run_batches`]. `docs/dataset-simulations.md` owns the format and the memory policy.
//!
//! `receipt.json` is written last, and only for a run that [`CohortRun::finish`] has confirmed. Every
//! error leaves `failure.json`. A process that a panic or the system ends leaves no report.

use super::{
    cohorts::{run_batches, AllocatorObserver, AllocatorPeak},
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
            CohortDeviceLimits, CohortPlan, CohortPlanRequest, CohortRunFeatures, HostMemory,
            MemoryBudget, MeteorologyResidency, SafetyMargin, BUFFER_POLICY_CEILING_BYTES,
        },
        cohorts::{CohortOutput, CohortRun, CohortRunResult, CohortRunSetup},
        weather::{
            PreparedDatasetSource, WeatherBracket, WeatherMemory, WeatherSource, WeatherStream,
        },
        ForwardTimeLoopConfig, ForwardTimeLoopMode, TransportSamplingOrder,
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
/// Analyses whose snapshot and geometry the host holds: the bracket and the one that loads, which
/// with a lookahead is there during the transport already.
const HOST_ANALYSES: u64 = 3;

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
    /// Absent or null: every analysis is read when its bracket is needed.
    #[serde(skip_serializing_if = "Option::is_none")]
    weather_lookahead: Option<HostBudget>,
    /// Absent or null: every batch reads and reconstructs all analyses that `weather_cache` has not.
    #[serde(skip_serializing_if = "Option::is_none")]
    weather_host_cache: Option<HostBudget>,
    /// Absent or false: the plan adds the uploads of a release and of a weather preparation. True: it
    /// uses that [`run_batches`] never lets them meet on the device (#663).
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    preparation_between_steps: bool,
    /// Absent or null: the transport sampler visits one slot after the other.
    #[serde(skip_serializing_if = "Option::is_none")]
    transport_order: Option<TransportOrder>,
    /// Absent or null: the automatic plan of #575.
    partition: Option<Partition>,
}

#[derive(Deserialize, Serialize, Clone, Copy)]
#[serde(deny_unknown_fields)]
struct CacheBudget {
    host_bytes: u64,
    gpu_bytes: u64,
}

/// Host memory for the one analysis that waits for its bracket (#573), or for the host data that stay
/// between the batches (#662).
#[derive(Deserialize, Serialize, Clone, Copy)]
#[serde(deny_unknown_fields)]
struct HostBudget {
    host_bytes: u64,
}

/// Another order of the transport sampler (#618). The driver admits it for stage B only.
#[derive(Deserialize, Serialize, Clone, Copy)]
#[serde(rename_all = "snake_case")]
enum TransportOrder {
    CellIndex,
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

    /// Host memory of the run that the planner cannot know [bytes].
    fn declared_host_bytes(&self, particles: u64, output: Output) -> u64 {
        let motion = (u64::from(self.levels) + 1) * self.columns() * VALUE_BYTES;
        let result = match output {
            Output::LedgerOnly => 0,
            // The result can move once to a buffer of twice its size. Then the file is formatted.
            Output::FinalParticles => particles * (3 * PARTICLE_BYTES + PARTICLE_FILE_BYTES),
        };
        HOST_ANALYSES * self.analysis_host_bytes() + motion + self.largest_file_bytes + result
    }

    fn residency(&self, resources: &Resources) -> Result<MeteorologyResidency> {
        let bracket = MeteorologyResidency::shared_bracket(self.nx, self.ny, self.levels + 1);
        let residency = MeteorologyResidency {
            // Each driver keeps U and V of the first analysis, so a third one can stay resident.
            resident_analyses: self
                .horizon
                .saturating_sub(1)
                .clamp(bracket.resident_analyses, bracket.resident_analyses + 1),
            ..bracket
        }
        .with_weather_cache(resources.cache(), self.horizon)?;
        Ok(if resources.preparation_between_steps {
            residency.with_preparation_between_steps()
        } else {
            residency
        })
    }
}

/// The automatic plan of #575 within the declared budgets, or a smaller partition of it.
fn plan(
    limits: CohortDeviceLimits,
    shape: &WeatherShape,
    particles: u64,
    intervals: u64,
    output: Output,
    resources: &Resources,
) -> Result<CohortPlan> {
    let needed = shape.analysis_host_bytes();
    for (name, budget) in [
        // The plan always contains the memory of this analysis.
        ("lookahead", resources.weather_lookahead),
        ("host cache", resources.weather_host_cache),
    ] {
        if let Some(HostBudget { host_bytes }) = budget {
            ensure!(
                host_bytes >= needed,
                "the {name} needs {needed} bytes on the host for one analysis, its budget is {host_bytes}"
            );
        }
    }
    let host_cache_bytes = resources.weather_host_cache.map_or(0, |b| b.host_bytes);
    let request = |particles, gpu_bytes, per_buffer_margin| -> Result<CohortPlanRequest> {
        Ok(CohortPlanRequest {
            logical_particles: particles,
            transport_intervals: intervals,
            features: CohortRunFeatures {
                sampling_order: resources.sampling_order(),
                ..CohortRunFeatures::DETERMINISTIC
            },
            meteorology: shape.residency(resources)?,
            device_limits: limits,
            per_buffer_margin,
            gpu_budget: MemoryBudget {
                configured_bytes: gpu_bytes,
                reserve: SafetyMargin::Bytes(resources.gpu_reserve_bytes),
            },
            host: HostMemory {
                declared_fixed_bytes: shape
                    .declared_host_bytes(u64::from(u32::try_from(particles)?), output)
                    .checked_add(host_cache_bytes)
                    .context("host cache budget")?,
                budget: Some(MemoryBudget {
                    configured_bytes: resources.host_budget_bytes,
                    reserve: SafetyMargin::Bytes(resources.host_reserve_bytes),
                }),
            },
        })
    };
    let margin = SafetyMargin::DEFAULT_PER_BUFFER;
    let automatic = CohortPlan::new(&request(particles, resources.gpu_budget_bytes, margin)?)?;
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
    let margin = if resident == 1 {
        margin
    } else {
        let allocation = BUFFER_POLICY_CEILING_BYTES.min(limits.max_buffer_size);
        let binding = allocation.min(limits.max_storage_buffer_binding_size);
        let above = binding.saturating_sub(cohort.saturating_mul(PARTICLE_BYTES));
        SafetyMargin::Bytes(above.max(allocation.div_ceil(20)))
    };
    // The peak of exactly these cohorts. A sum of the parts in the report would be larger if some of
    // them never meet, and would admit more cohorts.
    let together = cohort.checked_mul(resident).context("resident cohorts")?;
    let mut exact = request(together, resources.gpu_budget_bytes, margin)?;
    exact.host.budget = None;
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
    let plan = CohortPlan::new(&request(particles, gpu_bytes, margin)?)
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
    fn sampling_order(&self) -> TransportSamplingOrder {
        match self.transport_order {
            None => TransportSamplingOrder::Slot,
            Some(TransportOrder::CellIndex) => TransportSamplingOrder::CellIndex,
        }
    }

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
fn publish(path: &Path, report: &Value) -> Result<()> {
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
    if let Some(lookahead) = workload.resources.weather_lookahead {
        weather = weather.with_host_lookahead(lookahead.host_bytes);
    }
    if let Some(cache) = workload.resources.weather_host_cache {
        weather = weather.with_host_cache(cache.host_bytes);
    }
    let preparer_ms = milliseconds(timer);
    let shape = WeatherShape {
        nx: u32::try_from(grid.nx)?,
        ny: u32::try_from(grid.ny)?,
        levels,
        horizon: u32::try_from(weather.analyses_per_pass())?,
        largest_file_bytes,
    };
    let population = u64::from(simulation.particles);
    let plan = plan(
        (&ctx.device.limits()).into(),
        &shape,
        population,
        period.intervals(),
        workload.output,
        &workload.resources,
    )?;
    let physical = host_memory::physical()?;
    progress.fact("plan", json!(plan));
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
                transport_sampling_order: workload.resources.sampling_order(),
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

/// Device budget of both arms of the hardware check of #663 [bytes].
#[cfg(test)]
const GPU_BUDGET_663: u64 = 1_282_000_000;

/// Arms of the hardware comparison of #662: name, host cache, lookahead.
#[cfg(test)]
pub(super) const ARMS_662: [(&str, bool, bool); 4] = [
    ("reference", false, false),
    ("host-cache", true, false),
    ("lookahead", false, true),
    ("both", true, true),
];

/// Committed workload of such an arm.
#[cfg(test)]
pub(super) fn arm_662(arm: &str) -> String {
    format!("fixtures/scale/deterministic-stage-b-spread-662-{arm}-v1.json")
}

/// Workload of the indexed arm of #618. The direct arm is the accepted spread release of stage B.
#[cfg(test)]
pub(super) const INDEXED_ARM_618: &str =
    "fixtures/scale/deterministic-stage-b-spread-618-cell-index-v1.json";

/// Workloads with all options together (`docs/benchmarks/m2-hardware-campaign.md`): path, and whether
/// the plan is the phase-aware one.
#[cfg(test)]
pub(super) const COMBINED_ARMS: [(&str, bool); 2] = [
    (
        "fixtures/scale/deterministic-stage-b-spread-m2-combined-v1.json",
        false,
    ),
    (
        "fixtures/scale/deterministic-stage-b-spread-m2-combined-phase-aware-v1.json",
        true,
    ),
];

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
        weather_lookahead: None,
        weather_host_cache: None,
        preparation_between_steps: false,
        transport_order: None,
        partition: None,
    };

    fn planned(particles: u64, output: Output, resources: Resources) -> Result<CohortPlan> {
        plan(LIMITS, &STAGE_B, particles, 96, output, &resources)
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

        // The lookahead uses the memory of the loading analysis, which every plan contains.
        let ahead = |host_bytes| {
            let mut resources = RESOURCES;
            resources.weather_lookahead = Some(HostBudget { host_bytes });
            planned(1_000_000, Output::LedgerOnly, resources)
        };
        let needed = STAGE_B.analysis_host_bytes();
        assert_eq!(ahead(needed).expect("lookahead"), automatic);
        assert!(ahead(needed - 1).is_err());

        // The host cache adds its complete budget once and changes nothing on the device.
        let on_host = |host_bytes, lookahead: Option<u64>| {
            let mut resources = RESOURCES;
            resources.weather_host_cache = Some(HostBudget { host_bytes });
            resources.weather_lookahead = lookahead.map(|host_bytes| HostBudget { host_bytes });
            planned(1_000_000, Output::LedgerOnly, resources)
        };
        let cached = on_host(540_000_000, None).expect("host cache");
        assert_eq!(cached.gpu, automatic.gpu);
        assert_eq!(cached.meteorology, automatic.meteorology);
        assert_eq!(
            cached.host.batch_peak_bytes,
            automatic.host.batch_peak_bytes + 540_000_000
        );
        assert_eq!(on_host(540_000_000, Some(needed)).expect("both"), cached);
        for refused in [needed - 1, 7 * GIB, u64::MAX] {
            assert!(on_host(refused, None).is_err(), "{refused}");
        }
    }

    /// The four arms of the registered hardware comparison differ in the two options only. All have
    /// the three batches of the accepted sequential run of #612.
    #[test]
    fn test_dataset_run_arms_of_662_differ_in_the_host_options_only() {
        let read = |path: &str| -> Value {
            serde_json::from_slice(&fs::read(path).expect(path)).expect(path)
        };
        let baseline = declaration();
        let mut plans = Vec::new();
        for (arm, host_cache, lookahead) in ARMS_662 {
            let mut found = read(&arm_662(arm));
            assert_eq!(found["simulation"], baseline["simulation"], "{arm}");
            assert_eq!(found["output"], "final_particles", "{arm}");
            let workload: Workload = serde_json::from_value(found.clone()).expect(arm);
            assert_eq!(workload.period().expect(arm).intervals(), 96);
            let plan = planned(1_000_000, workload.output, workload.resources).expect(arm);
            assert_eq!((plan.batch_count, plan.cohort_count), (3, 3), "{arm}");
            assert_eq!(plan.cohort_capacity, 400_000, "{arm}");
            plans.push(plan.host.batch_peak_bytes - if host_cache { 540_000_000 } else { 0 });
            let resources = found["resources"].as_object_mut().expect("resources");
            let host_bytes = |entry: Option<Value>| entry.map(|entry| entry["host_bytes"].clone());
            let options = ["weather_host_cache", "weather_lookahead"];
            let options = options.map(|name| host_bytes(resources.remove(name)));
            let expected = [
                host_cache.then(|| json!(540_000_000)),
                lookahead.then(|| json!(60_000_000)),
            ];
            assert_eq!(options, expected, "{arm}");
            let mut others = baseline["resources"].clone();
            others["partition"] =
                json!({"max_cohort_particles": 400_000, "max_resident_cohorts": 1});
            assert_eq!(found["resources"], others, "{arm}");
        }
        assert!(plans.iter().all(|bytes| *bytes == plans[0]), "{plans:?}");
    }

    /// The indexed arm of #618 differs from the accepted workload in one key. Its plan has the same
    /// cohort and the buffers of the order.
    #[test]
    fn test_dataset_run_arms_of_618_differ_in_the_transport_order_only() {
        let direct = declaration();
        let read = fs::read(INDEXED_ARM_618).expect(INDEXED_ARM_618);
        let mut indexed: Value = serde_json::from_slice(&read).expect(INDEXED_ARM_618);
        let plans = [&direct, &indexed].map(|arm| {
            let arm: Workload = serde_json::from_value(arm.clone()).expect("workload");
            planned(1_000_000, arm.output, arm.resources).expect("plan")
        });
        assert_eq!(plans[1].cohort_capacity, 1_000_000);
        assert_eq!(
            plans[1].gpu.batch_peak_bytes - plans[0].gpu.batch_peak_bytes,
            4_040_260
        );
        assert_eq!(plans[1].host, plans[0].host);
        // The buffers live as long as the driver, so they count in both phases of the plan of #663.
        let phased = [&direct, &indexed].map(|arm| {
            let mut arm: Workload = serde_json::from_value(arm.clone()).expect("workload");
            arm.resources.preparation_between_steps = true;
            planned(1_000_000, arm.output, arm.resources).expect("plan")
        });
        assert_eq!(
            phased[1].gpu.batch_peak_bytes - phased[0].gpu.batch_peak_bytes,
            4_040_260
        );
        let resources = indexed["resources"].as_object_mut().expect("resources");
        assert_eq!(
            resources.remove("transport_order"),
            Some(json!("cell_index"))
        );
        indexed["id"] = direct["id"].clone();
        assert_eq!(indexed, direct);

        // A larger population would need several cohorts and is not admitted.
        let mut indexed = RESOURCES;
        indexed.transport_order = Some(TransportOrder::CellIndex);
        assert!(planned(1_000_001, Output::LedgerOnly, indexed).is_err());
        assert!(serde_json::from_value::<TransportOrder>(json!("tile")).is_err());
    }

    /// The combined arms add the cell index order, and one of them the phase-aware plan, to the arm of
    /// #662 with host cache and lookahead. Partition and host plan stay the same.
    #[test]
    fn test_dataset_run_combined_arms_add_the_order_and_the_plan_only() {
        let read = |path: &str| -> Value {
            serde_json::from_slice(&fs::read(path).expect(path)).expect(path)
        };
        let both = read(&arm_662("both"));
        let plan = |arm: &Value| {
            let arm: Workload = serde_json::from_value(arm.clone()).expect("workload");
            planned(1_000_000, arm.output, arm.resources).expect("plan")
        };
        let expected = plan(&both);
        let peaks = COMBINED_ARMS.map(|(path, phase_aware)| {
            let mut arm = read(path);
            let found = plan(&arm);
            assert_eq!((found.batch_count, found.cohort_capacity), (3, 400_000));
            assert_eq!(found.host, expected.host, "{path}");
            let resources = arm["resources"].as_object_mut().expect("resources");
            let order = resources.remove("transport_order");
            assert_eq!(order, Some(json!("cell_index")), "{path}");
            let option = resources.remove("preparation_between_steps");
            assert_eq!(option, phase_aware.then_some(json!(true)), "{path}");
            arm["id"] = both["id"].clone();
            assert_eq!(arm, both, "{path}");
            found.gpu.batch_peak_bytes
        });
        // 400,000 slot numbers with two proof words, the cursors and the control words.
        assert_eq!(peaks[0] - expected.gpu.batch_peak_bytes, 1_640_260);
        assert!(peaks[1] < peaks[0]);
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
        /// Planned host peak of the accepted run of #613.
        const WITHOUT_CACHE: u64 = 2_146_891_062;
        assert_eq!(EUROPE.analysis_host_bytes(), ENTRY);
        for (host_budget_bytes, entries) in [
            (8_000_000_000, 16),
            (12_000_000_000, 30),
            (16_000_000_000, 43),
        ] {
            // Budgets of #613 with another host budget.
            let resources = |entries: u64| Resources {
                host_budget_bytes,
                host_reserve_bytes: 1_200_000_000,
                gpu_budget_bytes: 2_147_483_648,
                gpu_reserve_bytes: 429_496_730,
                weather_cache: None,
                weather_lookahead: Some(HostBudget { host_bytes: ENTRY }),
                weather_host_cache: Some(HostBudget {
                    host_bytes: entries * ENTRY,
                }),
                preparation_between_steps: false,
                transport_order: None,
                partition: None,
            };
            let europe = |shape: &WeatherShape, entries| {
                let resources = resources(entries);
                plan(
                    LIMITS,
                    shape,
                    50_000_000,
                    192,
                    Output::LedgerOnly,
                    &resources,
                )
            };
            for horizon in [17, 169] {
                let shape = WeatherShape { horizon, ..EUROPE };
                let plan = europe(&shape, entries).expect("plan");
                println!(
                    "HOST-CACHE-662 budget {host_budget_bytes}, horizon {horizon}: {} batches, {} bytes",
                    plan.batch_count, plan.host.batch_peak_bytes
                );
                // The batches of #613: the cache takes nothing from the particles.
                assert_eq!(plan.batch_count, 29);
                assert_eq!(plan.cohort_capacity, 1_756_555);
                assert_eq!(plan.host.batch_peak_bytes, WITHOUT_CACHE + entries * ENTRY);
                let larger = europe(&shape, entries + 1);
                assert!(!larger.is_ok_and(|plan| plan.batch_count == 29));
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

    /// The option changes the device plan only, and only if it is declared. A partition keeps its
    /// cohorts, and without the option the budget is the sum that the frozen runs had.
    #[test]
    fn test_dataset_run_phase_aware_plan_is_optional_and_keeps_partitions() {
        let plain = declaration();
        let written = |declared: &Value| {
            let workload: Workload = serde_json::from_value(declared.clone()).expect("workload");
            serde_json::to_value(workload.resources).expect("resources")
        };
        let mut declared = plain.clone();
        declared["resources"]["preparation_between_steps"] = json!(false);
        assert_eq!(written(&declared), written(&plain));
        assert_eq!(written(&plain).get("preparation_between_steps"), None);
        declared["resources"]["preparation_between_steps"] = json!(true);
        assert_eq!(written(&declared)["preparation_between_steps"], true);
        declared["resources"]["preparation_between_steps"] = json!("yes");
        assert!(period(declared).is_err());

        let both = |partition: Option<(u64, u64)>| {
            [false, true].map(|preparation_between_steps| {
                let resources = Resources {
                    preparation_between_steps,
                    partition: partition.map(|(cohort, resident)| Partition {
                        max_cohort_particles: cohort,
                        max_resident_cohorts: resident,
                    }),
                    ..RESOURCES
                };
                planned(1_000_000, Output::LedgerOnly, resources).expect("plan")
            })
        };
        for (cohort, resident) in [(400_000, 1), (400_000, 2), (400_000, 3), (230_000, 2)] {
            let plans = both(Some((cohort, resident)));
            let batches = plans.each_ref().map(|plan| {
                (0..plan.batch_count)
                    .map(|index| plan.batch(index).expect("batch"))
                    .collect::<Vec<_>>()
            });
            assert_eq!(batches[0], batches[1], "{cohort} {resident}");
            assert!(plans.iter().all(|plan| plan.cohort_capacity == cohort));
            assert_eq!(
                plans[0].host.batch_peak_bytes,
                plans[1].host.batch_peak_bytes
            );
            let gpu = plans.each_ref().map(|plan| &plan.gpu);
            let parts = gpu[0].shared_bytes + resident * gpu[0].cohort_peak_bytes;
            let budgets = gpu.map(|gpu| gpu.configured_bytes.expect("budget"));
            assert_eq!(budgets[0], parts + RESOURCES.gpu_reserve_bytes);
            assert!(budgets[1] < budgets[0]);
        }
        let [conservative, phased] = both(None);
        assert!(!conservative.meteorology.preparation_between_steps);
        assert!(phased.meteorology.preparation_between_steps);
        // Fewer resident analyses are a hypothesis of their own (docs/cohort-resource-lifetimes.md).
        assert_eq!(phased.meteorology.resident_analyses, 3);
        assert_eq!(phased.host, conservative.host);
        assert_eq!(phased.gpu.reserve_bytes, conservative.gpu.reserve_bytes);
    }

    /// The arms of the open hardware check of #663 differ in the option only: two batches without it,
    /// one with it, in the same budget and reserve.
    #[test]
    fn test_dataset_run_arms_of_663_differ_in_the_option_only() {
        let baseline = declaration();
        let plans = ["conservative", "phase-aware"].map(|arm| {
            let path = format!("fixtures/scale/deterministic-stage-b-spread-663-{arm}-v1.json");
            let mut found: Value = serde_json::from_slice(&fs::read(&path).expect(arm)).expect(arm);
            let workload: Workload = serde_json::from_value(found.clone()).expect(arm);
            assert_eq!(workload.period().expect(arm).intervals(), 96);
            let option = found["resources"]
                .as_object_mut()
                .expect("resources")
                .remove("preparation_between_steps");
            assert_eq!(option, (arm == "phase-aware").then_some(json!(true)));
            let mut expected = baseline.clone();
            expected["id"] = found["id"].clone();
            expected["resources"]["gpu_budget_bytes"] = json!(GPU_BUDGET_663);
            assert_eq!(found, expected, "{arm}");
            planned(1_000_000, workload.output, workload.resources).expect(arm)
        });
        for plan in &plans {
            println!(
                "PLAN-663 {} cohorts of {} in {} batches, device {} bytes, host {} bytes",
                plan.cohort_count,
                plan.cohort_capacity,
                plan.batch_count,
                plan.gpu.batch_peak_bytes,
                plan.host.batch_peak_bytes
            );
        }
        assert_eq!(plans.map(|plan| plan.batch_count), [2, 1]);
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
