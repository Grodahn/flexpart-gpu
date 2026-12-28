//! One population gives the same run in every partition into cohorts (#577). Required adapter.
//!
//! The reference is the ordinary driver with one slot for each particle. Artificial buffer limits
//! force the cohorts and an artificial device budget forces the batches.
use super::wind_qualification_tests::{compaction, sources};
use super::*;
use crate::config::ReleaseConfig;
use crate::gpu::error_scopes::TEST_DEVICE_ERROR;
use crate::particles::Particle;
use crate::release::{AllocationPolicy, ReleaseAllocation, ReleaseAllocationReceipt, ReleaseSpec};
use crate::release_injection::ReleaseAllocationInput;
use crate::simulation::cohort_plan::{
    CohortPlan, CohortPlanRequest, CohortRunFeatures, HostMemory, MemoryBudget,
    MeteorologyResidency, SafetyMargin,
};
use crate::simulation::cohorts::{
    CohortBatch, CohortOutput, CohortRun, CohortRunResult, CohortRunSetup, TEST_COHORT_FAULT,
};
use crate::simulation::timeloop::{LedgerFault, MASS_WORD};
use crate::simulation::weather::{
    WeatherCacheCounts, WeatherError, WeatherInput, WeatherMemory, WeatherReadError, WeatherSource,
    WeatherStream, WeatherTimeline,
};
use crate::simulation::{ForwardTimeLoopMode, TimeLoopError};
use pollster::block_on;
use std::ops::Range;

/// More than one workgroup, while its cohorts need less than one.
const PARTICLES: u64 = 110;
/// Interval of the three analyses [s]. The run has six steps of 1 s and the closing boundary.
const CADENCE: i64 = 3;
const BOUNDARIES: usize = 7;
const PARTICLE_BYTES: u64 = 96;

const POINT: &str = "START=20240101000000,END=20240101000000,LON_MIN=6.7,LON_MAX=6.7,\
                     LAT_MIN=50.2,LAT_MAX=50.2,Z1=100,Z2=100";
const BOX: &str = "START=20240101000000,END=20240101000000,LON_MIN=7.6,LON_MAX=7.749,\
                   LAT_MIN=50.2,LAT_MAX=50.3,Z1=50,Z2=150";
const TIMED_BOX: &str = "START=20240101000000,END=20240101000005,LON_MIN=7.6,LON_MAX=7.749,\
                         LAT_MIN=50.2,LAT_MAX=50.3,Z1=50,Z2=150";

/// The timeline, and the position of an analysis that cannot be read.
struct Memory(WeatherTimeline, Option<usize>);

impl WeatherSource for Memory {
    fn timeline(&self) -> &WeatherTimeline {
        &self.0
    }

    fn read(&mut self, index: usize) -> Result<WeatherInput, WeatherReadError> {
        if self.1 == Some(index) {
            return Err("damaged file".into());
        }
        let epoch = self.0.epochs()[index];
        let mut snapshot = analytic_snapshot(epoch, true);
        // The stream wants one validity time for all fields, also for the static ones.
        for field in &mut snapshot.fields {
            field.time.valid_time_epoch_seconds = epoch;
        }
        let interface_motion = native_motion(&snapshot, "#577 synthetic geometry");
        Ok(WeatherInput {
            snapshot,
            interface_motion,
        })
    }
}

fn weather(ctx: &Arc<GpuContext>) -> WeatherStream<Memory> {
    damaged_weather(ctx, None)
}

fn damaged_weather(ctx: &Arc<GpuContext>, damaged: Option<usize>) -> WeatherStream<Memory> {
    let epochs = [0, 1, 2].map(|index| START_SECONDS + index * CADENCE);
    let timeline = WeatherTimeline::new(epochs.to_vec(), CADENCE).unwrap();
    let source = Memory(timeline, damaged);
    let end = START_SECONDS + 2 * CADENCE;
    block_on(WeatherStream::new(
        Arc::clone(ctx),
        source,
        START_SECONDS,
        end,
    ))
    .unwrap()
}

fn changed(release: &ReleaseSpec, field: &str, value: serde_json::Value) -> ReleaseSpec {
    let mut document = serde_json::to_value(release).unwrap();
    document["release"][field] = value;
    serde_json::from_value(document).unwrap()
}

