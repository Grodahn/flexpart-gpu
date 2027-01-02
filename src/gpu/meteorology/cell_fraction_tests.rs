//! Every stored position has a fraction in `[0, 1)` (#538). Required adapter.
//!
//! A step back over a west or south cell edge by at most 2^-25 of a cell leaves a remainder that
//! binary32 rounds to 1.0. The sampler refuses that fraction, and one such lane ended the whole run.
use super::transport_status_tests::with_meteorology;
use super::wind_qualification_tests::{sources, CAPACITY};
use super::*;
use crate::gpu::advection_resident::{
    ResidentAdvectionKernels, ResidentAdvectionStep, ResidentTransportScratch,
    ResidentTransportStatus, PREDICTOR_STATE_REGIONS,
};
use crate::gpu::retirement_records::RetirementRecords;
use crate::gpu::ParticleBuffers;
use crate::particles::{Particle, ParticleInit};
use crate::simulation::timeloop::settling::TransportSettlingRoute;
use crate::simulation::ForwardXDisplacementScaling;
use wgpu::util::DeviceExt;

const NX: i32 = 8;
const NY: i32 = 6;
const HORIZONTAL_EXIT: u32 = 4;
const POLAR_EXIT: u32 = 8;
/// The largest crossing that rounds to 1.0. It is exactly halfway to the next smaller fraction.
const TIE: f32 = 1.0 / (1_u32 << 25) as f32;

#[derive(Clone, Copy, Debug, PartialEq)]
enum Route {
    /// Both stages move the particle from its position at the start of the step.
    Regional,
    /// The corrector starts from the X that the predictor placed (#286).
    StageLocal,
    /// Not reachable in production, because the sampler admits regional grids only.
    Periodic,
}

/// One displacement along one axis, in cells.
#[derive(Clone, Copy, Debug)]
struct Move {
    along_y: bool,
    cell: i32,
    fraction: f32,
    delta: f32,
}

#[derive(Clone, Copy, Debug, PartialEq)]
enum Outcome {
    Placed(i32, u32),
    Exit(u32),
}

fn moves() -> Vec<Move> {
    let crossings = [
        TIE,
        TIE.next_down(),
        TIE.next_up(),
        2.0 * TIE,
        TIE / 2.0,
        TIE / 32.0,
        // WGSL may flush smaller numbers to zero.
        f32::MIN_POSITIVE,
        0.3,
        1.0,
        1.0_f32.next_up(),
        2.0,
        2.0_f32.next_up(),
        2.7,
    ];
    let mut moves = Vec::new();
    for along_y in [false, true] {
        let cells = if along_y { NY } else { NX };
        for cell in [0, 1, 3, cells - 2, cells - 1] {
            for fraction in [0.0, TIE, 2.0 * TIE, 0.25, 0.9, 1.0_f32.next_down()] {
                if cell == cells - 1 && fraction != 0.0 {
                    continue;
                }
                for crossing in crossings {
                    // Over the west or south edge, over the next edge, and plain steps.
                    for delta in [
                        -fraction - crossing,
                        1.0 - fraction + crossing,
                        1.0 - fraction - crossing,
                        -crossing,
                        crossing,
                    ] {
                        moves.push(Move {
                            along_y,
                            cell,
                            fraction,
                            delta,
                        });
                    }
                }
            }
        }
    }
    moves
}

/// The arithmetic of both kernels before #538, in the same binary32 operations.
fn former(step: Move, route: Route) -> Outcome {
    let cells = if step.along_y { NY } else { NX };
    let local = step.fraction + step.delta;
    let (west, east) = (-step.cell as f32, (cells - 1 - step.cell) as f32);
    let periodic = route == Route::Periodic;
    if step.along_y && (local < west || local > east) {
        return Outcome::Exit(if periodic {
            POLAR_EXIT
        } else {
            HORIZONTAL_EXIT
        });
    }
    if !step.along_y && periodic {
        let local = local % NX as f32;
        let cell = (step.cell + local.floor() as i32).rem_euclid(NX);
        return Outcome::Placed(cell, (local - local.floor()).to_bits());
    }
    if !step.along_y && (local < west || local >= east) {
        return Outcome::Exit(HORIZONTAL_EXIT);
    }
    let shift = local.floor();
    Outcome::Placed(step.cell + shift as i32, (local - shift).to_bits())
}

