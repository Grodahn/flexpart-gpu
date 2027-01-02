//! Fused Hanna + Langevin GPU dispatch.
//!
//! Computes Hanna PBL turbulence parameters inline from the PBL values of each lane and
//! applies the Langevin turbulent velocity update in a single dispatch,
//! eliminating the intermediate HannaParams buffer and one dispatch barrier.
//!
//! This is the **default production path** for turbulence. The separated
//! Hanna → Langevin path (`hanna.rs` + `langevin.rs`) is used only when
//! `FLEXPART_GPU_VALIDATION=1` for scientific debugging.

use bytemuck::{Pod, Zeroable};
use thiserror::Error;
use wgpu::util::DeviceExt;

use crate::physics::{LangevinStep, PhiloxCounter, PhiloxKey};

use super::turbulence_inputs::lane_kernel_source;
use super::{
    render_shader_with_workgroup_size, runtime_workgroup_size, GpuContext, ParticleBuffers,
    TurbulenceInputs, WorkgroupKernel,
};

/// Shared profile and update sources, prepended to the kernel. See there for the FLEXPART origin.
pub(super) const SHADER_TEMPLATE: &str = concat!(
    include_str!("../shaders/hanna_profiles.wgsl"),
    include_str!("../shaders/langevin_update.wgsl"),
    include_str!("../shaders/turbulence_lane_inputs.wgsl"),
    include_str!("../shaders/langevin_fused.wgsl"),
);

/// Reusable fused Hanna+Langevin dispatch kernel objects.
pub struct LangevinFusedDispatchKernel {
    pub bind_group_layout: wgpu::BindGroupLayout,
    pub pipeline: wgpu::ComputePipeline,
    workgroup_size_x: u32,
}

impl LangevinFusedDispatchKernel {
    #[must_use]
    pub fn new(ctx: &GpuContext) -> Self {
        let workgroup_size_x = runtime_workgroup_size(ctx, WorkgroupKernel::Langevin);
        let shader_source = render_shader_with_workgroup_size(
            &lane_kernel_source(SHADER_TEMPLATE),
            workgroup_size_x,
        );
        #[cfg(test)]
        let shader_source = super::turbulence_inputs::with_prescribed_layer_numbers(shader_source);
        let shader = ctx.load_shader("langevin_fused_shader", &shader_source);

        let storage = |binding: u32, read_only: bool| wgpu::BindGroupLayoutEntry {
            binding,
            visibility: wgpu::ShaderStages::COMPUTE,
            ty: wgpu::BindingType::Buffer {
                ty: wgpu::BufferBindingType::Storage { read_only },
                has_dynamic_offset: false,
                min_binding_size: None,
            },
            count: None,
        };

        let bind_group_layout =
            ctx.device
                .create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
                    label: Some("langevin_fused_bgl"),
                    entries: &[
                        storage(0, false), // particles
                        storage(1, true),  // sampled PBL values
                        storage(2, true),  // lane status
                        storage(3, true),  // permit of the gate
                        storage(4, false), // run status
                        storage(5, true),  // density pairs
                        storage(6, true),  // kept pairs
                        wgpu::BindGroupLayoutEntry {
                            binding: 7,
                            visibility: wgpu::ShaderStages::COMPUTE,
                            ty: wgpu::BindingType::Buffer {
                                ty: wgpu::BufferBindingType::Uniform,
                                has_dynamic_offset: false,
                                min_binding_size: None,
                            },
                            count: None,
                        },
                    ],
                });

        let pipeline = ctx.create_compute_pipeline(
            "langevin_fused_pipeline",
            &shader,
            "main",
            &[&bind_group_layout],
        );

        Self {
            bind_group_layout,
            pipeline,
            workgroup_size_x,
        }
    }
}

#[repr(C)]
#[derive(Debug, Clone, Copy, Pod, Zeroable)]
struct FusedLangevinParams {
    key0: u32,
    key1: u32,
    counter0: u32,
    counter1: u32,
    counter2: u32,
    counter3: u32,
    particle_count: u32,
    n_substeps: u32,
    dt_seconds: f32,
    rho_grad_over_rho: f32,
    gate_workgroups: u32,
    fatal_word: u32,
    pair_stride: u32,
    logical_population: u32,
    _pad1: u32,
    _pad2: u32,
}

