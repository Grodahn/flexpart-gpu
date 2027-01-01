//! One realization of a revised PBL case on the canonical production route (#520, #151).
//!
//! The composition is that of `standard-run`: the regional dataset of the case, the weather stream with PBL
//! grids and air density, and `ForwardTimeLoopDriver::run_timestep`. With an observer the run also writes the
//! inputs that this route used, in the form of `schemas/resolved-inputs-v1.schema.json`.
//!
//! `fixtures/corpus/candidate-export-520-v1/registration.json` fixes what is exported. No number of the case
//! or of the original goes into the export, except the heights to sample. A run may add the heights of a
//! [`height_request`] to the registered ones. All files are written after the
//! complete run is confirmed. **Removal:** `docs/research/candidate-export-520.md`.

use super::{
    adapter_provenance, compute_metrics, end_timestamp, load_release_species,
    resolve_candidate_seed, validate_candidate_runner_support, ParticleRecord, ProcessContext,
    SeedOutput, BUDGET_CLOSURE_TOLERANCE_REL,
};
use anyhow::{anyhow, ensure, Context, Result};
use flexpart_gpu::{
    content_digest::sha256_hex,
    coords::GridDomain,
    gpu::{GpuAdapterEvidence, GpuContext},
    io::{prepared_flex_extract::SurfaceFluxes, TimeBoundsBehavior},
    meteorology::HorizontalGrid,
    particles::Particle,
    physics::VelocityToGridScale,
    simulation::{
        cohort_plan::{
            CohortPlan, CohortPlanRequest, CohortRunFeatures, HostMemory, MemoryBudget,
            MeteorologyResidency, SafetyMargin,
        },
        weather::{PreparedDatasetSource, WeatherStream},
        CanonicalMeteorologySlot, FieldRange, ForwardDepositionOperators, ForwardFieldSample,
        ForwardInputObservation, ForwardInputObserver, ForwardLaneObservation, ForwardStepForcing,
        ForwardTimeLoopConfig, ForwardTimeLoopDriver, ForwardTimeLoopMode,
        ForwardWeatherObservation, ForwardXDisplacementScaling, TransportSettlingConfig,
    },
    validation::{
        candidate_physics::CandidatePhysicsProfile,
        case::{DomainSpec, ValidationCaseManifest},
        mass_ledger::{MassLedger, MassLedgerSchema, SpeciesRequest},
    },
};
use serde::Deserialize;
use serde_json::{json, Map, Value};
use std::{
    collections::BTreeMap,
    fs,
    path::{Path, PathBuf},
    sync::Arc,
};

mod height_request;
use height_request::HeightRequest;

/// Route name in the seed file. Consumers of the diagnostic route refuse it.
const CANONICAL_PATH: &str = "canonical-forward-timestep";
const REGISTRATION: &str = "fixtures/corpus/candidate-export-520-v1/registration.json";
const RECEIPT_SCHEMA: &str = "flexpart-gpu.corpus-canonical-run.v1";
/// Sphere radius of the original grid conversion [m] (`par_mod.f90`, `r_earth`).
const EARTH_RADIUS_M: f32 = 6_371_000.0;
/// Device budget of a run with some thousand particles on 32 x 32 columns, and its reserve [bytes].
const GPU_BUDGET_BYTES: u64 = 500_000_000;
const GPU_RESERVE_BYTES: u64 = 50_000_000;
/// What the canonical route does instead of the entries of the profile that the case binds (#682).
const PROFILE_NOT_APPLIED: [(&str, &str); 4] = [
    ("time_bounds_behavior", "strict"),
    (
        "pbl_computation_options",
        "derivation of each analysis (#667)",
    ),
    ("synthetic_meteorology", "regional dataset of the case"),
    (
        "langevin.rho_grad_over_rho",
        "density pair at each particle (#625)",
    ),
];
const SURFACE: [&str; 4] = [
    "friction_velocity_m_s",
    "inv_obukhov_length_per_m",
    "convective_velocity_scale_m_s",
    "mixing_height_m",
];
const LEVELS: [&str; 5] = [
    "u_m_s",
    "v_m_s",
    "w_m_s",
    "air_density_kg_m3",
    "density_gradient_kg_m4",
];

