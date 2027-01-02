//! Gate of the turbulence step and the refusal by its kernels (#113 P6). Required adapter.
//!
//! The values themselves are compared with FLEXPART 11.2 in `pbl_sample_tests.rs`.

use super::*;
use crate::gpu::{
    buffers::wait_for_submitted_work, download_buffer_typed, encode_hanna_params_gpu_with_kernel,
    encode_langevin_fused_gpu,
    encode_update_particles_turbulence_langevin_gpu_with_hanna_output_and_kernel,
    HannaDispatchKernel, HannaParamsOutputBuffer, LangevinDispatchKernel,
    LangevinFusedDispatchKernel,
};
use crate::particles::{Particle, ParticleInit, FLAG_ACTIVE, MAX_SPECIES};
use crate::pbl::PblState;
use crate::physics::LangevinStep;

/// More than one workgroup of the gate, and no multiple of it.
const CAPACITY: usize = 70;
const GATE_WORKGROUPS: u32 = 2;
const SHAPE: (usize, usize) = (6, 5);
const KEY: [u32; 2] = [0xDECA_FBAD, 0x1234_5678];

fn context() -> GpuContext {
    pollster::block_on(GpuContext::new()).expect("#113 requires WGSL execution")
}

fn domain(xlon0: f64, nx: usize) -> GridDomain {
    GridDomain {
        xlon0,
        ylat0: 45.0,
        dx: 1.0,
        dy: 1.0,
        nx,
        ny: SHAPE.1,
    }
}

fn grids(ctx: &GpuContext, shape: (usize, usize)) -> PblBuffers {
    let mut state = PblState::new(shape.0, shape.1);
    state.ustar.fill(0.3);
    state.wstar.fill(1.5);
    state.oli.fill(-0.02);
    state.hmix.fill(900.0);
    PblBuffers::from_state(ctx, &state).unwrap()
}

fn particle(cell_x: i32) -> Particle {
    let mut particle = Particle::new(&ParticleInit {
        cell_x,
        cell_y: 2,
        pos_x: 0.25,
        pos_y: 0.5,
        pos_z: 100.0,
        mass: [1.0; MAX_SPECIES],
        release_point: 0,
        class: 0,
        time: 0,
    });
    (particle.turb_u, particle.turb_v, particle.turb_w) = (0.2, -0.1, 0.3);
    particle
}

fn population() -> Vec<Particle> {
    (0..5).cycle().take(CAPACITY).map(particle).collect()
}

/// Kernels behind the gate.
#[derive(Clone, Copy, Debug)]
enum Path {
    Fused,
    Separated,
}

/// Everything that a step leaves on the device.
struct Outcome {
    permit: Vec<u32>,
    fatal: u32,
    /// The other words of the run status, which only the transport may write.
    other_words: Vec<u32>,
    particles: Vec<Particle>,
}

/// The turbulence of one step, with either set of kernels.
fn encode_turbulence(
    ctx: &GpuContext,
    particles: &ParticleBuffers,
    inputs: &TurbulenceInputs<'_>,
    path: Path,
    encoder: &mut wgpu::CommandEncoder,
) {
    let langevin = LangevinStep {
        n_substeps: 4,
        ..LangevinStep::legacy(10.0, 0.0)
    };
    match path {
        Path::Fused => {
            let kernel = LangevinFusedDispatchKernel::new(ctx);
            encode_langevin_fused_gpu(
                ctx, particles, inputs, langevin, KEY, [0; 4], &kernel, encoder,
            )
            .unwrap();
        }
        Path::Separated => {
            let hanna = HannaParamsOutputBuffer::new(ctx, CAPACITY).unwrap();
            encode_hanna_params_gpu_with_kernel(
                ctx,
                particles,
                inputs,
                &hanna,
                &HannaDispatchKernel::new(ctx),
                encoder,
            )
            .unwrap();
            encode_update_particles_turbulence_langevin_gpu_with_hanna_output_and_kernel(
                ctx,
                particles,
                &hanna,
                langevin,
                KEY,
                [0; 4],
                &LangevinDispatchKernel::new(ctx),
                encoder,
            )
            .unwrap();
        }
    }
}

