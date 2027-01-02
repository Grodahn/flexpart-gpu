//! DIAGNOSTIC (#630): the forward run with a fixed local step of FLEXPART 11.2 in each interval.
//!
//! Only tests and the Cargo feature `timestep-diagnostic-630` have this file. A run uses it after an
//! explicit [`ForwardTimeLoopDriver::use_local_steps`] and for its whole length. It gives no output of
//! the production kind: the caller takes a [`LocalStepInterval`] after each interval, otherwise the next
//! one is refused. Rules: `docs/research/timestep-local-steps-630.md`. Removal: #685.

use super::ForwardTimeLoopDriver;
use crate::gpu::advection_resident::{AboveLayerTransport, ResidentTransportStatus};
use crate::gpu::meteorology::{
    pbl_surface::CanonicalPblSurface,
    resident::{
        ResidentQueryBatch, ResidentQueryBatchParts, ResidentQueryKernelParts,
        ResidentQueryKernels, ResidentStatus,
    },
    shared_wind::start_wind::StartWindSource,
    MeteorologyCompositionError, MeteorologyTimeSelection, SharedHeightTransportBoundary,
};
use crate::gpu::pbl_sample::{PblSampler, PblSamples};
use crate::gpu::timestep_local_steps::{
    LocalStage, LocalStepArm, LocalStepBuffers, LocalStepRandom, LocalStepRecord, LocalStepRoute,
    LocalStepTransport, LOCAL_STEP_INTERVAL_S,
};
use crate::gpu::turbulence_inputs::TurbulenceSampling;
use crate::gpu::{download_buffer_typed, GpuContext, ParticleBuffers};
use crate::meteorology::HorizontalGrid;
use crate::simulation::timeloop::config::{ForwardTimeLoopMode, ForwardXDisplacementScaling};
use crate::simulation::timeloop::error::TimeLoopError;
use crate::simulation::timeloop::meteorology::{
    CanonicalMeteorologyResources, CanonicalMeteorologyStepTimes,
};
use crate::simulation::timeloop::turbulence::{
    encode_turbulence_sampling, TurbulenceMeteorology, TurbulenceStep,
};

const fn unsupported(reason: &'static str) -> MeteorologyCompositionError {
    MeteorologyCompositionError::Unsupported(reason)
}

/// State of the diagnostic route in a run.
pub(super) struct LocalSteps {
    route: LocalStepRoute,
    /// Transport boundary of the last interval. The passes borrow it while they are recorded.
    boundary: Option<SharedHeightTransportBoundary>,
    /// Interval whose result nobody has taken.
    pending: Option<u32>,
    /// Built for the first result.
    mixing_heights: Option<EndSampler>,
}

/// One particle slot after an interval.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct LocalStepLane {
    /// Word of the logical identity: the index in the release population plus one.
    pub logical_id: u32,
    /// Whether the particle is still in the run. One that left the grid has no mixing height.
    pub is_active: bool,
    /// Height at the end of the interval \[m above ground\].
    pub height_m: f32,
    /// Mass of the first species \[kg\].
    pub mass_kg: f32,
    /// Mixing height at the place of the particle and at the end of the interval \[m above ground\].
    pub mixing_height_m: f32,
    /// Accounted time of the interval \[s\]: the complete one, or zero if the particle left the run before.
    pub elapsed_s: u32,
    /// Part of it in the one step above the layer \[s\].
    pub above_layer_s: u32,
    /// Local steps with turbulence of the layer.
    pub local_steps: u32,
    /// Vertical substeps in all of them.
    pub substeps: u32,
    /// Whether the interval ended with the Petterssen correction.
    pub is_corrected: bool,
}

/// Accepted result of one interval.
#[derive(Clone, Debug, PartialEq)]
pub struct LocalStepInterval {
    /// Number of the interval in the run, from zero.
    pub interval: u32,
    /// Every released particle, in the order of the slots.
    pub lanes: Vec<LocalStepLane>,
}

