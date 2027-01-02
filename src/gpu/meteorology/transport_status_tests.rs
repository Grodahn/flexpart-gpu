//! A transport failure ends the run (#510). Required adapter.
//!
//! The steps of these tests are submitted without a readback in between, so only the device can
//! refuse the steps after the failure. The forward transport changes the particles in place and does
//! not restore them (#511): a failed step leaves no live particle. The change of the meteorology after
//! a failure is tested in `wind_qualification_tests.rs`.
use super::wind_qualification_tests::{compaction, driver, sources, CAPACITY};
use super::*;
use crate::gpu::advection_resident::{
    PredictorStateFault, ResidentAdvectionKernels, ResidentAdvectionStep, ResidentTransportScratch,
    ResidentTransportStatus, TEST_PREDICTOR_STATE_FAULT, TEST_QUERY_FAULT,
};
use crate::gpu::buffers::TEST_REFUSE_NEXT_SUBMISSION;
use crate::gpu::retirement_records::RetirementRecords;
use crate::gpu::ParticleBuffers;
use crate::particles::{Particle, ParticleInit};
use crate::simulation::timeloop::settling::TransportSettlingRoute;
use crate::simulation::{CanonicalMeteorologyResources, ForwardXDisplacementScaling};

const STEPS: usize = 4;
/// The failing step n. Steps n + 1 and n + 2 follow it.
const FAILED_STEP: usize = 1;

#[derive(Clone, Copy, Debug, PartialEq)]
enum Fault {
    /// A sampling region of the second stage fails.
    Sample,
    /// The arithmetic of the corrector fails.
    Corrector,
}

#[derive(Clone, Copy, PartialEq)]
enum Lifetime {
    /// The production lifetime.
    Run,
    /// What a clear or a new buffer in every step amounts to.
    Step,
}

pub(super) fn particles() -> Vec<Particle> {
    (0..CAPACITY as i32)
        .map(|lane| {
            Particle::new(&ParticleInit {
                cell_x: 2 + lane,
                cell_y: 1,
                pos_x: 0.25,
                pos_y: 0.5,
                pos_z: 100.0,
                mass: [1.0, 0.0, 0.0, 0.0],
                release_point: 0,
                class: 0,
                time: 0,
            })
        })
        .collect()
}