fn setup(release: &str, seed: Option<u64>) -> CohortRunSetup {
    let (config, _) = sources();
    let species = config.transport_settling.as_ref().unwrap().species.clone();
    // A mass per particle that binary32 rounds.
    let line = format!("ID=s577,{release},VERTICAL_REF=agl,PARTICLES={PARTICLES},MASS_SPECIES='1'");
    let parsed = ReleaseConfig::parse_many(&line, std::path::Path::new("s577/RELEASES")).unwrap();
    let mut releases: Vec<ReleaseSpec> =
        ReleaseConfig::normalize_forward_mass(&parsed, &species).unwrap();
    releases[0] = changed(&releases[0], "sampling_seed", seed.into());
    CohortRunSetup {
        config,
        releases,
        species,
        release_grid: GridDomain {
            xlon0: 6.0,
            ylat0: 50.0,
            dx: 0.25,
            dy: 0.25,
            nx: 8,
            ny: 4,
        },
        mode: ForwardTimeLoopMode::DeterministicAdvectionOnly,
        output: CohortOutput::FinalParticles,
    }
}

/// Plan cohorts of `capacity` particles, of which `resident` full ones fit into the budget.
fn plan(ctx: &GpuContext, capacity: u64, resident: u64) -> CohortPlan {
    let limits = ctx.device.limits();
    let largest = limits
        .max_buffer_size
        .min(2_000_000_000)
        .min(limits.max_storage_buffer_binding_size);
    let request = |bytes| CohortPlanRequest {
        logical_particles: PARTICLES,
        transport_intervals: BOUNDARIES as u64 - 1,
        features: CohortRunFeatures::DETERMINISTIC,
        meteorology: MeteorologyResidency::shared_bracket(8, 4, 5),
        device_limits: (&limits).into(),
        per_buffer_margin: SafetyMargin::Bytes(largest - capacity * PARTICLE_BYTES),
        gpu_budget: MemoryBudget {
            configured_bytes: bytes,
            reserve: SafetyMargin::Bytes(0),
        },
        host: HostMemory::default(),
    };
    let generous = CohortPlan::new(&request(1 << 40)).unwrap();
    assert_eq!(generous.cohort_capacity, capacity.min(PARTICLES));
    let gpu = generous.gpu;
    let budget = gpu.shared_bytes + resident * gpu.cohort_peak_bytes;
    CohortPlan::new(&request(budget)).unwrap()
}

fn admit(ctx: &Arc<GpuContext>, setup: &CohortRunSetup, plan: CohortPlan) -> CohortRun {
    let fresh = ReleaseAllocationInput::Fresh;
    CohortRun::admit(Arc::clone(ctx), setup.clone(), fresh, plan).unwrap()
}

/// Bring one batch to the end of its horizon.
fn drive(
    batch: &mut CohortBatch,
    weather: &mut WeatherStream<Memory>,
    mut before_step: impl FnMut(usize),
) -> Result<(), TimeLoopError> {
    let forcing = ForwardStepForcing::default();
    let mut step = 0;
    while let Some(bracket) = block_on(weather.next_bracket()).unwrap() {
        let end = bracket.analyses()[1].epoch();
        let canonical = bracket.canonical()?;
        let mut slot = CanonicalMeteorologySlot::default();
        let owners = batch.prepare_canonical_meteorology(&canonical, &mut slot)?;
        let last = end == START_SECONDS + 2 * CADENCE;
        while batch.has_remaining_steps() && (last || batch.current_time_seconds() < end) {
            before_step(step);
            block_on(batch.run_timestep(&owners, &forcing))?;
            step += 1;
        }
    }
    Ok(())
}

fn run_cohorts(ctx: &Arc<GpuContext>, run: CohortRun) -> (CohortRunResult, usize) {
    let (result, passes) = run_cached_cohorts(ctx, run, WeatherMemory::NONE);
    let prepared: u64 = passes.iter().map(|pass| pass.prepared).sum();
    (result, usize::try_from(prepared).unwrap())
}

