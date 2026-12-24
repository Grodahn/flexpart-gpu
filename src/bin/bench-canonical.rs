//! Issue #225 `early-11.1-v2` instrumentation of the actual canonical production driver.
//!
//! The binary times `ForwardTimeLoopDriver::run_timestep` on the #190 prepared
//! shared-height U/V/W vector: genuine #184 `SharedHeightSource`/`SharedHeightPreparer`
//! (`RegionalMother`) and #188 `SharedHeightWSource`/`SharedHeightWPreparer` preparation
//! on the driver's own context, from a declared native pressure-velocity omega through
//! the existing #30 normalization. It never builds the legacy #173 bracket, never uses
//! the legacy diagnostic timestep and never substitutes a CPU calculation.
//!
//! `early-11.1-v2` is the stable identity of the separately timed candidate scenario.
//! `early-11.2-paired-v1` (#199) is the successor that FLEXPART 11.2 also executes: same
//! regional weather bytes, release, clock and final particle output. Its excluded warm-up
//! is a complete run of a separate driver, so the measured driver starts at the release.
#![warn(clippy::all, clippy::pedantic)]

use anyhow::{ensure, Context, Result};
use flexpart_gpu::{
    config::ReleaseConfig,
    coords::{dx_meters_at_latitude, GridDomain},
    gpu::{
        download_buffer_typed,
        shared_height::{
            PreparedSharedHeightUv, SharedHeightInitialization, SharedHeightPreparer,
            SharedHeightSource, SharedHeightTarget,
        },
        shared_height_w::{PreparedSharedHeightW, SharedHeightWPreparer, SharedHeightWSource},
        GpuAdapterClass, GpuAdapterEvidence, GpuContext,
    },
    meteorology::{
        vertical::{
            reconstruct_vertical_geometry_with_motion, NativeVerticalMotion,
            NativeVerticalMotionKind, NativeVerticalMotionProvenance, NativeVerticalMotionSign,
            NativeVerticalMotionUnit, VerticalTransformResult,
        },
        FieldId, SignConvention, Snapshot, TemporalKind, Unit, VerticalStaggering, FIELD_SPECS,
    },
    particles::Particle,
    physics::VelocityToGridScale,
    release::ReleaseTime,
    simulation::{
        CanonicalMeteorologyBracket, CanonicalMeteorologyResources, CanonicalMeteorologySlot,
        ForwardStepForcing, ForwardTimeLoopConfig, ForwardTimeLoopDriver, ForwardTimeLoopMode,
        ForwardXDisplacementScaling, TransportSettlingConfig,
    },
};
use serde::Deserialize;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{path::Path, sync::Arc, time::Instant};

/// Manifest schema and series of the separately timed candidate workload.
const MANIFEST_SCHEMA: &str = "flexpart-gpu.early-benchmark.v2";
const SERIES: &str = "early-11.1-v2";
const REPORT_SCHEMA: &str = "flexpart-gpu.canonical-benchmark-run.v2";
/// Manifest schema, series and report of the workload shared with FLEXPART 11.2.
const PAIRED_MANIFEST_SCHEMA: &str = "flexpart-gpu.early-benchmark.v3";
const PAIRED_SERIES: &str = "early-11.2-paired-v1";
const PAIRED_REPORT_SCHEMA: &str = "flexpart-gpu.canonical-benchmark-run.v3";
/// #184/#188 resident completion status; every other value is a failure.
const PREPARED_STATUS_COMPLETE: u32 = 2;
/// Original regional `eps = nxmax/3.e5` scaled by `100.` (`advance_mod.f90:879,893`).
/// Recorded for provenance only; the production driver applies its own copy.
const TOP_MARGIN_EPS_DIVISOR: f32 = 3.0e5;
const TOP_MARGIN_SCALE_M: f32 = 100.0;
/// Operators that #273's dispatch-trace test proves for this mode without compaction.
const DETERMINISTIC_OPERATORS: [&str; 4] = [
    "release",
    "resident-petterssen",
    "ledger-audit",
    "ledger-publish",
];

/// Registered workload; it selects the warm-up, synchronization and output scope.
#[derive(Clone, Copy, Default, PartialEq, Eq, Debug)]
enum Series {
    #[default]
    SeparateV2,
    Paired,
}

impl Series {
    fn of(document: &Value) -> Result<Self> {
        [
            (Self::SeparateV2, MANIFEST_SCHEMA),
            (Self::Paired, PAIRED_MANIFEST_SCHEMA),
        ]
        .into_iter()
        .find(|(series, schema)| document["schema"] == *schema && document["series"] == series.id())
        .map(|(series, _)| series)
        .context("manifest is not a registered series")
    }

    fn id(self) -> &'static str {
        match self {
            Self::SeparateV2 => SERIES,
            Self::Paired => PAIRED_SERIES,
        }
    }

    fn release_name(self) -> &'static str {
        match self {
            Self::SeparateV2 => "BENCH-EARLY-11.1-V2",
            Self::Paired => "BENCH-EARLY-11.2-PAIRED-V1",
        }
    }

    /// Per-step profiling waits for the device and would change the paired execution.
    fn profile_setting(self) -> &'static str {
        match self {
            Self::SeparateV2 => "1",
            Self::Paired => "0",
        }
    }
}

#[derive(Deserialize, Clone)]
#[serde(deny_unknown_fields)]
struct Scenario {
    #[serde(skip)]
    series: Series,
    steps: usize,
    dt_seconds: i64,
    start_timestamp: String,
    end_timestamp: String,
    coverage_seconds: i64,
    /// Travel budget of the in-place warm-up; the paired series has none.
    max_warmup_steps: Option<usize>,
    source_snapshot: String,
    source_snapshot_sha256: String,
    grid: GridInput,
    meteorology: MeteorologyInput,
    transport: TransportInput,
    release: ReleaseInput,
    philox_key: [u32; 2],
    initial_philox_counter: [u32; 4],
}

#[derive(Deserialize, Clone)]
#[serde(deny_unknown_fields)]
struct GridInput {
    nx: usize,
    ny: usize,
    xlon0_deg: f64,
    ylat0_deg: f64,
    dx_deg: f64,
    dy_deg: f64,
}

/// Values whose source, unit and consumer the manifest `provenance` table records.
#[derive(Deserialize, Clone)]
#[serde(deny_unknown_fields)]
struct MeteorologyInput {
    surface_pressure_pa: f32,
    wind_u_m_s: f32,
    wind_v_m_s: f32,
    wind_u10m_m_s: f32,
    wind_v10m_m_s: f32,
    native_omega_pa_s: f32,
}

#[derive(Deserialize, Clone)]
#[serde(deny_unknown_fields)]
struct TransportInput {
    mode: String,
    x_displacement_scaling: String,
    shared_height_initialization: String,
    initial_member: usize,
}

#[derive(Deserialize, Clone)]
#[serde(deny_unknown_fields)]
struct ReleaseInput {
    lon_deg: f64,
    lat_deg: f64,
    z_m: f64,
    vertical_ref: String,
    mass_kg_per_particle: f64,
    species_name: String,
    species_pdensity_raw: String,
}