/// The former outcome, except that a fraction of 1.0 is the start of the next cell.
fn expected(step: Move, route: Route) -> Outcome {
    if route == Route::StageLocal && !step.along_y && step.cell == NX - 1 {
        // A predictor that rests on the exclusive east edge has left the domain already.
        return Outcome::Exit(HORIZONTAL_EXIT);
    }
    match former(step, route) {
        Outcome::Placed(cell, bits) if bits == 1.0_f32.to_bits() => {
            let next = cell + 1;
            let wraps = route == Route::Periodic && !step.along_y;
            Outcome::Placed(if wraps { next.rem_euclid(NX) } else { next }, 0)
        }
        outcome => outcome,
    }
}

fn particle(step: Move) -> Particle {
    // The other axis stays in the interior and does not move.
    let (x, y) = if step.along_y {
        ((3, 0.5), (step.cell, step.fraction))
    } else {
        ((step.cell, step.fraction), (2, 0.5))
    };
    Particle::new(&ParticleInit {
        cell_x: x.0,
        cell_y: y.0,
        pos_x: x.1,
        pos_y: y.1,
        pos_z: 100.0,
        mass: [1.0, 0.0, 0.0, 0.0],
        release_point: 0,
        class: 0,
        time: 0,
    })
}

/// Run the production predictor and corrector on declared winds and return the outcome of each.
fn run_kernels(ctx: &GpuContext, moves: &[Move], route: Route) -> [Vec<Outcome>; 2] {
    let lanes = moves.len();
    let capacity = u32::try_from(lanes).unwrap();
    let particles: Vec<Particle> = moves.iter().map(|step| particle(*step)).collect();
    let mut winds = vec![0.0_f32; 6 * lanes];
    for (lane, step) in moves.iter().enumerate() {
        let component = usize::from(step.along_y);
        // The stage-local corrector adds half the wind difference to the placed predictor. A
        // predictor that rests makes its displacement the declared one.
        let stages = if route == Route::StageLocal {
            [0.0, 2.0 * step.delta]
        } else {
            [step.delta; 2]
        };
        for (stage, wind) in stages.into_iter().enumerate() {
            winds[(3 * stage + component) * lanes + lane] = wind;
        }
    }
    let one = 1.0_f32.to_bits();
    let parameters = [
        capacity,
        capacity,
        NX as u32,
        NY as u32,
        one, // time step
        one, // X scale
        one, // Y scale
        2,   // levels
        100.0_f32.to_bits(),
        0,
        1, // forward exits
        u32::from(route == Route::Periodic),
        u32::from(route == Route::StageLocal),
        one, // the cosine at latitude 0 is 1, so the stage-local scale is 1 as well
        0,
        0,
        0,
        RetirementRecords::tag(0).unwrap(),
        0,
        0,
    ];
    let buffer = |contents: &[u8], usage| {
        ctx.device
            .create_buffer_init(&wgpu::util::BufferInitDescriptor {
                label: Some("#538 kernel input"),
                contents,
                usage: usage | wgpu::BufferUsages::COPY_SRC,
            })
    };
    let storage = |contents: &[u8]| buffer(contents, wgpu::BufferUsages::STORAGE);
    let words = |count: usize| storage(bytemuck::cast_slice(&vec![0_u32; count]));
    let population = storage(bytemuck::cast_slice(&particles));
    let winds = storage(bytemuck::cast_slice(&winds));
    let status = words(6 * (lanes + 1) + 1 + 8);
    let queries = words(8 * lanes);
    let heights = storage(bytemuck::cast_slice(&[0.0_f32, 10_000.0]));
    let ready = storage(bytemuck::cast_slice(&[2_u32]));
    let state = words(usize::try_from(PREDICTOR_STATE_REGIONS).unwrap() * lanes);
    let stops = words(lanes);
    let parameters = buffer(
        bytemuck::cast_slice(&parameters),
        wgpu::BufferUsages::UNIFORM,
    );
    let kernels = ResidentAdvectionKernels::new(ctx).unwrap();
    let [predictor, corrector] = kernels.test_position_passes();
    let mut encoder = ctx
        .device
        .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
    predictor.encode(
        ctx,
        &[
            &population,
            &winds,
            &status,
            &queries,
            &heights,
            &ready,
            &state,
            &stops,
            &parameters,
        ],
        capacity,
        &mut encoder,
    );
    corrector.encode(
        ctx,
        &[
            &population,
            &winds,
            &status,
            &heights,
            &ready,
            &state,
            &stops,
            &parameters,
        ],
        capacity,
        &mut encoder,
    );
    ctx.queue.submit(Some(encoder.finish()));
    let read = |buffer: &wgpu::Buffer| -> Vec<u32> {
        let bytes = usize::try_from(buffer.size()).unwrap();
        let bytes =
            pollster::block_on(crate::gpu::download_buffer_bytes(ctx, buffer, bytes)).unwrap();
        bytemuck::cast_slice(&bytes).to_vec()
    };
    let (status, queries, stops) = (read(&status), read(&queries), read(&stops));
    assert_eq!(status[6 * (lanes + 1)], 0, "the corrector refused a lane");
    assert!(
        status[6 * (lanes + 1) + 1..].iter().sum::<u32>() > 0,
        "no pass ran"
    );
    let population = read(&population);
    let final_particles: &[Particle] = bytemuck::cast_slice(&population);
    let outcome = |lane: usize, position: [(i32, u32); 2]| {
        let step: Move = moves[lane];
        let exit = stops[lane] & (HORIZONTAL_EXIT | POLAR_EXIT);
        if exit != 0 {
            return Outcome::Exit(exit);
        }
        let [resting, stored] = if step.along_y {
            position
        } else {
            [position[1], position[0]]
        };
        let start = particle(step);
        let unmoved = if step.along_y {
            (start.cell_x, start.pos_x)
        } else {
            (start.cell_y, start.pos_y)
        };
        assert_eq!(
            resting,
            (unmoved.0, unmoved.1.to_bits()),
            "the resting axis moved"
        );
        Outcome::Placed(stored.0, stored.1)
    };
    let placed = (0..lanes)
        .map(|lane| {
            let query = &queries[8 * lane..][..8];
            outcome(
                lane,
                [
                    (query[0].cast_signed(), query[2]),
                    (query[1].cast_signed(), query[3]),
                ],
            )
        })
        .collect();
    let corrected = final_particles
        .iter()
        .enumerate()
        .map(|(lane, p)| {
            outcome(
                lane,
                [(p.cell_x, p.pos_x.to_bits()), (p.cell_y, p.pos_y.to_bits())],
            )
        })
        .collect();
    [placed, corrected]
}

