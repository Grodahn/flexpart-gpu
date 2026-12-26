//! The cohort plan covers the memory that the production driver allocates (#575).
//!
//! The device counts its buffers. The test compares them with the plan in every state that the
//! plan distinguishes, for two resident cohorts on one context with one shared bracket. A new or
//! larger buffer of the driver fails here until the inventory of the plan contains it.
//!
//! `cargo test --test cohort_plan_gpu -- --nocapture`

#[path = "support/gpu_context.rs"]
mod gpu_context;

use flexpart_gpu::gpu::buffers::wait_for_submitted_work;
use std::sync::Arc;

use flexpart_gpu::config::SpeciesConfig;
use flexpart_gpu::coords::GridDomain;
use flexpart_gpu::gpu::shared_height::{
    SharedHeightInitialization, SharedHeightPreparer, SharedHeightSource,
};
use flexpart_gpu::gpu::shared_height_w::{
    PreparedSharedHeightW, SharedHeightWPreparer, SharedHeightWSource,
};
use flexpart_gpu::gpu::GpuContext;
use flexpart_gpu::meteorology::vertical::{
    reconstruct_vertical_geometry_with_motion, NativeVerticalMotion, NativeVerticalMotionKind,
    NativeVerticalMotionProvenance, NativeVerticalMotionSign, NativeVerticalMotionUnit,
    VerticalTransformResult,
};
use flexpart_gpu::meteorology::{FieldId, Snapshot, TemporalKind, VerticalStaggering, FIELD_SPECS};
use flexpart_gpu::release::{
    ReleaseProfile, ReleaseQuantity, ReleaseSource, ReleaseSpec, ReleaseTime,
};
use flexpart_gpu::simulation::cohort_plan::{
    CohortPlan, CohortPlanRequest, CohortRunFeatures, HostMemory, MemoryBudget,
    MeteorologyResidency, ResourceEstimate, ResourceLifetime, ResourceOwner, ResourcePlace,
    SafetyMargin,
};
use flexpart_gpu::simulation::{
    CanonicalMeteorologyBracket, CanonicalMeteorologySlot, ForwardStepForcing,
    ForwardStepMeteorology, ForwardTimeLoopConfig, ForwardTimeLoopDriver, ForwardTimeLoopMode,
    TransportSettlingConfig,
};
use serde_json::json;

const FIRST_STEP: &str = "20240101000001";
const LAST_STEP: &str = "20240101000003";
const START_SECONDS: i64 = 1_704_067_200;
/// Enough columns that the weather is far larger than the allowances for small buffers.
const NX: usize = 128;
const NY: usize = 128;
const COHORT: u32 = 43_680;
/// Storage, upload, and control allocations are counted in 64 KiB pages by DX12.
/// The first three control buffers are the ledger, absent input, and one combine uniform.
const RESIDENT_CONTROL_BUFFERS: u64 = 3;
/// In the release step the fixture also keeps one constructor upload, three release,
/// predictor, and ledger uniforms, six query/qualification uniforms, and nine small uploads.
const RELEASE_CONTROL_BUFFERS: u64 = RESIDENT_CONTROL_BUFFERS + 1 + 3 + 6 + 9;
/// The bracket keeps one control buffer, the status of the shared heights.
const BRACKET_CONTROL_BUFFERS: u64 = 1;
/// Until the device has completed the preparation, three placeholders of the initializer,
/// five uniforms and five small uploads exist as well.
const LOADING_CONTROL_BUFFERS: u64 = BRACKET_CONTROL_BUFFERS + 3 + 5 + 5;
/// Largest share of the estimate that the device may stay below it [percent].
const UNUSED_PERCENT: u64 = 3;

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
            source_id: "#575 synthetic geometry".into(),
        },
    };
    reconstruct_vertical_geometry_with_motion(snapshot, &motion).expect("vertical geometry")
}

struct Weather {
    snapshots: [Snapshot; 2],
    runtimes: [VerticalTransformResult; 2],
}

impl Weather {
    fn new() -> Self {
        let snapshots = [START_SECONDS, START_SECONDS + 4].map(snapshot);
        let runtimes = [0, 1].map(|i| runtime(&snapshots[i]));
        Self {
            snapshots,
            runtimes,
        }
    }

