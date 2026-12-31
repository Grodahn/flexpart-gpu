//! Vertical turbulence substep against the unmodified FLEXPART 11.2 routines (#500).
//!
//! The original values come from `fixtures/turbulence/substep-500-v1`, with the cases and the
//! tolerance registered there. Diagnostic sources change only the production text they name; they
//! return a profile, or read prescribed random numbers from the unused mass lanes.
//!
//! The kernels limit their normal numbers since #739. Their own numbers are therefore compared with the
//! original rows of `fixtures/turbulence/normal-limit-739-v1`; prescribed numbers keep the first fixture.
//!
//! The 16 variants that attributed the former differences are in the revision `b7bba46e`.
//!
//! The rows and the negative control with the former exponents 1/3 and 2/3 are registered in
//! `fixtures/turbulence/hanna-gradient-648-v1` (#648). Both tests write their residuals to `REPORTS`.

#[path = "support/gpu_context.rs"]
mod gpu_context;
#[path = "support/prescribed_pbl.rs"]
mod prescribed_pbl;

use std::collections::HashMap;
use std::path::Path;

use flexpart_gpu::content_digest::sha256_hex;
use flexpart_gpu::gpu::{
    compute_hanna_params_gpu, encode_langevin_fused_gpu, render_shader_with_workgroup_size,
    runtime_workgroup_size, update_particles_turbulence_langevin_gpu, GpuAdapterEvidence,
    GpuContext, LangevinFusedDispatchKernel, ParticleBuffers, WorkgroupKernel,
};
use flexpart_gpu::particles::{Particle, FLAG_ACTIVE};
use flexpart_gpu::pbl::PblState;
use flexpart_gpu::physics::LangevinStep;
use prescribed_pbl::prescribed_pbl;
use serde_json::{json, Value};

const PRODUCTION: &str = concat!(
    include_str!("../src/shaders/hanna_profiles.wgsl"),
    include_str!("../src/shaders/langevin_update.wgsl"),
    include_str!("../src/shaders/turbulence_lane_inputs.wgsl"),
    include_str!("../src/shaders/langevin_fused.wgsl"),
);
const FIXTURE: &str = "fixtures/turbulence/substep-500-v1";
/// The same cases with the numbers that the kernels draw since #739, limited to -3 and 3.
const LIMITED_FIXTURE: &str = "fixtures/turbulence/normal-limit-739-v1";
const PHILOX_KEY: [u32; 2] = [3_737_180_555, 305_419_896];
/// Registered tolerance: absolute [m/s] and relative.
const TOLERANCE: f64 = 1.0e-4;
/// Registered absolute tolerance of profile values.
const PROFILE_ABSOLUTE: f64 = 1.0e-9;
/// Below this original slope [1/s] the absolute part of the profile rule decides (#648).
const NEAR_ZERO_SLOPE: f64 = 1.0e-5;
const REPORTS: &str = "target/ci-gate/hanna-gradient-648";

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

fn fixture(directory: &str, name: &str) -> String {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join(directory)
        .join(name);
    std::fs::read_to_string(&path).unwrap_or_else(|error| panic!("{}: {error}", path.display()))
}

fn floats(line: &str) -> Vec<f32> {
    line.split_whitespace()
        .map(|v| v.parse().expect("number"))
        .collect()
}

