//! A device wait without a readback must fail when it reaches its limit (#459).
//!
//! The library ends a device wait after 59 s and must report the missing completion.
//! Each case runs in its own child process on a queue that never executes, so the
//! limit is reached without any host load. The cases run at the same time, because
//! they only wait. The time loops run on the production path.
//!
//! The backward time loop has no wait to test at present: it refuses its turbulent start before any
//! submission (#650). Its case checks this refusal, so it fails when #113 admits the start. Then the
//! wait check of #459 has to come back.
//!
//! Ignored by default, because it takes about 60 s:
//! `cargo test --test device_wait_timeout -- --ignored --nocapture --test-threads=1`
#![cfg(any(windows, target_os = "linux"))]

#[path = "support/bracket_density.rs"]
mod bracket_density;
#[path = "support/gpu_context.rs"]
mod gpu_context;
#[path = "support/stalled_queue.rs"]
mod stalled_queue;

use std::process::{Command, Stdio};
use std::sync::Arc;
use std::time::{Duration, Instant};

use flexpart_gpu::config::SpeciesConfig;
use flexpart_gpu::coords::GridDomain;
use flexpart_gpu::gpu::meteorology::pbl_surface::preparation::{
    PblSurfacePreparer, PblSurfaceSource,
};
use flexpart_gpu::gpu::meteorology::MeteorologyCompositionError;
use flexpart_gpu::gpu::shared_height::{
    SharedHeightInitialization, SharedHeightPreparer, SharedHeightSource,
};
use flexpart_gpu::gpu::shared_height_density::SharedHeightDensitySource;
use flexpart_gpu::gpu::shared_height_w::{SharedHeightWPreparer, SharedHeightWSource};
use flexpart_gpu::gpu::{
    dispatch_decay_gpu_with_kernel, DecayDispatchKernel, DecayStepParams, GpuBufferError,
    GpuContext, GpuDecayError, ParticleBuffers,
};
use flexpart_gpu::meteorology::vertical::{
    reconstruct_vertical_geometry_with_motion, NativeVerticalMotion, NativeVerticalMotionKind,
    NativeVerticalMotionProvenance, NativeVerticalMotionSign, NativeVerticalMotionUnit,
    VerticalTransformResult,
};
use flexpart_gpu::meteorology::{FieldId, Snapshot, TemporalKind, VerticalStaggering, FIELD_SPECS};
use flexpart_gpu::particles::{ParticleStore, MAX_SPECIES};
use flexpart_gpu::release::{
    ReleaseProfile, ReleaseQuantity, ReleaseSource, ReleaseSpec, ReleaseTime,
};
use flexpart_gpu::simulation::{
    BackwardReceptorConfig, BackwardTimeLoopConfig, BackwardTimeLoopDriver,
    CanonicalMeteorologyBracket, CanonicalMeteorologySlot, ForwardStepForcing,
    ForwardTimeLoopConfig, ForwardTimeLoopDriver, ForwardTimeLoopMode, MetTimeBracket,
    TimeLoopError, TransportSettlingConfig,
};
use flexpart_gpu::wind::{uniform_wind_field, SurfaceFields, WindFieldGrid};
use serde_json::json;

const CHILD_ENV: &str = "FLEXPART_TEST_STALLED_QUEUE_CASE";
const PASSED_MARKER: &str = "stalled-queue-result: timed-out";
/// Result of the backward case, which does not reach a device wait.
const REFUSED_MARKER: &str = "stalled-queue-result: refused before the submission";
const CASES: [&str; 4] = [
    "forward-step",
    "forward-finalize",
    "backward-refusal",
    "decay",
];
/// One wait limit plus setup. A step that goes on after a timeout can block for good.
const CHILD_LIMIT: Duration = Duration::from_secs(150);
/// A refused call must not wait again.
const REFUSAL_LIMIT: Duration = Duration::from_secs(5);
const FIRST_STEP: &str = "20240101000001";
const NEXT_STEP: &str = "20240101000002";
const START_SECONDS: i64 = 1_704_067_200;
const NX: usize = 8;
const NY: usize = 4;
const LON: f64 = 6.6875;
const LAT: f64 = 50.25;
const HEIGHT_M: f64 = 100.0;

