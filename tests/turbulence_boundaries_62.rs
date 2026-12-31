//! Vertical boundary operations against the unmodified FLEXPART 11.2 routines (#62).
//!
//! The original values and the compared cases come from
//! `fixtures/turbulence/vertical-boundaries-62-v1`. This target measures the substep boundary of
//! the production turbulence kernels only; the surrounding `advance` chain of the same fixture
//! belongs to the production driver and is not dispatched here (`pbl_exit_tests.rs`, #642).
//!
//! The production kernels carry the sign of a reflection (B1, #640), reflect at the ground (B2) and
//! reflect once after `mod(delz, h)` (B3, #641), all as the original does.
//!
//! The diagnostic source changes only the production text it names: it reads the registered random
//! numbers from the unused mass lanes and counts every reflection in `vel_u`.
//!
//! The kernels before #640 and their raw values, which `scripts/turbulence/vertical_boundaries.py`
//! classifies, are in the revision `18b830c1`.

#[path = "support/gpu_context.rs"]
mod gpu_context;
#[path = "support/prescribed_pbl.rs"]
mod prescribed_pbl;

use std::collections::HashMap;
use std::path::Path;

use flexpart_gpu::gpu::{
    compare_finite_values, compute_hanna_params_gpu, encode_langevin_fused_gpu,
    render_shader_with_workgroup_size, runtime_workgroup_size,
    update_particles_turbulence_langevin_gpu, vertical::sha256_hex, ComparisonPolicy,
    GpuAdapterEvidence, GpuCalculationEvidence, GpuCalculationPath, GpuCandidateEvidence,
    GpuContext, GpuEvidenceSchema, GpuExecutionEvidence, GpuExecutionStatus,
    LangevinFusedDispatchKernel, ParticleBuffers, PinnedOracleEvidence, WorkgroupKernel,
};
use flexpart_gpu::particles::{Particle, FLAG_ACTIVE};
use flexpart_gpu::pbl::PblState;
use flexpart_gpu::physics::LangevinStep;
use flexpart_gpu::reference::routine_report;
use prescribed_pbl::prescribed_pbl;

const PRODUCTION: &str = concat!(
    include_str!("../src/shaders/hanna_profiles.wgsl"),
    include_str!("../src/shaders/langevin_update.wgsl"),
    include_str!("../src/shaders/turbulence_lane_inputs.wgsl"),
    include_str!("../src/shaders/langevin_fused.wgsl"),
);
const FIXTURE: &str = "fixtures/turbulence/vertical-boundaries-62-v1";
/// Registered Philox key; the unchanged kernels draw the registered numbers with it.
const PHILOX_KEY: [u32; 2] = [3_737_180_555, 305_419_896];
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

fn replace(source: &str, count: usize, from: &str, to: &str) -> String {
    assert_eq!(
        source.matches(from).count(),
        count,
        "production source changed: {from}"
    );
    source.replace(from, to)
}