/// Accept only the registered series and their admitted existing production selections.
fn parse_manifest(document: &Value) -> Result<Scenario> {
    let series = Series::of(document)?;
    let mut s: Scenario =
        serde_json::from_value(document["candidate"].clone()).context("candidate scenario")?;
    s.series = series;
    ensure!(
        s.transport.mode == "deterministic_advection_only"
            && s.transport.x_displacement_scaling == "stage_local_latitude"
            && s.transport.shared_height_initialization == "regional_mother"
            && s.transport.initial_member < 2,
        "unsupported v2 transport selection"
    );
    ensure!(
        s.release.vertical_ref == "agl" && s.release.species_name == "AIRTRACER",
        "v2 releases the AIRTRACER carrier at an AGL height"
    );
    // The paired oracle writes the case `w` into GRIB parameter 135 (omega, Pa/s).
    // Only zero is unit-invariant; no #52 rule converts a nonzero m/s value.
    ensure!(
        s.meteorology.native_omega_pa_s.to_bits() == 0.0_f32.to_bits(),
        "nonzero native omega has no declared m/s to Pa/s rule"
    );
    ensure!(
        s.steps > 0 && s.dt_seconds > 0 && s.grid.nx > 1 && s.grid.ny > 1 && s.coverage_seconds > 0,
        "invalid v2 matrix"
    );
    match s.series {
        Series::SeparateV2 => ensure!(
            s.max_warmup_steps.is_some_and(|steps| steps >= 2),
            "v2 requires its warm-up travel budget"
        ),
        Series::Paired => {
            let window = ReleaseTime::parse_utc(&s.end_timestamp)?.unix_seconds()
                - ReleaseTime::parse_utc(&s.start_timestamp)?.unix_seconds();
            ensure!(
                s.max_warmup_steps.is_none()
                    && i64::try_from(s.steps)?.checked_mul(s.dt_seconds) == Some(window),
                "the paired run covers exactly its registered steps, without in-place warm-up"
            );
        }
    }
    ensure!(
        s.release.mass_kg_per_particle.to_bits() == 1.0_f64.to_bits(),
        "v2 requires one kg per particle"
    );
    Ok(s)
}

fn sha256_hex(bytes: &[u8]) -> String {
    format!("{:x}", Sha256::digest(bytes))
}

/// The manifest hash rule: SHA-256 after CRLF->LF, so the identity is checkout-independent.
fn text_sha256(bytes: &[u8]) -> String {
    let mut normalized = Vec::with_capacity(bytes.len());
    for (i, &byte) in bytes.iter().enumerate() {
        if !(byte == b'\r' && bytes.get(i + 1) == Some(&b'\n')) {
            normalized.push(byte);
        }
    }
    sha256_hex(&normalized)
}

fn uniform_field_values(snapshot: &mut Snapshot, id: FieldId, value: f32) -> Result<()> {
    snapshot
        .fields
        .iter_mut()
        .find(|f| f.id == id)
        .with_context(|| format!("{id:?} field"))?
        .values
        .fill(value);
    Ok(())
}

/// Add a uniform field shaped like `template`, with the canonical unit and sign of `id`.
fn push_uniform_field(
    snapshot: &mut Snapshot,
    template: FieldId,
    id: FieldId,
    value: f32,
) -> Result<()> {
    let mut field = snapshot
        .fields
        .iter()
        .find(|f| f.id == template)
        .with_context(|| format!("{template:?} template"))?
        .clone();
    let spec = FIELD_SPECS
        .iter()
        .find(|f| f.id == id)
        .context("field spec")?;
    field.id = id;
    field.unit = spec.unit;
    field.sign = spec.sign;
    field.values.fill(value);
    snapshot.fields.push(field);
    Ok(())
}

/// Replicate the declared single column onto the regional grid at one validity time.
///
/// Only manifest-declared values change: pressure, model-level and 10 m wind. No
/// field-level vertical velocity is added; W enters solely as native omega.
fn source_snapshot(s: &Scenario, column: &Snapshot, seconds: i64) -> Result<Snapshot> {
    let mut snapshot = column.clone();
    ensure!(snapshot.horizontal_grid.nx == 1 && snapshot.horizontal_grid.ny == 1);
    let grid = &mut snapshot.horizontal_grid;
    grid.nx = s.grid.nx;
    grid.ny = s.grid.ny;
    grid.xlon0_deg = s.grid.xlon0_deg;
    grid.ylat0_deg = s.grid.ylat0_deg;
    grid.dx_deg = s.grid.dx_deg;
    grid.dy_deg = s.grid.dy_deg;
    let cells = s.grid.nx.checked_mul(s.grid.ny).context("grid overflow")?;
    for field in &mut snapshot.fields {
        field.shape[0] = s.grid.nx;
        field.shape[1] = s.grid.ny;
        field.values = field.values.iter().flat_map(|v| vec![*v; cells]).collect();
        if field.time.kind != TemporalKind::Static {
            field.time.valid_time_epoch_seconds = seconds;
        }
    }
    let m = &s.meteorology;
    uniform_field_values(
        &mut snapshot,
        FieldId::SurfacePressure,
        m.surface_pressure_pa,
    )?;
    push_uniform_field(
        &mut snapshot,
        FieldId::Temperature,
        FieldId::WindU,
        m.wind_u_m_s,
    )?;
    push_uniform_field(
        &mut snapshot,
        FieldId::Temperature,
        FieldId::WindV,
        m.wind_v_m_s,
    )?;
    push_uniform_field(
        &mut snapshot,
        FieldId::Temperature2m,
        FieldId::WindU10m,
        m.wind_u10m_m_s,
    )?;
    push_uniform_field(
        &mut snapshot,
        FieldId::Temperature2m,
        FieldId::WindV10m,
        m.wind_v10m_m_s,
    )?;
    for (id, unit, sign) in [
        (
            FieldId::WindU10m,
            Unit::MeterPerSecond,
            SignConvention::PositiveEastward,
        ),
        (
            FieldId::WindV10m,
            Unit::MeterPerSecond,
            SignConvention::PositiveNorthward,
        ),
    ] {
        let field = snapshot
            .fields
            .iter()
            .find(|f| f.id == id)
            .context("10 m wind")?;
        ensure!(
            field.unit == unit && field.sign == sign,
            "10 m wind unit/sign"
        );
    }
    Ok(snapshot)
}

/// Declared native pressure velocity on model interfaces, as the pinned oracle reads it.
fn native_motion(s: &Scenario, snapshot: &Snapshot) -> Result<NativeVerticalMotion> {
    let levels = snapshot
        .fields
        .iter()
        .find(|f| f.id == FieldId::Temperature)
        .context("temperature levels")?
        .shape[2];
    let interfaces = levels.checked_add(1).context("interface overflow")?;
    Ok(NativeVerticalMotion {
        kind: NativeVerticalMotionKind::PressureVelocityOmega,
        unit: NativeVerticalMotionUnit::PascalPerSecond,
        sign: NativeVerticalMotionSign::PositivePressureIncreasing,
        vertical_staggering: VerticalStaggering::LevelInterface,
        values: vec![s.meteorology.native_omega_pa_s; s.grid.nx * s.grid.ny * interfaces],
        provenance: NativeVerticalMotionProvenance {
            source_id: format!("{}:candidate.meteorology.native_omega_pa_s", s.series.id()),
        },
    })
}

struct Sources {
    snapshots: [Snapshot; 2],
    runtimes: [VerticalTransformResult; 2],
    motion_values_sha256: String,
    column_sha256: String,
}

fn load_sources(s: &Scenario, start: i64) -> Result<Sources> {
    let column_bytes = std::fs::read(&s.source_snapshot).context("source snapshot")?;
    let column_sha256 = text_sha256(&column_bytes);
    ensure!(
        column_sha256 == s.source_snapshot_sha256,
        "source snapshot hash differs from the frozen manifest"
    );
    let column: Snapshot = serde_json::from_slice(&column_bytes)?;
    let snapshots = [
        source_snapshot(s, &column, start)?,
        source_snapshot(s, &column, start + s.coverage_seconds)?,
    ];
    let motions = [
        native_motion(s, &snapshots[0])?,
        native_motion(s, &snapshots[1])?,
    ];
    let motion_values_sha256 = sha256_hex(bytemuck::cast_slice(&motions[0].values));
    let runtimes = [
        reconstruct_vertical_geometry_with_motion(&snapshots[0], &motions[0])?,
        reconstruct_vertical_geometry_with_motion(&snapshots[1], &motions[1])?,
    ];
    Ok(Sources {
        snapshots,
        runtimes,
        motion_values_sha256,
        column_sha256,
    })
}