#[derive(Debug, Error)]
pub enum GpuLangevinFusedError {
    #[error(transparent)]
    LogicalPhilox(#[from] crate::physics::LogicalPhiloxError),
    #[error("invalid dt_seconds: {dt_seconds}")]
    InvalidTimeStep { dt_seconds: f32 },
    #[error("PBL values exist for {lanes} lanes, but the dispatch covers {particle_slots} slots")]
    MissingPblLanes { particle_slots: usize, lanes: usize },
    #[error("a prescribed density term cannot be added to lanes with their own density pair")]
    ConflictingDensityTerm,
    #[error("value for {field} does not fit in u32: {value}")]
    ValueTooLarge { field: &'static str, value: usize },
}

fn usize_to_u32(value: usize, field: &'static str) -> Result<u32, GpuLangevinFusedError> {
    u32::try_from(value).map_err(|_| GpuLangevinFusedError::ValueTooLarge { field, value })
}

/// Encode the fused Hanna+Langevin dispatch into an existing command encoder.
///
/// `inputs` holds the PBL values and the density pair of each particle slot (#113 P6, #625). An
/// active slot without valid values stays unchanged on the device, and the status word of `inputs`
/// is raised.
///
/// # Errors
/// Invalid time step, too few lanes, two sources of the density term, and values beyond the ranges
/// of the kernel.
#[allow(clippy::too_many_arguments)]
pub fn encode_langevin_fused_gpu(
    ctx: &GpuContext,
    particles: &ParticleBuffers,
    inputs: &TurbulenceInputs<'_>,
    step: LangevinStep,
    key: PhiloxKey,
    base_counter: PhiloxCounter,
    kernel: &LangevinFusedDispatchKernel,
    encoder: &mut wgpu::CommandEncoder,
) -> Result<PhiloxCounter, GpuLangevinFusedError> {
    let particle_count = particles.particle_count();
    if particle_count == 0 {
        return Ok(particles.next_langevin_counter(base_counter, step.n_substeps)?);
    }
    if !step.dt_seconds.is_finite() || step.dt_seconds <= 0.0 {
        return Err(GpuLangevinFusedError::InvalidTimeStep {
            dt_seconds: step.dt_seconds,
        });
    }
    if inputs.lanes() < particle_count {
        return Err(GpuLangevinFusedError::MissingPblLanes {
            particle_slots: particle_count,
            lanes: inputs.lanes(),
        });
    }

    if !inputs.admits_prescribed_quotient(step.rho_grad_over_rho) {
        return Err(GpuLangevinFusedError::ConflictingDensityTerm);
    }

    let pc_u32 = usize_to_u32(particle_count, "particle_count")?;

    let params = FusedLangevinParams {
        key0: key[0],
        key1: key[1],
        counter0: base_counter[0],
        counter1: base_counter[1],
        counter2: base_counter[2],
        counter3: base_counter[3],
        particle_count: pc_u32,
        n_substeps: step.n_substeps,
        dt_seconds: step.dt_seconds,
        rho_grad_over_rho: step.rho_grad_over_rho,
        gate_workgroups: inputs.gate_workgroups(),
        fatal_word: inputs.fatal_word(),
        pair_stride: inputs.pair_stride(),
        logical_population: particles.logical_population_word(),
        _pad1: 0,
        _pad2: 0,
    };

    let params_buffer = ctx
        .device
        .create_buffer_init(&wgpu::util::BufferInitDescriptor {
            label: Some("langevin_fused_params"),
            contents: bytemuck::bytes_of(&params),
            usage: wgpu::BufferUsages::UNIFORM,
        });

    let [samples, lane_status, permit, run_status, density, pairs] = inputs.bindings();
    let bind_group = ctx.device.create_bind_group(&wgpu::BindGroupDescriptor {
        label: Some("langevin_fused_bg"),
        layout: &kernel.bind_group_layout,
        entries: &[
            wgpu::BindGroupEntry {
                binding: 0,
                resource: particles.particle_buffer.as_entire_binding(),
            },
            wgpu::BindGroupEntry {
                binding: 1,
                resource: samples.as_entire_binding(),
            },
            wgpu::BindGroupEntry {
                binding: 2,
                resource: lane_status.as_entire_binding(),
            },
            wgpu::BindGroupEntry {
                binding: 3,
                resource: permit.as_entire_binding(),
            },
            wgpu::BindGroupEntry {
                binding: 4,
                resource: run_status.as_entire_binding(),
            },
            wgpu::BindGroupEntry {
                binding: 5,
                resource: density.as_entire_binding(),
            },
            wgpu::BindGroupEntry {
                binding: 6,
                resource: pairs.as_entire_binding(),
            },
            wgpu::BindGroupEntry {
                binding: 7,
                resource: params_buffer.as_entire_binding(),
            },
        ],
    });

    {
        let mut cpass = encoder.begin_compute_pass(&wgpu::ComputePassDescriptor {
            label: Some("langevin_fused_pass"),
            timestamp_writes: None,
        });
        cpass.set_pipeline(&kernel.pipeline);
        cpass.set_bind_group(0, &bind_group, &[]);
        super::dispatch_1d(&mut cpass, pc_u32, kernel.workgroup_size_x);
    }

    Ok(particles.next_langevin_counter(base_counter, step.n_substeps)?)
}