/// The run with a budget for prepared analyses, and what the weather stream did for each batch.
fn run_cached_cohorts(
    ctx: &Arc<GpuContext>,
    run: CohortRun,
    budget: WeatherMemory,
) -> (CohortRunResult, Vec<WeatherCacheCounts>) {
    let mut weather = weather(ctx);
    weather.set_cache_budget(budget).unwrap();
    run_all_batches(run, &mut weather)
}

fn run_all_batches(
    mut run: CohortRun,
    weather: &mut WeatherStream<Memory>,
) -> (CohortRunResult, Vec<WeatherCacheCounts>) {
    let mut passes = Vec::new();
    while let Some(mut batch) = block_on(run.next_batch()).unwrap() {
        drive(&mut batch, weather, |_| {}).unwrap();
        weather.require_complete().unwrap();
        passes.push(weather.cache_statistics().pass);
        block_on(run.complete(batch)).unwrap();
        weather.restart().unwrap();
    }
    let prepared: u64 = passes.iter().map(|pass| pass.prepared).sum();
    assert_eq!(weather.records().len() as u64, prepared);
    (run.finish().unwrap(), passes)
}

/// Final particles by logical index and the ledger steps of the ordinary driver.
fn reference(ctx: &Arc<GpuContext>, setup: &CohortRunSetup) -> (Vec<Particle>, Vec<String>) {
    let mut driver = block_on(ForwardTimeLoopDriver::new_on_context(
        Arc::clone(ctx),
        setup.config.clone(),
        &setup.releases,
        &setup.species,
        setup.release_grid.clone(),
        PARTICLES as usize,
        setup.mode,
    ))
    .unwrap();
    let mut weather = weather(ctx);
    let mut steps = Vec::new();
    while let Some(bracket) = block_on(weather.next_bracket()).unwrap() {
        let end = bracket.analyses()[1].epoch();
        let mut slot = CanonicalMeteorologySlot::default();
        let prepared = driver
            .prepare_canonical_meteorology(bracket.canonical().unwrap(), &mut slot)
            .unwrap();
        let owners = Arc::clone(prepared.resources());
        drop(prepared);
        let last = end == START_SECONDS + 2 * CADENCE;
        while driver.has_remaining_steps() && (last || driver.current_time_seconds() < end) {
            block_on(driver.run_timestep(owners.as_ref(), &ForwardStepForcing::default())).unwrap();
            let step = block_on(driver.download_mass_ledger_step()).unwrap();
            steps.push(format!("{step:?}"));
        }
    }
    block_on(driver.finalize()).unwrap();
    block_on(driver.sync_particle_store()).unwrap();
    let mut particles = driver.particle_store().as_slice().to_vec();
    particles.sort_unstable_by_key(Particle::logical_identity);
    (particles, steps)
}

fn context() -> Arc<GpuContext> {
    Arc::new(block_on(GpuContext::new()).expect("required WGSL adapter"))
}

/// The other operating modes of the driver are not planned, so the scheduler refuses them.
fn unsupported_process() -> bool {
    compaction() || std::env::var("FLEXPART_GPU_VALIDATION").as_deref() == Ok("1")
}

