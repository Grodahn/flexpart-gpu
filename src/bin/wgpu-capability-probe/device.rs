//! Isolated devices of the probe. Nothing here is shared with the production `GpuContext`.

use anyhow::{anyhow, bail, ensure, Context, Result};
use serde_json::{json, Value};
use std::time::Duration;
use wgpu::util::DeviceExt;

/// Longest wait for one probe submission.
const WAIT_LIMIT: Duration = Duration::from_secs(50);

pub struct ProbeDevice {
    pub device: wgpu::Device,
    pub queue: wgpu::Queue,
}

/// The backend that `WGPU_BACKEND` names. The probe never chooses one itself.
pub fn backend() -> Result<wgpu::Backends> {
    match std::env::var("WGPU_BACKEND").as_deref() {
        Ok("vulkan") => Ok(wgpu::Backends::VULKAN),
        Ok("dx12") => Ok(wgpu::Backends::DX12),
        other => bail!("WGPU_BACKEND must be vulkan or dx12, not {other:?}"),
    }
}

pub fn instance(thresholds: wgpu::MemoryBudgetThresholds) -> Result<wgpu::Instance> {
    let mut descriptor = wgpu::InstanceDescriptor::new_without_display_handle();
    descriptor.backends = backend()?;
    descriptor.memory_budget_thresholds = thresholds;
    descriptor.backend_options.dx12.shader_compiler = match std::env::var("PROBE_DXC") {
        Ok(dxc_path) => wgpu::Dx12Compiler::DynamicDxc { dxc_path },
        Err(_) => wgpu::Dx12Compiler::Fxc,
    };
    Ok(wgpu::Instance::new(descriptor))
}

pub fn adapters(instance: &wgpu::Instance) -> Result<Vec<wgpu::Adapter>> {
    Ok(pollster::block_on(instance.enumerate_adapters(backend()?)))
}

/// The one adapter whose name contains `PROBE_ADAPTER`.
pub fn adapter(instance: &wgpu::Instance) -> Result<wgpu::Adapter> {
    let wanted = std::env::var("PROBE_ADAPTER").context("PROBE_ADAPTER is not set")?;
    adapters(instance)?
        .into_iter()
        .find(|adapter| adapter.get_info().name.contains(&wanted))
        .ok_or_else(|| anyhow!("no adapter named {wanted}"))
}

/// Provenance of one adapter, with the subgroup sizes that it can use.
pub fn identity(adapter: &wgpu::Adapter) -> Value {
    let info = adapter.get_info();
    json!({
        "name": info.name, "backend": format!("{:?}", info.backend),
        "type": format!("{:?}", info.device_type), "vendor": info.vendor, "device": info.device,
        "driver": info.driver, "driver_info": info.driver_info,
        "subgroup_size": [info.subgroup_min_size, info.subgroup_max_size],
    })
}

/// Open a device with exactly `features`, or `None` when the adapter lacks one of them.
pub fn open(adapter: &wgpu::Adapter, features: wgpu::Features) -> Result<Option<ProbeDevice>> {
    if !adapter.features().contains(features) {
        return Ok(None);
    }
    let mut required_limits = wgpu::Limits::default();
    if features.contains(wgpu::Features::IMMEDIATES) {
        required_limits.max_immediate_size = adapter.limits().max_immediate_size;
    }
    let (device, queue) = pollster::block_on(adapter.request_device(&wgpu::DeviceDescriptor {
        label: Some("capability probe"),
        required_features: features,
        required_limits,
        ..wgpu::DeviceDescriptor::default()
    }))?;
    Ok(Some(ProbeDevice { device, queue }))
}

impl ProbeDevice {
    /// Run `work` and return the first device error of any kind that it causes.
    pub fn caught<T>(&self, work: impl FnOnce() -> T) -> (T, Option<String>) {
        let internal = self.device.push_error_scope(wgpu::ErrorFilter::Internal);
        let memory = self.device.push_error_scope(wgpu::ErrorFilter::OutOfMemory);
        let validation = self.device.push_error_scope(wgpu::ErrorFilter::Validation);
        let value = work();
        let errors = [validation, memory, internal].map(|scope| pollster::block_on(scope.pop()));
        let first = errors.into_iter().flatten().next();
        (value, first.map(|error| format!("{error:?}")))
    }

