//! Selection of the turbulence profile against the unmodified FLEXPART 11.2 routines (#668).
//!
//! The original values come from `fixtures/turbulence/convective-pbl-63-v1`, group `option-off`. The
//! rule, the edges and the wrong rules are registered there, in `device-registration-668.json`.
//! The diagnostic sources change only the production text that they name: they record the profile and
//! the branch of one substep, and they give the height of the original to the next substep.
//!
//! The driver tests with invalid boundary-layer values are in `pbl_surface_tests.rs` and
//! `turbulence_tests.rs`, the kernel tests with an invalid velocity in `turbulence_inputs_tests.rs`.

#[path = "support/gpu_context.rs"]
mod gpu_context;

use std::path::Path;

use flexpart_gpu::content_digest::sha256_hex;
use flexpart_gpu::gpu::{
    compute_hanna_params_gpu, encode_langevin_fused_gpu, render_shader_with_workgroup_size,
    runtime_workgroup_size, GpuAdapterEvidence, GpuContext, LangevinFusedDispatchKernel,
    ParticleBuffers, PrescribedPblSamples, WorkgroupKernel,
};
use flexpart_gpu::particles::{Particle, FLAG_ACTIVE};
use flexpart_gpu::physics::{
    compute_hanna_params, turbulence_obukhov_length, HannaInputs, LangevinStep,
};
use serde_json::{json, Value};

const PRODUCTION: &str = concat!(
    include_str!("../src/shaders/hanna_profiles.wgsl"),
    include_str!("../src/shaders/langevin_update.wgsl"),
    include_str!("../src/shaders/turbulence_lane_inputs.wgsl"),
    include_str!("../src/shaders/langevin_fused.wgsl"),
);
const REGISTRATION: &str = "fixtures/turbulence/convective-pbl-63-v1/device-registration-668.json";
const REPORTS: &str = "target/ci-gate/regime-selection-668";
const SUBSTEPS: usize = 3;
/// The first states of the original group, in its order.
const STATES: [&str; 6] = [
    "stable",
    "stable-at-1",
    "neutral-below-1",
    "neutral-above-minus-1",
    "unstable-at-1",
    "unstable-3",
];
const LANES_PER_STATE: usize = 5;
const QUANTITIES: [&str; 3] = ["sigw", "dsigwdz", "tlw"];

fn text(path: &str) -> String {
    let path = Path::new(env!("CARGO_MANIFEST_DIR")).join(path);
    std::fs::read_to_string(&path)
        .unwrap_or_else(|error| panic!("{}: {error}", path.display()))
        .replace("\r\n", "\n")
}

fn registration() -> Value {
    serde_json::from_str(&text(REGISTRATION)).expect("registration")
}

fn numbers(value: &Value) -> Vec<f32> {
    value
        .as_array()
        .expect("list")
        .iter()
        .map(|v| v.as_f64().expect("number") as f32)
        .collect()
}

/// Registered rule for a value of the profile.
struct Rule {
    relative: f64,
    absolute: f64,
}

impl Rule {
    fn read(registration: &Value) -> Self {
        let rule = &registration["selection"]["profile"];
        let number = |name: &str| rule[name].as_f64().expect("bound");
        Self {
            relative: number("relative"),
            absolute: number("absolute"),
        }
    }

    fn admits(&self, candidate: f32, original: f32) -> bool {
        let (candidate, original) = (f64::from(candidate), f64::from(original));
        let error = (candidate - original).abs();
        error <= self.absolute || error <= self.relative * candidate.abs().max(original.abs())
    }
}

/// Branch numbers of the diagnostic source.
fn branch(name: &str) -> i32 {
    ["neutral", "unstable", "stable"]
        .iter()
        .position(|known| *known == name)
        .map(|index| i32::try_from(index).unwrap() + 1)
        .expect("regime")
}

/// The rule of `turbulence_mod::hanna` for u*, w*, L and mixing height, in binary32.
fn registered_rule([_, _, length, height]: [f32; 4]) -> &'static str {
    if height / length.abs() < 1.0 {
        "neutral"
    } else if length < 0.0 {
        "unstable"
    } else {
        "stable"
    }
}

/// One substep of the original with the state that it belongs to.
struct Row {
    state: &'static str,
    substep: usize,
    /// u*, w*, L and mixing height.
    layer: [f32; 4],
    start_m: f32,
    w_over_sigw: f32,
    sign: i32,
    /// Heights of the original after each substep.
    heights_m: [f32; SUBSTEPS],
    /// sigw, dsigwdz, tlw
    expected: [f32; 3],
}

