//! Issue #466 M1-SCALE candidate runs on prepared ERA5 analyses.
//!
//! Runs the ordinary `ForwardTimeLoopDriver` with `StageLocalLatitude` on analyses that
//! `scripts/scale/prepare_m1_scale.py` prepared. It uses public production API only.
//!
//! * `science` starts one driver per declared point release and keeps every particle
//!   checkpoint. Its times are no performance evidence.
//! * `adoption` adopts the first bracket repeatedly without transport and times the parts (#473).
//! * `performance` starts one driver with all particles at one declared point and times it.
//! * `exits` spreads the particles of one release over a box, so that a part of a large population
//!   leaves the domain in many steps (#535). It checks and records the complete particle state.
//!   The output `spread-ledger` of `performance` times the same release without these readbacks (#574).
//! * `cohorts` runs the point or the spread release through the cohort scheduler (#577), with an
//!   artificial cohort size. `m1-scale-run/cohorts.rs` describes it.
//!
//! `plan` and `simulate` run a declared population on any verified `dataset.json` (#612), without the
//! files of a historical stage. `m1-scale-run/dataset_run.rs` and `docs/dataset-simulations.md` describe them.
//!
//! `audit` prepares every analysis of a dataset on the host and writes the receipt that a run on it needs
//! (#813). It uses no device. `m1-scale-run/dataset_audit.rs` describes it.
//!
//! `--native-grib` before the mode reads the `complete.grib` files with the Rust decoder (#579)
//! instead of the `member.f32` bundles. Both go through the same weather stream.
//!
//! `--geometry-workers N` sets the threads of the vertical geometry (#588). No result depends on it.
//!
//! `--weather-cache HOST_BYTES GPU_BYTES` lets the mode `cohorts` keep prepared analyses for the
//! next batch within these budgets (#572). No result depends on it.
//!
//! Without this cache only the two analyses of the current bracket are resident. The next one
//! replaces the older one, as in `getfields_mod.f90`. All analyses share the heights of the first one.
//!
//! Every step reads the device mass ledger, which carries the sticky status of the run. Only the two
//! `resident` outputs of `performance` do not (#549): there the driver confirms the status at each
//! output and at the end, and the report says that the ledger of the single steps is missing.
#![warn(clippy::all, clippy::pedantic)]

use anyhow::{bail, ensure, Context, Result};
#[cfg(feature = "eccodes")]
use flexpart_gpu::simulation::weather::PreparedDatasetSource;
use flexpart_gpu::{
    config::{ReleaseConfig, SpeciesConfig},
    content_digest::sha256_hex,
    coords::GridDomain,
    gpu::{GpuAdapterClass, GpuAdapterEvidence, GpuContext},
    io::TimeBoundsBehavior,
    meteorology::{
        vertical::{
            GeometryWorkers, NativeVerticalMotion, NativeVerticalMotionKind,
            NativeVerticalMotionProvenance, NativeVerticalMotionSign, NativeVerticalMotionUnit,
        },
        Axis, Calendar, ContentIdentityScheme, Field, FieldId, FieldTime, HorizontalGrid,
        HorizontalStaggering, LongitudeDomain, Requirements, SchemaIdentity, Snapshot,
        StorageOrder, TemporalKind, VerticalCoordinate, VerticalCoordinateKind, VerticalOrdering,
        VerticalReference, VerticalStaggering, FIELD_SPECS,
    },
    particles::Particle,
    physics::VelocityToGridScale,
    release::{ReleaseSpec, ReleaseTime},
    simulation::{
        weather::{
            PreparedWeather, WeatherInput, WeatherMemory, WeatherReadError, WeatherRecord,
            WeatherSource, WeatherStream, WeatherTimeline,
        },
        CanonicalMeteorologySlot, ForwardStepForcing, ForwardTimeLoopConfig, ForwardTimeLoopDriver,
        ForwardTimeLoopMode, ForwardXDisplacementScaling, ProvisionalOutput,
        TransportSettlingConfig,
    },
    validation::mass_ledger::{
        LedgerStep, MassLedger, MassLedgerSchema, SpeciesRequest, MASS_LEDGER_RELATIVE_TOLERANCE,
    },
};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{
    collections::BTreeMap,
    fs,
    io::Write,
    path::{Path, PathBuf},
    sync::Arc,
    time::Instant,
};

const WORKLOAD_SCHEMA: &str = "flexpart-gpu.m1-scale-workload.v1";
const PREPARATION_SCHEMA: &str = "flexpart-gpu.m1-scale-preparation.v1";
/// Reference surface pressure of the hybrid level values [Pa]. Metadata only.
const REFERENCE_SURFACE_PRESSURE_PA: f32 = 101_325.0;
/// Sphere radius of the original grid conversion [m] (`par_mod.f90`, `r_earth`).
const EARTH_RADIUS_M: f32 = 6_371_000.0;
/// Interval between the prepared analyses of the stages B and C [s].
const ANALYSIS_INTERVAL_SECONDS: i64 = 10_800;

/// The versioned workload. Every value is also an input of the original run.
#[derive(Deserialize)]
struct Workload {
    schema: String,
    id: String,
    domain: String,
    start: String,
    end: String,
    dt_seconds: i64,
    /// Particle output interval of both programs [s]. The original accepts at least two steps.
    checkpoint_interval_seconds: i64,
    mass_kg_per_particle: f64,
    species_file: PathBuf,
    species_sha256: String,
    science: Vec<PointRelease>,
    performance: PointRelease,
    /// Only for the mode `exits` and the output `spread-ledger`.
    exits: Option<BoxRelease>,
}

#[derive(Deserialize, Clone)]
struct PointRelease {
    id: String,
    lon_deg: f64,
    lat_deg: f64,
    z_m_agl: f64,
}

impl PointRelease {
    fn geometry(&self) -> String {
        format!(
            "LON={},LAT={},Z1={z},Z2={z}",
            self.lon_deg,
            self.lat_deg,
            z = self.z_m_agl
        )
    }
}

/// Uniform release box. The device draws each position from the seed and the logical particle
/// number, so the first particles are the same for every population size.
#[derive(Deserialize)]
struct BoxRelease {
    id: String,
    lon_deg: [f64; 2],
    lat_deg: [f64; 2],
    z_m_agl: [f64; 2],
    sampling_seed: u64,
}

impl BoxRelease {
    fn geometry(&self) -> String {
        let ([west, east], [south, north], [bottom, top]) =
            (self.lon_deg, self.lat_deg, self.z_m_agl);
        format!(
            "LON_MIN={west},LON_MAX={east},LAT_MIN={south},LAT_MAX={north},Z1={bottom},Z2={top},SAMPLING_SEED={}",
            self.sampling_seed
        )
    }
}

#[derive(Deserialize)]
struct Preparation {
    schema: String,
    state: String,
    domain: String,
    grid: PreparedGrid,
    model_levels: usize,
    hybrid_a_interface_pa: Vec<f64>,
    hybrid_b_interface: Vec<f64>,
    bundle: BundleLayout,
    members: BTreeMap<String, PreparedMember>,
}

#[derive(Deserialize, Clone, Copy)]
struct PreparedGrid {
    nx: usize,
    ny: usize,
    xlon0_deg: f64,
    ylat0_deg: f64,
    dx_deg: f64,
    dy_deg: f64,
}

#[derive(Deserialize)]
struct BundleLayout {
    file: String,
    surface: Vec<FieldId>,
    model_level: Vec<FieldId>,
}

#[derive(Deserialize)]
struct PreparedMember {
    epoch_s: i64,
    sha256: BTreeMap<String, String>,
}

fn milliseconds(since: Instant) -> f64 {
    since.elapsed().as_secs_f64() * 1000.0
}

/// Vertical coordinate of the prepared ECMWF hybrid levels, top to bottom.
#[allow(clippy::cast_possible_truncation)] // the hybrid table is exact in binary32 (#264)
fn vertical_coordinate(preparation: &Preparation) -> VerticalCoordinate {
    let a: Vec<f32> = preparation
        .hybrid_a_interface_pa
        .iter()
        .map(|v| *v as f32)
        .collect();
    let b: Vec<f32> = preparation
        .hybrid_b_interface
        .iter()
        .map(|v| *v as f32)
        .collect();
    let interfaces: Vec<f32> = a
        .iter()
        .zip(&b)
        .map(|(a, b)| a + b * REFERENCE_SURFACE_PRESSURE_PA)
        .collect();
    VerticalCoordinate {
        kind: VerticalCoordinateKind::HybridSigmaPressure,
        reference: VerticalReference::ModelNative,
        ordering: VerticalOrdering::Increasing,
        level_values: interfaces
            .windows(2)
            .map(|p| f32::midpoint(p[0], p[1]))
            .collect(),
        interface_values: Some(interfaces),
        hybrid_a_interface_pa: Some(a),
        hybrid_b_interface: Some(b),
        reference_surface_pressure_pa: Some(REFERENCE_SURFACE_PRESSURE_PA),
        surface_pressure_dependency: Some(FieldId::SurfacePressure),
        terrain_following: None,
    }
}

