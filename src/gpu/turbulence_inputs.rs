//! Boundary-layer values, density pair and start wind of the turbulence step at the particles, and the
//! turbulent velocity of a step above the layer (#113 P6, #625, #757, #643).
//!
//! In each step, before the transport moves a particle, [`TurbulenceSampling::encode`] records
//!
//! 1. the query lanes at the start position of each particle,
//! 2. the sampler of `pbl_sample.rs`, at the start time of the step,
//! 3. with canonical weather, the density sampler of #647 at the same lanes and time,
//! 4. with canonical weather, the wind at the same lanes and time (`start_wind.rs`),
//! 5. the gate, which refuses the step if an active particle has no valid sample. With a start wind
//!    it also turns the turbulent velocity of each particle into that wind, for the transport only, and
//!    gives a particle above the layer the velocities of `above_layer_turbulence.wgsl`.
//!
//! Both samplers mark a lane as valid in the same word, so one of them would hide that the other did
//! not run. Therefore the samples are cleared in each step, and the gate also demands the values that
//! every accepted sample has: a positive mixing height and a positive density. The wind has its own
//! status, which is cleared, too.
//!
//! Position and time are those of the original: `advance_mod.f90:190-198, 520, 529-545` samples
//! before the particle moves and keeps the values for the whole pass. A step is one pass (#630).
//! Only the height that the Hanna profile uses still is the height after the resident transport (#630).
//!
//! The mixing height is the border of a regime and no wall (#642). The gate marks a particle that starts
//! above it, and the kernels leave such a particle alone, as well as one that the wind has carried
//! above it. The rule is in `turbulence_lane_inputs.wgsl`. With canonical weather, [`AboveLayerStep`] has
//! what the step above the layer needs, and [`TurbulenceSampling::above_layer`] the two stages of the
//! transport that know its vertical velocity (#643).
//!
//! The kernels read [`TurbulenceInputs`]. Two owners exist: this sampling, and
//! [`PrescribedPblSamples`] for a test of a kernel alone. Neither exists in a run without
//! turbulence.

use super::advection_resident::{AboveLayerStages, AboveLayerTransport, ResidentTransportStatus};
use super::error_scopes::with_device_errors;
use super::meteorology::{
    resident::{
        uniform, QueryPass, ResidentQueryBatch, ResidentQueryBatchParts, ResidentQueryKernelParts,
        ResidentQueryKernels,
    },
    shared_density_sample::{SharedDensitySampler, SharedDensitySamples},
    shared_wind::start_wind::{StartWindLanes, StartWindSource},
    CanonicalGpuField, MeteorologyCompositionError, MeteorologyTimeSelection,
};
use super::pbl_sample::{PblAnalyses, PblSampler, PblSamples};
use super::{workgroups_1d, GpuBufferError, GpuContext, ParticleBuffers, PblBuffers};
use crate::coords::GridDomain;
use crate::meteorology::{temporal::TemporalBracket, HorizontalGrid, LongitudeDomain};
use crate::particle_identity::LogicalParticlePopulation;
use crate::physics::{LogicalPhiloxLayout, ParticlePhiloxProcess, PhiloxCounter, PhiloxKey};
use std::cell::Cell;
use std::sync::{mpsc, Arc};
use wgpu::util::DeviceExt;

/// Kernel source of the gate, retained for scientific execution hashes.
pub const PBL_SAMPLE_GATE_SHADER: &str = concat!(
    include_str!("../shaders/philox_core.wgsl"),
    include_str!("../shaders/hanna_profiles.wgsl"),
    include_str!("../shaders/langevin_update.wgsl"),
    include_str!("../shaders/above_layer_turbulence.wgsl"),
    include_str!("../shaders/pbl_sample_gate.wgsl"),
);
/// Access of the storage bindings of the gate: `true` is read-only.
const GATE_BINDINGS: [bool; 10] = [
    false, true, false, false, false, true, false, true, true, true,
];
/// Words of the gate parameters, a uniform of each step.
const GATE_PARAMETER_WORDS: usize = 16;
/// Size of these parameters, for the memory plan.
pub(crate) const GATE_UNIFORM_BYTES: u64 = GATE_PARAMETER_WORDS as u64 * WORD_BYTES;
/// Finished workgroups of the gate and its refusal.
const PERMIT_WORDS: u64 = 2;
const WORD_BYTES: u64 = 4;
/// Workgroup size of the gate.
const GATE_WORKGROUP: u32 = 64;
/// #171 reason of a lane whose values may be used.
const LANE_VALID: u32 = 2;
/// Density and gradient of a lane without a density field. Their quotient is exactly zero.
const NO_DENSITY_TERM: [f32; 2] = [1.0, 0.0];