fn stall(ctx: &GpuContext) {
    println!("adapter: {:?}", ctx.adapter_info());
    stalled_queue::stall(&ctx.device, ctx.adapter_info().backend);
}

fn assert_wait_timed_out<T>(result: Result<T, TimeLoopError>) {
    match result {
        Err(TimeLoopError::GpuBuffer(GpuBufferError::DeviceWaitTimedOut { waited })) => {
            println!("waited: {waited:?}");
        }
        Err(other) => panic!("expected a timed-out device wait, got {other:?}"),
        Ok(_) => panic!("a timed-out device wait was taken for completion"),
    }
}

/// Every later call must fail at once, although the device itself is not lost.
fn assert_refused<T>(call: impl FnOnce() -> Result<T, TimeLoopError>) {
    let start = Instant::now();
    assert_wait_timed_out(call());
    assert!(start.elapsed() < REFUSAL_LIMIT, "refusal waited again");
}

fn grid() -> GridDomain {
    GridDomain {
        xlon0: 6.0,
        ylat0: 50.0,
        dx: 0.25,
        dy: 0.25,
        nx: NX,
        ny: NY,
    }
}

/// Regional column fixture with a constant wind and resting native motion.
fn snapshot(seconds: i64) -> Snapshot {
    let mut snapshot: Snapshot = serde_json::from_str(include_str!(
        "../fixtures/vertical/synthetic-column-v1.json"
    ))
    .expect("vertical fixture");
    snapshot.horizontal_grid.nx = NX;
    snapshot.horizontal_grid.ny = NY;
    for field in &mut snapshot.fields {
        field.shape[0] = NX;
        field.shape[1] = NY;
        field.values = field
            .values
            .iter()
            .flat_map(|value| [*value; NX * NY])
            .collect();
        if field.time.kind != TemporalKind::Static {
            field.time.valid_time_epoch_seconds = seconds;
        }
        if field.id == FieldId::SurfacePressure {
            field.values.fill(101_325.0);
        }
    }
    for (id, template, value) in [
        (FieldId::WindU, FieldId::Temperature, 0.5),
        (FieldId::WindV, FieldId::Temperature, 0.125),
        (FieldId::WindU10m, FieldId::Temperature2m, 0.5),
        (FieldId::WindV10m, FieldId::Temperature2m, 0.125),
        (FieldId::SurfaceStressEastward, FieldId::Temperature2m, 0.2),
        (FieldId::SurfaceStressNorthward, FieldId::Temperature2m, 0.1),
        (FieldId::SensibleHeatFlux, FieldId::Temperature2m, 32.0),
        (FieldId::SurfaceSolarRadiation, FieldId::Temperature2m, 80.0),
    ] {
        let mut field = snapshot
            .fields
            .iter()
            .find(|field| field.id == template)
            .expect("template field")
            .clone();
        let spec = FIELD_SPECS
            .iter()
            .find(|spec| spec.id == id)
            .expect("field specification");
        field.id = id;
        field.unit = spec.unit;
        field.sign = spec.sign;
        field.values.fill(value);
        snapshot.fields.push(field);
    }
    snapshot
}

fn runtime(snapshot: &Snapshot) -> VerticalTransformResult {
    let motion = NativeVerticalMotion {
        kind: NativeVerticalMotionKind::PressureVelocityOmega,
        unit: NativeVerticalMotionUnit::PascalPerSecond,
        sign: NativeVerticalMotionSign::PositivePressureIncreasing,
        vertical_staggering: VerticalStaggering::LevelInterface,
        values: vec![0.0; NX * NY * 4],
        provenance: NativeVerticalMotionProvenance {
            source_id: "#459 synthetic geometry".into(),
        },
    };
    reconstruct_vertical_geometry_with_motion(snapshot, &motion).expect("vertical geometry")
}

