//! Vertical turbulence substep against the unmodified FLEXPART 11.2 routines (#500).
//!
//! The original values come from `fixtures/turbulence/substep-500-v1`, with the cases and the
//! tolerance registered there. Diagnostic sources change only the production text they name; they
//! return a profile, or read prescribed random numbers from the unused mass lanes.
//!
//! The 16 variants that attributed the former differences are in the revision `b7bba46e`.

#[path = "support/gpu_context.rs"]
mod gpu_context;

use std::collections::HashMap;
use std::path::Path;

use flexpart_gpu::gpu::{
    compute_hanna_params_gpu, encode_langevin_fused_gpu, render_shader_with_workgroup_size,
    runtime_workgroup_size, update_particles_turbulence_langevin_gpu, GpuContext,
    LangevinFusedDispatchKernel, ParticleBuffers, PblBuffers, WorkgroupKernel,
};
use flexpart_gpu::particles::{Particle, FLAG_ACTIVE};
use flexpart_gpu::pbl::PblState;
use flexpart_gpu::physics::LangevinStep;

const PRODUCTION: &str = concat!(
    include_str!("../src/shaders/hanna_profiles.wgsl"),
    include_str!("../src/shaders/langevin_update.wgsl"),
    include_str!("../src/shaders/langevin_fused.wgsl"),
);
const FIXTURE: &str = "fixtures/turbulence/substep-500-v1";
const PHILOX_KEY: [u32; 2] = [3_737_180_555, 305_419_896];
/// Registered tolerance: absolute [m/s] and relative.
const TOLERANCE: f64 = 1.0e-4;
/// Registered absolute tolerance of profile values.
const PROFILE_ABSOLUTE: f64 = 1.0e-9;

struct Lane {
    regime: usize,
    start_m: f32,
    w_over_sigw: f32,
}

struct Group {
    id: String,
    substeps: usize,
    dt_seconds: f32,
    rho_gradient: f32,
    lanes: Vec<Lane>,
    /// `[step][lane][substep]`
    noise: Vec<Vec<Vec<f32>>>,
}

struct Cases {
    /// ust, wst, L, h
    regimes: Vec<[f32; 4]>,
    zetas: Vec<f32>,
    groups: Vec<Group>,
}

fn fixture(name: &str) -> String {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join(FIXTURE)
        .join(name);
    std::fs::read_to_string(&path).unwrap_or_else(|error| panic!("{}: {error}", path.display()))
}

fn floats(line: &str) -> Vec<f32> {
    line.split_whitespace()
        .map(|v| v.parse().expect("number"))
        .collect()
}

fn read_cases() -> Cases {
    let input = fixture("input.txt");
    let mut lines = input.lines();
    let mut next = || lines.next().expect("complete input");
    let counts: Vec<usize> = next().split(' ').map(|v| v.parse().unwrap()).collect();
    let regimes = (0..counts[0])
        .map(|_| floats(next()).try_into().unwrap())
        .collect();
    let zetas = floats(next());
    let groups = (0..counts[2])
        .map(|_| {
            let header: Vec<&str> = next().split(' ').collect();
            let count = |i: usize| header[i].parse::<usize>().unwrap();
            let (substeps, steps, lanes) = (count(1), count(2), count(3));
            Group {
                id: header[0].to_string(),
                substeps,
                dt_seconds: header[4].parse().unwrap(),
                rho_gradient: header[5].parse().unwrap(),
                lanes: (0..lanes)
                    .map(|_| {
                        let row = floats(next());
                        Lane {
                            regime: row[0] as usize - 1,
                            start_m: row[1],
                            w_over_sigw: row[2],
                        }
                    })
                    .collect(),
                noise: (0..steps)
                    .map(|_| (0..lanes).map(|_| floats(next())).collect())
                    .collect(),
            }
        })
        .collect();
    Cases {
        regimes,
        zetas,
        groups,
    }
}

/// Original rows by their text key without the values, for example `T short 1 5 4`.
fn read_original() -> HashMap<String, Vec<f64>> {
    fixture("output.txt")
        .lines()
        .map(|line| {
            let fields: Vec<&str> = line.split_whitespace().collect();
            let key = match fields[0] {
                "T" => 5,
                "E" => 4,
                _ => 3,
            };
            let values = fields[key..]
                .iter()
                .map(|v| v.parse().expect("number"))
                .collect();
            (fields[..key].join(" "), values)
        })
        .collect()
}