const fn invalid(reason: &'static str) -> MeteorologyCompositionError {
    MeteorologyCompositionError::Incompatible(reason)
}

/// What a turbulence kernel reads about its lanes, borrowed from the owner of the samples.
///
/// The bindings 1 to 6 of `turbulence_lane_inputs.wgsl`.
#[derive(Clone, Copy)]
pub struct TurbulenceInputs<'a> {
    samples: &'a wgpu::Buffer,
    density: &'a wgpu::Buffer,
    has_lane_density: bool,
    lane_status: &'a wgpu::Buffer,
    permit: &'a wgpu::Buffer,
    run_status: &'a wgpu::Buffer,
    lanes: usize,
    gate_workgroups: u32,
    fatal_word: u32,
    pairs: &'a wgpu::Buffer,
    pair_stride: u32,
}

impl<'a> TurbulenceInputs<'a> {
    /// Buffers in the order of the bindings 1 to 6.
    #[must_use]
    pub const fn bindings(&self) -> [&'a wgpu::Buffer; 6] {
        [
            self.samples,
            self.lane_status,
            self.permit,
            self.run_status,
            self.density,
            self.pairs,
        ]
    }

    /// Whether the lanes have their own density pair.
    pub(crate) const fn has_lane_density(&self) -> bool {
        self.has_lane_density
    }

    /// Whether `rho_grad_over_rho` of a step may be used with these lanes.
    ///
    /// The kernels add it to the quotient of the lane. So a value beside lanes with their own density
    /// pair would count the density term twice.
    #[must_use]
    pub fn admits_prescribed_quotient(&self, rho_grad_over_rho: f32) -> bool {
        !self.has_lane_density || rho_grad_over_rho == 0.0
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

    /// Words between two components of the kept velocities, or 0 if the particles hold them.
    #[must_use]
    pub const fn pair_stride(&self) -> u32 {
        self.pair_stride
    }
}

/// Declared values of each lane for a test or benchmark of a turbulence kernel alone.
///
/// Every lane is valid and the permit is complete, so no sampler and no gate runs. This is no input
/// of a simulation: the drivers accept [`TurbulenceSampling`] only.
pub struct PrescribedPblSamples {
    samples: wgpu::Buffer,
    density: wgpu::Buffer,
    has_lane_density: bool,
    lane_status: wgpu::Buffer,
    permit: wgpu::Buffer,
    run_status: wgpu::Buffer,
    lanes: usize,
    /// One unused word, unless a test keeps the velocities of the lanes here.
    pairs: wgpu::Buffer,
    pair_stride: u32,
}

impl PrescribedPblSamples {
    /// Upload u\* \[m/s\], w\* \[m/s\], 1/L \[1/m\] and the mixing height \[m\] of each lane.
    ///
    /// The lanes have no density pair. The density term is `LangevinStep::rho_grad_over_rho` alone.
    #[must_use]
    pub fn new(ctx: &GpuContext, lanes: &[[f32; 4]]) -> Self {
        Self::upload(ctx, lanes, &vec![NO_DENSITY_TERM; lanes.len()], false)
    }

    /// The same with the density \[kg/m3\] and its vertical gradient \[kg/m4\] of each lane.
    ///
    /// # Panics
    /// Both slices must have the same length.
    #[must_use]
    pub fn with_density(ctx: &GpuContext, lanes: &[[f32; 4]], density: &[[f32; 2]]) -> Self {
        assert_eq!(lanes.len(), density.len(), "one density pair for each lane");
        Self::upload(ctx, lanes, density, true)
    }

