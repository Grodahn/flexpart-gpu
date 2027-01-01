//! Production release sampling within the admitted allocation's logical population.

use bytemuck::{Pod, Zeroable};
use wgpu::util::DeviceExt;

use super::advection_resident::ResidentTransportStatus;
use super::meteorology::{
    pbl_surface::CanonicalPblSurface,
    resident::{uniform, QueryPass},
    MeteorologyCompositionError,
};
use super::release_turbulence::ReleaseTurbulence;
use super::retirement_records::RetirementRecords;
use super::{GpuContext, ParticleBuffers};
use crate::{
    meteorology::temporal::RequestedSampleTime,
    particles::Particle,
    physics::{PhiloxCounter, PhiloxKey},
};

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

/// Run-owned release producer: it samples an admitted batch and puts it into free slots.
pub(crate) struct ReleaseProducer {
    kernel: ReleaseInitKernel,
    placement: QueryPass,
    base_counter: PhiloxCounter,
    sampling: Vec<ReleaseSampling>,
    turbulence: Option<ReleaseTurbulence>,
}

impl ReleaseProducer {
    pub(crate) fn new(ctx: &GpuContext, base_counter: PhiloxCounter) -> Self {
        Self {
            kernel: ReleaseInitKernel::new(ctx),
            placement: QueryPass::new(
                ctx,
                "forward release placement",
                include_str!("../shaders/forward_release.wgsl"),
                &[true, true, false, false],
            ),
            base_counter,
            sampling: Vec::new(),
            turbulence: None,
        }
    }

    /// Take over the admitted geometry descriptors of the next batch.
    pub(crate) fn prepare_sampling(&mut self, sampling: Vec<ReleaseSampling>) {
        self.sampling = sampling;
        self.clear_turbulence_inputs();
    }

    /// Drop the prepared analysis handles after encoding, before staging the next bracket.
    pub(crate) fn clear_turbulence_inputs(&mut self) {
        if let Some(turbulence) = &mut self.turbulence {
            turbulence.clear();
        }
    }

    /// Select release-time analysis inputs for the next Gaussian release batch.
    #[allow(clippy::too_many_arguments)]
    pub(crate) fn prepare_turbulence(
        &mut self,
        ctx: &GpuContext,
        surface: &CanonicalPblSurface,
        time: RequestedSampleTime,
        particles: &ParticleBuffers,
        slots: std::ops::Range<usize>,
        key: PhiloxKey,
        counter: PhiloxCounter,
    ) -> Result<(), MeteorologyCompositionError> {
        if self.turbulence.is_none() {
            self.turbulence = Some(ReleaseTurbulence::new(ctx)?);
        }
        if let Some(turbulence) = &mut self.turbulence {
            turbulence.prepare(ctx, surface, time, particles, slots, key, counter)?;
        }
        Ok(())
    }

    /// Encode the sampling of a batch and return its device payload, without submitting.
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

    /// Encode the transfer of a payload into the slots from `first_slot` on.
    ///
    /// The kernel refuses a slot that is in use and marks its retirement record.
    #[allow(clippy::too_many_arguments)]
    pub(crate) fn encode_placement(
        &self,
        ctx: &GpuContext,
        payload: &wgpu::Buffer,
        [first_slot, count]: [u32; 2],
        particles: &ParticleBuffers,
        status: &ResidentTransportStatus,
        records: &RetirementRecords,
        encoder: &mut wgpu::CommandEncoder,
    ) {
        let capacity = u32::try_from(particles.capacity()).expect("admitted capacity fits u32");
        let params = uniform(ctx, &[capacity, first_slot, count, 0]);
        self.placement.encode(
            ctx,
            &[
                payload,
                status.buffer(),
                &particles.particle_buffer,
                records.buffer(),
                &params,
            ],
            count,
            encoder,
        );
        if let Some(turbulence) = &self.turbulence {
            turbulence.encode(ctx, payload, particles, status, records, encoder);
        }
    }
}
