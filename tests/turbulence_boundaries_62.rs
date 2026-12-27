//! Vertical boundary operations against the unmodified FLEXPART 11.2 routines (#62).
//!
//! The original values and the compared cases come from
//! `fixtures/turbulence/vertical-boundaries-62-v1`. This target measures the substep boundary of
//! the production turbulence kernels only; the surrounding `advance` chain of the same fixture
//! belongs to the production driver and is not dispatched here.
//!
//! The production kernels carry the sign of a reflection as the original does (B1, #640). They still
//! reflect at `min_height_m` and more than once (B2 and B3, #641).
//!
//! Diagnostic sources change only the production text they name. `prescribed` reads the registered
//! random numbers from the unused mass lanes and counts reflections in `vel_u`; `v3` also reflects
//! at the ground (B2), and `v7` reduces the displacement and reflects once as well (B3).
//!
//! The kernels before #640 and their raw values, which `scripts/turbulence/vertical_boundaries.py`
//! classifies, are in the revision `18b830c1`.

#[path = "support/gpu_context.rs"]
mod gpu_context;

use std::collections::HashMap;
use std::path::Path;

use flexpart_gpu::gpu::{
    compare_finite_values, compute_hanna_params_gpu, encode_langevin_fused_gpu,
    render_shader_with_workgroup_size, runtime_workgroup_size,
    update_particles_turbulence_langevin_gpu, vertical::sha256_hex, ComparisonPolicy,
    GpuAdapterEvidence, GpuCalculationEvidence, GpuCalculationPath, GpuCandidateEvidence,
    GpuContext, GpuEvidenceSchema, GpuExecutionEvidence, GpuExecutionStatus,
    LangevinFusedDispatchKernel, ParticleBuffers, PblBuffers, PinnedOracleEvidence,
    WorkgroupKernel,
};
use flexpart_gpu::particles::{Particle, FLAG_ACTIVE};
use flexpart_gpu::pbl::PblState;
use flexpart_gpu::physics::LangevinStep;
use flexpart_gpu::reference::routine_report;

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
/// First lane, counted from zero, of the registered classes in dispatch order. Each class has
/// three regimes: 9, 9, 2 and 2 lanes per regime.
const TOP_NEAR: usize = 27;
const OVERSHOOT: usize = 54;
const CARRIED_SIGN: usize = 60;

/// The lane classes that #640 owns: `top-near` and `carried-sign`.
fn sign_class(lane: usize) -> bool {
    (TOP_NEAR..OVERSHOOT).contains(&lane) || lane >= CARRIED_SIGN
}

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
const BOUNDARY_BLOCK: &str = "            particle.cbt = 1;
            if (h > z_min) {
                var z = particle.pos_z;
                for (var bounce = 0; bounce < 10; bounce = bounce + 1) {
                    if (z < z_min) {
                        z = 2.0 * z_min - z;
                        particle.cbt = -1;
                    } else if (z > h) {
                        z = 2.0 * h - z;
                        particle.cbt = -1;
                    } else {
                        break;
                    }
                }
                particle.pos_z = clamp(z, z_min, h);
            }";
const REFLECTION: &str = "particle.cbt = -1;";
const COUNTED_REFLECTION: &str = "particle.cbt = -1; particle.vel_u = particle.vel_u + 1.0;";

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
    let source = replace(&source, 2, REFLECTION, COUNTED_REFLECTION);
    replace(
        &source,
        1,
        "particles[particle_id].cbt = particle.cbt;",
        "particles[particle_id].cbt = particle.cbt; particles[particle_id].vel_u = particle.vel_u; \
         particles[particle_id].vel_v = hanna.sigw;",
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
        "particle.pos_z = clamp(z, z_min, h);",
        "particle.pos_z = min(z, h);",
    )
}

