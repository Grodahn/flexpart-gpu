//! Production Petterssen orchestration over canonical #171 scalar U/V/W samplers.
//! No field interpolation, submission, wait or host query materialization occurs here.

use super::meteorology::resident::{
    QueryPass, ResidentQueryBatch, ResidentQueryKernels, ResidentSampleMetadata, ResidentStatus,
};
use super::meteorology::{
    CanonicalGpuField, MeteorologyCompositionError, MeteorologyCompositionKernels,
    MeteorologyTimeSelection, SharedHeightTransportBoundary,
};
use super::{GpuContext, ParticleBuffers};
use crate::meteorology::HorizontalGrid;
use crate::physics::VelocityToGridScale;
use wgpu::util::DeviceExt;

#[cfg(test)]
thread_local! {
    // One-lane replay controls fix the two wind vectors at the advection handoff.
    #[cfg(feature = "era5-petterssen-replay")]
    pub(crate) static TEST_FIXED_WINDS: std::cell::Cell<Option<[f32; 6]>> = const { std::cell::Cell::new(None) };

    // Validation-only producer corruption proves one failed lane blocks valid peers.
    pub(crate) static TEST_QUERY_FAULT: std::cell::Cell<Option<(usize, usize)>> = const { std::cell::Cell::new(None) };
}

/// Consumer stages reuse the existing resident layout/pipeline helper.
pub(crate) struct ResidentAdvectionKernels {
    predictor: QueryPass,
    corrector: QueryPass,
    guard: QueryPass,
    commit: QueryPass,
}
impl ResidentAdvectionKernels {
    /// Build the consumer pipelines once per driver, surfacing scoped device errors.
    pub(crate) fn new(ctx: &GpuContext) -> Result<Self, MeteorologyCompositionError> {
        ctx.device.push_error_scope(wgpu::ErrorFilter::Internal);
        ctx.device.push_error_scope(wgpu::ErrorFilter::OutOfMemory);
        ctx.device.push_error_scope(wgpu::ErrorFilter::Validation);
        let kernels = Self {
            predictor: QueryPass::new(
                ctx,
                "Petterssen predictor query",
                include_str!("../shaders/advection_predictor_query.wgsl"),
                &[true, true, true, false, true, true, false, false],
            ),
            corrector: QueryPass::new(
                ctx,
                "Petterssen private corrector",
                include_str!("../shaders/advection_corrector.wgsl"),
                &[true, true, false, false, true, true, true, false],
            ),
            guard: QueryPass::new(
                ctx,
                "Petterssen downstream eligibility",
                include_str!("../shaders/advection_step_guard.wgsl"),
                &[false, true, true],
            ),
            commit: QueryPass::new(
                ctx,
                "Petterssen timestep commit",
                include_str!("../shaders/advection_step_commit.wgsl"),
                &[true, true, false],
            ),
        };
        let errors: Vec<_> = (0..3)
            .filter_map(|_| pollster::block_on(ctx.device.pop_error_scope()))
            .collect();
        if !errors.is_empty() {
            return Err(MeteorologyCompositionError::ResidentDevice(format!(
                "{errors:?}"
            )));
        }
        Ok(kernels)
    }
}