fn rows(registration: &Value) -> Vec<Row> {
    let source = &registration["original"];
    let read = |name: &str| {
        let content = text(source[name].as_str().unwrap());
        let digest = sha256_hex(content.as_bytes());
        assert_eq!(
            digest,
            source[format!("{name}_sha256")].as_str().unwrap(),
            "{name}"
        );
        content
    };
    let (input, output) = (read("input"), read("output"));
    let group = source["group"].as_str().unwrap();
    let mut lanes = input
        .lines()
        .skip_while(|line| line.split(' ').next() != Some(group))
        .skip(1);
    let word = |field: &str| f32::from_bits(u32::from_str_radix(field, 16).expect("word"));
    let trace: Vec<Vec<&str>> = output
        .lines()
        .map(|line| line.split_whitespace().collect::<Vec<_>>())
        .filter(|fields| fields[0] == "T" && fields[1] == group)
        .collect();
    let mut rows = Vec::new();
    for (index, state) in STATES.into_iter().enumerate() {
        for lane in index * LANES_PER_STATE..(index + 1) * LANES_PER_STATE {
            let fields: Vec<f32> = lanes
                .next()
                .expect("lane of the group")
                .split(' ')
                .map(|v| v.parse().expect("number"))
                .collect();
            let layer: [f32; 4] = fields[..4].try_into().unwrap();
            assert_eq!(
                registered_rule(layer),
                registration["states"][state].as_str().unwrap(),
                "{state}"
            );
            let steps = &trace[lane * SUBSTEPS..(lane + 1) * SUBSTEPS];
            for (substep, step) in steps.iter().enumerate() {
                let key = [step[3], step[4]].map(|v| v.parse::<usize>().unwrap());
                assert_eq!(key, [lane + 1, substep + 1], "order of the original rows");
                rows.push(Row {
                    state,
                    substep,
                    layer,
                    start_m: fields[4],
                    w_over_sigw: fields[5],
                    sign: fields[6] as i32,
                    heights_m: std::array::from_fn(|sub| word(steps[sub][5])),
                    expected: std::array::from_fn(|column| word(step[10 + column])),
                });
            }
        }
    }
    assert_eq!(rows.len(), 90);
    rows
}

fn replace(source: &str, count: usize, from: &str, to: &str) -> String {
    assert_eq!(
        source.matches(from).count(),
        count,
        "production source changed: {from}"
    );
    source.replace(from, to)
}

/// How a lane states the stability.
#[derive(Clone, Copy, PartialEq)]
enum Lane {
    /// 1/L, as in production.
    InverseLength,
    /// L itself, because no 1/L holds a state at the bound.
    Length,
}

/// The production kernel with a record of the profile and the branch that one substep uses.
fn recording_source(source: &str, lane: Lane, original_heights: bool) -> String {
    let mut source = source.replace("\r\n", "\n");
    for (count, from, to) in [
        (
            2,
            "        let corr = z / ust;",
            "        branch = 1; let corr = z / ust;",
        ),
        (2, "} else if (ol < 0.0) {", "} else if (ol < 0.0) { branch = 2;"),
        (
            1,
            "        sigu = SIGMA_FLOOR + 2.0 * ust * (1.0 - zeta);",
            "        branch = 3; sigu = SIGMA_FLOOR + 2.0 * ust * (1.0 - zeta);",
        ),
        (
            1,
            "        sigw = SIGMA_FLOOR + 1.3 * ust * (1.0 - zeta);",
            "        branch = 3; sigw = SIGMA_FLOOR + 1.3 * ust * (1.0 - zeta);",
        ),
        (
            1,
            "            let eta = select_eta_w(sub,",
            "            if (sub == u32(particle.release_point)) {\n\
             record = vec3<f32>(hanna.sigw, hanna.dsigwdz, hanna.tlw); record_branch = branch; }\n\
             branch = 0;\n\
             let eta = select_eta_w(sub,",
        ),
        (
            1,
            "    // Only the changed fields.",
            "    particles[particle_id].vel_u = record.x; particles[particle_id].vel_v = record.y;\n\
             particles[particle_id].vel_w = record.z;\n\
             particles[particle_id].class_id = record_branch;\n\
             // Only the changed fields.",
        ),
    ] {
        source = replace(&source, count, from, to);
    }
    if lane == Lane::Length {
        source = replace(
            &source,
            1,
            "let ol = obukhov_length_from_inverse(sampled.z);",
            "let ol = sampled.z;",
        );
    }
    if original_heights {
        source = replace(
            &source,
            1,
            "particle.pos_z = position.height_m;",
            "particle.pos_z = particle.mass[sub];",
        );
    }
    format!(
        "{source}\nvar<private> branch: i32 = 0;\nvar<private> record_branch: i32 = 0;\n\
         var<private> record: vec3<f32> = vec3<f32>(0.0);\n"
    )
}

