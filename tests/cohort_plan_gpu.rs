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
/// Requested sizes of the small buffers, which the plan covers with two allowances only. A device
/// counts each one rounded up to its granularity: 4 bytes on Lavapipe, a page of 64 KiB on DX12.
///
/// `DeviceInventory` of `forward/ledger.rs`: four status words, seven exact stocks and six masses for
/// each of four species. An exact stock has 13 digits of one word.
const LEDGER_STATE: u64 = 16 + 4 * (7 * 13 + 6) * 4;
/// The ledger, the stand-in for an absent release (one particle) and the uniform of the one combining
/// level that this capacity needs.
const RESIDENT_CONTROL: &[u64] = &[LEDGER_STATE, 96, COMBINE_UNIFORM];
const COMBINE_UNIFORM: u64 = 16;
/// `create_buffer_init` fills a new buffer through an upload of equal size. The one of the combining
/// uniform waits for the first submission, as `particles_upload` does.
const CONSTRUCTOR_UPLOADS: &[u64] = &[COMBINE_UNIFORM];
/// Uniforms of a release step, each with its upload: sampling domain and placement (`release.rs`), 20
/// words of the predictor (`advection_resident.rs`), ledger audit with 12 words and one stock, particle
/// queries and two samples (`shared_wind.rs`).
const STEP_UNIFORMS: &[u64] = &[32, 16, 80, 48 + 4 * 13 * 4, 16, 48, 48];
/// Uniforms of the scan of both analyses. Only the first step of a bracket has them, in one cohort.
const QUALIFICATION_UNIFORMS: &[u64] = &[16, 16];
/// The status of the shared heights, which the bracket keeps.
const BRACKET_CONTROL: &[u64] = &[8];
/// The verdict of the scan, which an adopted bracket keeps.
const VERDICT: &[u64] = &[4];
/// Placeholders of the height initializer (`shared_height.rs`), until the preparation is complete.
const INITIALIZER_PLACEHOLDERS: &[u64] = &[4, 4, 4];
/// Uniforms, each with its upload, of the initializer and of U/V and W for two analyses at once. A
/// weather stream loads one at a time and needs less.
const LOADING_UNIFORMS: &[u64] = &[16, 16, 48, 16, 48];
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
    let at = time(FIRST_STEP);
    pollster::block_on(ForwardTimeLoopDriver::new_on_context(
        Arc::clone(ctx),
        config(&species()),
        &[release(ReleaseProfile::Instant { at }, COHORT)],
        &[species()],
        release_grid(),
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

/// Counted bytes of separately allocated small buffers.
fn small(granularity: u64, groups: &[&[u64]]) -> u64 {
    let sizes = groups.iter().copied().flatten();
    sizes.map(|size| size.next_multiple_of(granularity)).sum()
}

/// Small buffers of a release step of a driver, with those that it keeps.
const RELEASE_CONTROL: &[&[u64]] = &[
    RESIDENT_CONTROL,
    CONSTRUCTOR_UPLOADS,
    STEP_UNIFORMS,
    STEP_UNIFORMS,
    QUALIFICATION_UNIFORMS,
    QUALIFICATION_UNIFORMS,
];

/// Small buffers of a preparation, with the one that the bracket keeps.
const LOADING_CONTROL: &[&[u64]] = &[
    BRACKET_CONTROL,
    INITIALIZER_PLACEHOLDERS,
    LOADING_UNIFORMS,
    LOADING_UNIFORMS,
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
    fn new(granularity: u64, cohorts: u64) -> Self {
        let small = |groups: &[&[u64]]| small(granularity, groups);
        let kept = small(&[BRACKET_CONTROL, VERDICT]) + cohorts * small(&[RESIDENT_CONTROL]);
        let constructed = kept + cohorts * small(&[CONSTRUCTOR_UPLOADS]);
        Self {
            kept,
            constructed,
            preparation: constructed
                + small(&[INITIALIZER_PLACEHOLDERS, LOADING_UNIFORMS, LOADING_UNIFORMS]),
            // The first ledger readback is recorded while all uploads of the step still wait for the
            // device. It then frees them, so the cohorts never have two of these copies together.
            transport: constructed
                + cohorts * small(&[STEP_UNIFORMS, STEP_UNIFORMS])
                + small(&[
                    QUALIFICATION_UNIFORMS,
                    QUALIFICATION_UNIFORMS,
                    &[LEDGER_STATE],
                ]),
        }
    }
}

/// Bytes by which the counted small buffers exceed their allowance in the plan.
fn control_rounding(granularity: u64, plan: &CohortPlan, name: &str, groups: &[&[u64]]) -> u64 {
    let control = plan
        .resources
        .iter()
        .find(|resource| resource.name == name)
        .expect("control estimate");
    let requested = small(1, groups);
    assert!(requested <= control.bytes_per_buffer, "{name}: {requested}");
    small(granularity, groups).saturating_sub(control.bytes_per_buffer)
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
            + control_rounding(granularity, plan, "preparation_control", &[BRACKET_CONTROL])
    };
    let load_only = loading.gpu.shared_bytes - planned.gpu.shared_bytes;
    let preparing = buffer_bytes(&ctx) - empty;
    // The common heights and their status are created here too. Whether the uploads still exist
    // depends on the progress of the device, so only the upper limit is fixed.
    let load_rounding = rounding(granularity, &loading, |r| {
        r.lifetime == ResourceLifetime::Preparation
            || ["loading_winds", "loading_column_status", "target_heights"].contains(&r.name)
    }) + control_rounding(
        granularity,
        &loading,
        "preparation_control",
        LOADING_CONTROL,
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
        granularity,
        &planned,
        "ledger_and_step_control",
        &[RESIDENT_CONTROL],
    );
    let release_rounding = rounding(granularity, &planned, |r| {
        r.owner == ResourceOwner::Cohort
            && matches!(
                r.lifetime,
                ResourceLifetime::Run | ResourceLifetime::Construction | ResourceLifetime::Release
            )
    }) + control_rounding(
        granularity,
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
    let sampled = AtomicU64::new(0);
    let batches = std::thread::scope(|scope| {
        // It can miss a peak, so it only refutes a plan that is too small.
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
    (result, batches, sampled.into_inner())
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
    granularity: u64,
    cohorts: u64,
    lifetimes: &[ResourceLifetime],
) -> u64 {
    let on_device = plan.resources.iter().filter(|r| {
        lifetimes.contains(&r.lifetime)
            && matches!(
                r.place,
                ResourcePlace::DeviceStorage | ResourcePlace::Staging
            )
    });
    on_device
        .map(|r| {
            let owners = match r.owner {
                ResourceOwner::Shared => 1,
                ResourceOwner::Cohort => cohorts,
            };
            owners * r.buffers * r.bytes_per_buffer.next_multiple_of(granularity)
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
    let granularity = allocation_granularity(&ctx);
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
        let planned = |lifetimes: &[_]| rounded(&plan, granularity, cohorts, lifetimes);
        let control = BatchControl::new(granularity, cohorts);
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
            let first_winds =
                2 * volume.next_multiple_of(granularity) + column.next_multiple_of(granularity);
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

/// The same exclusion for every release time and cache of a declared run: at the first step, in a
/// later bracket, and over several brackets with the host cache of #662 (#663).
///
/// `run_counted` checks after each `next_bracket` and `run_timestep` that no transient is alive.
#[test]
fn test_cohort_plan_preparation_between_steps_holds_for_release_times_and_caches() {
    use ResourceLifetime::{Construction, Preparation, Release, Run};
    const COHORTS: u64 = 4;
    const LATER: &str = "20240101000010";
    let _alone = one_device_at_a_time();
    let ctx = Arc::new(gpu_context::open().expect("the plan check requires an adapter"));
    release_startup_upload(&ctx);
    let granularity = allocation_granularity(&ctx);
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
            let planned = |lifetimes: &[_]| rounded(&plan, granularity, cohorts, lifetimes);
            let control = BatchControl::new(granularity, cohorts);
            for bracket in batches.iter().flatten() {
                let live = bracket.after_steps - empty;
                assert!(live <= planned(&[Run]) + control.kept, "{case:?}: {live}");
            }
            let transport = planned(&[Run, Construction, Release]) + control.transport;
            let preparation = planned(&[Run, Construction, Preparation]) + control.preparation;
            println!(
                "{case:?}: sampled {}, phase plan {}, counted per {granularity} bytes at most \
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