fn bracket<'a>(
    ctx: &GpuContext,
    snapshots: [&'a Snapshot; 2],
    runtimes: [&'a VerticalTransformResult; 2],
) -> CanonicalMeteorologyBracket<'a> {
    let views = runtimes.map(|runtime| runtime.runtime_view().expect("runtime view"));
    let uv_preparer = pollster::block_on(SharedHeightPreparer::new(ctx)).expect("U/V preparer");
    let w_preparer = pollster::block_on(SharedHeightWPreparer::new(ctx)).expect("W preparer");
    let sources =
        [0, 1].map(|i| SharedHeightSource::upload(ctx, snapshots[i], views[i]).expect("source"));
    let mut encoder = ctx
        .device
        .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
    let target = uv_preparer
        .initialize(
            ctx,
            &sources[0],
            SharedHeightInitialization::RegionalMother,
            &mut encoder,
        )
        .expect("shared heights");
    let uv = sources.map(|source| {
        Arc::new(
            uv_preparer
                .prepare(ctx, &source, &target, &mut encoder)
                .expect("prepared U/V"),
        )
    });
    let w = [0, 1].map(|i| {
        let source = SharedHeightWSource::upload(ctx, snapshots[i], views[i], Arc::clone(&uv[i]))
            .expect("W source");
        Arc::new(
            w_preparer
                .prepare(ctx, &source, &mut encoder)
                .expect("prepared W"),
        )
    });
    let pbl_preparer = PblSurfacePreparer::new(ctx);
    let pbl = [0, 1].map(|i| {
        let columns =
            SharedHeightDensitySource::upload(ctx, snapshots[i], views[i], Arc::clone(&uv[i]))
                .expect("column source");
        let source = PblSurfaceSource::upload(ctx, snapshots[i], &columns).expect("PBL source");
        Arc::new(
            pbl_preparer
                .prepare(ctx, source, &mut encoder)
                .expect("prepared PBL grids"),
        )
    });
    ctx.queue.submit(Some(encoder.finish()));
    let density = bracket_density::prepared_density(ctx, snapshots, views, &uv);
    for analysis in &pbl {
        pollster::block_on(analysis.release_native_uploads(ctx)).expect("derived PBL grids");
    }
    CanonicalMeteorologyBracket::from_shared_height_vector(snapshots, views, uv, w)
        .and_then(|bracket| bracket.with_air_density(density))
        .and_then(|bracket| bracket.with_pbl_surface(pbl))
        .expect("canonical bracket")
}

fn gas() -> SpeciesConfig {
    serde_json::from_value(json!({
        "name": "gas", "raw": {"pdensity": "-0.9E+9"}
    }))
    .expect("gas species")
}

fn carrier() -> TransportSettlingConfig {
    TransportSettlingConfig {
        species: vec![gas()],
        ..TransportSettlingConfig::default()
    }
}