    fn upload(
        ctx: &GpuContext,
        lanes: &[[f32; 4]],
        density: &[[f32; 2]],
        has_lane_density: bool,
    ) -> Self {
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
        let pairs = if density.is_empty() {
            &[NO_DENSITY_TERM]
        } else {
            density
        };
        Self {
            samples: storage("prescribed PBL values", bytemuck::cast_slice(values)),
            density: storage("prescribed density pairs", bytemuck::cast_slice(pairs)),
            has_lane_density,
            lane_status: storage("prescribed lane status", &status),
            permit: storage("prescribed permit", &[1, 0]),
            run_status: storage("prescribed run status", &[0]),
            lanes: lanes.len(),
            pairs: storage("prescribed velocity pairs", &[0]),
            pair_stride: 0,
        }
    }

    /// Keep the velocities (along, across) \[m/s\] and w/sigw in the lanes, as the gate of a run does.
    #[cfg(test)]
    pub(crate) fn with_kept_velocities(self, ctx: &GpuContext, pairs: &[[f32; 3]]) -> Self {
        assert_eq!(pairs.len(), self.lanes, "the velocities of each lane");
        let words: Vec<f32> = [0, 1, 2]
            .into_iter()
            .flat_map(|k| pairs.iter().map(move |pair| pair[k]))
            .collect();
        Self {
            pairs: ctx
                .device
                .create_buffer_init(&wgpu::util::BufferInitDescriptor {
                    label: Some("prescribed velocity pairs"),
                    contents: bytemuck::cast_slice(&words),
                    usage: wgpu::BufferUsages::STORAGE,
                }),
            pair_stride: u32::try_from(pairs.len()).expect("lanes of a test"),
            ..self
        }
    }

    /// Inputs of a turbulence kernel.
    #[must_use]
    pub const fn inputs(&self) -> TurbulenceInputs<'_> {
        TurbulenceInputs {
            samples: &self.samples,
            density: &self.density,
            has_lane_density: self.has_lane_density,
            lane_status: &self.lane_status,
            permit: &self.permit,
            run_status: &self.run_status,
            lanes: self.lanes,
            gate_workgroups: 1,
            fatal_word: 0,
            pairs: &self.pairs,
            pair_stride: self.pair_stride,
        }
    }
}

/// Fields of the density sampler in a step: `CanonicalMeteorologyResources::density_fields` and the
/// start time of the step.
#[derive(Clone, Copy)]
pub(crate) struct DensitySource<'a> {
    pub(crate) fields: &'a [CanonicalGpuField<'a>; 2],
    pub(crate) time: MeteorologyTimeSelection,
}

/// What a particle above the boundary layer needs in a step (#643).
#[derive(Clone, Copy)]
pub(crate) struct AboveLayerStep<'a> {
    /// Height and column status of the tropopause at the analysis at or before the start of the step in
    /// the direction of time. Without it the gate refuses the first particle above the layer.
    pub(crate) tropopause: Option<[&'a wgpu::Buffer; 2]>,
    /// Length of the step, positive in both directions of time \[s\].
    pub(crate) dt_seconds: f32,
    /// Random identity of the run: key and counter before its first step.
    pub(crate) philox_key: PhiloxKey,
    pub(crate) philox_counter: PhiloxCounter,
    /// Number of this step in the run.
    pub(crate) step: u32,
}