fn field(
    id: FieldId,
    grid: &PreparedGrid,
    levels: Option<usize>,
    epoch: i64,
    values: Vec<f32>,
) -> Result<Field> {
    let spec = FIELD_SPECS
        .iter()
        .find(|spec| spec.id == id)
        .context("field specification")?;
    let mut shape = vec![grid.nx, grid.ny];
    let mut axis_order = vec![Axis::X, Axis::Y];
    if let Some(levels) = levels {
        shape.push(levels);
        axis_order.push(Axis::Z);
    }
    Ok(Field {
        id,
        shape,
        axis_order,
        storage_order: StorageOrder::XFastest,
        unit: spec.unit,
        sign: spec.sign,
        horizontal_staggering: HorizontalStaggering::CellCenter,
        vertical_staggering: if levels.is_some() {
            VerticalStaggering::LevelCenter
        } else {
            VerticalStaggering::NotApplicable
        },
        time: FieldTime {
            calendar: Calendar::Gregorian,
            kind: if id == FieldId::Orography {
                TemporalKind::Static
            } else {
                TemporalKind::Instantaneous
            },
            valid_time_epoch_seconds: epoch,
            interval_start_epoch_seconds: None,
            interval_end_epoch_seconds: None,
            accumulation: None,
        },
        values,
        source_quantization: None,
    })
}

/// Number of samples of a complete bundle, or `None` if the declared sizes overflow.
fn bundle_samples(grid: &PreparedGrid, levels: usize, layout: &BundleLayout) -> Option<usize> {
    let volumes = layout.model_level.len().checked_mul(levels)?;
    let interfaces = levels.checked_add(1)?;
    let planes = layout.surface.len().checked_add(volumes)?;
    let cells = grid.nx.checked_mul(grid.ny)?;
    cells.checked_mul(planes.checked_add(interfaces)?)
}

/// Snapshot and interface motion of one binary32 bundle.
fn read_bundle(
    preparation: &Preparation,
    member: &PreparedMember,
    path: &Path,
) -> Result<(Snapshot, NativeVerticalMotion)> {
    let bytes = fs::read(path).with_context(|| path.display().to_string())?;
    let digest = sha256_hex(&bytes);
    ensure!(
        member.sha256.get(&preparation.bundle.file) == Some(&digest),
        "bundle differs from its preparation receipt: {}",
        path.display()
    );
    let grid = &preparation.grid;
    let levels = preparation.model_levels;
    let layout = &preparation.bundle;
    let words = bytes.as_chunks::<4>().0;
    ensure!(
        bundle_samples(grid, levels, layout) == Some(words.len()),
        "bundle size differs from the prepared grid"
    );
    let cells = grid.nx * grid.ny;
    // Each field comes directly from the verified bytes, without a vector of all samples (#571).
    let mut rest = words;
    let mut take = |count: usize| -> Vec<f32> {
        let (head, tail) = rest.split_at(count);
        rest = tail;
        head.iter().map(|word| f32::from_le_bytes(*word)).collect()
    };
    let mut fields = Vec::new();
    for id in &layout.surface {
        fields.push(field(*id, grid, None, member.epoch_s, take(cells))?);
    }
    for id in &layout.model_level {
        let values = take(cells * levels);
        fields.push(field(*id, grid, Some(levels), member.epoch_s, values)?);
    }
    let motion = NativeVerticalMotion {
        kind: NativeVerticalMotionKind::PressureVelocityOmega,
        unit: NativeVerticalMotionUnit::PascalPerSecond,
        sign: NativeVerticalMotionSign::PositivePressureIncreasing,
        vertical_staggering: VerticalStaggering::LevelInterface,
        values: take(cells * (levels + 1)),
        provenance: NativeVerticalMotionProvenance {
            source_id: format!("fort.15:{}", member.sha256["fort.15"]),
        },
    };
    let snapshot = Snapshot {
        schema: SchemaIdentity::v1(),
        horizontal_grid: HorizontalGrid {
            nx: grid.nx,
            ny: grid.ny,
            xlon0_deg: grid.xlon0_deg,
            ylat0_deg: grid.ylat0_deg,
            dx_deg: grid.dx_deg,
            dy_deg: grid.dy_deg,
            longitude_domain: LongitudeDomain::Minus180To180,
        },
        vertical_coordinate: vertical_coordinate(preparation),
        fields,
    };
    Ok((snapshot, motion))
}

/// The accepted binary32 bundles (`member.f32`) in the order of their times.
struct BundleSource<'a> {
    preparation: &'a Preparation,
    folder: &'a Path,
    members: Vec<(&'a String, &'a PreparedMember)>,
    timeline: WeatherTimeline,
}

impl<'a> BundleSource<'a> {
    fn new(preparation: &'a Preparation, folder: &'a Path) -> Result<Self> {
        let members: Vec<_> = preparation.members.iter().collect();
        let epochs = members.iter().map(|(_, member)| member.epoch_s).collect();
        Ok(Self {
            preparation,
            folder,
            members,
            timeline: WeatherTimeline::new(epochs, ANALYSIS_INTERVAL_SECONDS)?,
        })
    }
}

impl WeatherSource for BundleSource<'_> {
    fn timeline(&self) -> &WeatherTimeline {
        &self.timeline
    }

    fn read(&mut self, index: usize) -> Result<WeatherInput, WeatherReadError> {
        let (stamp, member) = self.members[index];
        let path = self.folder.join("members").join(stamp);
        let (snapshot, interface_motion) = read_bundle(
            self.preparation,
            member,
            &path.join(&self.preparation.bundle.file),
        )?;
        Ok(WeatherInput {
            snapshot,
            interface_motion,
        })
    }
}

/// The file class that a run reads. Everything after the reader is the same.
enum StageSource<'a> {
    /// `member.f32`, the input of all registered M1-SCALE records.
    Bundle(BundleSource<'a>),
    /// `complete.grib`, only on request (#579).
    #[cfg(feature = "eccodes")]
    Native(PreparedDatasetSource),
}

impl WeatherSource for StageSource<'_> {
    fn timeline(&self) -> &WeatherTimeline {
        match self {
            Self::Bundle(source) => source.timeline(),
            #[cfg(feature = "eccodes")]
            Self::Native(source) => source.timeline(),
        }
    }

    fn read(&mut self, index: usize) -> Result<WeatherInput, WeatherReadError> {
        match self {
            Self::Bundle(source) => source.read(index),
            #[cfg(feature = "eccodes")]
            Self::Native(source) => source.read(index),
        }
    }
}

type Weather<'a> = WeatherStream<StageSource<'a>>;

#[cfg(feature = "eccodes")]
fn native_source(
    receipt: &[u8],
    preparation: &Preparation,
    folder: &Path,
) -> Result<StageSource<'static>> {
    native_weather::source(receipt, preparation, folder).map(StageSource::Native)
}

#[cfg(not(feature = "eccodes"))]
fn native_source(_: &[u8], _: &Preparation, _: &Path) -> Result<StageSource<'static>> {
    bail!("{NATIVE_WEATHER} needs a build with the feature eccodes")
}

/// Identity of every loaded analysis, and the lineage of the native files.
fn native_weather_report(weather: &Weather<'_>) -> Value {
    let (dataset, provenance) = match &*weather.source() {
        StageSource::Bundle(_) => (Value::Null, Value::Null),
        #[cfg(feature = "eccodes")]
        StageSource::Native(source) => (json!(source.identity()), json!(source.provenance())),
    };
    json!({"file_class": "complete.grib", "loaded_and_prepared": weather.records().len(),
        "records": weather.records(), "dataset": dataset, "provenance": provenance})
}

fn stamp_of(preparation: &Preparation, epoch: i64) -> Result<&str> {
    let mut members = preparation.members.iter();
    let member = members.find(|(_, member)| member.epoch_s == epoch);
    Ok(member.context("analysis without a stamp")?.0)
}

/// The records of the analyses with the names that the reports of #466 introduced.
fn analysis_records(preparation: &Preparation, records: &[WeatherRecord]) -> Result<Vec<Value>> {
    let record = |r: &WeatherRecord| {
        Ok(json!({"analysis": stamp_of(preparation, r.epoch_s)?,
            "read_and_hash_ms": r.read_ms + r.identity_ms, "identity_part_ms": r.identity_ms,
            "geometry_ms": r.geometry_ms, "upload_encode_submit_ms": r.upload_encode_submit_ms,
            "device_wait_and_status_ms": r.device_wait_and_status_ms}))
    };
    records.iter().map(record).collect()
}