fn validate_particles(
    particles: &[Particle],
    count: usize,
    top: f32,
    s: &Scenario,
) -> Result<Value> {
    ensure!(particles.len() == count, "particle capacity differs");
    let max_x = f64::from(u32::try_from(s.grid.nx - 1)?);
    let max_y = f64::from(u32::try_from(s.grid.ny - 1)?);
    let mut z_min = f32::INFINITY;
    let mut z_max = f32::NEG_INFINITY;
    let mut x_max = f64::NEG_INFINITY;
    let mut mass = 0.0_f64;
    for p in particles {
        ensure!(p.is_active(), "inactive particle");
        ensure!(
            [p.pos_x, p.pos_y, p.pos_z, p.turb_u, p.turb_v, p.turb_w]
                .iter()
                .all(|v| v.is_finite()),
            "nonfinite state"
        );
        ensure!(
            p.pos_z > 0.0 && p.pos_z < top,
            "unsupported vertical boundary contact"
        );
        ensure!(
            p.grid_x() > 0.0 && p.grid_x() < max_x && p.grid_y() > 0.0 && p.grid_y() < max_y,
            "horizontal boundary contact"
        );
        // No process changes mass in this diagnostic; exact equality adds no tolerance.
        ensure!(
            p.mass.map(f32::to_bits) == [1.0_f32, 0.0, 0.0, 0.0].map(f32::to_bits),
            "mass changed"
        );
        mass += f64::from(p.mass[0]);
        z_min = z_min.min(p.pos_z);
        z_max = z_max.max(p.pos_z);
        x_max = x_max.max(p.grid_x());
    }
    Ok(
        json!({"active_particles":count,"mass_kg":mass,"min_height_m":z_min,
        "max_height_m":z_max,"max_grid_x":x_max,"top_m":top,"finite":true,
        "no_boundary_contact":true}),
    )
}

fn release_source(s: &Scenario, count: usize) -> Result<String> {
    Ok(format!(
        "NAME={name},START={start},END={start},LON={},LAT={},Z1={},Z2={},VERTICAL_REF=agl,MASS_KG={},PARTICLES={},SPECIES={}",
        s.release.lon_deg,
        s.release.lat_deg,
        s.release.z_m,
        s.release.z_m,
        s.release.mass_kg_per_particle * f64::from(u32::try_from(count)?),
        count,
        s.release.species_name,
        name = s.series.release_name(),
        start = s.start_timestamp,
    ))
}

/// Construct the driver on its own context, or on `shared` for a fresh state on one device.
async fn create_driver(
    s: &Scenario,
    count: usize,
    shared: Option<Arc<GpuContext>>,
) -> Result<ForwardTimeLoopDriver> {
    // The paired pinned run releases the inert gas tracer SPECIES_024 (AIRTRACER,
    // PDENSITY=-0.9E+9). #10 normalizes that sentinel to None and keeps the raw value.
    // Canonical production requires this explicit carrier; forward transport never stops.
    let tracer = serde_json::from_value(json!({
        "name": s.release.species_name,
        "raw": { "pdensity": s.release.species_pdensity_raw },
    }))
    .context("benchmark gas tracer carrier")?;
    let species = [tracer];
    let declarations = ReleaseConfig::parse_many(
        &release_source(s, count)?,
        Path::new(s.series.release_name()),
    )?;
    let releases = ReleaseConfig::normalize_forward_mass(&declarations, &species)?;
    #[allow(clippy::cast_possible_truncation)] // declared 0.25 degree spacing
    let dy_deg = s.grid.dy_deg as f32;
    let config = ForwardTimeLoopConfig {
        transport_settling: Some(TransportSettlingConfig {
            species: species.to_vec(),
            ..TransportSettlingConfig::default()
        }),
        start_timestamp: s.start_timestamp.clone(),
        end_timestamp: s.end_timestamp.clone(),
        timestep_seconds: s.dt_seconds,
        // #286: per-stage latitude X scaling; Y keeps the existing equatorial metre scale.
        x_displacement_scaling: ForwardXDisplacementScaling::StageLocalLatitude,
        velocity_to_grid_scale: VelocityToGridScale {
            y_grid_per_meter: 1.0 / (dx_meters_at_latitude(0.0) * dy_deg),
            ..VelocityToGridScale::IDENTITY
        },
        // The paired series downloads its particles once, like the original's final dump.
        sync_particle_store_each_step: s.series == Series::SeparateV2,
        collect_deposition_probabilities_each_step: false,
        philox_key: s.philox_key,
        initial_philox_counter: s.initial_philox_counter,
        ..ForwardTimeLoopConfig::default()
    };
    let grid = GridDomain {
        xlon0: s.grid.xlon0_deg,
        ylat0: s.grid.ylat0_deg,
        dx: s.grid.dx_deg,
        dy: s.grid.dy_deg,
        nx: s.grid.nx,
        ny: s.grid.ny,
    };
    let mode = ForwardTimeLoopMode::DeterministicAdvectionOnly;
    Ok(match shared {
        Some(ctx) => {
            ForwardTimeLoopDriver::new_on_context(
                ctx, config, &releases, &species, grid, count, mode,
            )
            .await?
        }
        None => {
            ForwardTimeLoopDriver::new_with_mode(config, &releases, &species, grid, count, mode)
                .await?
        }
    })
}

/// The complete #190 vector together with its explicitly read-back completion evidence.
struct PreparedVector {
    target: SharedHeightTarget,
    uv: [Arc<PreparedSharedHeightUv>; 2],
    w: [Arc<PreparedSharedHeightW>; 2],
    encode_submit_seconds: f64,
}

/// Encode #184 initialization/U/V and #188 W in one caller encoder on the driver context.
async fn prepare_vector(
    ctx: &GpuContext,
    s: &Scenario,
    sources: &Sources,
) -> Result<PreparedVector> {
    let start = Instant::now();
    let views = [
        sources.runtimes[0].runtime_view()?,
        sources.runtimes[1].runtime_view()?,
    ];
    let uv_preparer = SharedHeightPreparer::new(ctx).await?;
    let w_preparer = SharedHeightWPreparer::new(ctx).await?;
    let uploads = [
        SharedHeightSource::upload(ctx, &sources.snapshots[0], views[0])?,
        SharedHeightSource::upload(ctx, &sources.snapshots[1], views[1])?,
    ];
    let mut encoder = ctx
        .device
        .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
    let target = uv_preparer.initialize(
        ctx,
        &uploads[s.transport.initial_member],
        SharedHeightInitialization::RegionalMother,
        &mut encoder,
    )?;
    let uv = [
        Arc::new(uv_preparer.prepare(ctx, &uploads[0], &target, &mut encoder)?),
        Arc::new(uv_preparer.prepare(ctx, &uploads[1], &target, &mut encoder)?),
    ];
    let mut w = Vec::with_capacity(2);
    for (i, member) in uv.iter().enumerate() {
        let source =
            SharedHeightWSource::upload(ctx, &sources.snapshots[i], views[i], Arc::clone(member))?;
        w.push(Arc::new(w_preparer.prepare(ctx, &source, &mut encoder)?));
    }
    ctx.queue.submit(Some(encoder.finish()));
    let w: [Arc<PreparedSharedHeightW>; 2] =
        w.try_into().map_err(|_| anyhow::anyhow!("two W members"))?;
    Ok(PreparedVector {
        target,
        uv,
        w,
        encode_submit_seconds: start.elapsed().as_secs_f64(),
    })
}

fn all_complete(statuses: &[u32]) -> bool {
    !statuses.is_empty() && statuses.iter().all(|&s| s == PREPARED_STATUS_COMPLETE)
}