/// Fields of a step with canonical weather. A run has the same ones in every step.
#[derive(Clone, Copy, Default)]
pub(crate) struct LaneFields<'a> {
    pub(crate) density: Option<DensitySource<'a>>,
    pub(crate) wind: Option<StartWindSource<'a>>,
    /// Present exactly with the wind.
    pub(crate) above_layer: Option<AboveLayerStep<'a>>,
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
/// Memory: 60 bytes for each particle slot (query lane 32, status 4, PBL samples 16, density pair 8),
/// 24 more with canonical weather (start wind 12, its status 12) and a few words. All samplers read the
/// one query batch.
pub(crate) struct TurbulenceSampling {
    batch: ResidentQueryBatchParts,
    kernels: ResidentQueryKernelParts,
    sampler: PblSampler,
    samples: PblSamples,
    density: DensityLanes,
    wind: StartWindLanes,
    gate: QueryPass,
    /// Transport stages of a run with canonical wind. The legacy transport knows no particle above h.
    above_layer: Option<AboveLayerStages>,
    /// Stand-in for the tropopause of a run without one. The gate does not read it.
    no_tropopause: wgpu::Buffer,
    grid_size: [u32; 2],
    permit: wgpu::Buffer,
    capacity: u32,
    /// Copy of the fatal word for a path whose steps no device audit checks.
    verdict: wgpu::Buffer,
    is_verdict_open: Cell<bool>,
    /// Set by the first refused verdict and never cleared, like the fatal word.
    is_refused: Cell<bool>,
    context: Arc<()>,
}

/// Density pairs of the lanes. Their origin is fixed for the life of the driver.
struct DensityLanes {
    values: SharedDensitySamples,
    /// Absent without canonical weather. The lanes then keep [`NO_DENSITY_TERM`], and only the host
    /// value of the step gives a density term.
    sampler: Option<SharedDensitySampler>,
}

impl DensityLanes {
    fn new(
        ctx: &GpuContext,
        capacity: u32,
        is_sampled: bool,
    ) -> Result<Self, MeteorologyCompositionError> {
        let values = SharedDensitySamples::new(ctx, capacity)?;
        let sampler = is_sampled
            .then(|| SharedDensitySampler::new(ctx))
            .transpose()?;
        if !is_sampled {
            let pairs = vec![NO_DENSITY_TERM; capacity as usize];
            ctx.queue
                .write_buffer(values.values(), 0, bytemuck::cast_slice(&pairs));
        }
        Ok(Self { values, sampler })
    }

    /// Sample the pairs of a step, or keep the constant lanes if the run has no density field.
    fn encode(
        &self,
        ctx: &GpuContext,
        source: Option<&DensitySource<'_>>,
        batch: &ResidentQueryBatch<'_>,
        encoder: &mut wgpu::CommandEncoder,
    ) -> Result<(), MeteorologyCompositionError> {
        match (&self.sampler, source) {
            (None, None) => Ok(()),
            (Some(sampler), Some(source)) => {
                // Without its dispatch the sampler leaves zeros here, which the gate refuses.
                encoder.clear_buffer(self.values.values(), 0, None);
                #[cfg(test)]
                if TEST_SKIPPED_SAMPLER.get() == Some(SkippedSampler::Density) {
                    return Ok(());
                }
                sampler.encode(
                    ctx,
                    source.fields,
                    source.time,
                    batch,
                    &self.values,
                    encoder,
                )?;
                Ok(())
            }
            _ => Err(invalid(
                "a run cannot change between sampled and prescribed density",
            )),
        }
    }
}