/// Production sampler of the boundary layer at the places that an interval has reached.
struct EndSampler {
    batch: ResidentQueryBatchParts,
    kernels: ResidentQueryKernelParts,
    sampler: PblSampler,
    samples: PblSamples,
}

impl EndSampler {
    fn new(
        ctx: &GpuContext,
        grid: &HorizontalGrid,
        capacity: usize,
    ) -> Result<Self, MeteorologyCompositionError> {
        let capacity =
            u32::try_from(capacity).map_err(|_| unsupported("slots of the diagnostic run"))?;
        Ok(Self {
            batch: ResidentQueryBatchParts::of(ResidentQueryBatch::new(ctx, grid, capacity, 0)?),
            kernels: ResidentQueryKernelParts::of(ResidentQueryKernels::new(ctx)?),
            sampler: PblSampler::new(ctx)?,
            samples: PblSamples::new(ctx, capacity)?,
        })
    }

    /// Mixing height \[m\] of each active slot, zero for the others.
    async fn sample(
        &self,
        ctx: &GpuContext,
        particles: &ParticleBuffers,
        met: &CanonicalMeteorologyResources<'_>,
        time: MeteorologyTimeSelection,
    ) -> Result<Vec<f32>, TimeLoopError> {
        let surface = met
            .pbl_surface()
            .ok_or(MeteorologyCompositionError::Missing(
                "PBL grids for the mixing height of the diagnostic local steps",
            ))?;
        let active = u32::try_from(particles.particle_count())
            .map_err(|_| unsupported("particles of the diagnostic run"))?;
        let batch = self.batch.batch(ctx, active)?;
        let mut encoder = ctx
            .device
            .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
        batch.encode_particles(ctx, particles, &self.kernels.kernels(ctx)?, &mut encoder)?;
        encoder.clear_buffer(self.samples.values(), 0, None);
        self.sampler.encode(
            ctx,
            CanonicalPblSurface::analyses(Some(surface))?,
            &surface.step_time(time)?,
            &batch,
            &self.samples,
            &mut encoder,
        )?;
        ctx.submit(encoder.finish())?;
        let count = particles.capacity();
        let status = batch.status_buffer();
        let words =
            download_buffer_typed::<u32>(ctx, status, count + 1, "end mixing height status")
                .await?;
        ResidentStatus {
            fatal: words[0] != 0,
            lanes: words[1..].to_vec(),
        }
        .require_success()?;
        let samples = self.samples.values();
        let values =
            download_buffer_typed::<[f32; 4]>(ctx, samples, count, "end mixing heights").await?;
        Ok(values.iter().map(|value| value[3]).collect())
    }
}

/// Meteorology and identity of an interval with local steps.
pub(super) struct LocalStepInputs<'a> {
    pub(super) particles: &'a ParticleBuffers,
    pub(super) run: &'a ResidentTransportStatus,
    pub(super) met: TurbulenceMeteorology<'a>,
    /// The step that production would make. Its length has to be the interval.
    pub(super) step: TurbulenceStep,
}

impl LocalSteps {
    /// Refuse an interval behind one whose result nobody took.
    pub(super) fn require_taken(&self) -> Result<(), TimeLoopError> {
        match self.pending {
            Some(_) => Err(unsupported(
                "an interval behind a diagnostic one whose result nobody took",
            )
            .into()),
            None => Ok(()),
        }
    }

