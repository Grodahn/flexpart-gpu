//! The cohort plan covers the memory that the production driver allocates (#575).
//!
//! The device counts its buffers. The test compares them with the plan in every state that the
//! plan distinguishes, for two resident cohorts on one context with one shared bracket. A new or
//! larger buffer of the driver fails here until the inventory of the plan contains it.
//!
//! `cargo test --test cohort_plan_gpu -- --nocapture`

#[path = "support/allocated_bytes.rs"]
mod allocated_bytes;
#[path = "support/gpu_context.rs"]
mod gpu_context;

use allocated_bytes::{
    AllocatedBytes, BufferUse, READBACK, STORAGE, STORAGE_COPIED, STORAGE_READ, STORAGE_WRITTEN,
    UNIFORM,
};
use flexpart_gpu::gpu::buffers::{observe_submissions, wait_for_submitted_work};
use std::sync::atomic::{AtomicBool, AtomicU64, Ordering};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};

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
use flexpart_gpu::release_injection::ReleaseAllocationInput;
use flexpart_gpu::simulation::cohort_plan::{
    CohortPlan, CohortPlanRequest, CohortRunFeatures, HostMemory, MemoryBudget,
    MeteorologyResidency, ResourceEstimate, ResourceLifetime, ResourceOwner, ResourcePlace,
    SafetyMargin,
};
use flexpart_gpu::simulation::cohorts::{CohortOutput, CohortRun, CohortRunResult, CohortRunSetup};
use flexpart_gpu::simulation::weather::{
    WeatherInput, WeatherMemory, WeatherReadError, WeatherSource, WeatherStream, WeatherTimeline,
};
use flexpart_gpu::simulation::{
    CanonicalMeteorologyBracket, CanonicalMeteorologySlot, ForwardDepositionOperators,
    ForwardStepForcing, ForwardStepMeteorology, ForwardTimeLoopConfig, ForwardTimeLoopDriver,
    ForwardTimeLoopMode, MetTimeBracket, TransportSettlingConfig,
};
use flexpart_gpu::wind::{SurfaceFields, WindField3D};
use serde_json::json;

