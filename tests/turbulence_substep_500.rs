//! Vertical turbulence substep against the unmodified FLEXPART 11.2 routines (#500).
//!
//! Runs the unmodified production kernel and the separated kernels on the registered cases, and
//! 16 diagnostic variants of the production source. A variant changes only the text named in
//! `variant_source`: it reads the prescribed random numbers from the unused mass lanes, counts
//! reflections, and adopts a subset of the four points of #500. Nothing here is a production path.
//!
//! The test requires that all four points together reproduce the original. It does not require that
//! the production kernel does: `scripts/turbulence/substep_attribution.py` classifies that difference.

#[path = "support/gpu_context.rs"]
mod gpu_context;

use std::collections::{BTreeMap, HashMap};
use std::path::{Path, PathBuf};

use flexpart_gpu::gpu::{
    compute_hanna_params_gpu, encode_langevin_fused_gpu, render_shader_with_workgroup_size,
    runtime_workgroup_size, update_particles_turbulence_langevin_gpu, GpuAdapterEvidence,
    GpuContext, LangevinFusedDispatchKernel, ParticleBuffers, PblBuffers, WorkgroupKernel,
};
use flexpart_gpu::particles::{Particle, FLAG_ACTIVE};
use flexpart_gpu::pbl::PblState;
use flexpart_gpu::physics::LangevinStep;
use sha2::{Digest, Sha256};

const PRODUCTION: &str = concat!(
    include_str!("../src/shaders/hanna_profiles.wgsl"),
    include_str!("../src/shaders/langevin_update.wgsl"),
    include_str!("../src/shaders/langevin_fused.wgsl"),
);
const FIXTURE: &str = "fixtures/turbulence/substep-500-v1";
/// Bit of each point in a variant number.
const PROFILE_SLOPE: u32 = 1;
const HEIGHT_BEFORE_DISPLACEMENT: u32 = 2;
const FIXED_RATIO: u32 = 4;
const NORMALIZED_VELOCITY: u32 = 8;
const ALL_POINTS: u32 = 15;
const PHILOX_KEY: [u32; 2] = [3_737_180_555, 305_419_896];
/// Registered tolerance: absolute [m/s] and relative.
const TOLERANCE: f64 = 1.0e-4;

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

fn replace(source: &str, count: usize, from: &str, to: &str) -> String {
    assert_eq!(
        source.matches(from).count(),
        count,
        "production source changed: {from}"
    );
    source.replace(from, to)
}

/// The production source with prescribed random numbers and the points in `points`.
fn variant_source(points: u32) -> String {
    let source = PRODUCTION.replace("\r\n", "\n");
    let mut source = replace(
        &source,
        1,
        "let eta = select_eta_w(sub,\n                eta_w01.x, eta_w01.y, eta_w23.x, eta_w23.y);",
        "let eta = select_eta_w(sub,\n                particle.mass[0], particle.mass[1], particle.mass[2], particle.mass[3]);",
    );
    source = replace(
        &source,
        2,
        "cbt = -cbt;",
        "cbt = -cbt; particle.vel_u = particle.vel_u + 1.0;",
    );
    source = replace(
        &source,
        1,
        "particles[particle_id].cbt = particle.cbt;",
        "particles[particle_id].cbt = particle.cbt; particles[particle_id].vel_u = particle.vel_u;",
    );
    if points & PROFILE_SLOPE != 0 {
        let at = source.find("fn hanna_short_w(").expect("profile function");
        let short = replace(
            &source[at..],
            1,
            "dsigwdz = -2.0e-4 * sigw;",
            "dsigwdz = -2.0e-4 * (1.3 * exp(-2.0e-4 * corr));",
        );
        source.replace_range(at.., &short);
    }
    let displacement = "particle.pos_z = particle.pos_z + particle.turb_w * dt_sub;";
    if points & HEIGHT_BEFORE_DISPLACEMENT != 0 {
        source = replace(
            &source,
            1,
            displacement,
            &format!("let z_before = particle.pos_z; {displacement}"),
        );
        source = replace(
            &source,
            1,
            "hanna.h, particle.pos_z,\n",
            "hanna.h, z_before,\n",
        );
    }
    if points & FIXED_RATIO != 0 {
        source = replace(
            &source,
            1,
            "let ratio = dt / tlw;",
            "let ratio = fixed_ratio;",
        );
        source = replace(
            &source,
            1,
            "let z_min = params.min_height_m;",
            "let z_min = params.min_height_m; fixed_ratio = dt_sub / hanna.tlw;",
        );
        source.push_str("\nvar<private> fixed_ratio: f32;\n");
    }
    if points & NORMALIZED_VELOCITY != 0 {
        source = replace(&source, 2, "eta * sigma_w * sqrt(", "eta * sqrt(");
        source = replace(
            &source,
            1,
            "sigma_w * (hanna.dsigwdz + rho_grad_over_rho * sigma_w)",
            "(hanna.dsigwdz + rho_grad_over_rho * sigma_w)",
        );
        source = replace(
            &source,
            1,
            "+ particle.turb_w * dt_sub",
            "+ particle.turb_w * hanna.sigw * dt_sub",
        );
    }
    source
}

