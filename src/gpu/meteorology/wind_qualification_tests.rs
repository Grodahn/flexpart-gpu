//! Production forward driver over two adjacent brackets that share one analysis (#476).
//!
//! Required adapter. Without compaction the ledger is checked only at the end, as in the scale
//! runner, so every step after a failed source has to be rejected by the device. With compaction
//! the host reads the count after each step and stops the run at the first rejected one.
//! The kernel-level controls of the verdict are in `shared_wind_tests.rs`.

use super::{analytic_snapshot, gas_settling, overwrite_at, runtime, START_SECONDS};
use crate::{
    config::ReleaseConfig,
    coords::GridDomain,
    gpu::{
        shared_height::{
            PreparedBuffer, PreparedSharedHeightUv, SharedHeightInitialization,
            SharedHeightPreparer, SharedHeightSource,
        },
        shared_height_w::{PreparedSharedHeightW, SharedHeightWPreparer, SharedHeightWSource},
        GpuContext,
    },
    meteorology::{vertical::VerticalRuntimeView, Snapshot},
    physics::VelocityToGridScale,
    release::ReleaseSpec,
    simulation::{
        CanonicalMeteorologyBracket, CanonicalMeteorologySlot, ForwardStepForcing,
        ForwardTimeLoopConfig, ForwardTimeLoopDriver, ForwardTimeLoopMode, TimeLoopError,
    },
};
use std::sync::{atomic::Ordering, Arc};

/// Steps of 1 s in each of the two brackets.
const STEPS: i64 = 3;
pub(super) const CAPACITY: usize = 3;

pub(super) fn compaction() -> bool {
    std::env::var("FLEXPART_GPU_COMPACTION").as_deref() == Ok("1")
}

/// Run settings and the release of two particles.
pub(super) fn sources() -> (ForwardTimeLoopConfig, Vec<ReleaseSpec>) {
    let mut transport = gas_settling(1);
    transport.species[0].particle_density_kg_m3 = None;
    let species = transport.species.clone();
    let config = ForwardTimeLoopConfig {
        transport_settling: Some(transport),
        start_timestamp: "20240101000000".into(),
        end_timestamp: "20240101000006".into(),
        timestep_seconds: 1,
        // Slow enough that no particle leaves the small domain within six steps.
        velocity_to_grid_scale: VelocityToGridScale {
            x_grid_per_meter: 0.01,
            y_grid_per_meter: 0.01,
            ..Default::default()
        },
        sync_particle_store_each_step: false,
        collect_deposition_probabilities_each_step: false,
        ..Default::default()
    };
    let input = "ID=q476,START=20240101000000,END=20240101000000,LON_MIN=6.7,LON_MAX=6.9,\
                 LAT_MIN=50.25,LAT_MAX=50.25,Z1=100,Z2=100,VERTICAL_REF=agl,PARTICLES=2,\
                 MASS_SPECIES='12'";
    let declarations =
        ReleaseConfig::parse_many(input, std::path::Path::new("q476/RELEASES")).unwrap();
    let releases: Vec<ReleaseSpec> =
        ReleaseConfig::normalize_forward_mass(&declarations, &species).unwrap();
    (config, releases)
}

pub(super) fn driver() -> ForwardTimeLoopDriver {
    let (config, releases) = sources();
    let species = config.transport_settling.as_ref().unwrap().species.clone();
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
        CAPACITY,
        ForwardTimeLoopMode::DeterministicAdvectionOnly,
    ))
    .expect("required forward WGSL adapter")
}

/// What one step left behind on the device.
#[derive(Debug)]
struct Step {
    /// Any of the six sampling regions carries its fatal word, from this or an earlier step.
    rejected: bool,
    /// The step changed the published particles.
    published: bool,
}

