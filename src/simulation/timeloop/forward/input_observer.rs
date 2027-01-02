//! One more sample of the wind and of the density pair of a step, at the lanes of an observer (#520, #151).
//!
//! A step samples at its particles only, and `pbl_sample_gate.wgsl` replaces U and V of its start wind,
//! and W too for a particle that starts the step above the boundary layer (#643).
//! The input comparison with FLEXPART 11.2 needs fixed heights. [`ForwardInputObserver`] therefore records
//! the same two production samplers once more, on the same buffers and at the same time, after the
//! device has accepted the step. It owns all lanes that it writes.
//!
//! The first lanes are those of the particles, copied on the device from the lanes of the step. The caller
//! compares them with what the step used, so a pass over other buffers or another time is an error. It
//! compares the density pair in every lane, W only in the lanes that start in the layer, and never U and V.
//!
//! **Removal:** see `docs/research/candidate-export-520.md`.

use crate::gpu::meteorology::{
    resident::{
        ResidentQueryBatch, ResidentQueryBatchParts, ResidentQueryKernelParts,
        ResidentQueryKernels, ResidentQueryLane,
    },
    shared_density_sample::{SharedDensitySampler, SharedDensitySamples, DENSITY_SAMPLE_BYTES},
    shared_wind::start_wind::{StartWindLanes, StartWindSource},
    MeteorologyCompositionError, MeteorologyTimeSelection,
};
use crate::gpu::{download_buffer_typed, workgroups_1d, GpuContext};
use crate::meteorology::HorizontalGrid;
use crate::simulation::{CanonicalMeteorologyResources, TimeLoopError};
use serde::Serialize;

const LANE_BYTES: u64 = size_of::<ResidentQueryLane>() as u64;
/// Cell and fraction of both axes, the first words of a lane. Height and activity follow.
const HORIZONTAL_BYTES: u64 = 16;
/// U, V and W.
const COMPONENTS: usize = 3;
/// Workgroup size of the wind sampler.
const WORKGROUP: u32 = 64;
/// #171 reason of a lane with values.
const LANE_VALID: u32 = 2;

const fn invalid(reason: &'static str) -> MeteorologyCompositionError {
    MeteorologyCompositionError::Incompatible(reason)
}

/// Wind and density pair that the production samplers return for one lane.
#[derive(Debug, Clone, Copy, PartialEq, Serialize)]
pub struct ForwardFieldSample {
    /// Height above ground \[m\].
    pub height_agl_m: f32,
    /// U, V and W \[m/s\].
    pub wind_m_s: [f32; COMPONENTS],
    /// Air density \[kg/m3\].
    pub air_density_kg_m3: f32,
    /// Vertical gradient of the density \[kg/m4\].
    pub density_gradient_kg_m4: f32,
}

/// Lanes and pipelines of the observation of one run.
pub struct ForwardInputObserver {
    batch: ResidentQueryBatchParts,
    kernels: ResidentQueryKernelParts,
    wind: StartWindLanes,
    density: SharedDensitySampler,
    pairs: SharedDensitySamples,
    particle_slots: u32,
    heights_agl_m: Vec<f32>,
}

impl ForwardInputObserver {
    /// Allocate the lanes of `particle_slots` particles and of the fixed heights \[m AGL\].
    ///
    /// # Errors
    /// Rejects missing, negative and non-finite heights, an invalid grid, sizes beyond the device
    /// limits and an adapter without the bindings of the samplers.
    pub fn new(
        ctx: &GpuContext,
        grid: &HorizontalGrid,
        particle_slots: usize,
        heights_agl_m: &[f32],
    ) -> Result<Self, TimeLoopError> {
        if heights_agl_m.is_empty() || heights_agl_m.iter().any(|z| !(z.is_finite() && *z >= 0.0)) {
            return Err(invalid("heights of the input observer").into());
        }
        let count = |n: usize| u32::try_from(n).map_err(|_| invalid("lanes of the input observer"));
        let particle_slots = count(particle_slots)?;
        let lanes = particle_slots
            .checked_add(count(heights_agl_m.len())?)
            .ok_or(invalid("lanes of the input observer"))?;
        Ok(Self {
            batch: ResidentQueryBatchParts::of(ResidentQueryBatch::new(ctx, grid, lanes, lanes)?),
            kernels: ResidentQueryKernelParts::of(ResidentQueryKernels::new(ctx)?),
            wind: StartWindLanes::new(ctx, lanes, true)?,
            density: SharedDensitySampler::new(ctx)?,
            pairs: SharedDensitySamples::new(ctx, lanes)?,
            particle_slots,
            heights_agl_m: heights_agl_m.to_vec(),
        })
    }

    fn lanes(&self) -> u32 {
        self.particle_slots + u32::try_from(self.heights_agl_m.len()).expect("checked in new")
    }

    pub(super) const fn particle_slots(&self) -> u32 {
        self.particle_slots
    }

    /// Device memory of all lanes \[bytes\], which the cohort plan declares.
    #[must_use]
    pub fn device_bytes(&self) -> u64 {
        let queries = u64::from(self.lanes()) * (LANE_BYTES + DENSITY_SAMPLE_BYTES);
        queries
            + self.batch.status_buffer().size()
            + self.wind.winds().size()
            + self.wind.status().size()
    }