const FIRST_STEP: &str = "20240101000001";
const LAST_STEP: &str = "20240101000003";
const START_SECONDS: i64 = 1_704_067_200;
/// Enough columns that the weather is far larger than the allowances for small buffers.
const NX: usize = 128;
const NY: usize = 128;
const COHORT: u32 = 43_680;
/// Separately allocated small buffers of one use, with their requested sizes. The plan covers them with
/// two allowances only. What the device counts for each one depends on its size and its use.
type Small = (BufferUse, &'static [u64]);
/// `DeviceInventory` of `forward/ledger.rs`: four status words, seven exact stocks and six masses for
/// each of four species. An exact stock has 13 digits of one word.
const LEDGER_STATE: u64 = 16 + 4 * (7 * 13 + 6) * 4;
/// The ledger and the stand-in for an absent release (one particle).
const LEDGER_BUFFERS: Small = (STORAGE_READ, &[LEDGER_STATE, 96]);
/// The copy of the ledger for the host.
const LEDGER_READBACK: Small = (READBACK, &[LEDGER_STATE]);
/// The one combining level that this capacity needs. `create_buffer_init` fills a new buffer through an
/// upload of equal size. This one waits for the first submission, as `particles_upload` does.
const COMBINE_UNIFORM: &[u64] = &[16];
/// Uniforms of a release step, each with its upload: sampling domain and placement (`release.rs`), 20
/// words of the predictor (`advection_resident.rs`), ledger audit with 12 words and one stock, particle
/// queries and two samples (`shared_wind.rs`).
const STEP_UNIFORMS: &[u64] = &[32, 16, 80, 48 + 4 * 13 * 4, 16, 48, 48];
/// Uniforms of the scan of both analyses. Only the first step of a bracket has them, in one cohort.
const QUALIFICATION_UNIFORMS: &[u64] = &[16, 16];
/// The status of the shared heights, which the bracket keeps.
const BRACKET_CONTROL: Small = (STORAGE_READ, &[8]);
/// The verdict of the scan, which an adopted bracket keeps.
const VERDICT: Small = (STORAGE_COPIED, &[4]);
/// Placeholders of the height initializer (`shared_height.rs`), until the preparation is complete.
const INITIALIZER_PLACEHOLDERS: Small = (STORAGE_READ, &[4, 4, 4]);
/// Uniforms, each with its upload, of the initializer and of U/V and W for two analyses at once. A
/// weather stream loads one at a time and needs less.
const LOADING_UNIFORMS: &[u64] = &[16, 16, 48, 16, 48];
/// What the turbulence keeps beside its lanes: permit, verdict and the word that stands in for a missing
/// tropopause (`turbulence_inputs.rs`).
const TURBULENCE_KEPT: &[Small] = &[(STORAGE_COPIED, &[8]), (READBACK, &[4]), (STORAGE, &[4])];
/// Uniforms of a turbulence step, each with its upload: reset and particle queries, weights and mixing
/// height of the PBL grids at the step time, the three samplers, gate and fused kernel. The transport of
/// the other driver scanned the bracket before, so the start wind adds no scan here.
const TURBULENCE_UNIFORMS: &[u64] = &[16, 16, 16, 16, 32, 32, 48, 64, 64];
/// Release-time analysis weights, placement range and Philox identity (#650).
const TURBULENT_RELEASE_UNIFORM: &[u64] = &[80];
/// Uniform of the PBL derivation of one analysis.
const DERIVATION_UNIFORMS: &[u64] = &[16];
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

/// Declared surface fluxes of the PBL derivation, equal in all columns.
fn add_surface_fluxes(snapshot: &mut Snapshot) {
    let template = snapshot
        .fields
        .iter()
        .find(|field| field.id == FieldId::Temperature2m)
        .expect("template field")
        .clone();
    for (id, value) in [
        (FieldId::SurfaceStressEastward, 0.1),
        (FieldId::SurfaceStressNorthward, 0.05),
        (FieldId::SensibleHeatFlux, 40.0),
        (FieldId::SurfaceSolarRadiation, 200.0),
    ] {
        let spec = FIELD_SPECS
            .iter()
            .find(|spec| spec.id == id)
            .expect("field specification");
        let mut field = template.clone();
        (field.id, field.unit, field.sign) = (id, spec.unit, spec.sign);
        field.values.fill(value);
        snapshot.fields.push(field);
    }
}

fn runtime(snapshot: &Snapshot) -> VerticalTransformResult {
    reconstruct_vertical_geometry_with_motion(snapshot, &resting_motion())
        .expect("vertical geometry")
}

fn resting_motion() -> NativeVerticalMotion {
    NativeVerticalMotion {
        kind: NativeVerticalMotionKind::PressureVelocityOmega,
        unit: NativeVerticalMotionUnit::PascalPerSecond,
        sign: NativeVerticalMotionSign::PositivePressureIncreasing,
        vertical_staggering: VerticalStaggering::LevelInterface,
        values: vec![0.0; NX * NY * 4],
        provenance: NativeVerticalMotionProvenance {
            source_id: "#575 synthetic geometry".into(),
        },
    }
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

fn species() -> SpeciesConfig {
    serde_json::from_value(json!({"name": "gas", "raw": {"pdensity": "-0.9E+9"}}))
        .expect("gas species")
}

fn time(text: &str) -> ReleaseTime {
    ReleaseTime::parse_utc(text).expect("release time")
}

fn release(profile: ReleaseProfile, particle_count: u32) -> ReleaseSpec {
    serde_json::from_value(json!({
        "schema": "flexpart-gpu.release-spec", "schema_version": 1, "release": {
            "id": "cohort-plan",
            "profile": profile,
            "horizontal_ref": "geographic_wgs84_degrees",
            "geometry": {"kind": "point", "lon_deg": 6.6875, "lat_deg": 50.25},
            "height": {"kind": "fixed", "reference": "agl", "height_m": 100.0},
            "inventories": [{"species_id": species().name, "mass_slot": 0,
                "quantity": ReleaseQuantity::Mass { kg: 1.0 }}],
            "particle_count": particle_count,
            "sampling_seed": null,
            "source": ReleaseSource::ExplicitV1 { source_id: "issue-575-fixture".into() },
        },
    }))
    .expect("valid release")
}

fn release_grid() -> GridDomain {
    GridDomain {
        xlon0: 6.0,
        ylat0: 50.0,
        dx: 0.25,
        dy: 0.25,
        nx: NX,
        ny: NY,
    }
}

/// A run whose first step releases the complete cohort.
fn driver(ctx: &Arc<GpuContext>) -> ForwardTimeLoopDriver {
    driver_in(ctx, ForwardTimeLoopMode::DeterministicAdvectionOnly, COHORT)
}

fn driver_in(
    ctx: &Arc<GpuContext>,
    mode: ForwardTimeLoopMode,
    particles: u32,
) -> ForwardTimeLoopDriver {
    let at = time(FIRST_STEP);
    pollster::block_on(ForwardTimeLoopDriver::new_on_context(
        Arc::clone(ctx),
        config(&species()),
        &[release(ReleaseProfile::Instant { at }, particles)],
        &[species()],
        release_grid(),
        particles as usize,
        mode,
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
        // Without effect in the deterministic mode, which never has these operators.
        deposition: ForwardDepositionOperators::NONE,
        ..ForwardTimeLoopConfig::default()
    }
}

fn plan(ctx: &GpuContext, meteorology: MeteorologyResidency) -> CohortPlan {
    plan_within(ctx, meteorology, 2, 1 << 40)
}

/// The plan for this number of full cohorts within a device budget.
fn plan_within(
    ctx: &GpuContext,
    meteorology: MeteorologyResidency,
    cohorts: u64,
    configured_bytes: u64,
) -> CohortPlan {
    CohortPlan::new(&CohortPlanRequest {
        logical_particles: cohorts * u64::from(COHORT),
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
            configured_bytes,
            reserve: SafetyMargin::Bytes(0),
        },
        host: HostMemory::default(),
    })
    .expect("plan")
}

/// WARP can crash when two devices of one process work at the same time (`docs/development.md`).
fn one_device_at_a_time() -> MutexGuard<'static, ()> {
    static DEVICE: Mutex<()> = Mutex::new(());
    DEVICE.lock().unwrap_or_else(PoisonError::into_inner)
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

/// Use of a buffer of the plan, from the code that creates it. A new row needs its use here.
fn usage_of(resource: &ResourceEstimate) -> BufferUse {
    match (resource.place, resource.name) {
        (
            ResourcePlace::Staging,
            "particle_readback"
            | "column_status_readback"
            | "pbl_selection_readback"
            | "tropopause_status_readback",
        ) => READBACK,
        (ResourcePlace::Staging, _) => BufferUse::Upload,
        (
            _,
            "release_sampling"
            | "native_uv_upload"
            | "native_w_upload"
            | "native_uv_retained"
            | "native_w_retained"
            | "native_density_upload"
            | "native_surface_upload",
        ) => STORAGE,
        (_, "mass_partial_sums" | "pbl_surface_input") => STORAGE_WRITTEN,
        (
            _,
            "transport_status"
            | "release_templates"
            | "prepared_winds"
            | "wind_column_status"
            | "loading_winds"
            | "loading_column_status"
            | "cached_winds"
            | "cached_column_status"
            | "target_heights"
            | "pbl_derivation_output"
            | "tropopause_fields"
            | "loading_tropopause_fields",
        ) => STORAGE_READ,
        (
            _,
            "particles"
            | "retirement_records"
            | "transport_queries"
            | "transport_winds"
            | "transport_predictor_state"
            | "pbl_fields"
            | "turbulence_queries"
            | "turbulence_lane_status"
            | "turbulence_pbl_samples"
            | "turbulence_density_samples"
            | "turbulence_start_winds"
            | "turbulence_start_wind_status"
            | "derived_pbl_grids"
            | "loading_pbl_grids",
        ) => STORAGE_COPIED,
        (place, name) => panic!("{name} in {place:?} has no known use"),
    }
}

/// Counted bytes of one buffer of this resource.
fn block(allocated: &AllocatedBytes<'_>, resource: &ResourceEstimate) -> u64 {
    allocated.of(usage_of(resource), resource.bytes_per_buffer)
}

fn is_large_buffer(resource: &&ResourceEstimate) -> bool {
    matches!(
        resource.place,
        ResourcePlace::DeviceStorage | ResourcePlace::Staging
    )
}

/// Bytes that the device counts beyond the selected device buffers of the plan.
fn rounding(
    allocated: &AllocatedBytes<'_>,
    plan: &CohortPlan,
    select: impl Fn(&ResourceEstimate) -> bool,
) -> u64 {
    let selected = plan.resources.iter().filter(is_large_buffer);
    selected
        .filter(|resource| select(resource))
        .map(|resource| resource.buffers * (block(allocated, resource) - resource.bytes_per_buffer))
        .sum()
}

/// Small buffers that a driver keeps.
const RESIDENT_CONTROL: &[Small] = &[LEDGER_BUFFERS, (UNIFORM, COMBINE_UNIFORM)];

/// Small buffers of a release step of a driver, with those that it keeps.
const RELEASE_CONTROL: &[Small] = &[
    LEDGER_BUFFERS,
    (UNIFORM, COMBINE_UNIFORM),
    (BufferUse::Upload, COMBINE_UNIFORM),
    (UNIFORM, STEP_UNIFORMS),
    (BufferUse::Upload, STEP_UNIFORMS),
    (UNIFORM, QUALIFICATION_UNIFORMS),
    (BufferUse::Upload, QUALIFICATION_UNIFORMS),
];

/// Small buffers of a preparation, with the one that the bracket keeps.
const LOADING_CONTROL: &[Small] = &[
    BRACKET_CONTROL,
    INITIALIZER_PLACEHOLDERS,
    (UNIFORM, LOADING_UNIFORMS),
    (BufferUse::Upload, LOADING_UNIFORMS),
];

/// Counted bytes of the small buffers of a batch in each state that the phase plan distinguishes.
struct BatchControl {
    /// Between two phases.
    kept: u64,
    /// In a batch that has no completed submission yet.
    constructed: u64,
    preparation: u64,
    transport: u64,
}

impl BatchControl {
    fn new(allocated: &AllocatedBytes<'_>, cohorts: u64) -> Self {
        let kept =
            allocated.sum(&[BRACKET_CONTROL, VERDICT]) + cohorts * allocated.sum(RESIDENT_CONTROL);
        let constructed = kept + cohorts * allocated.sum(&[(BufferUse::Upload, COMBINE_UNIFORM)]);
        let step = [(UNIFORM, STEP_UNIFORMS), (BufferUse::Upload, STEP_UNIFORMS)];
        Self {
            kept,
            constructed,
            preparation: constructed
                + allocated.sum(&[
                    INITIALIZER_PLACEHOLDERS,
                    (UNIFORM, LOADING_UNIFORMS),
                    (BufferUse::Upload, LOADING_UNIFORMS),
                ]),
            // The first ledger readback is recorded while all uploads of the step still wait for the
            // device. It then frees them, so the cohorts never have two of these copies together.
            transport: constructed
                + cohorts * allocated.sum(&step)
                + allocated.sum(&[
                    (UNIFORM, QUALIFICATION_UNIFORMS),
                    (BufferUse::Upload, QUALIFICATION_UNIFORMS),
                    LEDGER_READBACK,
                ]),
        }
    }
}

/// Bytes by which the counted small buffers exceed their allowance in the plan.
fn control_rounding(
    allocated: &AllocatedBytes<'_>,
    plan: &CohortPlan,
    name: &str,
    buffers: &[Small],
) -> u64 {
    let control = plan
        .resources
        .iter()
        .find(|resource| resource.name == name)
        .expect("control estimate");
    let requested: u64 = buffers.iter().flat_map(|(_, sizes)| *sizes).sum();
    assert!(requested <= control.bytes_per_buffer, "{name}: {requested}");
    allocated
        .sum(buffers)
        .saturating_sub(control.bytes_per_buffer)
}

fn assert_covered(state: &str, estimate: u64, rounding: u64, allocated: u64) {
    println!("{state}: estimate {estimate}, rounding {rounding}, allocated {allocated}");
    assert!(allocated <= estimate + rounding, "{state} exceeds the plan");
    assert!(
        allocated >= estimate - estimate * UNUSED_PERCENT / 100,
        "{state}: the plan counts memory that does not exist"
    );
}

/// The rule of a device is exact for any mix of uses, sizes and uploads. One buffer more, or one that
/// lives too long, is visible, also the smallest one.
#[test]
fn test_allocated_bytes_explain_every_live_buffer_and_nothing_else() {
    let _alone = one_device_at_a_time();
    let ctx = gpu_context::open().expect("the check requires an adapter");
    release_startup_upload(&ctx);
    let allocated = AllocatedBytes::of_device(&ctx.device, &ctx.queue);
    let mix: &[Small] = &[
        (STORAGE, &[4, 260, 65_540]),
        (STORAGE_READ, &[LEDGER_STATE, 96]),
        (STORAGE_WRITTEN, &[1_000_004]),
        (STORAGE_COPIED, &[4_008, 40_236]),
        (UNIFORM, &[16, 80, 256, 272]),
        (READBACK, &[LEDGER_STATE]),
    ];
    let expected = allocated.sum(mix);
    let smallest = allocated.of(STORAGE, 4);
    let uploaded = allocated.sum(&[(UNIFORM, &[48]), (BufferUse::Upload, &[48])]);
    let empty = settled_bytes(&ctx);
    let create = |usage: BufferUse, size, mapped_at_creation| {
        let BufferUse::Created(usage) = usage else {
            panic!("only `wgpu` creates uploads")
        };
        ctx.device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("allocated bytes check"),
            size,
            usage,
            mapped_at_creation,
        })
    };
    let buffers: Vec<_> = mix
        .iter()
        .flat_map(|(usage, sizes)| sizes.iter().map(|size| create(*usage, *size, false)))
        .collect();
    let live = || buffer_bytes(&ctx) - empty;
    println!("adapter {:?}: {expected} bytes", ctx.adapter_info());
    assert_eq!(live(), expected);
    let extra = create(STORAGE, 4, false);
    assert!(smallest >= 4);
    assert_eq!(live(), expected + smallest, "an unexpected buffer");
    drop(extra);
    assert_eq!(live(), expected);

    // The upload of an initialized buffer lives until its submission is complete.
    let initialized = create(UNIFORM, 48, true);
    initialized.unmap();
    assert_eq!(live(), expected + uploaded);
    release_startup_upload(&ctx);
    settled_bytes(&ctx);
    assert_eq!(live(), expected + allocated.of(UNIFORM, 48));
    drop((buffers, initialized));
    assert_eq!(settled_bytes(&ctx), empty);
}

