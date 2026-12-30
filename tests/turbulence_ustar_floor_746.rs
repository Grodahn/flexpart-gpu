//! The floor of u\* in the turbulence profile against the unmodified FLEXPART 11.2 routines (#746).
//!
//! The original values come from `fixtures/turbulence/ustar-floor-746-v1`: stable, neutral and
//! unstable columns with u\* below, at and above 1e-4 m/s. The rule, the two paths and the wrong
//! rules are registered there, in `device-registration.json`.
//! The diagnostic source changes only the production text that it names: it takes L instead of 1/L
//! and returns the profile instead of a step.

#[path = "support/gpu_context.rs"]
mod gpu_context;

use std::collections::BTreeMap;
use std::path::Path;

use flexpart_gpu::content_digest::sha256_hex;
use flexpart_gpu::gpu::{
    compute_hanna_params_gpu, encode_langevin_fused_gpu, render_shader_with_workgroup_size,
    runtime_workgroup_size, GpuAdapterEvidence, GpuContext, LangevinFusedDispatchKernel,
    ParticleBuffers, PrescribedPblSamples, WorkgroupKernel,
};
use flexpart_gpu::particles::{Particle, FLAG_ACTIVE};
use flexpart_gpu::physics::LangevinStep;
use serde_json::{json, Value};

const FUSED: &str = concat!(
    include_str!("../src/shaders/hanna_profiles.wgsl"),
    include_str!("../src/shaders/langevin_update.wgsl"),
    include_str!("../src/shaders/turbulence_lane_inputs.wgsl"),
    include_str!("../src/shaders/langevin_fused.wgsl"),
);
const SEPARATED: &str = concat!(
    include_str!("../src/shaders/hanna_profiles.wgsl"),
    include_str!("../src/shaders/turbulence_lane_inputs.wgsl"),
    include_str!("../src/shaders/hanna_params.wgsl"),
);
const REGISTRATION: &str = "fixtures/turbulence/ustar-floor-746-v1/device-registration.json";
const REPORTS: &str = "target/ci-gate/ustar-floor-746";
/// The value of the floor [m/s].
const FLOOR: f32 = 1.0e-4;
/// Order of the original columns: `hanna`, then `hanna_short`.
const QUANTITIES: [&str; 10] = [
    "sigu",
    "sigv",
    "sigw",
    "dsigwdz",
    "tlu",
    "tlv",
    "tlw",
    "short_sigw",
    "short_dsigwdz",
    "short_tlw",
];
const FULL: usize = 7;

fn text(path: &str) -> String {
    let path = Path::new(env!("CARGO_MANIFEST_DIR")).join(path);
    std::fs::read_to_string(&path)
        .unwrap_or_else(|error| panic!("{}: {error}", path.display()))
        .replace("\r\n", "\n")
}

/// One state at one height with the results of both original functions.
struct Row {
    column: String,
    branch: String,
    /// u\*, w\*, L and mixing height.
    layer: [f32; 4],
    height_m: f32,
    ustar_after: f32,
    expected: [f32; 10],
}

impl Row {
    fn is_below_floor(&self) -> bool {
        self.layer[0] < FLOOR
    }

    /// Whether 1/(1/L) can fall on the other side of a branch bound.
    fn is_at_bound(&self) -> bool {
        let length = self.layer[2].abs();
        length == self.layer[3] || (self.layer[2] < 0.0 && length == self.height_m)
    }
}

struct Evidence {
    rows: Vec<Row>,
    relative: f64,
    absolute: f64,
}

impl Evidence {
    fn admits(&self, candidate: f32, original: f32) -> bool {
        if !(candidate.is_finite() && original.is_finite()) {
            return false;
        }
        let (candidate, original) = (f64::from(candidate), f64::from(original));
        let error = (candidate - original).abs();
        error <= self.absolute || error <= self.relative * candidate.abs().max(original.abs())
    }
}

/// A binary32 word of the original output.
fn word(field: &str) -> f32 {
    f32::from_bits(u32::from_str_radix(field, 16).expect("word"))
}