/// Text of the files that decide what the export reads, as compiled into this program.
const COMPILED: [(&str, &str); 7] = [
    (
        "src/bin/corpus-run/canonical.rs",
        include_str!("canonical.rs"),
    ),
    (
        "src/bin/corpus-run/height_request.rs",
        include_str!("height_request.rs"),
    ),
    (
        "src/simulation/timeloop/forward/input_observer.rs",
        include_str!("../../simulation/timeloop/forward/input_observer.rs"),
    ),
    (
        "src/simulation/timeloop/forward/observation.rs",
        include_str!("../../simulation/timeloop/forward/observation.rs"),
    ),
    (
        "src/gpu/meteorology/start_wind.rs",
        include_str!("../../gpu/meteorology/start_wind.rs"),
    ),
    (
        "src/gpu/meteorology/shared_density_sample.rs",
        include_str!("../../gpu/meteorology/shared_density_sample.rs"),
    ),
    (
        "src/shaders/shared_height_wind_sample.wgsl",
        include_str!("../../shaders/shared_height_wind_sample.wgsl"),
    ),
];

/// Selection of one realization.
pub(super) struct Request<'a> {
    pub(super) case_id: &'a str,
    pub(super) case_text: &'a str,
    pub(super) manifest: &'a ValidationCaseManifest,
    pub(super) profile: &'a CandidatePhysicsProfile,
    pub(super) seed_index: u32,
    pub(super) weather: &'a Path,
    pub(super) out_dir: &'a Path,
    pub(super) is_observed: bool,
    /// Heights to observe beside the registered ones.
    pub(super) height_request: Option<&'a Path>,
}

#[derive(Deserialize)]
struct Registration {
    cases: BTreeMap<String, RegisteredCase>,
}

#[derive(Deserialize)]
struct RegisteredCase {
    case_sha256: String,
    dataset_id: String,
    dataset_sha256: String,
    sample_heights_m: Vec<f32>,
}

/// Hash of the text with LF line ends, as the evidence gate forms it.
fn text_sha256(text: &str) -> String {
    sha256_hex(text.replace("\r\n", "\n").as_bytes())
}

/// Revision of a checkout without changes in tracked files. Any other state describes no build.
fn clean_revision() -> Result<String> {
    let git = |arguments: &[&str]| -> Result<String> {
        let output = std::process::Command::new("git")
            .args(arguments)
            .current_dir(env!("CARGO_MANIFEST_DIR"))
            .output()
            .context("git")?;
        ensure!(output.status.success(), "git {arguments:?} failed");
        Ok(String::from_utf8(output.stdout)?.trim().to_string())
    };
    let changes = git(&["status", "--porcelain", "--untracked-files=no"])?;
    ensure!(
        changes.is_empty(),
        "the checkout has changed tracked files, so its revision does not describe this run"
    );
    git(&["rev-parse", "HEAD"])
}

/// Refuse a program that was built before the checkout got its present version of the export.
///
/// The program knows no revision of its build. The build has to follow the checkout for all other files.
fn require_current_build(root: &Path, compiled: &[(&str, &str)]) -> Result<()> {
    for (path, text) in compiled {
        let present = fs::read_to_string(root.join(path)).with_context(|| (*path).to_string())?;
        ensure!(
            text_sha256(&present) == text_sha256(text),
            "this program was built from another version of {path}"
        );
    }
    Ok(())
}

/// The dataset has exactly the declared grid of the case, as binary32 numbers.
#[allow(clippy::cast_possible_truncation)] // the case declares binary32 numbers
fn is_grid_of_case(grid: &HorizontalGrid, domain: &DomainSpec) -> bool {
    let numbers = [grid.dx_deg, grid.dy_deg, grid.xlon0_deg, grid.ylat0_deg];
    let declared = [
        domain.dx_deg,
        domain.dy_deg,
        domain.xlon0_deg,
        domain.ylat0_deg,
    ];
    [grid.nx, grid.ny] == [domain.nx as usize, domain.ny as usize]
        && numbers.map(|number| number as f32) == declared
}

/// Everything that is known before the first device resource.
struct Admission {
    source: PreparedDatasetSource,
    dataset: Value,
    heights_agl_m: Vec<f32>,
    registration_sha256: String,
    revision: String,
    executable_sha256: String,
}