/// Prepared U, V and W of an analysis as the device samples them.
async fn prepared_winds(ctx: &GpuContext, analysis: &PreparedWeather) -> Result<Vec<u8>> {
    let [u, v] = analysis.uv().read_winds(ctx).await?;
    let mut bytes = Vec::new();
    for values in [u, v, analysis.w().read_wind(ctx).await?] {
        bytes.extend_from_slice(bytemuck::cast_slice(&values));
    }
    Ok(bytes)
}

/// One driver with its records.
struct Run {
    id: String,
    count: usize,
    driver: ForwardTimeLoopDriver,
    ledger: Vec<LedgerStep>,
    checkpoints: Vec<Value>,
    exits: ExitRecord,
}

/// Slots whose complete track the mode `exits` keeps.
const TRACKED_SLOTS: usize = 1000;

/// What the mode `exits` observes in the downloaded population after every step.
#[derive(Default)]
struct ExitRecord {
    live: Vec<bool>,
    live_by_step: Vec<usize>,
    state_sha256_by_step: Vec<String>,
    tracks: Vec<Vec<Value>>,
}

impl ExitRecord {
    /// Count the live particles without the device ledger, and refuse a changed identity,
    /// mass or species and a particle that returns after its exit.
    fn observe(&mut self, particles: &[Particle], mass_kg: f64) -> Result<()> {
        #[allow(clippy::cast_possible_truncation)] // a particle holds its mass in binary32
        let mass_kg = mass_kg as f32;
        if self.live.is_empty() {
            self.live = vec![true; particles.len()];
            self.tracks = vec![Vec::new(); particles.len().min(TRACKED_SLOTS)];
        }
        for (slot, (p, live)) in particles.iter().zip(&mut self.live).enumerate() {
            ensure!(*live || !p.is_active(), "particle {slot} returned");
            *live = p.is_active();
            ensure!(
                !*live
                    || (p.release_point == 0
                        && p.mass[0].to_bits() == mass_kg.to_bits()
                        && p.mass[1..].iter().all(|mass| mass.to_bits() == 0)),
                "release, mass or species of particle {slot} changed"
            );
        }
        self.live_by_step
            .push(self.live.iter().filter(|live| **live).count());
        self.state_sha256_by_step
            .push(sha256_hex(&state_bytes(particles)));
        for (track, particle) in self.tracks.iter_mut().zip(particles) {
            track.push(checkpoint(particle));
        }
        Ok(())
    }
}

/// Grid position, height and mass of one particle, or null after its exit.
fn checkpoint(particle: &Particle) -> Value {
    if !particle.is_active() {
        return Value::Null;
    }
    json!([
        particle.grid_x(),
        particle.grid_y(),
        particle.pos_z,
        particle.mass[0]
    ])
}

struct Session<'a> {
    workload: &'a Workload,
    preparation: &'a Preparation,
    species: SpeciesConfig,
    ctx: Arc<GpuContext>,
}

/// Inputs of a deterministic run, before a driver exists.
struct RunInputs {
    config: ForwardTimeLoopConfig,
    releases: Vec<ReleaseSpec>,
    species: Vec<SpeciesConfig>,
    grid: GridDomain,
}

/// One release of a deterministic run, as a workload declares it. Times are `YYYYMMDDHHMMSS`.
struct RunDeclaration<'a> {
    workload_id: &'a str,
    start: &'a str,
    end: &'a str,
    dt_seconds: i64,
    release_id: &'a str,
    release_time: &'a str,
    /// Release box in the syntax of the release file.
    geometry: &'a str,
    count: usize,
    /// Mass of the complete release [kg].
    mass_kg: f64,
    /// Whether the host reads all particles after every step.
    sync: bool,
}

impl RunDeclaration<'_> {
    /// The one configuration of the production driver that every mode uses.
    fn inputs(&self, species: &SpeciesConfig, grid: GridDomain) -> Result<RunInputs> {
        let source = format!(
            "NAME={},START={time},END={time},{},VERTICAL_REF=agl,MASS_KG={},PARTICLES={},SPECIES={}",
            self.release_id,
            self.geometry,
            self.mass_kg,
            self.count,
            species.name,
            time = self.release_time,
        );
        let species = [species.clone()];
        let declared = ReleaseConfig::parse_many(&source, Path::new(self.workload_id))?;
        let releases = ReleaseConfig::normalize_forward_mass(&declared, &species)?;
        #[allow(clippy::cast_possible_truncation)] // declared 0.25 degree spacing
        let dy_deg = grid.dy as f32;
        let config = ForwardTimeLoopConfig {
            transport_settling: Some(TransportSettlingConfig {
                species: species.to_vec(),
                ..TransportSettlingConfig::default()
            }),
            start_timestamp: self.start.to_string(),
            end_timestamp: self.end.to_string(),
            timestep_seconds: self.dt_seconds,
            time_bounds_behavior: TimeBoundsBehavior::Strict,
            x_displacement_scaling: ForwardXDisplacementScaling::StageLocalLatitude,
            velocity_to_grid_scale: VelocityToGridScale {
                // windfields_mod.f90:547 uses binary32 for the regional Y conversion.
                y_grid_per_meter: 180.0 / (dy_deg * EARTH_RADIUS_M * std::f32::consts::PI),
                ..VelocityToGridScale::IDENTITY
            },
            sync_particle_store_each_step: self.sync,
            collect_deposition_probabilities_each_step: false,
            ..ForwardTimeLoopConfig::default()
        };
        Ok(RunInputs {
            config,
            releases,
            species: species.to_vec(),
            grid,
        })
    }
}

impl Session<'_> {
    fn inputs(&self, id: &str, geometry: &str, count: usize, sync: bool) -> Result<RunInputs> {
        let w = self.workload;
        let grid = &self.preparation.grid;
        let grid = GridDomain {
            xlon0: grid.xlon0_deg,
            ylat0: grid.ylat0_deg,
            dx: grid.dx_deg,
            dy: grid.dy_deg,
            nx: grid.nx,
            ny: grid.ny,
        };
        RunDeclaration {
            workload_id: &w.id,
            start: &w.start,
            end: &w.end,
            dt_seconds: w.dt_seconds,
            release_id: id,
            release_time: &w.start,
            geometry,
            count,
            mass_kg: w.mass_kg_per_particle * f64::from(u32::try_from(count)?),
            sync,
        }
        .inputs(&self.species, grid)
    }

    async fn run(&self, id: &str, geometry: &str, count: usize, sync: bool) -> Result<Run> {
        self.open(id, count, self.inputs(id, geometry, count, sync)?)
            .await
    }

    async fn open(&self, id: &str, count: usize, inputs: RunInputs) -> Result<Run> {
        let driver = ForwardTimeLoopDriver::new_on_context(
            Arc::clone(&self.ctx),
            inputs.config,
            &inputs.releases,
            &inputs.species,
            inputs.grid,
            count,
            ForwardTimeLoopMode::DeterministicAdvectionOnly,
        )
        .await?;
        Ok(Run {
            id: id.to_string(),
            count,
            driver,
            ledger: Vec::new(),
            checkpoints: Vec::new(),
            exits: ExitRecord::default(),
        })
    }

    /// The drivers of one mode. `counts` are the arguments after the output directory.
    async fn runs(&self, mode: &str, output: Output, counts: &[String]) -> Result<Vec<Run>> {
        let w = self.workload;
        let point = &w.performance;
        Ok(match mode {
            "science" => {
                let mut runs = Vec::new();
                for release in &w.science {
                    runs.push(self.run(&release.id, &release.geometry(), 1, true).await?);
                }
                runs
            }
            "exits" => {
                let release = w.exits.as_ref().context("workload without exits")?;
                let count = counts[0].parse()?;
                vec![
                    self.run(&release.id, &release.geometry(), count, true)
                        .await?,
                ]
            }
            "adoption" => vec![self.run(&point.id, &point.geometry(), 1, false).await?],
            _ if output == Output::SpreadLedger => {
                let release = w.exits.as_ref().context("workload without exits")?;
                let count = counts[1].parse()?;
                vec![
                    self.run(&release.id, &release.geometry(), count, false)
                        .await?,
                ]
            }
            _ => {
                let (count, sync) = (counts[1].parse()?, output == Output::Files);
                vec![self.run(&point.id, &point.geometry(), count, sync).await?]
            }
        })
    }

    /// Close the run and audit the complete device ledger with the #38 contract.
    async fn close(&self, run: &mut Run, duration: i64) -> Result<Value> {
        run.driver.finalize().await?;
        let ledger = MassLedger {
            schema: MassLedgerSchema::ForwardStableV1,
            species: vec![SpeciesRequest {
                id: self.species.name.clone(),
                requested_kg: self.workload.mass_kg_per_particle
                    * f64::from(u32::try_from(run.count)?),
            }],
            sync_interval_seconds: self.workload.dt_seconds.unsigned_abs(),
            end_seconds: duration.unsigned_abs(),
            steps: std::mem::take(&mut run.ledger),
        };
        let balance = ledger.audit()?;
        let last = balance.last().context("terminal ledger")?;
        Ok(
            json!({"state": "PASS", "steps": ledger.steps.len(), "terminal": last,
            "airborne_kg_by_step": balance.iter().map(|b| b.total.airborne_kg).collect::<Vec<_>>()}),
        )
    }

    /// Close a run whose steps kept no ledger record (#549), and check its end.
    ///
    /// The device audited every step, and its first refusal is sticky, so [`finalize`] covers all
    /// steps. The host then compares the cumulative device balance with the declared release and
    /// with the particles of the last output. The observations of the single steps are lost: the
    /// device keeps the latest one only. So this is no #38 audit, and the record says so.
    ///
    /// [`finalize`]: ForwardTimeLoopDriver::finalize
    async fn close_resident(&self, run: &mut Run, duration: i64) -> Result<Value> {
        run.driver.finalize().await?;
        let balance = run.driver.download_mass_ledger_balance().await?;
        let [boundary] = run.ledger.as_slice() else {
            bail!("a resident run reads the ledger of its last boundary only");
        };
        ensure!(
            boundary.time_seconds == duration.unsigned_abs(),
            "the ledger is not of the end of the run"
        );
        let requested = self.workload.mass_kg_per_particle * f64::from(u32::try_from(run.count)?);
        // The end boundary moves nothing, so the particles of the last output are the final ones.
        let live = run.driver.particle_store().as_slice().iter();
        let live: Vec<f64> = live
            .filter(|p| p.is_active())
            .map(|p| f64::from(p.mass[0]))
            .collect();
        let total = &balance.total;
        for (name, expected, found) in [
            ("release", requested, total.injected_kg),
            ("final particles", total.airborne_kg, live.iter().sum()),
            (
                "balance",
                total.injected_kg,
                total.airborne_kg + total.horizontal_exit_kg,
            ),
        ] {
            ensure!(
                (expected - found).abs() <= MASS_LEDGER_RELATIVE_TOLERANCE * expected,
                "{name}: {found} kg instead of {expected} kg"
            );
        }
        Ok(
            json!({"state": "END_VERIFIED_STEPS_NOT_RECORDED", "terminal": balance,
            "live_particles": live.len(),
            "missing_evidence": "ledger observations of all steps before the end of the run"}),
        )
    }
}

