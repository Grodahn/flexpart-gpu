//! Reuse of the large transport buffers over all steps of a run (#548). Required adapter.
//!
//! The reference is the former behaviour: new, zeroed buffers in every step. A third arm fills the
//! reused buffers with an invalid pattern before each step. Equal results then show that no step
//! reads a value that it did not write itself. No arm reads anything back between two steps.
use super::transport_status_tests::{encode_step, fatal_words, particles, with_meteorology};
use super::wind_qualification_tests::{compaction, prepare_analyses, CAPACITY};
use super::*;
use crate::gpu::advection_resident::{
    CountedPass, MissingWork, ResidentAdvectionKernels, ResidentTransportScratch,
    ResidentTransportStatus, TEST_MISSING_WORK,
};
use crate::gpu::retirement_records::RetirementRecords;
use crate::gpu::ParticleBuffers;
use crate::particles::Particle;
use crate::simulation::{ForwardTimeLoopMode, TimeLoopError};

/// Steps of 1 s in each of the two brackets.
const BRACKET_STEPS: usize = 3;
/// Particles of the one source. It emits during the first 5 s, so the active prefix grows.
const RELEASED: usize = 6;
/// Two slots more than all releases, so the tail stays inactive.
const SLOTS: usize = 8;
/// A NaN as a number, and an impossible cell, owner and active flag.
const POISON: u32 = 0xffff_ffff;

#[derive(Clone, Copy, Debug, PartialEq)]
enum Scratch {
    /// The production lifetime.
    Reused,
    Poisoned,
    NewInEveryStep,
}

fn poison(ctx: &GpuContext, scratch: &ResidentTransportScratch) {
    for buffer in scratch.test_buffers() {
        let words = vec![POISON; usize::try_from(buffer.size() / 4).unwrap()];
        ctx.queue
            .write_buffer(buffer, 0, bytemuck::cast_slice(&words));
    }
}

fn driver(slots: usize) -> ForwardTimeLoopDriver {
    let (config, _) = super::wind_qualification_tests::sources();
    let species = config.transport_settling.as_ref().unwrap().species.clone();
    let input = format!(
        "ID=s548,START=20240101000000,END=20240101000005,LON_MIN=6.7,LON_MAX=6.9,LAT_MIN=50.2,\
         LAT_MAX=50.3,Z1=50,Z2=150,VERTICAL_REF=agl,PARTICLES={RELEASED},MASS_SPECIES='6'"
    );
    let path = std::path::Path::new("s548/RELEASES");
    let declarations = crate::config::ReleaseConfig::parse_many(&input, path).unwrap();
    let releases =
        crate::config::ReleaseConfig::normalize_forward_mass(&declarations, &species).unwrap();
    let grid = GridDomain {
        xlon0: 6.0,
        ylat0: 50.0,
        dx: 0.25,
        dy: 0.25,
        nx: 8,
        ny: 4,
    };
    pollster::block_on(ForwardTimeLoopDriver::new_with_mode(
        config,
        &releases,
        &species,
        grid,
        slots,
        ForwardTimeLoopMode::DeterministicAdvectionOnly,
    ))
    .expect("required forward WGSL adapter")
}