/// The MX150 aligned uniform buffers to 256 bytes and all others to 16. Two cohorts then need 3,552
/// bytes more than with one granularity, which is the excess of 2026-12-28: 62,603,984 sampled bytes
/// against a bound of 62,600,432 (#663).
#[test]
fn test_cohort_plan_control_bytes_depend_on_the_use_of_each_buffer() {
    let transport = |uniform: u64| {
        let allocated = AllocatedBytes::of_rule(move |usage, size| {
            size.next_multiple_of(if usage == UNIFORM { uniform } else { 16 })
        });
        BatchControl::new(&allocated, 2).transport
    };
    assert_eq!(transport(256) - transport(16), 62_603_984 - 62_600_432);
}

#[test]
fn test_cohort_plan_covers_device_memory_of_resident_drivers() {
    let _alone = one_device_at_a_time();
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
    let allocated = AllocatedBytes::of_device(&ctx.device, &ctx.queue);
    let verdict = allocated.sum(&[VERDICT]);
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
        rounding(&allocated, plan, |r| r.owner == ResourceOwner::Shared)
            + control_rounding(&allocated, plan, "preparation_control", &[BRACKET_CONTROL])
    };
    let load_only = loading.gpu.shared_bytes - planned.gpu.shared_bytes;
    let preparing = buffer_bytes(&ctx) - empty;
    // The common heights and their status are created here too. Whether the uploads still exist
    // depends on the progress of the device, so only the upper limit is fixed.
    let load_rounding =
        rounding(&allocated, &loading, |r| {
            r.lifetime == ResourceLifetime::Preparation
                || ["loading_winds", "loading_column_status", "target_heights"].contains(&r.name)
        }) + control_rounding(&allocated, &loading, "preparation_control", LOADING_CONTROL);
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
    let resident_rounding = rounding(&allocated, &planned, |r| {
        r.owner == ResourceOwner::Cohort && r.lifetime == ResourceLifetime::Run
    }) + control_rounding(
        &allocated,
        &planned,
        "ledger_and_step_control",
        RESIDENT_CONTROL,
    );
    let release_rounding = rounding(&allocated, &planned, |r| {
        r.owner == ResourceOwner::Cohort
            && matches!(
                r.lifetime,
                ResourceLifetime::Run | ResourceLifetime::Construction | ResourceLifetime::Release
            )
    }) + control_rounding(
        &allocated,
        &planned,
        "ledger_and_step_control",
        RELEASE_CONTROL,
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
        let qualification_bytes = if cohort == 0 { verdict } else { 0 };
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
    assert_eq!(left, verdict, "only the qualification word stays allocated");
}