/// Read back target, U/V and W completion once, outside measurement, for the run record.
async fn audit_vector(ctx: &GpuContext, s: &Scenario, vector: &PreparedVector) -> Result<Value> {
    let start = Instant::now();
    let columns = s.grid.nx * s.grid.ny;
    let levels = usize::try_from(vector.target.identity().initial_source.levels)?;
    let target_status: Vec<u32> =
        download_buffer_typed(ctx, vector.target.status(), 2, "target status").await?;
    let heights: Vec<f32> =
        download_buffer_typed(ctx, vector.target.heights(), levels, "target heights").await?;
    ensure!(
        target_status[0] == PREPARED_STATUS_COMPLETE,
        "shared-height target status {target_status:?}"
    );
    let mut members = Vec::new();
    for (uv, w) in vector.uv.iter().zip(&vector.w) {
        let uv_status: Vec<u32> =
            download_buffer_typed(ctx, uv.status(), columns, "U/V status").await?;
        let w_status: Vec<u32> =
            download_buffer_typed(ctx, w.status(), columns, "W status").await?;
        ensure!(
            all_complete(&uv_status) && all_complete(&w_status),
            "prepared U/V/W status incomplete"
        );
        members.push(json!({"uv_source":uv.source_identity(),
            "uv_status":"all columns 2","w_status":"all columns 2",
            "w_source":w.source().identity(),"w_correction_algorithm":w.metadata().correction_algorithm}));
    }
    ensure!(
        heights.iter().all(|h| h.is_finite()) && heights.windows(2).all(|p| p[0] < p[1]),
        "device shared heights must be finite and increasing"
    );
    let top = *heights.last().context("shared heights")?;
    #[allow(clippy::cast_precision_loss)] // bounded regional nx
    let margin = TOP_MARGIN_SCALE_M * (s.grid.nx as f32 / TOP_MARGIN_EPS_DIVISOR);
    Ok(json!({"target_identity":vector.target.identity(),
        "target_identity_sha256":vector.target.identity().identity_sha256,
        "target_status":target_status[0],"selected_column":target_status[1],
        "device_heights_m_agl":heights,"transport_top_m_agl":top,
        "top_margin_m":margin,"top_margin_rule":"100*nxmax/3e5, advance_mod.f90:879,893",
        "members":members,"status_readback_seconds":start.elapsed().as_secs_f64()}))
}

async fn warmup_driver(
    driver: &mut ForwardTimeLoopDriver,
    met: &CanonicalMeteorologyResources<'_>,
    forcing: &ForwardStepForcing,
    s: &Scenario,
    count: usize,
    top: f32,
    warmup_seconds: f64,
) -> Result<(usize, Option<f64>, f64)> {
    let warm = Instant::now();
    let max_warmup_steps = s.max_warmup_steps.context("warm-up travel budget")?;
    let mut warmup_steps = 0;
    let mut cold_step_seconds = None;
    while warm.elapsed().as_secs_f64() < warmup_seconds || warmup_steps < 2 {
        ensure!(
            warmup_steps < max_warmup_steps,
            "warm-up exceeds the declared travel budget"
        );
        let step = Instant::now();
        let report = driver.run_timestep(met, forcing).await?;
        cold_step_seconds.get_or_insert(step.elapsed().as_secs_f64());
        ensure!(
            report.next_philox_counter == s.initial_philox_counter,
            "deterministic mode consumed stochastic counters"
        );
        validate_particles(driver.particle_store().as_slice(), count, top, s)?;
        warmup_steps += 1;
    }
    let warmup_wall_seconds = warm.elapsed().as_secs_f64();
    Ok((warmup_steps, cold_step_seconds, warmup_wall_seconds))
}

struct MeasuredRun {
    timings: Vec<Value>,
    invariants: Value,
    measured_seconds: f64,
    audit_seconds: f64,
    measured_start_epoch_seconds: i64,
}

fn step_phases(report: &flexpart_gpu::simulation::ForwardStepReport) -> Option<Value> {
    report.timing.as_ref().map(|t| {
        json!({"surface_interpolation_ms":t.surf_interp_ms,
        "pbl_preparation_upload_ms":t.pbl_ms + t.pbl_upload_ms,
        "forcing_ms":t.forcing_ms,"deposition_upload_ms":t.dep_upload_ms,
        "previous_wait_ms":t.wait_prev_gpu_ms,"encode_submit_ms":t.gpu_encode_ms,
        "submit_to_poll_ms":t.gpu_exec_ms,
        // With compaction disabled this profiled window holds the strict particle D2H.
        "post_submit_sync_ms":t.compaction_ms,"reported_total_ms":t.total_ms})
    })
}

async fn measure_driver(
    driver: &mut ForwardTimeLoopDriver,
    met: &CanonicalMeteorologyResources<'_>,
    forcing: &ForwardStepForcing,
    s: &Scenario,
    count: usize,
    top: f32,
) -> Result<MeasuredRun> {
    let measured_start_epoch_seconds = driver.current_time_seconds();
    let measurement = Instant::now();
    let mut timings = Vec::new();
    let mut audit_seconds = 0.0;
    let mut invariants = Value::Null;
    for _ in 0..s.steps {
        let step = Instant::now();
        let report = driver.run_timestep(met, forcing).await?;
        let seconds = step.elapsed().as_secs_f64();
        let audit = Instant::now();
        ensure!(
            report.next_philox_counter == s.initial_philox_counter,
            "deterministic mode consumed stochastic counters"
        );
        invariants = validate_particles(driver.particle_store().as_slice(), count, top, s)?;
        audit_seconds += audit.elapsed().as_secs_f64();
        timings.push(json!({"wall_seconds":seconds,"phases":step_phases(&report)}));
    }
    driver.finalize().await?;
    let measured_seconds = measurement.elapsed().as_secs_f64();
    Ok(MeasuredRun {
        timings,
        invariants,
        measured_seconds,
        audit_seconds,
        measured_start_epoch_seconds,
    })
}

fn physics_operators() -> Value {
    json!({"mode":"DeterministicAdvectionOnly","x_displacement_scaling":"StageLocalLatitude",
        "meteorology_input":"ForwardStepMeteorology::CanonicalOnly (no legacy wind or PBL surface fields)",
        "executed_operators":DETERMINISTIC_OPERATORS,
        "excluded_operators":["pbl","hanna","langevin","pbl_reflection","convection",
            "dry_deposition","wet_deposition","decay","settling","compaction"],
        "trace_evidence":"#273 test_deterministic_forward_device_dispatch_and_repeatability; the operator trace is a test-only hook",
        "runtime_evidence":"next_philox_counter unchanged after every step; FLEXPART_GPU_COMPACTION=0"})
}

struct RunContext {
    manifest_sha256: String,
    warmup_seconds: f64,
    count: usize,
}