    /// Record all local steps of an interval, in the place of the sampling of production.
    ///
    /// Time and horizontal place of every sample are those of the interval start, because nothing moves
    /// a particle horizontally here. Only the height changes from one local step to the next.
    pub(super) fn encode(
        &mut self,
        ctx: &GpuContext,
        sampling: &mut Option<TurbulenceSampling>,
        inputs: &LocalStepInputs<'_>,
        encoder: &mut wgpu::CommandEncoder,
    ) -> Result<(), TimeLoopError> {
        let LocalStepInputs {
            particles,
            run,
            met,
            step,
        } = inputs;
        let missing = MeteorologyCompositionError::Missing;
        let canonical = met
            .canonical
            .ok_or(missing("canonical weather of the diagnostic local steps"))?;
        let CanonicalMeteorologyStepTimes { current: time, .. } = met
            .times
            .ok_or(missing("time of the diagnostic local steps"))?;
        #[allow(clippy::cast_precision_loss, clippy::float_cmp)] // Both are small whole numbers.
        if step.dt_seconds != LOCAL_STEP_INTERVAL_S as f32 || step.is_backward {
            return Err(
                unsupported("diagnostic local steps outside a forward step of 300 s").into(),
            );
        }
        let interval = u32::try_from(step.index).map_err(|_| TimeLoopError::MassLedgerRange)?;
        let boundary = self.boundary.insert(SharedHeightTransportBoundary::new(
            ctx,
            canonical.fields(),
            canonical.bracket().horizontal_grid(),
        )?);
        let buffers = LocalStepBuffers {
            particles,
            run,
            boundary,
            interval,
        };
        let wind = StartWindSource {
            fields: canonical.fields(),
            qualification: canonical.wind_qualification()?,
            time,
        };
        let random = LocalStepRandom {
            key: step.philox_key,
            initial_counter: step.initial_philox_counter,
        };
        let active = u32::try_from(particles.particle_count())
            .map_err(|_| unsupported("particles of the diagnostic run"))?;
        let arm = self.route.arm();
        let route = &self.route;
        route.encode_pass(ctx, LocalStage::Begin, 0, buffers, None, None, encoder)?;
        for local_step in 0..arm.local_steps() {
            // A particle above the layer makes one step for all of this time.
            #[allow(clippy::cast_precision_loss)] // At most 300.
            let rest_s = (LOCAL_STEP_INTERVAL_S - local_step * arm.local_step_s) as f32;
            encode_turbulence_sampling(
                ctx,
                sampling,
                particles,
                met,
                TurbulenceStep {
                    dt_seconds: rest_s,
                    ..*step
                },
                run,
                encoder,
            )?;
            let sampling = sampling.as_ref().expect("allocated by the sampling");
            let inputs = sampling.inputs(run)?;
            let queries = sampling.observation_query_buffer(ctx)?;
            route.encode_wind(ctx, &wind, &queries, active, encoder)?;
            let [samples, ..] = inputs.bindings();
            let samples = Some(samples);
            let admit = LocalStage::Admit;
            route.encode_pass(ctx, admit, local_step, buffers, samples, None, encoder)?;
            route.encode_turbulence(ctx, local_step, buffers, &inputs, random, encoder)?;
            let advance = LocalStage::Advance;
            route.encode_pass(ctx, advance, local_step, buffers, samples, None, encoder)?;
        }
        let (finish, end) = (LocalStage::Finish, arm.local_steps());
        route.encode_pass(ctx, finish, end, buffers, None, None, encoder)?;
        Ok(())
    }

