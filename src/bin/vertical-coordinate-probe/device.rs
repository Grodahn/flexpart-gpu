//! Buffers and pipelines of the probe on the repository-wide `GpuContext`.

use anyhow::Result;
use flexpart_gpu::gpu::buffers::wait_for_submitted_work;
use flexpart_gpu::gpu::GpuContext;
use wgpu::util::DeviceExt;

/// One compute pipeline with an explicit layout.
pub struct Kernel {
    layout: wgpu::BindGroupLayout,
    pub pipeline: wgpu::ComputePipeline,
}

impl Kernel {
    pub fn new(
        context: &GpuContext,
        label: &str,
        source: &str,
        bindings: &[wgpu::BufferBindingType],
    ) -> Self {
        let entries: Vec<_> = bindings
            .iter()
            .zip(0..)
            .map(|(&ty, binding)| wgpu::BindGroupLayoutEntry {
                binding,
                visibility: wgpu::ShaderStages::COMPUTE,
                ty: wgpu::BindingType::Buffer {
                    ty,
                    has_dynamic_offset: false,
                    min_binding_size: None,
                },
                count: None,
            })
            .collect();
        let layout = context
            .device
            .create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
                label: Some(label),
                entries: &entries,
            });
        let module = context.load_shader(label, source);
        let pipeline = context.create_compute_pipeline(label, &module, "main", &[&layout]);
        Self { layout, pipeline }
    }

    pub fn bind(&self, context: &GpuContext, buffers: &[&wgpu::Buffer]) -> wgpu::BindGroup {
        let entries: Vec<_> = buffers
            .iter()
            .zip(0..)
            .map(|(buffer, binding)| wgpu::BindGroupEntry {
                binding,
                resource: buffer.as_entire_binding(),
            })
            .collect();
        context
            .device
            .create_bind_group(&wgpu::BindGroupDescriptor {
                label: None,
                layout: &self.layout,
                entries: &entries,
            })
    }
}

pub fn upload(context: &GpuContext, bytes: &[u8], usage: wgpu::BufferUsages) -> wgpu::Buffer {
    context
        .device
        .create_buffer_init(&wgpu::util::BufferInitDescriptor {
            label: None,
            contents: bytes,
            usage: usage | wgpu::BufferUsages::COPY_SRC,
        })
}

/// Copy the first `bytes` of a device buffer to the host.
pub fn download(context: &GpuContext, source: &wgpu::Buffer, bytes: u64) -> Result<Vec<u32>> {
    let staging = context.device.create_buffer(&wgpu::BufferDescriptor {
        label: Some("probe readback"),
        size: bytes,
        usage: wgpu::BufferUsages::MAP_READ | wgpu::BufferUsages::COPY_DST,
        mapped_at_creation: false,
    });
    let mut encoder = context
        .device
        .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
    encoder.copy_buffer_to_buffer(source, 0, &staging, 0, bytes);
    context.submit_and_wait(encoder.finish())?;
    let slice = staging.slice(..);
    let (sender, receiver) = std::sync::mpsc::channel();
    slice.map_async(wgpu::MapMode::Read, move |result| {
        let _ = sender.send(result);
    });
    wait_for_submitted_work(context)?;
    receiver.recv()??;
    let words = bytemuck::cast_slice(&slice.get_mapped_range()?).to_vec();
    Ok(words)
}