fn read_evidence() -> Evidence {
    let device: Value = serde_json::from_str(&text(REGISTRATION)).expect("registration");
    let source = &device["original"];
    let read = |name: &str| {
        let content = text(source[name].as_str().unwrap());
        let registered = source[format!("{name}_sha256")].as_str().unwrap();
        assert_eq!(sha256_hex(content.as_bytes()), registered, "{name}");
        content
    };
    let states: Value = serde_json::from_str(&read("registration")).expect("states");
    let rule = &device["profile"];
    for bound in ["relative", "absolute"] {
        assert_eq!(rule[bound], states["comparison"][bound], "{bound}");
    }
    let layers: Vec<[f32; 4]> = read("input")
        .lines()
        .skip(2)
        .map(|line| {
            let values: Vec<f32> = line.split(' ').map(|v| v.parse().unwrap()).collect();
            values.try_into().expect("four values")
        })
        .collect();
    let columns = states["states"]["columns"].as_array().unwrap();
    assert_eq!(layers.len(), 7 * columns.len());

    let output = read("output");
    let lines: Vec<Vec<&str>> = output.lines().map(|l| l.split(' ').collect()).collect();
    let rows: Vec<Row> = lines
        .chunks(2)
        .map(|pair| {
            let (full, short) = (&pair[0], &pair[1]);
            assert_eq!([full[0], short[0]], ["H", "S"]);
            // State, height index, height, zeta and u* afterwards agree in both functions.
            assert_eq!(full[1..6], short[1..6]);
            let state = full[1].parse::<usize>().unwrap() - 1;
            let values = full[6..].iter().chain(&short[6..]).map(|v| word(v));
            let column = &columns[state / 7];
            Row {
                column: column["id"].as_str().unwrap().to_string(),
                branch: column["branch"].as_str().unwrap().to_string(),
                layer: layers[state],
                height_m: word(full[3]),
                ustar_after: word(full[5]),
                expected: values.collect::<Vec<_>>().try_into().expect("ten values"),
            }
        })
        .collect();
    assert_eq!(rows.len(), 672);
    assert_eq!(source["profiles"], 2 * rows.len());
    Evidence {
        rows,
        relative: rule["relative"].as_f64().unwrap(),
        absolute: rule["absolute"].as_f64().unwrap(),
    }
}

fn replace(source: &str, count: usize, from: &str, to: &str) -> String {
    assert_eq!(
        source.matches(from).count(),
        count,
        "production source changed: {from}"
    );
    source.replace(from, to)
}

/// The production kernel that takes L and returns u\* and both profiles instead of a step.
fn profile_source(source: &str) -> String {
    let source = replace(
        source,
        1,
        "let ol = obukhov_length_from_inverse(sampled.z);",
        "let ol = sampled.z;",
    );
    let start = source.find("    // --- Philox RNG ---").expect("anchor");
    let end = source
        .find("    // Only the changed fields.")
        .expect("anchor");
    format!(
        "{}    var short_sigw: f32; var short_dsigwdz: f32; var short_tlw: f32;\n    \
         hanna_short_w(ust, wst, ol, h_pbl, particle.pos_z,\n                  \
         &short_sigw, &short_dsigwdz, &short_tlw);\n    \
         particles[particle_id].mass[0] = hanna.sigu;\n    \
         particles[particle_id].mass[1] = hanna.sigv;\n    \
         particles[particle_id].mass[2] = hanna.sigw;\n    \
         particles[particle_id].mass[3] = hanna.dsigwdz;\n    \
         particles[particle_id].vel_u = hanna.tlu;\n    \
         particles[particle_id].vel_v = hanna.tlv;\n    \
         particles[particle_id].vel_w = hanna.tlw;\n    \
         particles[particle_id].class_id = bitcast<i32>(hanna.ust);\n    \
         particle.turb_u = short_sigw;\n    \
         particle.turb_v = short_dsigwdz;\n    \
         particle.turb_w = short_tlw;\n{}",
        &source[..start],
        &source[end..]
    )
}

fn particles(rows: &[&Row]) -> Vec<Particle> {
    rows.iter()
        .map(|row| {
            let mut particle: Particle = bytemuck::Zeroable::zeroed();
            particle.pos_z = row.height_m;
            particle.flags = FLAG_ACTIVE;
            particle.cbt = 1;
            particle
        })
        .collect()
}

/// u\* after the full profile, and the values in the order of [`QUANTITIES`].
struct Profile {
    ustar_after: f32,
    values: [f32; 10],
}

