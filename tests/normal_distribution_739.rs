//! Deferred isolated WGSL probe of the two Langevin normal transforms.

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

fn capture(ctx: &GpuContext, shader: &str) -> Vec<u8> {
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
            entry_point: Some("main"),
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
    let pair_count = SAMPLE_SIZE as usize * 3 + FORCED_WORDS.len();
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
        let invocations = SAMPLE_SIZE + u32::try_from(FORCED_WORDS.len()).unwrap();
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
        let bytes = capture(&ctx, &shader);
        fs::write(directory.join(format!("{name}.wgsl")), &shader).unwrap();
        fs::write(directory.join(format!("{name}.f32le")), &bytes).unwrap();
        routes.insert(
            name.into(),
            json!({
                "production_source_sha256": sha256(source.as_bytes()),
                "shader_sha256": sha256(shader.as_bytes()),
                "output_sha256": sha256(&bytes),
            }),
        );
    }
    let manifest = json!({
        "schema": "flexpart-gpu.normal-probe-739.v1",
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
