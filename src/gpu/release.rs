//! Production release sampling within the admitted allocation's logical population.

use bytemuck::{Pod, Zeroable};
use wgpu::util::DeviceExt;

use super::{GpuContext, ParticleBuffers};
use crate::{particles::Particle, physics::PhiloxCounter};
use std::ops::{Deref, DerefMut};

/// Geometry and sample coordinates paired with an admitted particle template.
#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
pub(crate) struct ReleaseSampling {
    /// Horizontal extents in grid cells, vertical extent in metres.
    pub span: [f32; 3],
    /// Index within the ordered source's complete member range.
    pub member_index: u32,
    /// Dimensions of the unseeded stratified distribution.
    pub strata: [u32; 3],
    /// Whether to sample the source's explicitly seeded uniform distribution.
    pub seeded: u32,
    /// Candidate key combined with the explicit source seed.
    pub key: [u32; 2],
    pub pad: [u32; 2],
}

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
struct Params {
    base_counter: PhiloxCounter,
    count: u32,
    pad: [u32; 3],
}

/// Existing-device kernel which turns the exact host allocation into resident particle words.
pub(crate) struct ReleaseInitKernel {
    layout: wgpu::BindGroupLayout,
    pipeline: wgpu::ComputePipeline,
}

impl ReleaseInitKernel {
    pub(crate) fn new(ctx: &GpuContext) -> Self {
        let entry = |binding, ty| wgpu::BindGroupLayoutEntry {
            binding,
            visibility: wgpu::ShaderStages::COMPUTE,
            ty: wgpu::BindingType::Buffer {
                ty,
                has_dynamic_offset: false,
                min_binding_size: None,
            },
            count: None,
        };
        let layout = ctx
            .device
            .create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
                label: Some("release initialization layout"),
                entries: &[
                    entry(0, wgpu::BufferBindingType::Storage { read_only: false }),
                    entry(1, wgpu::BufferBindingType::Storage { read_only: true }),
                    entry(2, wgpu::BufferBindingType::Uniform),
                ],
            });
        let shader = ctx.load_shader(
            "release initialization",
            include_str!("../shaders/release_init.wgsl"),
        );
        let pipeline =
            ctx.create_compute_pipeline("release initialization", &shader, "main", &[&layout]);
        Self { layout, pipeline }
    }

    /// Encode position sampling, preserving allocation mass, identity and time words.
    pub(crate) fn encode(
        &self,
        ctx: &GpuContext,
        particles: &[Particle],
        sampling: &[ReleaseSampling],
        base_counter: PhiloxCounter,
        encoder: &mut wgpu::CommandEncoder,
    ) -> wgpu::Buffer {
        assert_eq!(
            particles.len(),
            sampling.len(),
            "admitted templates and geometry must be paired"
        );
        let payload = ctx
            .device
            .create_buffer_init(&wgpu::util::BufferInitDescriptor {
                label: Some("admitted release particle templates"),
                contents: bytemuck::cast_slice(particles),
                usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_SRC,
            });
        let samples = ctx
            .device
            .create_buffer_init(&wgpu::util::BufferInitDescriptor {
                label: Some("release sampling geometry"),
                contents: bytemuck::cast_slice(sampling),
                usage: wgpu::BufferUsages::STORAGE,
            });
        let count = u32::try_from(particles.len()).expect("admitted logical population fits u32");
        let params = ctx
            .device
            .create_buffer_init(&wgpu::util::BufferInitDescriptor {
                label: Some("release sampling Philox domain"),
                contents: bytemuck::bytes_of(&Params {
                    base_counter,
                    count,
                    pad: [0; 3],
                }),
                usage: wgpu::BufferUsages::UNIFORM,
            });
        let group = ctx.device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("release initialization bind group"),
            layout: &self.layout,
            entries: &[
                wgpu::BindGroupEntry {
                    binding: 0,
                    resource: payload.as_entire_binding(),
                },
                wgpu::BindGroupEntry {
                    binding: 1,
                    resource: samples.as_entire_binding(),
                },
                wgpu::BindGroupEntry {
                    binding: 2,
                    resource: params.as_entire_binding(),
                },
            ],
        });
        {
            let mut pass = encoder.begin_compute_pass(&wgpu::ComputePassDescriptor {
                label: Some("release initialization sampling"),
                timestamp_writes: None,
            });
            pass.set_pipeline(&self.pipeline);
            pass.set_bind_group(0, &group, &[]);
            super::dispatch_1d(&mut pass, count, 64);
        }
        payload
    }
}

/// Run-owned pre-transport particle snapshot and its release sampling resources.
/// The snapshot preserves the existing operator/ledger composition entry point.
pub(crate) struct ReleaseStaging {
    particles: ParticleBuffers,
    kernel: ReleaseInitKernel,
    base_counter: PhiloxCounter,
    sampling: Vec<ReleaseSampling>,
}

impl ReleaseStaging {
    pub(crate) fn new(
        ctx: &GpuContext,
        particles: ParticleBuffers,
        base_counter: PhiloxCounter,
    ) -> Self {
        Self {
            particles,
            kernel: ReleaseInitKernel::new(ctx),
            base_counter,
            sampling: Vec::new(),
        }
    }

    /// Transfer the current admitted geometry descriptors to the release snapshot owner.
    pub(crate) fn prepare_sampling(&mut self, sampling: Vec<ReleaseSampling>) {
        self.sampling = sampling;
    }

    /// Encode the payload on the existing forward command encoder without submitting.
    pub(crate) fn encode_payload(
        &self,
        ctx: &GpuContext,
        batch: &[Particle],
        encoder: &mut wgpu::CommandEncoder,
    ) -> Option<wgpu::Buffer> {
        (!batch.is_empty()).then(|| {
            self.kernel
                .encode(ctx, batch, &self.sampling, self.base_counter, encoder)
        })
    }
}

impl Deref for ReleaseStaging {
    type Target = ParticleBuffers;
    fn deref(&self) -> &Self::Target {
        &self.particles
    }
}

impl DerefMut for ReleaseStaging {
    fn deref_mut(&mut self) -> &mut Self::Target {
        &mut self.particles
    }
}