/// What a mode keeps from each step.
#[derive(Clone, Copy, PartialEq)]
enum Output {
    /// Every checkpoint in the report.
    Report,
    /// Every checkpoint as a file of 24 bytes for each particle.
    Files,
    /// The device ledger only.
    Ledger,
    /// As [`Ledger`](Self::Ledger), for the release box of the mode `exits` (#574).
    SpreadLedger,
    /// The observations of [`ExitRecord`].
    Exits,
    /// The files of [`Files`](Self::Files), but the particles leave the device only for a file.
    FilesWhenDue,
    /// As [`FilesWhenDue`](Self::FilesWhenDue), and no step reads the ledger.
    ResidentFiles,
    /// No readback before the end of the run. The final particles are the only file.
    ResidentFinal,
}

impl Output {
    /// Names of the outputs of the mode `performance`. The first two are those of #466 and #535.
    const PERFORMANCE: [(&str, Self); 6] = [
        ("ledger", Self::Ledger),
        ("checkpoints", Self::Files),
        ("checkpoints-when-due", Self::FilesWhenDue),
        ("resident-checkpoints", Self::ResidentFiles),
        ("resident-final", Self::ResidentFinal),
        ("spread-ledger", Self::SpreadLedger),
    ];

    fn performance(name: &str) -> Option<Self> {
        let known = Self::PERFORMANCE.iter().find(|(known, _)| *known == name);
        known.map(|(_, output)| *output)
    }

    /// Whether the host reads the ledger of every step. Otherwise only the end has a record.
    fn reads_every_ledger(self) -> bool {
        !matches!(self, Self::ResidentFiles | Self::ResidentFinal)
    }

    /// Whether the runner reads the particles itself when a file is due (#549).
    fn reads_particles_when_due(self) -> bool {
        matches!(
            self,
            Self::FilesWhenDue | Self::ResidentFiles | Self::ResidentFinal
        )
    }

    /// Whether a particle file is due `elapsed` seconds after the start.
    fn file_due(self, elapsed: i64, interval: i64, duration: i64) -> bool {
        match self {
            Self::Files | Self::FilesWhenDue | Self::ResidentFiles => elapsed % interval == 0,
            Self::ResidentFinal => elapsed == duration,
            Self::Report | Self::Ledger | Self::SpreadLedger | Self::Exits => false,
        }
    }

    fn description(self) -> &'static str {
        match self {
            Self::Report => "every checkpoint in this report",
            Self::Files => {
                "particle checkpoint file at every output time; device readback after every step"
            }
            Self::Ledger => "device mass ledger after every step",
            Self::SpreadLedger => "device mass ledger after every step; spread release",
            Self::Exits => "device mass ledger and observed population after every step",
            Self::FilesWhenDue => {
                "particle checkpoint file and particle readback at every output time; device mass ledger after every step"
            }
            Self::ResidentFiles => {
                "particle checkpoint file and particle readback at every output time; device mass ledger at the end only"
            }
            Self::ResidentFinal => {
                "final particle file; no readback of particles or ledger before the end"
            }
        }
    }
}

/// x, y (binary64 grid units), z [m AGL] and mass [kg] of every slot.
fn state_bytes(particles: &[Particle]) -> Vec<u8> {
    let mut bytes = Vec::with_capacity(particles.len() * 24);
    for p in particles {
        let live = p.is_active();
        let (x, y) = if live {
            (p.grid_x(), p.grid_y())
        } else {
            (f64::NAN, f64::NAN)
        };
        bytes.extend_from_slice(&x.to_le_bytes());
        bytes.extend_from_slice(&y.to_le_bytes());
        bytes.extend_from_slice(&if live { p.pos_z } else { f32::NAN }.to_le_bytes());
        bytes.extend_from_slice(&if live { p.mass[0] } else { 0.0 }.to_le_bytes());
    }
    bytes
}

/// Write x, y (binary64 grid units), z [m AGL] and mass [kg] of every slot.
///
/// The run goes on, so the file is provisional until the last step is confirmed.
fn write_checkpoint(particles: &[Particle], path: &Path) -> Result<(ProvisionalOutput, String)> {
    let bytes = state_bytes(particles);
    let file = ProvisionalOutput::write(path, &bytes)?;
    Ok((file, sha256_hex(&bytes)))
}

/// Adopt the first bracket of the run repeatedly, each time as a new one, and time its parts (#473).
///
/// `unit` holds the cost of one operation on each complete snapshot, outside the adoption time.
async fn adopt_only(
    session: &Session<'_>,
    run: &Run,
    weather: &mut Weather<'_>,
    repetitions: usize,
) -> Result<Value> {
    ensure!(repetitions > 0, "at least one adoption");
    let first = weather.next_bracket().await?;
    let first = first.context("no bracket at the start of the run")?;
    let mut adoptions = Vec::new();
    let mut unit = Vec::new();
    for _ in 0..repetitions {
        let timer = Instant::now();
        let bracket = first.canonical()?;
        let bracket_ms = milliseconds(timer);
        let identity = bracket.identity().clone();
        // A new slot holds no owners, so nothing of the last adoption can be reused.
        let mut slot = CanonicalMeteorologySlot::default();
        let timer = Instant::now();
        let prepared = run
            .driver
            .prepare_canonical_meteorology(bracket, &mut slot)?;
        let driver_ms = milliseconds(timer);
        ensure!(!prepared.reused, "a new slot cannot reuse a bracket");
        adoptions.push(json!({"bracket_ms": bracket_ms, "driver_ms": driver_ms,
            "adoption_ms": bracket_ms + driver_ms}));
        for (analysis, adopted) in first
            .analyses()
            .iter()
            .zip(&identity.source_snapshot_sha256)
        {
            let stamp = stamp_of(session.preparation, analysis.epoch())?;
            unit.push(snapshot_costs(stamp, analysis.snapshot(), adopted)?);
        }
    }
    let analyses = analysis_records(session.preparation, weather.records())?;
    Ok(json!({"adoptions": adoptions, "unit": unit, "analyses": analyses}))
}