impl TurbulenceSampling {
    /// Allocate the lanes of `capacity` particle slots on `grid` and build the pipelines.
    ///
    /// `has_density` decides for the life of the run whether each step samples the density pair,
    /// `has_wind` whether it samples the start wind.
    /// # Errors
    /// Rejects an invalid grid, sizes beyond device limits and scoped device errors during construction.
    pub(crate) fn new(
        ctx: &GpuContext,
        grid: &HorizontalGrid,
        capacity: usize,
        [has_density, has_wind]: [bool; 2],
    ) -> Result<Self, MeteorologyCompositionError> {
        with_device_errors(&ctx.device, || {
            let capacity =
                u32::try_from(capacity).map_err(|_| invalid("turbulence sampling capacity"))?;
            let extent =
                |n: usize| u32::try_from(n).map_err(|_| invalid("turbulence sampling grid"));
            let limits = ctx.device.limits();
            if (limits.max_storage_buffers_per_shader_stage as usize) < GATE_BINDINGS.len() {
                return Err(MeteorologyCompositionError::Unsupported(
                    "turbulence on an adapter without 10 storage buffers per shader stage",
                ));
            }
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
                batch: ResidentQueryBatchParts::of(ResidentQueryBatch::new(
                    ctx, grid, capacity, 0,
                )?),
                kernels: ResidentQueryKernelParts::of(ResidentQueryKernels::new(ctx)?),
                sampler: PblSampler::new(ctx)?,
                samples,
                density: DensityLanes::new(ctx, capacity, has_density)?,
                wind: StartWindLanes::new(ctx, capacity, has_wind)?,
                gate: QueryPass::new(ctx, "PBL sample gate", &gate_source(), &GATE_BINDINGS),
                above_layer: has_wind.then(|| AboveLayerStages::new(ctx)).transpose()?,
                no_tropopause: buffer(
                    "turbulence without a tropopause",
                    1,
                    wgpu::BufferUsages::STORAGE,
                ),
                grid_size: [extent(grid.nx)?, extent(grid.ny)?],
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
        })
        .map_err(MeteorologyCompositionError::ResidentDevice)?
    }

    /// Record samplers and gate for the current positions of `particles`.
    ///
    /// It must precede the transport of the step in the same encoder. Nothing is submitted.
    /// # Errors
    /// Resources of another device, capacity or grid, a density or wind source that the run did not have
    /// from its start, and device errors during encoding. Discard the encoder on error.
    pub(crate) fn encode(
        &self,
        ctx: &GpuContext,
        particles: &ParticleBuffers,
        source: &PblSource<'_>,
        fields: LaneFields<'_>,
        run: &ResidentTransportStatus,
        encoder: &mut wgpu::CommandEncoder,
    ) -> Result<(), MeteorologyCompositionError> {
        with_device_errors(&ctx.device, || {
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
            encoder.clear_buffer(self.samples.values(), 0, None);
            if !is_pbl_sampler_skipped() {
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
            }
            self.density
                .encode(ctx, fields.density.as_ref(), &batch, encoder)?;
            self.wind.encode(
                ctx,
                fields.wind.as_ref(),
                batch.write_target().lanes,
                active_count,
                encoder,
            )?;
            encoder.clear_buffer(&self.permit, 0, None);
            let params =
                self.gate_parameters(particles, active_count, fields.above_layer.as_ref())?;
            let params = uniform(ctx, &params);
            let [tropopause, columns] = fields
                .above_layer
                .and_then(|step| step.tropopause)
                .unwrap_or([&self.no_tropopause; 2]);
            self.gate.encode(
                ctx,
                &[
                    &particles.particle_buffer,
                    batch.status_buffer(),
                    &self.permit,
                    run.buffer(),
                    self.samples.values(),
                    self.density.values.values(),
                    self.wind.winds(),
                    self.wind.status(),
                    tropopause,
                    columns,
                    &params,
                ],
                self.gate_lanes(),
                encoder,
            );
            Ok(())
        })
        .map_err(MeteorologyCompositionError::ResidentDevice)?
    }

