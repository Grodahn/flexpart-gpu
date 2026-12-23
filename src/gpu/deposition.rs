//! GPU per-species dry deposition probability dispatch (D-02).
//!
//! Ported from FLEXPART deposition probability update:
//! - `advance.f90`: `p = 1 - exp(-vdep * |dt| / (2*href))`
//! - `get_vdep_prob.f90`: near-surface deposition-layer logic
//!
//! This kernel computes per-particle per-species dry-deposition probability
//! and applies the corresponding survival factor to each species mass slot:
//! `mass_new[s] = mass_old[s] * exp(-vdep_s * |dt| / (2*href))`.
//!
//! Buffer contract:
//! - binding 0: `array<Particle>` read-write storage buffer.
//! - binding 1: `array<vec4<f32>>` deposition velocity per particle per species [m/s].
//! - binding 2: `array<vec4<f32>>` deposition probability output per particle per species [-].
//! - binding 3: uniform params `(particle_count, dt_seconds, reference_height_m, pad)`.

use std::mem::size_of;

use bytemuck::{Pod, Zeroable};
use thiserror::Error;
use wgpu::util::DeviceExt;

use crate::constants::HREF;
use crate::particles::{Particle, ParticleStore, MAX_SPECIES};

use super::buffers::wait_for_submitted_work;
use super::{
    download_buffer_typed, render_shader_with_workgroup_size, runtime_workgroup_size,
    GpuBufferError, GpuContext, GpuError, ParticleBuffers, WorkgroupKernel,
};

const SHADER_TEMPLATE: &str = include_str!("../shaders/dry_deposition.wgsl");

#[repr(C)]
#[derive(Debug, Clone, Copy, Pod, Zeroable)]
struct DryDepositionDispatchParamsRaw {
    particle_count: u32,
    dt_seconds: f32,
    reference_height_m: f32,
    _pad0: f32,
}

/// Dry deposition dispatch parameters.
#[derive(Debug, Clone, Copy)]
pub struct DryDepositionStepParams {
    /// Timestep duration [s]. Absolute value is used in the exponential term.
    pub dt_seconds: f32,
    /// Dry-deposition reference height `href` [m].
    pub reference_height_m: f32,
}

impl Default for DryDepositionStepParams {
    fn default() -> Self {
        Self {
            dt_seconds: 0.0,
            reference_height_m: HREF,
        }
    }
}

/// Reusable dry-deposition dispatch kernel objects.
pub struct DryDepositionDispatchKernel {
    pub bind_group_layout: wgpu::BindGroupLayout,
    pub pipeline: wgpu::ComputePipeline,
    workgroup_size_x: u32,
}