    /// The transport of production with the passes of this interval between its stages.
    pub(super) fn transport<'a>(
        &'a self,
        above_layer: Option<AboveLayerTransport<'a>>,
        particles: &'a ParticleBuffers,
        run: &'a ResidentTransportStatus,
        interval: usize,
    ) -> Result<Option<AboveLayerTransport<'a>>, TimeLoopError> {
        let missing = MeteorologyCompositionError::Missing;
        let buffers = self.buffers(particles, run, interval)?;
        let above_layer = above_layer.ok_or(missing("turbulence above the layer"))?;
        Ok(Some(AboveLayerTransport {
            local_steps: Some(LocalStepTransport {
                route: &self.route,
                buffers,
            }),
            ..above_layer
        }))
    }

    /// Record the last pass, in the place of the turbulence of production.
    pub(super) fn encode_close(
        &mut self,
        ctx: &GpuContext,
        particles: &ParticleBuffers,
        run: &ResidentTransportStatus,
        interval: usize,
        encoder: &mut wgpu::CommandEncoder,
    ) -> Result<(), TimeLoopError> {
        let buffers = self.buffers(particles, run, interval)?;
        let (close, end) = (LocalStage::Close, self.route.arm().local_steps());
        self.route
            .encode_pass(ctx, close, end, buffers, None, None, encoder)?;
        self.pending = Some(buffers.interval);
        Ok(())
    }

    fn buffers<'a>(
        &'a self,
        particles: &'a ParticleBuffers,
        run: &'a ResidentTransportStatus,
        interval: usize,
    ) -> Result<LocalStepBuffers<'a>, TimeLoopError> {
        Ok(LocalStepBuffers {
            particles,
            run,
            boundary: self
                .boundary
                .as_ref()
                .ok_or(MeteorologyCompositionError::Missing(
                    "the diagnostic local steps of this interval",
                ))?,
            interval: u32::try_from(interval).map_err(|_| TimeLoopError::MassLedgerRange)?,
        })
    }
}

impl ForwardTimeLoopDriver {
    /// Let this run follow one registered arm of #630 from its first step to its end.
    ///
    /// # Errors
    /// Rejects a run that has started, and everything that the route does not cover: deterministic
    /// runs, the separated validation kernels, compaction, spatial sorting, another interval than 300 s, a
    /// fixed X scale, operators of deposition and buffers without logical identities.
    pub fn use_local_steps(&mut self, arm: LocalStepArm) -> Result<(), TimeLoopError> {
        let refused = [
            (
                self.step_index != 0 || self.latest_submitted_ledger_step.is_some(),
                "diagnostic local steps in a run that has started",
            ),
            (
                self.mode != ForwardTimeLoopMode::Standard,
                "diagnostic local steps without turbulence",
            ),
            (
                self.validation_mode,
                "diagnostic local steps with the separated validation kernels",
            ),
            (
                self.use_compaction || self.config.spatial_sort.is_some(),
                "diagnostic local steps with compaction or spatial sorting",
            ),
            (
                self.config.timestep_seconds != i64::from(LOCAL_STEP_INTERVAL_S),
                "diagnostic local steps in another interval than 300 s",
            ),
            (
                self.config.x_displacement_scaling
                    != ForwardXDisplacementScaling::StageLocalLatitude,
                "diagnostic local steps with a fixed X scale",
            ),
            (
                self.dry_deposition.is_some() || self.wet_deposition.is_some(),
                "diagnostic local steps with deposition",
            ),
            (
                self.particle_buffers.logical_population().is_none(),
                "diagnostic local steps without logical identities",
            ),
        ];
        if let Some((_, reason)) = refused.iter().find(|(is_refused, _)| *is_refused) {
            return Err(unsupported(reason).into());
        }
        self.local_steps = Some(LocalSteps {
            route: LocalStepRoute::new(&self.gpu_context, self.particle_buffers.capacity(), arm)?,
            boundary: None,
            pending: None,
            mixing_heights: None,
        });
        Ok(())
    }

    /// Take the result of the interval that [`Self::run_timestep`] has just run with `met`.
    ///
    /// It waits for the device and needs the verdict of the mass ledger. Time and place of the mixing
    /// height are those of the end, as 11.2 takes them at the start of the next interval.
    ///
    /// # Errors
    /// No such interval, a lane without complete accounts, a refused or invalid sample, and device errors.
    /// The run has no valid result then.
    pub async fn take_local_step_interval(
        &mut self,
        met: &CanonicalMeteorologyResources<'_>,
    ) -> Result<LocalStepInterval, TimeLoopError> {
        let result = self.read_local_step_interval(met).await;
        let result = self.device_failure.record(result);
        if result.is_err() {
            self.fail_run();
        }
        result
    }

