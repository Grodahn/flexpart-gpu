//! Normal numbers of the two turbulence kernels, with the limit of FLEXPART 11.2 (#739).
//!
//! The rules are in `fixtures/turbulence/normal-limit-739-v1/registration.json`. The capture reads the
//! numbers of the production text; `scripts/turbulence/normal_distribution_739.py` judges them. The
//! step effect runs the unmodified production kernels.

#[path = "support/gpu_context.rs"]
mod gpu_context;
#[path = "support/prescribed_pbl.rs"]
mod prescribed_pbl;

use std::{env, fs, path::Path};

use flexpart_gpu::content_digest::sha256_hex;
use flexpart_gpu::gpu::{
    compute_hanna_params_gpu, download_buffer_typed, encode_langevin_fused_gpu,
    render_shader_with_workgroup_size, runtime_workgroup_size,
    update_particles_turbulence_langevin_gpu, GpuAdapterEvidence, GpuContext,
    LangevinFusedDispatchKernel, ParticleBuffers, WorkgroupKernel,
};
use flexpart_gpu::particles::{Particle, FLAG_ACTIVE};
use flexpart_gpu::pbl::PblState;
use flexpart_gpu::physics::{philox4x32, LangevinStep};
use prescribed_pbl::prescribed_pbl;
use serde_json::{json, Value};
use wgpu::util::DeviceExt;

const PROFILES: &str = include_str!("../src/shaders/hanna_profiles.wgsl");
const UPDATE: &str = include_str!("../src/shaders/langevin_update.wgsl");
const LANE_INPUTS: &str = include_str!("../src/shaders/turbulence_lane_inputs.wgsl");
const FUSED: &str = include_str!("../src/shaders/langevin_fused.wgsl");
const SEPARATED: &str = include_str!("../src/shaders/langevin.wgsl");
const PROFILE_ROWS: &str = include_str!("../fixtures/turbulence/substep-500-v1/output.txt");
const REGISTRATION: &str =
    include_str!("../fixtures/turbulence/normal-limit-739-v1/registration.json");

fn text_sha256(text: &str) -> String {
    sha256_hex(text.replace("\r\n", "\n").as_bytes())
}

fn registration() -> Value {
    serde_json::from_str(REGISTRATION).expect("registration")
}

/// The update file with one wrong transform.
fn wrong_update(name: &str) -> String {
    let (from, to) = match name {
        "unlimited" => (
            "return clamp(normals, vec2<f32>(-NORMAL_LIMIT), vec2<f32>(NORMAL_LIMIT));",
            "return normals;",
        ),
        "former_zero" => (
            "const UNIFORM_STEP: f32 = 1.0 / 16777216.0;",
            "const UNIFORM_STEP: f32 = 1.1754944e-38;",
        ),
        "radius_limit" => (
            "    let theta = TWO_PI * angle_uniform;\n    let normals = vec2<f32>(radius * cos(theta), radius * sin(theta));\n    return clamp(normals, vec2<f32>(-NORMAL_LIMIT), vec2<f32>(NORMAL_LIMIT));",
            "    let theta = TWO_PI * angle_uniform;\n    return min(radius, NORMAL_LIMIT) * vec2<f32>(cos(theta), sin(theta));",
        ),
        "native_log" => ("sqrt(-2.0 * log_uniform(", "sqrt(-2.0 * log("),
        _ => panic!("unknown control {name}"),
    };
    let update = UPDATE.replace("\r\n", "\n");
    assert_eq!(
        update.matches(from).count(),
        1,
        "production source changed: {from}"
    );
    update.replace(from, to)
}

/// Constants and generator of a production kernel with the update file and the probe. The particle
/// bindings and the step are left out.
fn probe(update: &str, kernel: &str) -> String {
    let (constants, _) = kernel.split_once("struct Particle").expect("constants");
    let (_, functions) = kernel.split_once("fn raise_key(").expect("RNG start");
    let end = ["fn select_eta_w(", "// Select the vertical", "// -----"]
        .iter()
        .filter_map(|marker| functions.find(marker))
        .min()
        .expect("RNG end");
    let probe = include_str!("support/normal_distribution_739.wgsl");
    format!(
        "{PROFILES}\n{update}\n{constants}fn raise_key({}\n{probe}",
        &functions[..end]
    )
}