fn forward_driver() -> ForwardTimeLoopDriver {
    let species = gas();
    let release: ReleaseSpec = serde_json::from_value(json!({
        "schema": "flexpart-gpu.release-spec", "schema_version": 1, "release": {
            "id": "stalled-queue",
            "profile": ReleaseProfile::Instant {
                at: ReleaseTime::parse_utc(FIRST_STEP).expect("release time"),
            },
            "horizontal_ref": "geographic_wgs84_degrees",
            "geometry": {"kind": "point", "lon_deg": LON, "lat_deg": LAT},
            "height": {"kind": "fixed", "reference": "agl", "height_m": HEIGHT_M},
            "inventories": [{"species_id": species.name, "mass_slot": 0,
                "quantity": ReleaseQuantity::Mass { kg: 1.0 }}],
            "particle_count": 1,
            "sampling_seed": null,
            "source": ReleaseSource::ExplicitV1 { source_id: "issue-459-fixture".into() },
        },
    }))
    .expect("valid release");
    // Without host synchronization, no readback follows the device wait.
    let config = ForwardTimeLoopConfig {
        transport_settling: Some(carrier()),
        start_timestamp: FIRST_STEP.into(),
        end_timestamp: NEXT_STEP.into(),
        timestep_seconds: 1,
        sync_particle_store_each_step: false,
        collect_deposition_probabilities_each_step: false,
        ..ForwardTimeLoopConfig::default()
    };
    pollster::block_on(ForwardTimeLoopDriver::new_on_context(
        Arc::new(gpu_context::open().expect("GPU context")),
        config,
        &[release],
        &[species],
        grid(),
        1,
        ForwardTimeLoopMode::Standard,
    ))
    .expect("forward driver")
}

fn backward_driver() -> BackwardTimeLoopDriver {
    let config = BackwardTimeLoopConfig {
        transport_settling: Some(carrier()),
        start_timestamp: NEXT_STEP.into(),
        end_timestamp: FIRST_STEP.into(),
        timestep_seconds: 1,
        receptors: vec![BackwardReceptorConfig {
            species_masses_kg: None,
            name: "stalled-queue".into(),
            lon: LON,
            lat: LAT,
            z_m: HEIGHT_M,
            particle_count: 1,
            mass_kg: 1.0,
        }],
        ..BackwardTimeLoopConfig::default()
    };
    gpu_context::open_owner(
        BackwardTimeLoopDriver::new(config, grid(), 1),
        BackwardTimeLoopDriver::meteorology_context,
    )
    .expect("backward driver")
}

fn run_time_loop_case(case: &str) {
    let snapshots = [START_SECONDS, START_SECONDS + 4].map(snapshot);
    let runtimes = [0, 1].map(|i| runtime(&snapshots[i]));
    let source = |ctx: &GpuContext| {
        bracket(
            ctx,
            [&snapshots[0], &snapshots[1]],
            [&runtimes[0], &runtimes[1]],
        )
    };
    let wind_grid = WindFieldGrid::new(
        8,
        4,
        3,
        3,
        3,
        0.25,
        0.25,
        6.0,
        50.0,
        ndarray::Array1::from_vec(vec![0.0, 1.0, 2.0]),
    );
    let wind = uniform_wind_field(&wind_grid, 0.0, 0.0, 0.0);
    let mut surface = SurfaceFields::zeros(NX, NY);
    surface.surface_pressure_pa.fill(101_325.0);
    surface.temperature_2m_k.fill(290.0);
    surface.dewpoint_2m_k.fill(285.0);
    surface.mixing_height_m.fill(1000.0);
    let mut met = MetTimeBracket {
        canonical: None,
        wind_t0: &wind,
        wind_t1: &wind,
        surface_t0: &surface,
        surface_t1: &surface,
        time_t0_seconds: START_SECONDS,
        time_t1_seconds: START_SECONDS + 4,
    };
    let forcing = ForwardStepForcing::default();
    let mut slot = CanonicalMeteorologySlot::default();

    if case == "backward-refusal" {
        let mut driver = backward_driver();
        let resources = Arc::clone(
            driver
                .prepare_canonical_meteorology(source(driver.meteorology_context()), &mut slot)
                .expect("canonical meteorology")
                .resources(),
        );
        met.canonical = Some(&resources);
        stall(driver.meteorology_context());
        let result = pollster::block_on(driver.run_timestep(&met, &forcing));
        assert!(
            matches!(
                result,
                Err(TimeLoopError::CanonicalMeteorology(
                    MeteorologyCompositionError::Unsupported(reason)
                )) if reason.contains("backward receptors")
            ),
            "the backward start is admitted, so restore its wait check (#459)"
        );
        println!("{REFUSED_MARKER}");
        std::process::exit(0);
    }

    let mut driver = forward_driver();
    let resources = Arc::clone(
        driver
            .prepare_canonical_meteorology(source(driver.meteorology_context()), &mut slot)
            .expect("canonical meteorology")
            .resources(),
    );
    met.canonical = Some(&resources);
    stall(driver.meteorology_context());
    // The first step only submits. The next call waits for it.
    pollster::block_on(driver.run_timestep(&met, &forcing)).expect("submission without a wait");
    if case == "forward-step" {
        assert_wait_timed_out(pollster::block_on(driver.run_timestep(&met, &forcing)));
    } else {
        assert_wait_timed_out(pollster::block_on(driver.finalize()));
    }
    assert_refused(|| pollster::block_on(driver.run_timestep(&met, &forcing)));
    assert_refused(|| pollster::block_on(driver.finalize()));
    assert_refused(|| pollster::block_on(driver.download_last_release()));
    std::process::exit(finish());
}