/// The plan of one cohort for either mode, with the default margin and an ample budget.
fn plan_of_mode(
    ctx: &GpuContext,
    features: CohortRunFeatures,
    meteorology: MeteorologyResidency,
    particles: u32,
) -> CohortPlan {
    let plan = CohortPlan::new(&CohortPlanRequest {
        logical_particles: u64::from(particles),
        transport_intervals: 2,
        features,
        meteorology,
        device_limits: (&ctx.device.limits()).into(),
        per_buffer_margin: SafetyMargin::DEFAULT_PER_BUFFER,
        gpu_budget: MemoryBudget {
            configured_bytes: 1 << 40,
            reserve: SafetyMargin::Bytes(0),
        },
        host: HostMemory::default(),
    })
    .expect("plan");
    assert_eq!(plan.cohort_count, 1);
    plan
}

/// The plan of a run with turbulence against the live buffers, for two populations (#113 P7).
///
/// The same weather also carries a deterministic driver. The difference of both drivers must be exactly
/// the rows of the turbulence, so no other buffer of this mode is missing or counted twice. No scientific
/// result is checked here.
#[test]
fn test_cohort_plan_covers_device_memory_of_a_run_with_turbulence() {
    use ResourceLifetime::{Construction, Preparation, Release, Run};
    let _alone = one_device_at_a_time();
    let ctx = Arc::new(gpu_context::open().expect("the plan check requires an adapter"));
    println!("adapter: {:?}", ctx.adapter_info());
    release_startup_upload(&ctx);
    let allocated = AllocatedBytes::of_device(&ctx.device, &ctx.queue);
    let loading = Weather::new()
        .residency()
        .with_pbl_surface()
        .with_air_density();
    let resident_only = MeteorologyResidency {
        loading_analyses: 0,
        ..loading
    };
    // The step input has host fields. A bracket with PBL grids makes the driver ignore them (#667).
    let wind = WindField3D::zeros(NX, NY, 4);
    let surface = SurfaceFields::zeros(NX, NY);
    let forcing = ForwardStepForcing::default();
    let verdict = allocated.sum(&[VERDICT]);
    let kept_control = |mode| {
        let turbulence = match mode {
            ForwardTimeLoopMode::Standard => allocated.sum(TURBULENCE_KEPT),
            ForwardTimeLoopMode::DeterministicAdvectionOnly => 0,
        };
        allocated.sum(RESIDENT_CONTROL) + turbulence
    };
    let step_control = |mode| {
        let uniforms = match mode {
            ForwardTimeLoopMode::Standard => TURBULENCE_UNIFORMS,
            ForwardTimeLoopMode::DeterministicAdvectionOnly => &[],
        };
        let release_uniforms = if mode == ForwardTimeLoopMode::Standard {
            TURBULENT_RELEASE_UNIFORM
        } else {
            &[]
        };
        kept_control(mode) - allocated.sum(RESIDENT_CONTROL)
            + allocated.sum(RELEASE_CONTROL)
            + allocated.sum(&[
                (UNIFORM, uniforms),
                (BufferUse::Upload, uniforms),
                (UNIFORM, release_uniforms),
                (BufferUse::Upload, release_uniforms),
            ])
    };

    for particles in [COHORT, 20_000] {
        let empty = settled_bytes(&ctx);
        let epochs = (0..ANALYSES).map(|index| START_SECONDS + index * CADENCE);
        let source = CountedSource {
            context: Arc::clone(&ctx),
            timeline: WeatherTimeline::new(epochs.collect(), CADENCE).expect("timeline"),
            at_read: Arc::default(),
            has_surface_fluxes: true,
        };
        let [start, end] = [FIRST_STEP, STAGGERED_END].map(|text| time(text).unix_seconds());
        let stream = WeatherStream::new(Arc::clone(&ctx), source, start, end);
        let weather = pollster::block_on(stream)
            .expect("weather stream")
            .with_pbl_surface()
            .expect("PBL grids");
        let mut weather = pollster::block_on(weather.with_air_density()).expect("air density");
        let bracket = pollster::block_on(weather.next_bracket())
            .expect("prepared bracket")
            .expect("first bracket");
        let weather_bytes = settled_bytes(&ctx);
        let mut before = weather_bytes;
        let mut slot = CanonicalMeteorologySlot::default();
        let mut resident = Vec::new();
        for (features, qualification) in [
            (CohortRunFeatures::DETERMINISTIC, verdict),
            (CohortRunFeatures::STANDARD, 0),
        ] {
            let mode = features.mode;
            let planned = plan_of_mode(&ctx, features, resident_only, particles);
            if resident.is_empty() {
                assert_covered(
                    "bracket with PBL grids",
                    planned.gpu.shared_bytes,
                    rounding(&allocated, &planned, |r| r.owner == ResourceOwner::Shared)
                        + control_rounding(
                            &allocated,
                            &planned,
                            "preparation_control",
                            &[BRACKET_CONTROL],
                        ),
                    weather_bytes - empty,
                );
            }
            // Before the driver exists: a new size submits work, which would free its uploads.
            let large = |lifetimes: &[ResourceLifetime]| -> u64 {
                let rows = planned.resources.iter().filter(is_large_buffer);
                rows.filter(|r| r.owner == ResourceOwner::Cohort && lifetimes.contains(&r.lifetime))
                    .map(|r| r.buffers * block(&allocated, r))
                    .sum()
            };
            let peak = large(&[Run, Construction, Release]) + step_control(mode);
            let kept = large(&[Run]) + kept_control(mode);
            let mut driver = driver_in(&ctx, mode, particles);
            let prepared = driver
                .prepare_canonical_meteorology(
                    bracket.canonical().expect("canonical bracket"),
                    &mut slot,
                )
                .expect("adopted bracket");
            let owners = Arc::clone(prepared.resources());
            drop(prepared);
            let met = MetTimeBracket {
                canonical: Some(&owners),
                wind_t0: &wind,
                wind_t1: &wind,
                surface_t0: &surface,
                surface_t1: &surface,
                time_t0_seconds: START_SECONDS,
                time_t1_seconds: START_SECONDS + CADENCE,
            };
            let report = pollster::block_on(driver.run_timestep(&met, &forcing)).expect("step");
            assert_eq!(report.released_count, particles as usize);
            let state = |name| format!("{mode:?}, {particles} particles, {name}");
            assert_covered(
                &state("release step"),
                planned.gpu.cohort_peak_bytes,
                peak.saturating_sub(planned.gpu.cohort_peak_bytes),
                buffer_bytes(&ctx) - before - qualification,
            );
            let settled = settled_bytes(&ctx) - before - qualification;
            assert_covered(
                &state("resident"),
                planned.gpu.cohort_resident_bytes,
                kept.saturating_sub(planned.gpu.cohort_resident_bytes),
                settled,
            );
            pollster::block_on(driver.run_timestep(&met, &forcing)).expect("second step");
            let warm = buffer_bytes(&ctx) - before - qualification;
            assert!(warm <= peak, "{mode:?}: {warm} bytes in a warm step");
            assert!(settled_bytes(&ctx) - before - qualification <= settled);
            // The closing step and the verdict of the device over all steps.
            pollster::block_on(driver.run_timestep(&met, &forcing)).expect("closing step");
            pollster::block_on(driver.finalize()).expect("accepted run");
            resident.push((driver, planned, settled));
            before = settled_bytes(&ctx);
        }

        let [(_, deterministic, without), (_, standard, with)] = &resident[..] else {
            panic!("two drivers")
        };
        let rows: Vec<_> = standard
            .resources
            .iter()
            .filter(|r| deterministic.resources.iter().all(|d| d.name != r.name))
            .collect();
        let lanes: u64 = rows
            .iter()
            .filter(|r| r.place == ResourcePlace::DeviceStorage)
            .map(|r| r.buffers * block(&allocated, r))
            .sum();
        println!(
            "TURBULENCE-PLAN-113 {particles} particles: {} bytes more, {lanes} in lanes",
            with - without
        );
        assert_eq!(rows.len(), 7);
        assert_eq!(with - without, lanes + allocated.sum(TURBULENCE_KEPT));

        // The next analysis is prepared while the driver with turbulence exists.
        let (driver, ..) = resident.pop().expect("driver with turbulence");
        drop(resident);
        // The stream loads the next analysis only after its caller has given the bracket back.
        drop(slot);
        drop(bracket);
        let kept = settled_bytes(&ctx) - empty;
        let planned = plan_of_mode(&ctx, CohortRunFeatures::STANDARD, loading, particles);
        let preparing = rounded(&planned, &allocated, 1, &[Run, Preparation])
            + allocated.sum(&[BRACKET_CONTROL, VERDICT])
            + kept_control(ForwardTimeLoopMode::Standard)
            + allocated.sum(&[
                INITIALIZER_PLACEHOLDERS,
                (UNIFORM, LOADING_UNIFORMS),
                (BufferUse::Upload, LOADING_UNIFORMS),
                (UNIFORM, DERIVATION_UNIFORMS),
                (BufferUse::Upload, DERIVATION_UNIFORMS),
            ]);
        let sampled = Arc::new(AtomicU64::new(0));
        let at_submission = Arc::clone(&sampled);
        let observed = observe_submissions(move |ctx| {
            at_submission.fetch_max(buffer_bytes(ctx), Ordering::Relaxed);
        });
        let next = pollster::block_on(weather.next_bracket())
            .expect("prepared bracket")
            .expect("second bracket");
        drop(observed);
        let sampled = sampled.load(Ordering::Relaxed) - empty;
        println!(
            "Standard, {particles} particles, preparation: kept {kept}, sampled {sampled}, plan {}, counted at most {preparing}",
            planned.gpu.batch_peak_bytes
        );
        assert!(sampled > kept, "the preparation was observed");
        assert!(sampled <= preparing);
        drop((driver, next, weather));
        assert_eq!(settled_bytes(&ctx), empty, "the run gives everything back");
    }
}

