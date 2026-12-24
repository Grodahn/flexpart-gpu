//! #471 transport sampler of one prepared shared-height U/V/W vector.
//!
//! The kernel follows `interpol_wind_meter` of FLEXPART 11.2 (`interpol_mod.f90:1656-1708`):
//! one vertical neighbourhood and one set of weights per particle serve U, V and W of both
//! analyses, and only the two bracketing levels are read. All intermediate values are shader
//! locals, so no resource here depends on the number of levels.
//!
//! This is the only sampler of the production Petterssen stages. The scalar route in
//! [`super::resident`] stays the query API of every other field and the bitwise reference of
//! this kernel. Preparation, identities, time brackets and status reasons keep their owners.

use super::resident::{storage, uniform, QueryPass, ResidentSampleMetadata};
use super::shared_uv::PreparationStatusKernel;
use super::{
    CanonicalGpuField, FieldId, GpuContext, MeteorologyCompositionError, MeteorologyTimeSelection,
};
use crate::gpu::{temporal::temporal_blend_weights, ParticleBuffers};

/// Storage bindings of `shared_height_wind_sample.wgsl`.
const SAMPLE_STORAGE_BUFFERS: u32 = 11;
/// Words of one #171 query lane.
const QUERY_LANE_WORDS: u64 = 8;
const COMPONENTS: [FieldId; 3] = [FieldId::WindU, FieldId::WindV, FieldId::VerticalVelocity];

/// Pipelines of the transport sampler, built once per driver.
pub(crate) struct SharedWindKernels {
    producer: QueryPass,
    preparation: PreparationStatusKernel,
    sample: QueryPass,
}

/// Sampling resources of one timestep. Both Petterssen stages use them in turn.
pub(crate) struct SharedWindStep<'a> {
    /// #171 query lanes; the producer of each stage overwrites all of them.
    pub(crate) queries: wgpu::Buffer,
    /// One word, nonzero if [`SharedWindKernels::encode_preparation_check`] found a failed source.
    preparation_failed: wgpu::Buffer,
    /// Six regions of `capacity + 1` words, `stage * 3 + component`.
    status: &'a wgpu::Buffer,
    /// Six regions of `capacity` words, `stage * 3 + component`.
    winds: &'a wgpu::Buffer,
    capacity: u32,
    active_count: u32,
}

impl<'a> SharedWindStep<'a> {
    /// Allocate the only sampling scratch: one query lane per particle and one word.
    /// # Errors
    /// Rejects an empty batch and sizes beyond the device limits.
    pub(crate) fn new(
        ctx: &GpuContext,
        [capacity, active_count]: [u32; 2],
        status: &'a wgpu::Buffer,
        winds: &'a wgpu::Buffer,
    ) -> Result<Self, MeteorologyCompositionError> {
        Ok(Self {
            queries: storage(
                ctx,
                u64::from(capacity) * QUERY_LANE_WORDS,
                "transport query lanes",
            )?,
            preparation_failed: storage(ctx, 1, "transport preparation check")?,
            status,
            winds,
            capacity,
            active_count,
        })
    }

    /// Bytes that sampling allocates in addition to the winds and status of the step.
    #[cfg(test)]
    pub(crate) fn scratch_bytes(&self) -> u64 {
        self.queries.size() + self.preparation_failed.size()
    }
}

impl SharedWindKernels {
    /// Whether the adapter can bind the complete vector in one stage.
    pub(crate) fn supported(ctx: &GpuContext) -> bool {
        ctx.device.limits().max_storage_buffers_per_shader_stage >= SAMPLE_STORAGE_BUFFERS
    }

    /// Build the pipelines. The caller owns the device error scopes.
    /// # Errors
    /// Surfaces device errors.
    pub(crate) fn new(ctx: &GpuContext) -> Result<Self, MeteorologyCompositionError> {
        Ok(Self {
            producer: QueryPass::new(
                ctx,
                "particle query producer",
                include_str!("../../shaders/particle_query.wgsl"),
                &[true, false],
            ),
            preparation: PreparationStatusKernel::new(ctx)?,
            sample: QueryPass::new(
                ctx,
                "shared-height wind sample",
                include_str!("../../shaders/shared_height_wind_sample.wgsl"),
                &[
                    true, true, true, true, true, true, true, true, true, false, false,
                ],
            ),
        })
    }