/// B2 and B3: `mod(delz, h)` and one reflection at 0 or h, as `turbulence_mod.f90:157-173`.
fn adopt_b2_b3(source: &str) -> String {
    replace(
        source,
        1,
        &BOUNDARY_BLOCK.replace(REFLECTION, COUNTED_REFLECTION),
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

/// One traced substep and the original row of the same substep.
struct TracedRow {
    group: String,
    /// Counted from zero; step and substep from one, as in the fixture.
    lane: usize,
    step: usize,
    substep: usize,
    /// Height [m], velocity memory [m/s] and sign. The carried `w/sigw` becomes a velocity
    /// through the `sigw` of the next call of the original.
    candidate: [f64; 3],
    original: [f64; 3],
    /// Whether the `sigw` of this substep stays inside the tolerance, so that a difference is
    /// an amplified last digit and not a divergent profile.
    sigw_within_tolerance: bool,
    /// The original has reflected this lane at the ground or reduced its displacement by
    /// `mod(delz, h)`, in this substep or before. There #641 owns a further difference.
    other_boundary: bool,
}

impl TracedRow {
    fn within_tolerance(&self) -> bool {
        within(self.candidate[0], self.original[0], HEIGHT_M)
            && within(self.candidate[1], self.original[1], VELOCITY_M_S)
    }

    fn id(&self) -> (&str, usize, usize, usize) {
        (&self.group, self.step, self.lane + 1, self.substep)
    }
}

fn traced_rows(
    cases: &Cases,
    original: &HashMap<String, Vec<f64>>,
    trace: &Trace,
) -> Vec<TracedRow> {
    let mut rows = Vec::new();
    for (group, steps) in cases.groups.iter().zip(trace) {
        let dt_sub = f64::from(group.dt_seconds) / group.substeps as f64;
        let mut other_boundary = vec![false; group.lanes.len()];
        for (step, lanes) in steps.iter().enumerate() {
            for (lane, subs) in lanes.iter().enumerate() {
                let h = f64::from(cases.regimes[group.lanes[lane].regime][3]);
                let key = format!("{} {} {}", group.id, step + 1, lane + 1);
                let sigw_next = original[&format!("E {key}")][0];
                for (sub, values) in subs.iter().enumerate() {
                    let expected = &original[&format!("T {key} {}", sub + 1)];
                    let displacement = expected[1] * expected[3] * dt_sub;
                    // A reflection of a downward displacement happens at the ground.
                    other_boundary[lane] |=
                        displacement.abs() > h || (expected[2] < 0.0 && displacement < 0.0);
                    rows.push(TracedRow {
                        group: group.id.clone(),
                        lane,
                        step: step + 1,
                        substep: sub + 1,
                        candidate: [values[0], values[1] * sigw_next, values[2]],
                        original: [expected[0], expected[1] * sigw_next, expected[2]],
                        sigw_within_tolerance: within(values[4], expected[3], 0.0),
                        other_boundary: other_boundary[lane],
                    });
                }
            }
        }
    }
    // 66 lanes, two steps, in groups of 1, 4 and 1 substeps.
    assert_eq!(rows.len(), 66 * 2 * (1 + 4 + 1));
    rows
}

/// The rows outside the registered tolerance, each printed with its values.
fn outside<'a>(name: &str, rows: impl Iterator<Item = &'a TracedRow>) -> Vec<&'a TracedRow> {
    let rows: Vec<_> = rows.filter(|row| !row.within_tolerance()).collect();
    for row in &rows {
        println!(
            "VERTICAL-BOUNDARY-EXCEPTION: {name} {:?}: {:?} instead of {:?}",
            row.id(),
            row.candidate,
            row.original
        );
    }
    rows
}