/// Time each complete pass over one snapshot, and compare the adopted identity with its data.
fn snapshot_costs(stamp: &str, snapshot: &Snapshot, adopted: &str) -> Result<Value> {
    let timer = Instant::now();
    let digest = ContentIdentityScheme::CURRENT.sha256(snapshot)?;
    let identity_ms = milliseconds(timer);
    ensure!(digest == adopted, "adopted identity differs from its data");
    let timer = Instant::now();
    let copy = std::hint::black_box(snapshot.clone());
    let clone_ms = milliseconds(timer);
    let timer = Instant::now();
    copy.validate(&Requirements {
        required_fields: std::iter::once(FieldId::WindU).collect(),
    })?;
    let validate_ms = milliseconds(timer);
    Ok(json!({"analysis": stamp, "snapshot_sha256": digest,
        "identity_scheme": ContentIdentityScheme::CURRENT,
        "value_bytes": 4 * snapshot.fields.iter().map(|f| f.values.len()).sum::<usize>(),
        "identity_ms": identity_ms, "clone_ms": clone_ms,
        "validate_ms": validate_ms}))
}

/// Integrate all runs through the brackets and record the wall time of each part.
#[allow(clippy::too_many_lines)] // one linear sequence with adjacent timing boundaries
async fn integrate(
    session: &Session<'_>,
    weather: &mut Weather<'_>,
    runs: &mut [Run],
    output: Output,
    folder: &Path,
) -> Result<Value> {
    let w = session.workload;
    let start = ReleaseTime::parse_utc(&w.start)?.unix_seconds();
    let end = ReleaseTime::parse_utc(&w.end)?.unix_seconds();
    ensure!(
        !output.reads_particles_when_due()
            || output.file_due(end - start, w.checkpoint_interval_seconds, end - start),
        "the last particle output must be at the end of the run"
    );
    let forcing = ForwardStepForcing::default();
    let total = Instant::now();
    let mut steps = Vec::new();
    let mut prepared = Vec::new();
    let mut last_checkpoint = Value::Null;
    let mut checkpoint_files = Vec::new();
    let mut provisional = None;
    while let Some(bracket) = weather.next_bracket().await? {
        let [first, second] = bracket.analyses().map(PreparedWeather::epoch);
        let begin = first.max(start);
        if output == Output::Report {
            // The earlier analysis of every later bracket is saved already.
            for analysis in &bracket.analyses()[usize::from(!prepared.is_empty())..] {
                prepared.push(save_winds(session, analysis, folder).await?);
            }
        }
        let mut owners = Vec::new();
        let adoption = Instant::now();
        // Every driver adopts the same bracket through one slot, so its identity is checked once.
        let canonical = bracket.canonical()?;
        let mut slot = CanonicalMeteorologySlot::default();
        for run in runs.iter() {
            let prepared = run
                .driver
                .prepare_canonical_meteorology(canonical.clone(), &mut slot)?;
            owners.push(Arc::clone(prepared.resources()));
        }
        let adoption_ms = milliseconds(adoption);
        for time in (begin..second.min(end)).step_by(usize::try_from(w.dt_seconds)?) {
            let mut row =
                json!({"epoch_s": time, "adoption_ms": if time == begin {adoption_ms} else {0.0}});
            let (mut step_ms, mut ledger_ms, mut output_ms) = (0.0, 0.0, 0.0);
            let mut readback_ms = 0.0;
            let elapsed = time + w.dt_seconds - start;
            let file_due = output.file_due(elapsed, w.checkpoint_interval_seconds, end - start);
            for (run, owner) in runs.iter_mut().zip(&owners) {
                ensure!(run.driver.current_time_seconds() == time, "driver time");
                let timer = Instant::now();
                run.driver.run_timestep(owner.as_ref(), &forcing).await?;
                step_ms += milliseconds(timer);
                if output.reads_every_ledger() {
                    let timer = Instant::now();
                    run.ledger
                        .push(run.driver.download_mass_ledger_step().await?);
                    ledger_ms += milliseconds(timer);
                }
                if file_due && output.reads_particles_when_due() {
                    // Fails when the device has refused any step so far, also an unread one.
                    let timer = Instant::now();
                    run.driver.sync_particle_store().await?;
                    readback_ms += milliseconds(timer);
                }
                let timer = Instant::now();
                let particles = run.driver.particle_store().as_slice();
                match output {
                    Output::Report => run.checkpoints.push(checkpoint(&particles[0])),
                    _ if file_due => {
                        // One file is rewritten, so that a long run needs no terabyte.
                        let (file, hash) =
                            write_checkpoint(particles, &folder.join("particles.bin"))?;
                        provisional = Some(file);
                        last_checkpoint = json!({"file": "particles.bin", "sha256": hash,
                            "epoch_s": time + w.dt_seconds});
                        checkpoint_files.push(last_checkpoint.clone());
                    }
                    Output::Exits => run.exits.observe(particles, w.mass_kg_per_particle)?,
                    _ => {}
                }
                output_ms += milliseconds(timer);
            }
            row["step_ms"] = json!(step_ms);
            row["ledger_readback_ms"] = json!(ledger_ms);
            row["output_ms"] = json!(output_ms);
            if output.reads_particles_when_due() {
                row["particle_readback_ms"] = json!(readback_ms);
            }
            steps.push(row);
        }
        if second >= end {
            // The inclusive final boundary closes the ledger without transport.
            for (run, owner) in runs.iter_mut().zip(&owners) {
                run.driver.run_timestep(owner.as_ref(), &forcing).await?;
                run.ledger
                    .push(run.driver.download_mass_ledger_step().await?);
            }
        }
    }
    weather.require_complete()?;
    let integration_ms = milliseconds(total);
    let mut ledgers = serde_json::Map::new();
    for run in runs.iter_mut() {
        let id = run.id.clone();
        let ledger = if output.reads_every_ledger() {
            session.close(run, end - start).await?
        } else {
            session.close_resident(run, end - start).await?
        };
        ledgers.insert(id, ledger);
    }
    if let Some(file) = provisional {
        let [run] = runs else {
            bail!("a checkpoint file belongs to one run");
        };
        file.confirm(&mut run.driver).await?;
    }
    let analyses = analysis_records(session.preparation, weather.records())?;
    Ok(
        json!({"integration_wall_ms": integration_ms, "confirmed_wall_ms": milliseconds(total),
        "steps": steps, "last_checkpoint": last_checkpoint, "checkpoint_files": checkpoint_files,
        "prepared_winds": prepared, "analyses": analyses, "mass_ledgers": ledgers,
        "simulated_seconds": end - start}),
    )
}

/// Keep the winds that the device samples, for the comparison with the original fields.
async fn save_winds(
    session: &Session<'_>,
    analysis: &PreparedWeather,
    folder: &Path,
) -> Result<Value> {
    let bytes = prepared_winds(&session.ctx, analysis).await?;
    let stamp = stamp_of(session.preparation, analysis.epoch())?;
    let name = format!("{stamp}.prepared.f32");
    fs::write(folder.join(&name), &bytes)?;
    Ok(json!({"file": name, "sha256": sha256_hex(&bytes)}))
}

fn device_limits(ctx: &GpuContext) -> Value {
    let limits = ctx.device.limits();
    json!({"max_buffer_size": limits.max_buffer_size,
        "max_storage_buffer_binding_size": limits.max_storage_buffer_binding_size,
        "max_storage_buffers_per_shader_stage": limits.max_storage_buffers_per_shader_stage,
        "max_compute_workgroups_per_dimension": limits.max_compute_workgroups_per_dimension})
}

/// Write a new file, so that no run replaces the evidence of another one.
fn write_new(path: &Path, value: &Value) -> Result<()> {
    let mut file = fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(path)?;
    serde_json::to_writer(&mut file, value)?;
    file.write_all(b"\n")?;
    Ok(())
}

/// The stream over the analyses of the run, with the file class and the workers of the options.
async fn open_weather<'a>(
    session: &Session<'a>,
    receipt: &[u8],
    folder: &'a Path,
    options: &Options,
) -> Result<Weather<'a>> {
    let source = if options.native {
        native_source(receipt, session.preparation, folder)?
    } else {
        StageSource::Bundle(BundleSource::new(session.preparation, folder)?)
    };
    let w = session.workload;
    let [start, end] = [&w.start, &w.end].map(|text| ReleaseTime::parse_utc(text));
    let (start, end) = (start?.unix_seconds(), end?.unix_seconds());
    let mut weather = WeatherStream::new(Arc::clone(&session.ctx), source, start, end).await?;
    weather.set_cache_budget(options.weather_cache)?;
    Ok(match options.geometry_workers {
        Some(workers) => weather.with_geometry_workers(workers),
        None => weather,
    })
}