/// Call `check` with one adopted bracket that covers all steps.
pub(super) fn with_meteorology<R>(
    check: impl FnOnce(&mut ForwardTimeLoopDriver, &CanonicalMeteorologyResources<'_>) -> R,
) -> R {
    let snapshots = [0, 6].map(|offset| analytic_snapshot(START_SECONDS + offset, true));
    let runtimes = snapshots
        .each_ref()
        .map(|s| runtime(s, "#510 declared synthetic geometry"));
    let mut driver = driver();
    let mut slot = CanonicalMeteorologySlot::default();
    let source = bracket_with_density(
        driver.meteorology_context(),
        snapshots.each_ref(),
        runtimes.each_ref(),
    );
    let prepared = driver
        .prepare_canonical_meteorology(source, &mut slot)
        .unwrap();
    let owners = Arc::clone(prepared.resources());
    drop(prepared);
    check(&mut driver, &owners)
}

#[allow(clippy::too_many_arguments)]
pub(super) fn encode_step(
    ctx: &GpuContext,
    owners: &CanonicalMeteorologyResources<'_>,
    particles: &ParticleBuffers,
    status: &ResidentTransportStatus,
    records: &RetirementRecords,
    scratch: &ResidentTransportScratch,
    kernels: &ResidentAdvectionKernels,
    step: usize,
    encoder: &mut wgpu::CommandEncoder,
) -> Result<ResidentAdvectionStep, MeteorologyCompositionError> {
    let (config, releases) = sources();
    let settling = TransportSettlingRoute::from_specs(
        ctx,
        config.transport_settling.as_ref().unwrap(),
        &releases,
    )?;
    let times = owners
        .bracket()
        .resolve_step_times(START_SECONDS + step as i64, 1)
        .unwrap();
    ResidentAdvectionStep::encode(
        ctx,
        particles,
        status,
        records,
        scratch,
        step,
        &settling,
        owners.fields(),
        owners.wind_qualification()?,
        owners.bracket().horizontal_grid(),
        [times.current, times.predicted],
        1.0,
        true,
        config.velocity_to_grid_scale,
        ForwardXDisplacementScaling::StageLocalLatitude,
        kernels,
        None,
        encoder,
    )
}

/// The seven words that a kernel raises on a failure.
pub(super) fn fatal_words(status: &[u32]) -> Vec<u32> {
    let words = status.iter().step_by(CAPACITY + 1).take(7);
    words.copied().collect()
}

/// Encode all steps into one submission. Returns the particles before the first and after every
/// step, and the fatal words of the last step.
///
/// After a fault, live particles are written into the population again before each later step, as a
/// release that ignores the failure would do.
fn transport(fault: Option<Fault>, lifetime: Lifetime) -> (Vec<Vec<Particle>>, Vec<u32>) {
    with_meteorology(|driver, owners| {
        let ctx = driver.meteorology_context();
        let population = ParticleBuffers::from_particles(ctx, &particles());
        let revived = ParticleBuffers::from_particles(ctx, &particles());
        let records = RetirementRecords::new(ctx, CAPACITY);
        let scratch = ResidentTransportScratch::new(ctx, CAPACITY).unwrap();
        let kernels = ResidentAdvectionKernels::new(ctx).unwrap();
        let new_status = || ResidentTransportStatus::new(ctx, CAPACITY).unwrap();
        let mut status = new_status();
        let size = population.particle_buffer.size();
        let history = ctx.device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("particles after each step"),
            size: size * (STEPS as u64 + 1),
            usage: wgpu::BufferUsages::COPY_SRC | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        let mut encoder = ctx
            .device
            .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
        encoder.copy_buffer_to_buffer(&population.particle_buffer, 0, &history, 0, size);
        let mut last = None;
        for step in 0..STEPS {
            if step == FAILED_STEP {
                TEST_QUERY_FAULT.set((fault == Some(Fault::Sample)).then_some((0, 1)));
                TEST_PREDICTOR_STATE_FAULT.set(
                    (fault == Some(Fault::Corrector))
                        .then_some(PredictorStateFault::NonFiniteLatitude),
                );
            }
            if fault.is_some() && step > FAILED_STEP {
                let live = &revived.particle_buffer;
                encoder.copy_buffer_to_buffer(live, 0, &population.particle_buffer, 0, size);
            }
            if lifetime == Lifetime::Step {
                status = new_status();
            }
            let encoded = encode_step(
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
            let offset = size * (step as u64 + 1);
            encoder.copy_buffer_to_buffer(&population.particle_buffer, 0, &history, offset, size);
            last = Some(encoded);
        }
        ctx.queue.submit(Some(encoder.finish()));
        let read = |buffer: &wgpu::Buffer| {
            let bytes = usize::try_from(buffer.size()).unwrap();
            pollster::block_on(crate::gpu::download_buffer_bytes(ctx, buffer, bytes)).unwrap()
        };
        let states = read(&history)
            .chunks_exact(usize::try_from(size).unwrap())
            .map(|state| bytemuck::cast_slice(state).to_vec())
            .collect();
        let status = read(&last.unwrap().status);
        (states, fatal_words(bytemuck::cast_slice(&status)))
    })
}

#[test]
fn test_transport_failure_refuses_every_later_step_without_a_readback() {
    let live = |state: &Vec<Particle>| state.iter().filter(|p| p.is_active()).count();
    let bytes = |state: &Vec<Particle>| bytemuck::cast_slice::<_, u8>(state).to_vec();
    let (clean, words) = transport(None, Lifetime::Run);
    assert_eq!(words, [0; 7]);
    assert!(
        clean
            .windows(2)
            .all(|pair| bytes(&pair[0]) != bytes(&pair[1])),
        "every step must move the particles"
    );
    assert!(clean.iter().all(|state| live(state) == CAPACITY));
    for (fault, word) in [(Fault::Sample, 3), (Fault::Corrector, 6)] {
        let (states, words) = transport(Some(fault), Lifetime::Run);
        for step in 0..=FAILED_STEP {
            assert_eq!(bytes(&states[step]), bytes(&clean[step]), "{fault:?}");
        }
        let after = states[FAILED_STEP + 1..].iter().map(live);
        assert_eq!(
            after.collect::<Vec<_>>(),
            [0; STEPS - FAILED_STEP],
            "{fault:?}"
        );
        assert_ne!(words[word], 0, "{fault:?}: {words:?}");

        // Control: with a status per step, the same failure ends only its own step.
        let (states, words) = transport(Some(fault), Lifetime::Step);
        assert_eq!(live(&states[FAILED_STEP + 1]), 0, "{fault:?}");
        assert_eq!(live(&states[FAILED_STEP + 2]), CAPACITY, "{fault:?}");
        assert_eq!(words, [0; 7], "{fault:?}");
    }
}

#[test]
fn test_transport_status_cannot_be_cleared_or_exchanged() {
    with_meteorology(|driver, owners| {
        let ctx = driver.meteorology_context();
        let population = ParticleBuffers::from_particles(ctx, &particles());
        let records = RetirementRecords::new(ctx, CAPACITY);
        let scratch = ResidentTransportScratch::new(ctx, CAPACITY).unwrap();
        let kernels = ResidentAdvectionKernels::new(ctx).unwrap();
        let encode = |status: &ResidentTransportStatus| {
            let mut encoder = ctx
                .device
                .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
            encode_step(
                ctx,
                owners,
                &population,
                status,
                &records,
                &scratch,
                &kernels,
                0,
                &mut encoder,
            )
        };
        let foreign = pollster::block_on(GpuContext::new()).unwrap();
        for status in [
            ResidentTransportStatus::new(ctx, CAPACITY + 1).unwrap(),
            ResidentTransportStatus::new(&foreign, CAPACITY).unwrap(),
        ] {
            let error = encode(&status).err().expect("status of another run");
            assert!(error.to_string().contains("status of another run"));
        }

        let step = encode(&ResidentTransportStatus::new(ctx, CAPACITY).unwrap())
            .expect("status of this run");
        let scope = ctx.device.push_error_scope(wgpu::ErrorFilter::Validation);
        let mut encoder = ctx
            .device
            .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
        encoder.clear_buffer(&step.status, 0, None);
        drop(encoder.finish());
        assert!(pollster::block_on(scope.pop()).is_some());
    });
}

/// Forward driver: the host submits all steps and asks for the verdict only at the end.
#[test]
fn test_forward_driver_moves_nothing_after_a_failed_step() {
    let run = |steps: usize, fault: bool| {
        with_meteorology(|driver, owners| {
            for step in 0..steps {
                if fault && step == FAILED_STEP {
                    TEST_QUERY_FAULT.set(Some((0, 1)));
                }
                let result =
                    pollster::block_on(driver.run_timestep(owners, &ForwardStepForcing::default()));
                // Compaction reads the verdict in each step, so the host stops there.
                if fault && step == FAILED_STEP && compaction() {
                    assert!(result.is_err());
                    break;
                }
                result.unwrap();
            }
            let verdict = pollster::block_on(driver.finalize());
            let (particles, status, ..) = pollster::block_on(driver.test_advection_state());
            (particles, fatal_words(&status), verdict)
        })
    };
    let (accepted, words, verdict) = run(FAILED_STEP, false);
    verdict.unwrap();
    assert_eq!(words, [0; 7]);
    // Six transport steps and the terminal boundary, which has no transport of its own.
    let (all, _, verdict) = run(7, false);
    verdict.unwrap();
    let position = |particles: &[Particle]| {
        particles
            .iter()
            .map(|p| p.pos_x.to_bits())
            .collect::<Vec<_>>()
    };
    assert_ne!(position(&all), position(&accepted));
    let (failed, words, verdict) = run(7, true);
    assert!(
        failed.iter().all(|p| !p.is_active()),
        "live particles after the failure"
    );
    // The fatal step samples before it moves a particle, so nothing has moved since.
    assert_eq!(position(&failed), position(&accepted));
    assert_ne!(words[3], 0);
    assert!(matches!(
        verdict,
        Err(crate::simulation::TimeLoopError::MassLedgerRejected { code: 1, step, .. })
            if step as usize == FAILED_STEP
    ));
}

/// Backward driver: the transport status is the only gate of its publication.
#[test]
fn test_backward_driver_refuses_a_retry_after_a_failed_step() {
    let snapshots = [0, 3].map(|offset| analytic_snapshot(START_SECONDS + offset, true));
    let runtimes = snapshots
        .each_ref()
        .map(|s| runtime(s, "#510 declared synthetic geometry"));
    let grid = GridDomain {
        xlon0: 6.0,
        ylat0: 50.0,
        dx: 0.25,
        dy: 0.25,
        nx: 8,
        ny: 4,
    };
    let config = BackwardTimeLoopConfig {
        transport_settling: Some(gas_settling(1)),
        start_timestamp: "20240101000003".into(),
        end_timestamp: "20240101000000".into(),
        timestep_seconds: 1,
        receptors: vec![BackwardReceptorConfig {
            species_masses_kg: None,
            name: "receptor".into(),
            lon: 6.5625,
            lat: 50.25,
            z_m: 100.0,
            particle_count: CAPACITY as u64,
            mass_kg: 1.0,
        }],
        ..BackwardTimeLoopConfig::default()
    };
    let axis = ndarray::Array1::from_vec(vec![0.0, 1.0, 2.0]);
    let wind_grid = WindFieldGrid::new(8, 4, 3, 3, 3, 0.25, 0.25, 6.0, 50.0, axis);
    let wind = uniform_wind_field(&wind_grid, 0.0, 0.0, 0.0);
    let mut surface = SurfaceFields::zeros(8, 4);
    surface.surface_pressure_pa.fill(101_325.0);
    surface.temperature_2m_k.fill(290.0);
    surface.dewpoint_2m_k.fill(285.0);
    surface.mixing_height_m.fill(1000.0);
    let faults = [
        None,
        Some("resident query batch failed"),
        Some("GPU submission failed"),
    ];
    for fault in faults {
        let mut driver =
            pollster::block_on(BackwardTimeLoopDriver::new_with_prescribed_test_receptors(
                config.clone(),
                grid.clone(),
                3,
            ))
            .expect("required backward WGSL adapter");
        driver.test_set_active_prefix(CAPACITY);
        let mut slot = CanonicalMeteorologySlot::default();
        let source = bracket_with_density(
            driver.meteorology_context(),
            snapshots.each_ref(),
            runtimes.each_ref(),
        );
        let prepared = driver
            .prepare_canonical_meteorology(source, &mut slot)
            .unwrap();
        let owners = Arc::clone(prepared.resources());
        drop(prepared);
        let met = MetTimeBracket {
            canonical: Some(&owners),
            wind_t0: &wind,
            wind_t1: &wind,
            surface_t0: &surface,
            surface_t1: &surface,
            time_t0_seconds: START_SECONDS,
            time_t1_seconds: START_SECONDS + 3,
        };
        TEST_QUERY_FAULT.set((fault == faults[1]).then_some((0, 1)));
        TEST_REFUSE_NEXT_SUBMISSION.set(fault == faults[2]);
        let mut published = Vec::new();
        for attempt in 0..3 {
            let result =
                pollster::block_on(driver.run_timestep(&met, &ForwardStepForcing::default()));
            if let Some(expected) = fault {
                let error = result.expect_err("the run has failed").to_string();
                assert!(error.contains(expected), "{attempt}: {error}");
            } else {
                result.unwrap();
            }
            let particles = pollster::block_on(driver.test_raw_particles());
            published.push(bytemuck::cast_slice::<_, u8>(&particles).to_vec());
        }
        assert!(published
            .windows(2)
            .all(|pair| (pair[0] == pair[1]) == fault.is_some()));
    }
}
