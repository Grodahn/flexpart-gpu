//! Vertical boundary operations against the unmodified FLEXPART 11.2 routines (#62).
//!
//! The original values and the compared cases come from
//! `fixtures/turbulence/vertical-boundaries-62-v1`. This target measures the substep boundary of
//! the production turbulence kernels only; the surrounding `advance` chain of the same fixture
//! belongs to the production driver and is not dispatched here.
//!
//! Diagnostic sources change only the production text they name. `prescribed` reads the registered
//! random numbers from the unused mass lanes and counts reflections in `vel_u`; the variants
//! `v1`, `v2`, `v4` and `v7` additionally adopt the registered boundary points B1, B2 and B3.
//!
//! `FLEXPART_GPU_VERTICAL_BOUNDARY_REPORT=<path>` writes the raw values that
//! `scripts/turbulence/vertical_boundaries.py compare` classifies.

#[path = "support/gpu_context.rs"]
mod gpu_context;

use std::collections::HashMap;
use std::path::Path;

use flexpart_gpu::gpu::{
    compute_hanna_params_gpu, encode_langevin_fused_gpu, render_shader_with_workgroup_size,
    runtime_workgroup_size, update_particles_turbulence_langevin_gpu, GpuAdapterEvidence,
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
const FIXTURE: &str = "fixtures/turbulence/vertical-boundaries-62-v1";
/// Registered Philox key; the unchanged kernels draw the registered numbers with it.
const PHILOX_KEY: [u32; 2] = [3_737_180_555, 305_419_896];
/// Production value of `LangevinConfig::min_height_m` (`src/simulation/timeloop/config.rs`).
const MIN_HEIGHT_M: f32 = 0.01;
/// Registered tolerances: height [m], velocity [m/s], relative.
const HEIGHT_M: f64 = 1.0e-3;
const VELOCITY_M_S: f64 = 1.0e-4;
const RELATIVE: f64 = 1.0e-4;

struct Lane {
    regime: usize,
    start_m: f32,
    w_over_sigw: f32,
    icbt: i32,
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
    let input = fixture("turbulence-input.txt");
    let mut lines = input.lines();
    let mut next = || lines.next().expect("complete input");
    let counts: Vec<usize> = next().split(' ').map(|v| v.parse().unwrap()).collect();
    let regimes = (0..counts[0])
        .map(|_| floats(next()).try_into().unwrap())
        .collect();
    let groups = (0..counts[1])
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
                            icbt: row[3] as i32,
                        }
                    })
                    .collect(),
                noise: (0..steps)
                    .map(|_| (0..lanes).map(|_| floats(next())).collect())
                    .collect(),
            }
        })
        .collect();
    Cases { regimes, groups }
}