/// Prepare three adjacent analyses on one target, so that two brackets share the middle one.
pub(super) fn prepare_analyses(
    ctx: &GpuContext,
    snapshots: &[Snapshot; 3],
    views: [VerticalRuntimeView<'_>; 3],
) -> (
    [Arc<PreparedSharedHeightUv>; 3],
    [Arc<PreparedSharedHeightW>; 3],
) {
    let uv_preparer = pollster::block_on(SharedHeightPreparer::new(ctx)).unwrap();
    let w_preparer = pollster::block_on(SharedHeightWPreparer::new(ctx)).unwrap();
    let sources =
        [0, 1, 2].map(|i| SharedHeightSource::upload(ctx, &snapshots[i], views[i]).unwrap());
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
        .unwrap();
    let uv = sources.map(|source| {
        let prepared = uv_preparer.prepare(ctx, &source, &target, &mut encoder);
        Arc::new(prepared.unwrap())
    });
    let w = [0, 1, 2].map(|i| {
        let source =
            SharedHeightWSource::upload(ctx, &snapshots[i], views[i], Arc::clone(&uv[i])).unwrap();
        Arc::new(w_preparer.prepare(ctx, &source, &mut encoder).unwrap())
    });
    ctx.queue.submit(Some(encoder.finish()));
    (uv, w)
}

/// Run both brackets with one nonfinite U value in analysis `fault`, outside every stencil.
/// Returns all steps, the scans of each bracket and the verdict of the final ledger check.
fn run(fault: Option<usize>) -> (Vec<Step>, [u32; 2], bool) {
    let mut driver = driver();
    let snapshots = [0, 1, 2].map(|i| analytic_snapshot(START_SECONDS + i * STEPS, true));
    let runtimes = snapshots
        .each_ref()
        .map(|s| runtime(s, "#476 declared synthetic geometry"));
    let views = runtimes.each_ref().map(|r| r.runtime_view().unwrap());
    let ctx = driver.meteorology_context();
    let (uv, w) = prepare_analyses(ctx, &snapshots, views);
    if let Some(analysis) = fault {
        // Last column of the lowest level; the particles stay in the west of the domain.
        let [u, _, _] = uv[analysis].resident().map(PreparedBuffer::read_only);
        overwrite_at(ctx, u, f32::NAN.to_bits(), 1, 31);
    }

    let mut slot = CanonicalMeteorologySlot::default();
    let mut steps = Vec::new();
    let mut scans = [0; 2];
    for bracket in [0, 1] {
        let pair = [bracket, bracket + 1];
        let source = CanonicalMeteorologyBracket::from_shared_height_vector(
            pair.map(|i| &snapshots[i]),
            pair.map(|i| views[i]),
            pair.map(|i| Arc::clone(&uv[i])),
            pair.map(|i| Arc::clone(&w[i])),
        )
        .unwrap();
        for step in 0..STEPS {
            let prepared = driver
                .prepare_canonical_meteorology(source.clone(), &mut slot)
                .unwrap();
            assert_eq!(prepared.reused, step != 0);
            let owners = Arc::clone(prepared.resources());
            drop(prepared);
            let before = pollster::block_on(driver.test_raw_particles());
            let result = pollster::block_on(
                driver.run_timestep(owners.as_ref(), &ForwardStepForcing::default()),
            );
            let (after, status, ..) = pollster::block_on(driver.test_advection_state());
            steps.push(Step {
                rejected: status[..6 * (CAPACITY + 1)]
                    .chunks_exact(CAPACITY + 1)
                    .any(|region| region[0] != 0),
                published: bytemuck::cast_slice::<_, u8>(&before)
                    != bytemuck::cast_slice::<_, u8>(&after)
                    && after.iter().any(crate::particles::Particle::is_active),
            });
            scans[bracket] = owners
                .wind_qualification()
                .unwrap()
                .scans
                .load(Ordering::Relaxed);
            match result {
                Ok(_) => {}
                Err(TimeLoopError::MassLedgerRejected { step, .. }) if compaction() => {
                    assert_eq!(
                        step as usize,
                        steps.len() - 1,
                        "stopped at the rejected step"
                    );
                    return (steps, scans, false);
                }
                Err(error) => panic!("the host checks at the end: {error:?}"),
            }
        }
    }
    let accepted = pollster::block_on(driver.finalize()).is_ok();
    (steps, scans, accepted)
}

/// Run with one faulty analysis and compare every step with the brackets that have to fail.
fn check(fault: Option<usize>, failed: [bool; 2]) {
    let (steps, scans, accepted) = run(fault);
    let first_failed = failed.iter().position(|&bracket_failed| bracket_failed);
    let per_bracket = usize::try_from(STEPS).unwrap();
    let executed = match first_failed {
        Some(bracket) if compaction() => bracket * per_bracket + 1,
        _ => 2 * per_bracket,
    };
    assert_eq!(steps.len(), executed);
    for (index, step) in steps.iter().enumerate() {
        let bracket = index / per_bracket;
        // The status belongs to the run (#510), so a valid later bracket does not lower it.
        let state_is_lost = first_failed.is_some_and(|first| first <= bracket);
        assert_eq!(step.rejected, state_is_lost, "step {index}: {step:?}");
        assert_eq!(step.published, !state_is_lost, "step {index}: {step:?}");
    }
    let expected = [0, 1].map(|bracket| 2 * u32::from(bracket * per_bracket < executed));
    assert_eq!(
        scans, expected,
        "one scan for each analysis and used bracket"
    );
    assert_eq!(accepted, first_failed.is_none());
}

#[test]
fn test_forward_driver_qualifies_each_bracket_once_and_never_publishes_a_failed_one() {
    check(None, [false, false]);
    // The valid verdict of the first bracket is not taken over by the second one.
    check(Some(2), [false, true]);
    // The second bracket is valid, but the run has already failed.
    check(Some(0), [true, false]);
    // The shared analysis fails: both brackets reject on their own scan.
    check(Some(1), [true, true]);
}