    async fn read_local_step_interval(
        &mut self,
        met: &CanonicalMeteorologyResources<'_>,
    ) -> Result<LocalStepInterval, TimeLoopError> {
        let (interval, records) = self.take_local_step_records().await?;
        let ctx = &*self.gpu_context;
        let start = self.current_time_seconds - self.config.timestep_seconds;
        let end = met
            .bracket()
            .resolve_step_times(start, self.config.timestep_seconds)?
            .predicted;
        let local = self.local_steps.as_mut().expect("records of the route");
        let sampler = match &mut local.mixing_heights {
            Some(sampler) => sampler,
            empty => empty.insert(EndSampler::new(
                ctx,
                met.bracket().horizontal_grid(),
                self.particle_buffers.capacity(),
            )?),
        };
        let heights = sampler
            .sample(ctx, &self.particle_buffers, met, end)
            .await?;
        let particles = self.particle_buffers.download_particles(ctx).await?;
        let lanes = particles
            .iter()
            .zip(&records)
            .zip(heights)
            .take(self.next_production_slot)
            .map(|((particle, record), mixing_height_m)| {
                let is_active = particle.flags & 1 != 0;
                if !particle.pos_z.is_finite()
                    || !particle.mass[0].is_finite()
                    || is_active != (mixing_height_m > 0.0)
                    || particle.logical_identity().is_none()
                    || (is_active && !record.takes_part())
                {
                    return Err(MeteorologyCompositionError::Incompatible(
                        "a particle of the diagnostic local steps has no valid result",
                    ));
                }
                Ok(LocalStepLane {
                    logical_id: particle.pad0,
                    is_active,
                    height_m: particle.pos_z,
                    mass_kg: particle.mass[0],
                    mixing_height_m,
                    elapsed_s: record.elapsed_s,
                    above_layer_s: record.above_layer_s,
                    local_steps: record.layer_steps,
                    substeps: record.substeps,
                    is_corrected: record.is_corrected(),
                })
            })
            .collect::<Result<_, _>>()?;
        Ok(LocalStepInterval { interval, lanes })
    }

    /// Records of all slots, after the ledger has accepted the interval. Each lane that took part has to
    /// be complete.
    pub(crate) async fn take_local_step_records(
        &mut self,
    ) -> Result<(u32, Vec<LocalStepRecord>), TimeLoopError> {
        self.require_forward_ledger_success().await?;
        let missing = MeteorologyCompositionError::Missing;
        let capacity = self.particle_buffers.capacity();
        let local = self
            .local_steps
            .as_mut()
            .ok_or(missing("a run with diagnostic local steps"))?;
        let interval = local
            .pending
            .take()
            .ok_or(missing("a diagnostic interval without a taken result"))?;
        let records = download_buffer_typed::<LocalStepRecord>(
            &self.gpu_context,
            local.route.records(),
            capacity,
            "diagnostic local step records",
        )
        .await?;
        let arm = local.route.arm();
        if records
            .iter()
            .any(|record| record.takes_part() && !record.is_complete(arm, interval))
        {
            return Err(MeteorologyCompositionError::Incompatible(
                "a particle of the diagnostic local steps has no complete interval",
            )
            .into());
        }
        Ok((interval, records))
    }

    /// The common test configuration asks for the operators, which the diagnostic run refuses.
    #[cfg(test)]
    pub(crate) fn test_remove_deposition(&mut self) {
        (self.dry_deposition, self.wet_deposition) = (None, None);
    }

    #[cfg(test)]
    pub(crate) fn test_shared_context(&self) -> &std::sync::Arc<GpuContext> {
        &self.gpu_context
    }

    #[cfg(test)]
    pub(crate) fn test_local_step_route(&mut self) -> &mut LocalStepRoute {
        &mut self.local_steps.as_mut().expect("a diagnostic run").route
    }
}
