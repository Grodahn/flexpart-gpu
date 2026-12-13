//! Ordered forward GPU operators and the unchanged single-submit boundary.

use super::forcing::PreparedForcing;
use super::ledger::ForwardMassLedger;
use super::meteorology::PreparedMeteorology;
use super::ForwardTimeLoopDriver;
use crate::gpu::advection_resident::ResidentAdvectionStep;
use crate::gpu::{
    encode_compaction_with_reorder, encode_decay_gpu_with_kernel,
    encode_dry_deposition_probability_gpu_with_kernel, encode_hanna_params_gpu_with_kernel,
    encode_langevin_fused_gpu, encode_pbl_diagnostics_gpu_with_kernel,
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
    CanonicalMeteorologyResources, CanonicalMeteorologyStepTimes,
};
use std::time::{Duration, Instant};

impl ForwardTimeLoopDriver {
    /// Submit the dependent GPU operators in their preserved order with one encoder.
    ///
    /// Prepared inputs refer to the current PBL write slot. This boundary does
    /// not poll or read back; the coordinator commits pending state and counters
    /// only after successful submission.
    #[allow(clippy::too_many_arguments)]
    pub(super) fn submit_operators(
        &self,
        met: &PreparedMeteorology,
        canonical: Option<&CanonicalMeteorologyResources<'_>>,
        times: Option<CanonicalMeteorologyStepTimes>,
        prepared: &PreparedForcing,
        forcing: &ForwardStepForcing,
        profiling: bool,
        release: &[Particle],
    ) -> Result<(PhiloxCounter, Duration, Option<ResidentAdvectionStep>), TimeLoopError> {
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
        let (next_philox_counter, advection) = 'operators: {
            let sampling_kernels = canonical
                .map(|_| {
                    crate::gpu::meteorology::MeteorologyCompositionKernels::new(&self.gpu_context)
                })
                .transpose()?;
            let resident_kernels = canonical
                .map(|_| {
                    crate::gpu::meteorology::resident::ResidentQueryKernels::new(&self.gpu_context)
                })
                .transpose()?;
            // ── PBL diagnostics (both paths) ────────────────────────
            let release_slots =
                self.next_production_slot..self.next_production_slot + release.len();
            let payload = canonical.and_then(|_| {
                ForwardMassLedger::encode_release(
                    &self.gpu_context,
                    &self.particle_buffers,
                    &self.released_particles,
                    release_slots.start,
                    release,
                    &mut encoder,
                )
            });
            if payload.is_some() {
                record!("release");
            }
            if canonical.is_some() && times.is_none() {
                record!("ledger-audit");
                let params = self.mass_ledger.encode_audit(
                    &self.gpu_context,
                    &self.particle_buffers,
                    &self.released_particles,
                    &self.released_particles,
                    payload.as_ref(),
                    None,
                    release_slots,
                    self.ledger_species_count(),
                    self.step_index,
                    &mut encoder,
                )?;
                record!("ledger-publish");
                self.mass_ledger.encode_publish(
                    &self.gpu_context,
                    &self.released_particles,
                    &self.particle_buffers,
                    &params,
                    &mut encoder,
                )?;
                break 'operators (self.philox_counter, None);
            }

            if standard && use_gpu_pbl {
                record!("pbl-diagnostics");
                encode_pbl_diagnostics_gpu_with_kernel(
                    &self.gpu_context,
                    &self.surface_field_buffer,
                    &self.pbl_buffers[self.pbl_write_index],
                    &self.config.pbl_options,
                    &self.pbl_dispatch_kernel,
                    &mut encoder,
                )?;
            }

            // ── Advection (both paths) ───────────────────────────────
            let advection = if let Some(canonical) = canonical {
                record!("resident-petterssen");
                let step = ResidentAdvectionStep::encode(
                    &self.gpu_context,
                    &self.released_particles,
                    &self.staged_particles,
                    self.transport_settling
                        .as_ref()
                        .expect("production route preflight"),
                    canonical.fields(),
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
                    sampling_kernels
                        .as_ref()
                        .expect("canonical sampling kernels"),
                    resident_kernels.as_ref().expect("canonical query kernels"),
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
            let physics_particles = if advection.is_some() {
                &self.staged_particles
            } else {
                &self.particle_buffers
            };

            // ── Hanna + Langevin turbulence ──────────────────────────
            let pbl_buffers = &self.pbl_buffers[self.pbl_write_index];
            let langevin_step = LangevinStep {
                dt_seconds: step_dt_seconds,
                rho_grad_over_rho: forcing.rho_grad_over_rho,
                n_substeps: self.config.langevin_vertical_substeps,
                min_height_m: self.config.langevin_min_height_m,
            };

            let next_philox_counter = if !standard {
                self.philox_counter
            } else if !self.validation_mode {
                // ── Production: fused Hanna+Langevin (single dispatch) ──
                record!("fused-hanna-langevin");
                encode_langevin_fused_gpu(
                    &self.gpu_context,
                    physics_particles,
                    pbl_buffers,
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
                    physics_particles,
                    pbl_buffers,
                    hanna_output,
                    self.hanna_dispatch_kernel
                        .as_ref()
                        .expect("hanna kernel allocated in validation mode"),
                    &mut encoder,
                )?;
                record!("langevin");
                encode_update_particles_turbulence_langevin_gpu_with_hanna_output_and_kernel(
                    &self.gpu_context,
                    physics_particles,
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

            // ── Deposition (both paths) ──────────────────────────────
            if standard && !skip_dry_deposition {
                record!("dry-deposition");
                encode_dry_deposition_probability_gpu_with_kernel(
                    &self.gpu_context,
                    physics_particles,
                    &self.dry_deposition_io,
                    dry_params,
                    &self.dry_deposition_dispatch_kernel,
                    &mut encoder,
                )?;
            }
            if standard && !skip_wet_deposition {
                record!("wet-deposition");
                encode_wet_deposition_probability_gpu_with_kernel(
                    &self.gpu_context,
                    physics_particles,
                    &self.wet_deposition_io,
                    wet_params,
                    &self.wet_deposition_dispatch_kernel,
                    &mut encoder,
                )?;
            }
            if standard && !skip_decay {
                record!("decay");
                encode_decay_gpu_with_kernel(
                    &self.gpu_context,
                    physics_particles,
                    decay_params,
                    &self.decay_dispatch_kernel,
                    &mut encoder,
                )?;
            }

            let ledger_params = if let Some(step) = &advection {
                record!("ledger-audit");
                Some(self.mass_ledger.encode_audit(
                    &self.gpu_context,
                    &self.particle_buffers,
                    &self.released_particles,
                    &self.staged_particles,
                    payload.as_ref(),
                    Some(step),
                    release_slots,
                    self.ledger_species_count(),
                    self.step_index,
                    &mut encoder,
                )?)
            } else {
                None
            };

            // O-07: Encode compaction + gather/reorder after all physics
            // passes. Compaction reads particle flags set by deposition and
            // reorders the buffer so active particles are contiguous.
            if self.use_compaction {
                record!("compaction");
                encode_compaction_with_reorder(
                    &self.gpu_context,
                    physics_particles,
                    self.compaction_buffers
                        .as_ref()
                        .expect("compaction buffers allocated when compaction is enabled"),
                    self.compaction_pipelines
                        .as_ref()
                        .expect("compaction pipelines allocated when compaction is enabled"),
                    &mut encoder,
                )?;
            }

            if let Some(params) = ledger_params {
                record!("ledger-publish");
                self.mass_ledger.encode_publish(
                    &self.gpu_context,
                    &self.staged_particles,
                    &self.particle_buffers,
                    &params,
                    &mut encoder,
                )?;
            }
            (next_philox_counter, advection)
        };
        self.gpu_context.queue.submit(Some(encoder.finish()));
        #[cfg(test)]
        self.last_operator_trace.replace(trace);
        let gpu_encode_dur = t.map_or(Duration::ZERO, |t| t.elapsed());

        Ok((next_philox_counter, gpu_encode_dur, advection))
    }
}
