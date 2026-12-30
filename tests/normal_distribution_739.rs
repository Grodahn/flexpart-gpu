//! Isolated WGSL probe of the two Langevin normal transforms.

use std::{env, fs, path::Path};

use flexpart_gpu::gpu::{download_buffer_typed, GpuAdapterEvidence, GpuContext};
use serde_json::json;
use sha2::{Digest, Sha256};
use wgpu::util::DeviceExt;

#[path = "support/gpu_context.rs"]
mod gpu_context;

const SAMPLE_SIZE: u32 = 65_536;
const FORCED_WORDS: [[u32; 2]; 9] = [
    [0, 0],
    [0, 1 << 26],
    [0, 1 << 29],
    [0, 1 << 30],
    [0, 1 << 31],
    [0, 3 << 30],
    [1 << 8, 1 << 26],
    [u32::MAX, u32::MAX],
    [1 << 31, 0],
];

fn shader(source: &str) -> String {
    // Keep the production constants and RNG functions verbatim, omitting
    // the particle bindings and update that this isolated probe does not use.
    let (constants, _) = source.split_once("struct Particle").expect("constants");
    let (_, functions) = source.split_once("fn raise_key(").expect("RNG start");
    let (functions, _) = functions.split_once("fn select_eta_w(").expect("RNG end");
    let probe = include_str!("support/normal_distribution_739.wgsl");
    format!("{constants}fn raise_key({functions}\n{probe}")
}

fn sha256(bytes: &[u8]) -> String {
    format!("{:x}", Sha256::digest(bytes))
}

fn trace_shader(shader: &str, logarithm: &str) -> String {
    // Expose the same radius calculation in a second entry point so the
    // ordinary sample and its pipeline do not depend on instrumentation.
    let (_, body) = shader
        .split_once("fn box_muller_normals(u0: f32, u1: f32) -> vec2<f32> {")
        .expect("normal function signature");
    let radius_expression = format!("    let radius = sqrt(-2.0 * {logarithm}(radius_uniform));");
    let (setup, _) = body
        .split_once(radius_expression.as_str())
        .expect("production radius expression");
    let dispatch = include_str!("support/normal_trace_739.wgsl");
    format!(
        "{shader}\nfn trace_box_muller(u0: f32, u1: f32) -> vec4<f32> {{{setup}    \
         let radius_log = {logarithm}(radius_uniform);\n    \
         let radius = sqrt(-2.0 * radius_log);\n    \
         return vec4<f32>(u0, radius_uniform, radius_log, radius);\n}}\n{dispatch}"
    )
}

fn capture(
    ctx: &GpuContext,
    shader: &str,
    entry_point: &str,
    invocations: u32,
    pair_count: usize,
) -> Vec<u8> {
    let module = ctx
        .device
        .create_shader_module(wgpu::ShaderModuleDescriptor {
            label: Some("#739 normal probe"),
            source: wgpu::ShaderSource::Wgsl(shader.into()),
        });
    let pipeline = ctx
        .device
        .create_compute_pipeline(&wgpu::ComputePipelineDescriptor {
            label: Some("#739 normal probe"),
            layout: None,
            module: &module,
            entry_point: Some(entry_point),
            compilation_options: wgpu::PipelineCompilationOptions::default(),
            cache: None,
        });
    let forced = ctx
        .device
        .create_buffer_init(&wgpu::util::BufferInitDescriptor {
            label: Some("prescribed uniform words"),
            contents: bytemuck::cast_slice(&FORCED_WORDS),
            usage: wgpu::BufferUsages::STORAGE,
        });
    // NaN sentinels make an unwritten lane a failed observation.
    let output = ctx
        .device
        .create_buffer_init(&wgpu::util::BufferInitDescriptor {
            label: Some("observed normal pairs"),
            contents: bytemuck::cast_slice(&vec![[f32::NAN; 2]; pair_count]),
            usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_SRC,
        });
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
        pass.dispatch_workgroups(invocations.div_ceil(64), 1, 1);
    }
    ctx.submit_and_wait(encoder.finish()).expect("submission");
    pollster::block_on(download_buffer_typed::<f32>(
        ctx,
        &output,
        pair_count * 2,
        "normal pairs",
    ))
    .expect("normal pair readback")
    .into_iter()
    .flat_map(f32::to_le_bytes)
    .collect()
}

fn record_route(
    ctx: &GpuContext,
    directory: &Path,
    name: &str,
    shader: &str,
    logarithm: &str,
) -> serde_json::Value {
    let forced_count = u32::try_from(FORCED_WORDS.len()).unwrap();
    let bytes = capture(
        ctx,
        shader,
        "main",
        SAMPLE_SIZE + forced_count,
        SAMPLE_SIZE as usize * 3 + FORCED_WORDS.len(),
    );
    let trace_shader = trace_shader(shader, logarithm);
    let trace = capture(
        ctx,
        &trace_shader,
        "trace_forced",
        forced_count,
        2 * FORCED_WORDS.len(),
    );
    fs::write(directory.join(format!("{name}.wgsl")), shader).unwrap();
    fs::write(directory.join(format!("{name}.f32le")), &bytes).unwrap();
    fs::write(directory.join(format!("{name}-trace.wgsl")), &trace_shader).unwrap();
    fs::write(directory.join(format!("{name}-trace.f32le")), &trace).unwrap();
    json!({
        "shader_sha256": sha256(shader.as_bytes()),
        "output_sha256": sha256(&bytes),
        "trace_shader_sha256": sha256(trace_shader.as_bytes()),
        "trace_output_sha256": sha256(&trace),
    })
}

#[test]
#[ignore = "requires an explicitly scheduled WGSL qualification adapter"]
fn test_normal_distribution_739_capture_device_pairs() {
    let directory = env::var("FLEXPART_GPU_739_OUTPUT").expect("fresh evidence directory");
    let revision = env::var("FLEXPART_GPU_CANDIDATE_REVISION").expect("candidate revision");
    let directory = Path::new(&directory);
    fs::create_dir(directory).expect("create fresh evidence directory");
    let ctx = gpu_context::open().expect("required GPU adapter");
    let sources = [
        ("fused", include_str!("../src/shaders/langevin_fused.wgsl")),
        ("separated", include_str!("../src/shaders/langevin.wgsl")),
    ];
    let mut routes = serde_json::Map::new();
    for (name, source) in sources {
        let shader = shader(source);
        let mut baseline = record_route(&ctx, directory, name, &shader, "log");
        let native_log = "log(radius_uniform)";
        assert_eq!(shader.matches(native_log).count(), 1);
        let stable = shader.replace(native_log, "stable_log_near_one(radius_uniform)");
        let helper = include_str!("support/normal_stable_log_739.wgsl");
        let stable = format!("{stable}\n{helper}");
        baseline["production_source_sha256"] = json!(sha256(source.as_bytes()));
        baseline["stable_near_one"] = record_route(
            &ctx,
            directory,
            &format!("{name}-stable"),
            &stable,
            "stable_log_near_one",
        );
        routes.insert(name.into(), baseline);
    }
    let manifest = json!({
        "schema": "flexpart-gpu.normal-probe-739.v3",
        "revision": revision,
        "adapter": GpuAdapterEvidence::from_context(&ctx),
        "forced_words": FORCED_WORDS,
        "sample_size": SAMPLE_SIZE,
        "routes": routes,
    });
    fs::write(
        directory.join("capture.json"),
        serde_json::to_vec_pretty(&manifest).unwrap(),
    )
    .unwrap();
}
