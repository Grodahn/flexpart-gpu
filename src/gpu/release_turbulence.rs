//! Device initialization of Gaussian within-PBL velocities immediately after release placement.

use super::advection_resident::ResidentTransportStatus;
use super::error_scopes::DeviceErrorScopes;
use super::meteorology::{
    pbl_surface::CanonicalPblSurface,
    resident::{uniform, QueryPass},
    MeteorologyCompositionError, MeteorologyTimeSelection,
};
use super::pbl_sample::bound_grids;
use super::retirement_records::RetirementRecords;
use super::temporal::temporal_blend_weights;
use super::{GpuContext, ParticleBuffers};
use crate::meteorology::temporal::RequestedSampleTime;
use crate::particle_identity::LogicalParticlePopulation;
use crate::physics::{LogicalPhiloxLayout, ParticlePhiloxProcess, PhiloxCounter, PhiloxKey};

/// Release-time arguments, including the process counter and the run key.
pub(crate) const RELEASE_TURBULENCE_UNIFORM_BYTES: u64 = 80;
const STORAGE_BINDINGS: u32 = 12;
const SHADER: &str = concat!(
    include_str!("../shaders/pbl_sample_profile.wgsl"),
    include_str!("../shaders/philox_core.wgsl"),
    include_str!("../shaders/hanna_profiles.wgsl"),
    include_str!("../shaders/langevin_update.wgsl"),
    include_str!("../shaders/turbulent_release.wgsl"),
);

/// Device pipeline and ready-to-encode release inputs from the two analyses.
pub(super) struct ReleaseTurbulence {
    pipeline: QueryPass,
    batch: Option<ReleaseProfileBatch>,
}

struct ReleaseProfileBatch {
    grids: [wgpu::Buffer; 8],
    words: [u32; (RELEASE_TURBULENCE_UNIFORM_BYTES / 4) as usize],
}

impl ReleaseProfileBatch {
    /// Arguments of one batch: the grids of both analyses, their size, the release time with its weights
    /// between the analyses, and the capacity, first slot and number of the released particles.
    fn new(
        grids: [wgpu::Buffer; 8],
        [nx, ny]: [u32; 2],
        (epoch, [dt1, dt2, dtt]): (i32, [f32; 3]),
        [capacity, first_slot, count]: [u32; 3],
        population: LogicalParticlePopulation,
        (key, base): (PhiloxKey, PhiloxCounter),
    ) -> Result<Self, MeteorologyCompositionError> {
        let layout = LogicalPhiloxLayout::new(population, ParticlePhiloxProcess::ReleaseTurbulence)
            .map_err(|_| {
                MeteorologyCompositionError::Incompatible("Gaussian release Philox domain")
            })?;
        let [counter0, counter1, counter2, counter3] = layout.step_counter(base, 0);
        Ok(Self {
            grids,
            words: [
                capacity,
                first_slot,
                count,
                population.count(),
                nx,
                ny,
                u32::from_ne_bytes(epoch.to_ne_bytes()),
                0,
                dt1.to_bits(),
                dt2.to_bits(),
                dtt.to_bits(),
                0,
                counter0,
                counter1,
                counter2,
                counter3,
                key[0],
                key[1],
                0,
                0,
            ],
        })
    }
}

impl ReleaseTurbulence {
    pub(super) fn new(ctx: &GpuContext) -> Result<Self, MeteorologyCompositionError> {
        let limits = ctx.device.limits();
        if limits.max_storage_buffers_per_shader_stage < STORAGE_BINDINGS
            || limits.max_bindings_per_bind_group <= STORAGE_BINDINGS
        {
            return Err(MeteorologyCompositionError::Unsupported(
                "Gaussian release initialization needs 12 storage bindings",
            ));
        }
        let scopes = DeviceErrorScopes::open(&ctx.device);
        let pipeline = QueryPass::new(
            ctx,
            "Gaussian turbulent release",
            SHADER,
            &[
                false, true, true, true, true, true, true, true, true, false, false, true,
            ],
        );
        if let Some(error) = scopes.close().into_iter().next() {
            return Err(MeteorologyCompositionError::ResidentDevice(
                error.to_string(),
            ));
        }
        Ok(Self {
            pipeline,
            batch: None,
        })
    }

    /// Resolve weather at injection time, without using the predicted transport stage or a host PBL.
    #[allow(clippy::too_many_arguments)]
    pub(super) fn prepare(
        &mut self,
        ctx: &GpuContext,
        surface: &CanonicalPblSurface,
        time: RequestedSampleTime,
        particles: &ParticleBuffers,
        slots: std::ops::Range<usize>,
        key: PhiloxKey,
        base: PhiloxCounter,
    ) -> Result<(), MeteorologyCompositionError> {
        let invalid = |reason| MeteorologyCompositionError::Incompatible(reason);
        let word = |n| u32::try_from(n).map_err(|_| invalid("turbulent release dimensions"));
        let population =
            particles
                .logical_population()
                .ok_or(MeteorologyCompositionError::Missing(
                    "Gaussian turbulent release requires logical particle IDs",
                ))?;
        let analyses = CanonicalPblSurface::analyses(Some(surface))?;
        let temporal = surface.step_time(MeteorologyTimeSelection::Instantaneous(time))?;
        let [dt1, dt2, dtt] = temporal_blend_weights(&temporal)?;
        if analyses.grid.is_periodic_x()
            || !analyses.values.iter().all(|grids| grids.belongs_to(ctx))
            || slots.end > particles.capacity()
        {
            return Err(invalid(
                "Gaussian turbulent release grid, device or slot range",
            ));
        }
        let epoch = i32::try_from(time.epoch_seconds)
            .map_err(|_| invalid("Gaussian release time outside the particle clock"))?;
        let [lower, upper] = analyses.values.map(bound_grids);
        self.batch = Some(ReleaseProfileBatch::new(
            std::array::from_fn(|i| if i < 4 { lower[i] } else { upper[i - 4] }.clone()),
            [word(analyses.grid.nx)?, word(analyses.grid.ny)?],
            (epoch, [dt1, dt2, dtt]),
            [
                word(particles.capacity())?,
                word(slots.start)?,
                word(slots.len())?,
            ],
            population,
            (key, base),
        )?);
        Ok(())
    }

    /// Forget the previously submitted range while retaining the run's pipeline.
    pub(super) fn clear(&mut self) {
        self.batch = None;
    }

    /// Initialize only the placed release batch and leave a pre-transport payload for output.
    pub(super) fn encode(
        &self,
        ctx: &GpuContext,
        payload: &wgpu::Buffer,
        particles: &ParticleBuffers,
        status: &ResidentTransportStatus,
        records: &RetirementRecords,
        encoder: &mut wgpu::CommandEncoder,
    ) {
        let Some(batch) = &self.batch else { return };
        let params = uniform(ctx, &batch.words);
        let mut buffers = vec![&particles.particle_buffer];
        buffers.extend(&batch.grids);
        buffers.extend([status.buffer(), payload, records.buffer(), &params]);
        self.pipeline.encode(ctx, &buffers, batch.words[2], encoder);
    }
}

#[path = "release_ensemble.rs"]
pub(crate) mod ensemble;

#[cfg(test)]
#[path = "release_turbulence_tests.rs"]
pub(crate) mod tests;