#[test]
fn test_cohort_run_equals_the_ordinary_driver_in_every_partition() {
    if unsupported_process() {
        return;
    }
    let ctx = context();
    for (name, release, seed, exits) in [
        ("point", POINT, None, false),
        ("box", BOX, None, true),
        ("timed box", TIMED_BOX, None, true),
        ("seeded timed box", TIMED_BOX, Some(77), false),
    ] {
        let setup = setup(release, seed);
        let (particles, steps) = reference(&ctx, &setup);
        assert_eq!(steps.len(), BOUNDARIES);
        let gone = particles.iter().filter(|p| !p.is_active()).count();
        println!("COHORT-RUN-577: {name}, {gone} of {PARTICLES} particles left the domain");
        assert!(
            !exits || (gone > 0 && gone < PARTICLES as usize),
            "{name}: {gone}"
        );
        // Capacity, resident full cohorts, and the expected cohorts of each batch. The timed box
        // releases in several steps and loses particles, so it runs in every partition. In the
        // regular scope each other source runs in one or two different ones.
        let partitions: &[u64] = match name {
            _ if exhaustive_tests() => &[PARTICLES, 40, 30, 37],
            "timed box" => &[PARTICLES, 40, 30, 37],
            "point" => &[40],
            "box" => &[30],
            _ => &[37],
        };
        for (capacity, resident, batches) in [
            (PARTICLES, 1, vec![1]),
            (40, 3, vec![3]),
            (40, 1, vec![1, 1, 1]),
            (30, 2, vec![2, 2]),
            (37, 2, vec![2, 1]),
        ] {
            if !partitions.contains(&capacity) {
                continue;
            }
            let plan = plan(&ctx, capacity, resident);
            let label = format!("{name}, capacity {capacity}, resident {resident}");
            let (result, preparations) = run_cohorts(&ctx, admit(&ctx, &setup, plan));
            assert!(
                bytemuck::cast_slice::<_, u8>(&result.particles)
                    == bytemuck::cast_slice::<_, u8>(&particles),
                "{label}: particles"
            );
            let merged: Vec<_> = result
                .ledger
                .steps
                .iter()
                .map(|s| format!("{s:?}"))
                .collect();
            assert_eq!(merged, steps, "{label}: ledger");
            let counts: Vec<_> = result.batches.iter().map(|b| b.cohorts.len()).collect();
            assert_eq!(counts, batches, "{label}");
            let covered: Vec<Range<u64>> = result
                .batches
                .iter()
                .flat_map(|b| b.cohorts.clone())
                .collect();
            assert_eq!(covered[0].start, 0);
            assert_eq!(covered.last().unwrap().end, PARTICLES);
            assert!(covered.windows(2).all(|pair| pair[0].end == pair[1].start));
            // Three analyses and two brackets per batch, whatever its number of cohorts is.
            assert_eq!(preparations, 3 * batches.len(), "{label}");
            assert!(result
                .batches
                .iter()
                .all(|batch| batch.adopted_brackets == 2));
        }
    }
}

/// A cache changes the number of preparations and nothing else, for every release and partition
/// (#572). The uncached run is compared with the ordinary driver above.
#[test]
fn test_cohort_run_with_weather_cache_equals_the_uncached_run() {
    if unsupported_process() {
        return;
    }
    let ctx = context();
    let one = {
        let bracket = block_on(weather(&ctx).next_bracket()).unwrap().unwrap();
        bracket.analyses()[0].memory()
    };
    let room_for = |analyses: u64| WeatherMemory {
        host_bytes: analyses * one.host_bytes,
        gpu_bytes: analyses * one.gpu_bytes,
    };
    for (release, seed, capacity, resident, batches) in [
        (BOX, None, 40, 1, 3),
        (TIMED_BOX, Some(77), 37, 2, 2),
        (POINT, None, 30, 2, 2),
    ] {
        let setup = setup(release, seed);
        let run = || admit(&ctx, &setup, plan(&ctx, capacity, resident));
        let (expected, _) = run_cached_cohorts(&ctx, run(), WeatherMemory::NONE);
        for entries in 1..=3 {
            let label = format!("capacity {capacity}, {entries} entries");
            let (result, passes) = run_cached_cohorts(&ctx, run(), room_for(entries));
            assert!(
                bytemuck::cast_slice::<_, u8>(&result.particles)
                    == bytemuck::cast_slice::<_, u8>(&expected.particles),
                "{label}: particles"
            );
            let [found, uncached] =
                [&result, &expected].map(|run| format!("{:?} {:?}", run.ledger, run.balances));
            assert_eq!(found, uncached, "{label}: ledger and balances");
            let hits: Vec<_> = passes.iter().map(|p| (p.hits, p.prepared)).collect();
            let mut served = vec![(entries, 3 - entries); batches];
            served[0] = (0, 3);
            assert_eq!(hits, served, "{label}");
            // An adoption is no preparation: it happens in every batch.
            let mut adopted = result.batches.iter().map(|batch| batch.adopted_brackets);
            assert!(adopted.all(|brackets| brackets == 2), "{label}");
        }
    }
}

