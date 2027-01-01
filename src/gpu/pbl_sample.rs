//! Sampler of the boundary-layer values at particle lanes (#113 P6).
//!
//! [`PBL_SAMPLE_SHADER`] owns the algorithm and its FLEXPART 11.2 reference. This file owns the
//! checks before encoding and the device resources. One dispatch reads the derived grids of both
//! analyses and writes u*, w*, 1/L and the mixing height of each lane.
//!
//! The query lanes and the status words are those of a [`ResidentQueryBatch`], so one batch can
//! serve this sampler and that of the density. A failure is reported there: the shared word and
//! one reason for each lane. The reset of the batch sets every lane to pending (1), and only this
//! kernel writes valid (2). A lane with reason 2 therefore shows that the sampler ran for it.

use super::meteorology::{
    resident::{uniform, QueryPass, ResidentQueryBatch, ResidentQueryWriteTarget},
    MeteorologyCompositionError,
};
use super::{
    error_scopes::DeviceErrorScopes, temporal::temporal_blend_weights, GpuContext, PblBuffers,
};
use crate::meteorology::{temporal::TemporalBracket, HorizontalGrid};
use std::sync::Arc;

/// Exact kernel source, retained for scientific execution hashes.
pub const PBL_SAMPLE_SHADER: &str = concat!(
    include_str!("../shaders/pbl_sample_profile.wgsl"),
    include_str!("../shaders/pbl_particle_sample.wgsl"),
);
/// Storage bindings of the kernel, as many as the transport sampler needs.
const STORAGE_BUFFERS: u32 = 11;
/// u*, w*, 1/L and mixing height of one lane, one word each.
pub const PBL_SAMPLE_BYTES: u64 = 16;
/// Weights dt1, dt2 and dtt of a time at the earlier analysis. The kernel then takes its values.
const AT_LOWER_ANALYSIS: [f32; 3] = [0.0, 1.0, 1.0];

const fn invalid(reason: &'static str) -> MeteorologyCompositionError {
    MeteorologyCompositionError::Incompatible(reason)
}

/// Create device objects and return the first device error of their creation.
fn created<T>(
    ctx: &GpuContext,
    create: impl FnOnce() -> T,
) -> Result<T, MeteorologyCompositionError> {
    let scopes = DeviceErrorScopes::open(&ctx.device);
    let object = create();
    match scopes.close().into_iter().next() {
        None => Ok(object),
        Some(error) => Err(MeteorologyCompositionError::ResidentDevice(
            error.to_string(),
        )),
    }
}

/// Derived grids of two analyses, borrowed from their owner.
///
/// `PblBuffers` holds neither a grid nor a time, so its owner states both here.
#[derive(Clone, Copy)]
pub struct PblAnalyses<'a> {
    /// Grids of the earlier, then of the later analysis.
    pub values: [&'a PblBuffers; 2],
    /// Horizontal grid of both analyses.
    pub grid: &'a HorizontalGrid,
    /// Valid time of each analysis \[s since the epoch\].
    pub valid_epoch_seconds: [i64; 2],
}

/// Pipeline of the sampler, built once for each context.
pub struct PblSampler {
    context: Arc<()>,
    sample: QueryPass,
}

/// Sampled values of every lane: u* \[m/s\], w* \[m/s\], 1/L \[1/m\] and mixing height \[m\].
///
/// These [`PBL_SAMPLE_BYTES`] per lane are all memory of the sampler besides the query batch.
pub struct PblSamples {
    context: Arc<()>,
    capacity: u32,
    values: wgpu::Buffer,
}

/// Encoded samples that a consumer in the same or a later encoder may bind.
pub struct EncodedPblSamples<'a> {
    /// `array<vec4<f32>>`: u*, w*, 1/L and mixing height of each lane, zero if unusable. The
    /// consumer forms the Obukhov length and decides about an exact zero of 1/L.
    pub values: &'a wgpu::Buffer,
    /// Shared fatal word, then one #171 reason per lane for all four values. A consumer must stop
    /// for the whole batch if word zero is set, and may use only lanes with reason 2.
    pub status: &'a wgpu::Buffer,
}

impl PblSamples {
    /// Allocate the samples of `capacity` lanes.
    /// # Errors
    /// Rejects an empty batch, sizes beyond the device limits and every device error.
    pub fn new(ctx: &GpuContext, capacity: u32) -> Result<Self, MeteorologyCompositionError> {
        let size = u64::from(capacity) * PBL_SAMPLE_BYTES;
        let limits = ctx.device.limits();
        let largest = limits
            .max_buffer_size
            .min(limits.max_storage_buffer_binding_size);
        if size == 0 || size > largest {
            return Err(invalid("PBL sample size exceeds device limits"));
        }
        let values = created(ctx, || {
            ctx.device.create_buffer(&wgpu::BufferDescriptor {
                label: Some("PBL values at the particles"),
                size,
                usage: wgpu::BufferUsages::STORAGE
                    | wgpu::BufferUsages::COPY_SRC
                    | wgpu::BufferUsages::COPY_DST,
                mapped_at_creation: false,
            })
        })?;
        Ok(Self {
            context: Arc::clone(&ctx.identity),
            capacity,
            values,
        })
    }

    /// The buffer that [`EncodedPblSamples::values`] lends after a dispatch.
    pub(crate) const fn values(&self) -> &wgpu::Buffer {
        &self.values
    }
}