/// Seconds between two analyses of the staggered run, and the number of its analyses.
const CADENCE: i64 = 4;
const ANALYSES: i64 = 4;
/// The run begins in the first bracket and has 11 transport steps of 1 s and the closing boundary.
const STAGGERED_END: &str = "20240101000012";
/// The release begins in the second bracket and ends in the third one.
const RELEASE: [&str; 2] = ["20240101000005", "20240101000009"];

/// What a declared run can select beside its plan.
#[derive(Clone, Copy, Debug)]
struct RunOptions {
    /// Complete analyses that stay between batches (#572).
    cache: WeatherMemory,
    /// Budget for host data that stay between batches (#662).
    host_cache: Option<u64>,
    /// Host part of the coming analysis during the steps (#573).
    lookahead: bool,
    /// Begin and end of the release. Equal times are one instant.
    release: [&'static str; 2],
}

const PLAIN: RunOptions = RunOptions {
    cache: WeatherMemory::NONE,
    host_cache: None,
    lookahead: false,
    release: RELEASE,
};

/// Analyses from memory. Each read, the start of a preparation, notes the live buffer bytes.
struct CountedSource {
    context: Arc<GpuContext>,
    timeline: WeatherTimeline,
    at_read: Arc<Mutex<Vec<u64>>>,
    /// Whether the analyses have the fluxes of the PBL derivation.
    has_surface_fluxes: bool,
}

impl WeatherSource for CountedSource {
    fn timeline(&self) -> &WeatherTimeline {
        &self.timeline
    }

