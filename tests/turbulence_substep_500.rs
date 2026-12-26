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
    encode_langevin_fused_gpu, render_shader_with_workgroup_size, runtime_workgroup_size,
    GpuContext, LangevinFusedDispatchKernel, ParticleBuffers, PblBuffers, WorkgroupKernel,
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
        min_height_m: 0.01,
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
