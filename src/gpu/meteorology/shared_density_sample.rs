//! Sampler of the prepared density pair at particle lanes (#647).
//!
//! [`DENSITY_SAMPLE_SHADER`] owns the algorithm and its FLEXPART 11.2 reference. This file owns the
//! checks before encoding and the device resources. It is the sibling of the transport sampler in
//! `shared_wind.rs`: one dispatch reads only the two bracketing heights of both analyses, and no
//! resource here depends on the number of heights.
//!
//! The query lanes and the status words are those of a [`ResidentQueryBatch`]. Its scalar route
//! stays the query API of every other field and the bitwise reference of this kernel. The sampler
//! forms no quotient: the consumer divides at the particle.

use super::resident::{
    storage, uniform, QueryPass, ResidentQueryBatch, ResidentQueryWriteTarget,
    ResidentSampleMetadata,
};
use super::{
    CanonicalGpuField, FieldId, GpuContext, MeteorologyCompositionError, MeteorologyTimeSelection,
};
use crate::gpu::{
    error_scopes::DeviceErrorScopes, shared_height::PreparedBuffer,
    shared_height_density::PreparedSharedHeightDensity, temporal::temporal_blend_weights,
};
use std::sync::Arc;

/// Exact kernel source, retained for scientific execution hashes.
pub const DENSITY_SAMPLE_SHADER: &str =
    include_str!("../../shaders/shared_height_density_sample.wgsl");
/// Storage bindings of the kernel, as many as the transport sampler needs.
const STORAGE_BUFFERS: u32 = 11;
/// Density and gradient of one lane.
const SAMPLE_WORDS: u64 = 2;
/// Memory of the sampler for one lane, beside the query batch.
pub const DENSITY_SAMPLE_BYTES: u64 = 4 * SAMPLE_WORDS;
const PAIR: [FieldId; 2] = [FieldId::AirDensity, FieldId::DensityGradient];

const fn invalid(reason: &'static str) -> MeteorologyCompositionError {
    MeteorologyCompositionError::Incompatible(reason)
}

/// Pipeline of the density sampler, built once for each context.
pub struct SharedDensitySampler {
    context: Arc<()>,
    sample: QueryPass,
}

/// Sampled pair of every lane: density \[kg/m3\], then gradient \[kg/m4\].
///
/// Together with the lanes and status words of the query batch these 8 bytes per lane are all
/// temporary memory of the sampler. One owner can serve any number of samples in turn.
pub struct SharedDensitySamples {
    context: Arc<()>,
    capacity: u32,
    values: wgpu::Buffer,
}

/// Encoded samples that a consumer in the same or a later encoder may bind.
pub struct EncodedDensitySamples<'a> {
    /// `array<vec2<f32>>`: density \[kg/m3\] and gradient \[kg/m4\] of each lane, zero if unusable.
    pub values: &'a wgpu::Buffer,
    /// Shared fatal word, then one #171 reason per lane for both fields. A consumer must stop for
    /// the whole batch if word zero is set, and may use only lanes with reason 2.
    pub status: &'a wgpu::Buffer,
    /// Provenance of density and gradient, equal to that of the scalar route.
    pub metadata: [ResidentSampleMetadata; 2],
}

impl SharedDensitySamples {
    /// Allocate the samples of `capacity` lanes.
    /// # Errors
    /// Rejects an empty batch and sizes beyond the device limits.
    pub fn new(ctx: &GpuContext, capacity: u32) -> Result<Self, MeteorologyCompositionError> {
        let words = u64::from(capacity) * SAMPLE_WORDS;
        Ok(Self {
            context: Arc::clone(&ctx.identity),
            capacity,
            values: storage(ctx, words, "sampled air density and gradient")?,
        })
    }

    /// The buffer that [`EncodedDensitySamples::values`] lends after a dispatch.
    pub(crate) const fn values(&self) -> &wgpu::Buffer {
        &self.values
    }
}

/// Prepared owner of both fields for each analysis, if the two fields are one adopted pair.
pub(crate) fn prepared_pair<'a>(
    fields: &'a [CanonicalGpuField<'_>; 2],
) -> Option<Vec<&'a PreparedSharedHeightDensity>> {
    let [density, gradient] = fields;
    if [density.field_id, gradient.field_id] != PAIR
        || density.members.len() != gradient.members.len()
    {
        return None;
    }
    density
        .members
        .iter()
        .zip(&gradient.members)
        .map(|members| {
            let owner = members.0.prepared_density.as_ref()?;
            let other = members.1.prepared_density.as_ref()?;
            Arc::ptr_eq(owner, other).then_some(&**owner)
        })
        .collect()
}

