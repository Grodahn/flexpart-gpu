//! Wind at the start of a step, which gives the horizontal turbulence its direction (#757).
//!
//! One more pass of the transport sampler `shared_height_wind_sample.wgsl`, before the transport and
//! at the query lanes of the turbulence. The transport samples the same wind again, but its buffers
//! belong to the deterministic run, too. A deterministic run never builds this.
//!
//! The pass has a status buffer of its own. The status of the run counts the two samples of the
//! transport, and the mass audit compares that number.
//!
//! FLEXPART 11.2 samples this wind once in each pass (`advance_mod.f90:529-545`) and uses it for the
//! displacement and, over `dxsave` and `dysave` (609-612), for the direction (273).
//! `pbl_sample_gate.wgsl` owns the turn and reads both buffers. It replaces U and V by the velocity
//! that it keeps for the turbulence, and W too in the lane of a particle above the layer (#643).

use super::{
    bind_sample, qualification_pass, sample_pass, storage, uniform, CanonicalGpuField, GpuContext,
    MeteorologyCompositionError, MeteorologyTimeSelection, QueryPass, SharedWindKernels,
    SharedWindQualification, SharedWindStep,
};
#[cfg(test)]
use std::cell::{Cell, RefCell};

const COMPLETION_SHADER: &str = include_str!("../../shaders/start_wind_completion.wgsl");
const COMPONENTS: u64 = 3;

/// Wind vector of a bracket, its verdict and the start time of the step.
#[derive(Clone, Copy)]
pub(crate) struct StartWindSource<'a> {
    pub(crate) fields: &'a [CanonicalGpuField<'a>; 3],
    pub(crate) qualification: &'a SharedWindQualification,
    pub(crate) time: MeteorologyTimeSelection,
}

/// Lanes of the start wind. Memory: 24 bytes for each particle slot and 16 bytes.
pub(crate) struct StartWindLanes {
    /// U, V and W of all lanes, one region after the other.
    winds: wgpu::Buffer,
    /// Three regions of `capacity + 1` words as in the status of the run, then the finished workgroups.
    status: wgpu::Buffer,
    /// Absent in a run with host winds. The buffers then hold one word each, and nobody reads them.
    sampler: Option<StartWindSampler>,
    capacity: u32,
    /// The sampled wind of the last step, because the gate replaces U and V. Only on request.
    #[cfg(test)]
    sampled: RefCell<Option<wgpu::Buffer>>,
}

struct StartWindSampler {
    qualification: QueryPass,
    sample: QueryPass,
}

impl StartWindLanes {
    /// Allocate the lanes, for a run with canonical winds if `is_sampled`.
    /// # Errors
    /// Rejects an adapter without the bindings of the sampler and sizes beyond the device limits.
    pub(crate) fn new(
        ctx: &GpuContext,
        capacity: u32,
        is_sampled: bool,
    ) -> Result<Self, MeteorologyCompositionError> {
        if is_sampled && !SharedWindKernels::supported(ctx) {
            return Err(MeteorologyCompositionError::Unsupported(
                "start wind of the turbulence on an adapter without the bindings of the wind sampler",
            ));
        }
        let lanes = u64::from(capacity);
        let [winds, status] = if is_sampled {
            [COMPONENTS * lanes, COMPONENTS * (lanes + 1) + 1]
        } else {
            [1, 1]
        };
        Ok(Self {
            winds: storage(ctx, winds, "turbulence start winds")?,
            status: storage(ctx, status, "turbulence start wind status")?,
            sampler: is_sampled.then(|| StartWindSampler {
                qualification: qualification_pass(ctx),
                sample: sample_pass(ctx, COMPLETION_SHADER),
            }),
            capacity,
            #[cfg(test)]
            sampled: RefCell::new(None),
        })
    }

    /// Whether each step samples the wind, so that the gate turns and keeps the velocities.
    pub(crate) const fn is_sampled(&self) -> bool {
        self.sampler.is_some()
    }

    pub(crate) const fn winds(&self) -> &wgpu::Buffer {
        &self.winds
    }

    pub(crate) const fn status(&self) -> &wgpu::Buffer {
        &self.status
    }

    /// Record the sample at `queries` for the first `active_count` lanes, or nothing for host winds.
    /// # Errors
    /// Rejects a run that changes between canonical and host winds, and all errors of the sampler.
    pub(crate) fn encode(
        &self,
        ctx: &GpuContext,
        source: Option<&StartWindSource<'_>>,
        queries: &wgpu::Buffer,
        active_count: u32,
        encoder: &mut wgpu::CommandEncoder,
    ) -> Result<(), MeteorologyCompositionError> {
        let (sampler, source) = match (&self.sampler, source) {
            (None, None) => return Ok(()),
            (Some(sampler), Some(source)) => (sampler, source),
            _ => {
                return Err(MeteorologyCompositionError::Incompatible(
                    "a run cannot change between canonical and host winds",
                ))
            }
        };
        if !source.fields.iter().all(|field| field.belongs_to(ctx)) {
            return Err(MeteorologyCompositionError::Incompatible(
                "start wind of another device context",
            ));
        }
        let step = SharedWindStep::new(
            [self.capacity, active_count],
            queries,
            &self.status,
            &self.winds,
        );
        let bound = bind_sample(source.fields, source.qualification, source.time, 0, &step)?;
        // Without its dispatch the sampler leaves zeros here, which the gate refuses.
        encoder.clear_buffer(&self.status, 0, None);
        #[cfg(test)]
        let lanes = TEST_WIND_LANES.take().unwrap_or(self.capacity);
        #[cfg(not(test))]
        let lanes = self.capacity;
        if lanes > 0 {
            // The transport owns the verdict of the bracket, but its scan comes later in this encoder.
            source
                .qualification
                .encode(ctx, &sampler.qualification, encoder);
            let mut buffers = bound.buffers;
            let params = uniform(ctx, &bound.params);
            buffers.push(&params);
            sampler.sample.encode(ctx, &buffers, lanes, encoder);
        }
        #[cfg(test)]
        if TEST_KEEP_SAMPLED.get() {
            let copy = storage(ctx, self.winds.size() / 4, "test start winds")?;
            encoder.copy_buffer_to_buffer(&self.winds, 0, &copy, 0, copy.size());
            self.sampled.replace(Some(copy));
        }
        Ok(())
    }

    /// U, V and W of the last step, before the gate.
    #[cfg(test)]
    pub(crate) fn test_sampled(&self) -> Option<wgpu::Buffer> {
        self.sampled.borrow().clone()
    }
}

// Lanes that the next start-wind sample dispatches instead of all. Zero leaves out the whole pass.
#[cfg(test)]
thread_local! {
    pub(crate) static TEST_WIND_LANES: Cell<Option<u32>> = const { Cell::new(None) };
    /// Whether each step copies its sampled wind. The copy is device memory that production has not.
    pub(crate) static TEST_KEEP_SAMPLED: Cell<bool> = const { Cell::new(false) };
}