impl Admission {
    fn of(request: &Request<'_>) -> Result<Self> {
        let root = Path::new(env!("CARGO_MANIFEST_DIR"));
        require_current_build(root, &COMPILED)?;
        let path = root.join(REGISTRATION);
        let text = fs::read_to_string(&path).with_context(|| path.display().to_string())?;
        let mut registration: Registration = serde_json::from_str(&text).context(REGISTRATION)?;
        let case_id = request.case_id;
        let case = registration
            .cases
            .remove(case_id)
            .with_context(|| format!("{case_id} has no registered canonical run"))?;
        ensure!(
            text_sha256(request.case_text) == case.case_sha256,
            "{case_id} is another version of the case than the registered one"
        );
        let source = PreparedDatasetSource::open(request.weather)?;
        let found = source.identity().context("dataset without identity")?;
        ensure!(
            found.id == case.dataset_id && found.dataset_sha256 == case.dataset_sha256,
            "{case_id} needs dataset {} {}, the manifest is {} {}",
            case.dataset_id,
            case.dataset_sha256,
            found.id,
            found.dataset_sha256
        );
        ensure!(
            is_grid_of_case(source.grid(), &request.manifest.domain),
            "the dataset has another grid than the case"
        );
        let fluxes = source
            .analyses()
            .iter()
            .map(|a| a.declaration.surface_fluxes);
        ensure!(
            fluxes.into_iter().all(|f| f == SurfaceFluxes::PointValues),
            "the dataset has no surface fluxes, which the PBL grids need"
        );
        let dataset = json!({"id": found.id, "dataset_sha256": found.dataset_sha256});
        Ok(Self {
            dataset,
            source,
            heights_agl_m: case.sample_heights_m,
            registration_sha256: text_sha256(&text),
            revision: clean_revision()?,
            executable_sha256: sha256_hex(&fs::read(std::env::current_exe()?)?),
        })
    }
}

/// Time of the run and its production settings.
struct Settings {
    config: ForwardTimeLoopConfig,
    start: i64,
    end: i64,
    steps: u32,
}

impl Settings {
    fn of(request: &Request<'_>, grid: &HorizontalGrid) -> Result<Self> {
        let manifest = request.manifest;
        let integration = &manifest.integration;
        ensure!(
            integration.dt_s.fract() == 0.0 && integration.total_s.fract() == 0.0,
            "integration dt_s/total_s must be whole seconds"
        );
        #[allow(clippy::cast_possible_truncation)] // whole seconds of a case
        let [dt, total] = [integration.dt_s as i64, integration.total_s as i64];
        ensure!(
            i64::from(integration.steps) * dt == total,
            "the steps of the case do not give its duration"
        );
        let (philox_key, initial_philox_counter) =
            resolve_candidate_seed(request.case_id, manifest, request.seed_index)
                .map_err(|error| anyhow!(error))?;
        #[allow(clippy::cast_possible_truncation)] // the case declares binary32 numbers
        let dy_deg = grid.dy_deg as f32;
        let start = super::parse_timestamp_seconds(&integration.start).map_err(|e| anyhow!(e))?;
        let config = ForwardTimeLoopConfig {
            transport_settling: Some(TransportSettlingConfig {
                species: vec![load_release_species(manifest).map_err(|e| anyhow!(e))?],
                ..TransportSettlingConfig::default()
            }),
            start_timestamp: integration.start.clone(),
            end_timestamp: end_timestamp(&integration.start, total).map_err(|e| anyhow!(e))?,
            timestep_seconds: dt,
            time_bounds_behavior: TimeBoundsBehavior::Strict,
            x_displacement_scaling: ForwardXDisplacementScaling::StageLocalLatitude,
            velocity_to_grid_scale: VelocityToGridScale {
                // windfields_mod.f90:547 uses binary32 for the regional Y conversion.
                y_grid_per_meter: 180.0 / (dy_deg * EARTH_RADIUS_M * std::f32::consts::PI),
                ..VelocityToGridScale::IDENTITY
            },
            deposition: ForwardDepositionOperators::NONE,
            langevin_vertical_substeps: request.profile.langevin.vertical_substeps_per_timestep,
            philox_key,
            initial_philox_counter,
            sync_particle_store_each_step: false,
            collect_deposition_probabilities_each_step: false,
            ..ForwardTimeLoopConfig::default()
        };
        Ok(Self {
            config,
            start,
            end: start + total,
            steps: integration.steps,
        })
    }
}