fn particle(start_m: f32, w_over_sigw: f32, sign: i32, substep: usize) -> Particle {
    let mut particle: Particle = bytemuck::Zeroable::zeroed();
    particle.pos_z = start_m;
    particle.turb_w = w_over_sigw;
    particle.flags = FLAG_ACTIVE;
    particle.cbt = sign;
    particle.release_point = i32::try_from(substep).unwrap();
    particle
}

fn run_recording(
    ctx: &GpuContext,
    source: &str,
    lanes: &[[f32; 4]],
    particles: &[Particle],
) -> Vec<([f32; 3], i32)> {
    let mut kernel = LangevinFusedDispatchKernel::new(ctx);
    let size = runtime_workgroup_size(ctx, WorkgroupKernel::Langevin);
    let shader = ctx.load_shader(
        "regime_selection_diagnostic",
        &render_shader_with_workgroup_size(source, size),
    );
    kernel.pipeline = ctx.create_compute_pipeline(
        "regime_selection_diagnostic",
        &shader,
        "main",
        &[&kernel.bind_group_layout],
    );
    let buffers = ParticleBuffers::from_particles(ctx, particles);
    let mut encoder = ctx.device.create_command_encoder(&Default::default());
    encode_langevin_fused_gpu(
        ctx,
        &buffers,
        &PrescribedPblSamples::new(ctx, lanes).inputs(),
        LangevinStep {
            dt_seconds: 24.0,
            rho_grad_over_rho: -1.0e-4 / 1.15,
            n_substeps: SUBSTEPS as u32,
        },
        [3_737_180_555, 305_419_896],
        [0; 4],
        &kernel,
        &mut encoder,
    )
    .expect("dispatch");
    ctx.queue.submit(Some(encoder.finish()));
    pollster::block_on(buffers.download_particles(ctx))
        .expect("readback")
        .iter()
        .map(|p| ([p.vel_u, p.vel_v, p.vel_w], p.class))
        .collect()
}

/// Rows outside the rule, by state and by reason.
struct Comparison {
    summary: Value,
    wrong: Vec<(&'static str, usize, &'static str)>,
}

fn compare(
    ctx: &GpuContext,
    registration: &Value,
    source: &str,
    lane: Lane,
    rows: &[&Row],
) -> Comparison {
    let rule = Rule::read(registration);
    let lanes: Vec<[f32; 4]> = rows
        .iter()
        .map(|row| {
            let [ustar, wstar, length, height] = row.layer;
            let stability = match lane {
                Lane::InverseLength => 1.0 / length,
                Lane::Length => length,
            };
            [ustar, wstar, stability, height]
        })
        .collect();
    let particles: Vec<Particle> = rows
        .iter()
        .map(|row| {
            let mut particle = particle(row.start_m, row.w_over_sigw, row.sign, row.substep);
            particle.mass[..SUBSTEPS].copy_from_slice(&row.heights_m);
            particle
        })
        .collect();
    let source = recording_source(source, lane, true);
    let results = run_recording(ctx, &source, &lanes, &particles);
    let (mut wrong, mut largest) = (Vec::new(), [0.0_f64; 3]);
    for (row, (profile, selected)) in rows.iter().zip(&results) {
        let expected = registration["states"][row.state].as_str().unwrap();
        if *selected != branch(expected) {
            wrong.push((row.state, row.substep, "regime"));
        }
        for (column, name) in QUANTITIES.into_iter().enumerate() {
            let (value, original) = (profile[column], row.expected[column]);
            let error =
                f64::from((value - original).abs()) / f64::from(value.abs().max(original.abs()));
            largest[column] = largest[column].max(error);
            if !rule.admits(value, original) {
                wrong.push((row.state, row.substep, name));
            }
        }
    }
    Comparison {
        summary: json!({"rows": rows.len(), "outside": wrong.len(), "max_relative": largest}),
        wrong,
    }
}