impl DryDepositionDispatchKernel {
    #[must_use]
    pub fn new(ctx: &GpuContext) -> Self {
        let workgroup_size_x = runtime_workgroup_size(ctx, WorkgroupKernel::DryDeposition);
        let shader_source = render_shader_with_workgroup_size(SHADER_TEMPLATE, workgroup_size_x);
        let shader = ctx.load_shader("dry_deposition_shader", &shader_source);
        let bind_group_layout =
            ctx.device
                .create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
                    label: Some("dry_deposition_bgl"),
                    entries: &[
                        wgpu::BindGroupLayoutEntry {
                            binding: 0,
                            visibility: wgpu::ShaderStages::COMPUTE,
                            ty: wgpu::BindingType::Buffer {
                                ty: wgpu::BufferBindingType::Storage { read_only: false },
                                has_dynamic_offset: false,
                                min_binding_size: None,
                            },
                            count: None,
                        },
                        wgpu::BindGroupLayoutEntry {
                            binding: 1,
                            visibility: wgpu::ShaderStages::COMPUTE,
                            ty: wgpu::BindingType::Buffer {
                                ty: wgpu::BufferBindingType::Storage { read_only: true },
                                has_dynamic_offset: false,
                                min_binding_size: None,
                            },
                            count: None,
                        },
                        wgpu::BindGroupLayoutEntry {
                            binding: 2,
                            visibility: wgpu::ShaderStages::COMPUTE,
                            ty: wgpu::BindingType::Buffer {
                                ty: wgpu::BufferBindingType::Storage { read_only: false },
                                has_dynamic_offset: false,
                                min_binding_size: None,
                            },
                            count: None,
                        },
                        wgpu::BindGroupLayoutEntry {
                            binding: 3,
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
            "dry_deposition_pipeline",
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

/// Typed IO buffers for dry deposition dispatch.
///
/// Forcing and probability buffers hold one `vec4` per particle slot, lane `s`
/// carrying species slot `s` ([`MAX_SPECIES`] lanes, unused lanes zero).
/// Resources may retain full capacity while encoding only the particle dispatch prefix.
pub struct DryDepositionIoBuffers {
    pub deposition_velocity_m_s: wgpu::Buffer,
    pub deposition_probability: wgpu::Buffer,
    particle_count: usize,
}

impl DryDepositionIoBuffers {
    pub fn from_species_velocities(
        ctx: &GpuContext,
        deposition_velocity_m_s: &[[f32; MAX_SPECIES]],
    ) -> Result<Self, GpuDryDepositionError> {
        let particle_count = deposition_velocity_m_s.len();
        let velocity_buffer = if deposition_velocity_m_s.is_empty() {
            ctx.device.create_buffer(&wgpu::BufferDescriptor {
                label: Some("dry_dep_velocity"),
                size: 4,
                usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_DST,
                mapped_at_creation: false,
            })
        } else {
            ctx.device
                .create_buffer_init(&wgpu::util::BufferInitDescriptor {
                    label: Some("dry_dep_velocity"),
                    contents: bytemuck::cast_slice(deposition_velocity_m_s),
                    usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_DST,
                })
        };

        let probability_byte_len =
            checked_byte_len::<[f32; MAX_SPECIES]>(particle_count, "deposition_probability")?;
        let probability_size = if probability_byte_len == 0 {
            4
        } else {
            u64::try_from(probability_byte_len).map_err(|_| {
                GpuDryDepositionError::SizeOverflow {
                    field: "deposition_probability",
                }
            })?
        };
        let probability_buffer = ctx.device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("dry_dep_probability"),
            size: probability_size,
            usage: wgpu::BufferUsages::STORAGE
                | wgpu::BufferUsages::COPY_SRC
                | wgpu::BufferUsages::COPY_DST,
            mapped_at_creation: false,
        });

        Ok(Self {
            deposition_velocity_m_s: velocity_buffer,
            deposition_probability: probability_buffer,
            particle_count,
        })
    }

    #[must_use]
    pub fn particle_count(&self) -> usize {
        self.particle_count
    }

    pub fn upload_deposition_velocity(
        &self,
        ctx: &GpuContext,
        deposition_velocity_m_s: &[[f32; MAX_SPECIES]],
    ) -> Result<(), GpuDryDepositionError> {
        if deposition_velocity_m_s.len() != self.particle_count {
            return Err(GpuDryDepositionError::LengthMismatch {
                field: "deposition_velocity_m_s",
                expected: self.particle_count,
                actual: deposition_velocity_m_s.len(),
            });
        }
        if deposition_velocity_m_s.is_empty() {
            return Ok(());
        }
        ctx.queue.write_buffer(
            &self.deposition_velocity_m_s,
            0,
            bytemuck::cast_slice(deposition_velocity_m_s),
        );
        Ok(())
    }

    pub async fn download_probabilities(
        &self,
        ctx: &GpuContext,
    ) -> Result<Vec<[f32; MAX_SPECIES]>, GpuDryDepositionError> {
        if self.particle_count == 0 {
            return Ok(Vec::new());
        }
        download_buffer_typed::<[f32; MAX_SPECIES]>(
            ctx,
            &self.deposition_probability,
            self.particle_count,
            "deposition_probability",
        )
        .await
        .map_err(Into::into)
    }
}

/// Errors returned by GPU dry deposition dispatch.
#[derive(Debug, Error)]
pub enum GpuDryDepositionError {
    #[error("value for {field} does not fit in u32: {value}")]
    ValueTooLarge { field: &'static str, value: usize },
    #[error("byte-size overflow while preparing {field}")]
    SizeOverflow { field: &'static str },
    #[error("length mismatch for {field}: expected {expected}, got {actual}")]
    LengthMismatch {
        field: &'static str,
        expected: usize,
        actual: usize,
    },
    #[error("invalid dt_seconds for dry deposition: {dt_seconds}")]
    InvalidTimeStep { dt_seconds: f32 },
    #[error("invalid reference_height_m for dry deposition: {reference_height_m}")]
    InvalidReferenceHeight { reference_height_m: f32 },
    #[error("buffer operation failed: {0}")]
    Buffer(#[from] GpuBufferError),
}

/// Errors for the higher-level dry-deposition particle workflow helper.
#[derive(Debug, Error)]
pub enum GpuDryDepositionWorkflowError {
    #[error("gpu initialization failed: {0}")]
    Gpu(#[from] GpuError),
    #[error("dry deposition dispatch failed: {0}")]
    Deposition(#[from] GpuDryDepositionError),
    #[error("particle buffer readback failed: {0}")]
    Buffer(#[from] GpuBufferError),
}

fn usize_to_u32(value: usize, field: &'static str) -> Result<u32, GpuDryDepositionError> {
    u32::try_from(value).map_err(|_| GpuDryDepositionError::ValueTooLarge { field, value })
}

fn checked_byte_len<T>(len: usize, field: &'static str) -> Result<usize, GpuDryDepositionError> {
    len.checked_mul(size_of::<T>())
        .ok_or(GpuDryDepositionError::SizeOverflow { field })
}

/// Dispatch dry deposition probability computation and in-place mass attenuation.
pub fn dispatch_dry_deposition_probability_gpu(
    ctx: &GpuContext,
    particles: &ParticleBuffers,
    io: &DryDepositionIoBuffers,
    params: DryDepositionStepParams,
) -> Result<(), GpuDryDepositionError> {
    let kernel = DryDepositionDispatchKernel::new(ctx);
    dispatch_dry_deposition_probability_gpu_with_kernel(ctx, particles, io, params, &kernel)
}

/// Dispatch dry deposition using a reusable prepared kernel.
pub fn dispatch_dry_deposition_probability_gpu_with_kernel(
    ctx: &GpuContext,
    particles: &ParticleBuffers,
    io: &DryDepositionIoBuffers,
    params: DryDepositionStepParams,
    kernel: &DryDepositionDispatchKernel,
) -> Result<(), GpuDryDepositionError> {
    let mut encoder = ctx
        .device
        .create_command_encoder(&wgpu::CommandEncoderDescriptor {
            label: Some("dry_deposition_encoder"),
        });
    encode_dry_deposition_probability_gpu_with_kernel(
        ctx,
        particles,
        io,
        params,
        kernel,
        &mut encoder,
    )?;
    ctx.queue.submit(Some(encoder.finish()));
    wait_for_submitted_work(ctx)?;
    Ok(())
}

/// Encode dry deposition for the current particle prefix into the caller's encoder.
///
/// Capacity-sized IO remains resident; each resource must cover every accessed
/// slot. Encoding does not submit, synchronize, resize, or read back resources.
pub fn encode_dry_deposition_probability_gpu_with_kernel(
    ctx: &GpuContext,
    particles: &ParticleBuffers,
    io: &DryDepositionIoBuffers,
    params: DryDepositionStepParams,
    kernel: &DryDepositionDispatchKernel,
    encoder: &mut wgpu::CommandEncoder,
) -> Result<(), GpuDryDepositionError> {
    let particle_count = particles.particle_count();
    if particle_count == 0 {
        return Ok(());
    }
    if io.particle_count < particle_count {
        return Err(GpuDryDepositionError::LengthMismatch {
            field: "deposition_velocity_m_s",
            expected: particle_count,
            actual: io.particle_count,
        });
    }
    // Public buffer handles can be replaced independently of their slot metadata.
    // Validate actual storage before binding so a short buffer cannot silently
    // lose accesses through WGSL robust bounds handling.
    for (buffer, slot_size, field) in [
        (
            &particles.particle_buffer,
            size_of::<Particle>(),
            "particles",
        ),
        (
            &io.deposition_velocity_m_s,
            size_of::<[f32; MAX_SPECIES]>(),
            "deposition_velocity_m_s",
        ),
        (
            &io.deposition_probability,
            size_of::<[f32; MAX_SPECIES]>(),
            "deposition_probability",
        ),
    ] {
        let required_bytes = particle_count
            .checked_mul(slot_size)
            .and_then(|bytes| u64::try_from(bytes).ok())
            .ok_or(GpuDryDepositionError::SizeOverflow { field })?;
        if buffer.size() < required_bytes {
            return Err(GpuDryDepositionError::LengthMismatch {
                field,
                expected: particle_count,
                actual: usize::try_from(buffer.size() / slot_size as u64)
                    .map_err(|_| GpuDryDepositionError::SizeOverflow { field })?,
            });
        }
    }
    if !params.dt_seconds.is_finite() {
        return Err(GpuDryDepositionError::InvalidTimeStep {
            dt_seconds: params.dt_seconds,
        });
    }
    if !params.reference_height_m.is_finite() || params.reference_height_m <= 0.0 {
        return Err(GpuDryDepositionError::InvalidReferenceHeight {
            reference_height_m: params.reference_height_m,
        });
    }

    debug_assert_eq!(Particle::GPU_SIZE, 96);

    let raw_params = DryDepositionDispatchParamsRaw {
        particle_count: usize_to_u32(particle_count, "particle_count")?,
        dt_seconds: params.dt_seconds,
        reference_height_m: params.reference_height_m,
        _pad0: 0.0,
    };

    let params_buffer = ctx
        .device
        .create_buffer_init(&wgpu::util::BufferInitDescriptor {
            label: Some("dry_deposition_params"),
            contents: bytemuck::bytes_of(&raw_params),
            usage: wgpu::BufferUsages::UNIFORM,
        });

    let bind_group = ctx.device.create_bind_group(&wgpu::BindGroupDescriptor {
        label: Some("dry_deposition_bg"),
        layout: &kernel.bind_group_layout,
        entries: &[
            wgpu::BindGroupEntry {
                binding: 0,
                resource: particles.particle_buffer.as_entire_binding(),
            },
            wgpu::BindGroupEntry {
                binding: 1,
                resource: io.deposition_velocity_m_s.as_entire_binding(),
            },
            wgpu::BindGroupEntry {
                binding: 2,
                resource: io.deposition_probability.as_entire_binding(),
            },
            wgpu::BindGroupEntry {
                binding: 3,
                resource: params_buffer.as_entire_binding(),
            },
        ],
    });
    {
        let mut cpass = encoder.begin_compute_pass(&wgpu::ComputePassDescriptor {
            label: Some("dry_deposition_pass"),
            timestamp_writes: None,
        });
        cpass.set_pipeline(&kernel.pipeline);
        cpass.set_bind_group(0, &bind_group, &[]);
        super::dispatch_1d(
            &mut cpass,
            raw_params.particle_count,
            kernel.workgroup_size_x,
        );
    }
    Ok(())
}

/// Minimal callable dry-deposition API for the GPU particle update workflow.
///
/// This convenience helper:
/// 1. creates typed velocity/probability IO buffers,
/// 2. dispatches the WGSL dry-deposition kernel,
/// 3. returns per-particle per-species deposition probability output.
///
/// Particle masses are attenuated in place on the GPU particle buffer.
pub async fn apply_dry_deposition_step_gpu(
    ctx: &GpuContext,
    particles: &ParticleBuffers,
    deposition_velocity_m_s: &[[f32; MAX_SPECIES]],
    params: DryDepositionStepParams,
) -> Result<Vec<[f32; MAX_SPECIES]>, GpuDryDepositionError> {
    if deposition_velocity_m_s.len() != particles.particle_count() {
        return Err(GpuDryDepositionError::LengthMismatch {
            field: "deposition_velocity_m_s",
            expected: particles.particle_count(),
            actual: deposition_velocity_m_s.len(),
        });
    }

    let io = DryDepositionIoBuffers::from_species_velocities(ctx, deposition_velocity_m_s)?;
    dispatch_dry_deposition_probability_gpu(ctx, particles, &io, params)?;
    io.download_probabilities(ctx).await
}

/// Workflow helper that updates a CPU particle store through the required GPU path.
///
/// A missing adapter is returned as an explicit error; it is never represented
/// as a successful skipped calculation.
///
/// # Errors
///
/// Returns [`GpuDryDepositionWorkflowError`] when GPU initialization,
/// dispatch, or readback fails.
pub async fn apply_dry_deposition_step_workflow(
    particles: &mut ParticleStore,
    deposition_velocity_m_s: &[[f32; MAX_SPECIES]],
    params: DryDepositionStepParams,
) -> Result<Vec<[f32; MAX_SPECIES]>, GpuDryDepositionWorkflowError> {
    let ctx = GpuContext::new().await?;

    let gpu_particles = ParticleBuffers::from_store(&ctx, particles);
    let probabilities =
        apply_dry_deposition_step_gpu(&ctx, &gpu_particles, deposition_velocity_m_s, params)
            .await?;

    let updated_particles = gpu_particles.download_particles(&ctx).await?;
    particles.as_mut_slice().copy_from_slice(&updated_particles);
    particles.recount_active();

    Ok(probabilities)
}

#[cfg(test)]
mod tests {
    use approx::assert_relative_eq;

    use super::*;
    use crate::gpu::GpuError;
    use crate::particles::{ParticleInit, MAX_SPECIES};
    use crate::physics::{dry_deposition_probability_step, in_dry_deposition_layer};

    fn particle_at(x: f32, y: f32, z: f32, mass0: f32) -> Particle {
        let cell_x = x.floor() as i32;
        let cell_y = y.floor() as i32;
        let mut mass = [0.0; MAX_SPECIES];
        mass[0] = mass0;
        mass[1] = 0.5 * mass0;
        Particle::new(&ParticleInit {
            cell_x,
            cell_y,
            pos_x: x - cell_x as f32,
            pos_y: y - cell_y as f32,
            pos_z: z,
            mass,
            release_point: 0,
            class: 0,
            time: 0,
        })
    }

    #[test]
    fn gpu_dry_deposition_probabilities_match_cpu_reference() {
        let ctx = match pollster::block_on(GpuContext::new()) {
            Ok(ctx) => ctx,
            Err(GpuError::NoAdapter) => return,
            Err(err) => panic!("unexpected GPU init error: {err}"),
        };

        let mut particles = vec![
            particle_at(1.2, 2.3, 2.0, 1.0),   // in layer
            particle_at(0.5, 0.25, 30.0, 2.0), // out of layer for href=15
            particle_at(3.1, 1.1, 0.2, 3.0),   // in layer
            particle_at(2.0, 4.0, 10.0, 4.0),  // in layer but inactive
        ];
        particles[3].deactivate();

        // Per-species velocities: lanes differ per particle, including a zero
        // lane to verify per-lane independence of the survival factors.
        let deposition_velocity_m_s: Vec<[f32; MAX_SPECIES]> = vec![
            [0.01, 0.02, 0.0, 0.04],
            [0.05, 0.0, 0.03, 0.01],
            [0.0, 0.0, 0.0, 0.0],
            [0.2, 0.2, 0.2, 0.2],
        ];
        let params = DryDepositionStepParams {
            dt_seconds: 60.0,
            reference_height_m: HREF,
        };

        let expected_prob: Vec<[f32; MAX_SPECIES]> = particles
            .iter()
            .zip(deposition_velocity_m_s.iter())
            .map(|(particle, vdep)| {
                let mut prob = [0.0; MAX_SPECIES];
                if particle.is_active()
                    && in_dry_deposition_layer(particle, params.reference_height_m)
                {
                    for s in 0..MAX_SPECIES {
                        prob[s] = dry_deposition_probability_step(
                            vdep[s],
                            params.dt_seconds,
                            params.reference_height_m,
                        );
                    }
                }
                prob
            })
            .collect();

        let expected_mass: Vec<[f32; MAX_SPECIES]> = particles
            .iter()
            .zip(expected_prob.iter())
            .map(|(particle, prob)| {
                let mut mass = [0.0; MAX_SPECIES];
                for s in 0..MAX_SPECIES {
                    mass[s] = particle.mass[s] * (1.0 - prob[s]);
                }
                mass
            })
            .collect();

        let particle_buffers = ParticleBuffers::from_particles(&ctx, &particles);
        let probabilities = pollster::block_on(apply_dry_deposition_step_gpu(
            &ctx,
            &particle_buffers,
            &deposition_velocity_m_s,
            params,
        ))
        .expect("gpu dry deposition succeeds");

        assert_eq!(probabilities.len(), expected_prob.len());
        for (gpu, cpu) in probabilities.iter().zip(expected_prob.iter()) {
            for s in 0..MAX_SPECIES {
                assert_relative_eq!(gpu[s], cpu[s], epsilon = 1.0e-6, max_relative = 1.0e-6);
            }
        }

        let updated = pollster::block_on(particle_buffers.download_particles(&ctx))
            .expect("particle readback succeeds");
        for (particle, expected) in updated.iter().zip(expected_mass.iter()) {
            for s in 0..MAX_SPECIES {
                assert_relative_eq!(
                    particle.mass[s],
                    expected[s],
                    epsilon = 1.0e-6,
                    max_relative = 1.0e-6
                );
            }
        }
    }

    #[test]
    fn test_dry_deposition_capacity_io_preserves_active_prefix_and_tail() {
        use sha2::{Digest, Sha256};

        let ctx = pollster::block_on(GpuContext::new()).expect("prefix regression requires WGSL");
        let kernel = DryDepositionDispatchKernel::new(&ctx);
        let params = DryDepositionStepParams {
            dt_seconds: 1.0,
            reference_height_m: 2.0,
        };
        for active_count in [1, 3, 8] {
            let particles: Vec<_> = (0..8)
                .map(|slot| {
                    let mut particle = particle_at(0.5, 0.5, 1.0, (slot + 1) as f32);
                    particle.release_point = slot;
                    particle.mass = [1.0, 2.0, 3.0, 4.0].map(|mass| mass * (slot + 1) as f32);
                    if slot as usize >= active_count {
                        particle.deactivate();
                    }
                    particle
                })
                .collect();
            let velocities: Vec<_> = (0..8)
                .map(|slot| [0.0, 0.4, 0.8, 1.2].map(|velocity| velocity + slot as f32 * 0.1))
                .collect();
            let mut prefix = ParticleBuffers::from_particles(&ctx, &particles);
            prefix.set_dispatch_count(active_count);
            let control = ParticleBuffers::from_particles(&ctx, &particles);
            let prefix_io =
                DryDepositionIoBuffers::from_species_velocities(&ctx, &velocities).expect("IO");
            let control_io =
                DryDepositionIoBuffers::from_species_velocities(&ctx, &velocities).expect("IO");
            let sentinel = vec![[0.75; MAX_SPECIES]; 8];
            ctx.queue.write_buffer(
                &prefix_io.deposition_probability,
                0,
                bytemuck::cast_slice(&sentinel),
            );
            let mut encoder = ctx
                .device
                .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
            encode_dry_deposition_probability_gpu_with_kernel(
                &ctx,
                &prefix,
                &prefix_io,
                params,
                &kernel,
                &mut encoder,
            )
            .expect("prefix encode");
            encode_dry_deposition_probability_gpu_with_kernel(
                &ctx,
                &control,
                &control_io,
                params,
                &kernel,
                &mut encoder,
            )
            .expect("control encode");
            ctx.queue.submit(Some(encoder.finish()));
            let updated =
                pollster::block_on(prefix.download_particles(&ctx)).expect("prefix readback");
            let expected =
                pollster::block_on(control.download_particles(&ctx)).expect("control readback");
            let probability =
                pollster::block_on(prefix_io.download_probabilities(&ctx)).expect("probability");
            let control_probability = pollster::block_on(control_io.download_probabilities(&ctx))
                .expect("control probability");
            assert_eq!(prefix.capacity(), 8);
            assert_eq!(prefix_io.particle_count(), 8);
            for slot in 0..8 {
                assert_eq!(updated[slot].release_point, particles[slot].release_point);
                if slot < active_count {
                    assert_eq!(
                        bytemuck::bytes_of(&updated[slot]),
                        bytemuck::bytes_of(&expected[slot])
                    );
                    assert_eq!(probability[slot], control_probability[slot]);
                    for lane in 0..MAX_SPECIES {
                        let survival = (-velocities[slot][lane] / 4.0_f32).exp();
                        assert_relative_eq!(
                            updated[slot].mass[lane],
                            particles[slot].mass[lane] * survival,
                            epsilon = 1.0e-6,
                            max_relative = 1.0e-6
                        );
                    }
                } else {
                    assert_eq!(
                        bytemuck::bytes_of(&updated[slot]),
                        bytemuck::bytes_of(&particles[slot])
                    );
                    assert_eq!(
                        probability[slot], sentinel[slot],
                        "tail must not be encoded"
                    );
                    assert_eq!(control_probability[slot], [0.0; MAX_SPECIES]);
                }
            }
            let mut input_hash = Sha256::new();
            input_hash.update(bytemuck::cast_slice::<Particle, u8>(&particles));
            input_hash.update(bytemuck::cast_slice::<[f32; MAX_SPECIES], u8>(&velocities));
            input_hash.update(bytemuck::bytes_of(&DryDepositionDispatchParamsRaw {
                particle_count: active_count as u32,
                dt_seconds: 1.0,
                reference_height_m: 2.0,
                _pad0: 0.0,
            }));
            eprintln!("DRY-PREFIX-135: adapter={:?} capacity=8 active={active_count} input_sha256={:x} masses={:?} probabilities={probability:?}", ctx.adapter_info(), input_hash.finalize(), updated.iter().map(|p| p.mass).collect::<Vec<_>>());
        }
    }

    #[test]
    fn test_dry_deposition_invalid_prefix_resources_fail_before_submission() {
        let ctx = pollster::block_on(GpuContext::new()).expect("bounds regression requires WGSL");
        let kernel = DryDepositionDispatchKernel::new(&ctx);
        let mut particles =
            ParticleBuffers::from_particles(&ctx, &[particle_at(0.5, 0.5, 1.0, 1.0); 8]);
        particles.set_dispatch_count(3);
        let params = DryDepositionStepParams {
            dt_seconds: 1.0,
            reference_height_m: 2.0,
        };
        let mut encoder = ctx
            .device
            .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
        let short_io =
            DryDepositionIoBuffers::from_species_velocities(&ctx, &[[0.8; MAX_SPECIES]; 2])
                .expect("short IO");
        assert!(matches!(
            encode_dry_deposition_probability_gpu_with_kernel(
                &ctx,
                &particles,
                &short_io,
                params,
                &kernel,
                &mut encoder
            ),
            Err(GpuDryDepositionError::LengthMismatch {
                field: "deposition_velocity_m_s",
                expected: 3,
                actual: 2
            })
        ));
        for field in [
            "particles",
            "deposition_velocity_m_s",
            "deposition_probability",
        ] {
            let mut buffers =
                ParticleBuffers::from_particles(&ctx, &[particle_at(0.5, 0.5, 1.0, 1.0); 8]);
            buffers.set_dispatch_count(3);
            let mut io =
                DryDepositionIoBuffers::from_species_velocities(&ctx, &[[0.8; MAX_SPECIES]; 8])
                    .expect("IO");
            let slot_size = if field == "particles" {
                size_of::<Particle>()
            } else {
                size_of::<[f32; MAX_SPECIES]>()
            };
            // Less than three complete slots, despite full-capacity metadata.
            let short = ctx.device.create_buffer(&wgpu::BufferDescriptor {
                label: Some("undersized dry resource"),
                size: (3 * slot_size - 4) as u64,
                usage: wgpu::BufferUsages::STORAGE,
                mapped_at_creation: false,
            });
            match field {
                "particles" => buffers.particle_buffer = short,
                "deposition_velocity_m_s" => io.deposition_velocity_m_s = short,
                _ => io.deposition_probability = short,
            }
            let error = encode_dry_deposition_probability_gpu_with_kernel(
                &ctx,
                &buffers,
                &io,
                params,
                &kernel,
                &mut encoder,
            )
            .expect_err("short actual storage");
            assert!(
                matches!(error, GpuDryDepositionError::LengthMismatch { field: actual_field, expected: 3, actual: 2 } if actual_field == field)
            );
        }
        let io = DryDepositionIoBuffers::from_species_velocities(&ctx, &[[0.8; MAX_SPECIES]; 8])
            .expect("IO");
        assert!(matches!(
            encode_dry_deposition_probability_gpu_with_kernel(
                &ctx,
                &particles,
                &io,
                DryDepositionStepParams {
                    dt_seconds: f32::NAN,
                    ..params
                },
                &kernel,
                &mut encoder
            ),
            Err(GpuDryDepositionError::InvalidTimeStep { .. })
        ));
        for reference_height_m in [0.0, -1.0, f32::INFINITY] {
            assert!(matches!(
                encode_dry_deposition_probability_gpu_with_kernel(
                    &ctx,
                    &particles,
                    &io,
                    DryDepositionStepParams {
                        reference_height_m,
                        ..params
                    },
                    &kernel,
                    &mut encoder
                ),
                Err(GpuDryDepositionError::InvalidReferenceHeight { .. })
            ));
        }
        // No command buffer is submitted on any invalid path.
        drop(encoder);
        eprintln!("DRY-BOUNDS-135: undersized IO/storage and invalid parameters rejected before submission; adapter={:?}", ctx.adapter_info());
    }

    #[test]
    fn test_dry_deposition_workflow_runs_or_fails_explicitly() {
        let mut store = ParticleStore::with_capacity(2);
        let p0 = particle_at(0.5, 0.5, 1.0, 1.0);
        let p1 = particle_at(1.5, 1.5, 2.0, 1.0);
        store.add(p0).expect("slot 0 available");
        store.add(p1).expect("slot 1 available");

        let initial_mass: Vec<f32> = store.as_slice().iter().map(|p| p.mass[0]).collect();
        let velocities = vec![[0.01; MAX_SPECIES], [0.02; MAX_SPECIES]];
        let result = pollster::block_on(apply_dry_deposition_step_workflow(
            &mut store,
            &velocities,
            DryDepositionStepParams {
                dt_seconds: 30.0,
                reference_height_m: HREF,
            },
        ));
        match result {
            Ok(probabilities) => assert_eq!(probabilities.len(), 2),
            Err(GpuDryDepositionWorkflowError::Gpu(GpuError::NoAdapter)) => {
                let mass_after_skip: Vec<f32> =
                    store.as_slice().iter().map(|p| p.mass[0]).collect();
                assert_eq!(mass_after_skip, initial_mass);
            }
            Err(error) => panic!("unexpected workflow error: {error}"),
        }
    }
}