async fn execute(arguments: &[String], options: Options) -> Result<()> {
    let process = Instant::now();
    let (mode, output) = match (arguments[0].as_str(), arguments.get(4).map(String::as_str)) {
        ("science", None) => ("science", Output::Report),
        ("exits", Some(_)) => ("exits", Output::Exits),
        ("performance", Some(name)) => (
            "performance",
            Output::performance(name).with_context(|| USAGE)?,
        ),
        ("adoption", Some(_)) => ("adoption", Output::Ledger),
        ("cohorts", Some(_)) => ("cohorts", Output::Ledger),
        _ => bail!("{USAGE}"),
    };
    let folder = Path::new(&arguments[2]);
    let result = Path::new(&arguments[3]);
    let workload_bytes = fs::read(&arguments[1])?;
    let workload: Workload = serde_json::from_slice(&workload_bytes)?;
    let preparation_bytes = fs::read(folder.join("preparation.json"))?;
    let preparation: Preparation = serde_json::from_slice(&preparation_bytes)?;
    ensure!(
        workload.schema == WORKLOAD_SCHEMA
            && preparation.schema == PREPARATION_SCHEMA
            && preparation.state == "PASS"
            && preparation.domain == workload.domain,
        "workload and preparation do not match"
    );
    let species_bytes = fs::read(&workload.species_file)?;
    ensure!(
        sha256_hex(&species_bytes) == workload.species_sha256,
        "species file differs from the workload"
    );
    let species = SpeciesConfig::from_file(&workload.species_file)?;
    fs::create_dir(result)?;

    let timer = Instant::now();
    let ctx = Arc::new(GpuContext::new().await?);
    let adapter = GpuAdapterEvidence::from_context(&ctx);
    ensure!(
        adapter.adapter_class == GpuAdapterClass::HardwareGpu && adapter.backend == "vulkan",
        "hardware Vulkan required: {adapter:?}"
    );
    let context_ms = milliseconds(timer);
    let session = Session {
        workload: &workload,
        preparation: &preparation,
        species,
        ctx: Arc::clone(&ctx),
    };
    let timer = Instant::now();
    let cohort_run = (mode == "cohorts")
        .then(|| cohorts::CohortArguments::parse(&arguments[4..]))
        .transpose()?;
    let mut runs = if cohort_run.is_some() {
        Vec::new()
    } else {
        session.runs(mode, output, &arguments[4..]).await?
    };
    let driver_ms = milliseconds(timer);
    let timer = Instant::now();
    let mut weather = open_weather(&session, &preparation_bytes, folder, &options).await?;
    let preparer_ms = milliseconds(timer);
    let mut report = if let Some(arguments) = &cohort_run {
        cohorts::execute(&session, &mut weather, arguments, result).await?
    } else if mode == "adoption" {
        adopt_only(&session, &runs[0], &mut weather, arguments[4].parse()?).await?
    } else {
        integrate(&session, &mut weather, &mut runs, output, result).await?
    };
    report["schema"] = json!("flexpart-gpu.m1-scale-candidate.v1");
    report["mode"] = json!(mode);
    report["workload"] = json!({"id": workload.id, "sha256": sha256_hex(&workload_bytes)});
    report["preparation_sha256"] = json!(sha256_hex(&preparation_bytes));
    report["executable_sha256"] = json!(sha256_hex(&fs::read(std::env::current_exe()?)?));
    report["adapter"] = json!(adapter);
    report["device_limits"] = device_limits(&ctx);
    if cohort_run.is_none() {
        report["particles"] = json!(runs.iter().map(|r| r.count).sum::<usize>());
    }
    if !matches!(mode, "adoption" | "cohorts") {
        report["output"] = json!(output.description());
    }
    report["startup"] = json!({"context_ms": context_ms, "driver_ms": driver_ms,
        "preparer_ms": preparer_ms});
    report["heights_m_agl"] = json!(weather.heights().await?);
    if mode == "science" {
        report["cases"] = runs
            .iter()
            .map(|run| (run.id.clone(), json!(run.checkpoints)))
            .collect::<serde_json::Map<_, _>>()
            .into();
    }
    if output == Output::Exits {
        let observed = &runs[0].exits;
        report["exits"] = json!({"live_by_step": observed.live_by_step,
            "state_sha256_by_step": observed.state_sha256_by_step, "tracks": observed.tracks});
    }
    if options.native {
        report["native_weather"] = native_weather_report(&weather);
    }
    let (grid, workers) = (&preparation.grid, weather.geometry_workers());
    report["geometry_workers"] = json!({"allowed": workers.count(),
        "used": workers.used_for(grid.nx, grid.ny, preparation.model_levels)});
    report["process_wall_ms"] = json!(milliseconds(process));
    report["state"] = json!("COMPLETE");
    write_new(&result.join("report.json"), &report)
}

const USAGE: &str = "\
usage: m1-scale-run science WORKLOAD.json PREPARED_DIR NEW_OUTPUT_DIR
       m1-scale-run performance WORKLOAD.json PREPARED_DIR NEW_OUTPUT_DIR OUTPUT PARTICLES
         OUTPUT: ledger|checkpoints|checkpoints-when-due|resident-checkpoints|resident-final|spread-ledger
       m1-scale-run exits WORKLOAD.json PREPARED_DIR NEW_OUTPUT_DIR PARTICLES
       m1-scale-run adoption WORKLOAD.json PREPARED_DIR NEW_OUTPUT_DIR REPETITIONS
       m1-scale-run cohorts WORKLOAD.json PREPARED_DIR NEW_OUTPUT_DIR SOURCE PARTICLES COHORT RESIDENT
         SOURCE: point|spread; COHORT: largest cohort; RESIDENT: full cohorts in one batch
       m1-scale-run --native-grib MODE ...
         reads complete.grib instead of member.f32; needs the feature eccodes
       m1-scale-run --geometry-workers N MODE ...
         threads of the vertical geometry; the results do not depend on it
       m1-scale-run --weather-cache HOST_BYTES GPU_BYTES cohorts ...
         budgets for prepared analyses that the next batch reuses; the results do not depend on it
       m1-scale-run [--geometry-workers N] plan|simulate WORKLOAD.json DATASET.json NEW_OUTPUT_DIR
         a declared population on a verified dataset.json; needs the feature eccodes
       m1-scale-run [--geometry-workers N] audit DATASET.json NEW_OUTPUT_DIR PROCESSES
         admits every analysis of a dataset on the host, without a device; needs the feature eccodes
       m1-scale-run --observe-allocator simulate ...
         adds the peaks of the device allocator by phase; same results, but no timing evidence";

/// Selects the native files. Without it every mode reads the files of its registered records.
const NATIVE_WEATHER: &str = "--native-grib";
const GEOMETRY_WORKERS: &str = "--geometry-workers";
const WEATHER_CACHE: &str = "--weather-cache";
const OBSERVE_ALLOCATOR: &str = "--observe-allocator";

/// Options before the mode.
#[derive(Debug, Default, PartialEq)]
struct Options {
    native: bool,
    /// `None` keeps the default of the weather stream.
    geometry_workers: Option<GeometryWorkers>,
    weather_cache: WeatherMemory,
    observe_allocator: bool,
}

impl Options {
    /// Remove the options from the front of the arguments.
    fn take(arguments: &mut Vec<String>) -> Result<Self> {
        let mut options = Self::default();
        while let Some(name) = arguments.first().filter(|first| first.starts_with("--")) {
            match name.as_str() {
                NATIVE_WEATHER => options.native = true,
                OBSERVE_ALLOCATOR => options.observe_allocator = true,
                GEOMETRY_WORKERS => {
                    let count = arguments.get(1).context(USAGE)?.parse()?;
                    options.geometry_workers = Some(GeometryWorkers::new(count)?);
                    arguments.remove(0);
                }
                WEATHER_CACHE => {
                    options.weather_cache = WeatherMemory {
                        host_bytes: arguments.get(1).context(USAGE)?.parse()?,
                        gpu_bytes: arguments.get(2).context(USAGE)?.parse()?,
                    };
                    arguments.drain(..2);
                }
                _ => bail!("{USAGE}"),
            }
            arguments.remove(0);
        }
        Ok(options)
    }
}