fn run_fused(ctx: &GpuContext, source: &str, rows: &[&Row]) -> Vec<Profile> {
    let mut kernel = LangevinFusedDispatchKernel::new(ctx);
    let size = runtime_workgroup_size(ctx, WorkgroupKernel::Langevin);
    let shader = ctx.load_shader(
        "ustar_floor_diagnostic",
        &render_shader_with_workgroup_size(&profile_source(source), size),
    );
    kernel.pipeline = ctx.create_compute_pipeline(
        "ustar_floor_diagnostic",
        &shader,
        "main",
        &[&kernel.bind_group_layout],
    );
    let lanes: Vec<[f32; 4]> = rows.iter().map(|row| row.layer).collect();
    let buffers = ParticleBuffers::from_particles(ctx, &particles(rows));
    let mut encoder = ctx
        .device
        .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
    encode_langevin_fused_gpu(
        ctx,
        &buffers,
        &PrescribedPblSamples::new(ctx, &lanes).inputs(),
        LangevinStep {
            dt_seconds: 1.0,
            rho_grad_over_rho: 0.0,
            n_substeps: 1,
        },
        [1, 2],
        [0; 4],
        &kernel,
        &mut encoder,
    )
    .expect("dispatch");
    ctx.queue.submit(Some(encoder.finish()));
    pollster::block_on(buffers.download_particles(ctx))
        .expect("readback")
        .iter()
        .map(|p| Profile {
            ustar_after: f32::from_bits(u32::from_ne_bytes(p.class.to_ne_bytes())),
            values: [
                p.mass[0], p.mass[1], p.mass[2], p.mass[3], p.vel_u, p.vel_v, p.vel_w, p.turb_u,
                p.turb_v, p.turb_w,
            ],
        })
        .collect()
}

/// Profiles outside the rule, by column: below the floor, and at or above it. `[hanna, hanna_short]`
type Outside = BTreeMap<String, [[usize; 2]; 2]>;

fn compare(
    evidence: &Evidence,
    rows: &[&Row],
    profiles: &[Profile],
    quantities: usize,
) -> (Outside, Value) {
    assert_eq!(rows.len(), profiles.len());
    let mut outside = Outside::new();
    let mut largest = json!({});
    for (column, name) in QUANTITIES.into_iter().enumerate().take(quantities) {
        // The relative part of the rule decides only where the absolute part does not.
        let relative = rows
            .iter()
            .zip(profiles)
            .map(|(row, profile)| {
                let [value, original] =
                    [profile.values[column], row.expected[column]].map(f64::from);
                let error = (value - original).abs();
                if error <= evidence.absolute {
                    0.0
                } else {
                    error / value.abs().max(original.abs())
                }
            })
            .fold(0.0, f64::max);
        largest[name] = json!(relative);
    }
    for (row, profile) in rows.iter().zip(profiles) {
        let entry = outside.entry(row.column.clone()).or_default();
        let counts = &mut entry[usize::from(!row.is_below_floor())];
        let is_outside = |mut range: std::ops::Range<usize>| {
            range.any(|i| !evidence.admits(profile.values[i], row.expected[i]))
        };
        counts[0] += usize::from(is_outside(0..FULL));
        counts[1] += usize::from(is_outside(FULL..quantities));
    }
    let summary = json!({
        "rows": rows.len(),
        "outside_below_then_from_the_floor": outside,
        "max_relative": largest,
    });
    (outside, summary)
}

fn total(outside: &Outside) -> usize {
    outside.values().flatten().flatten().sum()
}

/// Rows whose u\* after the full profile is not the word of the original.
fn other_ustar(rows: &[&Row], profiles: &[Profile]) -> usize {
    rows.iter()
        .zip(profiles)
        .filter(|(row, profile)| profile.ustar_after.to_bits() != row.ustar_after.to_bits())
        .count()
}

fn write_report(ctx: &GpuContext, name: &str, shader: &str, mut report: Value) {
    report["schema"] = json!(format!("flexpart-gpu.ustar-floor-{name}.v1"));
    report["adapter"] = json!(GpuAdapterEvidence::from_context(ctx));
    report["shader_sha256"] = json!(sha256_hex(shader.replace("\r\n", "\n").as_bytes()));
    report["registration_sha256"] = json!(sha256_hex(text(REGISTRATION).as_bytes()));
    println!(
        "USTAR-FLOOR-746: path={name} adapter={:?} backend={:?} software_adapter={} {report}",
        ctx.adapter_info().name,
        ctx.adapter_info().backend,
        ctx.is_software_adapter()
    );
    let directory = Path::new(env!("CARGO_MANIFEST_DIR")).join(REPORTS);
    std::fs::create_dir_all(&directory).expect("report directory");
    let mut bytes = serde_json::to_vec_pretty(&report).expect("report");
    bytes.push(b'\n');
    std::fs::write(directory.join(format!("{name}.json")), bytes).expect("report");
}

