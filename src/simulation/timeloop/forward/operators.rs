//! Ordered forward GPU operators and the unchanged single-submit boundary.

use super::forcing::PreparedForcing;
use super::ledger::{ForwardMassLedger, Population};
use super::meteorology::PreparedMeteorology;
use super::ForwardTimeLoopDriver;
use crate::gpu::advection_resident::{ResidentAdvectionStep, ResidentTransportScratch};
use crate::gpu::pbl::PblDiagnosis;
use crate::gpu::turbulence_inputs::TurbulenceSampling;
use crate::gpu::{
    encode_compaction_with_reorder, encode_decay_gpu_with_kernel,
    encode_dry_deposition_probability_gpu_with_kernel, encode_hanna_params_gpu_with_kernel,
    encode_langevin_fused_gpu,
    encode_update_particles_turbulence_langevin_gpu_with_hanna_output_and_kernel,
    encode_wet_deposition_probability_gpu_with_kernel, DecayStepParams, DryDepositionStepParams,
    WetDepositionStepParams,
};
use crate::particles::Particle;
use crate::physics::{LangevinStep, PhiloxCounter};
use crate::simulation::timeloop::config::ForwardTimeLoopMode;
use crate::simulation::timeloop::error::TimeLoopError;
use crate::simulation::timeloop::forcing::ForwardStepForcing;
use crate::simulation::timeloop::meteorology::{
    encode_pbl_diagnosis, CanonicalMeteorologyResources, CanonicalMeteorologyStepTimes,
};
use crate::simulation::timeloop::turbulence::{
    encode_turbulence_sampling, TurbulenceMeteorology, TurbulenceStep,
};
use std::time::{Duration, Instant};

/// What the host keeps of a submitted step.
pub(super) struct SubmittedStep {
    /// Identifies this step in the later device wait.
    pub(super) submission: wgpu::SubmissionIndex,
    pub(super) next_philox_counter: PhiloxCounter,
    pub(super) gpu_encode_dur: Duration,
    pub(super) advection: Option<ResidentAdvectionStep>,
    /// The released particles as they entered the population, for an explicit download.
    pub(super) release_payload: Option<wgpu::Buffer>,
}