/// Returns the profile of `hanna_short_w` in turb_u, turb_v and turb_w instead of a step.
fn profile_source(points: u32) -> String {
    let source = variant_source(points);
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
    Production(&'a LangevinFusedDispatchKernel),
    Separated,
    Variant(u32, &'a LangevinFusedDispatchKernel),
}

/// `[step][lane] = [z, velocity memory, reflections]`; production reports cbt instead of a count.
type Trajectory = Vec<Vec<[f32; 3]>>;

fn run_group(
    ctx: &GpuContext,
    pbl: &PblBuffers,
    cases: &Cases,
    index: usize,
    original: &HashMap<String, Vec<f64>>,
    path: &RunPath,
) -> Trajectory {
    let group = &cases.groups[index];
    let normalized =
        matches!(path, RunPath::Variant(points, _) if points & NORMALIZED_VELOCITY != 0);
    let mut particles: Vec<Particle> = group
        .lanes
        .iter()
        .enumerate()
        .map(|(lane, start)| {
            let sigw = original[&format!("I {} {}", group.id, lane + 1)][0] as f32;
            let w = start.w_over_sigw * if normalized { 1.0 } else { sigw };
            particle(start.regime, start.start_m, w)
        })
        .collect();
    let settings = LangevinStep {
        dt_seconds: group.dt_seconds,
        rho_grad_over_rho: group.rho_gradient,
        n_substeps: u32::try_from(group.substeps).unwrap(),
        min_height_m: 0.01,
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
                RunPath::Production(kernel) => {
                    run_fused(ctx, pbl, kernel, &particles, settings, counter)
                }
                RunPath::Separated => run_separated(ctx, pbl, &particles, settings, counter),
                RunPath::Variant(_, kernel) => {
                    for (particle, noise) in particles.iter_mut().zip(&group.noise[step]) {
                        particle.mass[..noise.len()].copy_from_slice(noise);
                    }
                    run_fused(ctx, pbl, kernel, &particles, settings, counter)
                }
            };
            particles
                .iter()
                .map(|p| {
                    let reflections = match path {
                        RunPath::Variant(..) => p.vel_u,
                        _ => p.cbt as f32,
                    };
                    [p.pos_z, p.turb_w, reflections]
                })
                .collect()
        })
        .collect()
}

/// Raw device values. Typed, so that serde writes the shortest text of each f32.
#[derive(serde::Serialize)]
struct DeviceReport<'a> {
    schema: &'static str,
    adapter: &'a GpuAdapterEvidence,
    candidate_revision: Option<String>,
    shader_template_sha256: BTreeMap<String, String>,
    profile: &'a BTreeMap<&'static str, Vec<Vec<Vec<f32>>>>,
    groups: &'a BTreeMap<String, BTreeMap<String, Trajectory>>,
}

fn equal(candidate: f64, original: f64) -> bool {
    let error = (candidate - original).abs();
    error <= TOLERANCE || error <= TOLERANCE * candidate.abs().max(original.abs())
}

/// Compares lanes until the original reflects; returns the compared steps.
fn assert_equals_original(
    cases: &Cases,
    group: &Group,
    original: &HashMap<String, Vec<f64>>,
    result: &Trajectory,
) -> usize {
    let mut compared = 0;
    for (lane, start) in group.lanes.iter().enumerate() {
        let h = f64::from(cases.regimes[start.regime][3]);
        let dt_sub = f64::from(group.dt_seconds) / group.substeps as f64;
        for (step, values) in result.iter().enumerate() {
            let row =
                |sub: usize| &original[&format!("T {} {} {} {sub}", group.id, step + 1, lane + 1)];
            if (1..=group.substeps)
                .map(row)
                .any(|r| r[2] != 1.0 || (r[1] * r[3] * dt_sub).abs() > h)
            {
                break;
            }
            let sigw = original[&format!("E {} {} {}", group.id, step + 1, lane + 1)][0];
            let elapsed = f64::from(group.dt_seconds) * (step + 1) as f64;
            let [z, w, reflections] = values[lane].map(f64::from);
            let expected = row(group.substeps);
            let context = format!("{} step {} lane {}", group.id, step + 1, lane + 1);
            assert_eq!(
                reflections, 0.0,
                "reflection only in the candidate: {context}"
            );
            let start = f64::from(start.start_m);
            assert!(
                equal((z - start) / elapsed, (expected[0] - start) / elapsed),
                "displacement of {context}: {z} instead of {}",
                expected[0]
            );
            assert!(
                equal(w * sigw, expected[1] * sigw),
                "velocity of {context}: {w} instead of {}",
                expected[1]
            );
            compared += 1;
        }
    }
    compared
}