/// The memory plan, complete before the first buffer exists. The observer is part of it.
fn plan(
    ctx: &GpuContext,
    source: &PreparedDatasetSource,
    settings: &Settings,
    particles: u32,
    observed_heights: u32,
) -> Result<CohortPlan> {
    let interfaces = source.analyses()[0].declaration.hybrid_a_interface_pa.len();
    let [nx, ny] = [source.grid().nx, source.grid().ny].map(u32::try_from);
    // The common heights are the model levels and the ground, as many as the interfaces.
    let weather = MeteorologyResidency::shared_bracket(nx?, ny?, u32::try_from(interfaces)?);
    let features =
        CohortRunFeatures::of_run(&settings.config, ForwardTimeLoopMode::Standard, false);
    Ok(CohortPlan::new(&CohortPlanRequest {
        logical_particles: u64::from(particles),
        transport_intervals: u64::from(settings.steps),
        features: features.with_input_observer(observed_heights),
        meteorology: weather.with_pbl_surface().with_air_density(),
        device_limits: (&ctx.device.limits()).into(),
        per_buffer_margin: SafetyMargin::DEFAULT_PER_BUFFER,
        gpu_budget: MemoryBudget {
            configured_bytes: GPU_BUDGET_BYTES,
            reserve: SafetyMargin::Bytes(GPU_RESERVE_BYTES),
        },
        host: HostMemory::default(),
    })?)
}

/// What the observer found in a run.
struct Observed {
    weather: ForwardWeatherObservation,
    steps: Vec<ForwardInputObservation>,
    /// Released particles in the order of their release.
    released: Vec<Particle>,
    device_bytes: u64,
}

struct Outcome {
    particles: Vec<Particle>,
    ledger: MassLedger,
    counters: Vec<Value>,
    observed: Option<Observed>,
}

/// The time loop. It returns only after the device verdict of all steps and the audit of the ledger.
async fn simulate(
    ctx: &Arc<GpuContext>,
    source: PreparedDatasetSource,
    settings: &Settings,
    manifest: &ValidationCaseManifest,
    observed_heights_agl_m: Option<&[f32]>,
) -> Result<Outcome> {
    let species = settings
        .config
        .transport_settling
        .as_ref()
        .context("species")?;
    let species = species.species.clone();
    let release = manifest
        .normalize_release(&species)
        .map_err(|e| anyhow!("{e}"))?;
    let slots = usize::try_from(release.particle_count)?;
    let grid = source.grid().clone();
    let domain = GridDomain {
        xlon0: grid.xlon0_deg,
        ylat0: grid.ylat0_deg,
        dx: grid.dx_deg,
        dy: grid.dy_deg,
        nx: grid.nx,
        ny: grid.ny,
    };
    let mut driver = ForwardTimeLoopDriver::new_on_context(
        Arc::clone(ctx),
        settings.config.clone(),
        &[release],
        &species,
        domain,
        slots,
        ForwardTimeLoopMode::Standard,
    )
    .await?;
    let mut weather = WeatherStream::new(Arc::clone(ctx), source, settings.start, settings.end)
        .await?
        .with_pbl_surface()?
        .with_air_density()
        .await?;
    let observer = observed_heights_agl_m
        .map(|heights| ForwardInputObserver::new(ctx, &grid, slots, heights))
        .transpose()?;
    // No host value for the density drift: the driver samples the pair of each particle.
    let forcing = ForwardStepForcing::default();
    let (mut ledger, mut counters) = (Vec::new(), Vec::new());
    let mut observed: Option<Observed> = None;
    let bracket = weather
        .next_bracket()
        .await?
        .context("weather of the run")?;
    let mut slot = CanonicalMeteorologySlot::default();
    let prepared = driver.prepare_canonical_meteorology(bracket.canonical()?, &mut slot)?;
    let met = Arc::clone(prepared.resources());
    drop(prepared);
    while driver.has_remaining_steps() {
        let report = if let Some(observer) = &observer {
            let step = driver.run_timestep_observing_inputs(&met, &forcing, observer);
            let (report, observation) = step.await?;
            if observed.is_none() {
                observed = Some(Observed {
                    weather: driver.observe_weather(&met).await?,
                    steps: Vec::new(),
                    released: Vec::new(),
                    device_bytes: observer.device_bytes(),
                });
            }
            let observed = observed.as_mut().context("observation")?;
            observed.steps.extend(observation);
            observed
                .released
                .extend(driver.download_last_release().await?);
            report
        } else {
            driver.run_timestep(met.as_ref(), &forcing).await?
        };
        counters.push(json!(report.next_philox_counter));
        ledger.push(driver.download_mass_ledger_step().await?);
    }
    // The observation covers one bracket, and the cases have only one.
    ensure!(
        weather.next_bracket().await?.is_none(),
        "the run needs more than one bracket"
    );
    weather.require_complete()?;
    driver.finalize().await?;
    let ledger = MassLedger {
        schema: MassLedgerSchema::ForwardStableV1,
        species: vec![SpeciesRequest {
            id: species[0].name.clone(),
            requested_kg: f64::from(manifest.release.inventory.quantity_kg),
        }],
        sync_interval_seconds: settings.config.timestep_seconds.unsigned_abs(),
        end_seconds: (settings.end - settings.start).unsigned_abs(),
        steps: ledger,
    };
    ledger.audit()?;
    driver.sync_particle_store().await?;
    if let Some(observed) = &observed {
        ensure!(
            observed.steps.len() == settings.steps as usize,
            "{} of {} transport steps were observed",
            observed.steps.len(),
            settings.steps
        );
    }
    ensure!(
        observed.is_some() == observer.is_some(),
        "the observation is missing"
    );
    Ok(Outcome {
        particles: driver.particle_store().as_slice().to_vec(),
        ledger,
        counters,
        observed,
    })
}

