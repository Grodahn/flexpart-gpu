//! Boundary-layer values of the turbulence step at the particles (#113 P6).
//!
//! In each step, before the transport moves a particle, [`TurbulenceSampling::encode`] records
//!
//! 1. the query lanes at the start position of each particle,
//! 2. the sampler of `pbl_sample.rs`, at the start time of the step,
//! 3. the gate, which refuses the step if an active particle has no valid sample.
//!
//! Position and time are those of the original: `advance_mod.f90:190-198, 520` samples before the
//! particle moves and keeps the values for the whole step. Only the height that the Hanna profile
//! uses still is the height after the resident transport (#642).
//!
//! The kernels read [`TurbulenceInputs`]. Two owners exist: this sampling, and
//! [`PrescribedPblSamples`] for a test of a kernel alone. Neither exists in a run without
//! turbulence.

use super::advection_resident::ResidentTransportStatus;
use super::meteorology::{
    resident::{
        uniform, QueryPass, ResidentQueryBatch, ResidentQueryBatchParts, ResidentQueryKernelParts,
        ResidentQueryKernels,
    },
    MeteorologyCompositionError,
};
use super::pbl_sample::{PblAnalyses, PblSampler, PblSamples};
use super::{workgroups_1d, GpuBufferError, GpuContext, ParticleBuffers, PblBuffers};
use crate::coords::GridDomain;
use crate::meteorology::{temporal::TemporalBracket, HorizontalGrid, LongitudeDomain};
use std::cell::Cell;
use std::sync::{mpsc, Arc};
use wgpu::util::DeviceExt;

/// Kernel source of the gate, retained for scientific execution hashes.
pub const PBL_SAMPLE_GATE_SHADER: &str = include_str!("../shaders/pbl_sample_gate.wgsl");
/// Finished workgroups of the gate and its refusal.
const PERMIT_WORDS: u64 = 2;
const WORD_BYTES: u64 = 4;
/// Workgroup size of the gate.
const GATE_WORKGROUP: u32 = 64;
/// #171 reason of a lane whose values may be used.
const LANE_VALID: u32 = 2;

const fn invalid(reason: &'static str) -> MeteorologyCompositionError {
    MeteorologyCompositionError::Incompatible(reason)
}

/// What a turbulence kernel reads about its lanes, borrowed from the owner of the samples.
///
/// The bindings 1 to 4 of `turbulence_lane_inputs.wgsl`.
#[derive(Clone, Copy)]
pub struct TurbulenceInputs<'a> {
    samples: &'a wgpu::Buffer,
    lane_status: &'a wgpu::Buffer,
    permit: &'a wgpu::Buffer,
    run_status: &'a wgpu::Buffer,
    lanes: usize,
    gate_workgroups: u32,
    fatal_word: u32,
}

impl<'a> TurbulenceInputs<'a> {
    /// Buffers in the order of the bindings 1 to 4.
    #[must_use]
    pub const fn bindings(&self) -> [&'a wgpu::Buffer; 4] {
        [self.samples, self.lane_status, self.permit, self.run_status]
    }

    /// Number of lanes with values. A dispatch may not cover more particle slots.
    #[must_use]
    pub const fn lanes(&self) -> usize {
        self.lanes
    }

    /// Workgroups of a complete gate, which the kernel compares with the permit.
    #[must_use]
    pub const fn gate_workgroups(&self) -> u32 {
        self.gate_workgroups
    }

    /// Index of the word in the run status that a refused lane raises.
    #[must_use]
    pub const fn fatal_word(&self) -> u32 {
        self.fatal_word
    }
}

/// Declared values of each lane for a test or benchmark of a turbulence kernel alone.
///
/// Every lane is valid and the permit is complete, so no sampler and no gate runs. This is no input
/// of a simulation: the drivers accept [`TurbulenceSampling`] only.
pub struct PrescribedPblSamples {
    samples: wgpu::Buffer,
    lane_status: wgpu::Buffer,
    permit: wgpu::Buffer,
    run_status: wgpu::Buffer,
    lanes: usize,
}