#[test]
fn test_turbulence_ustar_floor_matches_original_in_each_regime() {
    let ctx = gpu_context::open().expect("device execution required");
    let evidence = read_evidence();
    let rows: Vec<&Row> = evidence.rows.iter().collect();
    let production = FUSED.replace("\r\n", "\n");
    let former = replace(
        &production,
        2,
        "    var ust = ust_in;",
        "    var ust = max(ust_in, NEUTRAL_USTAR_MIN);",
    );
    let unlimited = replace(
        &production,
        2,
        "        ust = max(ust, NEUTRAL_USTAR_MIN);\n",
        "",
    );
    let [candidate, former, unlimited] =
        [&production, &former, &unlimited].map(|source| run_fused(&ctx, source, &rows));
    let compared = |profiles: &[Profile]| compare(&evidence, &rows, profiles, QUANTITIES.len());
    let (outside, summary) = compared(&candidate);
    let (floor_everywhere, floor_summary) = compared(&former);
    let (no_floor, no_floor_summary) = compared(&unlimited);
    let changed_ustar = other_ustar(&rows, &candidate);

    let from_floor: Vec<usize> = (0..rows.len())
        .filter(|index| !rows[*index].is_below_floor())
        .collect();
    let bits = |profile: &Profile| profile.values.map(f32::to_bits);
    let changed_bits = from_floor
        .iter()
        .filter(|index| bits(&candidate[**index]) != bits(&former[**index]))
        .count();
    write_report(
        &ctx,
        "fused",
        FUSED,
        json!({
            "production": summary,
            "rows_with_another_ustar": changed_ustar,
            "rows_from_the_floor": from_floor.len(),
            "rows_from_the_floor_with_changed_bits": changed_bits,
            "controls": {"floor_everywhere": floor_summary, "no_floor": no_floor_summary},
        }),
    );

    assert_eq!(total(&outside), 0, "{outside:?}");
    assert_eq!(changed_ustar, 0, "u* for the later substeps");
    assert_eq!(from_floor.len(), 2 * 8 * 12);
    assert_eq!(changed_bits, 0, "bits for u* >= 1e-4 m/s");
    for row in rows.iter().step_by(7 * 12) {
        let is_neutral = row.branch == "neutral";
        let column = row.column.as_str();
        let [below, from] = floor_everywhere[column];
        assert_eq!(from, [0, 0], "floor_everywhere {column}");
        assert_eq!(below[0] > 0, !is_neutral, "floor_everywhere hanna {column}");
        // With w* = 0.65 m/s the short profile does not depend on so small a u*.
        if column != "unstable-flux" {
            assert_eq!(below[1] > 0, !is_neutral, "floor_everywhere short {column}");
        }
        let [below, from] = no_floor[column];
        assert_eq!(from, [0, 0], "no_floor {column}");
        assert_eq!(
            below.map(|count| count > 0),
            [is_neutral; 2],
            "no_floor {column}"
        );
    }
}

/// The unmodified kernel of validation mode and backward runs, with 1/L in the lane.
#[test]
fn test_turbulence_ustar_floor_separated_kernel_matches_original() {
    let ctx = gpu_context::open().expect("device execution required");
    let evidence = read_evidence();
    let rows: Vec<&Row> = evidence
        .rows
        .iter()
        .filter(|row| !row.is_at_bound())
        .collect();
    assert_eq!(rows.len(), 672 - 98);
    let lanes: Vec<[f32; 4]> = rows
        .iter()
        .map(|row| {
            let [ustar, wstar, length, height] = row.layer;
            [ustar, wstar, 1.0 / length, height]
        })
        .collect();
    let buffers = ParticleBuffers::from_particles(&ctx, &particles(&rows));
    let samples = PrescribedPblSamples::new(&ctx, &lanes);
    let profiles: Vec<Profile> =
        pollster::block_on(compute_hanna_params_gpu(&ctx, &buffers, &samples.inputs()))
            .expect("hanna")
            .iter()
            .map(|p| Profile {
                ustar_after: p.ust,
                values: [
                    p.sigu, p.sigv, p.sigw, p.dsigwdz, p.tlu, p.tlv, p.tlw, 0.0, 0.0, 0.0,
                ],
            })
            .collect();
    let (outside, summary) = compare(&evidence, &rows, &profiles, FULL);
    let changed_ustar = other_ustar(&rows, &profiles);
    write_report(
        &ctx,
        "separated",
        SEPARATED,
        json!({"production": summary, "rows_with_another_ustar": changed_ustar}),
    );
    assert_eq!(total(&outside), 0, "{outside:?}");
    assert_eq!(changed_ustar, 0, "u* for the later substeps");
}