    fn read(&mut self, index: usize) -> Result<WeatherInput, WeatherReadError> {
        self.at_read
            .lock()
            .expect("notes")
            .push(buffer_bytes(&self.context));
        let epoch = self.timeline.epochs()[index];
        let mut snapshot = snapshot(epoch);
        if self.has_surface_fluxes {
            add_surface_fluxes(&mut snapshot);
        }
        // The stream wants one validity time for all fields, also for the static ones.
        for field in &mut snapshot.fields {
            field.time.valid_time_epoch_seconds = epoch;
        }
        Ok(WeatherInput {
            snapshot,
            interface_motion: resting_motion(),
        })
    }
}

/// Live buffer bytes of one bracket at the boundaries between preparation and transport.
struct BracketTrace {
    /// At the start of each preparation of this bracket; none if a cache served it.
    at_read: Vec<u64>,
    /// After the last step.
    after_steps: u64,
}

/// Run all batches as `m1-scale-run` does, and check at each handoff that no transient is left.
///
/// Neither `next_bracket` nor `run_timestep` gets an additional wait. The explicit wait after it only
/// shows that nothing remained to be freed.
fn run_counted(
    ctx: &Arc<GpuContext>,
    plan: &CohortPlan,
    options: RunOptions,
) -> (CohortRunResult, Vec<Vec<BracketTrace>>, u64) {
    let at_read = Arc::new(Mutex::new(Vec::new()));
    let epochs = (0..ANALYSES).map(|index| START_SECONDS + index * CADENCE);
    let source = CountedSource {
        context: Arc::clone(ctx),
        timeline: WeatherTimeline::new(epochs.collect(), CADENCE).expect("timeline"),
        at_read: Arc::clone(&at_read),
        has_surface_fluxes: false,
    };
    let [start, end] = [FIRST_STEP, STAGGERED_END].map(|text| time(text).unix_seconds());
    let stream = WeatherStream::new(Arc::clone(ctx), source, start, end);
    let mut weather = pollster::block_on(stream).expect("weather stream");
    weather
        .set_cache_budget(options.cache)
        .expect("cache budget");
    if let Some(bytes) = options.host_cache {
        weather = weather.with_host_cache(bytes);
    }
    if options.lookahead {
        weather = weather.with_host_lookahead(u64::MAX);
    }
    let [begin, finish] = options.release.map(time);
    let profile = if begin == finish {
        ReleaseProfile::Instant { at: begin }
    } else {
        ReleaseProfile::UniformWindow {
            start: begin,
            end: finish,
        }
    };
    let particles = u32::try_from(plan.logical_particles).expect("population");
    let setup = CohortRunSetup {
        config: ForwardTimeLoopConfig {
            end_timestamp: STAGGERED_END.into(),
            ..config(&species())
        },
        releases: vec![release(profile, particles)],
        species: vec![species()],
        release_grid: release_grid(),
        mode: ForwardTimeLoopMode::DeterministicAdvectionOnly,
        output: CohortOutput::FinalParticles,
    };
    let fresh = ReleaseAllocationInput::Fresh;
    let mut run = CohortRun::admit(Arc::clone(ctx), setup, fresh, plan.clone()).expect("run");

    let running = AtomicBool::new(true);
    let sampled = Arc::new(AtomicU64::new(0));
    // The memory of recorded work is largest right before its submission, so no peak of it is missed.
    let at_submission = Arc::clone(&sampled);
    let _observed = observe_submissions(move |ctx| {
        at_submission.fetch_max(buffer_bytes(ctx), Ordering::Relaxed);
    });
    let batches = std::thread::scope(|scope| {
        // Between the submissions it can miss a peak, so it only refutes a plan that is too small.
        scope.spawn(|| {
            while running.load(Ordering::Relaxed) {
                sampled.fetch_max(buffer_bytes(ctx), Ordering::Relaxed);
                std::thread::yield_now();
            }
        });
        // Stops the sampler also when an assertion below fails.
        let _stop = StopOnDrop(&running);
        let mut batches = Vec::new();
        while let Some(mut batch) = pollster::block_on(run.next_batch()).expect("batch") {
            let mut trace = Vec::new();
            while let Some(bracket) = pollster::block_on(weather.next_bracket()).expect("bracket") {
                assert_settled(ctx, "prepared bracket");
                let end = bracket.analyses()[1].epoch();
                let last = end == START_SECONDS + (ANALYSES - 1) * CADENCE;
                let canonical = bracket.canonical().expect("canonical bracket");
                let mut slot = CanonicalMeteorologySlot::default();
                let owners = batch
                    .prepare_canonical_meteorology(&canonical, &mut slot)
                    .expect("adopted bracket");
                while batch.has_remaining_steps() && (last || batch.current_time_seconds() < end) {
                    let forcing = ForwardStepForcing::default();
                    pollster::block_on(batch.run_timestep(&owners, &forcing)).expect("step");
                    assert_settled(ctx, "completed step");
                }
                trace.push(BracketTrace {
                    at_read: std::mem::take(&mut at_read.lock().expect("notes")),
                    after_steps: buffer_bytes(ctx),
                });
            }
            pollster::block_on(run.complete(batch)).expect("confirmed batch");
            weather.restart().expect("next pass");
            batches.push(trace);
        }
        batches
    });
    if let Some(state) = weather.host_cache_statistics() {
        // An analysis that the cache of complete ones serves never asks for its host part.
        if options.cache == WeatherMemory::NONE {
            let later = batches.len() as u64 - 1;
            assert_eq!(state.total.hits, later * ANALYSES as u64);
        }
    }
    let result = run.finish().expect("confirmed run");
    (result, batches, sampled.load(Ordering::Relaxed))
}

struct StopOnDrop<'a>(&'a AtomicBool);