#[allow(clippy::too_many_lines)] // one linear, audited benchmark sequence
async fn execute(s: &Scenario, run: &RunContext, output: &Path) -> Result<Value> {
    let total = Instant::now();
    let count = run.count;
    let start = ReleaseTime::parse_utc(&s.start_timestamp)?.unix_seconds();
    let end = ReleaseTime::parse_utc(&s.end_timestamp)?.unix_seconds();
    ensure!(
        end > start && end - start <= s.coverage_seconds,
        "run window exceeds meteorology coverage"
    );
    let prep = Instant::now();
    let sources = load_sources(s, start)?;
    let source_seconds = prep.elapsed().as_secs_f64();
    let init = Instant::now();
    let mut driver = create_driver(s, count, None).await?;
    let init_seconds = init.elapsed().as_secs_f64();
    let ctx = driver.meteorology_context();
    let adapter = GpuAdapterEvidence::from_context(ctx);
    adapter.validate()?;
    ensure!(
        adapter.adapter_class == GpuAdapterClass::HardwareGpu,
        "performance requires hardware GPU: {adapter:?}"
    );
    let vector = prepare_vector(ctx, s, &sources).await?;
    let shared_height = audit_vector(ctx, s, &vector).await?;
    let top = *shared_height["device_heights_m_agl"]
        .as_array()
        .and_then(|h| h.last())
        .and_then(Value::as_f64)
        .as_ref()
        .context("transport top")?;
    #[allow(clippy::cast_possible_truncation)] // read back from f32 device heights
    let top = top as f32;
    let adopt = Instant::now();
    let views = [
        sources.runtimes[0].runtime_view()?,
        sources.runtimes[1].runtime_view()?,
    ];
    let bracket = CanonicalMeteorologyBracket::from_shared_height_vector(
        [&sources.snapshots[0], &sources.snapshots[1]],
        views,
        [Arc::clone(&vector.uv[0]), Arc::clone(&vector.uv[1])],
        [Arc::clone(&vector.w[0]), Arc::clone(&vector.w[1])],
    )?;
    let mut slot = CanonicalMeteorologySlot::default();
    let prepared = driver.prepare_canonical_meteorology(bracket, &mut slot)?;
    let owners = Arc::clone(prepared.resources());
    let identity = serde_json::to_value(owners.bracket().identity())?;
    drop(prepared);
    let adopt_seconds = adopt.elapsed().as_secs_f64();
    let forcing = ForwardStepForcing::default();
    let (warmup_steps, cold_step_seconds, warmup_wall_seconds) = warmup_driver(
        &mut driver,
        &owners,
        &forcing,
        s,
        count,
        top,
        run.warmup_seconds,
    )
    .await?;
    let measured = measure_driver(&mut driver, &owners, &forcing, s, count, top).await?;
    let output_start = Instant::now();
    let particle_path = output.with_extension("particles.bin");
    let bytes = bytemuck::cast_slice(driver.particle_store().as_slice());
    std::fs::write(&particle_path, bytes)?;
    let particle_hash = sha256_hex(bytes);
    let output_seconds = output_start.elapsed().as_secs_f64();
    let count_f64 = f64::from(u32::try_from(count)?);
    let steps_f64 = f64::from(u32::try_from(s.steps)?);
    let dt_f64 = f64::from(i32::try_from(s.dt_seconds)?);
    let mut report = json!({"schema":REPORT_SCHEMA,"series":SERIES,
        "regime":"canonical-production","calculation_path":"wgsl_device","adapter":adapter,
        "transport_path":transport_path(),"physics_operators":physics_operators(),
        "particles":count,"measured_steps":s.steps,"dt_seconds":s.dt_seconds,
        "measured_start_epoch_seconds":measured.measured_start_epoch_seconds,
        "measured_end_epoch_seconds":driver.current_time_seconds(),
        "run_start_epoch_seconds":start,
        "warmup_steps":warmup_steps,"warmup_wall_seconds":warmup_wall_seconds,
        "cold_first_step_seconds":cold_step_seconds,"driver_init_seconds":init_seconds,
        "meteorology_source_seconds":source_seconds,
        "shared_height_encode_submit_seconds":vector.encode_submit_seconds,
        "canonical_adoption_seconds":adopt_seconds,
        "shared_height":shared_height,"canonical_identity":identity,
        "input_hashes":{"source_column_sha256":sources.column_sha256,
            "normalized_snapshot_sha256":owners.bracket().identity().source_snapshot_sha256,
            "native_omega_values_f32le_sha256":sources.motion_values_sha256},
        "normalized_sources":sources.snapshots,
        "configuration":run_configuration(s)});
    let outcome = json!({"measured_wall_seconds":measured.measured_seconds,
        "invariant_audit_seconds":measured.audit_seconds,
        "particle_steps_per_second":count_f64 * steps_f64 / measured.measured_seconds,
        "simulated_time_wall_ratio":steps_f64 * dt_f64 / measured.measured_seconds,
        "steps":measured.timings,"invariants":measured.invariants,
        "particle_output_sha256":particle_hash,
        "particle_output_bytes":bytes.len(),"output_write_and_hash_seconds":output_seconds,
        "host_transfers":"explicit snapshot/interface uploads and #184/#188 encodes; one prepared-status/height validation readback before timing; full particle D2H each step; resident status readbacks",
        "particle_buffer_bytes_lower_bound":3 * count * Particle::GPU_SIZE,
        "vram_peak_bytes":null,"memory_peak_bytes":null,"gpu_timestamp_seconds":null,
        "sync_mode":"strict per-step host readback; submit_to_poll is host wall time, not GPU timestamps",
        "manifest_sha256":run.manifest_sha256,
        "end_to_end_before_report_seconds":total.elapsed().as_secs_f64(),
        "scientific_verdict":"NON_COMPARABLE","speedup":null});
    let fields = report.as_object_mut().context("report object")?;
    for (key, value) in outcome.as_object().context("outcome object")? {
        fields.insert(key.clone(), value.clone());
    }
    Ok(report)
}

/// One complete workload, from its input files to the written final particle state.
struct CompleteRun {
    driver: ForwardTimeLoopDriver,
    vector: PreparedVector,
    record: Value,
    particle_sha256: String,
}

/// Execute the whole paired workload on a new driver, starting at the release.
///
/// The timed window opens before the first input byte and closes after the last particle
/// byte is written. Validation and hashing follow outside of it.
async fn complete_run(
    ctx: &Arc<GpuContext>,
    s: &Scenario,
    count: usize,
    particle_path: &Path,
) -> Result<CompleteRun> {
    let start = ReleaseTime::parse_utc(&s.start_timestamp)?.unix_seconds();
    let window = Instant::now();
    let sources = load_sources(s, start)?;
    let source_seconds = window.elapsed().as_secs_f64();
    let phase = Instant::now();
    let mut driver = create_driver(s, count, Some(Arc::clone(ctx))).await?;
    let driver_seconds = phase.elapsed().as_secs_f64();
    let phase = Instant::now();
    let vector = prepare_vector(driver.meteorology_context(), s, &sources).await?;
    let bracket = CanonicalMeteorologyBracket::from_shared_height_vector(
        [&sources.snapshots[0], &sources.snapshots[1]],
        [
            sources.runtimes[0].runtime_view()?,
            sources.runtimes[1].runtime_view()?,
        ],
        [Arc::clone(&vector.uv[0]), Arc::clone(&vector.uv[1])],
        [Arc::clone(&vector.w[0]), Arc::clone(&vector.w[1])],
    )?;
    let mut slot = CanonicalMeteorologySlot::default();
    let owners = Arc::clone(
        driver
            .prepare_canonical_meteorology(bracket, &mut slot)?
            .resources(),
    );
    let meteorology_seconds = phase.elapsed().as_secs_f64();
    ensure!(
        driver.current_time_seconds() == start && driver.particle_store().active_count() == 0,
        "the run does not start from a fresh state"
    );
    let forcing = ForwardStepForcing::default();
    let integration = Instant::now();
    let mut step_seconds = Vec::with_capacity(s.steps + 1);
    let mut released = Vec::with_capacity(s.steps + 1);
    while driver.has_remaining_steps() {
        let step = Instant::now();
        let report = driver.run_timestep(owners.as_ref(), &forcing).await?;
        ensure!(
            report.next_philox_counter == s.initial_philox_counter,
            "deterministic mode consumed stochastic counters"
        );
        released.push(report.released_count);
        step_seconds.push(step.elapsed().as_secs_f64());
    }
    driver.finalize().await?;
    let integration_seconds = integration.elapsed().as_secs_f64();
    let phase = Instant::now();
    driver.sync_particle_store().await?;
    let readback_seconds = phase.elapsed().as_secs_f64();
    let phase = Instant::now();
    let bytes: &[u8] = bytemuck::cast_slice(driver.particle_store().as_slice());
    std::fs::write(particle_path, bytes)?;
    let write_seconds = phase.elapsed().as_secs_f64();
    let model_wall_seconds = window.elapsed().as_secs_f64();

    // The terminal call samples the ledger at the end time and moves nothing.
    ensure!(
        step_seconds.len() == s.steps + 1
            && released.first() == Some(&count)
            && released[1..].iter().all(|&later| later == 0),
        "unexpected step or release inventory"
    );
    let particle_sha256 = sha256_hex(bytes);
    let record = json!({"model_wall_seconds":model_wall_seconds,
        "meteorology_source_seconds":source_seconds,"driver_seconds":driver_seconds,
        "shared_height_and_adoption_seconds":meteorology_seconds,
        "integration_seconds":integration_seconds,"step_call_seconds":step_seconds,
        "final_readback_seconds":readback_seconds,"particle_write_seconds":write_seconds,
        "start_epoch_seconds":start,"end_epoch_seconds":start + i64::try_from(s.steps)? * s.dt_seconds,
        "released_at_start":released[0],"particle_output_sha256":particle_sha256,
        "particle_output_bytes":bytes.len(),
        "source_snapshot_sha256":owners.bracket().identity().source_snapshot_sha256,
        "native_omega_values_f32le_sha256":sources.motion_values_sha256});
    drop(owners);
    Ok(CompleteRun {
        driver,
        vector,
        record,
        particle_sha256,
    })
}