/// Paired evidence of one quantity over the given rows.
fn evidence(
    ctx: &GpuContext,
    quantity: &str,
    rows: &[&TracedRow],
    component: usize,
    policy: ComparisonPolicy,
) -> GpuCalculationEvidence {
    let column = |select: fn(&TracedRow) -> [f64; 3]| -> Vec<f64> {
        rows.iter().map(|row| select(row)[component]).collect()
    };
    let receipt: serde_json::Value =
        serde_json::from_str(&fixture("oracle.json")).expect("receipt of the original");
    let revision = std::process::Command::new("git")
        .args(["rev-parse", "HEAD"])
        .output()
        .expect("candidate revision");
    let evidence = GpuCalculationEvidence {
        schema: GpuEvidenceSchema::default(),
        case_id: format!("TURBULENCE-SIGN-640-{quantity}"),
        candidate: GpuCandidateEvidence {
            implementation_id: "langevin_fused with prescribed random numbers".into(),
            revision: String::from_utf8(revision.stdout)
                .expect("revision")
                .trim()
                .into(),
            shader_sha256: sha256_hex(PRODUCTION.replace("\r\n", "\n").as_bytes()),
            input_sha256: sha256_hex(fixture("turbulence-input.txt").as_bytes()),
        },
        execution: GpuExecutionEvidence {
            status: GpuExecutionStatus::Passed,
            calculation_path: GpuCalculationPath::WgslDevice,
            adapter: Some(GpuAdapterEvidence::from_context(ctx)),
            failure: None,
            skip_reason: None,
        },
        oracle: Some(PinnedOracleEvidence {
            implementation_id: format!("{} turbulence_pbl", routine_report::RELEASE_LABEL),
            revision: routine_report::pinned_commit(),
            executable_sha256: receipt["view"]["build"]["oracle_executable_sha256"]
                .as_str()
                .expect("identity of the original build")
                .into(),
            output_sha256: sha256_hex(fixture("output.txt").as_bytes()),
        }),
        comparison: compare_finite_values(
            &column(|row| row.original),
            &column(|row| row.candidate),
            policy,
        )
        .expect("registered tolerance"),
    };
    evidence.require_paired_pass().expect("paired device pass");
    evidence
}

/// The unstable lane whose height is a small difference of much larger numbers: 56.561 - 50.135 m.
/// `scripts/turbulence/vertical_boundaries.py` bounds the amplification of the last f32 digits.
const CANCELLATION: (&str, usize, usize, usize) = ("coarse1", 2, 23, 1);

/// The sign state of the production kernel (#640), and what #641 still owns.
fn check_production(ctx: &GpuContext, rows: &[TracedRow], ground: &[TracedRow]) {
    // Wherever the original applied only the operations that the candidate has, all agrees.
    let common: Vec<_> = rows.iter().filter(|row| !row.other_boundary).collect();
    assert!(common.iter().all(|row| row.candidate[2] == row.original[2]));
    for row in outside("production", common.iter().copied()) {
        assert_eq!(row.id(), CANCELLATION);
        assert!(row.sigw_within_tolerance);
    }

    let owned: Vec<_> = rows.iter().filter(|row| sign_class(row.lane)).collect();
    assert_eq!(owned.len(), (27 + 6) * 2 * (1 + 4 + 1));
    assert!(owned.iter().any(|row| row.original[2] < 0.0));
    // Six rows stay outside, all after a ground reflection. The candidate reflects at 0.01 m and
    // ends 0.02 m too high. They are open until #641 and are no accepted deviation.
    let open = outside("production", owned.iter().copied());
    assert!(open.iter().all(|row| row.other_boundary));
    assert_eq!(
        open.iter().map(|row| row.id()).collect::<Vec<_>>(),
        [
            ("fine4", 2, 48, 3),
            ("fine4", 2, 48, 4),
            ("fine4", 2, 51, 2),
            ("coarse1", 2, 36, 1),
            ("coarse1", 2, 51, 1),
            ("coarse1", 2, 61, 1),
        ]
    );
    // The reflection point alone explains them.
    let left = outside("v3", ground.iter().filter(|row| sign_class(row.lane)));
    assert!(left.is_empty());

    let inside: Vec<_> = owned
        .iter()
        .copied()
        .filter(|row| !row.other_boundary)
        .collect();
    let policy = |absolute, relative| ComparisonPolicy::new(absolute, relative).expect("policy");
    let records = [
        evidence(ctx, "sign", &owned, 2, policy(0.0, 0.0)),
        evidence(ctx, "height", &inside, 0, policy(HEIGHT_M, RELATIVE)),
        evidence(ctx, "velocity", &inside, 1, policy(VELOCITY_M_S, RELATIVE)),
    ];
    let directory =
        Path::new(env!("CARGO_MANIFEST_DIR")).join("target/ci-gate/turbulence-sign-640");
    std::fs::create_dir_all(&directory).expect("evidence directory");
    let report = serde_json::json!({
        "scope": "isolated production kernel, lane classes top-near and carried-sign",
        "rows_open_until_641": open.iter().map(|row| row.id()).collect::<Vec<_>>(),
        "gpu_evidence": records,
    });
    std::fs::write(
        directory.join("comparison.json"),
        serde_json::to_vec_pretty(&report).expect("json"),
    )
    .expect("evidence file");
}