/// Device-owned timestep values/status, retained through the deferred host checkpoint.
/// The six independent status regions cannot clear each other's fatal word.
#[derive(Clone)]
pub(crate) struct ResidentAdvectionStep {
    // Deferred checkpoints retain the complete run target and all source uploads.
    _prepared_sources: Vec<std::sync::Arc<super::shared_height_w::PreparedSharedHeightW>>,
    pub(crate) status: wgpu::Buffer,
    pub(crate) stop_words: wgpu::Buffer,
    pub(crate) values: wgpu::Buffer,
    #[cfg(test)]
    pub(crate) queries: wgpu::Buffer,
    #[cfg(test)]
    pub(crate) corrected_particles: wgpu::Buffer,
    #[cfg(test)]
    pub(crate) settling_provenance_sha256: String,
    #[cfg(test)]
    pub(crate) settling_provenance_json: String,
    boundary: SharedHeightTransportBoundary,
    pub(crate) predictor_heights: wgpu::Buffer,
    params: wgpu::Buffer,
    capacity: u32,
    pub(crate) metadata: Vec<ResidentSampleMetadata>,
}
impl ResidentAdvectionStep {
    /// Allocate and validate explicit timestep resources before recording any scientific stages.
    #[allow(clippy::too_many_arguments)]
    fn prepare(
        ctx: &GpuContext,
        original: &ParticleBuffers,
        staged: &ParticleBuffers,
        settling: &crate::simulation::timeloop::settling::TransportSettlingRoute,
        fields: &[CanonicalGpuField<'_>; 3],
        grid: &HorizontalGrid,
        signed_dt: f32,
        forward_exits: bool,
        scale: VelocityToGridScale,
    ) -> Result<Self, MeteorologyCompositionError> {
        let stop_route = settling.stop_route(ctx, signed_dt)?;
        let invalid = |reason| MeteorologyCompositionError::Incompatible(reason);
        if !original.belongs_to(ctx)
            || !staged.belongs_to(ctx)
            || original.capacity() != staged.capacity()
            || original.particle_count() != staged.particle_count()
        {
            return Err(invalid(
                "advection particle owners/capacity/prefix mismatch",
            ));
        }
        if !signed_dt.is_finite()
            || !scale.x_grid_per_meter.is_finite()
            || !scale.y_grid_per_meter.is_finite()
            || scale.z_grid_per_meter.to_bits() != 1.0_f32.to_bits()
        {
            return Err(invalid(
                "canonical advection requires finite scales and AGL metres with z scale one",
            ));
        }
        let capacity = u32::try_from(original.capacity())
            .map_err(|_| invalid("advection capacity overflow"))?;
        let active = u32::try_from(original.particle_count())
            .map_err(|_| invalid("advection prefix overflow"))?;
        let boundary = SharedHeightTransportBoundary::new(ctx, fields, grid)?;
        let allocation = |words: u64, label| -> Result<wgpu::Buffer, MeteorologyCompositionError> {
            let bytes = words
                .checked_mul(4)
                .ok_or_else(|| invalid("advection size overflow"))?;
            if bytes == 0
                || bytes
                    > ctx.device.limits().max_buffer_size.min(u64::from(
                        ctx.device.limits().max_storage_buffer_binding_size,
                    ))
            {
                return Err(invalid("advection resources exceed device limits"));
            }
            Ok(ctx.device.create_buffer(&wgpu::BufferDescriptor {
                label: Some(label),
                size: bytes,
                usage: wgpu::BufferUsages::STORAGE
                    | wgpu::BufferUsages::COPY_SRC
                    | wgpu::BufferUsages::COPY_DST,
                mapped_at_creation: false,
            }))
        };
        let words = [
            capacity,
            active,
            u32::try_from(grid.nx).map_err(|_| invalid("grid x overflow"))?,
            u32::try_from(grid.ny).map_err(|_| invalid("grid y overflow"))?,
            signed_dt.to_bits(),
            scale.x_grid_per_meter.to_bits(),
            scale.y_grid_per_meter.to_bits(),
            boundary.levels,
            boundary.top_margin_m.to_bits(),
            u32::from(stop_route),
            u32::from(forward_exits),
            u32::from(grid.is_periodic_x()),
        ];
        let result = Self {
            predictor_heights: allocation(u64::from(capacity), "Petterssen raw predictor height")?,
            #[cfg(test)]
            settling_provenance_sha256: settling.provenance_sha256.clone(),
            #[cfg(test)]
            settling_provenance_json: settling.provenance_json.clone(),
            boundary,
            _prepared_sources: fields[0].prepared_advection_sources(),
            #[cfg(test)]
            queries: allocation(16 * u64::from(capacity), "Petterssen final query evidence")?,
            #[cfg(test)]
            corrected_particles: allocation(
                24 * u64::from(capacity),
                "Petterssen pre-physics evidence",
            )?,
            stop_words: allocation(
                u64::from(capacity),
                "Petterssen step-private scientific stops",
            )?,
            status: allocation(
                6 * (u64::from(capacity) + 1) + 1,
                "Petterssen six-stage status",
            )?,
            values: allocation(6 * u64::from(capacity), "Petterssen six sampled components")?,
            params: ctx
                .device
                .create_buffer_init(&wgpu::util::BufferInitDescriptor {
                    label: Some("Petterssen control parameters"),
                    contents: bytemuck::cast_slice(&words),
                    usage: wgpu::BufferUsages::UNIFORM,
                }),
            capacity,
            metadata: Vec::with_capacity(6),
        };
        Ok(result)
    }

    /// Encode both canonical Petterssen stages into private state without submitting.
    #[allow(clippy::too_many_arguments)]
    pub(crate) fn encode(
        ctx: &GpuContext,
        original: &ParticleBuffers,
        staged: &ParticleBuffers,
        settling: &crate::simulation::timeloop::settling::TransportSettlingRoute,
        fields: &[CanonicalGpuField<'_>; 3],
        grid: &HorizontalGrid,
        times: [MeteorologyTimeSelection; 2],
        signed_dt: f32,
        forward_exits: bool,
        scale: VelocityToGridScale,
        kernels: &ResidentAdvectionKernels,
        sampling: &MeteorologyCompositionKernels<'_>,
        resident: &ResidentQueryKernels<'_>,
        encoder: &mut wgpu::CommandEncoder,
    ) -> Result<Self, MeteorologyCompositionError> {
        let mut result = Self::prepare(
            ctx,
            original,
            staged,
            settling,
            fields,
            grid,
            signed_dt,
            forward_exits,
            scale,
        )?;
        #[cfg(test)]
        let query_fault = TEST_QUERY_FAULT.with(std::cell::Cell::take);
        let capacity = result.capacity;
        let active = u32::try_from(original.particle_count())
            .map_err(|_| MeteorologyCompositionError::Incompatible("advection prefix overflow"))?;
        #[cfg(all(test, feature = "era5-petterssen-replay"))]
        let fixed_winds = TEST_FIXED_WINDS.with(std::cell::Cell::take).map(|winds| {
            assert_eq!((capacity, active), (1, 1));
            assert!(winds.iter().all(|wind| wind.is_finite()));
            ctx.device
                .create_buffer_init(&wgpu::util::BufferInitDescriptor {
                    label: Some("Frozen Petterssen replay winds"),
                    contents: bytemuck::cast_slice(&winds),
                    usage: wgpu::BufferUsages::COPY_SRC,
                })
        });
        // Transaction state is an explicit D2D snapshot. Scientific particles remain unchanged until commit.
        encoder.copy_buffer_to_buffer(
            &original.particle_buffer,
            0,
            &staged.particle_buffer,
            0,
            original.particle_buffer.size(),
        );
        encoder.clear_buffer(&result.status, 0, None);
        encoder.clear_buffer(&result.stop_words, 0, None);
        for (time_stage, time) in times.into_iter().enumerate() {
            for (component, field) in fields.iter().enumerate() {
                let index = time_stage * 3 + component;
                let mut batch = ResidentQueryBatch::new(ctx, grid, capacity, active)?;
                if time_stage == 0 {
                    batch.encode_particles(ctx, original, resident, encoder)?;
                } else {
                    let target = batch.encode_reset(ctx, resident, encoder)?;
                    kernels.predictor.encode(
                        ctx,
                        &[
                            &original.particle_buffer,
                            &result.values,
                            &result.status,
                            target.lanes,
                            result.boundary.target.heights(),
                            result.boundary.target.status(),
                            &result.predictor_heights,
                            &result.stop_words,
                            &result.params,
                        ],
                        capacity,
                        encoder,
                    );
                }
                #[cfg(test)]
                if query_fault == Some((component, time_stage)) {
                    let fault = QueryPass::new(ctx, "validation invalid query lane",
                        "@group(0) @binding(0) var<storage,read_write> words:array<u32>; @group(0) @binding(1) var<uniform> unused:vec4<u32>; @compute @workgroup_size(1) fn main(){words[2]=0x7fc00000u;}", &[false]);
                    fault.encode(
                        ctx,
                        &[batch.write_target().lanes, &result.params],
                        1,
                        encoder,
                    );
                }
                #[cfg(test)]
                if component == 0 {
                    encoder.copy_buffer_to_buffer(
                        batch.write_target().lanes,
                        0,
                        &result.queries,
                        time_stage as u64 * u64::from(capacity) * 32,
                        u64::from(capacity) * 32,
                    );
                }
                let mut plan = field.prepare_resident(ctx, &mut batch, time)?;
                let sample = plan.encode(ctx, sampling, resident, encoder)?;
                result.metadata.push(sample.metadata.clone());
                let (wind_buffer, wind_offset) = (sample.values, 0);
                #[cfg(all(test, feature = "era5-petterssen-replay"))]
                let (wind_buffer, wind_offset) = fixed_winds
                    .as_ref()
                    .map_or((wind_buffer, wind_offset), |buffer| {
                        (buffer, index as u64 * 4)
                    });
                encoder.copy_buffer_to_buffer(
                    wind_buffer,
                    wind_offset,
                    &result.values,
                    index as u64 * u64::from(capacity) * 4,
                    u64::from(capacity) * 4,
                );
                encoder.copy_buffer_to_buffer(
                    sample.status,
                    0,
                    &result.status,
                    index as u64 * (u64::from(capacity) + 1) * 4,
                    (u64::from(capacity) + 1) * 4,
                );
            }
        }
        kernels.corrector.encode(
            ctx,
            &[
                &original.particle_buffer,
                &result.values,
                &result.status,
                &staged.particle_buffer,
                result.boundary.target.heights(),
                result.boundary.target.status(),
                &result.predictor_heights,
                &result.stop_words,
                &result.params,
            ],
            capacity,
            encoder,
        );
        #[cfg(test)]
        encoder.copy_buffer_to_buffer(
            &staged.particle_buffer,
            0,
            &result.corrected_particles,
            0,
            staged.particle_buffer.size(),
        );
        // A separate dispatch observes failures from every workgroup before downstream physics.
        kernels.guard.encode(
            ctx,
            &[
                &staged.particle_buffer,
                &result.status,
                &result.stop_words,
                &result.params,
            ],
            capacity,
            encoder,
        );
        Ok(result)
    }

    /// Publish private downstream results only after whole-step device eligibility.
    pub(crate) fn encode_commit(
        &self,
        ctx: &GpuContext,
        staged: &ParticleBuffers,
        original: &ParticleBuffers,
        kernels: &ResidentAdvectionKernels,
        encoder: &mut wgpu::CommandEncoder,
    ) {
        kernels.commit.encode(
            ctx,
            &[
                &staged.particle_buffer,
                &self.status,
                &original.particle_buffer,
                &self.params,
            ],
            self.capacity,
            encoder,
        );
    }

    /// Final control-plane observation only; no query or value leaves the device between stages.
    pub(crate) async fn require_success(
        &self,
        ctx: &GpuContext,
    ) -> Result<(), MeteorologyCompositionError> {
        let words = super::download_buffer_typed::<u32>(
            ctx,
            &self.status,
            6 * (self.capacity as usize + 1) + 1,
            "Petterssen final status",
        )
        .await
        .map_err(|_| {
            MeteorologyCompositionError::Incompatible("Petterssen status readback failed")
        })?;
        for region in words[..words.len() - 1].chunks_exact(self.capacity as usize + 1) {
            ResidentStatus {
                fatal: region[0] != 0,
                lanes: region[1..].to_vec(),
            }
            .require_success()?;
        }
        if words.last() != Some(&0) {
            return Err(MeteorologyCompositionError::Incompatible(
                "Petterssen corrected arithmetic failed",
            ));
        }
        Ok(())
    }
}