/// Sampler, gate and turbulence for the first `active` slots.
fn step(ctx: &GpuContext, start: &[Particle], active: usize, path: Path) -> Outcome {
    let sampling =
        TurbulenceSampling::new(ctx, &host_grid(&domain(5.0, SHAPE.0)), CAPACITY, [false; 2])
            .expect("lanes of the test");
    let run = ResidentTransportStatus::new(ctx, CAPACITY).unwrap();
    let mut particles = ParticleBuffers::from_particles(ctx, start);
    particles.set_dispatch_count(active);
    let pbl = grids(ctx, SHAPE);
    let mut encoder = ctx.device.create_command_encoder(&Default::default());
    sampling
        .encode(
            ctx,
            &particles,
            &PblSource::StepTime(&pbl),
            LaneFields::default(),
            &run,
            &mut encoder,
        )
        .unwrap();
    let inputs = sampling.inputs(&run).unwrap();
    assert_eq!(inputs.gate_workgroups(), GATE_WORKGROUPS);
    // Without canonical winds the particles keep their pair, and no lanes exist for it (#757).
    assert_eq!(inputs.pair_stride(), 0);
    assert_eq!(sampling.test_wind().winds().size(), WORD_BYTES);
    encode_turbulence(ctx, &particles, &inputs, path, &mut encoder);
    ctx.submit(encoder.finish()).unwrap();
    wait_for_submitted_work(ctx).unwrap();
    let words = |buffer: &wgpu::Buffer| -> Vec<u32> {
        let count = usize::try_from(buffer.size() / WORD_BYTES).unwrap();
        pollster::block_on(download_buffer_typed(ctx, buffer, count, "words")).unwrap()
    };
    let mut other_words = words(run.buffer());
    let fatal = other_words.remove(fatal_word(u32::try_from(CAPACITY).unwrap()) as usize);
    Outcome {
        permit: words(sampling.test_permit()),
        fatal,
        other_words,
        particles: pollster::block_on(particles.download_particles(ctx)).unwrap(),
    }
}

fn bytes(particle: &Particle) -> &[u8] {
    bytemuck::bytes_of(particle)
}

#[test]
fn test_turbulence_sampling_new_returns_gate_device_error() {
    use crate::gpu::error_scopes::DeviceErrorScopes;

    let ctx = context();
    let grid = host_grid(&domain(10.0, SHAPE.0));
    // The gate pipeline requests main. Rename it only in the shader passed by this test.
    TEST_GATE_RULE.set(Some(("fn main(", "fn renamed_main(")));
    let outer = DeviceErrorScopes::open(&ctx.device);
    let result = TurbulenceSampling::new(&ctx, &grid, CAPACITY, [false; 2]);
    let outer_errors = outer.close();

    let Err(MeteorologyCompositionError::ResidentDevice(error)) = result else {
        panic!("expected a scoped gate pipeline error");
    };
    assert!(error.contains("PBL sample gate"), "{error}");
    assert!(outer_errors.is_empty(), "{outer_errors:?}");
}

/// Particles without a part in the step may hold anything and raise nothing.
#[test]
fn test_turbulence_gate_ignores_slots_that_take_no_part() {
    let ctx = context();
    let mut start = population();
    // An ended particle, and one behind the released slots.
    for slot in [3, 66] {
        start[slot].pos_x = f32::NAN;
        start[slot].cell_x = -40;
        start[slot].deactivate();
    }
    // An active flag behind the prefix, for example of a slot before its release.
    let mut outside = population();
    outside[5].pos_x = f32::NAN;
    for path in [Path::Fused, Path::Separated] {
        for (start, active) in [(&start, CAPACITY), (&outside, 5), (&outside, 0)] {
            let done = step(&ctx, start, active, path);
            let label = format!("{path:?}, {active} slots");
            // The gate always covers all slots, so also a step without particles is confirmed.
            assert_eq!(done.permit, [GATE_WORKGROUPS, 0], "{label}");
            assert_eq!(done.fatal, 0, "{label}");
            assert!(done.other_words.iter().all(|word| *word == 0), "{label}");
            for (slot, (before, after)) in start.iter().zip(&done.particles).enumerate() {
                let takes_part = slot < active && before.is_active();
                assert_eq!(
                    bytes(before) != bytes(after),
                    takes_part,
                    "{label}, slot {slot}"
                );
            }
        }
    }
}