    /// Prepare both analyses and return the bracket with its winds, whose uploads still exist.
    fn prepare(
        &self,
        ctx: &GpuContext,
    ) -> (
        CanonicalMeteorologyBracket<'_>,
        [Arc<PreparedSharedHeightW>; 2],
    ) {
        let snapshots = [&self.snapshots[0], &self.snapshots[1]];
        let views = [0, 1].map(|i| self.runtimes[i].runtime_view().expect("runtime view"));
        let uv_preparer = pollster::block_on(SharedHeightPreparer::new(ctx)).expect("U/V preparer");
        let w_preparer = pollster::block_on(SharedHeightWPreparer::new(ctx)).expect("W preparer");
        let sources = [0, 1]
            .map(|i| SharedHeightSource::upload(ctx, snapshots[i], views[i]).expect("source"));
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
            let source =
                SharedHeightWSource::upload(ctx, snapshots[i], views[i], Arc::clone(&uv[i]))
                    .expect("W source");
            Arc::new(
                w_preparer
                    .prepare(ctx, &source, &mut encoder)
                    .expect("prepared W"),
            )
        });
        ctx.submit(encoder.finish())
            .expect("prepared winds submitted");
        let bracket =
            CanonicalMeteorologyBracket::from_shared_height_vector(snapshots, views, uv, w.clone())
                .expect("canonical bracket");
        (bracket, w)
    }

    fn residency(&self) -> MeteorologyResidency {
        let level_count = self.runtimes[0]
            .runtime_view()
            .expect("view")
            .dimensions()
            .2
            + 1;
        MeteorologyResidency::shared_bracket(
            u32::try_from(NX).expect("nx"),
            u32::try_from(NY).expect("ny"),
            u32::try_from(level_count).expect("levels"),
        )
    }
}

/// A run whose first step releases the complete cohort.
fn driver(ctx: &Arc<GpuContext>) -> ForwardTimeLoopDriver {
    let species: SpeciesConfig =
        serde_json::from_value(json!({"name": "gas", "raw": {"pdensity": "-0.9E+9"}}))
            .expect("gas species");
    let release: ReleaseSpec = serde_json::from_value(json!({
        "schema": "flexpart-gpu.release-spec", "schema_version": 1, "release": {
            "id": "cohort-plan",
            "profile": ReleaseProfile::Instant {
                at: ReleaseTime::parse_utc(FIRST_STEP).expect("release time"),
            },
            "horizontal_ref": "geographic_wgs84_degrees",
            "geometry": {"kind": "point", "lon_deg": 6.6875, "lat_deg": 50.25},
            "height": {"kind": "fixed", "reference": "agl", "height_m": 100.0},
            "inventories": [{"species_id": species.name, "mass_slot": 0,
                "quantity": ReleaseQuantity::Mass { kg: 1.0 }}],
            "particle_count": COHORT,
            "sampling_seed": null,
            "source": ReleaseSource::ExplicitV1 { source_id: "issue-575-fixture".into() },
        },
    }))
    .expect("valid release");
    pollster::block_on(ForwardTimeLoopDriver::new_on_context(
        Arc::clone(ctx),
        config(&species),
        &[release],
        &[species],
        GridDomain {
            xlon0: 6.0,
            ylat0: 50.0,
            dx: 0.25,
            dy: 0.25,
            nx: NX,
            ny: NY,
        },
        COHORT as usize,
        ForwardTimeLoopMode::DeterministicAdvectionOnly,
    ))
    .expect("forward driver")
}

fn config(species: &SpeciesConfig) -> ForwardTimeLoopConfig {
    ForwardTimeLoopConfig {
        transport_settling: Some(TransportSettlingConfig {
            species: vec![species.clone()],
            ..TransportSettlingConfig::default()
        }),
        start_timestamp: FIRST_STEP.into(),
        end_timestamp: LAST_STEP.into(),
        timestep_seconds: 1,
        sync_particle_store_each_step: false,
        collect_deposition_probabilities_each_step: false,
        ..ForwardTimeLoopConfig::default()
    }
}