    pub fn pipeline(&self, source: &str) -> Result<wgpu::ComputePipeline> {
        let (pipeline, error) = self.caught(|| {
            let module = self
                .device
                .create_shader_module(wgpu::ShaderModuleDescriptor {
                    label: None,
                    source: wgpu::ShaderSource::Wgsl(source.into()),
                });
            self.device
                .create_compute_pipeline(&wgpu::ComputePipelineDescriptor {
                    label: None,
                    layout: None,
                    module: &module,
                    entry_point: Some("main"),
                    compilation_options: wgpu::PipelineCompilationOptions::default(),
                    cache: None,
                })
        });
        error.map_or(Ok(pipeline), |error| bail!("pipeline: {error}"))
    }

    pub fn upload(&self, bytes: &[u8]) -> wgpu::Buffer {
        self.device
            .create_buffer_init(&wgpu::util::BufferInitDescriptor {
                label: None,
                contents: bytes,
                usage: wgpu::BufferUsages::STORAGE
                    | wgpu::BufferUsages::COPY_SRC
                    | wgpu::BufferUsages::COPY_DST,
            })
    }

    pub fn bind(
        &self,
        pipeline: &wgpu::ComputePipeline,
        buffers: &[wgpu::Buffer],
    ) -> wgpu::BindGroup {
        let entries: Vec<_> = buffers
            .iter()
            .zip(0..)
            .map(|(buffer, binding)| wgpu::BindGroupEntry {
                binding,
                resource: buffer.as_entire_binding(),
            })
            .collect();
        self.device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: None,
            layout: &pipeline.get_bind_group_layout(0),
            entries: &entries,
        })
    }

    pub fn submit(&self, commands: wgpu::CommandBuffer) -> Result<wgpu::SubmissionIndex> {
        self.queue
            .submit([commands])
            .context("the device refused a submission")
    }

    pub fn wait(&self, submission: wgpu::SubmissionIndex) -> Result<()> {
        self.device.poll(wgpu::PollType::Wait {
            submission_index: Some(submission),
            timeout: Some(WAIT_LIMIT),
        })?;
        Ok(())
    }

    /// Copy a whole buffer to the host. The mapping is part of the commands that fill it.
    pub fn download(&self, source: &wgpu::Buffer) -> Result<Vec<u8>> {
        let staging = self.device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("probe readback"),
            size: source.size(),
            usage: wgpu::BufferUsages::MAP_READ | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });
        let mut encoder = self
            .device
            .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
        encoder.copy_buffer_to_buffer(source, 0, &staging, 0, source.size());
        let (sender, receiver) = std::sync::mpsc::channel();
        encoder.map_buffer_on_submit(&staging, wgpu::MapMode::Read, .., move |result| {
            let _ = sender.send(result);
        });
        let submission = self.submit(encoder.finish())?;
        self.wait(submission)?;
        receiver.recv()??;
        let bytes = staging.slice(..).get_mapped_range()?.to_vec();
        Ok(bytes)
    }

    /// Dispatch `source` once on storage buffers with the given contents, then read all back.
    pub fn run(&self, source: &str, contents: &[&[u8]], groups: u32) -> Result<Vec<Vec<u8>>> {
        let (result, error) = self.caught(|| -> Result<Vec<Vec<u8>>> {
            let pipeline = self.pipeline(source)?;
            let buffers: Vec<_> = contents.iter().map(|bytes| self.upload(bytes)).collect();
            let bindings = self.bind(&pipeline, &buffers);
            let mut encoder = self
                .device
                .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
            {
                let mut pass = encoder.begin_compute_pass(&wgpu::ComputePassDescriptor::default());
                pass.set_pipeline(&pipeline);
                pass.set_bind_group(0, &bindings, &[]);
                pass.dispatch_workgroups(groups, 1, 1);
            }
            let submission = self.submit(encoder.finish())?;
            self.wait(submission)?;
            buffers.iter().map(|buffer| self.download(buffer)).collect()
        });
        ensure!(error.is_none(), "device error: {error:?}");
        result
    }
}