    /// `Params` of `pbl_sample_gate.wgsl`.
    fn gate_parameters(
        &self,
        particles: &ParticleBuffers,
        active_count: u32,
        above_layer: Option<&AboveLayerStep<'_>>,
    ) -> Result<[u32; GATE_PARAMETER_WORDS], MeteorologyCompositionError> {
        if above_layer.is_some() != self.wind.is_sampled() {
            return Err(invalid(
                "the step above the boundary layer belongs to canonical winds",
            ));
        }
        let [nx, ny] = self.grid_size;
        let mut words = [0; GATE_PARAMETER_WORDS];
        words[..6].copy_from_slice(&[
            self.capacity,
            active_count,
            fatal_word(self.capacity),
            0,
            nx,
            ny,
        ]);
        let Some(step) = above_layer else {
            return Ok(words);
        };
        words[3] = self.workgroups();
        if !step.dt_seconds.is_finite() || step.dt_seconds <= 0.0 {
            return Err(invalid("length of the step above the boundary layer"));
        }
        if let Some(buffers) = step.tropopause {
            let bytes = u64::from(nx) * u64::from(ny) * WORD_BYTES;
            if buffers.iter().any(|buffer| buffer.size() != bytes) {
                return Err(invalid("tropopause of another grid"));
            }
            words[6] = 1;
        }
        // Diagnostic buffers address their slots, as the kernels of the layer do.
        let identities = particles.logical_population();
        let population = match identities {
            Some(population) => population,
            None => LogicalParticlePopulation::new(u64::from(self.capacity))
                .map_err(|_| invalid("particle slots beyond the random numbers"))?,
        };
        let process = ParticlePhiloxProcess::AboveLayerTurbulence;
        let layout = LogicalPhiloxLayout::new(population, process)
            .map_err(|_| invalid("random numbers above the boundary layer"))?;
        words[7] = identities.map_or(0, LogicalParticlePopulation::count);
        words[8..10].copy_from_slice(&step.philox_key);
        words[10] = step.dt_seconds.to_bits();
        words[12..].copy_from_slice(&layout.step_counter(step.philox_counter, step.step));
        Ok(words)
    }