impl ForwardTimeLoopDriver {
    /// Submit the dependent GPU operators in their preserved order with one encoder.
    ///
    /// All operators change the one particle population in place. Nothing restores it after a
    /// failure: the device refuses the rest of the run, and the host releases no result (#511).
    ///
    /// Prepared inputs refer to the current PBL write slot. This boundary does
    /// not poll or read back; the coordinator commits pending state and counters
    /// only after successful submission.
    #[allow(clippy::too_many_arguments)]
    pub(super) fn submit_operators(
        &mut self,
        met: &PreparedMeteorology,
        canonical: Option<&CanonicalMeteorologyResources<'_>>,
        times: Option<CanonicalMeteorologyStepTimes>,
        prepared: &PreparedForcing,
        forcing: &ForwardStepForcing,
        profiling: bool,
        release: &[Particle],
    ) -> Result<SubmittedStep, TimeLoopError> {
        let PreparedMeteorology { use_gpu_pbl, .. } = *met;
        let PreparedForcing {
            step_dt_seconds,
            skip_dry_deposition,
            skip_wet_deposition,
            skip_decay,
            ..
        } = *prepared;
        let dry_params = DryDepositionStepParams {
            dt_seconds: step_dt_seconds,
            reference_height_m: self.config.dry_reference_height_m,
        };
        let wet_params = WetDepositionStepParams {
            dt_seconds: step_dt_seconds,
        };
        // Radioactive decay commutes with deposition survival factors; it runs
        // last so deposition probability outputs reflect pre-decay masses.
        let decay_params = DecayStepParams {
            dt_seconds: step_dt_seconds,
            decay_constants_s_inv: forcing.decay_lanes(),
        };
        #[cfg(any(test, feature = "timestep-diagnostic-630"))]
        if let Some(local_steps) = &self.local_steps {
            local_steps.require_taken()?;
        }
        let t = profiling.then(Instant::now);
        let mut encoder =
            self.gpu_context
                .device
                .create_command_encoder(&wgpu::CommandEncoderDescriptor {
                    label: Some("forward_timeloop_step_encoder"),
                });

        #[cfg(test)]
        let mut trace = Vec::new();
        macro_rules! record {
            ($operator:literal) => {
                #[cfg(test)]
                trace.push($operator);
            };
        }
        let standard = self.mode == ForwardTimeLoopMode::Standard;
        // Only canonical transport needs the scratch, so the first such step allocates it.
        if self.transport_scratch.is_none() && canonical.is_some() && times.is_some() {
            self.transport_scratch = Some(ResidentTransportScratch::new(
                &self.gpu_context,
                self.particle_buffers.capacity(),
            )?);
        }
        let (next_philox_counter, advection, release) = 'operators: {
            if self.use_compaction && canonical.is_some() {
                // The compaction of the previous step moved the live particles to the front.
                self.retirement_records.encode_clear(&mut encoder);
            }
            let population = Population {
                particles: &self.particle_buffers,
                records: &self.retirement_records,
                status: &self.transport_status,
            };
            let release_slots =
                self.next_production_slot..self.next_production_slot + release.len();
            let booked = if canonical.is_some() {
                ForwardMassLedger::encode_release(
                    &self.gpu_context,
                    &self.release_producer,
                    population,
                    release_slots.start,
                    release,
                    &mut encoder,
                )?
            } else {
                None
            };
            if booked.is_some() {
                record!("release");
            }
            if canonical.is_some() && times.is_none() {
                record!("ledger-audit");
                self.mass_ledger.encode_audit(
                    &self.gpu_context,
                    population,
                    booked.as_ref(),
                    false,
                    release_slots,
                    self.ledger_species_count(),
                    self.step_index,
                    &mut encoder,
                )?;
                break 'operators (self.philox_counter, None, booked);
            }

            // ── PBL diagnostics (both paths) ────────────────────────
            if standard && use_gpu_pbl {
                record!("pbl-diagnostics");
                encode_pbl_diagnosis(
                    &self.gpu_context,
                    canonical,
                    times,
                    &self.surface_field_buffer,
                    PblDiagnosis {
                        kernel: &self.pbl_dispatch_kernel,
                        options: &self.config.pbl_options,
                        output: &self.pbl_buffers[self.pbl_write_index],
                    },
                    &mut encoder,
                )?;
            }

            // ── PBL values at the start position (both paths) ─────────
            'sampling: {
                if !standard {
                    break 'sampling;
                }
                let met = TurbulenceMeteorology {
                    canonical,
                    times,
                    step_grids: &self.pbl_buffers[self.pbl_write_index],
                    release_grid: &self.release_grid,
                };
                let step = TurbulenceStep {
                    dt_seconds: step_dt_seconds,
                    is_backward: false,
                    philox_key: self.config.philox_key,
                    initial_philox_counter: self.config.initial_philox_counter,
                    index: self.step_index,
                };
                #[cfg(any(test, feature = "timestep-diagnostic-630"))]
                if let Some(local_steps) = &mut self.local_steps {
                    record!("diagnostic-local-steps");
                    local_steps.encode(
                        &self.gpu_context,
                        &mut self.turbulence_sampling,
                        &super::local_steps::LocalStepInputs {
                            particles: &self.particle_buffers,
                            run: &self.transport_status,
                            met,
                            step,
                        },
                        &mut encoder,
                    )?;
                    break 'sampling;
                }
                record!("pbl-particle-sample");
                encode_turbulence_sampling(
                    &self.gpu_context,
                    &mut self.turbulence_sampling,
                    &self.particle_buffers,
                    &met,
                    step,
                    &self.transport_status,
                    &mut encoder,
                )?;
            }