/// Longitude or latitude [degrees] of a split coordinate, rounded once to binary32.
fn degrees(first: f64, spacing: f64, cell: i32, fraction: f32) -> f32 {
    #[allow(clippy::cast_possible_truncation)] // the registered form of a position
    let value = (first + (f64::from(cell) + f64::from(fraction)) * spacing) as f32;
    value
}

/// Hash of the words of all positions of one step, in slot order.
fn positions_sha256(lanes: &[ForwardLaneObservation]) -> String {
    let words = lanes.iter().flat_map(|lane| {
        let [x, y] = lane.cells_xy.map(i32::cast_unsigned);
        let [along_x, along_y] = lane.fractions_xy.map(f32::to_bits);
        let slot = u32::try_from(lane.slot).expect("a slot is a lane of the device");
        [slot, x, y, along_x, along_y, lane.height_agl_m.to_bits()]
    });
    let bytes: Vec<u8> = words.flat_map(u32::to_le_bytes).collect();
    sha256_hex(&bytes)
}

/// Smallest and largest number, in the order of the document.
fn extent(values: impl Iterator<Item = f32>) -> [f64; 2] {
    let start = [f64::INFINITY, f64::NEG_INFINITY];
    values.map(f64::from).fold(start, |[low, high], value| {
        [low.min(value), high.max(value)]
    })
}

/// Numbers of the device as binary64, which is exact.
fn exact(values: &[f32]) -> Vec<f64> {
    values.iter().copied().map(f64::from).collect()
}

fn ranges(names: &[&str], fields: &[FieldRange]) -> Map<String, Value> {
    let entry = |field: &FieldRange| json!({"cells": field.cells, "min": exact(&field.min), "max": exact(&field.max)});
    names
        .iter()
        .zip(fields)
        .map(|(name, field)| ((*name).to_string(), entry(field)))
        .collect()
}

fn sample(sample: &ForwardFieldSample) -> Value {
    let [u, v, w] = sample.wind_m_s.map(f64::from);
    json!({"height_m": f64::from(sample.height_agl_m), "u_m_s": u, "v_m_s": v, "w_m_s": w,
        "air_density_kg_m3": f64::from(sample.air_density_kg_m3),
        "density_gradient_kg_m4": f64::from(sample.density_gradient_kg_m4)})
}

/// Positions of all particles at the start of each step and at the end of the run.
fn particle_extent(observed: &Observed, last: &[Particle], grid: &HorizontalGrid) -> Value {
    let lanes = || observed.steps.iter().flat_map(|step| &step.lanes);
    let last = || last.iter().filter(|particle| particle.is_active());
    let lon = |cell, fraction| degrees(grid.xlon0_deg, grid.dx_deg, cell, fraction);
    let lat = |cell, fraction| degrees(grid.ylat0_deg, grid.dy_deg, cell, fraction);
    let lons = lanes().map(|p| lon(p.cells_xy[0], p.fractions_xy[0]));
    let lats = lanes().map(|p| lat(p.cells_xy[1], p.fractions_xy[1]));
    let heights = lanes().map(|p| p.height_agl_m);
    // A particle that is missing at one time makes the count too small.
    let count = observed.steps.iter().map(|step| step.lanes.len()).min();
    json!({"count": count.unwrap_or(0).min(last().count()),
        "lon_deg": extent(lons.chain(last().map(|p| lon(p.cell_x, p.pos_x)))),
        "lat_deg": extent(lats.chain(last().map(|p| lat(p.cell_y, p.pos_y)))),
        "height_m": extent(heights.chain(last().map(|p| p.pos_z)))})
}