/// The grids that the kernel reads, in the order of its bindings.
pub(super) fn bound_grids(pbl: &PblBuffers) -> [&wgpu::Buffer; 4] {
    [&pbl.ustar, &pbl.wstar, &pbl.oli, &pbl.hmix]
}

impl PblSampler {
    /// Build the pipeline.
    /// # Errors
    /// Too few storage bindings, and shader, pipeline or memory errors of the device.
    pub fn new(ctx: &GpuContext) -> Result<Self, MeteorologyCompositionError> {
        let limits = ctx.device.limits();
        if limits.max_storage_buffers_per_shader_stage < STORAGE_BUFFERS
            || limits.max_bindings_per_bind_group <= STORAGE_BUFFERS
        {
            return Err(MeteorologyCompositionError::Unsupported(
                "the PBL sampler needs 11 storage buffers per shader stage",
            ));
        }
        let mut read_only = [true; STORAGE_BUFFERS as usize];
        read_only[9..].fill(false);
        let sample = created(ctx, || {
            QueryPass::new(ctx, "PBL particle sample", PBL_SAMPLE_SHADER, &read_only)
        })?;
        Ok(Self {
            context: Arc::clone(&ctx.identity),
            sample,
        })
    }

    /// Sample all four values at the current query lanes of `batch`, in one dispatch.
    ///
    /// `time` is a time that the owner of the analyses resolved between them. The reset of the
    /// batch and the producer of its lanes must precede this in the same encoder. The derivation
    /// of the grids may precede it, too. Nothing is submitted or read back.
    /// # Errors
    /// Resources of another device, another grid, shape or capacity, a periodic grid, and a time
    /// of other analyses. Nothing is encoded then.
    #[allow(clippy::too_many_arguments)]
    pub fn encode<'a>(
        &self,
        ctx: &GpuContext,
        analyses: PblAnalyses<'_>,
        time: &TemporalBracket,
        batch: &'a ResidentQueryBatch<'_>,
        output: &'a PblSamples,
        encoder: &mut wgpu::CommandEncoder,
    ) -> Result<EncodedPblSamples<'a>, MeteorologyCompositionError> {
        if batch.grid() != analyses.grid {
            return Err(invalid("PBL query grid"));
        }
        let source = time.source_timestamps;
        if [source.lower_epoch_seconds, source.upper_epoch_seconds] != analyses.valid_epoch_seconds
        {
            return Err(invalid("PBL sample time of other analyses"));
        }
        let weights = temporal_blend_weights(time)?;
        self.dispatch(ctx, analyses.values, weights, batch, output, encoder)
    }

    /// Sample grids that already belong to the time of the step, with the same kernel.
    ///
    /// They stand for both analyses, so only the horizontal rule remains. For host surface fields.
    /// # Errors
    /// As [`Self::encode`], without the checks of the times.
    pub(crate) fn encode_step_time<'a>(
        &self,
        ctx: &GpuContext,
        grids: &PblBuffers,
        batch: &'a ResidentQueryBatch<'_>,
        output: &'a PblSamples,
        encoder: &mut wgpu::CommandEncoder,
    ) -> Result<EncodedPblSamples<'a>, MeteorologyCompositionError> {
        self.dispatch(ctx, [grids; 2], AT_LOWER_ANALYSIS, batch, output, encoder)
    }

    fn dispatch<'a>(
        &self,
        ctx: &GpuContext,
        values: [&PblBuffers; 2],
        [dt1, dt2, dtt]: [f32; 3],
        batch: &'a ResidentQueryBatch<'_>,
        output: &'a PblSamples,
        encoder: &mut wgpu::CommandEncoder,
    ) -> Result<EncodedPblSamples<'a>, MeteorologyCompositionError> {
        let own = |context: &Arc<()>| Arc::ptr_eq(context, &ctx.identity);
        if !own(&self.context)
            || !own(&output.context)
            || !batch.belongs_to(ctx)
            || !values.iter().all(|pbl| pbl.belongs_to(ctx))
        {
            return Err(invalid("PBL sampler device ownership"));
        }
        let grid = batch.grid();
        if grid.is_periodic_x() {
            return Err(MeteorologyCompositionError::Unsupported(
                "the PBL sampler has no wrap in x",
            ));
        }
        if values.iter().any(|pbl| pbl.shape != (grid.nx, grid.ny)) {
            return Err(invalid("PBL query grid"));
        }
        if output.capacity != batch.capacity() {
            return Err(invalid("PBL sample capacity"));
        }
        let ResidentQueryWriteTarget {
            lanes,
            capacity,
            active_count,
            ..
        } = batch.write_target();
        let dimension = |n: usize| u32::try_from(n).map_err(|_| invalid("PBL grid range"));
        let params = uniform(
            ctx,
            &[
                capacity,
                active_count,
                dimension(grid.nx)?,
                dimension(grid.ny)?,
                dt1.to_bits(),
                dt2.to_bits(),
                dtt.to_bits(),
                0,
            ],
        );
        let mut buffers = vec![lanes];
        buffers.extend(values.into_iter().flat_map(bound_grids));
        buffers.extend([batch.status_buffer(), &output.values, &params]);
        self.sample.encode(ctx, &buffers, capacity, encoder);
        Ok(EncodedPblSamples {
            values: &output.values,
            status: batch.status_buffer(),
        })
    }
}

#[cfg(test)]
#[path = "pbl_sample_tests.rs"]
mod tests;