fn capture(ctx: &GpuContext, shader: &str, forced_words: &[[u32; 2]], ids: u32) -> Vec<u8> {
    let module = ctx.load_shader("#739 normal probe", shader);
    let pipeline = ctx
        .device
        .create_compute_pipeline(&wgpu::ComputePipelineDescriptor {
            label: Some("#739 normal probe"),
            layout: None,
            module: &module,
            entry_point: Some("main"),
            compilation_options: wgpu::PipelineCompilationOptions::default(),
            cache: None,
        });
    let buffer = |label, contents: &[u8], usage| {
        ctx.device
            .create_buffer_init(&wgpu::util::BufferInitDescriptor {
                label: Some(label),
                contents,
                usage,
            })
    };
    let forced = buffer(
        "prescribed uniform words",
        bytemuck::cast_slice(forced_words),
        wgpu::BufferUsages::STORAGE,
    );
    let pairs = 3 * ids as usize + forced_words.len();
    // NaN sentinels make an unwritten lane a failed observation.
    let output = buffer(
        "observed normal pairs",
        bytemuck::cast_slice(&vec![[f32::NAN; 2]; pairs]),
        wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_SRC,
    );
    let bind_group = ctx.device.create_bind_group(&wgpu::BindGroupDescriptor {
        label: Some("#739 probe IO"),
        layout: &pipeline.get_bind_group_layout(0),
        entries: &[
            wgpu::BindGroupEntry {
                binding: 0,
                resource: forced.as_entire_binding(),
            },
            wgpu::BindGroupEntry {
                binding: 1,
                resource: output.as_entire_binding(),
            },
        ],
    });
    let mut encoder = ctx
        .device
        .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
    {
        let mut pass = encoder.begin_compute_pass(&wgpu::ComputePassDescriptor::default());
        pass.set_pipeline(&pipeline);
        pass.set_bind_group(0, &bind_group, &[]);
        let invocations = ids + u32::try_from(forced_words.len()).unwrap();
        pass.dispatch_workgroups(invocations.div_ceil(64), 1, 1);
    }
    ctx.submit_and_wait(encoder.finish()).expect("submission");
    pollster::block_on(download_buffer_typed::<f32>(
        ctx,
        &output,
        pairs * 2,
        "normal pairs",
    ))
    .expect("normal pair readback")
    .into_iter()
    .flat_map(f32::to_le_bytes)
    .collect()
}

#[test]
#[ignore = "writes a capture for scripts/turbulence/normal_distribution_739.py"]
fn test_normal_distribution_739_capture_device_pairs() {
    let directory = env::var("FLEXPART_GPU_739_OUTPUT").expect("fresh evidence directory");
    let revision = env::var("FLEXPART_GPU_CANDIDATE_REVISION").expect("candidate revision");
    let directory = Path::new(&directory);
    fs::create_dir(directory).expect("create fresh evidence directory");
    let numbers = &registration()["numbers"];
    let forced: Vec<[u32; 2]> = serde_json::from_value(numbers["forced_words"].clone()).unwrap();
    let ids = u32::try_from(numbers["ids"].as_u64().unwrap()).unwrap();

    let mut shaders = vec![
        ("fused", probe(UPDATE, FUSED)),
        ("separated", probe(UPDATE, SEPARATED)),
    ];
    for name in ["unlimited", "former_zero", "radius_limit", "native_log"] {
        shaders.push((name, probe(&wrong_update(name), FUSED)));
    }
    let ctx = gpu_context::open().expect("required GPU adapter");
    let mut readbacks = serde_json::Map::new();
    for (name, shader) in &shaders {
        let bytes = capture(&ctx, shader, &forced, ids);
        fs::write(directory.join(format!("{name}.wgsl")), shader).unwrap();
        fs::write(directory.join(format!("{name}.f32le")), &bytes).unwrap();
        readbacks.insert(
            (*name).into(),
            json!({
                "shader_sha256": sha256_hex(shader.as_bytes()),
                "output_sha256": sha256_hex(&bytes),
            }),
        );
    }
    let manifest = json!({
        "schema": "flexpart-gpu.normal-probe-739.v4",
        "revision": revision,
        "adapter": GpuAdapterEvidence::from_context(&ctx),
        "registration_sha256": text_sha256(REGISTRATION),
        "forced_words": forced,
        "sample_size": ids,
        "readbacks": readbacks,
    });
    fs::write(
        directory.join("capture.json"),
        serde_json::to_vec_pretty(&manifest).unwrap(),
    )
    .unwrap();
}

/// Coefficients of one vertical update from w/sigw = 0: `w' = drift + noise * eta`.
struct Update {
    /// ust, wst, L, h
    layer: [f64; 4],
    start_m: f64,
    sigw: f64,
    drift: f64,
    noise: f64,
}