/// One document of `resolved-inputs-v1` for each step. They differ in the samples only.
fn documents(
    observed: &Observed,
    last: &[Particle],
    request: &Request<'_>,
    grid: &HorizontalGrid,
    [start, execution]: [&Value; 2],
) -> Result<Vec<Value>> {
    let start = start.as_i64().context("start of the run")?;
    let weather = &observed.weather;
    let velocities = observed
        .released
        .iter()
        .map(|p| [p.turb_u, p.turb_v, p.turb_w]);
    let velocities: Vec<u8> = velocities.flatten().flat_map(f32::to_le_bytes).collect();
    let domain = &request.manifest.domain;
    let base = json!({"schema": "flexpart-gpu.resolved-inputs.v1", "side": "candidate",
        "case_id": request.case_id, "case_sha256": text_sha256(request.case_text),
        "execution": execution,
        // Equal to the grid of the dataset, which the admission has checked.
        "grid": {"nx": grid.nx, "ny": grid.ny,
            "dx_deg": f64::from(domain.dx_deg), "dy_deg": f64::from(domain.dy_deg),
            "xlon0_deg": f64::from(domain.xlon0_deg), "ylat0_deg": f64::from(domain.ylat0_deg),
            "horizontal_ref": domain.horizontal_ref},
        "model_heights_m": exact(&weather.model_heights_agl_m),
        "analysis_times_s": weather.analysis_epoch_seconds.map(|time| time - start),
        "surface": ranges(&SURFACE, &weather.surface),
        "levels": ranges(&LEVELS, &weather.levels),
        "particles": particle_extent(observed, last, grid),
        "release_state": {"count": observed.released.len(),
            "turbulent_velocity_sha256": sha256_hex(&velocities)}});
    observed
        .steps
        .iter()
        .map(|step| {
            ensure!(
                step.grid == *grid && step.wind_model_heights_agl_m == weather.model_heights_agl_m,
                "a step used another grid or other heights than the observed weather"
            );
            let mut document = base.clone();
            document["samples"] = step.samples.iter().map(sample).collect();
            Ok(document)
        })
        .collect()
}

fn seed_output(
    request: &Request<'_>,
    settings: &Settings,
    particles: &[Particle],
    grid: &HorizontalGrid,
    ctx: &GpuContext,
    revision: &str,
) -> Result<SeedOutput> {
    let records: Vec<_> = particles
        .iter()
        .filter(|particle| particle.is_active())
        .map(|particle| ParticleRecord {
            lon_deg: particle.grid_x() * grid.dx_deg + grid.xlon0_deg,
            lat_deg: particle.grid_y() * grid.dy_deg + grid.ylat0_deg,
            z_m: f64::from(particle.pos_z),
            mass_kg: f64::from(particle.mass[0]),
        })
        .collect();
    ensure!(!records.is_empty(), "no active particles after the run");
    let mass = f64::from(request.manifest.release.inventory.quantity_kg);
    let metrics = compute_metrics(&records, mass, grid.xlon0_deg, grid.ylat0_deg);
    let closure = (metrics.total_mass_kg - mass).abs() / mass;
    let is_closed = closure <= BUDGET_CLOSURE_TOLERANCE_REL;
    Ok(SeedOutput {
        case_id: request.case_id.to_string(),
        execution_path: CANONICAL_PATH,
        seed_index: request.seed_index,
        philox_key: settings.config.philox_key,
        philox_counter: settings.config.initial_philox_counter,
        logical_particle_rng_addressing: Some(flexpart_gpu::physics::LOGICAL_PHILOX_ADDRESSING_V1),
        adapter: adapter_provenance(ctx),
        is_software_adapter: ctx.is_software_adapter(),
        candidate_revision: revision.to_string(),
        particle_count: particles.len(),
        active_particles: records.len(),
        particles: records,
        metrics,
        deposited_dry_kg: 0.0,
        deposited_wet_kg: 0.0,
        budget_closure_rel_error: closure,
        budget_status: if is_closed { "closed" } else { "open" }.to_string(),
    })
}