fn plan(ctx: &GpuContext, meteorology: MeteorologyResidency) -> CohortPlan {
    CohortPlan::new(&CohortPlanRequest {
        logical_particles: 2 * u64::from(COHORT),
        transport_intervals: 2,
        features: CohortRunFeatures::DETERMINISTIC,
        meteorology,
        device_limits: (&ctx.device.limits()).into(),
        // Exactly one cohort of particle records per buffer.
        per_buffer_margin: SafetyMargin::Bytes(
            ctx.device
                .limits()
                .max_buffer_size
                .min(2_000_000_000)
                .min(u64::from(
                    ctx.device.limits().max_storage_buffer_binding_size,
                ))
                - 96 * u64::from(COHORT),
        ),
        gpu_budget: MemoryBudget {
            configured_bytes: 1 << 40,
            reserve: SafetyMargin::Bytes(0),
        },
        host: HostMemory::default(),
    })
    .expect("plan")
}

/// Memory of all live buffers, without any wait for the device.
fn buffer_bytes(ctx: &GpuContext) -> u64 {
    let bytes = ctx.device.get_internal_counters().hal.buffer_memory.read();
    u64::try_from(bytes).expect("byte count")
}

fn settled_bytes(ctx: &GpuContext) -> u64 {
    wait_for_submitted_work(ctx).expect("completed device work");
    buffer_bytes(ctx)
}

/// Release the upload that `wgpu` keeps from opening the device until the first submission.
///
/// If the zero point still contained it, its later release would hide one page of the bracket.
fn release_startup_upload(ctx: &GpuContext) {
    let encoder = ctx
        .device
        .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
    ctx.submit(encoder.finish()).expect("first submission");
}

/// Measure the device's counted allocation size for a single storage word.
fn allocation_granularity(ctx: &GpuContext) -> u64 {
    let before = settled_bytes(ctx);
    let smallest = ctx.device.create_buffer(&wgpu::BufferDescriptor {
        label: Some("allocation granularity"),
        size: 4,
        usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_DST,
        mapped_at_creation: false,
    });
    let granularity = buffer_bytes(ctx) - before;
    drop(smallest);
    granularity
}

/// Bytes that the allocator with this granularity may add to the selected device buffers of the plan.
fn rounding(
    granularity: u64,
    plan: &CohortPlan,
    select: impl Fn(&ResourceEstimate) -> bool,
) -> u64 {
    plan.resources
        .iter()
        .filter(|resource| {
            matches!(
                resource.place,
                ResourcePlace::DeviceStorage | ResourcePlace::Staging
            ) && select(resource)
        })
        .map(|resource| {
            let block = resource.bytes_per_buffer.next_multiple_of(granularity);
            resource.buffers * (block - resource.bytes_per_buffer)
        })
        .sum()
}

/// Translate a grouped control estimate into separately allocated DX12 buffers.
fn control_rounding(
    ctx: &GpuContext,
    granularity: u64,
    plan: &CohortPlan,
    name: &str,
    buffers: u64,
) -> u64 {
    if ctx.backend() != wgpu::Backend::Dx12 {
        return 0;
    }
    let control = plan
        .resources
        .iter()
        .find(|resource| resource.name == name)
        .expect("control estimate");
    // Every control buffer of this fixture fits in one DX12 allocation page.
    (buffers * granularity).saturating_sub(control.bytes_per_buffer)
}

fn assert_covered(state: &str, estimate: u64, rounding: u64, allocated: u64) {
    println!("{state}: estimate {estimate}, rounding {rounding}, allocated {allocated}");
    assert!(allocated <= estimate + rounding, "{state} exceeds the plan");
    assert!(
        allocated >= estimate - estimate * UNUSED_PERCENT / 100,
        "{state}: the plan counts memory that does not exist"
    );
}