/// Final particles and ledger of a complete run over two brackets.
fn run(arm: Scratch, slots: usize) -> (Vec<u8>, String) {
    let mut driver = driver(slots);
    let snapshots =
        [0, 1, 2].map(|i| analytic_snapshot(START_SECONDS + (i * BRACKET_STEPS) as i64, true));
    let runtimes = snapshots
        .each_ref()
        .map(|s| runtime(s, "#548 declared synthetic geometry"));
    let views = runtimes.each_ref().map(|r| r.runtime_view().unwrap());
    let (uv, w) = prepare_analyses(driver.meteorology_context(), &snapshots, views);
    let mut slot = CanonicalMeteorologySlot::default();
    let mut first: Option<Vec<wgpu::Buffer>> = None;
    let mut released = Vec::new();
    // The last step is the terminal boundary, which audits without a transport.
    for step in 0..=2 * BRACKET_STEPS {
        let bracket = (step / BRACKET_STEPS).min(1);
        let pair = [bracket, bracket + 1];
        let source = CanonicalMeteorologyBracket::from_shared_height_vector(
            pair.map(|i| &snapshots[i]),
            pair.map(|i| views[i]),
            pair.map(|i| Arc::clone(&uv[i])),
            pair.map(|i| Arc::clone(&w[i])),
        )
        .unwrap();
        let prepared = driver
            .prepare_canonical_meteorology(source, &mut slot)
            .unwrap();
        let owners = Arc::clone(prepared.resources());
        drop(prepared);
        match arm {
            Scratch::Reused => {}
            Scratch::Poisoned => {
                if let Some(scratch) = driver.test_transport_scratch() {
                    poison(driver.meteorology_context(), scratch);
                }
            }
            Scratch::NewInEveryStep => driver.test_drop_transport_scratch(),
        }
        let report = pollster::block_on(
            driver.run_timestep(owners.as_ref(), &ForwardStepForcing::default()),
        )
        .unwrap();
        released.push(report.released_count);
        if arm != Scratch::NewInEveryStep {
            let buffers = driver.test_transport_scratch().unwrap().test_buffers();
            let buffers: Vec<_> = buffers.into_iter().cloned().collect();
            // 104 bytes for each slot, whatever the number of released particles is.
            let bytes: u64 = buffers.iter().map(wgpu::Buffer::size).sum();
            assert_eq!(bytes, 104 * slots as u64);
            assert_eq!(first.get_or_insert_with(|| buffers.clone()), &buffers);
        }
    }
    pollster::block_on(driver.finalize()).unwrap();
    let particles = pollster::block_on(driver.test_raw_particles());
    let live = particles.iter().filter(|p| p.is_active()).count();
    assert_eq!(live, RELEASED);
    let releasing_steps = released.iter().filter(|count| **count > 0).count();
    assert!(
        releasing_steps > 2,
        "one release per step at most: {released:?}"
    );
    let step = pollster::block_on(driver.download_mass_ledger_step()).unwrap();
    let balance = pollster::block_on(driver.download_mass_ledger_balance()).unwrap();
    (
        bytemuck::cast_slice(&particles).to_vec(),
        format!("{step:?} {balance:?}"),
    )
}

#[test]
fn test_transport_scratch_reuse_repeats_new_buffers_over_brackets_and_releases() {
    let expected = run(Scratch::NewInEveryStep, SLOTS);
    for arm in [Scratch::Reused, Scratch::Poisoned] {
        let observed = run(arm, SLOTS);
        assert_eq!(observed.0, expected.0, "{arm:?}: particles");
        assert_eq!(observed.1, expected.1, "{arm:?}: ledger");
    }
}

/// The capacity belongs to the run. Another run gets buffers of its own size.
#[test]
fn test_transport_scratch_follows_the_capacity_of_its_run() {
    // Two slots more than one workgroup, so the size of the dispatch changes too.
    let slots = 66;
    let large = run(Scratch::Poisoned, slots);
    assert_eq!(large, run(Scratch::NewInEveryStep, slots));
    if !compaction() {
        let small = run(Scratch::Reused, SLOTS);
        let bytes = RELEASED * std::mem::size_of::<Particle>();
        assert_eq!(large.0[..bytes], small.0[..bytes]);
    }
}

/// Encode `steps` steps into one submission. Returns the particles and the fatal words.
fn one_submission(
    steps: usize,
    reused: bool,
    missing: Option<(usize, CountedPass)>,
) -> (Vec<Particle>, Vec<u32>) {
    with_meteorology(|driver, owners| {
        let ctx = driver.meteorology_context();
        let population = ParticleBuffers::from_particles(ctx, &particles());
        let status = ResidentTransportStatus::new(ctx, CAPACITY).unwrap();
        let records = RetirementRecords::new(ctx, CAPACITY);
        let kernels = ResidentAdvectionKernels::new(ctx).unwrap();
        let mut scratch = ResidentTransportScratch::new(ctx, CAPACITY).unwrap();
        poison(ctx, &scratch);
        let mut encoder = ctx.device.create_command_encoder(&Default::default());
        for step in 0..steps {
            if !reused {
                scratch = ResidentTransportScratch::new(ctx, CAPACITY).unwrap();
            }
            if let Some((_, pass)) = missing.filter(|fault| fault.0 == step) {
                TEST_MISSING_WORK.set(Some((pass, MissingWork::Pass)));
            }
            encode_step(
                ctx,
                owners,
                &population,
                &status,
                &records,
                &scratch,
                &kernels,
                step,
                &mut encoder,
            )
            .unwrap();
        }
        ctx.queue.submit(Some(encoder.finish()));
        let bytes = usize::try_from(status.buffer().size()).unwrap();
        let words = pollster::block_on(crate::gpu::download_buffer_bytes(
            ctx,
            status.buffer(),
            bytes,
        ))
        .unwrap();
        (
            pollster::block_on(population.download_particles(ctx)).unwrap(),
            fatal_words(bytemuck::cast_slice(&words)),
        )
    })
}