/// Run the realization and write its files into the new folder `out_dir/<case>`.
pub(super) fn run(context: &ProcessContext, request: &Request<'_>) -> Result<PathBuf> {
    validate_candidate_runner_support(request.case_id, request.manifest).map_err(|e| anyhow!(e))?;
    let folder = request.out_dir.join(request.case_id);
    ensure!(
        !folder.exists(),
        "{} exists; an export needs a new folder",
        folder.display()
    );
    let added = request
        .height_request
        .map(HeightRequest::read)
        .transpose()?;
    let admission = Admission::of(request)?;
    let grid = admission.source.grid().clone();
    let settings = Settings::of(request, &grid)?;
    let particles = request.manifest.release.particle_count;
    let ctx = context.get().map_err(|error| anyhow!(error))?;
    let profile_path = &request.manifest.candidate_physics_profile.manifest_path;
    let profile = fs::read_to_string(Path::new(env!("CARGO_MANIFEST_DIR")).join(profile_path))?;
    let profile_sha256 = text_sha256(&profile);
    let adapter = json!(GpuAdapterEvidence::from_context(&ctx));
    let execution = json!({"program": "corpus-run", "revision": admission.revision,
        "executable_sha256": admission.executable_sha256, "runtime_adapter": adapter_provenance(&ctx),
        "physics_profile_sha256": profile_sha256});
    let mut heights_agl_m = admission.heights_agl_m;
    if let Some(added) = &added {
        let identity = [
            ("case_id", json!(request.case_id)),
            ("case_sha256", json!(text_sha256(request.case_text))),
            ("seed_index", json!(request.seed_index)),
            ("dataset", admission.dataset.clone()),
            (
                "export_registration_sha256",
                json!(admission.registration_sha256),
            ),
            ("execution", execution.clone()),
            ("adapter", adapter.clone()),
        ];
        heights_agl_m = added.admit(&identity, &heights_agl_m)?;
    }
    let heights = request.is_observed.then_some(&heights_agl_m[..]);
    let observed_heights = u32::try_from(heights.map_or(0, <[f32]>::len))?;
    let plan = plan(
        &ctx,
        &admission.source,
        &settings,
        particles,
        observed_heights,
    )?;
    let simulation = simulate(&ctx, admission.source, &settings, request.manifest, heights);
    let outcome = pollster::block_on(simulation)?;

    let revision = &admission.revision;
    let seed = seed_output(
        request,
        &settings,
        &outcome.particles,
        &grid,
        &ctx,
        revision,
    )?;
    let mut files = vec![(
        PathBuf::from(format!("seed_{:03}.json", request.seed_index)),
        serde_json::to_vec(&seed)?,
    )];
    let mut observation = Value::Null;
    if let Some(observed) = &outcome.observed {
        let start = json!(settings.start);
        let documents = documents(
            observed,
            &outcome.particles,
            request,
            &grid,
            [&start, &execution],
        )?;
        for (step, document) in documents.iter().enumerate() {
            let name = PathBuf::from(format!("resolved_inputs/step_{step:03}.json"));
            files.push((name, serde_json::to_vec_pretty(document)?));
        }
        let steps = observed.steps.iter().map(|step| {
            json!({"step": step.step_index, "time_s": step.sample_epoch_seconds - settings.start,
                "particles": step.lanes.len()})
        });
        let positions = observed.steps.iter().map(|s| positions_sha256(&s.lanes));
        observation = json!({"wind_sample": "fourth pass, at the start time of each step",
            "device_bytes": observed.device_bytes, "steps": steps.collect::<Vec<_>>(),
            "step_positions_sha256": positions.collect::<Vec<_>>(),
            "height_request": added.as_ref().map(HeightRequest::receipt)});
    }
    let hashes: Map<_, _> = files
        .iter()
        .map(|(name, bytes)| {
            let name = name.to_string_lossy().replace('\\', "/");
            (name, json!(sha256_hex(bytes)))
        })
        .collect();
    let not_applied =
        PROFILE_NOT_APPLIED.map(|(entry, used)| json!({"entry": entry, "used": used}));
    let receipt = json!({"schema": RECEIPT_SCHEMA, "case_id": request.case_id,
        "case_sha256": text_sha256(request.case_text), "seed_index": request.seed_index,
        "execution_path": CANONICAL_PATH, "execution": execution,
        "adapter": adapter,
        "registration_sha256": admission.registration_sha256, "dataset": admission.dataset,
        "physics_profile": {"path": profile_path, "sha256": profile_sha256, "not_applied": not_applied},
        "plan": plan, "transport_steps": settings.steps,
        "particle_words_sha256": sha256_hex(bytemuck::cast_slice(&outcome.particles)),
        "ledger_sha256": sha256_hex(&serde_json::to_vec(&outcome.ledger)?),
        "philox_counters": outcome.counters, "files": hashes, "observation": observation});
    write(&folder, &files, &receipt)?;
    Ok(folder)
}