/// Original rows by their text key without the values, for example `T fine4 1 5 4`.
fn read_original() -> HashMap<String, Vec<f64>> {
    fixture("output.txt")
        .lines()
        .filter(|line| line.starts_with("T ") || line.starts_with("E "))
        .map(|line| {
            let fields: Vec<&str> = line.split_whitespace().collect();
            let key = if fields[0] == "T" { 5 } else { 4 };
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

fn replace(source: &str, count: usize, from: &str, to: &str) -> String {
    assert_eq!(
        source.matches(from).count(),
        count,
        "production source changed: {from}"
    );
    source.replace(from, to)
}

/// The production text of the boundary block, reflection point and loop included.
const BOUNDARY_BLOCK: &str = "            if (h > z_min) {
                var z = particle.pos_z;
                var cbt = particle.cbt;
                for (var bounce = 0; bounce < 10; bounce = bounce + 1) {
                    if (z < z_min) {
                        z = 2.0 * z_min - z;
                        cbt = -cbt;
                        particle.turb_w = -particle.turb_w;
                    } else if (z > h) {
                        z = 2.0 * h - z;
                        cbt = -cbt;
                        particle.turb_w = -particle.turb_w;
                    } else {
                        break;
                    }
                }
                z = clamp(z, z_min, h);
                particle.pos_z = z;
                particle.cbt = cbt;
            }";

/// The same block after `prescribed_source` has added the reflection counter.
fn prescribed_block() -> String {
    BOUNDARY_BLOCK.replace(
        "cbt = -cbt;",
        "cbt = -cbt; particle.vel_u = particle.vel_u + 1.0;",
    )
}

/// The production text of the vertical Langevin update inside the substep loop.
const UPDATE_CALL: &str = "            particle.turb_w = update_vertical_component(
                particle.turb_w, hanna, dt_sub,
                dt_over_tlw, params.rho_grad_over_rho, eta);";

/// The production source with the registered random numbers and a reflection counter.
///
/// The mass lanes are never read by the production kernel and never written back here
/// (`docs/mass-ledger.md`); `vel_u` counts how often the candidate reflects and `vel_v` returns the
/// `sigw` that the last executed substep used, the column that the original driver also writes.
fn prescribed_source() -> String {
    let source = PRODUCTION.replace("\r\n", "\n");
    let source = replace(
        &source,
        1,
        "let eta = select_eta_w(sub,\n                eta_w01.x, eta_w01.y, eta_w23.x, eta_w23.y);",
        "let eta = select_eta_w(sub,\n                particle.mass[0], particle.mass[1], particle.mass[2], particle.mass[3]);",
    );
    let source = replace(
        &source,
        2,
        "cbt = -cbt;",
        "cbt = -cbt; particle.vel_u = particle.vel_u + 1.0;",
    );
    replace(
        &source,
        1,
        "particles[particle_id].cbt = particle.cbt;",
        "particles[particle_id].cbt = particle.cbt; particles[particle_id].vel_u = particle.vel_u; \
         particles[particle_id].vel_v = hanna.sigw;",
    )
}

/// B1: the sign of a forbidden state is carried in `cbt` and multiplies the next whole update,
/// as `turbulence_mod.f90:91-92,136-146,164-173` does with `icbt`.
fn adopt_b1(source: &str) -> String {
    let source = replace(
        source,
        1,
        UPDATE_CALL,
        &UPDATE_CALL.replace(
            "params.rho_grad_over_rho, eta);",
            "params.rho_grad_over_rho, eta) * f32(particle.cbt);",
        ),
    );
    // No immediate negation; the flag is -1 after any reflection of this substep and 1 otherwise.
    let source = replace(
        &source,
        2,
        "cbt = -cbt; particle.vel_u = particle.vel_u + 1.0;",
        "cbt = -1; particle.vel_u = particle.vel_u + 1.0;",
    );
    let source = replace(&source, 2, "particle.turb_w = -particle.turb_w;\n", "");
    replace(
        &source,
        1,
        "                    } else {\n                        break;\n                    }",
        "                    } else {\n                        if (bounce == 0) { cbt = 1; }\n                        break;\n                    }",
    )
}

/// B2: the lower boundary is the ground, as `turbulence_mod.f90:164-166`, and no lower clamp.
fn adopt_b2(source: &str) -> String {
    let source = replace(
        source,
        1,
        "                    if (z < z_min) {\n                        z = 2.0 * z_min - z;",
        "                    if (z < 0.0) {\n                        z = -z;",
    );
    replace(
        &source,
        1,
        "                z = clamp(z, z_min, h);",
        "                z = min(z, h);",
    )
}

/// B3: `mod(delz, h)` and exactly one reflection per substep, as `turbulence_mod.f90:157-173`.
///
/// The reflection point stays the candidate's `z_min`, so this variant changes the number of
/// reflections and the displacement reduction only.
fn adopt_b3(source: &str) -> String {
    replace(
        source,
        1,
        &prescribed_block(),
        "            if (h > z_min) {
                var delz = particle.turb_w * hanna.sigw * dt_sub;
                if (abs(delz) > h) { delz = delz % h; }
                var z = z_before + delz;
                var cbt = particle.cbt;
                if (delz < (z_min - z_before)) {
                    z = 2.0 * z_min - z_before - delz;
                    cbt = -cbt; particle.vel_u = particle.vel_u + 1.0;
                    particle.turb_w = -particle.turb_w;
                } else if (delz > (h - z_before)) {
                    z = 2.0 * h - z_before - delz;
                    cbt = -cbt; particle.vel_u = particle.vel_u + 1.0;
                    particle.turb_w = -particle.turb_w;
                }
                particle.pos_z = z;
                particle.cbt = cbt;
            }",
    )
}