/// One bad lane stops the turbulence of all particles and is marked in the run.
#[test]
fn test_turbulence_gate_refuses_whole_step_for_one_lane() {
    let ctx = context();
    for path in [Path::Fused, Path::Separated] {
        for bad in [0, 63, 64, CAPACITY - 1] {
            let mut start = population();
            start[bad].cell_x = i32::try_from(SHAPE.0).unwrap();
            let done = step(&ctx, &start, CAPACITY, path);
            let label = format!("{path:?}, slot {bad}");
            assert_eq!(done.permit, [GATE_WORKGROUPS, 1], "{label}");
            assert_eq!(done.fatal, 1, "{label}");
            assert!(done.other_words.iter().all(|word| *word == 0), "{label}");
            for (slot, (before, after)) in start.iter().zip(&done.particles).enumerate() {
                let mut expected = *before;
                // The shared word of the lanes makes every active lane unusable.
                expected.flags &= !FLAG_ACTIVE;
                assert_eq!(bytes(&expected), bytes(after), "{label}, slot {slot}");
            }
        }
    }
}

/// A gate that did not run, or not completely, is no permit.
#[test]
fn test_turbulence_kernels_refuse_without_complete_gate() {
    let ctx = context();
    let start = population();
    for path in [Path::Fused, Path::Separated] {
        for (lanes, finished) in [(0, 0), (64, 1)] {
            TEST_GATE_LANES.set(Some(lanes));
            let done = step(&ctx, &start, CAPACITY, path);
            let label = format!("{path:?}, {finished} workgroups");
            assert_eq!(done.permit, [finished, 0], "{label}");
            assert_eq!(done.fatal, 1, "{label}");
            for (before, after) in start.iter().zip(&done.particles) {
                assert_eq!(bytes(before), bytes(after), "{label}");
            }
        }
    }
}

/// The verdict of a path without a device audit is final.
#[test]
fn test_turbulence_verdict_stays_refused() {
    let ctx = context();
    let grid = host_grid(&domain(5.0, SHAPE.0));
    let sampling = TurbulenceSampling::new(&ctx, &grid, CAPACITY, [false; 2]).unwrap();
    let run = ResidentTransportStatus::new(&ctx, CAPACITY).unwrap();
    let pbl = grids(&ctx, SHAPE);
    let submit = |start: &[Particle]| {
        let particles = ParticleBuffers::from_particles(&ctx, start);
        let mut encoder = ctx.device.create_command_encoder(&Default::default());
        let source = PblSource::StepTime(&pbl);
        sampling
            .encode(
                &ctx,
                &particles,
                &source,
                LaneFields::default(),
                &run,
                &mut encoder,
            )
            .unwrap();
        sampling.encode_verdict(&run, &mut encoder);
        ctx.submit(encoder.finish()).unwrap();
        wait_for_submitted_work(&ctx).unwrap();
        assert!(sampling.has_open_verdict());
        sampling.has_refused_step(&ctx).unwrap()
    };
    let good = population();
    let mut bad = population();
    bad[7].cell_x = -1;
    assert!(!sampling.has_refused_step(&ctx).unwrap(), "no step yet");
    assert!(!submit(&good));
    assert!(submit(&bad));
    assert!(sampling.has_refused_step(&ctx).unwrap(), "no new verdict");
    assert!(submit(&good), "a later step of the same run");
}