impl Drop for StopOnDrop<'_> {
    fn drop(&mut self) {
        self.0.store(false, Ordering::Relaxed);
    }
}

/// The host has already waited for everything, so another wait frees nothing.
fn assert_settled(ctx: &GpuContext, state: &str) {
    let live = buffer_bytes(ctx);
    assert_eq!(live, settled_bytes(ctx), "{state}: a transient is alive");
}

/// Planned bytes, rounded as the device counts them, of these lifetimes for `cohorts` cohorts.
fn rounded(
    plan: &CohortPlan,
    allocated: &AllocatedBytes<'_>,
    cohorts: u64,
    lifetimes: &[ResourceLifetime],
) -> u64 {
    let on_device = plan.resources.iter().filter(is_large_buffer);
    let on_device = on_device.filter(|r| lifetimes.contains(&r.lifetime));
    on_device
        .map(|r| {
            let owners = match r.owner {
                ResourceOwner::Shared => 1,
                ResourceOwner::Cohort => cohorts,
            };
            owners * r.buffers * block(allocated, r)
        })
        .sum()
}

/// The phase plan of #663 for staggered releases, several cohorts and batches, with and without cache.
#[test]
fn test_cohort_plan_preparation_between_steps_matches_the_live_buffers() {
    use ResourceLifetime::{Construction, Preparation, Release, Run};
    const COHORTS: u64 = 4;
    let _alone = one_device_at_a_time();
    let ctx = Arc::new(gpu_context::open().expect("the plan check requires an adapter"));
    release_startup_upload(&ctx);
    let allocated = AllocatedBytes::of_device(&ctx.device, &ctx.queue);
    let empty = settled_bytes(&ctx);
    let unordered = Weather::new().residency();
    let between = unordered.with_preparation_between_steps();
    // Exactly the budget of two cohorts in the smaller phase plan.
    let budget = plan(&ctx, between).gpu.batch_peak_bytes;
    let baseline = plan_within(&ctx, unordered, COHORTS, budget);
    let phased = plan_within(&ctx, between, COHORTS, budget);
    assert_eq!((baseline.batch_count, phased.batch_count), (4, 2));
    assert_eq!(phased.max_resident_cohorts, 2);

    let (expected, ..) = run_counted(&ctx, &baseline, PLAIN);
    let (nx, ny, levels) = (between.nx, between.ny, between.levels);
    let volume = 4 * u64::from(nx) * u64::from(ny) * u64::from(levels);
    let column = 4 * u64::from(nx) * u64::from(ny);
    let analysis = 3 * volume + 2 * column;
    let complete = WeatherMemory {
        host_bytes: 1 << 40,
        gpu_bytes: ANALYSES as u64 * analysis,
    };
    for (cache, lookahead) in [
        (WeatherMemory::NONE, false),
        (complete, false),
        (WeatherMemory::NONE, true),
    ] {
        let cached = cache != WeatherMemory::NONE;
        let meteorology = between
            .with_weather_cache(cache, ANALYSES as u32)
            .expect("cache in the plan");
        // The cache needs memory of its own, so its plan gets the budget for the same partition.
        let bytes = plan(&ctx, meteorology).gpu.batch_peak_bytes;
        let plan = plan_within(&ctx, meteorology, COHORTS, bytes);
        assert_eq!((plan.batch_count, plan.max_resident_cohorts), (2, 2));
        let (result, batches, sampled) = run_counted(
            &ctx,
            &plan,
            RunOptions {
                cache,
                lookahead,
                ..PLAIN
            },
        );
        assert_eq!(settled_bytes(&ctx), empty, "the run gives everything back");

        // The partition and the cache change no logical particle and no ledger boundary.
        assert!(
            bytemuck::cast_slice::<_, u8>(&result.particles)
                == bytemuck::cast_slice::<_, u8>(&expected.particles)
        );
        assert_eq!(
            format!("{:?}", result.ledger),
            format!("{:?}", expected.ledger)
        );
        assert_eq!(
            format!("{:?}", result.balances),
            format!("{:?}", expected.balances)
        );

        let cohorts = plan.max_resident_cohorts;
        let planned = |lifetimes: &[_]| rounded(&plan, &allocated, cohorts, lifetimes);
        let control = BatchControl::new(&allocated, cohorts);
        for (index, trace) in batches.iter().enumerate() {
            let reads: Vec<_> = trace.iter().map(|bracket| bracket.at_read.len()).collect();
            let hits = cached && index > 0;
            // The worker of a lookahead reads during the steps, so its notes mark no preparation.
            if !lookahead {
                assert_eq!(reads, if hits { [0; 3] } else { [2, 1, 1] });
            }
            // The uploads of the constructors do meet the first preparation.
            if !hits {
                let constructed = trace[0].at_read[0] - empty;
                let uploads = planned(&[Construction]);
                assert!(constructed > uploads);
                assert!(constructed <= planned(&[Run, Construction]) + control.constructed);
            }
            // Later ones start with less than what the last step left: the lower analysis is gone.
            for pair in trace.windows(2).filter(|_| !lookahead) {
                for live in &pair[1].at_read {
                    assert!(*live < pair[0].after_steps, "preparation after a step");
                }
            }
            for bracket in trace {
                let live = bracket.after_steps - empty;
                assert!(
                    live <= planned(&[Run]) + control.kept,
                    "{live} between two phases"
                );
            }
            // No release payload exists after the last step of the first and the third bracket. The
            // third one has U, V and their status of the first analysis in addition to its own two.
            // Without them the plan would be too small. A cache holds all analyses after one pass.
            let retained = trace[2].after_steps - trace[0].after_steps;
            let first_winds = allocated.sum(&[(STORAGE_READ, &[volume, volume, column])]);
            if !cached {
                assert_eq!(retained, first_winds, "winds of the first analysis");
            }
            println!(
                "cached {cached}, lookahead {lookahead}, batch {index}: {:?} live after the steps of each bracket",
                trace
                    .iter()
                    .map(|b| b.after_steps - empty)
                    .collect::<Vec<_>>()
            );
        }

        let bound = (planned(&[Run, Construction, Release]) + control.transport)
            .max(planned(&[Run, Construction, Preparation]) + control.preparation);
        println!(
            "cached {cached}, lookahead {lookahead}: sampled {}, phase plan {}, all transients together {}, allocator {:?}",
            sampled - empty,
            plan.gpu.batch_peak_bytes,
            planned(&[Run, Construction, Preparation, Release]),
            ctx.device
                .generate_allocator_report()
                .map(|r| (r.total_allocated_bytes, r.total_reserved_bytes)),
        );
        assert!(sampled - empty <= bound);
    }
}

