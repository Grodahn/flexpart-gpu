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
//!
//! Only the two analyses of the current bracket are resident. The next one replaces the
//! older one, as in `getfields_mod.f90`. All analyses share the heights of the first one.
//!
//! Every step reads the device mass ledger, which carries the sticky status of the run. Only the two
//! `resident` outputs of `performance` do not (#549): there the driver confirms the status at each
//! output and at the end, and the report says that the ledger of the single steps is missing.
#![warn(clippy::all, clippy::pedantic)]

use anyhow::{bail, ensure, Context, Result};
use flexpart_gpu::{
    config::{ReleaseConfig, SpeciesConfig},
    coords::GridDomain,
    gpu::{
        shared_height::{
            PreparedSharedHeightUv, SharedHeightInitialization, SharedHeightPreparer,
            SharedHeightSource, SharedHeightTarget,
        },
        shared_height_w::{PreparedSharedHeightW, SharedHeightWPreparer, SharedHeightWSource},
        GpuAdapterClass, GpuAdapterEvidence, GpuContext,
    },
    io::TimeBoundsBehavior,
    meteorology::{
        vertical::{
            reconstruct_vertical_geometry_with_motion, NativeVerticalMotion,
            NativeVerticalMotionKind, NativeVerticalMotionProvenance, NativeVerticalMotionSign,
            NativeVerticalMotionUnit, VerticalTransformResult,
        },
        Axis, Calendar, ContentIdentityScheme, Field, FieldId, FieldTime, HorizontalGrid,
        HorizontalStaggering, IdentifiedSnapshot, LongitudeDomain, Requirements, SchemaIdentity,
        Snapshot, StorageOrder, TemporalKind, VerticalCoordinate, VerticalCoordinateKind,
        VerticalOrdering, VerticalReference, VerticalStaggering, FIELD_SPECS,
    },
    particles::Particle,
    physics::VelocityToGridScale,
    release::ReleaseTime,
    simulation::{
        CanonicalMeteorologyBracket, CanonicalMeteorologySlot, ForwardStepForcing,
        ForwardTimeLoopConfig, ForwardTimeLoopDriver, ForwardTimeLoopMode,
        ForwardXDisplacementScaling, ProvisionalOutput, TransportSettlingConfig,
    },
    validation::mass_ledger::{
        LedgerStep, MassLedger, MassLedgerSchema, SpeciesRequest, MASS_LEDGER_RELATIVE_TOLERANCE,
    },
};
use serde::Deserialize;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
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

/// One analysis with its geometry and its resident winds.
struct Member {
    stamp: String,
    epoch: i64,
    snapshot: IdentifiedSnapshot,
    geometry: VerticalTransformResult,
    uv: Arc<PreparedSharedHeightUv>,
    w: Arc<PreparedSharedHeightW>,
}