            // ── Advection (both paths) ───────────────────────────────
            let advection = if let Some(canonical) = canonical {
                record!("resident-petterssen");
                let above_layer = self
                    .turbulence_sampling
                    .as_ref()
                    .and_then(TurbulenceSampling::above_layer);
                #[cfg(any(test, feature = "timestep-diagnostic-630"))]
                let above_layer = match &self.local_steps {
                    Some(local_steps) => local_steps.transport(
                        above_layer,
                        &self.particle_buffers,
                        &self.transport_status,
                        self.step_index,
                    )?,
                    None => above_layer,
                };
                let step = ResidentAdvectionStep::encode(
                    &self.gpu_context,
                    &self.particle_buffers,
                    &self.transport_status,
                    &self.retirement_records,
                    self.transport_scratch
                        .as_ref()
                        .expect("scratch allocated for canonical transport"),
                    self.step_index,
                    self.transport_settling
                        .as_ref()
                        .expect("production route preflight"),
                    canonical.fields(),
                    canonical.wind_qualification()?,
                    canonical.bracket().horizontal_grid(),
                    [
                        times.expect("canonical times resolved").current,
                        times.expect("canonical times resolved").predicted,
                    ],
                    step_dt_seconds,
                    true,
                    self.config.velocity_to_grid_scale,
                    self.config.x_displacement_scaling,
                    &self.resident_advection_kernels,
                    above_layer,
                    &mut encoder,
                )?;

                Some(step)
            } else {
                record!("legacy-advection");
                crate::gpu::encode_advection_dual_wind_gpu_with_kernel(
                    &self.gpu_context,
                    &self.particle_buffers,
                    self.dual_wind_buffers
                        .as_ref()
                        .expect("explicit diagnostic upload"),
                    met.interpolation_alpha,
                    step_dt_seconds,
                    self.config.velocity_to_grid_scale,
                    &self.dual_wind_dispatch_kernel,
                    &mut encoder,
                )?;
                None
            };
            // ── Hanna + Langevin turbulence ──────────────────────────
            let turbulence = self
                .turbulence_sampling
                .as_ref()
                .map(|sampling| sampling.inputs(&self.transport_status))
                .transpose()?;
            let langevin_step = LangevinStep {
                dt_seconds: step_dt_seconds,
                rho_grad_over_rho: forcing.rho_grad_over_rho,
                n_substeps: self.config.langevin_vertical_substeps,
            };

            #[cfg(any(test, feature = "timestep-diagnostic-630"))]
            let has_local_steps = self.local_steps.is_some();
            #[cfg(not(any(test, feature = "timestep-diagnostic-630")))]
            let has_local_steps = false;
            let next_philox_counter = if !standard || has_local_steps {
                #[cfg(any(test, feature = "timestep-diagnostic-630"))]
                if let Some(local_steps) = &mut self.local_steps {
                    local_steps.encode_close(
                        &self.gpu_context,
                        &self.particle_buffers,
                        &self.transport_status,
                        self.step_index,
                        &mut encoder,
                    )?;
                }
                self.philox_counter
            } else if !self.validation_mode {
                // ── Production: fused Hanna+Langevin (single dispatch) ──
                record!("fused-hanna-langevin");
                encode_langevin_fused_gpu(
                    &self.gpu_context,
                    &self.particle_buffers,
                    turbulence.as_ref().expect("sampled before the transport"),
                    langevin_step,
                    self.config.philox_key,
                    self.philox_counter,
                    self.langevin_fused_dispatch_kernel
                        .as_ref()
                        .expect("fused kernel allocated in production mode"),
                    &mut encoder,
                )?
            } else {
                // ── Validation: separated Hanna → Langevin dispatches ──
                let hanna_output = self
                    .hanna_params_output
                    .as_ref()
                    .expect("hanna output allocated in validation mode");
                record!("hanna");
                encode_hanna_params_gpu_with_kernel(
                    &self.gpu_context,
                    &self.particle_buffers,
                    turbulence.as_ref().expect("sampled before the transport"),
                    hanna_output,
                    self.hanna_dispatch_kernel
                        .as_ref()
                        .expect("hanna kernel allocated in validation mode"),
                    &mut encoder,
                )?;
                record!("langevin");
                encode_update_particles_turbulence_langevin_gpu_with_hanna_output_and_kernel(
                    &self.gpu_context,
                    &self.particle_buffers,
                    hanna_output,
                    langevin_step,
                    self.config.philox_key,
                    self.philox_counter,
                    self.langevin_dispatch_kernel
                        .as_ref()
                        .expect("langevin kernel allocated in validation mode"),
                    &mut encoder,
                )?
            };