/// The same exclusion for every release time and cache of a declared run: at the first step, in the
/// second and in the last bracket, and over several brackets with the host cache of #662 (#663).
///
/// `run_counted` checks after each `next_bracket` and `run_timestep` that no transient is alive.
#[test]
fn test_cohort_plan_preparation_between_steps_holds_for_release_times_and_caches() {
    use ResourceLifetime::{Construction, Preparation, Release, Run};
    const COHORTS: u64 = 4;
    const SECOND_BRACKET: &str = "20240101000006";
    const LATER: &str = "20240101000010";
    let _alone = one_device_at_a_time();
    let ctx = Arc::new(gpu_context::open().expect("the plan check requires an adapter"));
    release_startup_upload(&ctx);
    let allocated = AllocatedBytes::of_device(&ctx.device, &ctx.queue);
    let empty = settled_bytes(&ctx);
    let unordered = Weather::new().residency();
    let between = unordered.with_preparation_between_steps();
    let budget = plan(&ctx, between).gpu.batch_peak_bytes;
    let conservative = plan_within(&ctx, unordered, COHORTS, budget);
    let columns = 4 * u64::from(between.nx) * u64::from(between.ny);
    let analysis = columns * (3 * u64::from(between.levels) + 2);
    let entries = |count: u64| WeatherMemory {
        host_bytes: 1 << 40,
        gpu_bytes: count * analysis,
    };
    let host_cache = Some(1 << 40);
    let on_host = RunOptions {
        host_cache,
        ..PLAIN
    };
    let ahead = RunOptions {
        lookahead: true,
        ..PLAIN
    };
    let on_host_ahead = RunOptions {
        lookahead: true,
        ..on_host
    };
    // Two of four analyses stay on the device, the host cache serves the others.
    let all = RunOptions {
        cache: entries(2),
        ..on_host_ahead
    };
    let complete = RunOptions {
        cache: entries(ANALYSES as u64),
        ..PLAIN
    };
    // The staggered release without the host cache is the test above.
    for (release, cases) in [
        (RELEASE, vec![on_host, on_host_ahead, all]),
        ([SECOND_BRACKET; 2], vec![PLAIN, all]),
        (
            [FIRST_STEP; 2],
            vec![PLAIN, ahead, complete, on_host, on_host_ahead, all],
        ),
        (
            [LATER; 2],
            vec![PLAIN, ahead, complete, on_host, on_host_ahead, all],
        ),
    ] {
        let reference = RunOptions { release, ..PLAIN };
        let (expected, ..) = run_counted(&ctx, &conservative, reference);
        for case in cases {
            let case = RunOptions { release, ..case };
            let meteorology = between
                .with_weather_cache(case.cache, ANALYSES as u32)
                .expect("cache in the plan");
            let bytes = plan(&ctx, meteorology).gpu.batch_peak_bytes;
            let plan = plan_within(&ctx, meteorology, COHORTS, bytes);
            assert_eq!((plan.batch_count, plan.max_resident_cohorts), (2, 2));
            let (result, batches, sampled) = run_counted(&ctx, &plan, case);
            assert_eq!(settled_bytes(&ctx), empty, "{case:?}");
            assert!(
                bytemuck::cast_slice::<_, u8>(&result.particles)
                    == bytemuck::cast_slice::<_, u8>(&expected.particles),
                "{case:?}"
            );
            let audit = |run: &CohortRunResult| format!("{:?} {:?}", run.ledger, run.balances);
            assert_eq!(audit(&result), audit(&expected), "{case:?}");

            let cohorts = plan.max_resident_cohorts;
            let planned = |lifetimes: &[_]| rounded(&plan, &allocated, cohorts, lifetimes);
            let control = BatchControl::new(&allocated, cohorts);
            for bracket in batches.iter().flatten() {
                let live = bracket.after_steps - empty;
                assert!(live <= planned(&[Run]) + control.kept, "{case:?}: {live}");
            }
            let transport = planned(&[Run, Construction, Release]) + control.transport;
            let preparation = planned(&[Run, Construction, Preparation]) + control.preparation;
            println!(
                "{case:?}: sampled {}, phase plan {}, counted at most \
                 {transport} in the transport and {preparation} in the preparation",
                sampled - empty,
                plan.gpu.batch_peak_bytes
            );
            assert!(sampled - empty <= transport.max(preparation), "{case:?}");
        }
    }
}

/// Counterexample: a driver by itself returns with its release step in flight, so a preparation
/// that follows does meet the release. Only the unordered plan covers it.
#[test]
fn test_cohort_plan_release_of_a_single_driver_meets_the_next_preparation() {
    let _alone = one_device_at_a_time();
    let ctx = Arc::new(gpu_context::open().expect("the plan check requires an adapter"));
    release_startup_upload(&ctx);
    let weather = Weather::new();
    let (bracket, winds) = weather.prepare(&ctx);
    for w in &winds {
        pollster::block_on(w.release_native_uploads(&ctx)).expect("complete preparation");
    }
    let mut driver = driver(&ctx);
    let mut slot = CanonicalMeteorologySlot::default();
    let prepared = driver
        .prepare_canonical_meteorology(bracket, &mut slot)
        .expect("canonical meteorology");
    let owners = Arc::clone(prepared.resources());
    let step = ForwardStepMeteorology::CanonicalOnly(&owners);
    pollster::block_on(driver.run_timestep(step, &ForwardStepForcing::default())).expect("step");
    let view = weather.runtimes[1].runtime_view().expect("runtime view");
    let source = SharedHeightSource::upload(&ctx, &weather.snapshots[1], view).expect("source");
    let together = buffer_bytes(&ctx);
    let planned = plan(&ctx, weather.residency());
    let bytes = |names: &[&str]| -> u64 {
        let resources = planned.resources.iter();
        let selected = resources.filter(|r| names.contains(&r.name));
        selected.map(|r| r.bytes_per_buffer).sum()
    };
    let release = bytes(&[
        "release_sampling",
        "release_templates_upload",
        "release_sampling_upload",
    ]);
    let upload = bytes(&["native_uv_upload", "native_uv_staging"]);
    drop(source);
    let without_transients = settled_bytes(&ctx);
    assert!(together >= without_transients + release + upload);
}