/// Reading the coming analysis during the transport changes neither particles nor ledgers nor the
/// order of the analyses, for every release and partition and with a cache (#573). The synchronous
/// run is compared with the ordinary driver above.
#[test]
fn test_cohort_run_with_weather_lookahead_equals_the_synchronous_run() {
    if unsupported_process() {
        return;
    }
    let ctx = context();
    let one = {
        let bracket = block_on(weather(&ctx).next_bracket()).unwrap().unwrap();
        bracket.analyses()[0].memory()
    };
    for (release, seed, capacity, resident, batches) in [
        (BOX, None, 40, 1, 3),
        (TIMED_BOX, Some(77), 37, 2, 2),
        (POINT, None, PARTICLES, 1, 1),
    ] {
        let setup = setup(release, seed);
        let run = || admit(&ctx, &setup, plan(&ctx, capacity, resident));
        let order = |weather: &WeatherStream<Memory>| -> Vec<_> {
            let records = weather.records().iter();
            records
                .map(|r| (r.epoch_s, r.snapshot_sha256.clone()))
                .collect()
        };
        // The cache of the second run serves the first analysis of every later batch.
        for cache in [WeatherMemory::NONE, one] {
            let label = format!("capacity {capacity}, cache {cache:?}");
            let mut synchronous = weather(&ctx);
            synchronous.set_cache_budget(cache).unwrap();
            let (expected, expected_passes) = run_all_batches(run(), &mut synchronous);
            let mut ahead = weather(&ctx).with_host_lookahead(one.host_bytes);
            ahead.set_cache_budget(cache).unwrap();
            let (result, passes) = run_all_batches(run(), &mut ahead);
            assert!(
                bytemuck::cast_slice::<_, u8>(&result.particles)
                    == bytemuck::cast_slice::<_, u8>(&expected.particles),
                "{label}: particles"
            );
            let [found, reference] =
                [&result, &expected].map(|run| format!("{:?} {:?}", run.ledger, run.balances));
            assert_eq!(found, reference, "{label}: ledger and balances");
            assert_eq!(order(&ahead), order(&synchronous), "{label}: order");
            assert_eq!(passes, expected_passes, "{label}");
            // Each batch has three analyses, of which the last one is read during the transport.
            let state = ahead.lookahead_statistics().unwrap();
            assert_eq!((state.started, state.taken), (batches, batches), "{label}");
            assert_eq!((state.cancelled, state.over_budget), (0, 0), "{label}");
            assert_eq!(state.peak_host_bytes, one.host_bytes, "{label}");
        }
    }
}

/// Host data that stay in memory between the batches change neither particles nor ledgers, alone and
/// together with a lookahead, for every release, partition and budget (#662).
#[test]
fn test_cohort_run_with_weather_host_cache_equals_the_uncached_run() {
    if unsupported_process() {
        return;
    }
    let ctx = context();
    let one = {
        let bracket = block_on(weather(&ctx).next_bracket()).unwrap().unwrap();
        bracket.analyses()[0].memory().host_bytes
    };
    for (release, seed, capacity, resident, batches) in [
        (BOX, None, 40, 1, 3),
        (TIMED_BOX, Some(77), 37, 2, 2),
        (POINT, None, PARTICLES, 1, 1),
    ] {
        let setup = setup(release, seed);
        let run = || admit(&ctx, &setup, plan(&ctx, capacity, resident));
        let mut uncached = weather(&ctx);
        let (expected, expected_passes) = run_all_batches(run(), &mut uncached);
        for entries in 0..=3 {
            for ahead in [false, true] {
                let label = format!("capacity {capacity}, {entries} entries, lookahead {ahead}");
                let mut cached = weather(&ctx).with_host_cache(entries * one);
                if ahead {
                    cached = cached.with_host_lookahead(one);
                }
                let (result, passes) = run_all_batches(run(), &mut cached);
                assert!(
                    bytemuck::cast_slice::<_, u8>(&result.particles)
                        == bytemuck::cast_slice::<_, u8>(&expected.particles),
                    "{label}: particles"
                );
                let [found, reference] =
                    [&result, &expected].map(|run| format!("{:?} {:?}", run.ledger, run.balances));
                assert_eq!(found, reference, "{label}: ledger and balances");
                // Every batch prepares its three analyses on the device.
                assert_eq!(passes, expected_passes, "{label}");
                let state = cached.host_cache_statistics().unwrap();
                assert_eq!(state.total.hits, (batches - 1) * entries, "{label}");
                assert_eq!(
                    state.total.misses,
                    3 * batches - state.total.hits,
                    "{label}"
                );
                assert_eq!(state.peak_bytes, entries * one, "{label}");
                if ahead {
                    let state = cached.lookahead_statistics().unwrap();
                    let started = if entries == 3 { 1 } else { batches };
                    assert_eq!((state.started, state.taken), (started, started), "{label}");
                }
            }
        }
    }
}