impl SharedDensitySampler {
    /// Build the pipeline.
    /// # Errors
    /// Too few storage bindings, and shader, pipeline or memory errors of the device.
    pub fn new(ctx: &GpuContext) -> Result<Self, MeteorologyCompositionError> {
        let limits = ctx.device.limits();
        if limits.max_storage_buffers_per_shader_stage < STORAGE_BUFFERS
            || limits.max_bindings_per_bind_group <= STORAGE_BUFFERS
        {
            return Err(invalid("density sampler bindings exceed device limits"));
        }
        let scopes = DeviceErrorScopes::open(&ctx.device);
        let sample = QueryPass::new(
            ctx,
            "shared-height density sample",
            DENSITY_SAMPLE_SHADER,
            &[
                true, true, true, true, true, true, true, true, true, false, false,
            ],
        );
        if let Some(error) = scopes.close().into_iter().next() {
            return Err(MeteorologyCompositionError::ResidentDevice(
                error.to_string(),
            ));
        }
        Ok(Self {
            context: Arc::clone(&ctx.identity),
            sample,
        })
    }

    /// Sample both fields at the current query lanes of `batch`, in one dispatch.
    ///
    /// `fields` is the pair of `CanonicalMeteorologyResources::density_fields`. The reset of the
    /// batch and the producer of its lanes must precede this in the same encoder. Preparation of
    /// the fields may precede it, too, because the device checks its status here. Nothing is
    /// submitted or read back.
    /// # Errors
    /// Fields that are not one adopted density pair, resources of another device, another grid or
    /// capacity, and a time outside the bracket. Nothing is encoded then.
    #[allow(clippy::too_many_arguments)]
    pub fn encode<'a>(
        &self,
        ctx: &GpuContext,
        fields: &[CanonicalGpuField<'_>; 2],
        time: MeteorologyTimeSelection,
        batch: &'a ResidentQueryBatch<'_>,
        output: &'a SharedDensitySamples,
        encoder: &mut wgpu::CommandEncoder,
    ) -> Result<EncodedDensitySamples<'a>, MeteorologyCompositionError> {
        let owners = prepared_pair(fields).ok_or(invalid("sampler needs one density pair"))?;
        let own = |context: &Arc<()>| Arc::ptr_eq(context, &ctx.identity);
        if !own(&self.context)
            || !own(&output.context)
            || !batch.belongs_to(ctx)
            || !fields.iter().all(|field| field.belongs_to(ctx))
        {
            return Err(invalid("density sampler device ownership"));
        }
        if *batch.grid() != fields[0].members[0].grid || output.capacity != batch.capacity() {
            return Err(invalid("density query grid or capacity"));
        }
        let (indices, bracket, _, _) = fields[0].select_sources(time)?;
        let bracket = bracket.ok_or(invalid("density needs an instantaneous time"))?;
        let [dt1, dt2, dtt] = temporal_blend_weights(&bracket)?;
        let ResidentQueryWriteTarget {
            lanes,
            capacity,
            active_count,
            ..
        } = batch.write_target();
        let metadata = |field: &CanonicalGpuField<'_>| {
            field.resident_metadata([capacity, active_count], &indices, Some(&bracket), time)
        };
        let metadata = [metadata(&fields[0])?, metadata(&fields[1])?];

        let dimension = |n: usize| u32::try_from(n).map_err(|_| invalid("density grid range"));
        let [nx, ny] = [dimension(batch.grid().nx)?, dimension(batch.grid().ny)?];
        let uv = owners[indices[0]].uv();
        let params = uniform(
            ctx,
            &[
                capacity,
                active_count,
                nx,
                ny,
                uv.source_identity().levels,
                dt1.to_bits(),
                dt2.to_bits(),
                dtt.to_bits(),
            ],
        );
        let mut buffers = vec![lanes];
        buffers.extend(uv.target().resident().map(PreparedBuffer::read_only));
        for index in &indices {
            buffers.extend(owners[*index].resident().map(PreparedBuffer::read_only));
        }
        buffers.extend([batch.status_buffer(), &output.values, &params]);
        // The batch has checked that the column count fits u32.
        self.sample
            .encode(ctx, &buffers, capacity.max(nx * ny), encoder);
        Ok(EncodedDensitySamples {
            values: &output.values,
            status: batch.status_buffer(),
            metadata,
        })
    }
}