fn write_report(ctx: &GpuContext, name: &str, mut report: Value) {
    report["schema"] = json!(format!("flexpart-gpu.regime-selection-{name}.v1"));
    report["adapter"] = json!(GpuAdapterEvidence::from_context(ctx));
    report["shader_sha256"] = json!(sha256_hex(PRODUCTION.replace("\r\n", "\n").as_bytes()));
    report["registration_sha256"] = json!(sha256_hex(text(REGISTRATION).as_bytes()));
    let directory = Path::new(env!("CARGO_MANIFEST_DIR")).join(REPORTS);
    std::fs::create_dir_all(&directory).expect("report directory");
    let mut bytes = serde_json::to_vec_pretty(&report).expect("report");
    bytes.push(b'\n');
    std::fs::write(directory.join(format!("{name}.json")), bytes).expect("report");
}

#[test]
fn test_turbulence_regime_selection_matches_original() {
    let ctx = gpu_context::open().expect("device execution required");
    let registration = registration();
    let rows = rows(&registration);
    let all: Vec<&Row> = rows.iter().collect();
    let away_from_bound: Vec<&Row> = rows
        .iter()
        .filter(|row| ["stable", "unstable-3"].contains(&row.state))
        .collect();
    assert_eq!(away_from_bound.len(), 30);
    let production = PRODUCTION.replace("\r\n", "\n");
    let by_length = compare(&ctx, &registration, &production, Lane::Length, &all);
    let by_inverse = compare(
        &ctx,
        &registration,
        &production,
        Lane::InverseLength,
        &away_from_bound,
    );

    let refresh = "hanna_short_w(hanna.ust, hanna.wst, hanna.ol, hanna.h, z_before,\n                              &new_sigw, &new_dsigwdz, &new_tlw);";
    let controls = [
        (
            "bound_included",
            replace(&production, 2, "h / abs(ol) < 1.0", "h / abs(ol) <= 1.0"),
        ),
        (
            "full_profile_in_each_substep",
            replace(
                &production,
                1,
                refresh,
                "let full = compute_hanna(hanna.ust, hanna.wst, hanna.ol, hanna.h, z_before);\n\
                 new_sigw = full.sigw; new_dsigwdz = full.dsigwdz; new_tlw = full.tlw;",
            ),
        ),
        (
            "refresh_after_displacement",
            replace(
                &production,
                1,
                refresh,
                &refresh.replace("z_before", "particle.pos_z"),
            ),
        ),
    ]
    .map(|(name, source)| {
        (
            name,
            compare(&ctx, &registration, &source, Lane::Length, &all),
        )
    });
    let mut report = json!({
        "prescribed_length": by_length.summary,
        "inverse_length": by_inverse.summary,
    });
    for (name, control) in &controls {
        report["controls"][name] = control.summary.clone();
    }
    write_report(&ctx, "selection", report.clone());
    println!(
        "TURBULENCE-REGIME-668: adapter={:?} backend={:?} software_adapter={} {report}",
        ctx.adapter_info().name,
        ctx.adapter_info().backend,
        ctx.is_software_adapter()
    );

    assert_eq!(by_length.wrong, [], "prescribed L");
    assert_eq!(by_inverse.wrong, [], "1/L");
    // Each wrong rule fails, and only where it differs from the rule of the original.
    let states = |index: usize| {
        let (_, control) = &controls[index];
        assert!(!control.wrong.is_empty(), "{}", controls[index].0);
        &control.wrong
    };
    let of_regime = |state: &str, regime: &str| registration["states"][state] == regime;
    assert!(states(0).iter().all(|(state, ..)| state.ends_with("-at-1")));
    for state in ["stable-at-1", "unstable-at-1"] {
        let missed = |row: &&(&str, usize, &str)| row.0 == state && row.2 == "regime";
        assert_eq!(
            states(0).iter().filter(missed).count(),
            LANES_PER_STATE * SUBSTEPS,
            "{state}"
        );
    }
    assert!(states(1).iter().all(|(state, substep, name)| {
        of_regime(state, "neutral") && *substep > 0 && *name == "dsigwdz"
    }));
    assert_eq!(states(1).len(), 2 * LANES_PER_STATE * (SUBSTEPS - 1));
    assert!(states(2).iter().all(|(_, substep, _)| *substep > 0));
}