/// Write every prepared U, V and W value of both members in m/s and return their ranges.
///
/// The file holds little-endian binary32 values, x fastest, then y, level, component and member.
async fn write_prepared_winds(
    ctx: &GpuContext,
    s: &Scenario,
    vector: &PreparedVector,
    path: &Path,
) -> Result<Value> {
    let levels = usize::try_from(vector.target.identity().initial_source.levels)?;
    let nodes = s.grid.nx * s.grid.ny * levels;
    let mut ranges = Vec::new();
    let mut bytes = Vec::new();
    for (uv, w) in vector.uv.iter().zip(&vector.w) {
        let mut member = serde_json::Map::new();
        for (name, buffer) in [("u", uv.u()), ("v", uv.v()), ("w", w.w())] {
            let values: Vec<f32> =
                download_buffer_typed(ctx, buffer, nodes, "prepared wind").await?;
            ensure!(
                values.iter().all(|v| v.is_finite()),
                "nonfinite prepared wind"
            );
            bytes.extend(values.iter().flat_map(|value| value.to_le_bytes()));
            let low = values.iter().copied().fold(f32::INFINITY, f32::min);
            let high = values.iter().copied().fold(f32::NEG_INFINITY, f32::max);
            member.insert(name.into(), json!([low, high]));
        }
        ranges.push(Value::Object(member));
    }
    std::fs::write(path, bytes)?;
    Ok(Value::Array(ranges))
}

/// Warm up with one complete excluded run, then measure the same workload from its release.
async fn execute_paired(s: &Scenario, run: &RunContext, output: &Path) -> Result<Value> {
    let device = Instant::now();
    let ctx = Arc::new(GpuContext::new().await?);
    let device_init_seconds = device.elapsed().as_secs_f64();
    let adapter = GpuAdapterEvidence::from_context(&ctx);
    adapter.validate()?;
    ensure!(
        adapter.adapter_class == GpuAdapterClass::HardwareGpu,
        "performance requires hardware GPU: {adapter:?}"
    );
    paired_report(&ctx, s, run, output, device_init_seconds).await
}

async fn paired_report(
    ctx: &Arc<GpuContext>,
    s: &Scenario,
    run: &RunContext,
    output: &Path,
    device_init_seconds: f64,
) -> Result<Value> {
    let count = run.count;
    // The warm-up driver and all its buffers are released before the measured run.
    let warmup = {
        let excluded = complete_run(
            ctx,
            s,
            count,
            &output.with_extension("warmup.particles.bin"),
        )
        .await?;
        (excluded.record, excluded.particle_sha256)
    };
    let measured = complete_run(ctx, s, count, &output.with_extension("particles.bin")).await?;
    ensure!(
        measured.particle_sha256 == warmup.1,
        "warm-up and measured run of one initial state differ"
    );
    let shared_height = audit_vector(ctx, s, &measured.vector).await?;
    #[allow(clippy::cast_possible_truncation)] // read back from f32 device heights
    let top = shared_height["transport_top_m_agl"]
        .as_f64()
        .context("transport top")? as f32;
    let invariants =
        validate_particles(measured.driver.particle_store().as_slice(), count, top, s)?;
    let winds = write_prepared_winds(
        ctx,
        s,
        &measured.vector,
        &output.with_extension("winds.bin"),
    )
    .await?;
    Ok(json!({"schema":PAIRED_REPORT_SCHEMA,"series":s.series.id(),
        "regime":"canonical-production","calculation_path":"wgsl_device",
        "adapter":GpuAdapterEvidence::from_context(ctx),
        "transport_path":transport_path(),"physics_operators":physics_operators(),
        "particles":count,"integration_steps":s.steps,"dt_seconds":s.dt_seconds,
        "device_init_seconds":device_init_seconds,
        "warmup":warmup.0,"measured":measured.record,
        "shared_height":shared_height,"prepared_wind_ranges_m_s":winds,
        "invariants":invariants,
        "configuration":run_configuration(s),"manifest_sha256":run.manifest_sha256,
        "sync_mode":"no per-step wait or particle readback beyond the driver's own; one final ledger verdict and particle download",
        "particle_buffer_bytes_lower_bound":3 * count * Particle::GPU_SIZE,
        "vram_peak_bytes":null,"gpu_timestamp_seconds":null,
        "scientific_verdict":"NOT_ASSESSED","speedup":null}))
}

fn transport_path() -> Value {
    json!({"driver":"ForwardTimeLoopDriver::run_timestep",
        "bracket_constructor":"CanonicalMeteorologyBracket::from_shared_height_vector",
        "uv_preparation":"SharedHeightSource/SharedHeightPreparer RegionalMother",
        "w_preparation":"SharedHeightWSource/SharedHeightWPreparer",
        "context":"ForwardTimeLoopDriver::meteorology_context",
        "legacy_bracket":false,"legacy_diagnostic_timestep":false,"cpu_fallback":false})
}

/// Echo the consumed candidate exactly, for the launcher's frozen-manifest comparison.
fn run_configuration(s: &Scenario) -> Value {
    let grid = &s.grid;
    let met = &s.meteorology;
    let transport = &s.transport;
    let release = &s.release;
    json!({"steps":s.steps,"dt_seconds":s.dt_seconds,"start_timestamp":s.start_timestamp,
        "end_timestamp":s.end_timestamp,"coverage_seconds":s.coverage_seconds,
        "max_warmup_steps":s.max_warmup_steps,"source_snapshot":s.source_snapshot,
        "source_snapshot_sha256":s.source_snapshot_sha256,
        "grid":{"nx":grid.nx,"ny":grid.ny,"xlon0_deg":grid.xlon0_deg,"ylat0_deg":grid.ylat0_deg,
            "dx_deg":grid.dx_deg,"dy_deg":grid.dy_deg},
        "meteorology":{"surface_pressure_pa":met.surface_pressure_pa,"wind_u_m_s":met.wind_u_m_s,
            "wind_v_m_s":met.wind_v_m_s,"wind_u10m_m_s":met.wind_u10m_m_s,
            "wind_v10m_m_s":met.wind_v10m_m_s,"native_omega_pa_s":met.native_omega_pa_s},
        "transport":{"mode":transport.mode,"x_displacement_scaling":transport.x_displacement_scaling,
            "shared_height_initialization":transport.shared_height_initialization,
            "initial_member":transport.initial_member},
        "release":{"lon_deg":release.lon_deg,"lat_deg":release.lat_deg,"z_m":release.z_m,
            "vertical_ref":release.vertical_ref,"mass_kg_per_particle":release.mass_kg_per_particle,
            "species_name":release.species_name,"species_pdensity_raw":release.species_pdensity_raw},
        "philox_key":s.philox_key,"initial_philox_counter":s.initial_philox_counter})
}