impl PrescribedPblSamples {
    /// Upload u\* \[m/s\], w\* \[m/s\], 1/L \[1/m\] and the mixing height \[m\] of each lane.
    #[must_use]
    pub fn new(ctx: &GpuContext, lanes: &[[f32; 4]]) -> Self {
        let storage = |label, words: &[u32]| {
            ctx.device
                .create_buffer_init(&wgpu::util::BufferInitDescriptor {
                    label: Some(label),
                    contents: bytemuck::cast_slice(words),
                    usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_SRC,
                })
        };
        let mut status = vec![LANE_VALID; lanes.len() + 1];
        status[0] = 0;
        let values = if lanes.is_empty() { &[[0.0; 4]] } else { lanes };
        Self {
            samples: storage("prescribed PBL values", bytemuck::cast_slice(values)),
            lane_status: storage("prescribed lane status", &status),
            permit: storage("prescribed permit", &[1, 0]),
            run_status: storage("prescribed run status", &[0]),
            lanes: lanes.len(),
        }
    }

    /// Inputs of a turbulence kernel.
    #[must_use]
    pub const fn inputs(&self) -> TurbulenceInputs<'_> {
        TurbulenceInputs {
            samples: &self.samples,
            lane_status: &self.lane_status,
            permit: &self.permit,
            run_status: &self.run_status,
            lanes: self.lanes,
            gate_workgroups: 1,
            fatal_word: 0,
        }
    }
}