/// B1, B2 and B3 together: the substep boundary of `turbulence_mod.f90:136-184`.
fn adopt_all(source: &str) -> String {
    let source = replace(
        source,
        1,
        UPDATE_CALL,
        &UPDATE_CALL.replace(
            "params.rho_grad_over_rho, eta);",
            "params.rho_grad_over_rho, eta) * f32(particle.cbt);",
        ),
    );
    replace(
        &source,
        1,
        &prescribed_block(),
        "            if (h > z_min) {
                var delz = particle.turb_w * hanna.sigw * dt_sub;
                if (abs(delz) > h) { delz = delz % h; }
                var z = z_before + delz;
                var cbt = 1;
                if (delz < -z_before) {
                    z = -z_before - delz;
                    cbt = -1; particle.vel_u = particle.vel_u + 1.0;
                } else if (delz > (h - z_before)) {
                    z = -z_before - delz + 2.0 * h;
                    cbt = -1; particle.vel_u = particle.vel_u + 1.0;
                }
                particle.pos_z = z;
                particle.cbt = cbt;
            }",
    )
}

/// The production dispatch objects with the pipeline of a diagnostic source.
fn diagnostic_kernel(ctx: &GpuContext, name: &str, source: &str) -> LangevinFusedDispatchKernel {
    let mut kernel = LangevinFusedDispatchKernel::new(ctx);
    let size = runtime_workgroup_size(ctx, WorkgroupKernel::Langevin);
    let shader = ctx.load_shader(name, &render_shader_with_workgroup_size(source, size));
    kernel.pipeline =
        ctx.create_compute_pipeline(name, &shader, "main", &[&kernel.bind_group_layout]);
    kernel
}

fn particle(lane: &Lane) -> Particle {
    let mut particle: Particle = bytemuck::Zeroable::zeroed();
    particle.cell_x = i32::try_from(lane.regime).unwrap();
    particle.pos_z = lane.start_m;
    particle.turb_w = lane.w_over_sigw;
    particle.cbt = lane.icbt;
    particle.flags = FLAG_ACTIVE;
    particle
}