/// Write the files, then the receipt, so that an incomplete folder has none.
fn write(folder: &Path, files: &[(PathBuf, Vec<u8>)], receipt: &Value) -> Result<()> {
    for (name, bytes) in files {
        let path = folder.join(name);
        fs::create_dir_all(path.parent().context("folder of a file")?)?;
        fs::write(path, bytes).with_context(|| name.display().to_string())?;
    }
    fs::write(folder.join("run.json"), serde_json::to_vec_pretty(receipt)?).context("run.json")
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The release of the cases is a grid point of the device coordinates, and neighbours stay apart.
    #[test]
    fn test_positions_are_rounded_once() {
        assert_eq!(degrees(9.5, 0.1, 5, 0.0), 10.0);
        assert_eq!(degrees(8.5, 0.1, 15, 0.0), 10.0);
        assert_eq!(degrees(8.5, 0.1, 14, 1.0 - f32::EPSILON / 2.0), 10.0);
        assert!(degrees(8.5, 0.1, 14, 0.999) < 10.0);
        assert_eq!(extent([3.0_f32, -1.5, 2.0].into_iter()), [-1.5, 3.0]);
    }

    #[test]
    fn test_program_of_another_source_is_refused() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR"));
        require_current_build(root, &COMPILED).expect("fresh build");
        for (path, text) in COMPILED {
            let changed = format!("{text}\n");
            let error = require_current_build(root, &[(path, &changed)]).expect_err("stale");
            assert!(error.to_string().contains(path), "{error}");
        }
        assert!(require_current_build(root, &[("src/missing.rs", "")]).is_err());
    }

    /// The digest changes with one word of one particle.
    #[test]
    fn test_positions_digest_covers_every_word() {
        let lane = |slot, cells_xy, fractions_xy, height_agl_m| ForwardLaneObservation {
            slot,
            cells_xy,
            fractions_xy,
            height_agl_m,
            ustar_m_s: 0.0,
            wstar_m_s: 0.0,
            inverse_obukhov_length_m_inv: 0.0,
            mixing_height_m: 0.0,
        };
        let next = f32::from_bits(50.0_f32.to_bits() + 1);
        let digests = [
            lane(0, [3, 4], [0.25, 0.5], 50.0),
            lane(1, [3, 4], [0.25, 0.5], 50.0),
            lane(0, [4, 4], [0.25, 0.5], 50.0),
            lane(0, [3, 5], [0.25, 0.5], 50.0),
            lane(0, [3, 4], [0.5, 0.5], 50.0),
            lane(0, [3, 4], [0.25, 0.25], 50.0),
            lane(0, [3, 4], [0.25, 0.5], next),
        ]
        .map(|lane| positions_sha256(&[lane]));
        let different: std::collections::BTreeSet<_> = digests.iter().collect();
        assert_eq!(different.len(), digests.len());
    }

    /// Every binary32 number survives the way through the document.
    #[test]
    fn test_document_numbers_are_exact() {
        for value in [0.1_f32, -3.000_000_2, 1.0e-41, 0.013_723_579, -0.0] {
            let text = serde_json::to_string(&exact(&[value])).expect("JSON");
            let read: Vec<f64> = serde_json::from_str(&text).expect("numbers");
            assert_eq!(read[0].to_bits(), f64::from(value).to_bits(), "{text}");
        }
    }

    /// The registration names the committed cases and datasets, and contains the release height.
    #[test]
    fn test_registration_binds_the_committed_cases_and_datasets() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR"));
        let text = fs::read_to_string(root.join(REGISTRATION)).expect("registration");
        let registration: Registration = serde_json::from_str(&text).expect("registration");
        assert_eq!(registration.cases.len(), 3);
        for (id, case) in &registration.cases {
            let path = root.join(format!("fixtures/corpus/cases/{id}.json"));
            let text = fs::read_to_string(&path).expect("case");
            assert_eq!(text_sha256(&text), case.case_sha256, "{id}");
            let manifest = super::super::load_case_manifest(&path, &text).expect("case");
            let dataset = format!("fixtures/corpus/regional-weather-520-v1/{id}/dataset.json");
            let source = PreparedDatasetSource::open(&root.join(dataset)).expect("dataset");
            let identity = source.identity().expect("identity");
            assert_eq!(identity.id, case.dataset_id);
            assert_eq!(identity.dataset_sha256, case.dataset_sha256);
            assert!(is_grid_of_case(source.grid(), &manifest.domain));
            assert!(case.sample_heights_m.contains(&50.0));
            assert!(case.sample_heights_m.windows(2).all(|z| z[0] < z[1]));
            let mut other = manifest.domain.clone();
            other.xlon0_deg += 0.1;
            assert!(!is_grid_of_case(source.grid(), &other));
        }
    }
}