#[test]
fn test_turbulence_boundaries_production_against_original() {
    let ctx = gpu_context::open().expect("device execution required");
    let cases = read_cases();
    let original = read_original();
    let pbl = boundary_layer(&ctx, &cases);

    let fused = run_unchanged(&ctx, &pbl, &cases, true);
    let separated = run_unchanged(&ctx, &pbl, &cases, false);
    assert_eq!(fused, separated, "fused and separated kernels differ");

    let prescribed = prescribed_source();
    let mut traces = [
        ("prescribed", prescribed.clone()),
        ("v3", adopt_b2(&prescribed)),
        ("v7", adopt_b2_b3(&prescribed)),
    ]
    .map(|(name, source)| {
        let kernel = diagnostic_kernel(&ctx, &format!("vertical_boundary_{name}"), &source);
        run_traced(&ctx, &pbl, &cases, &kernel)
    });
    let [production, ground, all] =
        [0, 1, 2].map(|variant| traced_rows(&cases, &original, &traces[variant]));
    check_production(&ctx, &production, &ground);

    // The unchanged kernels draw the same numbers with their generator. They return no substeps
    // and no `sigw`, so only the end of each call is replaced here.
    for (steps, trace) in fused.iter().flatten().zip(traces[0].iter_mut().flatten()) {
        for (end, substeps) in steps.iter().zip(trace) {
            substeps.last_mut().expect("substep")[..3].copy_from_slice(&end[..3]);
        }
    }
    for row in &traced_rows(&cases, &original, &traces[0]) {
        if sign_class(row.lane) {
            assert_eq!(row.candidate[2], row.original[2], "{:?}", row.id());
            assert!(
                row.other_boundary || row.within_tolerance(),
                "{:?}",
                row.id()
            );
        }
    }

    // With all three points the original is reproduced. Two rows of the unstable regime leave the
    // registered height tolerance through cancellation: the lane above, and lane 60 with
    // 1346.540 - 1388.886 m after a ground reflection. The set is adapter-specific.
    assert!(all.iter().all(|row| row.candidate[2] == row.original[2]));
    let exceptions = outside("v7", all.iter());
    assert!(exceptions.iter().all(|row| row.sigw_within_tolerance));
    assert_eq!(
        exceptions.iter().map(|row| row.id()).collect::<Vec<_>>(),
        [CANCELLATION, ("coarse1", 2, 60, 1)],
        "a boundary operation differs"
    );

    println!(
        "TURBULENCE-BOUNDARIES-62: adapter={:?} backend={:?} software_adapter={} compared_substeps={}",
        ctx.adapter_info().name,
        ctx.adapter_info().backend,
        ctx.is_software_adapter(),
        production.len()
    );
}