#[test]
fn test_both_kernels_store_a_fraction_below_one_and_keep_every_other_position() {
    let ctx = pollster::block_on(GpuContext::new()).expect("required WGSL adapter");
    let moves = moves();
    for route in [Route::Regional, Route::StageLocal, Route::Periodic] {
        let [placed, corrected] = run_kernels(&ctx, &moves, route);
        let mut carried = 0;
        for (lane, step) in moves.iter().enumerate() {
            let expected = expected(*step, route);
            assert_eq!(corrected[lane], expected, "{route:?} corrector {step:?}");
            // With a resting predictor, only the corrector gets the declared displacement.
            if route != Route::StageLocal {
                assert_eq!(placed[lane], expected, "{route:?} predictor {step:?}");
            }
            carried += usize::from(expected != former(*step, route));
            let Outcome::Placed(cell, bits) = expected else {
                continue;
            };
            let fraction = f32::from_bits(bits);
            assert!(
                (0.0..1.0).contains(&fraction),
                "{route:?} {step:?}: {fraction}"
            );
            let cells = if step.along_y { NY } else { NX };
            assert!(
                (0..cells).contains(&cell),
                "{route:?} {step:?}: cell {cell}"
            );
            // Independent reference: the same operands in binary64.
            let exact = f64::from(step.cell) + f64::from(step.fraction) + f64::from(step.delta);
            let stored = f64::from(cell) + f64::from(fraction);
            let mut error = (stored - exact).abs();
            if route == Route::Periodic && !step.along_y {
                error = error.min((error - f64::from(NX)).abs());
            }
            let local = f64::from(step.fraction + step.delta).abs().max(1.0);
            let rounding = (local + 0.5) * f64::from(f32::EPSILON) / 2.0;
            assert!(error <= rounding, "{route:?} {step:?}: {error}");
        }
        assert!(
            carried > 0,
            "{route:?}: no crossing reached the rounding case"
        );
    }
}

