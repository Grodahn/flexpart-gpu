//! Standalone reproducer for #348; not part of the build or of any gate.
//!
//! `reproduce <shader.wgsl> <dispatches> <flag>` runs one compute shader with
//! one storage buffer on one device and prints its first three words. It uses
//! WARP unless `HARDWARE=1` is set, and DX12 unless `VULKAN=1` is set.
//!
//! Build it as its own crate with `wgpu = "=24.0.5"` and `pollster = "0.4"`.

use wgpu::util::DeviceExt;

const BUFFER_BYTES: usize = 16;

fn main() {
    let arguments: Vec<String> = std::env::args().skip(1).collect();
    let source = std::fs::read_to_string(&arguments[0]).expect("shader file");
    let dispatches: u32 = arguments[1].parse().expect("dispatch count");
    let flag: u32 = arguments[2].parse().expect("flag word");
    let is_set = |name| std::env::var_os(name).is_some();

    let instance = wgpu::Instance::new(&wgpu::InstanceDescriptor {
        backends: if is_set("VULKAN") {
            wgpu::Backends::VULKAN
        } else {
            wgpu::Backends::DX12
        },
        ..Default::default()
    });
    let adapter = pollster::block_on(instance.request_adapter(&wgpu::RequestAdapterOptions {
        force_fallback_adapter: !is_set("HARDWARE"),
        ..Default::default()
    }))
    .expect("adapter");
    eprintln!("{:?}", adapter.get_info());
    let (device, queue) =
        pollster::block_on(adapter.request_device(&Default::default(), None)).expect("device");

    let mut contents = [0_u8; BUFFER_BYTES];
    contents[..4].copy_from_slice(&flag.to_le_bytes());
    let data = device.create_buffer_init(&wgpu::util::BufferInitDescriptor {
        label: None,
        contents: &contents,
        usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_SRC,
    });
    let readback = device.create_buffer(&wgpu::BufferDescriptor {
        label: None,
        size: BUFFER_BYTES as u64,
        usage: wgpu::BufferUsages::MAP_READ | wgpu::BufferUsages::COPY_DST,
        mapped_at_creation: false,
    });
    let module = device.create_shader_module(wgpu::ShaderModuleDescriptor {
        label: None,
        source: wgpu::ShaderSource::Wgsl(source.into()),
    });
    let pipeline = device.create_compute_pipeline(&wgpu::ComputePipelineDescriptor {
        label: None,
        layout: None,
        module: &module,
        entry_point: Some("main"),
        compilation_options: Default::default(),
        cache: None,
    });
    let bindings = device.create_bind_group(&wgpu::BindGroupDescriptor {
        label: None,
        layout: &pipeline.get_bind_group_layout(0),
        entries: &[wgpu::BindGroupEntry {
            binding: 0,
            resource: data.as_entire_binding(),
        }],
    });

    for _ in 0..dispatches {
        let mut encoder = device.create_command_encoder(&Default::default());
        {
            let mut pass = encoder.begin_compute_pass(&Default::default());
            pass.set_pipeline(&pipeline);
            pass.set_bind_group(0, &bindings, &[]);
            pass.dispatch_workgroups(1, 1, 1);
        }
        queue.submit([encoder.finish()]);
        device.poll(wgpu::Maintain::Wait);
    }
    let mut encoder = device.create_command_encoder(&Default::default());
    encoder.copy_buffer_to_buffer(&data, 0, &readback, 0, BUFFER_BYTES as u64);
    queue.submit([encoder.finish()]);
    readback
        .slice(..)
        .map_async(wgpu::MapMode::Read, |result| result.expect("readback"));
    device.poll(wgpu::Maintain::Wait);
    let words: Vec<u32> = readback
        .slice(..)
        .get_mapped_range()
        .chunks_exact(4)
        .take(3)
        .map(|word| u32::from_le_bytes(word.try_into().expect("four bytes")))
        .collect();
    println!("{words:?}");
}