fn sha256_hex(bytes: &[u8]) -> String {
    format!("{:x}", Sha256::digest(bytes))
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
    let (cells, levels) = (grid.nx * grid.ny, preparation.model_levels);
    let samples: Vec<f32> = bytes
        .as_chunks::<4>()
        .0
        .iter()
        .map(|word| f32::from_le_bytes(*word))
        .collect();
    let layout = &preparation.bundle;
    ensure!(
        samples.len()
            == cells * (layout.surface.len() + layout.model_level.len() * levels + levels + 1),
        "bundle size differs from the prepared grid"
    );
    let mut rest = samples.as_slice();
    let mut take = |count: usize| {
        let (head, tail) = rest.split_at(count);
        rest = tail;
        head.to_vec()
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

/// Load analyses one after the other and prepare them against one height target.
struct Loader<'a> {
    ctx: &'a GpuContext,
    preparation: &'a Preparation,
    folder: &'a Path,
    uv: SharedHeightPreparer,
    w: SharedHeightWPreparer,
    target: Option<SharedHeightTarget>,
    records: Vec<Value>,
}

impl<'a> Loader<'a> {
    async fn new(
        ctx: &'a GpuContext,
        preparation: &'a Preparation,
        folder: &'a Path,
    ) -> Result<Self> {
        Ok(Self {
            ctx,
            preparation,
            folder,
            uv: SharedHeightPreparer::new(ctx).await?,
            w: SharedHeightWPreparer::new(ctx).await?,
            target: None,
            records: Vec::new(),
        })
    }

    async fn load(&mut self, stamp: &str) -> Result<Member> {
        let member = self
            .preparation
            .members
            .get(stamp)
            .with_context(|| format!("no prepared analysis {stamp}"))?;
        let path = self.folder.join("members").join(stamp);
        let decode = Instant::now();
        let (snapshot, motion) = read_bundle(
            self.preparation,
            member,
            &path.join(&self.preparation.bundle.file),
        )?;
        // The one identity of this analysis. Every bracket that adopts it uses this value.
        let identity = Instant::now();
        let snapshot = IdentifiedSnapshot::new(snapshot)?;
        let identity_ms = milliseconds(identity);
        let decode_ms = milliseconds(decode);
        let geometry_timer = Instant::now();
        let geometry = reconstruct_vertical_geometry_with_motion(&snapshot, &motion)?;
        let geometry_ms = milliseconds(geometry_timer);
        let upload = Instant::now();
        let view = geometry.runtime_view()?;
        let source = SharedHeightSource::upload(self.ctx, &snapshot, view)?;
        let mut encoder = self
            .ctx
            .device
            .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
        if self.target.is_none() {
            self.target = Some(self.uv.initialize(
                self.ctx,
                &source,
                SharedHeightInitialization::RegionalMother,
                &mut encoder,
            )?);
        }
        let target = self.target.as_ref().context("height target")?;
        let uv = Arc::new(self.uv.prepare(self.ctx, &source, target, &mut encoder)?);
        let motion_source =
            SharedHeightWSource::upload(self.ctx, &snapshot, view, Arc::clone(&uv))?;
        let w = Arc::new(self.w.prepare(self.ctx, &motion_source, &mut encoder)?);
        self.ctx.queue.submit(Some(encoder.finish()));
        let upload_ms = milliseconds(upload);
        // This small readback of the statuses also waits for the preparation on the device.
        let wait = Instant::now();
        w.release_native_uploads(self.ctx)
            .await
            .with_context(|| format!("U/V/W preparation of {stamp}"))?;
        self.records.push(
            json!({"analysis": stamp, "read_and_hash_ms": decode_ms,
            "identity_part_ms": identity_ms, "geometry_ms": geometry_ms,
            "upload_encode_submit_ms": upload_ms, "device_wait_and_status_ms": milliseconds(wait)}),
        );
        Ok(Member {
            stamp: stamp.to_string(),
            epoch: member.epoch_s,
            snapshot,
            geometry,
            uv,
            w,
        })
    }

    /// Prepared U, V and W of a member as the device samples them.
    async fn prepared_winds(&self, member: &Member) -> Result<Vec<u8>> {
        let [u, v] = member.uv.read_winds(self.ctx).await?;
        let mut bytes = Vec::new();
        for values in [u, v, member.w.read_wind(self.ctx).await?] {
            bytes.extend_from_slice(bytemuck::cast_slice(&values));
        }
        Ok(bytes)
    }

    async fn heights(&self) -> Result<Vec<f32>> {
        let target = self.target.as_ref().context("height target")?;
        Ok(target.read_heights(self.ctx).await?)
    }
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

impl Session<'_> {
    async fn run(&self, id: &str, geometry: &str, count: usize, sync: bool) -> Result<Run> {
        let w = self.workload;
        let grid = &self.preparation.grid;
        let source = format!(
            "NAME={id},START={start},END={start},{geometry},VERTICAL_REF=agl,MASS_KG={},PARTICLES={count},SPECIES={}",
            w.mass_kg_per_particle * f64::from(u32::try_from(count)?),
            self.species.name,
            start = w.start,
        );
        let species = [self.species.clone()];
        let declared = ReleaseConfig::parse_many(&source, Path::new(&w.id))?;
        let releases = ReleaseConfig::normalize_forward_mass(&declared, &species)?;
        #[allow(clippy::cast_possible_truncation)] // declared 0.25 degree spacing
        let dy_deg = grid.dy_deg as f32;
        let config = ForwardTimeLoopConfig {
            transport_settling: Some(TransportSettlingConfig {
                species: species.to_vec(),
                ..TransportSettlingConfig::default()
            }),
            start_timestamp: w.start.clone(),
            end_timestamp: w.end.clone(),
            timestep_seconds: w.dt_seconds,
            time_bounds_behavior: TimeBoundsBehavior::Strict,
            x_displacement_scaling: ForwardXDisplacementScaling::StageLocalLatitude,
            velocity_to_grid_scale: VelocityToGridScale {
                // windfields_mod.f90:547 uses binary32 for the regional Y conversion.
                y_grid_per_meter: 180.0 / (dy_deg * EARTH_RADIUS_M * std::f32::consts::PI),
                ..VelocityToGridScale::IDENTITY
            },
            sync_particle_store_each_step: sync,
            collect_deposition_probabilities_each_step: false,
            ..ForwardTimeLoopConfig::default()
        };
        let domain = GridDomain {
            xlon0: grid.xlon0_deg,
            ylat0: grid.ylat0_deg,
            dx: grid.dx_deg,
            dy: grid.dy_deg,
            nx: grid.nx,
            ny: grid.ny,
        };
        let driver = ForwardTimeLoopDriver::new_on_context(
            Arc::clone(&self.ctx),
            config,
            &releases,
            &species,
            domain,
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

/// The bracket of two prepared analyses, as every mode hands it to the driver.
fn bracket_of<'m>(
    first: &'m Member,
    second: &'m Member,
) -> Result<CanonicalMeteorologyBracket<'m>> {
    Ok(CanonicalMeteorologyBracket::from_shared_height_vector(
        [&first.snapshot, &second.snapshot],
        [
            first.geometry.runtime_view()?,
            second.geometry.runtime_view()?,
        ],
        [Arc::clone(&first.uv), Arc::clone(&second.uv)],
        [Arc::clone(&first.w), Arc::clone(&second.w)],
    )?)
}

/// Adopt the first bracket of the run repeatedly, each time as a new one, and time its parts (#473).
///
/// `unit` holds the cost of one operation on each complete snapshot, outside the adoption time.
async fn adopt_only(run: &Run, loader: &mut Loader<'_>, repetitions: usize) -> Result<Value> {
    ensure!(repetitions > 0, "at least one adoption");
    let start = run.driver.current_time_seconds();
    let stamps: Vec<String> = loader
        .preparation
        .members
        .iter()
        .filter(|(_, member)| member.epoch_s >= start)
        .take(2)
        .map(|(stamp, _)| stamp.clone())
        .collect();
    ensure!(stamps.len() == 2, "no bracket at the start of the run");
    let members = [
        loader.load(&stamps[0]).await?,
        loader.load(&stamps[1]).await?,
    ];
    let mut adoptions = Vec::new();
    let mut unit = Vec::new();
    for _ in 0..repetitions {
        let timer = Instant::now();
        let bracket = bracket_of(&members[0], &members[1])?;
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
        for (member, adopted) in members.iter().zip(&identity.source_snapshot_sha256) {
            unit.push(snapshot_costs(member, adopted)?);
        }
    }
    Ok(json!({"adoptions": adoptions, "unit": unit, "analyses": loader.records}))
}

/// Time each complete pass over one snapshot, and compare the adopted identity with its data.
fn snapshot_costs(member: &Member, adopted: &str) -> Result<Value> {
    let snapshot: &Snapshot = &member.snapshot;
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
    Ok(json!({"analysis": member.stamp, "snapshot_sha256": digest,
        "identity_scheme": ContentIdentityScheme::CURRENT,
        "value_bytes": 4 * snapshot.fields.iter().map(|f| f.values.len()).sum::<usize>(),
        "identity_ms": identity_ms, "clone_ms": clone_ms,
        "validate_ms": validate_ms}))
}

/// Integrate all runs through the brackets and record the wall time of each part.
#[allow(clippy::too_many_lines)] // one linear sequence with adjacent timing boundaries
async fn integrate(
    session: &Session<'_>,
    loader: &mut Loader<'_>,
    runs: &mut [Run],
    output: Output,
    folder: &Path,
) -> Result<Value> {
    let w = session.workload;
    let start = ReleaseTime::parse_utc(&w.start)?.unix_seconds();
    let end = ReleaseTime::parse_utc(&w.end)?.unix_seconds();
    let stamps: Vec<(String, i64)> = session
        .preparation
        .members
        .iter()
        .map(|(stamp, member)| (stamp.clone(), member.epoch_s))
        .filter(|(_, epoch)| *epoch >= start)
        .collect();
    ensure!(
        stamps.first().map(|s| s.1) == Some(start)
            && stamps.last().is_some_and(|s| s.1 >= end)
            && stamps.windows(2).all(|p| p[0].1 < p[1].1),
        "analyses must cover the run from an exact first analysis"
    );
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
    let mut first = loader.load(&stamps[0].0).await?;
    if output == Output::Report {
        prepared.push(save_winds(loader, &first, folder).await?);
    }
    for (index, (stamp, epoch)) in stamps.iter().enumerate().skip(1) {
        if first.epoch >= end {
            break;
        }
        let second = loader.load(stamp).await?;
        if output == Output::Report {
            prepared.push(save_winds(loader, &second, folder).await?);
        }
        let closing = *epoch >= end || index + 1 == stamps.len();
        let mut owners = Vec::new();
        let adoption = Instant::now();
        // Every driver adopts the same bracket through one slot, so its identity is checked once.
        let bracket = bracket_of(&first, &second)?;
        let mut slot = CanonicalMeteorologySlot::default();
        for run in runs.iter() {
            let prepared = run
                .driver
                .prepare_canonical_meteorology(bracket.clone(), &mut slot)?;
            owners.push(Arc::clone(prepared.resources()));
        }
        let adoption_ms = milliseconds(adoption);
        for time in (first.epoch..second.epoch.min(end)).step_by(usize::try_from(w.dt_seconds)?) {
            let mut row = json!({"epoch_s": time, "adoption_ms": if time == first.epoch {adoption_ms} else {0.0}});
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
        if closing {
            // The inclusive final boundary closes the ledger without transport.
            for (run, owner) in runs.iter_mut().zip(&owners) {
                run.driver.run_timestep(owner.as_ref(), &forcing).await?;
                run.ledger
                    .push(run.driver.download_mass_ledger_step().await?);
            }
        }
        drop(owners);
        first = second;
    }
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
    Ok(
        json!({"integration_wall_ms": integration_ms, "confirmed_wall_ms": milliseconds(total),
        "steps": steps, "last_checkpoint": last_checkpoint, "checkpoint_files": checkpoint_files,
        "prepared_winds": prepared, "analyses": loader.records, "mass_ledgers": ledgers,
        "simulated_seconds": end - start}),
    )
}

/// Keep the winds that the device samples, for the comparison with the original fields.
async fn save_winds(loader: &Loader<'_>, member: &Member, folder: &Path) -> Result<Value> {
    let bytes = loader.prepared_winds(member).await?;
    let name = format!("{}.prepared.f32", member.stamp);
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

async fn execute(arguments: &[String]) -> Result<()> {
    let process = Instant::now();
    let (mode, output) = match (arguments[0].as_str(), arguments.get(4).map(String::as_str)) {
        ("science", None) => ("science", Output::Report),
        ("exits", Some(_)) => ("exits", Output::Exits),
        ("performance", Some(name)) => (
            "performance",
            Output::performance(name).with_context(|| USAGE)?,
        ),
        ("adoption", Some(_)) => ("adoption", Output::Ledger),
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
    let mut runs = session.runs(mode, output, &arguments[4..]).await?;
    let driver_ms = milliseconds(timer);
    let timer = Instant::now();
    let mut loader = Loader::new(&ctx, &preparation, folder).await?;
    let preparer_ms = milliseconds(timer);
    let mut report = if mode == "adoption" {
        adopt_only(&runs[0], &mut loader, arguments[4].parse()?).await?
    } else {
        integrate(&session, &mut loader, &mut runs, output, result).await?
    };
    report["schema"] = json!("flexpart-gpu.m1-scale-candidate.v1");
    report["mode"] = json!(mode);
    report["workload"] = json!({"id": workload.id, "sha256": sha256_hex(&workload_bytes)});
    report["preparation_sha256"] = json!(sha256_hex(&preparation_bytes));
    report["executable_sha256"] = json!(sha256_hex(&fs::read(std::env::current_exe()?)?));
    report["adapter"] = json!(adapter);
    report["device_limits"] = device_limits(&ctx);
    report["particles"] = json!(runs.iter().map(|r| r.count).sum::<usize>());
    if mode != "adoption" {
        report["output"] = json!(output.description());
    }
    report["startup"] = json!({"context_ms": context_ms, "driver_ms": driver_ms,
        "preparer_ms": preparer_ms});
    report["heights_m_agl"] = json!(loader.heights().await?);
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
    report["process_wall_ms"] = json!(milliseconds(process));
    report["state"] = json!("COMPLETE");
    write_new(&result.join("report.json"), &report)
}

const USAGE: &str = "\
usage: m1-scale-run science WORKLOAD.json PREPARED_DIR NEW_OUTPUT_DIR
       m1-scale-run performance WORKLOAD.json PREPARED_DIR NEW_OUTPUT_DIR OUTPUT PARTICLES
         OUTPUT: ledger|checkpoints|checkpoints-when-due|resident-checkpoints|resident-final|spread-ledger
       m1-scale-run exits WORKLOAD.json PREPARED_DIR NEW_OUTPUT_DIR PARTICLES
       m1-scale-run adoption WORKLOAD.json PREPARED_DIR NEW_OUTPUT_DIR REPETITIONS";

fn main() -> Result<()> {
    let arguments: Vec<_> = std::env::args().skip(1).collect();
    ensure!(matches!(arguments.len(), 4..=6), "{USAGE}");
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
    pollster::block_on(execute(&arguments))
}

// Identity benchmark of #547 and #553. Test builds only.
#[cfg(test)]
#[path = "m1-scale-run/identity_cost.rs"]
mod identity_cost;

// Cost of each part of the preparation (#570). Test builds only.
#[cfg(test)]
#[path = "m1-scale-run/preparation_cost.rs"]
mod preparation_cost;

#[cfg(all(test, feature = "eccodes"))]
#[path = "m1-scale-run/prepared_decoder.rs"]
mod prepared_decoder;

#[cfg(test)]
mod tests {
    use super::*;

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
        let (_folder, path, member) = bundle(&[0.0; 27]);
        assert!(read_bundle(&preparation(), &member, &path).is_err());
    }
}
