//! What every adapter of one backend offers, and what production asks for.

use crate::device::{adapters, backend, identity, instance};
use anyhow::Result;
use flexpart_gpu::gpu::{GpuAdapterOptions, GpuContext};
use serde_json::{json, Value};

fn features(set: wgpu::Features) -> Vec<&'static str> {
    set.iter_names().map(|(name, _)| name).collect()
}

fn limits(limits: &wgpu::Limits) -> Value {
    json!({
        "max_buffer_size": limits.max_buffer_size,
        "max_storage_buffer_binding_size": limits.max_storage_buffer_binding_size,
        "max_uniform_buffer_binding_size": limits.max_uniform_buffer_binding_size,
        "max_storage_buffers_per_shader_stage": limits.max_storage_buffers_per_shader_stage,
        "max_bind_groups": limits.max_bind_groups,
        "max_immediate_size": limits.max_immediate_size,
        "min_uniform_buffer_offset_alignment": limits.min_uniform_buffer_offset_alignment,
        "min_storage_buffer_offset_alignment": limits.min_storage_buffer_offset_alignment,
        "max_compute_workgroup_storage_size": limits.max_compute_workgroup_storage_size,
        "max_compute_invocations_per_workgroup": limits.max_compute_invocations_per_workgroup,
        "max_compute_workgroups_per_dimension": limits.max_compute_workgroups_per_dimension,
    })
}

/// The production context on the same backend. The software adapter has to be asked for.
fn production() -> Result<Value> {
    let context = pollster::block_on(GpuContext::with_options(GpuAdapterOptions::from_env()))?;
    let device = &context.device;
    Ok(json!({
        "adapter": context.device_name(),
        "requested_features": features(device.features()),
        "device_limits": limits(&device.limits()),
    }))
}

pub fn run() -> Result<Value> {
    let instance = instance(wgpu::MemoryBudgetThresholds::default())?;
    let adapters: Vec<_> = adapters(&instance)?
        .iter()
        .map(|adapter| {
            let downlevel = adapter.get_downlevel_capabilities();
            json!({
                "identity": identity(adapter),
                "features": features(adapter.features()),
                "limits": limits(&adapter.limits()),
                "downlevel": downlevel.flags.iter_names().map(|(name, _)| name).collect::<Vec<_>>(),
                "webgpu_compliant": downlevel.is_webgpu_compliant(),
                "shader_model": format!("{:?}", downlevel.shader_model),
            })
        })
        .collect();
    Ok(json!({
        "backends": format!("{:?}", backend()?), "adapters": adapters, "production": production()?,
    }))
}