fn main() -> Result<()> {
    let mut arguments: Vec<_> = std::env::args().skip(1).collect();
    let options = Options::take(&mut arguments)?;
    if let Some("audit" | "audit-part") = arguments.first().map(String::as_str) {
        return audit_dataset(&arguments, &options);
    }
    let on_dataset = matches!(
        arguments.first().map(String::as_str),
        Some("plan" | "simulate")
    );
    let cohorts = arguments.first().is_some_and(|mode| mode == "cohorts");
    ensure!(
        matches!(
            (on_dataset, cohorts, arguments.len()),
            (true, _, 4) | (false, true, 8) | (false, false, 4..=6)
        ),
        "{USAGE}"
    );
    ensure!(
        cohorts || options.weather_cache == WeatherMemory::NONE,
        "only the mode cohorts passes the horizon more than once"
    );
    ensure!(
        !options.observe_allocator || arguments[0] == "simulate",
        "only the mode simulate reports the device allocator by phase"
    );
    // Profiling would wait after every step, and the other switches select other paths.
    for (key, value) in [
        ("FLEXPART_GPU_PROFILE", "0"),
        ("FLEXPART_GPU_PBL_CPU", "0"),
        ("FLEXPART_GPU_VALIDATION", "0"),
        ("FLEXPART_GPU_COMPACTION", "0"),
        ("FLEXPART_GPU_SOFTWARE", "0"),
    ] {
        ensure!(
            std::env::var(key).as_deref() == Ok(value),
            "{key} must be explicitly {value}"
        );
    }
    if on_dataset {
        return run_on_dataset(&arguments, &options);
    }
    pollster::block_on(execute(&arguments, options))
}

/// The modes `plan` and `simulate` (#612). The workload declares what the other options set.
#[cfg(feature = "eccodes")]
fn run_on_dataset(arguments: &[String], options: &Options) -> Result<()> {
    ensure!(
        !options.native && options.weather_cache == WeatherMemory::NONE,
        "{} always reads complete.grib, and its workload declares the weather cache",
        arguments[0]
    );
    let request = dataset_run::Request {
        plan_only: arguments[0] == "plan",
        workload: PathBuf::from(&arguments[1]),
        dataset: PathBuf::from(&arguments[2]),
        folder: PathBuf::from(&arguments[3]),
        geometry_workers: options.geometry_workers,
        observe_allocator: options.observe_allocator,
        hardware_only: true,
    };
    pollster::block_on(dataset_run::execute(&request))
}

#[cfg(not(feature = "eccodes"))]
fn run_on_dataset(arguments: &[String], _: &Options) -> Result<()> {
    bail!("{} needs a build with the feature eccodes", arguments[0])
}

/// The mode `audit` (#813), and `audit-part`, which it starts for each of its processes.
#[cfg(feature = "eccodes")]
fn audit_dataset(arguments: &[String], options: &Options) -> Result<()> {
    let plain = Options {
        geometry_workers: options.geometry_workers,
        ..Options::default()
    };
    ensure!(*options == plain, "{USAGE}");
    let workers = options
        .geometry_workers
        .unwrap_or_else(GeometryWorkers::recommended);
    let arguments: Vec<&str> = arguments.iter().map(String::as_str).collect();
    match arguments[..] {
        ["audit", dataset, folder, processes] => dataset_audit::audit(
            Path::new(dataset),
            Path::new(folder),
            processes.parse()?,
            workers,
        ),
        ["audit-part", dataset, file, part, parts] => dataset_audit::audit_part(
            Path::new(dataset),
            Path::new(file),
            (part.parse()?, parts.parse()?),
            workers,
        ),
        _ => bail!("{USAGE}"),
    }
}

#[cfg(not(feature = "eccodes"))]
fn audit_dataset(arguments: &[String], _: &Options) -> Result<()> {
    bail!("{} needs a build with the feature eccodes", arguments[0])
}

#[path = "m1-scale-run/cohorts.rs"]
mod cohorts;

#[cfg(feature = "eccodes")]
#[path = "m1-scale-run/dataset_audit.rs"]
mod dataset_audit;

#[cfg(feature = "eccodes")]
#[path = "m1-scale-run/dataset_run.rs"]
mod dataset_run;

#[cfg(feature = "eccodes")]
#[path = "m1-scale-run/host_memory.rs"]
mod host_memory;

#[cfg(feature = "eccodes")]
#[path = "m1-scale-run/native_weather.rs"]
mod native_weather;

// Identity benchmark of #547 and #553. Test builds only.
#[cfg(test)]
#[path = "m1-scale-run/identity_cost.rs"]
mod identity_cost;

// Cost of each part of the preparation (#570). Test builds only.
#[cfg(test)]
#[path = "m1-scale-run/preparation_cost.rs"]
mod preparation_cost;

// Workers of the vertical geometry (#588). Test builds only.
#[cfg(test)]
#[path = "m1-scale-run/geometry_workers.rs"]
mod geometry_workers;

// Air density on complete analyses and its memory (#625). Test builds only.
#[cfg(test)]
#[path = "m1-scale-run/density_memory.rs"]
mod density_memory;

#[cfg(all(test, feature = "eccodes"))]
#[path = "m1-scale-run/native_weather_tests.rs"]
mod native_weather_tests;

#[cfg(all(test, feature = "eccodes"))]
#[path = "m1-scale-run/dataset_run_tests.rs"]
mod dataset_run_tests;

#[cfg(all(test, feature = "eccodes"))]
#[path = "m1-scale-run/prepared_decoder.rs"]
mod prepared_decoder;

#[cfg(test)]
mod tests {
    use super::*;
    use flexpart_gpu::meteorology::Requirements;

    fn preparation() -> Preparation {
        serde_json::from_value(json!({
            "schema": PREPARATION_SCHEMA, "state": "PASS", "domain": "t",
            "grid": {"nx": 2, "ny": 2, "xlon0_deg": -10.0, "ylat0_deg": 40.0, "dx_deg": 0.25, "dy_deg": 0.25},
            "model_levels": 2, "hybrid_a_interface_pa": [0.0, 1000.0, 0.0],
            "hybrid_b_interface": [0.0, 0.5, 1.0],
            "bundle": {"file": "member.f32",
                "surface": ["surface_pressure", "orography"], "model_level": ["temperature"]},
            "members": {}
        }))
        .expect("synthetic preparation")
    }

    fn bundle(samples: &[f32]) -> (tempfile::TempDir, PathBuf, PreparedMember) {
        let folder = tempfile::tempdir().expect("temporary directory");
        let path = folder.path().join("member.f32");
        let bytes: &[u8] = bytemuck::cast_slice(samples);
        fs::write(&path, bytes).expect("bundle");
        let sha256 = BTreeMap::from([
            ("member.f32".to_string(), sha256_hex(bytes)),
            ("fort.15".to_string(), "source".to_string()),
        ]);
        let member = PreparedMember {
            epoch_s: 782_935_200,
            sha256,
        };
        (folder, path, member)
    }

    /// The 24 accepted point releases of #466 on their retained weather, with both orders of the
    /// transport sampler (#618). On the accepted adapter both have to give the accepted tracks and
    /// ledgers. Another adapter proves only that the two orders agree.
    #[test]
    #[ignore = "needs an adapter, FLEXPART_GPU_618_PREPARED (stage B of #466) and FLEXPART_GPU_618_ACCEPTED (its report.json)"]
    fn test_m1_scale_science_cases_do_not_depend_on_the_transport_order() {
        use flexpart_gpu::simulation::TransportSamplingOrder;
        let path = |name| PathBuf::from(std::env::var(name).expect(name));
        let folder = path("FLEXPART_GPU_618_PREPARED");
        let accepted = fs::read(path("FLEXPART_GPU_618_ACCEPTED")).expect("accepted report");
        let accepted: Value = serde_json::from_slice(&accepted).expect("accepted report");
        let workload = fs::read("fixtures/scale/m1-scale-b-v1.json").expect("workload");
        let workload: Workload = serde_json::from_slice(&workload).expect("workload");
        let receipt = fs::read(folder.join("preparation.json")).expect("preparation");
        assert_eq!(accepted["preparation_sha256"], sha256_hex(&receipt));
        let preparation: Preparation = serde_json::from_slice(&receipt).expect("preparation");
        let ctx = Arc::new(pollster::block_on(GpuContext::new()).expect("required adapter"));
        let session = Session {
            workload: &workload,
            preparation: &preparation,
            species: SpeciesConfig::from_file(&workload.species_file).expect("species"),
            ctx: Arc::clone(&ctx),
        };
        let run = |order| -> Result<[Value; 2]> {
            let output = tempfile::tempdir()?;
            let mut runs = Vec::new();
            for release in &workload.science {
                let mut inputs = session.inputs(&release.id, &release.geometry(), 1, true)?;
                inputs.config.transport_sampling_order = order;
                runs.push(pollster::block_on(session.open(&release.id, 1, inputs))?);
            }
            let options = Options::take(&mut vec!["science".to_string()])?;
            let mut weather =
                pollster::block_on(open_weather(&session, &receipt, &folder, &options))?;
            let integrated = integrate(
                &session,
                &mut weather,
                &mut runs,
                Output::Report,
                output.path(),
            );
            let mut report = pollster::block_on(integrated)?;
            let cases: serde_json::Map<_, _> = runs
                .into_iter()
                .map(|run| (run.id, json!(run.checkpoints)))
                .collect();
            Ok([cases.into(), report["mass_ledgers"].take()])
        };
        let direct = run(TransportSamplingOrder::Slot).expect("direct order");
        let indexed = run(TransportSamplingOrder::CellIndex).expect("cell index order");
        assert_eq!(direct[0].as_object().map(serde_json::Map::len), Some(24));
        assert!(indexed == direct, "tracks or ledgers");
        let adapter = json!(GpuAdapterEvidence::from_context(&ctx));
        let same_adapter = adapter == accepted["adapter"];
        let equal = ["cases", "mass_ledgers"].map(|part| accepted[part].clone()) == direct;
        println!(
            "SCIENCE-B-618: 24 cases agree on {}, accepted adapter {same_adapter}, accepted values {equal}",
            adapter["name"]
        );
        assert!(equal || !same_adapter, "the accepted observation");
    }