fn boundary_layer(ctx: &GpuContext, cases: &Cases) -> PblBuffers {
    let mut state = PblState::new(cases.regimes.len(), 1);
    for (index, [ust, wst, ol, h]) in cases.regimes.iter().enumerate() {
        state.ustar[[index, 0]] = *ust;
        state.wstar[[index, 0]] = *wst;
        state.oli[[index, 0]] = 1.0 / ol;
        state.hmix[[index, 0]] = *h;
    }
    PblBuffers::from_state(ctx, &state).expect("boundary layer")
}

fn within(candidate: f64, original: f64, absolute: f64) -> bool {
    let error = (candidate - original).abs();
    error <= absolute || error <= TOLERANCE * candidate.abs().max(original.abs())
}

fn replace(source: &str, count: usize, from: &str, to: &str) -> String {
    assert_eq!(
        source.matches(from).count(),
        count,
        "production source changed: {from}"
    );
    source.replace(from, to)
}

/// Returns the profile of `hanna_short_w` in turb_u, turb_v and turb_w instead of a step.
fn profile_source() -> String {
    let source = PRODUCTION.replace("\r\n", "\n");
    let main = source.find("    // --- Philox RNG ---").expect("anchor");
    let end = source
        .find("    // Only the changed fields.")
        .expect("anchor");
    let body =
        "    hanna_short_w(hanna.ust, hanna.wst, hanna.ol, hanna.h, particle.pos_z,\n        \
                &particle.turb_u, &particle.turb_v, &particle.turb_w);\n";
    // WGSL forbids pointers to struct members as arguments, so copy through local variables.
    let body = replace(
        body,
        1,
        "&particle.turb_u, &particle.turb_v, &particle.turb_w",
        "&a, &b, &c",
    );
    format!(
        "{}    var a: f32; var b: f32; var c: f32;\n{body}    particle.turb_u = a; particle.turb_v = b; particle.turb_w = c;\n{}",
        &source[..main],
        &source[end..]
    )
}

/// The production dispatch objects with the pipeline of a diagnostic source.
fn diagnostic_kernel(ctx: &GpuContext, source: &str) -> LangevinFusedDispatchKernel {
    let mut kernel = LangevinFusedDispatchKernel::new(ctx);
    let size = runtime_workgroup_size(ctx, WorkgroupKernel::Langevin);
    let shader = ctx.load_shader(
        "turbulence_substep_diagnostic",
        &render_shader_with_workgroup_size(source, size),
    );
    kernel.pipeline = ctx.create_compute_pipeline(
        "turbulence_substep_diagnostic",
        &shader,
        "main",
        &[&kernel.bind_group_layout],
    );
    kernel
}

fn particle(cell: usize, z: f32, w: f32) -> Particle {
    let mut particle: Particle = bytemuck::Zeroable::zeroed();
    particle.cell_x = i32::try_from(cell).unwrap();
    particle.pos_z = z;
    particle.turb_w = w;
    particle.flags = FLAG_ACTIVE;
    particle.cbt = 1;
    particle
}

fn run_fused(
    ctx: &GpuContext,
    pbl: &PblBuffers,
    kernel: &LangevinFusedDispatchKernel,
    particles: &[Particle],
    step: LangevinStep,
    counter: [u32; 4],
) -> Vec<Particle> {
    let buffers = ParticleBuffers::from_particles(ctx, particles);
    let mut encoder = ctx
        .device
        .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
    encode_langevin_fused_gpu(
        ctx,
        &buffers,
        pbl,
        step,
        PHILOX_KEY,
        counter,
        kernel,
        &mut encoder,
    )
    .expect("dispatch");
    ctx.queue.submit(Some(encoder.finish()));
    pollster::block_on(buffers.download_particles(ctx)).expect("readback")
}