    /// Sample at the particle lanes in `queries` and at the fixed heights above the first one.
    ///
    /// The result has one entry for each particle slot, `None` for an inactive one, and then one for each
    /// height. It submits its own commands and waits for the readback.
    ///
    /// # Errors
    /// Weather without the prepared vector or the density pair, an inactive first slot, a lane or a
    /// pass without a complete status, a value that is not finite, and device errors.
    pub(crate) async fn sample(
        &self,
        ctx: &GpuContext,
        met: &CanonicalMeteorologyResources<'_>,
        time: MeteorologyTimeSelection,
        queries: &wgpu::Buffer,
    ) -> Result<Vec<Option<ForwardFieldSample>>, TimeLoopError> {
        let batch = self.batch.batch(ctx, self.lanes())?;
        let mut encoder = ctx
            .device
            .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
        let target = batch.encode_reset(ctx, &self.kernels.kernels(ctx)?, &mut encoder)?;
        self.encode_lanes(ctx, queries, target.lanes, &mut encoder);
        encoder.clear_buffer(self.pairs.values(), 0, None);
        #[cfg(test)]
        let is_density_sampled = !TEST_WITHOUT_DENSITY.take();
        #[cfg(not(test))]
        let is_density_sampled = true;
        if is_density_sampled {
            self.density.encode(
                ctx,
                met.density_fields()?,
                time,
                &batch,
                &self.pairs,
                &mut encoder,
            )?;
        }
        let source = StartWindSource {
            fields: met.fields(),
            qualification: met.wind_qualification()?,
            time,
        };
        self.wind
            .encode(ctx, Some(&source), target.lanes, self.lanes(), &mut encoder)?;
        ctx.submit(encoder.finish())?;
        self.read(ctx, target.lanes).await
    }

    /// Particle lanes of the step, then the fixed heights at the place of the first particle slot.
    ///
    /// Only heights come from the host. It writes them before the commands of the encoder run.
    fn encode_lanes(
        &self,
        ctx: &GpuContext,
        queries: &wgpu::Buffer,
        lanes: &wgpu::Buffer,
        encoder: &mut wgpu::CommandEncoder,
    ) {
        let first = u64::from(self.particle_slots) * LANE_BYTES;
        encoder.copy_buffer_to_buffer(queries, 0, lanes, 0, first);
        for (index, height) in (0_u64..).zip(&self.heights_agl_m) {
            let lane = first + index * LANE_BYTES;
            encoder.copy_buffer_to_buffer(queries, 0, lanes, lane, HORIZONTAL_BYTES);
            let words = [height.to_bits(), 1, 0, 0];
            ctx.queue
                .write_buffer(lanes, lane + HORIZONTAL_BYTES, bytemuck::cast_slice(&words));
        }
    }

    async fn read(
        &self,
        ctx: &GpuContext,
        lanes: &wgpu::Buffer,
    ) -> Result<Vec<Option<ForwardFieldSample>>, TimeLoopError> {
        let count = self.lanes() as usize;
        let region = count + 1;
        let positions =
            download_buffer_typed::<ResidentQueryLane>(ctx, lanes, count, "observer lanes").await?;
        let density_status = self.batch.status_buffer();
        let density_status =
            download_buffer_typed::<u32>(ctx, density_status, region, "observer status").await?;
        let words = COMPONENTS * region + 1;
        let wind_status = self.wind.status();
        let wind_status =
            download_buffer_typed::<u32>(ctx, wind_status, words, "observer wind status").await?;
        let pairs = self.pairs.values();
        let pairs =
            download_buffer_typed::<[f32; 2]>(ctx, pairs, count, "observer density pairs").await?;
        let winds = self.wind.winds();
        let winds =
            download_buffer_typed::<f32>(ctx, winds, COMPONENTS * count, "observer winds").await?;

        let [columns, rows] = workgroups_1d(self.lanes(), WORKGROUP);
        let statuses = || {
            [&density_status[..]]
                .into_iter()
                .chain(wind_status.chunks_exact(region))
        };
        if wind_status[COMPONENTS * region] != columns * rows
            || statuses().any(|status| status[0] != 0)
        {
            return Err(invalid("a sampler of the input observer did not complete").into());
        }
        if positions[0].active == 0 {
            return Err(invalid("the first particle slot of the observed step is inactive").into());
        }
        let mut samples = Vec::with_capacity(count);
        for (lane, position) in positions.iter().enumerate() {
            if position.active == 0 {
                samples.push(None);
                continue;
            }
            let sample = ForwardFieldSample {
                height_agl_m: position.height_agl_m,
                wind_m_s: std::array::from_fn(|component| winds[component * count + lane]),
                air_density_kg_m3: pairs[lane][0],
                density_gradient_kg_m4: pairs[lane][1],
            };
            let is_finite = sample
                .wind_m_s
                .iter()
                .chain(&pairs[lane])
                .all(|v| v.is_finite());
            // The density of an atmosphere is positive, so zero is a lane without a result.
            if !is_finite
                || sample.air_density_kg_m3 <= 0.0
                || statuses().any(|status| status[lane + 1] != LANE_VALID)
            {
                return Err(invalid("a lane of the input observer has no valid sample").into());
            }
            samples.push(Some(sample));
        }
        Ok(samples)
    }
}

#[cfg(test)]
thread_local! {
    /// The next observation leaves out its density pass.
    pub(crate) static TEST_WITHOUT_DENSITY: std::cell::Cell<bool> = const { std::cell::Cell::new(false) };
}