/// The registered regimes at half the mixing height, with the original profile of #500.
fn updates(dt: f64) -> Vec<Update> {
    let source: Value = serde_json::from_str(include_str!(
        "../fixtures/turbulence/substep-500-v1/registration.json"
    ))
    .unwrap();
    source["regimes"]
        .as_array()
        .unwrap()
        .iter()
        .enumerate()
        .map(|(regime, layer)| {
            let layer = ["ust", "wst", "ol", "h"].map(|name| layer[name].as_f64().unwrap());
            let row = PROFILE_ROWS
                .lines()
                .map(|line| line.split_whitespace().collect::<Vec<_>>())
                .find(|row| {
                    row[0] == "H"
                        && row[1] == (regime + 1).to_string()
                        && (row[4].parse::<f64>().unwrap() - 0.5).abs() < 1.0e-6
                })
                .expect("original profile at half the mixing height");
            let value = |column: usize| row[column].parse::<f64>().unwrap();
            let (sigw, slope, time) = (value(7), value(8), value(11));
            let ratio = dt / time;
            let (drift, noise) = if ratio < 0.5 {
                (dt * slope, (2.0 * ratio).sqrt())
            } else {
                let kept = (-ratio).exp();
                (time * (1.0 - kept) * slope, (1.0 - kept * kept).sqrt())
            };
            Update {
                layer,
                start_m: value(3),
                sigw,
                drift,
                noise,
            }
        })
        .collect()
}

fn variance(values: &[f64]) -> f64 {
    let count = values.len() as f64;
    let mean = values.iter().sum::<f64>() / count;
    values
        .iter()
        .map(|value| (value - mean).powi(2))
        .sum::<f64>()
        / count
}

fn equal(value: f64, expected: f64) -> bool {
    let error = (value - expected).abs();
    error <= 1.0e-4 || error <= 1.0e-4 * value.abs().max(expected.abs())
}

/// Variance, largest magnitude and two quantiles of the magnitude (nearest rank).
fn summary(values: &[f64]) -> Value {
    let mut magnitudes: Vec<f64> = values.iter().map(|value| value.abs()).collect();
    magnitudes.sort_by(f64::total_cmp);
    let rank = |level: f64| magnitudes[(level * values.len() as f64).ceil() as usize - 1];
    json!({"variance": variance(values), "largest": rank(1.0), "q99": rank(0.99), "q999": rank(0.999)})
}