/// A coming analysis that cannot be read ends the run only after the steps before it, as without a
/// lookahead, and leaves no result.
#[test]
fn test_cohort_run_with_damaged_lookahead_has_no_result() {
    if unsupported_process() {
        return;
    }
    let ctx = context();
    let mut run = admit(&ctx, &setup(BOX, None), plan(&ctx, 40, 3));
    let mut batch = block_on(run.next_batch()).unwrap().unwrap();
    let mut weather = damaged_weather(&ctx, Some(2)).with_host_lookahead(u64::MAX);
    let bracket = block_on(weather.next_bracket()).unwrap().unwrap();
    let mut slot = CanonicalMeteorologySlot::default();
    let canonical = bracket.canonical().unwrap();
    let owners = batch
        .prepare_canonical_meteorology(&canonical, &mut slot)
        .unwrap();
    for _ in 0..CADENCE {
        block_on(batch.run_timestep(&owners, &ForwardStepForcing::default())).unwrap();
    }
    drop((owners, canonical, slot));
    drop(bracket);
    let error = block_on(weather.next_bracket()).err().expect("no analysis");
    assert!(
        matches!(error, WeatherError::Read { epoch, .. } if epoch == START_SECONDS + 2 * CADENCE),
        "{error}"
    );
    assert!(matches!(
        weather.require_complete(),
        Err(WeatherError::Failed)
    ));
    assert!(block_on(run.complete(batch)).is_err(), "half of the steps");
    assert!(run.finish().is_err());
}

/// The first fault of any cohort ends the run, also after a completed batch.
#[test]
fn test_cohort_run_with_one_faulty_cohort_has_no_result() {
    if unsupported_process() {
        return;
    }
    let ctx = context();
    let setup = setup(BOX, None);
    let negative_mass = LedgerFault::ParticleWord {
        slots: [0, 0],
        word: MASS_WORD,
        bits: 0xbf80_0000,
    };
    // Cohorts start at 0, 40 and 80. The last one is partial.
    for (resident, start, failed_step) in [(3, 40, 0), (3, 80, 5), (1, 40, 2), (1, 80, 6)] {
        let mut run = admit(&ctx, &setup, plan(&ctx, 40, resident));
        let mut weather = weather(&ctx);
        let mut failure = None;
        while failure.is_none() {
            let mut batch = block_on(run.next_batch()).unwrap().expect("a faulty batch");
            let affected = batch.cohorts().any(|range| range.start == start);
            let outcome = drive(&mut batch, &mut weather, |step| {
                if affected && step == failed_step {
                    TEST_COHORT_FAULT.set(Some((start, negative_mass)));
                }
            });
            assert_eq!(outcome.is_err(), affected);
            if let Err(error) = outcome {
                assert!(
                    matches!(error, TimeLoopError::MassLedgerRejected { step, .. }
                        if step as usize == failed_step),
                    "{error}"
                );
                failure = Some(batch);
            } else {
                block_on(run.complete(batch)).unwrap();
                weather.restart().unwrap();
            }
        }
        let refused = block_on(run.complete(failure.unwrap()));
        assert!(matches!(refused, Err(TimeLoopError::RunFailed)));
        assert!(matches!(
            block_on(run.next_batch()),
            Err(TimeLoopError::RunFailed)
        ));
        assert!(matches!(run.finish(), Err(TimeLoopError::RunFailed)));
    }
}