/// Neither a full circle nor a domain across the end of its longitude range is read without wrap.
#[test]
fn test_turbulence_host_grid_is_never_sampled_without_its_wrap() {
    let ctx = context();
    let run = ResidentTransportStatus::new(&ctx, 1).unwrap();
    let particles = ParticleBuffers::from_particles(&ctx, &[particle(1)]);
    let sample = |xlon0: f64, nx: usize| {
        let grid = host_grid(&domain(xlon0, nx));
        let sampling = TurbulenceSampling::new(&ctx, &grid, 1, [false; 2])?;
        let mut encoder = ctx.device.create_command_encoder(&Default::default());
        let pbl = grids(&ctx, (nx, SHAPE.1));
        let source = PblSource::StepTime(&pbl);
        sampling.encode(
            &ctx,
            &particles,
            &source,
            LaneFields::default(),
            &run,
            &mut encoder,
        )
    };
    // The full circle in both conventions.
    for xlon0 in [0.0, -180.0] {
        let error = sample(xlon0, 360).expect_err("full circle");
        assert!(
            matches!(error, MeteorologyCompositionError::Unsupported(_)),
            "{error}"
        );
    }
    // More than a circle, across 360 degrees, across -180 degrees, and across both conventions.
    for (xlon0, nx) in [(0.0, 361), (350.0, 20), (-190.0, 20), (-10.0, 200)] {
        assert!(sample(xlon0, nx).is_err(), "{nx} columns from {xlon0}");
    }
    // Across the date line the index of the columns still rises to the east, so nothing wraps.
    let across = host_grid(&domain(170.0, 40));
    assert_eq!(across.longitude_domain, LongitudeDomain::ZeroTo360);
    sample(170.0, 40).unwrap();
    sample(5.0, 40).unwrap();
}

/// Samples of another device, population or grid are refused before anything is submitted.
#[test]
fn test_turbulence_sampling_refuses_foreign_resources() {
    let (ctx, other) = (context(), context());
    let grid = host_grid(&domain(5.0, SHAPE.0));
    let sampling = TurbulenceSampling::new(&ctx, &grid, CAPACITY, [false; 2]).unwrap();
    let run = ResidentTransportStatus::new(&ctx, CAPACITY).unwrap();
    let short_run = ResidentTransportStatus::new(&ctx, CAPACITY - 1).unwrap();
    let (own, foreign) = (grids(&ctx, SHAPE), grids(&other, SHAPE));
    let transposed = grids(&ctx, (SHAPE.1, SHAPE.0));
    let start = population();
    let particles = ParticleBuffers::from_particles(&ctx, &start);
    let short = ParticleBuffers::from_particles(&ctx, &start[1..]);
    let foreign_particles = ParticleBuffers::from_particles(&other, &start);
    let encode = |ctx: &GpuContext, particles, grids, run| {
        let mut encoder = ctx.device.create_command_encoder(&Default::default());
        let source = PblSource::StepTime(grids);
        sampling.encode(
            ctx,
            particles,
            &source,
            LaneFields::default(),
            run,
            &mut encoder,
        )
    };
    encode(&ctx, &particles, &own, &run).unwrap();
    assert!(encode(&other, &particles, &own, &run).is_err());
    assert!(encode(&ctx, &foreign_particles, &own, &run).is_err());
    assert!(encode(&ctx, &short, &own, &run).is_err());
    assert!(encode(&ctx, &particles, &own, &short_run).is_err());
    assert!(encode(&ctx, &particles, &foreign, &run).is_err());
    assert!(encode(&ctx, &particles, &transposed, &run).is_err());
    assert!(sampling.inputs(&short_run).is_err());
}

/// A turbulent velocity that is not finite fails the run and is never replaced by zero (#668). Above
/// the mixing height, too, where the kernels would not use it (#642).
#[test]
fn test_turbulence_kernels_refuse_a_nonfinite_velocity() {
    const BAD: usize = 7;
    let ctx = context();
    let cases = [Path::Fused, Path::Separated]
        .into_iter()
        .flat_map(|path| [100.0, 1_000.0].map(|height_m| (path, height_m)));
    for (path, height_m) in cases {
        for component in 0..3 {
            for value in [f32::NAN, f32::INFINITY, f32::NEG_INFINITY] {
                let mut start = population();
                let particle = &mut start[BAD];
                particle.pos_z = height_m;
                *[
                    &mut particle.turb_u,
                    &mut particle.turb_v,
                    &mut particle.turb_w,
                ][component] = value;
                let done = step(&ctx, &start, CAPACITY, path);
                let label = format!("{path:?}, {height_m} m, velocity {component} = {value}");
                // The boundary-layer values are valid, so the kernel itself raises the error.
                assert_eq!(done.permit, [GATE_WORKGROUPS, 0], "{label}");
                assert_eq!(done.fatal, 1, "{label}");
                assert!(done.other_words.iter().all(|word| *word == 0), "{label}");
                assert_eq!(bytes(&start[BAD]), bytes(&done.particles[BAD]), "{label}");
            }
        }
    }
}