#[test]
fn test_cohort_plan_covers_device_memory_of_resident_drivers() {
    let ctx = Arc::new(gpu_context::open().expect("the plan check requires an adapter"));
    println!("adapter: {:?}", ctx.adapter_info());
    let weather = Weather::new();
    let prepared_only = MeteorologyResidency {
        loading_analyses: 0,
        ..weather.residency()
    };
    let retained = plan(
        &ctx,
        MeteorologyResidency {
            native_uploads_retained: true,
            ..prepared_only
        },
    );
    let planned = plan(&ctx, prepared_only);
    assert_eq!(planned.cohort_capacity, u64::from(COHORT));
    assert_eq!((planned.cohort_count, planned.batch_count), (2, 1));

    release_startup_upload(&ctx);
    let granularity = allocation_granularity(&ctx);
    let empty = settled_bytes(&ctx);
    let (bracket, winds) = weather.prepare(&ctx);
    // Two analyses load here at once: their uploads and staging coexist with the prepared winds.
    let loading = plan(
        &ctx,
        MeteorologyResidency {
            loading_analyses: 2,
            ..prepared_only
        },
    );
    let bracket_rounding = |plan: &CohortPlan| {
        rounding(granularity, plan, |r| r.owner == ResourceOwner::Shared)
            + control_rounding(
                &ctx,
                granularity,
                plan,
                "preparation_control",
                BRACKET_CONTROL_BUFFERS,
            )
    };
    let load_only = loading.gpu.shared_bytes - planned.gpu.shared_bytes;
    let preparing = buffer_bytes(&ctx) - empty;
    // The common heights and their status are created here too. Whether the uploads still exist
    // depends on the progress of the device, so only the upper limit is fixed.
    let load_rounding = rounding(granularity, &loading, |r| {
        r.lifetime == ResourceLifetime::Preparation || r.name == "target_heights"
    }) + control_rounding(
        &ctx,
        granularity,
        &loading,
        "preparation_control",
        LOADING_CONTROL_BUFFERS,
    );
    println!(
        "two loading analyses: estimate {load_only}, rounding {load_rounding}, allocated {preparing}"
    );
    assert!(preparing <= load_only + load_rounding);
    assert_covered(
        "bracket with native uploads",
        retained.gpu.shared_bytes,
        bracket_rounding(&retained),
        settled_bytes(&ctx) - empty,
    );
    for w in &winds {
        pollster::block_on(w.release_native_uploads(&ctx)).expect("complete preparation");
    }
    let weather_bytes = settled_bytes(&ctx);
    assert_covered(
        "bracket",
        planned.gpu.shared_bytes,
        bracket_rounding(&planned),
        weather_bytes - empty,
    );

    let mut slot = CanonicalMeteorologySlot::default();
    let mut bracket = Some(bracket);
    let mut resources = None;
    let mut resident = Vec::new();
    let mut before = weather_bytes;
    let resident_rounding = rounding(granularity, &planned, |r| {
        r.owner == ResourceOwner::Cohort && r.lifetime == ResourceLifetime::Run
    }) + control_rounding(
        &ctx,
        granularity,
        &planned,
        "ledger_and_step_control",
        RESIDENT_CONTROL_BUFFERS,
    );
    let release_rounding = rounding(granularity, &planned, |r| {
        r.owner == ResourceOwner::Cohort
            && matches!(
                r.lifetime,
                ResourceLifetime::Run | ResourceLifetime::Release
            )
    }) + control_rounding(
        &ctx,
        granularity,
        &planned,
        "ledger_and_step_control",
        RELEASE_CONTROL_BUFFERS,
    );
    for cohort in 0..2 {
        let mut driver = driver(&ctx);
        // One adoption serves every driver, as in `m1-scale-run`.
        if let Some(bracket) = bracket.take() {
            let prepared = driver
                .prepare_canonical_meteorology(bracket, &mut slot)
                .expect("canonical meteorology");
            resources = Some(Arc::clone(prepared.resources()));
        }
        let canonical = resources.as_ref().expect("adopted bracket");
        let forcing = ForwardStepForcing::default();
        let mut step = || {
            pollster::block_on(
                driver.run_timestep(ForwardStepMeteorology::CanonicalOnly(canonical), &forcing),
            )
            .expect("transport step")
        };
        assert_eq!(step().released_count, COHORT as usize);
        // The adopted bracket owns its qualification word independently of either cohort.
        let qualification_bytes = if cohort == 0 { granularity } else { 0 };
        assert_covered(
            &format!("cohort {cohort}, release step"),
            planned.gpu.cohort_peak_bytes,
            release_rounding,
            buffer_bytes(&ctx) - before - qualification_bytes,
        );
        assert_covered(
            &format!("cohort {cohort}, resident"),
            planned.gpu.cohort_resident_bytes,
            resident_rounding,
            settled_bytes(&ctx) - before - qualification_bytes,
        );
        resident.push(driver);
        before = settled_bytes(&ctx);
    }
    let weather_rounding = bracket_rounding(&planned);
    assert!(
        before - empty <= planned.gpu.batch_peak_bytes + weather_rounding + 2 * release_rounding
    );

    // A batch gives its memory back before the next one starts.
    // The qualification word of the adopted bracket stays.
    drop(resident);
    let left = settled_bytes(&ctx) - weather_bytes;
    assert_eq!(
        left, granularity,
        "only the qualification word stays allocated"
    );
}