    #[test]
    fn test_m1_scale_options_come_before_the_mode_and_are_checked() {
        let take = |text: &str| {
            let mut arguments: Vec<_> = text.split_whitespace().map(String::from).collect();
            Options::take(&mut arguments).map(|options| (options, arguments.join(" ")))
        };
        let options = |native, workers: Option<usize>| Options {
            native,
            geometry_workers: workers.map(|count| GeometryWorkers::new(count).expect("count")),
            weather_cache: WeatherMemory::NONE,
            observe_allocator: false,
        };
        let cached = Options {
            weather_cache: WeatherMemory {
                host_bytes: 5,
                gpu_bytes: 7,
            },
            ..options(true, None)
        };
        for (text, expected) in [
            ("science a", options(false, None)),
            ("--native-grib science a", options(true, None)),
            ("--geometry-workers 4 science a", options(false, Some(4))),
            (
                "--native-grib --geometry-workers 1 science a",
                options(true, Some(1)),
            ),
            ("--weather-cache 5 7 --native-grib science a", cached),
            (
                "--observe-allocator science a",
                Options {
                    observe_allocator: true,
                    ..options(false, None)
                },
            ),
        ] {
            let found = take(text).expect(text);
            assert_eq!(found, (expected, "science a".to_string()), "{text}");
        }
        for text in [
            "--other a",
            "--geometry-workers",
            "--geometry-workers 0 a",
            "--geometry-workers x a",
            "--geometry-workers 17 a",
            "--weather-cache",
            "--weather-cache 5",
            "--weather-cache 5 a",
            "--weather-cache -1 5 a",
        ] {
            assert!(take(text).is_err(), "{text}");
        }
    }

    /// The outputs of V1 and V2 keep their meaning, and each new one omits what its name says.
    #[test]
    fn test_m1_scale_outputs_read_back_only_what_they_name() {
        let day = 86_400;
        let policy = |name: &str| {
            let output = Output::performance(name).expect(name);
            let files: Vec<i64> = (1..=day / 900)
                .map(|step| step * 900)
                .filter(|elapsed| output.file_due(*elapsed, 1800, day))
                .collect();
            (
                output.reads_every_ledger(),
                output.reads_particles_when_due(),
                files,
            )
        };
        let half_hours: Vec<i64> = (1..=48).map(|index| index * 1800).collect();
        assert_eq!(policy("ledger"), (true, false, vec![]));
        assert_eq!(policy("spread-ledger"), policy("ledger"));
        assert_eq!(policy("checkpoints"), (true, false, half_hours.clone()));
        assert_eq!(
            policy("checkpoints-when-due"),
            (true, true, half_hours.clone())
        );
        assert_eq!(policy("resident-checkpoints"), (false, true, half_hours));
        assert_eq!(policy("resident-final"), (false, true, vec![day]));
        assert!(Output::performance("resident").is_none());
        assert!(Output::PERFORMANCE
            .iter()
            .all(|(name, _)| USAGE.contains(name)));
    }

    #[test]
    #[allow(clippy::cast_precision_loss)]
    fn test_m1_scale_bundle_maps_fields_in_declared_order() {
        // 2 surface fields, 2 temperature levels and 3 motion interfaces of 4 cells each.
        let samples: Vec<f32> = (0..28).map(|value| value as f32).collect();
        let (_folder, path, member) = bundle(&samples);
        let (snapshot, motion) = read_bundle(&preparation(), &member, &path).expect("bundle");
        let names: Vec<_> = snapshot.fields.iter().map(|f| f.id).collect();
        assert_eq!(
            names,
            [
                FieldId::SurfacePressure,
                FieldId::Orography,
                FieldId::Temperature
            ]
        );
        assert_eq!(snapshot.fields[1].values, samples[4..8]);
        assert_eq!(snapshot.fields[1].time.kind, TemporalKind::Static);
        assert_eq!(snapshot.fields[2].values, samples[8..16]);
        assert_eq!(snapshot.fields[2].shape, [2, 2, 2]);
        assert_eq!(motion.values, samples[16..]);
        assert_eq!(motion.provenance.source_id, "fort.15:source");
    }

    #[test]
    fn test_m1_scale_bundle_rejects_changed_bytes_and_wrong_size() {
        let (_folder, path, mut member) = bundle(&[0.0; 28]);
        member.sha256.insert("member.f32".into(), "0".repeat(64));
        assert!(read_bundle(&preparation(), &member, &path).is_err());
        for count in [0, 27, 29, 56] {
            let (_folder, path, member) = bundle(&vec![0.0; count]);
            let error = read_bundle(&preparation(), &member, &path).expect_err("wrong size");
            assert_eq!(
                error.to_string(),
                "bundle size differs from the prepared grid"
            );
        }
    }

    #[test]
    fn test_m1_scale_bundle_rejects_truncated_and_extended_files_of_a_receipt() {
        let (_folder, path, member) = bundle(&[1.0; 28]);
        let complete = fs::read(&path).expect("bundle");
        for length in [0, 1, 108, 111, 113, 116] {
            let mut bytes = complete.clone();
            bytes.resize(length, 0);
            fs::write(&path, bytes).expect("damaged bundle");
            let error = read_bundle(&preparation(), &member, &path).expect_err("damaged");
            let text = error.to_string();
            assert!(text.starts_with("bundle differs from its preparation receipt"));
        }
        fs::remove_file(&path).expect("bundle");
        assert!(read_bundle(&preparation(), &member, &path).is_err());
    }

    #[test]
    fn test_m1_scale_bundle_rejects_layouts_that_do_not_fit() {
        let (_folder, path, member) = bundle(&[0.0; 28]);
        let changes: [fn(&mut Preparation); 7] = [
            |p| p.bundle.surface.clear(),
            |p| p.bundle.model_level.push(FieldId::WindU),
            |p| p.model_levels = 3,
            |p| p.grid.nx = 0,
            |p| p.grid.nx = usize::MAX,
            |p| p.model_levels = usize::MAX,
            // The product of the cells is 0 in wrapping arithmetic.
            |p| (p.grid.nx, p.grid.ny) = (1 << (usize::BITS / 2), 1 << (usize::BITS / 2)),
        ];
        for (index, change) in changes.iter().enumerate() {
            let mut preparation = preparation();
            change(&mut preparation);
            let error = read_bundle(&preparation, &member, &path).expect_err("layout");
            assert_eq!(
                error.to_string(),
                "bundle size differs from the prepared grid",
                "change {index}"
            );
        }
    }

    /// The decoder keeps every bit. The validation that every preparation runs refuses the values.
    #[test]
    fn test_m1_scale_bundle_keeps_bits_and_nonfinite_values_are_rejected() {
        let mut samples = [1.0_f32; 28];
        let special = [0x8000_0000, 0x0000_0001, 0x7F7F_FFFF, 0x3F80_0001];
        samples[4..8].copy_from_slice(&special.map(f32::from_bits));
        let (_folder, path, member) = bundle(&samples);
        let (snapshot, _) = read_bundle(&preparation(), &member, &path).expect("bundle");
        let bits: Vec<u32> = snapshot.fields[1]
            .values
            .iter()
            .map(|value| value.to_bits())
            .collect();
        assert_eq!(bits, special);
        let nothing_required = Requirements {
            required_fields: std::iter::empty().collect(),
        };
        snapshot.validate(&nothing_required).expect("finite bundle");

        for bits in [0x7FC0_0001, 0x7F80_0000, 0xFF80_0000] {
            samples[4] = f32::from_bits(bits);
            let (_folder, path, member) = bundle(&samples);
            let (snapshot, _) = read_bundle(&preparation(), &member, &path).expect("bundle");
            assert_eq!(snapshot.fields[1].values[0].to_bits(), bits);
            assert!(snapshot.validate(&nothing_required).is_err(), "{bits:x}");
        }
    }
}