/// An overflow of finite values also fails the run, in either stage that finds it (#668).
#[test]
fn test_turbulence_kernels_do_not_hide_an_overflow() {
    const BAD: usize = 7;
    let ctx = context();
    let mut start = population();
    start[BAD].turb_w = 3.0e38;
    let fused = step(&ctx, &start, CAPACITY, Path::Fused);
    assert_eq!(fused.fatal, 1);
    assert_eq!(bytes(&start[BAD]), bytes(&fused.particles[BAD]));
    let separated = step(&ctx, &start, CAPACITY, Path::Separated);
    assert_eq!(separated.fatal, 1);
    assert!(separated.other_words.iter().all(|word| *word == 0));
    assert!(
        !separated.particles[BAD].pos_z.is_finite(),
        "stored as it is"
    );
    let others = separated.particles.iter().enumerate();
    assert!(others
        .filter(|(slot, _)| *slot != BAD)
        .all(|(_, p)| p.pos_z.is_finite()));
}

/// The kernels take the velocities that the gate kept, not those of the transport in the particles, and give
/// them back to every slot of the dispatch, also to an ended particle (#757). The gate keeps w/sigw only of
/// a particle that started above the layer, and nobody else may read that word (#643).
#[test]
fn test_turbulence_kernels_restore_the_kept_velocities() {
    const ENDED: usize = 7;
    const SAMPLED_WIND_M_S: f32 = 55.0;
    let ctx = context();
    let starts_above = |slot: usize| slot.is_multiple_of(2);
    let layers: Vec<_> = (0..CAPACITY)
        .map(|slot| {
            [
                0.4,
                0.8,
                -0.01,
                if starts_above(slot) { -900.0 } else { 900.0 },
            ]
        })
        .collect();
    let mut own = population();
    for (slot, particle) in (0u16..).zip(&mut own) {
        [particle.turb_u, particle.turb_v] = [0.5 + f32::from(slot), -0.25 * f32::from(slot)];
    }
    own[ENDED].deactivate();
    let mut kept: Vec<_> = own.iter().map(|p| [p.turb_u, p.turb_v, p.turb_w]).collect();
    let mut turned = own.clone();
    for (slot, particle) in turned.iter_mut().enumerate() {
        [particle.turb_u, particle.turb_v] = [-particle.turb_v, 99.0];
        if starts_above(slot) {
            particle.turb_w = 7.0;
        } else {
            kept[slot][2] = SAMPLED_WIND_M_S;
        }
    }
    for path in [Path::Fused, Path::Separated] {
        let run = |start: &[Particle], lanes: &PrescribedPblSamples| {
            let particles = ParticleBuffers::from_particles(&ctx, start);
            let mut encoder = ctx
                .device
                .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
            encode_turbulence(&ctx, &particles, &lanes.inputs(), path, &mut encoder);
            ctx.submit(encoder.finish()).unwrap();
            pollster::block_on(particles.download_particles(&ctx)).unwrap()
        };
        let plain = PrescribedPblSamples::new(&ctx, &layers);
        let lanes = PrescribedPblSamples::new(&ctx, &layers).with_kept_velocities(&ctx, &kept);
        let expected = run(&own, &plain);
        let found = run(&turned, &lanes);
        let unrestored = run(&turned, &plain);
        for slot in 0..CAPACITY {
            let label = format!("{path:?}, slot {slot}");
            assert_eq!(bytes(&expected[slot]), bytes(&found[slot]), "{label}");
            assert_ne!(bytes(&expected[slot]), bytes(&unrestored[slot]), "{label}");
        }
        assert_eq!(bytes(&own[ENDED]), bytes(&found[ENDED]), "{path:?}");
    }
}