/// Missing device memory is an error of the call that needed it, and never ends the process.
#[test]
fn test_cohort_run_without_device_memory_returns_the_cause() {
    if unsupported_process() {
        return;
    }
    let ctx = context();
    let setup = setup(BOX, None);
    let start = || admit(&ctx, &setup, plan(&ctx, 40, 1));
    // The next operation on the device reports it, as `wgpu` does for a refused buffer.
    let exhaust = || {
        let source = "buffer of the test".into();
        TEST_DEVICE_ERROR.set(Some(wgpu::Error::OutOfMemory { source }));
    };
    let named = |error: &dyn std::error::Error, place: &str| {
        let text = error.to_string();
        assert!(TEST_DEVICE_ERROR.take().is_none(), "nobody took the error");
        assert!(text.contains(place), "{text}");
        assert!(
            text.contains("Out of Memory (buffer of the test)"),
            "{text}"
        );
    };

    let mut stream = weather(&ctx);
    exhaust();
    let error = block_on(stream.next_bracket()).map(drop).unwrap_err();
    named(
        &error,
        &format!("device preparation of the analysis at {START_SECONDS} s"),
    );
    assert!(block_on(stream.next_bracket()).is_err(), "the stream ended");

    let mut run = start();
    exhaust();
    let error = block_on(run.next_batch()).map(drop).unwrap_err();
    named(&error, "device error");
    assert!(matches!(run.finish(), Err(TimeLoopError::RunFailed)));

    let mut run = start();
    let mut batch = block_on(run.next_batch()).unwrap().unwrap();
    let mut stream = weather(&ctx);
    let bracket = block_on(stream.next_bracket()).unwrap().unwrap();
    let canonical = bracket.canonical().unwrap();
    let mut slot = CanonicalMeteorologySlot::default();
    exhaust();
    let adopted = batch.prepare_canonical_meteorology(&canonical, &mut slot);
    named(&adopted.map(drop).unwrap_err(), "cohort 0..40");

    for failed_step in [0, 4] {
        let mut run = start();
        let mut batch = block_on(run.next_batch()).unwrap().unwrap();
        let outcome = drive(&mut batch, &mut weather(&ctx), |step| {
            if step == failed_step {
                exhaust();
            }
        });
        named(&outcome.unwrap_err(), "cohort 0..40");
        let refused = block_on(run.complete(batch));
        assert!(matches!(refused, Err(TimeLoopError::RunFailed)));
    }

    let mut run = start();
    let mut batch = block_on(run.next_batch()).unwrap().unwrap();
    drive(&mut batch, &mut weather(&ctx), |_| {}).unwrap();
    exhaust();
    named(&block_on(run.complete(batch)).unwrap_err(), "cohort 0..40");
    assert!(matches!(run.finish(), Err(TimeLoopError::RunFailed)));
}

#[test]
fn test_cohort_run_without_all_cohorts_has_no_result() {
    if unsupported_process() {
        return;
    }
    let ctx = context();
    let setup = setup(POINT, None);
    let start = || admit(&ctx, &setup, plan(&ctx, 40, 1));
    let incomplete = |result| matches!(result, Err(TimeLoopError::RunIncomplete));
    assert!(incomplete(start().finish().map(drop)), "no batch");

    let mut run = start();
    let batch = block_on(run.next_batch()).unwrap().unwrap();
    assert!(block_on(run.next_batch()).is_err(), "the batch is open");
    assert!(block_on(run.complete(batch)).is_err(), "the run has failed");

    let mut run = start();
    let batch = block_on(run.next_batch()).unwrap().unwrap();
    assert!(incomplete(block_on(run.complete(batch))), "steps remain");
    assert!(run.finish().is_err());

    let mut run = start();
    drop(block_on(run.next_batch()).unwrap());
    assert!(incomplete(run.finish().map(drop)), "a dropped batch");

    // A complete first batch is not a complete population.
    let (mut run, mut other) = (start(), start());
    let mut weather = weather(&ctx);
    let mut batch = block_on(run.next_batch()).unwrap().unwrap();
    drive(&mut batch, &mut weather, |_| {}).unwrap();
    assert!(!batch.has_remaining_steps());
    block_on(other.next_batch()).unwrap();
    let foreign = block_on(other.complete(batch));
    assert!(matches!(foreign, Err(TimeLoopError::CohortRun(_))));
    assert!(run.has_remaining_batches());
    assert!(incomplete(run.finish().map(drop)), "batches are missing");
}