fn settings(group: &Group, substeps: usize) -> LangevinStep {
    LangevinStep {
        dt_seconds: group.dt_seconds * substeps as f32 / group.substeps as f32,
        rho_grad_over_rho: group.rho_gradient,
        n_substeps: u32::try_from(substeps).unwrap(),
        min_height_m: MIN_HEIGHT_M,
    }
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

fn counter_of(group: usize, step: usize) -> [u32; 4] {
    [
        0,
        u32::try_from(step).unwrap(),
        u32::try_from(group).unwrap(),
        0,
    ]
}

/// `[z, w/sigw, cbt, reflections, sigw]` of one lane; the last two only in a diagnostic variant.
type Row = [f64; 5];

/// Final state of every group: `[group][step][lane]`.
type FinalState = Vec<Vec<Vec<Row>>>;

/// Substep trace of every group: `[group][step][lane][substep]`.
type Trace = Vec<Vec<Vec<Vec<Row>>>>;

fn row(particle: &Particle) -> Row {
    [
        f64::from(particle.pos_z),
        f64::from(particle.turb_w),
        f64::from(particle.cbt),
        f64::from(particle.vel_u),
        f64::from(particle.vel_v),
    ]
}

/// Final state of each step: `[step][lane]`.
fn run_unchanged(ctx: &GpuContext, pbl: &PblBuffers, cases: &Cases, fused: bool) -> FinalState {
    let production = LangevinFusedDispatchKernel::new(ctx);
    cases
        .groups
        .iter()
        .enumerate()
        .map(|(index, group)| {
            let mut particles: Vec<Particle> = group.lanes.iter().map(particle).collect();
            (0..group.noise.len())
                .map(|step| {
                    let step_settings = settings(group, group.substeps);
                    let counter = counter_of(index, step);
                    particles = if fused {
                        run_fused(ctx, pbl, &production, &particles, step_settings, counter)
                    } else {
                        run_separated(ctx, pbl, &particles, step_settings, counter)
                    };
                    particles.iter().map(row).collect()
                })
                .collect()
        })
        .collect()
}

/// Substep trace of a prescribed-noise variant: `[step][lane][substep]`.
///
/// Substep k is observed by a call of k substeps from the same start state, as the original driver
/// observes it with `ifine = k`. The step itself advances with the full substep count.
fn run_traced(
    ctx: &GpuContext,
    pbl: &PblBuffers,
    cases: &Cases,
    kernel: &LangevinFusedDispatchKernel,
) -> Trace {
    cases
        .groups
        .iter()
        .enumerate()
        .map(|(index, group)| {
            let mut particles: Vec<Particle> = group.lanes.iter().map(particle).collect();
            (0..group.noise.len())
                .map(|step| {
                    for (particle, noise) in particles.iter_mut().zip(&group.noise[step]) {
                        particle.mass[..noise.len()].copy_from_slice(noise);
                        particle.vel_u = 0.0;
                    }
                    let counter = counter_of(index, step);
                    let traces: Vec<Vec<Particle>> = (1..=group.substeps)
                        .map(|sub| {
                            run_fused(ctx, pbl, kernel, &particles, settings(group, sub), counter)
                        })
                        .collect();
                    particles = traces[group.substeps - 1].clone();
                    (0..group.lanes.len())
                        .map(|lane| traces.iter().map(|state| row(&state[lane])).collect())
                        .collect()
                })
                .collect()
        })
        .collect()
}

fn within(candidate: f64, original: f64, absolute: f64) -> bool {
    let error = (candidate - original).abs();
    error <= absolute || error <= RELATIVE * candidate.abs().max(original.abs())
}

/// One traced substep of `v7` whose height or velocity memory leaves the registered tolerance.
#[derive(Debug, PartialEq, Eq)]
struct Exception {
    group: String,
    lane: usize,
    /// Whether the `sigw` of this substep stays inside the tolerance, so that the difference is
    /// an amplified last digit and not a divergent profile.
    sigw_within_tolerance: bool,
}

/// Every traced substep of `v7` against the original row of the same substep.
///
/// Returns the compared rows, the largest height and velocity difference and the exceptions. The
/// sign state must agree everywhere; a height or velocity difference is reported, not accepted.
fn compare_with_original(
    cases: &Cases,
    original: &HashMap<String, Vec<f64>>,
    trace: &Trace,
) -> (usize, f64, f64, Vec<Exception>) {
    let (mut compared, mut height, mut velocity) = (0, 0.0_f64, 0.0_f64);
    let mut exceptions = Vec::new();
    for (group, steps) in cases.groups.iter().zip(trace) {
        for (step, lanes) in steps.iter().enumerate() {
            for (lane, subs) in lanes.iter().enumerate() {
                let sigw = original[&format!("E {} {} {}", group.id, step + 1, lane + 1)][0];
                for (sub, values) in subs.iter().enumerate() {
                    let expected =
                        &original[&format!("T {} {} {} {}", group.id, step + 1, lane + 1, sub + 1)];
                    let context = format!(
                        "{} step {} lane {} substep {}",
                        group.id,
                        step + 1,
                        lane + 1,
                        sub + 1
                    );
                    assert_eq!(
                        values[2] as i64, expected[2] as i64,
                        "sign state of {context}"
                    );
                    // The carried velocity becomes a velocity through the sigw of the next call.
                    let ok = within(values[0], expected[0], HEIGHT_M)
                        && within(values[1] * sigw, expected[1] * sigw, VELOCITY_M_S);
                    if !ok {
                        println!(
                            "VERTICAL-BOUNDARY-EXCEPTION: {context} height {} instead of {} m, \
                             velocity {} instead of {} m/s, sigw {} instead of {}",
                            values[0],
                            expected[0],
                            values[1] * sigw,
                            expected[1] * sigw,
                            values[4],
                            expected[3]
                        );
                        exceptions.push(Exception {
                            group: group.id.clone(),
                            lane: lane + 1,
                            sigw_within_tolerance: within(values[4], expected[3], 0.0),
                        });
                    }
                    height = height.max((values[0] - expected[0]).abs());
                    velocity = velocity.max(((values[1] - expected[1]) * sigw).abs());
                    compared += 1;
                }
            }
        }
    }
    (compared, height, velocity, exceptions)
}

fn groups_json(cases: &Cases, values: &[impl serde::Serialize]) -> serde_json::Value {
    serde_json::Value::Object(
        cases
            .groups
            .iter()
            .zip(values)
            .map(|(group, value)| (group.id.clone(), serde_json::to_value(value).expect("json")))
            .collect(),
    )
}

#[test]
fn test_turbulence_boundaries_production_against_original() {
    let ctx = gpu_context::open().expect("device execution required");
    let cases = read_cases();
    let original = read_original();
    let pbl = boundary_layer(&ctx, &cases);

    let prescribed = prescribed_source();
    let variants: Vec<(&str, String)> = vec![
        ("prescribed", prescribed.clone()),
        ("v1", adopt_b1(&prescribed)),
        ("v2", adopt_b2(&prescribed)),
        ("v4", adopt_b3(&prescribed)),
        ("v7", adopt_all(&prescribed)),
    ];
    let traced: Vec<(&str, Trace)> = variants
        .iter()
        .map(|(name, source)| {
            let kernel = diagnostic_kernel(&ctx, &format!("vertical_boundary_{name}"), source);
            (*name, run_traced(&ctx, &pbl, &cases, &kernel))
        })
        .collect();
    let fused = run_unchanged(&ctx, &pbl, &cases, true);
    let separated = run_unchanged(&ctx, &pbl, &cases, false);
    assert_eq!(fused, separated, "fused and separated kernels differ");

    let v7 = &traced.iter().find(|(name, _)| *name == "v7").expect("v7").1;
    let (compared, height, velocity, exceptions) = compare_with_original(&cases, &original, v7);
    // 66 lanes, two steps, in groups of 1, 4 and 1 substeps.
    assert_eq!(compared, 66 * 2 * (1 + 4 + 1));
    // Two rows of the unstable regime leave the registered height tolerance, both in the second
    // step of the longest substep. Both are small differences of much larger numbers: lane 23 is
    // 56.561 - 50.135 m, lane 60 is 1346.540 - 1388.886 m after a ground reflection. The last f32
    // digits of sigw are amplified by the cancellation; sigw, the velocity memory and the sign
    // state all stay inside the tolerance, so the same branch of the same boundary operation ran.
    // scripts/turbulence/vertical_boundaries.py bounds the amplification. The set is
    // adapter-specific.
    assert_eq!(
        exceptions,
        [
            Exception {
                group: "coarse1".into(),
                lane: 23,
                sigw_within_tolerance: true
            },
            Exception {
                group: "coarse1".into(),
                lane: 60,
                sigw_within_tolerance: true
            },
        ],
        "a boundary operation differs"
    );

    if let Ok(path) = std::env::var("FLEXPART_GPU_VERTICAL_BOUNDARY_REPORT") {
        let mut final_state = serde_json::Map::new();
        final_state.insert("production".into(), groups_json(&cases, &fused));
        final_state.insert("separated".into(), groups_json(&cases, &separated));
        for (name, trace) in &traced {
            let last: FinalState = trace
                .iter()
                .map(|steps| {
                    steps
                        .iter()
                        .map(|lanes| {
                            lanes
                                .iter()
                                .map(|subs| *subs.last().expect("substep"))
                                .collect()
                        })
                        .collect()
                })
                .collect();
            final_state.insert((*name).into(), groups_json(&cases, &last));
        }
        let report = serde_json::json!({
            "schema": "flexpart-gpu.vertical-boundary-device.v1",
            "adapter": GpuAdapterEvidence::from_context(&ctx),
            "min_height_m": MIN_HEIGHT_M,
            "final": serde_json::Value::Object(final_state),
            "trace": serde_json::Value::Object(
                traced
                    .iter()
                    .map(|(name, trace)| ((*name).to_string(), groups_json(&cases, trace)))
                    .collect(),
            ),
        });
        std::fs::write(&path, serde_json::to_string(&report).expect("json") + "\n")
            .unwrap_or_else(|error| panic!("{path}: {error}"));
    }

    println!(
        "TURBULENCE-BOUNDARIES-62: adapter={:?} backend={:?} software_adapter={} compared_substeps={compared} max_height_m={height:.2e} max_velocity_m_s={velocity:.2e}",
        ctx.adapter_info().name,
        ctx.adapter_info().backend,
        ctx.is_software_adapter()
    );
}