/// Production sampling after such a crossing, over several steps without a readback.
#[test]
fn test_a_crossing_below_the_resolution_does_not_end_the_run() {
    const STEPS: usize = 4;
    with_meteorology(|driver, owners| {
        let ctx = driver.meteorology_context();
        let (config, releases) = sources();
        let start: Vec<Particle> = (0..CAPACITY as i32)
            .map(|lane| {
                particle(Move {
                    along_y: false,
                    cell: 2 + lane,
                    fraction: 0.0,
                    delta: 0.0,
                })
            })
            .map(|mut particle| {
                (particle.cell_y, particle.pos_y) = (1, 0.0);
                particle
            })
            .collect();
        let population = ParticleBuffers::from_particles(ctx, &start);
        let status = ResidentTransportStatus::new(ctx, CAPACITY).unwrap();
        let records = RetirementRecords::new(ctx, CAPACITY);
        let scratch = ResidentTransportScratch::new(ctx, CAPACITY).unwrap();
        let kernels = ResidentAdvectionKernels::new(ctx).unwrap();
        let settling = TransportSettlingRoute::from_specs(
            ctx,
            config.transport_settling.as_ref().unwrap(),
            &releases,
        )
        .unwrap();
        // The winds are 0.4 to 1.3 m/s eastward and 0.125 m/s northward. These scales make them
        // displacements to the west and south that round to the edge.
        let mut scale = config.velocity_to_grid_scale;
        scale.x_grid_per_meter = -TIE / 2.0;
        scale.y_grid_per_meter = -4.0 * TIE;
        let mut encoder = ctx
            .device
            .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
        let mut last = None;
        for step in 0..STEPS {
            let times = owners
                .bracket()
                .resolve_step_times(START_SECONDS + step as i64, 1)
                .unwrap();
            last = Some(
                ResidentAdvectionStep::encode(
                    ctx,
                    &population,
                    &status,
                    &records,
                    &scratch,
                    step,
                    &settling,
                    owners.fields(),
                    owners.wind_qualification().unwrap(),
                    owners.bracket().horizontal_grid(),
                    [times.current, times.predicted],
                    1.0,
                    true,
                    scale,
                    ForwardXDisplacementScaling::FixedRunScale,
                    &kernels,
                    None,
                    &mut encoder,
                )
                .unwrap(),
            );
        }
        ctx.queue.submit(Some(encoder.finish()));
        let read = |buffer: &wgpu::Buffer| {
            let bytes = usize::try_from(buffer.size()).unwrap();
            pollster::block_on(crate::gpu::download_buffer_bytes(ctx, buffer, bytes)).unwrap()
        };
        let status = read(&last.unwrap().status);
        let status: &[u32] = bytemuck::cast_slice(&status);
        let fatal: Vec<u32> = status
            .iter()
            .step_by(CAPACITY + 1)
            .take(7)
            .copied()
            .collect();
        assert_eq!(fatal, [0; 7]);
        let bytes = read(&population.particle_buffer);
        let after: &[Particle] = bytemuck::cast_slice(&bytes);
        for (before, after) in start.iter().zip(after) {
            assert!(after.is_active());
            assert!(
                after.vel_u > 0.0 && after.vel_v > 0.0,
                "the particle got no wind"
            );
            assert_eq!(
                (
                    after.cell_x,
                    after.pos_x.to_bits(),
                    after.cell_y,
                    after.pos_y.to_bits()
                ),
                (before.cell_x, 0, before.cell_y, 0)
            );
        }
    });
}