#[test]
fn test_turbulence_hanna_short_profile_matches_original() {
    let ctx = gpu_context::open().expect("device execution required");
    let cases = read_cases();
    let original = read_original();
    let pbl = boundary_layer(&ctx, &cases);
    let once = LangevinStep {
        dt_seconds: 1.0,
        rho_grad_over_rho: 0.0,
        n_substeps: 1,
    };
    let points: Vec<Particle> = (0..cases.regimes.len())
        .flat_map(|regime| {
            let h = cases.regimes[regime][3];
            cases
                .zetas
                .iter()
                .map(move |zeta| particle(regime, zeta * h, 0.0))
        })
        .collect();
    let kernel = diagnostic_kernel(&ctx, &profile_source());
    let rows = run_fused(&ctx, &pbl, &kernel, &points, once, [0; 4]);

    let mut outside = Vec::new();
    for (index, row) in rows.iter().enumerate() {
        let (regime, height) = (index / cases.zetas.len(), index % cases.zetas.len());
        let expected = &original[&format!("S {} {}", regime + 1, height + 1)][2..];
        let values = [row.turb_u, row.turb_v, row.turb_w].map(f64::from);
        for ((name, value), expected) in ["sigw", "dsigwdz", "tlw"].iter().zip(values).zip(expected)
        {
            if !within(value, *expected, PROFILE_ABSOLUTE) {
                outside.push((*name, regime, height));
            }
        }
    }
    // Two unstable slopes near their zero crossing exceed the registered tolerance (1.8e-4
    // relative), because the exponents are 1/3 and 2/3 instead of 0.33333 and 0.66666.
    assert_eq!(outside, [("dsigwdz", 4, 5), ("dsigwdz", 5, 4)]);
}

/// The production source with prescribed random numbers and a reflection counter in `vel_u`.
fn prescribed_source() -> String {
    let source = PRODUCTION.replace("\r\n", "\n");
    let source = replace(
        &source,
        1,
        "let eta = select_eta_w(sub,\n                eta_w01.x, eta_w01.y, eta_w23.x, eta_w23.y);",
        "let eta = select_eta_w(sub,\n                particle.mass[0], particle.mass[1], particle.mass[2], particle.mass[3]);",
    );
    // Every reflection of the shared source writes the sign -1 into its result.
    let source = replace(&source, 4, ", -1);", ", counted_reflection());");
    let source = replace(
        &source,
        1,
        "particles[particle_id].cbt = particle.cbt;",
        "particles[particle_id].cbt = particle.cbt; particles[particle_id].vel_u = reflections;",
    );
    format!(
        "{source}\nvar<private> reflections: f32 = 0.0;\n\
         fn counted_reflection() -> i32 {{ reflections = reflections + 1.0; return -1; }}\n"
    )
}

fn run_separated(
    ctx: &GpuContext,
    pbl: &PblBuffers,
    particles: &[Particle],
    step: LangevinStep,
    counter: [u32; 4],
) -> Vec<Particle> {
    let buffers = ParticleBuffers::from_particles(ctx, particles);
    let hanna = pollster::block_on(compute_hanna_params_gpu(ctx, &buffers, pbl)).expect("hanna");
    update_particles_turbulence_langevin_gpu(ctx, &buffers, &hanna, step, PHILOX_KEY, counter)
        .expect("dispatch");
    pollster::block_on(buffers.download_particles(ctx)).expect("readback")
}