    /// Stages and samples for the canonical transport of this step, after [`Self::encode`] in the same
    /// encoder. Absent in a run with host winds.
    pub(crate) fn above_layer(&self) -> Option<AboveLayerTransport<'_>> {
        self.above_layer.as_ref().map(|stages| AboveLayerTransport {
            stages,
            pbl_samples: self.samples.values(),
        })
    }

    /// Workgroups of a complete gate or wind sample. Both have one invocation for each slot and the
    /// same workgroup size.
    fn workgroups(&self) -> u32 {
        let [columns, rows] = workgroups_1d(self.capacity, GATE_WORKGROUP);
        columns * rows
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
        Ok(TurbulenceInputs {
            samples: self.samples.values(),
            density: self.density.values.values(),
            has_lane_density: self.density.sampler.is_some(),
            lane_status: self.batch.status_buffer(),
            permit: &self.permit,
            run_status: run.buffer(),
            lanes: self.capacity as usize,
            gate_workgroups: self.workgroups(),
            fatal_word: fatal_word(self.capacity),
            pairs: self.wind.winds(),
            pair_stride: if self.wind.is_sampled() {
                self.capacity
            } else {
                0
            },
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

    /// Density pair of each lane.
    #[cfg(test)]
    pub(crate) fn test_density_pairs(&self) -> &wgpu::Buffer {
        self.density.values.values()
    }

    /// Start wind of each lane.
    #[cfg(test)]
    pub(crate) const fn test_wind(&self) -> &StartWindLanes {
        &self.wind
    }

    /// u\*, w\*, 1/L and mixing height of each lane, as the gate left them.
    #[cfg(test)]
    pub(crate) const fn test_pbl_values(&self) -> &wgpu::Buffer {
        self.samples.values()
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

// Text of the gate that the next sampling replaces, for a run with a wrong rule: (old, new).
#[cfg(test)]
thread_local! {
    pub(crate) static TEST_GATE_RULE: Cell<Option<(&'static str, &'static str)>> =
        const { Cell::new(None) };
}

/// Random numbers that a run takes instead of its own ones, in the order of the table of the original:
/// a step in the layer uses the entries 0 and 1 for the horizontal velocities and 3 to 6 for its four
/// substeps, a step above the layer starts at entry 0.
#[cfg(test)]
pub(crate) type StepNumbers = [f32; 7];

// Rows for (number of the step in the run) * (particles) + (slot), counted again from the first row at
// the end. The gate and the kernels that are built next read them, for a run with counter zero. A run
// builds several kernels, so the test clears it.
#[cfg(test)]
thread_local! {
    pub(crate) static TEST_STEP_NUMBERS: std::cell::RefCell<Option<Vec<StepNumbers>>> =
        const { std::cell::RefCell::new(None) };
}

/// Put [`TEST_STEP_NUMBERS`] into a shader: `row` is the index of the row there. Each text of `uses` is
/// replaced by the second one, in which `N[k]` is entry `k` of the row.
#[cfg(test)]
fn with_prescribed_numbers(source: String, row: &str, uses: &[(&str, &str)]) -> String {
    TEST_STEP_NUMBERS.with_borrow(|numbers| {
        let Some(numbers) = numbers else {
            return source;
        };
        let mut source = source;
        let row = format!("TEST_NUMBERS[({row}) % {}u][", numbers.len());
        for (from, to) in uses {
            assert_eq!(source.matches(from).count(), 1, "{from}");
            source = source.replace(from, &to.replace("N[", &row));
        }
        let rows: Vec<_> = numbers
            .iter()
            .map(|row| {
                let row = row.map(|number| format!("{number:?}"));
                format!("array<f32, 7>({})", row.join(", "))
            })
            .collect();
        let (count, rows) = (rows.len(), rows.join(", "));
        source
            + &format!(
                "\nvar<private> TEST_NUMBERS: array<array<f32, 7>, {count}> = array({rows});"
            )
    })
}

/// [`with_prescribed_numbers`] for a kernel of the layer with four substeps, which takes two blocks of
/// random numbers for each particle.
#[cfg(test)]
pub(super) fn with_prescribed_layer_numbers(source: String) -> String {
    let uses = [
        ("eta_uv.x", "N[0]"),
        ("eta_uv.y", "N[1]"),
        (
            "eta_w01.x, eta_w01.y, eta_w23.x, eta_w23.y",
            "N[3], N[4], N[5], N[6]",
        ),
    ];
    with_prescribed_numbers(source, "params.counter0 / 2u + particle_id", &uses)
}

#[cfg(not(test))]
fn gate_source() -> std::borrow::Cow<'static, str> {
    PBL_SAMPLE_GATE_SHADER.into()
}

#[cfg(test)]
fn gate_source() -> std::borrow::Cow<'static, str> {
    let mut source = PBL_SAMPLE_GATE_SHADER.to_owned();
    if let Some((from, to)) = TEST_GATE_RULE.take() {
        assert_eq!(source.matches(from).count(), 1, "{from}");
        source = source.replace(from, to);
    }
    let draw = "above_layer_numbers(counter_add(params.counter, stream_index), params.key)";
    with_prescribed_numbers(
        source,
        "params.counter.x + lane",
        &[(draw, "vec3<f32>(N[0], N[1], N[2])")],
    )
    .into()
}

// Text of `turbulence_lane_inputs.wgsl` that the next kernels replace, for a run with a wrong rule at
// the mixing height: (old, new). A driver may build several kernels, so the test clears it.
#[cfg(test)]
thread_local! {
    pub(crate) static TEST_LANE_RULE: Cell<Option<(&'static str, &'static str)>> =
        const { Cell::new(None) };
}

/// Source of a kernel that reads [`TurbulenceInputs`].
pub(super) fn lane_kernel_source(template: &'static str) -> std::borrow::Cow<'static, str> {
    #[cfg(test)]
    if let Some((from, to)) = TEST_LANE_RULE.get() {
        assert_eq!(template.matches(from).count(), 1, "{from}");
        return template.replace(from, to).into();
    }
    template.into()
}

/// A sampler whose dispatch a test leaves out.
#[cfg(test)]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum SkippedSampler {
    Pbl,
    Density,
}

#[cfg(test)]
thread_local! {
    pub(crate) static TEST_SKIPPED_SAMPLER: Cell<Option<SkippedSampler>> = const { Cell::new(None) };
}

/// Whether a test leaves out the dispatch of the PBL sampler. Never in a production build.
fn is_pbl_sampler_skipped() -> bool {
    #[cfg(test)]
    if TEST_SKIPPED_SAMPLER.get() == Some(SkippedSampler::Pbl) {
        return true;
    }
    false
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

#[cfg(test)]
#[path = "above_layer_gate_tests.rs"]
mod above_layer_gate_tests;

#[cfg(test)]
#[path = "density_drift_tests.rs"]
mod density_drift_tests;