#[test]
fn test_cohort_run_refuses_what_it_cannot_represent() {
    let ctx = context();
    let base = setup(POINT, None);
    let good = plan(&ctx, 40, 1);
    let refused = |setup: &CohortRunSetup, plan: &CohortPlan| {
        let fresh = ReleaseAllocationInput::Fresh;
        CohortRun::admit(Arc::clone(&ctx), setup.clone(), fresh, plan.clone()).err()
    };
    if unsupported_process() {
        assert!(matches!(
            refused(&base, &good),
            Some(TimeLoopError::CohortPlan(_))
        ));
        return;
    }
    assert!(refused(&base, &good).is_none());

    let mut two = base.clone();
    two.releases
        .push(changed(&base.releases[0], "id", "second".into()));
    assert!(refused(&two, &good).is_some(), "several sources");
    let mut physics = base.clone();
    physics.mode = ForwardTimeLoopMode::Standard;
    assert!(refused(&physics, &good).is_some(), "standard physics");
    let mut synchronized = base.clone();
    synchronized.config.sync_particle_store_each_step = true;
    assert!(refused(&synchronized, &good).is_some(), "host transfers");

    let changes: [fn(&mut CohortPlan); 8] = [
        |plan| plan.logical_particles -= 1,
        |plan| plan.cohort_count -= 1,
        |plan| plan.cohort_count += 1,
        |plan| plan.batch_count -= 1,
        |plan| plan.batch_count += 1,
        |plan| plan.resident_full_cohorts = 0,
        |plan| plan.meteorology.nx += 1,
        |plan| plan.device_limits.max_compute_workgroups_per_dimension += 1,
    ];
    for (index, change) in changes.into_iter().enumerate() {
        let mut plan = good.clone();
        change(&mut plan);
        assert!(refused(&base, &plan).is_some(), "changed plan {index}");
    }
    // Only a larger limit is refused, and some adapters already report the largest buffer size.
    if let Some(larger) = good.device_limits.max_buffer_size.checked_add(1) {
        let mut plan = good.clone();
        plan.device_limits.max_buffer_size = larger;
        assert!(refused(&base, &plan).is_some(), "larger buffers");
    }
}

/// A persisted allocation is verified once, for the complete population.
#[test]
fn test_cohort_run_keeps_the_admission_of_a_persisted_allocation() {
    if unsupported_process() {
        return;
    }
    let ctx = context();
    let setup = setup(TIMED_BOX, None);
    let allocation = ReleaseAllocation::new(
        &setup.releases,
        &setup.species,
        AllocationPolicy::ExplicitReleaseCountsEqualMassV1,
    )
    .unwrap();
    let bytes = serde_json::to_vec(&allocation).unwrap();
    let digest = |bytes: &[u8]| {
        use sha2::{Digest, Sha256};
        format!("{:x}", Sha256::digest(bytes))
    };
    let run_id = "0123456789abcdef".repeat(4);
    let receipt = ReleaseAllocationReceipt {
        run_id: run_id.clone(),
        artifact_key: "s577/allocation.json".into(),
        allocation_sha256: digest(&bytes),
        release_specs_sha256: digest(&serde_json::to_vec(&setup.releases).unwrap()),
        species_table_sha256: digest(&serde_json::to_vec(&setup.species).unwrap()),
    };
    let admit = |bytes: &[u8], receipt| {
        let input = ReleaseAllocationInput::Persisted {
            bytes,
            expected_run_id: &run_id,
            expected_artifact_key: "s577/allocation.json",
            producer_execution_id: &run_id,
            receipt,
        };
        CohortRun::admit(Arc::clone(&ctx), setup.clone(), input, plan(&ctx, 40, 2))
    };
    assert!(admit(&bytes, None).is_err(), "no receipt");
    let mut changed = bytes.clone();
    changed.push(b' ');
    assert!(admit(&changed, Some(&receipt)).is_err(), "changed bytes");

    let (persisted, _) = run_cohorts(&ctx, admit(&bytes, Some(&receipt)).unwrap());
    let fresh = self::admit(&ctx, &setup, plan(&ctx, 40, 2));
    let (fresh, _) = run_cohorts(&ctx, fresh);
    assert_eq!(
        bytemuck::cast_slice::<_, u8>(&persisted.particles),
        bytemuck::cast_slice::<_, u8>(&fresh.particles)
    );
    assert_eq!(persisted.admission.allocation(), &allocation);
}