enum RunPath<'a> {
    Fused(&'a LangevinFusedDispatchKernel),
    Separated,
    /// Prescribed random numbers and a reflection counter instead of the generator.
    Prescribed(&'a LangevinFusedDispatchKernel),
}

/// `[step][lane]`
type Trajectory = Vec<Vec<Particle>>;

fn run_group(
    ctx: &GpuContext,
    pbl: &PblBuffers,
    cases: &Cases,
    index: usize,
    path: &RunPath,
) -> Trajectory {
    let group = &cases.groups[index];
    let mut particles: Vec<Particle> = group
        .lanes
        .iter()
        .map(|lane| particle(lane.regime, lane.start_m, lane.w_over_sigw))
        .collect();
    let settings = LangevinStep {
        dt_seconds: group.dt_seconds,
        rho_grad_over_rho: group.rho_gradient,
        n_substeps: u32::try_from(group.substeps).unwrap(),
    };
    (0..group.noise.len())
        .map(|step| {
            let counter = [
                0,
                u32::try_from(step).unwrap(),
                u32::try_from(index).unwrap(),
                0,
            ];
            particles = match path {
                RunPath::Fused(kernel) => {
                    run_fused(ctx, pbl, kernel, &particles, settings, counter)
                }
                RunPath::Separated => run_separated(ctx, pbl, &particles, settings, counter),
                RunPath::Prescribed(kernel) => {
                    for (particle, noise) in particles.iter_mut().zip(&group.noise[step]) {
                        particle.mass[..noise.len()].copy_from_slice(noise);
                    }
                    run_fused(ctx, pbl, kernel, &particles, settings, counter)
                }
            };
            particles.clone()
        })
        .collect()
}

/// Compares each lane until the original reflects, because reflection belongs to #62.
///
/// Returns the number of compared steps and the largest velocity difference [m/s].
fn compare_with_original(
    cases: &Cases,
    group: &Group,
    original: &HashMap<String, Vec<f64>>,
    result: &Trajectory,
) -> (usize, f64) {
    let (mut compared, mut largest) = (0, 0.0_f64);
    for (lane, start) in group.lanes.iter().enumerate() {
        let h = f64::from(cases.regimes[start.regime][3]);
        let dt_sub = f64::from(group.dt_seconds) / group.substeps as f64;
        for (step, particles) in result.iter().enumerate() {
            let row =
                |sub: usize| &original[&format!("T {} {} {} {sub}", group.id, step + 1, lane + 1)];
            if (1..=group.substeps)
                .map(row)
                .any(|r| r[2] != 1.0 || (r[1] * r[3] * dt_sub).abs() > h)
            {
                break;
            }
            let particle = &particles[lane];
            let expected = row(group.substeps);
            let sigw = original[&format!("E {} {} {}", group.id, step + 1, lane + 1)][0];
            let elapsed = f64::from(group.dt_seconds) * (step + 1) as f64;
            let context = format!("{} step {} lane {}", group.id, step + 1, lane + 1);
            assert_eq!(
                (particle.cbt, particle.vel_u),
                (1, 0.0),
                "reflection only in the candidate: {context}"
            );
            let start = f64::from(start.start_m);
            for (name, value, expected) in [
                (
                    "displacement velocity",
                    (f64::from(particle.pos_z) - start) / elapsed,
                    (expected[0] - start) / elapsed,
                ),
                (
                    "velocity memory",
                    f64::from(particle.turb_w) * sigw,
                    expected[1] * sigw,
                ),
            ] {
                assert!(
                    within(value, expected, TOLERANCE),
                    "{name} of {context}: {value} instead of {expected} m/s"
                );
                largest = largest.max((value - expected).abs());
            }
            compared += 1;
        }
    }
    (compared, largest)
}

#[test]
fn test_turbulence_substep_production_matches_original() {
    let ctx = gpu_context::open().expect("device execution required");
    let cases = read_cases();
    let original = read_original();
    let pbl = boundary_layer(&ctx, &cases);
    let production = LangevinFusedDispatchKernel::new(&ctx);
    let prescribed = diagnostic_kernel(&ctx, &prescribed_source());

    let (mut compared, mut largest) = (0, 0.0_f64);
    for (index, group) in cases.groups.iter().enumerate() {
        let mut paths = vec![RunPath::Prescribed(&prescribed)];
        // The drift group uses two-level numbers that the generator of the kernels cannot draw.
        if group.id != "drift" {
            paths.extend([RunPath::Fused(&production), RunPath::Separated]);
        }
        for path in &paths {
            let result = run_group(&ctx, &pbl, &cases, index, path);
            let (steps, difference) = compare_with_original(&cases, group, &original, &result);
            compared += steps;
            largest = largest.max(difference);
        }
    }
    // 1776 steps with prescribed numbers, and 1488 on each of the two unchanged paths.
    assert_eq!(compared, 1776 + 2 * 1488);
    println!(
        "TURBULENCE-SUBSTEP-500: adapter={:?} backend={:?} software_adapter={} compared_steps={compared} max_difference_m_s={largest:.2e}",
        ctx.adapter_info().name,
        ctx.adapter_info().backend,
        ctx.is_software_adapter()
    );
}