/// Grids that the sampler reads in a step.
pub(crate) enum PblSource<'a> {
    /// Derived grids of both analyses of a canonical bracket, and the start time of the step.
    Analyses(PblAnalyses<'a>, TemporalBracket),
    /// Grids that were derived from host surface fields at the start time of the step.
    ///
    /// They stand for both analyses, so nothing is interpolated in time here. FLEXPART 11.2 derives
    /// at the analyses and interpolates afterwards. This known difference ends with the host surface
    /// fields (#117).
    StepTime(&'a PblBuffers),
}

/// The horizontal grid of a driver whose meteorology states none.
///
/// The sampler needs its extent and that it does not wrap in x.
pub(crate) fn host_grid(domain: &GridDomain) -> HorizontalGrid {
    #[allow(clippy::cast_precision_loss)] // Grid extents are small.
    let east_edge_deg = domain.xlon0 + (domain.nx as f64 - 0.5) * domain.dx;
    HorizontalGrid {
        nx: domain.nx,
        ny: domain.ny,
        xlon0_deg: domain.xlon0,
        ylat0_deg: domain.ylat0,
        dx_deg: domain.dx,
        dy_deg: domain.dy,
        longitude_domain: if east_edge_deg > 180.0 {
            LongitudeDomain::ZeroTo360
        } else {
            LongitudeDomain::Minus180To180
        },
    }
}

/// Query lanes, samples and permit of one driver with turbulence, kept for its life.
///
/// Memory: 52 bytes for each particle slot (query lane 32, status 4, samples 16) and a few words.
/// The query batch is the only one of the turbulence. A sampler of the density (#625) reads it, too.
pub(crate) struct TurbulenceSampling {
    batch: ResidentQueryBatchParts,
    kernels: ResidentQueryKernelParts,
    sampler: PblSampler,
    samples: PblSamples,
    gate: QueryPass,
    permit: wgpu::Buffer,
    capacity: u32,
    /// Copy of the fatal word for a path whose steps no device audit checks.
    verdict: wgpu::Buffer,
    is_verdict_open: Cell<bool>,
    /// Set by the first refused verdict and never cleared, like the fatal word.
    is_refused: Cell<bool>,
    context: Arc<()>,
}

impl TurbulenceSampling {
    /// Allocate the lanes of `capacity` particle slots on `grid` and build the pipelines.
    /// # Errors
    /// Rejects an invalid grid, sizes beyond the device limits and every device error.
    pub(crate) fn new(
        ctx: &GpuContext,
        grid: &HorizontalGrid,
        capacity: usize,
    ) -> Result<Self, MeteorologyCompositionError> {
        let capacity =
            u32::try_from(capacity).map_err(|_| invalid("turbulence sampling capacity"))?;
        let samples = PblSamples::new(ctx, capacity)?;
        let buffer = |label, words: u64, usage| {
            ctx.device.create_buffer(&wgpu::BufferDescriptor {
                label: Some(label),
                size: words * WORD_BYTES,
                usage,
                mapped_at_creation: false,
            })
        };
        Ok(Self {
            batch: ResidentQueryBatchParts::of(ResidentQueryBatch::new(ctx, grid, capacity, 0)?),
            kernels: ResidentQueryKernelParts::of(ResidentQueryKernels::new(ctx)?),
            sampler: PblSampler::new(ctx)?,
            samples,
            gate: QueryPass::new(
                ctx,
                "PBL sample gate",
                PBL_SAMPLE_GATE_SHADER,
                &[false, true, false, false],
            ),
            permit: buffer(
                "turbulence permit",
                PERMIT_WORDS,
                wgpu::BufferUsages::STORAGE
                    | wgpu::BufferUsages::COPY_DST
                    | wgpu::BufferUsages::COPY_SRC,
            ),
            capacity,
            verdict: buffer(
                "turbulence verdict",
                1,
                wgpu::BufferUsages::COPY_DST | wgpu::BufferUsages::MAP_READ,
            ),
            is_verdict_open: Cell::new(false),
            is_refused: Cell::new(false),
            context: Arc::clone(&ctx.identity),
        })
    }

    /// Record sampler and gate for the current positions of `particles`.
    ///
    /// It must precede the transport of the step in the same encoder. Nothing is submitted.
    /// # Errors
    /// Resources of another device, capacity or grid, and all errors of the sampler. Nothing may be
    /// submitted then.
    pub(crate) fn encode(
        &self,
        ctx: &GpuContext,
        particles: &ParticleBuffers,
        source: &PblSource<'_>,
        run: &ResidentTransportStatus,
        encoder: &mut wgpu::CommandEncoder,
    ) -> Result<(), MeteorologyCompositionError> {
        if !Arc::ptr_eq(&self.context, &ctx.identity) || !particles.belongs_to(ctx) {
            return Err(invalid("turbulence sampling of another device"));
        }
        if particles.capacity() != self.capacity as usize
            || run.buffer().size() != run_status_bytes(self.capacity)
        {
            return Err(invalid("turbulence sampling of another capacity"));
        }
        let active_count = u32::try_from(particles.particle_count())
            .map_err(|_| invalid("turbulence sampling population"))?;
        let batch = self.batch.batch(ctx, active_count)?;
        let kernels = self.kernels.kernels(ctx)?;
        batch.encode_particles(ctx, particles, &kernels, encoder)?;
        match source {
            PblSource::Analyses(analyses, time) => {
                self.sampler
                    .encode(ctx, *analyses, time, &batch, &self.samples, encoder)?
            }
            PblSource::StepTime(grids) => {
                self.sampler
                    .encode_step_time(ctx, grids, &batch, &self.samples, encoder)?
            }
        };
        encoder.clear_buffer(&self.permit, 0, None);
        let params = uniform(
            ctx,
            &[self.capacity, active_count, fatal_word(self.capacity), 0],
        );
        self.gate.encode(
            ctx,
            &[
                &particles.particle_buffer,
                batch.status_buffer(),
                &self.permit,
                run.buffer(),
                &params,
            ],
            self.gate_lanes(),
            encoder,
        );
        Ok(())
    }

    /// Lanes that the gate dispatches: all slots, also if only some of them are active.
    fn gate_lanes(&self) -> u32 {
        #[cfg(test)]
        if let Some(lanes) = TEST_GATE_LANES.take() {
            return lanes;
        }
        self.capacity
    }

    /// Borrow the actual query lanes for explicit validation readback after an accepted step.
    pub(crate) fn observation_query_buffer(
        &self,
        ctx: &GpuContext,
    ) -> Result<wgpu::Buffer, MeteorologyCompositionError> {
        Ok(self.batch.batch(ctx, 0)?.write_target().lanes.clone())
    }

    /// Inputs of the turbulence kernels after [`Self::encode`] in the same encoder.
    /// # Errors
    /// Rejects the status of a run with another capacity.
    pub(crate) fn inputs<'a>(
        &'a self,
        run: &'a ResidentTransportStatus,
    ) -> Result<TurbulenceInputs<'a>, MeteorologyCompositionError> {
        if run.buffer().size() != run_status_bytes(self.capacity) {
            return Err(invalid("turbulence sampling of another capacity"));
        }
        let [columns, rows] = workgroups_1d(self.capacity, GATE_WORKGROUP);
        Ok(TurbulenceInputs {
            samples: self.samples.values(),
            lane_status: self.batch.status_buffer(),
            permit: &self.permit,
            run_status: run.buffer(),
            lanes: self.capacity as usize,
            gate_workgroups: columns * rows,
            fatal_word: fatal_word(self.capacity),
        })
    }

    /// Record a copy of the fatal word after the last kernel of a step without a device audit.
    ///
    /// Only the legacy path needs it. The resident transport has its own check of the same word.
    pub(crate) fn encode_verdict(
        &self,
        run: &ResidentTransportStatus,
        encoder: &mut wgpu::CommandEncoder,
    ) {
        let offset = u64::from(fatal_word(self.capacity)) * WORD_BYTES;
        encoder.copy_buffer_to_buffer(run.buffer(), offset, &self.verdict, 0, WORD_BYTES);
        self.is_verdict_open.set(true);
    }

    /// Whether a recorded verdict was not read yet.
    pub(crate) fn has_open_verdict(&self) -> bool {
        self.is_verdict_open.get()
    }

    /// Whether the gate or a kernel refused a step up to the last recorded verdict.
    ///
    /// The caller has waited for the step that wrote it, so this adds no wait and no submission.
    /// A refusal is final. Without a verdict the answer is `false`.
    /// # Errors
    /// The four bytes could not be mapped, for example because the step is not complete.
    pub(crate) fn has_refused_step(&self, ctx: &GpuContext) -> Result<bool, GpuBufferError> {
        if !self.is_verdict_open.replace(false) {
            return Ok(self.is_refused.get());
        }
        let (sender, receiver) = mpsc::channel();
        let slice = self.verdict.slice(..);
        slice.map_async(wgpu::MapMode::Read, move |result| {
            let _ = sender.send(result);
        });
        ctx.device
            .poll(wgpu::PollType::Poll)
            .map_err(GpuBufferError::DeviceWait)?;
        receiver
            .try_recv()
            .map_err(|_| GpuBufferError::MapChannelClosed)??;
        let is_refused = slice.get_mapped_range()?.iter().any(|byte| *byte != 0);
        self.verdict.unmap();
        self.is_refused.set(is_refused);
        Ok(is_refused)
    }

    /// Reasons of the lanes, after the shared fatal word.
    #[cfg(test)]
    pub(crate) fn test_lane_status(&self) -> &wgpu::Buffer {
        self.batch.status_buffer()
    }

    /// Finished workgroups of the gate and its refusal.
    #[cfg(test)]
    pub(crate) fn test_permit(&self) -> &wgpu::Buffer {
        &self.permit
    }
}

/// Values that end a step if one particle samples them (#668), with the index of the grid:
/// u\*, w\*, 1/L and mixing height.
#[cfg(test)]
pub(crate) const INVALID_PBL_VALUES: [(usize, f32); 10] = [
    (0, f32::NAN),
    (0, f32::INFINITY),
    (1, f32::NAN),
    (1, f32::INFINITY),
    (2, f32::NAN),
    (2, f32::INFINITY),
    (3, f32::NAN),
    (3, f32::INFINITY),
    (3, 0.0),
    (3, -900.0),
];

// Number of lanes that the next gate dispatches instead of all, for a test of a missing part.
#[cfg(test)]
thread_local! {
    pub(crate) static TEST_GATE_LANES: Cell<Option<u32>> = const { Cell::new(None) };
}

/// The fatal word after the six stage regions of [`ResidentTransportStatus`].
///
/// Corrector, step guard, ledger audit, release and the backward commit check it.
const fn fatal_word(capacity: u32) -> u32 {
    6 * (capacity + 1)
}

fn run_status_bytes(capacity: u32) -> u64 {
    ResidentTransportStatus::words(u64::from(capacity)) * WORD_BYTES
}

#[cfg(test)]
#[path = "turbulence_inputs_tests.rs"]
mod tests;