    /// Check every column of both prepared analyses once, before any sample of the step.
    ///
    /// The prepared fields are immutable during the step, so both stages and all three
    /// components share the result. A failed column outside every stencil still rejects.
    pub(crate) fn encode_preparation_check(
        &self,
        ctx: &GpuContext,
        fields: &[CanonicalGpuField<'_>; 3],
        step: &SharedWindStep<'_>,
        encoder: &mut wgpu::CommandEncoder,
    ) {
        encoder.clear_buffer(&step.preparation_failed, 0, None);
        for member in &fields[0].members {
            self.preparation
                .encode(ctx, member, &step.preparation_failed, encoder);
        }
    }

    /// Copy the split particle positions into the query lanes of the first stage.
    pub(crate) fn encode_particle_queries(
        &self,
        ctx: &GpuContext,
        particles: &ParticleBuffers,
        step: &SharedWindStep<'_>,
        encoder: &mut wgpu::CommandEncoder,
    ) {
        self.producer.encode(
            ctx,
            &[
                &particles.particle_buffer,
                &step.queries,
                &uniform(ctx, &[step.capacity, step.active_count, 0, 0]),
            ],
            step.capacity,
            encoder,
        );
    }

    /// Sample the complete vector at the current query lanes and write its three regions.
    ///
    /// `fields` is a vector that `SharedHeightTransportBoundary::new` accepted: one target,
    /// one grid and the same two analyses for every component.
    /// # Errors
    /// Rejects an unprepared vector and a time outside the bracket before encoding.
    pub(crate) fn encode_sample(
        &self,
        ctx: &GpuContext,
        fields: &[CanonicalGpuField<'_>; 3],
        time: MeteorologyTimeSelection,
        stage: u32,
        step: &SharedWindStep<'_>,
        encoder: &mut wgpu::CommandEncoder,
    ) -> Result<[ResidentSampleMetadata; 3], MeteorologyCompositionError> {
        let invalid = || MeteorologyCompositionError::Incompatible("transport wind vector");
        if fields.iter().map(|f| f.field_id).ne(COMPONENTS) {
            return Err(invalid());
        }
        let (indices, bracket, _, _) = fields[0].select_sources(time)?;
        let bracket = bracket.ok_or_else(invalid)?;
        let [dt1, dt2, dtt] = temporal_blend_weights(&bracket)?;
        let prepared = fields[0].members[indices[0]]
            .prepared_uv
            .as_ref()
            .ok_or_else(invalid)?;
        let source = prepared.source_identity();
        let dimension = |n: usize| u32::try_from(n).map_err(|_| invalid());
        let params = uniform(
            ctx,
            &[
                step.capacity,
                step.active_count,
                dimension(source.grid.nx)?,
                dimension(source.grid.ny)?,
                source.levels,
                stage,
                dt1.to_bits(),
                dt2.to_bits(),
                dtt.to_bits(),
                0,
                0,
                0,
            ],
        );
        let mut buffers = vec![&step.queries, prepared.target().heights()];
        for index in &indices {
            for field in fields {
                buffers.push(
                    field.members[*index]
                        .prepared_values()
                        .ok_or_else(invalid)?,
                );
            }
        }
        buffers.extend([&step.preparation_failed, step.status, step.winds, &params]);
        self.sample.encode(ctx, &buffers, step.capacity, encoder);

        let metadata = |field: &CanonicalGpuField<'_>| {
            field.resident_metadata(
                [step.capacity, step.active_count],
                &indices,
                Some(&bracket),
                time,
            )
        };
        Ok([
            metadata(&fields[0])?,
            metadata(&fields[1])?,
            metadata(&fields[2])?,
        ])
    }
}

#[cfg(test)]
#[path = "shared_wind_tests.rs"]
mod tests;