fn sha256(text: &str) -> String {
    format!("{:x}", Sha256::digest(text.as_bytes()))
}

#[test]
fn test_turbulence_substep_four_points_reproduce_original() {
    let ctx = gpu_context::open().expect("device execution required");
    let cases = read_cases();
    let original = read_original();
    let mut state = PblState::new(cases.regimes.len(), 1);
    for (index, [ust, wst, ol, h]) in cases.regimes.iter().enumerate() {
        state.ustar[[index, 0]] = *ust;
        state.wstar[[index, 0]] = *wst;
        state.oli[[index, 0]] = 1.0 / ol;
        state.hmix[[index, 0]] = *h;
    }
    let pbl = PblBuffers::from_state(&ctx, &state).expect("boundary layer");

    // Profiles: production `compute_hanna`, and `hanna_short_w` without and with P1.
    let points: Vec<Particle> = (0..cases.regimes.len())
        .flat_map(|regime| {
            let h = cases.regimes[regime][3];
            cases
                .zetas
                .iter()
                .map(move |zeta| particle(regime, zeta * h, 0.0))
        })
        .collect();
    let by_regime = |rows: Vec<Vec<f32>>| -> Vec<Vec<Vec<f32>>> {
        rows.chunks(cases.zetas.len())
            .map(<[Vec<f32>]>::to_vec)
            .collect()
    };
    let buffers = ParticleBuffers::from_particles(&ctx, &points);
    let hanna = pollster::block_on(compute_hanna_params_gpu(&ctx, &buffers, &pbl)).expect("hanna");
    let mut profile = BTreeMap::from([(
        "hanna",
        by_regime(
            hanna
                .iter()
                .map(|p| vec![p.sigu, p.sigv, p.sigw, p.dsigwdz, p.tlu, p.tlv, p.tlw])
                .collect(),
        ),
    )]);
    let once = LangevinStep {
        dt_seconds: 1.0,
        rho_grad_over_rho: 0.0,
        n_substeps: 1,
        min_height_m: 0.01,
    };
    for (name, bits) in [("hanna_short", 0), ("hanna_short_P1", PROFILE_SLOPE)] {
        let kernel = diagnostic_kernel(&ctx, &profile_source(bits));
        let rows = run_fused(&ctx, &pbl, &kernel, &points, once, [0; 4]);
        profile.insert(
            name,
            by_regime(
                rows.iter()
                    .map(|p| vec![p.turb_u, p.turb_v, p.turb_w])
                    .collect(),
            ),
        );
    }

    let production = LangevinFusedDispatchKernel::new(&ctx);
    let variants: Vec<_> = (0..=ALL_POINTS)
        .map(|points| diagnostic_kernel(&ctx, &variant_source(points)))
        .collect();
    let mut groups = BTreeMap::new();
    let mut compared = 0;
    for (index, group) in cases.groups.iter().enumerate() {
        let run = |path: &RunPath| run_group(&ctx, &pbl, &cases, index, &original, path);
        let mut results = BTreeMap::new();
        // The drift group uses two-level numbers that the generator of the kernel cannot draw.
        if group.id != "drift" {
            results.insert(
                "production".to_string(),
                run(&RunPath::Production(&production)),
            );
            results.insert("separated".to_string(), run(&RunPath::Separated));
        }
        for (points, kernel) in (0..=ALL_POINTS).zip(&variants) {
            results.insert(format!("v{points}"), run(&RunPath::Variant(points, kernel)));
        }
        groups.insert(group.id.clone(), results);
    }

    let adapter = GpuAdapterEvidence::from_context(&ctx);
    if let Ok(path) = std::env::var("FLEXPART_GPU_TURBULENCE_SUBSTEP_REPORT") {
        let path = PathBuf::from(path);
        std::fs::create_dir_all(path.parent().expect("report directory")).unwrap();
        let shaders: BTreeMap<_, _> = (0..=ALL_POINTS)
            .map(|points| (format!("v{points}"), sha256(&variant_source(points))))
            .chain([(
                "production".to_string(),
                sha256(&PRODUCTION.replace("\r\n", "\n")),
            )])
            .collect();
        let report = DeviceReport {
            schema: "flexpart-gpu.turbulence-substep-device.v1",
            adapter: &adapter,
            candidate_revision: std::env::var("FLEXPART_GPU_CANDIDATE_REVISION").ok(),
            shader_template_sha256: shaders,
            profile: &profile,
            groups: &groups,
        };
        let report = serde_json::to_string(&report).unwrap();
        std::fs::write(&path, format!("{report}\n")).unwrap();
    }

    for group in &cases.groups {
        compared += assert_equals_original(&cases, group, &original, &groups[&group.id]["v15"]);
    }
    println!(
        "TURBULENCE-SUBSTEP-500: adapter={:?} software_adapter={} compared_steps={compared} variants=16",
        adapter.name,
        ctx.is_software_adapter()
    );
}