async fn run(manifest: &Path, count: usize, output: &Path) -> Result<()> {
    let manifest_bytes = std::fs::read(manifest)?;
    let document: Value = serde_json::from_slice(&manifest_bytes)?;
    let s = parse_manifest(&document)?;
    require_environment(s.series)?;
    ensure!(count > 0, "particle count");
    let warmup_seconds = if s.series == Series::SeparateV2 {
        let seconds = document["warmup_seconds"]
            .as_f64()
            .context("warmup_seconds")?;
        ensure!(seconds.is_finite() && seconds >= 2.0);
        seconds
    } else {
        0.0
    };
    let context = RunContext {
        manifest_sha256: sha256_hex(&manifest_bytes),
        warmup_seconds,
        count,
    };
    let report = match s.series {
        Series::SeparateV2 => execute(&s, &context, output).await?,
        Series::Paired => execute_paired(&s, &context, output).await?,
    };
    std::fs::write(output, serde_json::to_vec_pretty(&report)?)?;
    Ok(())
}

fn require_environment(series: Series) -> Result<()> {
    for (key, value) in [
        ("FLEXPART_GPU_PROFILE", series.profile_setting()),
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
    Ok(())
}

fn main() -> Result<()> {
    let args: Vec<_> = std::env::args().collect();
    ensure!(
        args.len() == 4,
        "usage: bench-canonical MANIFEST PARTICLES OUTPUT.json"
    );
    pollster::block_on(run(
        Path::new(&args[1]),
        args[2].parse()?,
        Path::new(&args[3]),
    ))
}

#[cfg(test)]
mod tests {
    use super::*;
    use flexpart_gpu::{
        gpu::meteorology::MeteorologyCompositionError,
        meteorology::vertical::reconstruct_vertical_geometry,
        particles::ParticleInit,
        simulation::{MetTimeBracket, TimeLoopError},
        wind::{SurfaceFields, WindField3D},
    };

    const MANIFEST: &str = include_str!("../../fixtures/benchmarks/early-11.1-v2.json");

    fn manifest() -> Value {
        serde_json::from_str(MANIFEST).expect("versioned v2 manifest")
    }

    fn scenario() -> Scenario {
        parse_manifest(&manifest()).expect("valid v2 scenario")
    }

    const PAIRED: &str = include_str!("../../fixtures/benchmarks/early-11.2-paired-v1.json");

    fn paired_manifest() -> Value {
        serde_json::from_str(PAIRED).expect("versioned paired manifest")
    }

    #[test]
    fn test_bench_canonical_paired_manifest_fixes_window_warmup_and_series() {
        let s = parse_manifest(&paired_manifest()).expect("valid paired scenario");
        assert_eq!(s.series, Series::Paired);
        assert_eq!(s.series.profile_setting(), "0");
        assert_eq!(scenario().series.profile_setting(), "1");
        let sources = load_sources(&s, start_seconds(&s)).expect("paired sources");
        assert_eq!(
            sources.snapshots[0].vertical_coordinate.level_values.len(),
            12
        );
        for (pointer, value) in [
            ("/series", json!(SERIES)),
            ("/schema", json!(MANIFEST_SCHEMA)),
            ("/candidate/steps", json!(11)),
            ("/candidate/end_timestamp", json!("20240101020000")),
        ] {
            let mut changed = paired_manifest();
            *changed.pointer_mut(pointer).expect("manifest pointer") = value;
            assert!(parse_manifest(&changed).is_err(), "{pointer}");
        }
        let mut in_place = paired_manifest();
        in_place["candidate"]["max_warmup_steps"] = json!(270);
        assert!(parse_manifest(&in_place).is_err());
        let mut without_budget = manifest();
        without_budget["candidate"]
            .as_object_mut()
            .expect("candidate object")
            .remove("max_warmup_steps");
        assert!(parse_manifest(&without_budget).is_err());
    }

    /// Requires a WGSL adapter (hardware or explicit software); it is not performance evidence.
    #[test]
    fn test_bench_canonical_paired_warmup_leaves_the_measured_state_fresh() {
        pollster::block_on(async {
            let s = parse_manifest(&paired_manifest()).expect("valid paired scenario");
            let ctx = Arc::new(GpuContext::new().await.expect("required WGSL adapter"));
            let directory =
                std::env::temp_dir().join(format!("bench-paired-{}", std::process::id()));
            std::fs::create_dir_all(&directory).expect("output directory");
            let run = RunContext {
                manifest_sha256: String::new(),
                warmup_seconds: 0.0,
                count: 4,
            };
            let report = paired_report(&ctx, &s, &run, &directory.join("run.json"), 0.0)
                .await
                .expect("paired run");
            std::fs::remove_dir_all(&directory).expect("cleanup");
            let start = start_seconds(&s);
            for run in ["warmup", "measured"] {
                assert_eq!(report[run]["start_epoch_seconds"], start);
                assert_eq!(report[run]["end_epoch_seconds"], start + 3600);
                assert_eq!(report[run]["released_at_start"], 4);
            }
            assert_eq!(
                report["warmup"]["particle_output_sha256"],
                report["measured"]["particle_output_sha256"]
            );
            for member in report["prepared_wind_ranges_m_s"]
                .as_array()
                .expect("members")
            {
                // Issue #80 velocity policy: WGSL does not guarantee a correctly rounded division.
                for bound in member["u"].as_array().expect("range") {
                    let u = bound.as_f64().expect("wind");
                    assert!((u - 10.0).abs() <= 1e-6 + 1e-5 * u.abs().max(10.0), "{u}");
                }
                assert_eq!(member["v"], json!([0.0_f32, 0.0_f32]));
            }
            assert_eq!(report["invariants"]["active_particles"], 4);
        });
    }

    fn start_seconds(s: &Scenario) -> i64 {
        ReleaseTime::parse_utc(&s.start_timestamp)
            .expect("manifest start")
            .unix_seconds()
    }

    #[test]
    fn test_bench_canonical_invariants_reject_boundary_mass_and_nonfinite_state() {
        let s = scenario();
        let original = Particle::new(&ParticleInit {
            cell_x: 16,
            cell_y: 16,
            pos_x: 0.0,
            pos_y: 0.0,
            pos_z: 100.0,
            mass: [1.0, 0.0, 0.0, 0.0],
            release_point: 0,
            class: 0,
            time: 0,
        });
        assert!(validate_particles(&[original], 1, 5000.0, &s).is_ok());
        let edge = i32::try_from(s.grid.nx - 1).expect("grid width");
        for change in 0..5 {
            let mut invalid = original;
            match change {
                0 => invalid.pos_z = 5000.0,
                1 => invalid.pos_z = 0.0,
                2 => invalid.mass[0] = 0.5,
                3 => invalid.turb_u = f32::NAN,
                _ => invalid.cell_x = edge,
            }
            assert!(validate_particles(&[invalid], 1, 5000.0, &s).is_err());
        }
        assert!(validate_particles(&[original], 2, 5000.0, &s).is_err());
    }

    #[test]
    fn test_bench_canonical_manifest_rejects_unadmitted_selections() {
        for (pointer, value) in [
            ("/series", json!("early-11.1-v3")),
            ("/schema", json!("flexpart-gpu.early-benchmark.v1")),
            ("/candidate/transport/mode", json!("standard")),
            (
                "/candidate/transport/x_displacement_scaling",
                json!("fixed_run_scale"),
            ),
            (
                "/candidate/transport/shared_height_initialization",
                json!("global_or_polar"),
            ),
            ("/candidate/transport/initial_member", json!(2)),
            ("/candidate/meteorology/native_omega_pa_s", json!(0.25)),
            ("/candidate/release/mass_kg_per_particle", json!(0.5)),
            ("/candidate/release/vertical_ref", json!("asl")),
            ("/candidate/max_warmup_steps", json!(1)),
        ] {
            let mut changed = manifest();
            *changed.pointer_mut(pointer).expect("manifest pointer") = value;
            assert!(parse_manifest(&changed).is_err(), "{pointer}");
        }
        let mut legacy_surface = manifest();
        legacy_surface["candidate"]["surface"] = json!({"surface_pressure_pa": 100_000.0});
        assert!(parse_manifest(&legacy_surface).is_err());
        let mut missing = manifest();
        missing["candidate"]["meteorology"]
            .as_object_mut()
            .expect("meteorology object")
            .remove("wind_u10m_m_s");
        assert!(parse_manifest(&missing).is_err());
    }

    #[test]
    fn test_bench_canonical_sources_bind_declared_inputs_and_reject_stale_identity() {
        let s = scenario();
        let start = start_seconds(&s);
        let sources = load_sources(&s, start).expect("v2 sources");
        let expected = [
            (FieldId::SurfacePressure, s.meteorology.surface_pressure_pa),
            (FieldId::WindU, s.meteorology.wind_u_m_s),
            (FieldId::WindV, s.meteorology.wind_v_m_s),
            (FieldId::WindU10m, s.meteorology.wind_u10m_m_s),
            (FieldId::WindV10m, s.meteorology.wind_v10m_m_s),
        ];
        for (snapshot, seconds) in sources
            .snapshots
            .iter()
            .zip([start, start + s.coverage_seconds])
        {
            assert!(snapshot
                .fields
                .iter()
                .all(|f| f.id != FieldId::VerticalVelocity));
            for (id, value) in expected {
                let field = snapshot
                    .fields
                    .iter()
                    .find(|f| f.id == id)
                    .expect("declared field");
                assert!(
                    field.values.iter().all(|v| v.to_bits() == value.to_bits()),
                    "{id:?}"
                );
                assert_eq!(field.time.valid_time_epoch_seconds, seconds);
            }
        }
        for runtime in &sources.runtimes {
            let motion = runtime
                .runtime_view()
                .expect("runtime view")
                .vertical_velocity()
                .expect("normalized native motion")
                .provenance()
                .clone();
            assert_eq!(
                motion.source_kind,
                NativeVerticalMotionKind::PressureVelocityOmega
            );
            assert_eq!(
                motion.algorithm_id,
                "omega_interface_flexpart11_pinmconv_v1"
            );
            assert!(motion.source_id.starts_with(SERIES));
        }
        let mut stale = s.clone();
        stale.source_snapshot_sha256 = "0".repeat(64);
        assert!(load_sources(&stale, start).is_err());
        let mut substituted = s.clone();
        substituted.source_snapshot = "fixtures/benchmarks/early-11.2-oracle-v1.json".into();
        assert!(load_sources(&substituted, start).is_err());
        assert_eq!(text_sha256(b"a\r\nb\n"), text_sha256(b"a\nb\n"));
        assert_ne!(text_sha256(b"a\rb\n"), text_sha256(b"a\nb\n"));
    }

    /// Requires a WGSL adapter (hardware or explicit software); it is not performance evidence.
    #[test]
    #[allow(clippy::too_many_lines)]
    fn test_bench_canonical_driver_rejects_legacy_paths_and_unprovenanced_w() {
        pollster::block_on(async {
            let s = scenario();
            let start = start_seconds(&s);
            let sources = load_sources(&s, start).expect("v2 sources");
            let views = [
                sources.runtimes[0].runtime_view().expect("view"),
                sources.runtimes[1].runtime_view().expect("view"),
            ];
            let snapshots = [&sources.snapshots[0], &sources.snapshots[1]];
            assert!(CanonicalMeteorologyBracket::new(snapshots, views).is_err());
            let mut driver = create_driver(&s, 4, None)
                .await
                .expect("required WGSL adapter");
            let wind = WindField3D::zeros(s.grid.nx, s.grid.ny, 3);
            let surface = SurfaceFields::zeros(s.grid.nx, s.grid.ny);
            let legacy = MetTimeBracket {
                canonical: None,
                wind_t0: &wind,
                wind_t1: &wind,
                surface_t0: &surface,
                surface_t1: &surface,
                time_t0_seconds: start,
                time_t1_seconds: start + s.coverage_seconds,
            };
            let forcing = ForwardStepForcing::default();
            assert!(matches!(
                driver
                    .run_legacy_diagnostic_timestep(&legacy, &forcing)
                    .await,
                Err(TimeLoopError::DeterministicAdvection(_))
            ));
            assert_eq!(driver.current_time_seconds(), start);

            let ctx = driver.meteorology_context();
            let preparer = SharedHeightPreparer::new(ctx).await.expect("preparer");
            let mut encoder = ctx
                .device
                .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
            let bare = reconstruct_vertical_geometry(&sources.snapshots[0]).expect("geometry");
            let bare_view = bare.runtime_view().expect("view");
            let upload = SharedHeightSource::upload(ctx, &sources.snapshots[0], bare_view)
                .expect("U/V source");
            let target = preparer
                .initialize(
                    ctx,
                    &upload,
                    SharedHeightInitialization::RegionalMother,
                    &mut encoder,
                )
                .expect("target");
            let uv = Arc::new(
                preparer
                    .prepare(ctx, &upload, &target, &mut encoder)
                    .expect("U/V"),
            );
            assert!(matches!(
                SharedHeightWSource::upload(ctx, &sources.snapshots[0], bare_view, uv),
                Err(MeteorologyCompositionError::Missing(_))
            ));
            let levels = views[0].dimensions().2;
            let geometric = NativeVerticalMotion {
                kind: NativeVerticalMotionKind::GeometricVelocity,
                unit: NativeVerticalMotionUnit::MeterPerSecond,
                sign: NativeVerticalMotionSign::PositiveUpward,
                vertical_staggering: VerticalStaggering::LevelCenter,
                values: vec![0.0; s.grid.nx * s.grid.ny * levels],
                provenance: NativeVerticalMotionProvenance {
                    source_id: "unverified geometric center W".into(),
                },
            };
            let center =
                reconstruct_vertical_geometry_with_motion(&sources.snapshots[0], &geometric)
                    .expect("normalized center W");
            let center_view = center.runtime_view().expect("view");
            let center_upload = SharedHeightSource::upload(ctx, &sources.snapshots[0], center_view)
                .expect("U/V source");
            let center_uv = Arc::new(
                preparer
                    .prepare(ctx, &center_upload, &target, &mut encoder)
                    .expect("U/V"),
            );
            assert!(matches!(
                SharedHeightWSource::upload(ctx, &sources.snapshots[0], center_view, center_uv),
                Err(MeteorologyCompositionError::Unsupported(_))
            ));
            drop(encoder);

            let vector = prepare_vector(ctx, &s, &sources).await.expect("vector");
            let audit = audit_vector(ctx, &s, &vector)
                .await
                .expect("complete status");
            assert_eq!(audit["target_status"], PREPARED_STATUS_COMPLETE);
            let bracket = CanonicalMeteorologyBracket::from_shared_height_vector(
                snapshots,
                views,
                [Arc::clone(&vector.uv[0]), Arc::clone(&vector.uv[1])],
                [Arc::clone(&vector.w[0]), Arc::clone(&vector.w[1])],
            )
            .expect("bracket");
            let mut slot = CanonicalMeteorologySlot::default();
            let owners = Arc::clone(
                driver
                    .prepare_canonical_meteorology(bracket, &mut slot)
                    .expect("adoption")
                    .resources(),
            );
            let report = driver
                .run_timestep(owners.as_ref(), &forcing)
                .await
                .expect("production timestep");
            assert_eq!(report.next_philox_counter, s.initial_philox_counter);
            assert_eq!(driver.current_time_seconds(), start + s.dt_seconds);
        });
    }
}