/// Without limits on the result, every valid input must give a finite profile on its own.
#[test]
fn test_turbulence_profile_is_finite_at_the_valid_edges() {
    let ctx = gpu_context::open().expect("device execution required");
    let registration = registration();
    let rule = Rule::read(&registration);
    let edges = &registration["valid_edges"];
    let (mut lanes, mut particles) = (Vec::new(), Vec::new());
    for ustar in numbers(&edges["ustar_m_s"]) {
        for wstar in numbers(&edges["wstar_m_s"]) {
            for inverse_length in numbers(&edges["inverse_length_per_m"]) {
                for height in numbers(&edges["height_m"]) {
                    for zeta in numbers(&edges["zeta"]) {
                        lanes.push([ustar, wstar, inverse_length, height]);
                        // The second substep evaluates `hanna_short` at the start height.
                        particles.push(particle(zeta * height, 0.0, 1, 1));
                    }
                }
            }
        }
    }
    assert_eq!(lanes.len(), 2 * 2 * 9 * 3 * 3);
    let buffers = ParticleBuffers::from_particles(&ctx, &particles);
    let samples = PrescribedPblSamples::new(&ctx, &lanes);
    let full = pollster::block_on(compute_hanna_params_gpu(&ctx, &buffers, &samples.inputs()))
        .expect("hanna");
    let short = run_recording(
        &ctx,
        &recording_source(PRODUCTION, Lane::InverseLength, false),
        &lanes,
        &particles,
    );
    let is_finite = |value: f32| value.to_bits() & 0x7f80_0000 != 0x7f80_0000;
    let mut failures = Vec::new();
    for (index, lane) in lanes.iter().enumerate() {
        let (profile, (shorter, _)) = (&full[index], &short[index]);
        let height_m = particles[index].pos_z;
        let mut fail = |what: &str| {
            failures.push(format!(
                "{what}: {lane:?} z={height_m} {profile:?} {shorter:?}"
            ));
        };
        let sigmas = [profile.sigu, profile.sigv, profile.sigw, shorter[0]];
        let slopes = [profile.dsigwdz, profile.dsigw2dz, shorter[1]];
        let scales = [profile.tlu, profile.tlv, profile.tlw, shorter[2]];
        let values = [&sigmas[..], &slopes, &scales].concat();
        if !values.iter().all(|value| is_finite(*value)) {
            fail("not finite");
        }
        if !sigmas.iter().all(|sigma| *sigma >= 0.01) {
            fail("sigma");
        }
        if !scales
            .iter()
            .zip([10.0, 10.0, 30.0, 30.0])
            .all(|(t, min)| *t >= min)
        {
            fail("time scale");
        }
        // Below 1e-4 m/s the floor of u* acts, which 11.2 has in the neutral profile only (#746).
        if lane[0] < 1.0e-4 {
            continue;
        }
        let expected = compute_hanna_params(HannaInputs {
            ust: lane[0],
            wst: lane[1],
            ol: turbulence_obukhov_length(lane[2]),
            h: lane[3],
            z: height_m,
        });
        for (value, expected) in sigmas[..3].iter().chain(&scales[..3]).zip([
            expected.sigu,
            expected.sigv,
            expected.sigw,
            expected.tlu,
            expected.tlv,
            expected.tlw,
        ]) {
            if !rule.admits(*value, expected) {
                fail(&format!("{value} instead of {expected}"));
            }
        }
        if !rule.admits(profile.dsigwdz, expected.dsigwdz) {
            fail(&format!("slope instead of {}", expected.dsigwdz));
        }
        for (value, expected) in [(shorter[0], expected.sigw), (shorter[2], expected.tlw)] {
            if !rule.admits(value, expected) {
                fail(&format!("short {value} instead of {expected}"));
            }
        }
    }
    println!(
        "TURBULENCE-EDGES-668: adapter={:?} backend={:?} software_adapter={} lanes={} failures={}",
        ctx.adapter_info().name,
        ctx.adapter_info().backend,
        ctx.is_software_adapter(),
        lanes.len(),
        failures.len()
    );
    write_report(
        &ctx,
        "edges",
        json!({"lanes": lanes.len(), "failures": failures}),
    );
    assert!(failures.is_empty(), "{failures:#?}");
}