fn read_cases(directory: &str) -> Cases {
    let input = fixture(directory, "input.txt");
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
fn read_original(directory: &str) -> HashMap<String, Vec<f64>> {
    fixture(directory, "output.txt")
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

fn boundary_layer(cases: &Cases) -> PblState {
    let mut state = PblState::new(cases.regimes.len(), 1);
    for (index, [ust, wst, ol, h]) in cases.regimes.iter().enumerate() {
        state.ustar[[index, 0]] = *ust;
        state.wstar[[index, 0]] = *wst;
        state.oli[[index, 0]] = 1.0 / ol;
        state.hmix[[index, 0]] = *h;
    }
    state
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

/// The production source with the exponents that it had before #648.
fn former_exponents() -> String {
    let source = PRODUCTION.replace("\r\n", "\n");
    let source = replace(
        &source,
        1,
        "ONE_THIRD: f32 = 0.33333;",
        "ONE_THIRD: f32 = 1.0 / 3.0;",
    );
    replace(
        &source,
        1,
        "TWO_THIRDS: f32 = 0.66666;",
        "TWO_THIRDS: f32 = 2.0 / 3.0;",
    )
}

const RETURN_HANNA: &str = "a = hanna.sigw; b = hanna.dsigwdz; c = hanna.tlw;";
const RETURN_HANNA_SHORT: &str =
    "hanna_short_w(hanna.ust, hanna.wst, hanna.ol, hanna.h, particle.pos_z, &a, &b, &c);";

/// Returns sigw, dsigwdz and tlw in turb_u, turb_v and turb_w instead of a step.
fn profile_source(source: &str, profile: &str) -> String {
    let source = source.replace("\r\n", "\n");
    let main = source.find("    // --- Philox RNG ---").expect("anchor");
    let end = source
        .find("    // Only the changed fields.")
        .expect("anchor");
    // WGSL forbids pointers to struct members as arguments, so copy through local variables.
    format!(
        "{}    var a: f32; var b: f32; var c: f32;\n    {profile}\n    particle.turb_u = a; particle.turb_v = b; particle.turb_w = c;\n{}",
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
    pbl: &PblState,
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
        &prescribed_pbl(ctx, pbl, particles).inputs(),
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

fn write_report(ctx: &GpuContext, name: &str, mut report: Value) {
    report["schema"] = json!(format!("flexpart-gpu.hanna-gradient-{name}.v1"));
    report["adapter"] = json!(GpuAdapterEvidence::from_context(ctx));
    report["shader_sha256"] = json!(sha256_hex(PRODUCTION.replace("\r\n", "\n").as_bytes()));
    report["original_sha256"] = json!(sha256_hex(fixture(FIXTURE, "output.txt").as_bytes()));
    // Of the rows with the numbers that the kernels draw (#739).
    report["limited_original_sha256"] = json!(sha256_hex(
        fixture(LIMITED_FIXTURE, "output.txt").as_bytes()
    ));
    let directory = Path::new(env!("CARGO_MANIFEST_DIR")).join(REPORTS);
    std::fs::create_dir_all(&directory).expect("report directory");
    let mut bytes = serde_json::to_vec_pretty(&report).expect("report");
    bytes.push(b'\n');
    std::fs::write(directory.join(format!("{name}.json")), bytes).expect("report");
}

/// One evaluation of the profile in the original.
struct ProfileRow {
    regime: usize,
    height_m: f32,
    /// Position in the registered height grid; `None` for a height that a substep reached.
    grid: Option<usize>,
    /// sigw, dsigwdz, tlw
    expected: [f64; 3],
}

#[derive(Default)]
struct ProfileRows {
    hanna: Vec<ProfileRow>,
    hanna_short: Vec<ProfileRow>,
}

/// The height grid and every profile that a substep of the original used.
fn profile_rows(cases: &Cases, original: &HashMap<String, Vec<f64>>) -> ProfileRows {
    let mut rows = ProfileRows::default();
    for (regime, layer) in cases.regimes.iter().enumerate() {
        for (height, zeta) in cases.zetas.iter().enumerate() {
            let key = format!("{} {}", regime + 1, height + 1);
            let (full, short) = (
                &original[&format!("H {key}")],
                &original[&format!("S {key}")],
            );
            let row = |expected| ProfileRow {
                regime,
                height_m: zeta * layer[3],
                grid: Some(height),
                expected,
            };
            rows.hanna.push(row([full[4], full[5], full[8]]));
            rows.hanna_short.push(row([short[2], short[3], short[4]]));
        }
    }
    for group in &cases.groups {
        for (index, lane) in group.lanes.iter().enumerate() {
            let mut start = lane.start_m;
            for step in 1..=group.noise.len() {
                let trace: Vec<&Vec<f64>> = (1..=group.substeps)
                    .map(|sub| &original[&format!("T {} {step} {} {sub}", group.id, index + 1)])
                    .collect();
                for (sub, values) in trace.iter().enumerate() {
                    let row = ProfileRow {
                        regime: lane.regime,
                        // The original refreshes the profile before it moves the height (#500, P2).
                        height_m: if sub < 2 {
                            start
                        } else {
                            trace[sub - 2][0] as f32
                        },
                        grid: None,
                        expected: [values[3], values[4], values[5]],
                    };
                    if sub == 0 {
                        rows.hanna.push(row);
                    } else {
                        rows.hanna_short.push(row);
                    }
                }
                start = trace[group.substeps - 1][0] as f32;
            }
        }
    }
    assert_eq!(
        [rows.hanna.len(), rows.hanna_short.len()],
        [72 + 1800, 72 + 4104]
    );
    rows
}

fn at_heights(rows: &[ProfileRow]) -> Vec<Particle> {
    rows.iter()
        .map(|row| particle(row.regime, row.height_m, 0.0))
        .collect()
}

/// sigw, dsigwdz and tlw of the fused kernel at the heights of the rows.
fn fused_profile(
    ctx: &GpuContext,
    pbl: &PblState,
    source: &str,
    profile: &str,
    rows: &[ProfileRow],
) -> Vec<[f64; 3]> {
    let once = LangevinStep {
        dt_seconds: 1.0,
        rho_grad_over_rho: 0.0,
        n_substeps: 1,
    };
    let kernel = diagnostic_kernel(ctx, &profile_source(source, profile));
    run_fused(ctx, pbl, &kernel, &at_heights(rows), once, [0; 4])
        .iter()
        .map(|row| [row.turb_u, row.turb_v, row.turb_w].map(f64::from))
        .collect()
}

/// Largest differences by quantity and regime, and the rows outside the registered rule.
struct ProfileResult {
    summary: Value,
    outside_grid: Vec<(&'static str, usize, usize)>,
    outside_substeps: usize,
}

fn compare_profile(rows: &[ProfileRow], values: &[[f64; 3]]) -> ProfileResult {
    assert_eq!(rows.len(), values.len());
    let mut summary = json!({});
    let (mut outside_grid, mut outside_substeps) = (Vec::new(), 0);
    for (column, name) in ["sigw", "dsigwdz", "tlw"].into_iter().enumerate() {
        let mut absolute = [0.0_f64; 6];
        let mut relative = [0.0_f64; 6];
        for (row, value) in rows.iter().zip(values) {
            let (value, expected) = (value[column], row.expected[column]);
            let error = (value - expected).abs();
            absolute[row.regime] = absolute[row.regime].max(error);
            relative[row.regime] =
                relative[row.regime].max(error / value.abs().max(expected.abs()));
            if !within(value, expected, PROFILE_ABSOLUTE) {
                match row.grid {
                    Some(height) => outside_grid.push((name, row.regime, height)),
                    None => outside_substeps += 1,
                }
            }
        }
        summary[name] = json!({"max_absolute": absolute, "max_relative": relative});
    }
    summary["rows"] = json!(rows.len());
    summary["outside_grid"] = json!(outside_grid);
    summary["outside_substeps"] = json!(outside_substeps);
    ProfileResult {
        summary,
        outside_grid,
        outside_substeps,
    }
}

/// Slopes at distinct heights near the zero crossing, and those that the former exponents miss.
fn slope_rows(
    function: &str,
    rows: &[ProfileRow],
    production: &[[f64; 3]],
    former: &[[f64; 3]],
) -> Vec<Value> {
    let mut seen = std::collections::HashSet::new();
    rows.iter()
        .zip(production.iter().zip(former))
        .filter(|(row, (_, former))| {
            let expected = row.expected[1];
            (expected.abs() < NEAR_ZERO_SLOPE || !within(former[1], expected, PROFILE_ABSOLUTE))
                && seen.insert((row.regime, row.height_m.to_bits()))
        })
        .map(|(row, (production, former))| {
            json!({"function": function, "regime": row.regime, "grid": row.grid.is_some(),
                "height_m": row.height_m, "original": row.expected[1],
                "production": production[1], "former": former[1]})
        })
        .collect()
}

/// All seven quantities of the unchanged separated kernel on the height grid.
fn compare_full_profile(
    ctx: &GpuContext,
    pbl: &PblState,
    original: &HashMap<String, Vec<f64>>,
    rows: &[ProfileRow],
) -> Vec<[f64; 3]> {
    let particles = at_heights(rows);
    let buffers = ParticleBuffers::from_particles(ctx, &particles);
    let lanes = prescribed_pbl(ctx, pbl, &particles);
    let values = pollster::block_on(compute_hanna_params_gpu(ctx, &buffers, &lanes.inputs()))
        .expect("hanna");
    for (row, value) in rows.iter().zip(&values) {
        let Some(height) = row.grid else { continue };
        let expected = &original[&format!("H {} {}", row.regime + 1, height + 1)][2..];
        let value = [
            value.sigu,
            value.sigv,
            value.sigw,
            value.dsigwdz,
            value.tlu,
            value.tlv,
            value.tlw,
        ];
        for (column, (value, expected)) in value.into_iter().zip(expected).enumerate() {
            assert!(
                within(f64::from(value), *expected, PROFILE_ABSOLUTE),
                "hanna column {column} of regime {} height {height}: {value} instead of {expected}",
                row.regime
            );
        }
    }
    values
        .iter()
        .map(|value| [value.sigw, value.dsigwdz, value.tlw].map(f64::from))
        .collect()
}

#[test]
fn test_turbulence_hanna_profiles_match_original() {
    let ctx = gpu_context::open().expect("device execution required");
    let cases = read_cases(FIXTURE);
    let original = read_original(FIXTURE);
    let pbl = boundary_layer(&cases);
    let ProfileRows { hanna, hanna_short } = profile_rows(&cases, &original);
    let former = former_exponents();

    let separated = compare_full_profile(&ctx, &pbl, &original, &hanna);
    let run = |source: &str| {
        (
            fused_profile(&ctx, &pbl, source, RETURN_HANNA, &hanna),
            fused_profile(&ctx, &pbl, source, RETURN_HANNA_SHORT, &hanna_short),
        )
    };
    let (production, production_short) = run(PRODUCTION);
    let (former, former_short) = run(&former);

    let results = [
        ("hanna_separated", compare_profile(&hanna, &separated)),
        ("hanna", compare_profile(&hanna, &production)),
        (
            "hanna_short",
            compare_profile(&hanna_short, &production_short),
        ),
    ];
    let controls = [
        ("hanna_former", compare_profile(&hanna, &former)),
        (
            "hanna_short_former",
            compare_profile(&hanna_short, &former_short),
        ),
    ];
    let mut slopes = slope_rows("hanna", &hanna, &production, &former);
    slopes.extend(slope_rows(
        "hanna_short",
        &hanna_short,
        &production_short,
        &former_short,
    ));
    let summaries: serde_json::Map<String, Value> = results
        .iter()
        .chain(&controls)
        .map(|(name, result)| ((*name).to_string(), result.summary.clone()))
        .collect();
    write_report(
        &ctx,
        "profile",
        json!({"comparisons": summaries, "slopes": slopes}),
    );

    for (name, result) in &results {
        assert_eq!(result.outside_grid, [], "{name}");
        assert_eq!(result.outside_substeps, 0, "{name}");
    }
    // The two slopes that left the registered rule before #648.
    for (name, result) in &controls {
        assert_eq!(
            result.outside_grid,
            [("dsigwdz", 4, 5), ("dsigwdz", 5, 4)],
            "{name}"
        );
        assert!(result.outside_substeps > 0, "{name}");
    }
}

/// The production source with prescribed random numbers and a reflection counter in `vel_u`.
fn prescribed_source(source: &str) -> String {
    let source = source.replace("\r\n", "\n");
    let source = replace(
        &source,
        1,
        "let eta = select_eta_w(sub,\n                eta_w01.x, eta_w01.y, eta_w23.x, eta_w23.y);",
        "let eta = select_eta_w(sub,\n                particle.mass[0], particle.mass[1], particle.mass[2], particle.mass[3]);",
    );
    // Every reflection of the shared source writes the sign -1 into its result.
    let source = replace(&source, 2, ", -1);", ", counted_reflection());");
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
    pbl: &PblState,
    particles: &[Particle],
    step: LangevinStep,
    counter: [u32; 4],
) -> Vec<Particle> {
    let buffers = ParticleBuffers::from_particles(ctx, particles);
    let lanes = prescribed_pbl(ctx, pbl, particles);
    let hanna = pollster::block_on(compute_hanna_params_gpu(ctx, &buffers, &lanes.inputs()))
        .expect("hanna");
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
    pbl: &PblState,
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

const VELOCITIES: [&str; 2] = ["displacement velocity", "velocity memory"];

/// One compared step: candidate and original of both `VELOCITIES` [m/s].
struct VelocityRow {
    context: String,
    lane: String,
    regime: usize,
    pairs: [(f64, f64); 2],
}

/// Compares each lane until the original reflects, because reflection belongs to #62.
fn velocity_rows(
    cases: &Cases,
    group: &Group,
    original: &HashMap<String, Vec<f64>>,
    result: &Trajectory,
) -> Vec<VelocityRow> {
    let mut rows = Vec::new();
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
            let origin = f64::from(start.start_m);
            rows.push(VelocityRow {
                context,
                lane: lane_context(group, lane),
                regime: start.regime,
                pairs: [
                    (
                        (f64::from(particle.pos_z) - origin) / elapsed,
                        (expected[0] - origin) / elapsed,
                    ),
                    (f64::from(particle.turb_w) * sigw, expected[1] * sigw),
                ],
            });
        }
    }
    rows
}

/// Largest and RMS difference by regime [m/s], and the number of values outside the rule.
fn velocity_summary(rows: &[VelocityRow]) -> Value {
    let mut summary = json!({"compared_steps": rows.len()});
    for (column, name) in VELOCITIES.into_iter().enumerate() {
        let (mut largest, mut squares, mut count) = ([0.0_f64; 6], [0.0_f64; 6], [0_u32; 6]);
        let mut outside = 0;
        for row in rows {
            let (value, expected) = row.pairs[column];
            let error = (value - expected).abs();
            largest[row.regime] = largest[row.regime].max(error);
            squares[row.regime] += error * error;
            count[row.regime] += 1;
            outside += usize::from(!within(value, expected, TOLERANCE));
        }
        let rms: Vec<f64> = squares
            .iter()
            .zip(count)
            .map(|(sum, count)| (sum / f64::from(count)).sqrt())
            .collect();
        summary[name] = json!({"max_m_s": largest, "rms_m_s": rms, "outside": outside});
    }
    summary
}

/// The production source without the limit of the normal numbers.
fn unlimited_source() -> String {
    replace(
        &PRODUCTION.replace("\r\n", "\n"),
        1,
        "return clamp(normals, vec2<f32>(-NORMAL_LIMIT), vec2<f32>(NORMAL_LIMIT));",
        "return normals;",
    )
}

/// Without the limit the comparison must fail, and only in lanes whose numbers were limited (#739).
fn check_unlimited_control(cases: &Cases, rows: &[VelocityRow]) {
    let limited: Vec<String> = cases
        .groups
        .iter()
        .flat_map(|group| {
            (0..group.lanes.len())
                .filter(|&lane| {
                    group
                        .noise
                        .iter()
                        .any(|step| step[lane].iter().any(|eta| eta.abs() >= 3.0))
                })
                .map(|lane| lane_context(group, lane))
        })
        .collect();
    let outside: Vec<&VelocityRow> = rows
        .iter()
        .filter(|row| {
            row.pairs
                .iter()
                .any(|(value, expected)| !within(*value, *expected, TOLERANCE))
        })
        .collect();
    assert!(!outside.is_empty(), "the control without the limit passed");
    for row in outside {
        assert!(limited.contains(&row.lane), "other lane: {}", row.context);
    }
}

fn lane_context(group: &Group, lane: usize) -> String {
    format!("{} lane {}", group.id, lane + 1)
}

#[test]
fn test_turbulence_substep_production_matches_original() {
    let ctx = gpu_context::open().expect("device execution required");
    let prescribed_side = (read_cases(FIXTURE), read_original(FIXTURE));
    let limited_side = (read_cases(LIMITED_FIXTURE), read_original(LIMITED_FIXTURE));
    let pbl = boundary_layer(&prescribed_side.0);
    let production = LangevinFusedDispatchKernel::new(&ctx);
    let unlimited = diagnostic_kernel(&ctx, &unlimited_source());
    let prescribed = diagnostic_kernel(&ctx, &prescribed_source(PRODUCTION));
    let former = diagnostic_kernel(&ctx, &prescribed_source(&former_exponents()));

    // The former exponents are measured only; they never left the velocity rule (#500).
    let paths = [
        ("prescribed", RunPath::Prescribed(&prescribed), 1776),
        ("fused", RunPath::Fused(&production), 1488),
        ("separated", RunPath::Separated, 1488),
        ("prescribed_former", RunPath::Prescribed(&former), 1776),
        ("fused_unlimited", RunPath::Fused(&unlimited), 1488),
    ];
    let mut summaries = serde_json::Map::new();
    let (mut compared, mut largest) = (0, 0.0_f64);
    let mut failures = Vec::new();
    for (name, path, steps) in &paths {
        let mut rows = Vec::new();
        let (cases, original) = match path {
            RunPath::Prescribed(_) => &prescribed_side,
            RunPath::Fused(_) | RunPath::Separated => &limited_side,
        };
        for (index, group) in cases.groups.iter().enumerate() {
            // The drift group uses two-level numbers that the generator of the kernels cannot draw.
            if group.id == "drift" && !matches!(path, RunPath::Prescribed(_)) {
                continue;
            }
            let result = run_group(&ctx, &pbl, cases, index, path);
            rows.extend(velocity_rows(cases, group, original, &result));
        }
        assert_eq!(rows.len(), *steps, "{name}");
        summaries.insert((*name).to_string(), velocity_summary(&rows));
        if *name == "prescribed_former" {
            continue;
        }
        if *name == "fused_unlimited" {
            check_unlimited_control(cases, &rows);
            continue;
        }
        compared += rows.len();
        for row in &rows {
            for (velocity, (value, expected)) in VELOCITIES.iter().zip(row.pairs) {
                largest = largest.max((value - expected).abs());
                if !within(value, expected, TOLERANCE) {
                    failures.push(format!(
                        "{name}: {velocity} of {}: {value} instead of {expected} m/s",
                        row.context
                    ));
                }
            }
        }
    }
    write_report(&ctx, "velocity", json!({"comparisons": summaries}));
    assert!(failures.is_empty(), "{failures:#?}");
    // 1776 steps with prescribed numbers, and 1488 on each of the two unchanged paths.
    assert_eq!(compared, 1776 + 2 * 1488);
    println!(
        "TURBULENCE-SUBSTEP-500: adapter={:?} backend={:?} software_adapter={} compared_steps={compared} max_difference_m_s={largest:.2e}",
        ctx.adapter_info().name,
        ctx.adapter_info().backend,
        ctx.is_software_adapter()
    );
}