#[test]
fn test_normal_limit_step_effect_follows_the_registered_prediction() {
    let rule = &registration()["step_effect"]["step"];
    let dt = rule["dt_s"].as_f64().unwrap();
    let ids = usize::try_from(rule["ids"].as_u64().unwrap()).unwrap();
    let key: [u32; 2] =
        serde_json::from_value(registration()["numbers"]["key"].clone()).expect("key");
    let step = LangevinStep {
        dt_seconds: dt as f32,
        rho_grad_over_rho: 0.0,
        n_substeps: 1,
    };
    let ctx = gpu_context::open().expect("device execution required");
    let production = LangevinFusedDispatchKernel::new(&ctx);
    let mut unlimited = LangevinFusedDispatchKernel::new(&ctx);
    let source = [PROFILES, &wrong_update("unlimited"), LANE_INPUTS, FUSED].concat();
    let size = runtime_workgroup_size(&ctx, WorkgroupKernel::Langevin);
    let shader = ctx.load_shader(
        "#739 unlimited",
        &render_shader_with_workgroup_size(&source, size),
    );
    unlimited.pipeline = ctx.create_compute_pipeline(
        "#739 unlimited",
        &shader,
        "main",
        &[&unlimited.bind_group_layout],
    );

    let mut report = Vec::new();
    for (regime, update) in updates(dt).iter().enumerate() {
        let counter = [0, 0, 739, u32::try_from(regime).unwrap()];
        let numbers: Vec<f64> = (0..ids)
            .map(|id| {
                let address = [
                    u32::try_from(id).unwrap(),
                    counter[1],
                    counter[2],
                    counter[3],
                ];
                let words = philox4x32(address, key);
                let uniform = |word: u32| f64::from(word >> 8) / 2.0_f64.powi(24);
                let radius = (-2.0 * uniform(words[2]).max(2.0_f64.powi(-24)).ln()).sqrt();
                radius * (std::f64::consts::TAU * uniform(words[3])).cos()
            })
            .collect();
        let limited: Vec<f64> = numbers.iter().map(|eta| eta.clamp(-3.0, 3.0)).collect();

        let [ust, wst, ol, h] = update.layer;
        let mut pbl = PblState::new(1, 1);
        pbl.ustar[[0, 0]] = ust as f32;
        pbl.wstar[[0, 0]] = wst as f32;
        pbl.oli[[0, 0]] = (1.0 / ol) as f32;
        pbl.hmix[[0, 0]] = h as f32;
        let mut start: Particle = bytemuck::Zeroable::zeroed();
        start.pos_z = update.start_m as f32;
        start.flags = FLAG_ACTIVE;
        start.cbt = 1;
        let particles = vec![start; ids];
        let lanes = prescribed_pbl(&ctx, &pbl, &particles);

        for (arm, expected) in [
            ("fused", &limited),
            ("separated", &limited),
            ("unlimited", &numbers),
        ] {
            let buffers = ParticleBuffers::from_particles(&ctx, &particles);
            if arm == "separated" {
                let hanna =
                    pollster::block_on(compute_hanna_params_gpu(&ctx, &buffers, &lanes.inputs()))
                        .expect("hanna");
                update_particles_turbulence_langevin_gpu(
                    &ctx, &buffers, &hanna, step, key, counter,
                )
                .expect("dispatch");
            } else {
                let kernel = if arm == "fused" {
                    &production
                } else {
                    &unlimited
                };
                let mut encoder = ctx
                    .device
                    .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
                encode_langevin_fused_gpu(
                    &ctx,
                    &buffers,
                    &lanes.inputs(),
                    step,
                    key,
                    counter,
                    kernel,
                    &mut encoder,
                )
                .expect("dispatch");
                ctx.queue.submit(Some(encoder.finish()));
            }
            let moved = pollster::block_on(buffers.download_particles(&ctx)).expect("readback");
            assert_eq!(moved.len(), ids);

            let mut reflections = 0_u32;
            for (id, (particle, eta)) in moved.iter().zip(expected).enumerate() {
                let context = format!("{arm}, regime {regime}, id {}", id + 1);
                let velocity = update.drift + update.noise * eta;
                assert!(
                    equal(
                        f64::from(particle.turb_w) * update.sigw,
                        velocity * update.sigw
                    ),
                    "velocity of {context}: {} instead of {velocity}",
                    particle.turb_w
                );
                let displacement = velocity * update.sigw * dt;
                assert!(displacement.abs() <= h, "displacement beyond h: {context}");
                let end = update.start_m + displacement;
                let (end, sign) = if end < 0.0 {
                    (-end, -1)
                } else if end > h {
                    (2.0 * h - end, -1)
                } else {
                    (end, 1)
                };
                reflections += u32::from(sign == -1);
                assert_eq!(particle.cbt, sign, "reflection of {context}");
                assert!(
                    equal(
                        (f64::from(particle.pos_z) - update.start_m) / dt,
                        (end - update.start_m) / dt
                    ),
                    "height of {context}: {} instead of {end} m",
                    particle.pos_z
                );
            }
            let velocities: Vec<f64> = moved.iter().map(|p| f64::from(p.turb_w)).collect();
            let ratio = variance(&velocities) / (update.noise.powi(2) * variance(expected));
            assert!(
                (ratio - 1.0).abs() <= 1.0e-4,
                "variance of {arm}, regime {regime}: {ratio} of the prediction"
            );
            report.push(json!({
                "regime": regime, "arm": arm, "variance_over_prediction": ratio,
                "w_over_sigw": summary(&velocities), "reflections": reflections,
                "numbers_beyond_3": expected.iter().filter(|eta| eta.abs() > 3.0).count(),
            }));
        }
    }
    let directory = Path::new(env!("CARGO_MANIFEST_DIR")).join("target/ci-gate/normal-limit-739");
    fs::create_dir_all(&directory).expect("report directory");
    let mut bytes = serde_json::to_vec_pretty(&json!({
        "schema": "flexpart-gpu.normal-limit-step-effect.v1",
        "adapter": GpuAdapterEvidence::from_context(&ctx),
        "registration_sha256": text_sha256(REGISTRATION),
        "original_profiles_sha256": text_sha256(PROFILE_ROWS),
        "shader_sha256": {
            "profiles": text_sha256(PROFILES), "update": text_sha256(UPDATE),
            "lane_inputs": text_sha256(LANE_INPUTS), "fused": text_sha256(FUSED),
            "separated": text_sha256(SEPARATED),
        },
        "ids": ids,
        "rows": report,
    }))
    .unwrap();
    bytes.push(b'\n');
    fs::write(directory.join("step-effect.json"), bytes).expect("report");
    println!(
        "NORMAL-LIMIT-739: adapter={:?} software_adapter={} steps={}",
        ctx.adapter_info().name,
        ctx.is_software_adapter(),
        3 * 6 * ids
    );
}