/// The production source with the registered random numbers and a reflection counter.
///
/// The mass lanes are never read by the production kernel and never written back here
/// (`docs/mass-ledger.md`); `vel_u` counts how often one call reflects and `vel_v` returns the `sigw`
/// that the last executed substep used, the column that the original driver also writes.
fn prescribed_source() -> String {
    let source = PRODUCTION.replace("\r\n", "\n");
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
        "particles[particle_id].cbt = particle.cbt; particles[particle_id].vel_u = reflections; \
         particles[particle_id].vel_v = hanna.sigw;",
    );
    format!(
        "{source}\nvar<private> reflections: f32 = 0.0;\n\
         fn counted_reflection() -> i32 {{ reflections = reflections + 1.0; return -1; }}\n"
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
    }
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
fn run_unchanged(ctx: &GpuContext, pbl: &PblState, cases: &Cases, fused: bool) -> FinalState {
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
    pbl: &PblState,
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
    /// Upper end of the layer [m].
    h: f64,
    /// Reflections of the candidate in this substep, and whether the original reduced the
    /// displacement by `mod(delz, h)`.
    reflections: f64,
    reduced: bool,
    /// Whether the `sigw` of this substep stays inside the relative tolerance.
    sigw_within_tolerance: bool,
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
        for (step, lanes) in steps.iter().enumerate() {
            for (lane, subs) in lanes.iter().enumerate() {
                let h = f64::from(cases.regimes[group.lanes[lane].regime][3]);
                let key = format!("{} {} {}", group.id, step + 1, lane + 1);
                let sigw_next = original[&format!("E {key}")][0];
                let mut counted = 0.0;
                for (sub, values) in subs.iter().enumerate() {
                    let expected = &original[&format!("T {key} {}", sub + 1)];
                    let displacement = expected[1] * expected[3] * dt_sub;
                    rows.push(TracedRow {
                        group: group.id.clone(),
                        lane,
                        step: step + 1,
                        substep: sub + 1,
                        candidate: [values[0], values[1] * sigw_next, values[2]],
                        original: [expected[0], expected[1] * sigw_next, expected[2]],
                        h,
                        reflections: values[3] - counted,
                        reduced: displacement.abs() > h,
                        sigw_within_tolerance: within(values[4], expected[3], 0.0),
                    });
                    // A call of k substeps counts the reflections of all of them.
                    counted = values[3];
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
        case_id: format!("TURBULENCE-BOUNDARIES-641-{quantity}"),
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

/// Sign, height, velocity and `sigw` of every substep.
///
/// Before #648 two heights of the unstable regime (`coarse1`, step 2, lanes 23 and 60) were outside.
/// The profile then had the exponents 1/3 and 2/3 instead of those of the original.
fn check_against_original(name: &str, rows: &[TracedRow]) {
    for row in rows {
        assert_eq!(row.candidate[2], row.original[2], "sign of {:?}", row.id());
        assert!(
            (0.0..=row.h).contains(&row.candidate[0]),
            "{name} {:?} left the layer: {} m",
            row.id(),
            row.candidate[0]
        );
        assert!(row.sigw_within_tolerance, "{name} sigw of {:?}", row.id());
    }
    let ids: Vec<_> = outside(name, rows.iter())
        .iter()
        .map(|row| row.id())
        .collect();
    assert_eq!(ids, [], "a boundary operation differs");
    let error = |row: &TracedRow, component: usize| {
        (row.candidate[component] - row.original[component]).abs()
    };
    for (component, quantity) in ["height m", "velocity m/s"].into_iter().enumerate() {
        let row = rows
            .iter()
            .max_by(|a, b| error(a, component).total_cmp(&error(b, component)))
            .expect("compared rows");
        println!(
            "VERTICAL-BOUNDARY-RESIDUAL: {name} {quantity}: {:.2e} at {:?}, original {}",
            error(row, component),
            row.id(),
            row.original[component]
        );
    }
    for row in rows
        .iter()
        .filter(|row| matches!(row.id(), ("coarse1", 2, 23 | 60, 1)))
    {
        println!(
            "VERTICAL-BOUNDARY-RESIDUAL: {name} {:?} height {:.2e} m",
            row.id(),
            error(row, 0)
        );
    }
}

/// One reflection in exactly the substeps in which the original reflects.
fn check_reflections(rows: &[TracedRow]) {
    for row in rows {
        let expected = f64::from(u8::from(row.original[2] < 0.0));
        assert_eq!(row.reflections, expected, "{:?}", row.id());
    }
    // 101 at the ground and 76 at h, as the report of the original counts them.
    let reflected = rows.iter().filter(|row| row.reflections == 1.0).count();
    let reduced = rows.iter().filter(|row| row.reduced).count();
    assert_eq!((reflected, reduced), (101 + 76, 11));
}

fn write_evidence(ctx: &GpuContext, rows: &[TracedRow]) {
    let all: Vec<_> = rows.iter().collect();
    let policy = |absolute, relative| ComparisonPolicy::new(absolute, relative).expect("policy");
    let records = [
        evidence(ctx, "sign", &all, 2, policy(0.0, 0.0)),
        evidence(ctx, "height", &all, 0, policy(HEIGHT_M, RELATIVE)),
        evidence(ctx, "velocity", &all, 1, policy(VELOCITY_M_S, RELATIVE)),
    ];
    let directory =
        Path::new(env!("CARGO_MANIFEST_DIR")).join("target/ci-gate/turbulence-boundaries-641");
    std::fs::create_dir_all(&directory).expect("evidence directory");
    let report = serde_json::json!({
        "scope": "isolated production kernel, all four lane classes",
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
    let pbl = boundary_layer(&cases);

    let fused = run_unchanged(&ctx, &pbl, &cases, true);
    let separated = run_unchanged(&ctx, &pbl, &cases, false);
    assert_eq!(fused, separated, "fused and separated kernels differ");

    let kernel = diagnostic_kernel(&ctx, "vertical_boundary_prescribed", &prescribed_source());
    let mut trace = run_traced(&ctx, &pbl, &cases, &kernel);
    let production = traced_rows(&cases, &original, &trace);
    check_against_original("prescribed", &production);
    check_reflections(&production);
    write_evidence(&ctx, &production);

    // The unchanged kernels draw the same numbers with their generator. They return no substeps
    // and no `sigw`, so only the end of each call is replaced here.
    for (steps, trace) in fused.iter().flatten().zip(trace.iter_mut().flatten()) {
        for (end, substeps) in steps.iter().zip(trace) {
            substeps.last_mut().expect("substep")[..3].copy_from_slice(&end[..3]);
        }
    }
    check_against_original("unchanged", &traced_rows(&cases, &original, &trace));

    println!(
        "TURBULENCE-BOUNDARIES-62: adapter={:?} backend={:?} software_adapter={} compared_substeps={}",
        ctx.adapter_info().name,
        ctx.adapter_info().backend,
        ctx.is_software_adapter(),
        production.len()
    );
}

/// The original has no turbulence substep that starts above h (#642).
#[test]
fn test_turbulence_boundaries_start_above_the_layer_changes_nothing() {
    let ctx = gpu_context::open().expect("device execution required");
    let cases = read_cases();
    let pbl = boundary_layer(&cases);
    let production = LangevinFusedDispatchKernel::new(&ctx);
    // The first factor is the next binary32 number above h, and the last lane of a regime starts at h.
    let factors = [1.0 + f32::EPSILON, 1.5, 2.5, 7.3, 40.0, 1.0];
    let starts: Vec<Particle> = (0..cases.regimes.len())
        .flat_map(|regime| factors.map(|factor| (regime, factor)))
        .map(|(regime, factor)| {
            let mut start = particle(&Lane {
                regime,
                start_m: factor * cases.regimes[regime][3],
                w_over_sigw: 0.8,
                icbt: -1,
            });
            (start.turb_u, start.turb_v) = (0.4, -0.3);
            start
        })
        .collect();
    for substeps in [1, 4] {
        let step = LangevinStep {
            dt_seconds: 60.0,
            rho_grad_over_rho: 0.0,
            n_substeps: substeps,
        };
        let fused = run_fused(&ctx, &pbl, &production, &starts, step, [0; 4]);
        let separated = run_separated(&ctx, &pbl, &starts, step, [0; 4]);
        for (index, start) in starts.iter().enumerate() {
            let is_above = factors[index % factors.len()] > 1.0;
            for end in [&fused[index], &separated[index]] {
                let is_equal = bytemuck::bytes_of(end) == bytemuck::bytes_of(start);
                assert_eq!(is_equal, is_above, "lane {index}: {} m", end.pos_z);
                let h = cases.regimes[index / factors.len()][3];
                assert!(is_above || (0.0..=h).contains(&end.pos_z));
            }
        }
    }
}

/// What the original does in `escape` before its mean step of the same pass (#642, #630).
///
/// The candidate moves with the wind first, and then the particle is above h without this update. The
/// difference between both ends is this turbulent displacement and nothing else.
///
/// The original rows of the chain have one substep: their driver kept the `ifine` of its section
/// before. The registered comparison with four substeps therefore failed, and it still must
/// (`fixtures/turbulence/pbl-exit-642-v1/amendment-1.json`).
#[test]
fn test_turbulence_boundaries_attribute_the_end_of_an_escape_to_the_order_of_the_step() {
    let ctx = gpu_context::open().expect("device execution required");
    let mut pbl = PblState::new(1, 1);
    pbl.ustar.fill(0.5);
    pbl.oli.fill(0.000_976_562_5);
    pbl.hmix.fill(800.0);
    let start = particle(&Lane {
        regime: 0,
        start_m: 795.0,
        w_over_sigw: 0.0,
        icbt: 1,
    });
    // The mass lanes are the random numbers. All of the original are zero.
    let kernel = diagnostic_kernel(&ctx, "vertical_boundary_escape", &prescribed_source());
    let output = fixture("output.txt");
    for (substeps, is_original) in [(1, true), (4, false)] {
        let step = LangevinStep {
            dt_seconds: 300.0,
            rho_grad_over_rho: 0.0,
            n_substeps: substeps,
        };
        let end = run_fused(&ctx, &pbl, &kernel, &[start], step, [0; 4])[0];
        let turbulent_m = f64::from(end.pos_z) - f64::from(start.pos_z);
        for (case, wind_m_s) in [("escape", 0.5), ("escape-slow", 0.05)] {
            let mut rows = output
                .lines()
                .filter(|line| line.starts_with(&format!("A {case} 1 ")));
            let words: Vec<&str> = rows.next().expect("a row").split_whitespace().collect();
            let [height_m, w_over_sigw] = [4, 7].map(|k| words[k].parse::<f64>().expect("number"));
            let candidate_m = f64::from(end.pos_z) + 300.0 * wind_m_s;
            println!(
                "VERTICAL-BOUNDARY-ESCAPE: {case}, {substeps} substeps: turbulent part \
                 {turbulent_m:.6} m, with the mean step {candidate_m:.6} m, original \
                 {height_m:.6} m; w/sigw {:.9}, original {w_over_sigw:.9}",
                end.turb_w
            );
            let is_equal = within(candidate_m, height_m, HEIGHT_M)
                && within(f64::from(end.turb_w), w_over_sigw, VELOCITY_M_S);
            assert_eq!(is_equal, is_original, "{case}, {substeps} substeps");
            assert_eq!((words[8], end.cbt), ("1", 1));
        }
    }
}