            // The top applies to the displacement of the turbulence as to that of the wind (#644).
            if let (Some(step), Some(kernel)) = (&advection, &self.turbulence_top_kernel) {
                record!("turbulence-model-top");
                kernel.encode(
                    &self.gpu_context,
                    &self.particle_buffers,
                    step,
                    &mut encoder,
                );
            }

            // ── Deposition (both paths) ──────────────────────────────
            if let Some(dry) = self
                .dry_deposition
                .as_ref()
                .filter(|_| !skip_dry_deposition)
            {
                record!("dry-deposition");
                encode_dry_deposition_probability_gpu_with_kernel(
                    &self.gpu_context,
                    &self.particle_buffers,
                    &dry.io,
                    dry_params,
                    &dry.kernel,
                    &mut encoder,
                )?;
            }
            if let Some(wet) = self
                .wet_deposition
                .as_ref()
                .filter(|_| !skip_wet_deposition)
            {
                record!("wet-deposition");
                encode_wet_deposition_probability_gpu_with_kernel(
                    &self.gpu_context,
                    &self.particle_buffers,
                    &wet.io,
                    wet_params,
                    &wet.kernel,
                    &mut encoder,
                )?;
            }
            if standard && !skip_decay {
                record!("decay");
                encode_decay_gpu_with_kernel(
                    &self.gpu_context,
                    &self.particle_buffers,
                    decay_params,
                    &self.decay_dispatch_kernel,
                    &mut encoder,
                )?;
            }

            if advection.is_some() {
                record!("ledger-audit");
                self.mass_ledger.encode_audit(
                    &self.gpu_context,
                    population,
                    booked.as_ref(),
                    true,
                    release_slots,
                    self.ledger_species_count(),
                    self.step_index,
                    &mut encoder,
                )?;
            }

            // The ledger audit refuses a canonical step. The legacy path has only this verdict.
            if let (None, Some(sampling)) = (&advection, &self.turbulence_sampling) {
                sampling.encode_verdict(&self.transport_status, &mut encoder);
            }

            // O-07: Encode compaction + gather/reorder after all physics
            // passes. Compaction reads particle flags set by deposition and
            // reorders the buffer so active particles are contiguous.
            if self.use_compaction {
                record!("compaction");
                encode_compaction_with_reorder(
                    &self.gpu_context,
                    &self.particle_buffers,
                    self.compaction_buffers
                        .as_ref()
                        .expect("compaction buffers allocated when compaction is enabled"),
                    self.compaction_pipelines
                        .as_ref()
                        .expect("compaction pipelines allocated when compaction is enabled"),
                    &mut encoder,
                )?;
            }

            (next_philox_counter, advection, booked)
        };
        let submission = self.gpu_context.submit(encoder.finish())?;
        // A step that ends before transport carries no scan and must not count as one.
        if let (Some(canonical), Some(_)) = (canonical, &advection) {
            canonical.transport_submitted();
        }
        #[cfg(test)]
        self.last_operator_trace.replace(trace);
        let gpu_encode_dur = t.map_or(Duration::ZERO, |t| t.elapsed());

        Ok(SubmittedStep {
            submission,
            next_philox_counter,
            gpu_encode_dur,
            advection,
            release_payload: release.map(|release| release.payload),
        })
    }
}