fn run_decay_case() {
    let ctx = gpu_context::open().expect("GPU context");
    let particles = ParticleBuffers::from_store(&ctx, &ParticleStore::with_capacity(1));
    let kernel = DecayDispatchKernel::new(&ctx);
    let params = DecayStepParams {
        dt_seconds: 1.0,
        decay_constants_s_inv: [0.01; MAX_SPECIES],
    };
    stall(&ctx);
    let result = dispatch_decay_gpu_with_kernel(&ctx, &particles, params, &kernel);
    assert!(
        matches!(
            result,
            Err(GpuDecayError::Buffer(
                GpuBufferError::DeviceWaitTimedOut { .. }
            ))
        ),
        "expected a timed-out device wait, got {result:?}"
    );
    std::process::exit(finish());
}

/// Report success; the caller ends the process before the stalled device is dropped.
fn finish() -> i32 {
    println!("{PASSED_MARKER}");
    0
}

/// Run one case and end the process, also on a failed assertion: dropping the
/// stalled device could block.
fn run_child(case: &str) -> ! {
    std::panic::set_hook(Box::new(|info| {
        eprintln!("{info}");
        std::process::exit(1);
    }));
    if case == "decay" {
        run_decay_case();
    } else {
        run_time_loop_case(case);
    }
    unreachable!("every case ends the process");
}

#[test]
#[ignore = "waits for the 59 s limit of a device wait; needs a Vulkan or DX12 adapter"]
fn test_stalled_queue_wait_without_readback_returns_timeout_error() {
    if let Ok(case) = std::env::var(CHILD_ENV) {
        run_child(&case);
    }

    const NAME: &str = "test_stalled_queue_wait_without_readback_returns_timeout_error";
    let start = Instant::now();
    let children = CASES.map(|case| {
        let child = Command::new(std::env::current_exe().expect("test executable"))
            .args([
                "--exact",
                NAME,
                "--ignored",
                "--nocapture",
                "--test-threads=1",
            ])
            .env(CHILD_ENV, case)
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .expect("child process");
        (case, child)
    });
    let mut failed = Vec::new();
    for (case, mut child) in children {
        while child.try_wait().expect("child status").is_none() {
            if start.elapsed() > CHILD_LIMIT {
                child.kill().expect("stopped child");
                break;
            }
            std::thread::sleep(Duration::from_millis(100));
        }
        let output = child.wait_with_output().expect("child output");
        let stdout = String::from_utf8_lossy(&output.stdout);
        println!(
            "== {case}: {:?}\n{stdout}\n{}",
            output.status,
            String::from_utf8_lossy(&output.stderr)
        );
        let marker = match case {
            "backward-refusal" => REFUSED_MARKER,
            _ => PASSED_MARKER,
        };
        if !output.status.success() || !stdout.contains(marker) {
            failed.push(case);
        }
    }
    assert!(failed.is_empty(), "no timeout error in {failed:?}");
}