/// Each step has its own time weights and record tag. A later step must not change them.
#[test]
fn test_transport_scratch_keeps_queued_steps_apart_in_one_submission() {
    let bytes = |state: &[Particle]| bytemuck::cast_slice::<_, u8>(state).to_vec();
    let mut previous = bytes(&particles());
    for steps in 1..=4 {
        let (expected, words) = one_submission(steps, false, None);
        assert_eq!(words, [0; 7]);
        let (observed, words) = one_submission(steps, true, None);
        assert_eq!(words, [0; 7]);
        assert_eq!(bytes(&observed), bytes(&expected), "{steps} steps");
        assert_ne!(
            bytes(&observed),
            previous,
            "step {steps} moves the particles"
        );
        previous = bytes(&observed);
    }
}

/// The predictor state of step 0 is complete and valid, but it is not the state of step 1.
#[test]
fn test_transport_scratch_of_an_earlier_step_is_no_predictor_state() {
    let (particles, words) = one_submission(2, true, Some((1, CountedPass::Predictor)));
    assert_eq!(words, [0, 0, 0, 0, 0, 0, 1]);
    assert!(particles.iter().all(|particle| !particle.is_active()));
}

#[test]
fn test_transport_scratch_of_another_capacity_or_device_is_refused() {
    with_meteorology(|driver, owners| {
        let ctx = driver.meteorology_context();
        let population = ParticleBuffers::from_particles(ctx, &particles());
        let status = ResidentTransportStatus::new(ctx, CAPACITY).unwrap();
        let records = RetirementRecords::new(ctx, CAPACITY);
        let kernels = ResidentAdvectionKernels::new(ctx).unwrap();
        let foreign = pollster::block_on(GpuContext::new()).unwrap();
        for scratch in [
            ResidentTransportScratch::new(ctx, CAPACITY - 1).unwrap(),
            ResidentTransportScratch::new(ctx, CAPACITY + 1).unwrap(),
            ResidentTransportScratch::new(&foreign, CAPACITY).unwrap(),
        ] {
            let mut encoder = ctx.device.create_command_encoder(&Default::default());
            let error = encode_step(
                ctx,
                owners,
                &population,
                &status,
                &records,
                &scratch,
                &kernels,
                0,
                &mut encoder,
            )
            .err()
            .expect("scratch of another run");
            assert!(error.to_string().contains("scratch of another capacity"));
        }
        assert!(ResidentTransportScratch::new(ctx, 0).is_err());
    });
}

/// A failed step stays the verdict of the run, also when the later steps overwrite the scratch.
#[test]
fn test_transport_scratch_reuse_keeps_the_fatal_verdict_and_publishes_nothing() {
    with_meteorology(|driver, owners| {
        let forcing = ForwardStepForcing::default();
        for step in 0..=6 {
            if step == 1 {
                TEST_MISSING_WORK.set(Some((CountedPass::SecondSample, MissingWork::Pass)));
            }
            let result = pollster::block_on(driver.run_timestep(owners, &forcing));
            // Compaction reads the verdict in each step, so the host stops there.
            if step == 1 && compaction() {
                assert!(result.is_err());
                break;
            }
            result.unwrap();
        }
        let verdict = pollster::block_on(driver.finalize());
        // Without the counters the stale winds of step 0 would pass for those of step 1.
        assert!(
            matches!(
                verdict,
                Err(TimeLoopError::MassLedgerRejected {
                    code: 5,
                    step: 1,
                    lane: 3
                })
            ),
            "{verdict:?}"
        );
        assert!(pollster::block_on(driver.download_mass_ledger_step()).is_err());
        assert!(pollster::block_on(driver.download_mass_ledger_balance()).is_err());
    });
}
