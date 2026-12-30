//! Bracket residency and PBL input preparation before the previous-step wait.

use super::ForwardTimeLoopDriver;
use crate::gpu::meteorology::MeteorologyCompositionError;
use crate::gpu::DualWindBuffers;
use crate::io::{
    compute_pbl_parameters_from_met, interpolate_surface_fields_linear, PblMetInputGrids,
};
use crate::simulation::timeloop::config::ForwardTimeLoopMode;
use crate::simulation::timeloop::error::TimeLoopError;
use crate::simulation::timeloop::forcing::ForwardStepForcing;
use crate::simulation::timeloop::meteorology::{
    CanonicalMeteorologyBracket, CanonicalMeteorologyResources, CanonicalMeteorologySlot,
    MetTimeBracket, PreparedCanonicalMeteorology,
};
use crate::simulation::timeloop::options::is_gpu_pbl_enabled;
use crate::simulation::timeloop::time::interpolation_alpha;
use std::time::{Duration, Instant};

/// Prepared bracket/PBL inputs and their existing profiling durations.
pub(super) struct PreparedMeteorology {
    pub(super) interpolation_alpha: f32,
    pub(super) use_gpu_pbl: bool,
    pub(super) wind_upload_dur: Duration,
    pub(super) wind_interp_dur: Duration,
    pub(super) surf_interp_dur: Duration,
    pub(super) pbl_dur: Duration,
    pub(super) pbl_upload_dur: Duration,
}

/// Admit canonical weather as the only input of a step with turbulence (#113 P7).
///
/// Call it before the step changes anything. Without the PBL grids the diagnosis would read a host
/// buffer that nobody has filled.
/// # Errors
/// Rejects weather without PBL grids, the diagnostic host replacement of the PBL kernel, and a density
/// value for the whole domain, which is no input of a run on real weather (#625).
pub(super) fn admit_native_turbulence(
    canonical: &CanonicalMeteorologyResources<'_>,
    forcing: &ForwardStepForcing,
) -> Result<(), MeteorologyCompositionError> {
    if !canonical.drives_pbl(is_gpu_pbl_enabled())? {
        return Err(MeteorologyCompositionError::Missing(
            "PBL grids of the weather stream (`with_pbl_surface`) for turbulence without host fields",
        ));
    }
    if forcing.rho_grad_over_rho != 0.0 {
        return Err(MeteorologyCompositionError::Unsupported(
            "one density-gradient value for a run on canonical weather; the sampled density drift needs #625",
        ));
    }
    Ok(())
}

impl ForwardTimeLoopDriver {
    /// Step input of either mode if canonical weather is the only one. No host field exists.
    pub(super) fn prepare_deterministic_meteorology(
        &self,
        canonical: &CanonicalMeteorologyResources<'_>,
    ) -> Result<PreparedMeteorology, TimeLoopError> {
        let [lower, upper] = canonical.bracket().identity().source_times;
        Ok(PreparedMeteorology {
            interpolation_alpha: interpolation_alpha(
                lower.epoch_seconds,
                upper.epoch_seconds,
                self.current_time_seconds,
                crate::io::TimeBoundsBehavior::Strict,
            )?,
            use_gpu_pbl: self.mode == ForwardTimeLoopMode::Standard,
            wind_upload_dur: Duration::ZERO,
            wind_interp_dur: Duration::ZERO,
            surf_interp_dur: Duration::ZERO,
            pbl_dur: Duration::ZERO,
            pbl_upload_dur: Duration::ZERO,
        })
    }

    /// Lend this run's device for explicit #184/#188 source preparation in caller encoders.
    #[must_use]
    pub fn meteorology_context(&self) -> &crate::gpu::GpuContext {
        &self.gpu_context
    }

    /// Adopt canonical meteorology for the current forward step and +dt.
    ///
    /// Use `CanonicalMeteorologyBracket::from_shared_height_vector` for production.
    /// This boundary retains the complete prepared owners. It neither
    /// advances particles nor calls the legacy advection operator. Keep `slot`
    /// across steps and retain returned resource owners through their last consumer.
    /// # Errors
    /// Rejects completed simulations, invalid coverage, device mixing and upload errors.
    pub fn prepare_canonical_meteorology<'step, 'source>(
        &'step self,
        bracket: CanonicalMeteorologyBracket<'source>,
        slot: &mut CanonicalMeteorologySlot<'source>,
    ) -> Result<PreparedCanonicalMeteorology<'step, 'source>, TimeLoopError> {
        if !self.has_remaining_steps() {
            return Err(TimeLoopError::SimulationComplete);
        }
        Ok(slot.prepare(
            &self.gpu_context,
            bracket,
            self.current_time_seconds,
            if self.is_terminal_ledger_step(
                u32::try_from(self.step_index).map_err(|_| TimeLoopError::MassLedgerRange)?,
            )? {
                0
            } else {
                self.config.timestep_seconds
            },
            &self.canonical_run_target,
        )?)
    }

    /// Upload wind_t0 and wind_t1 to dual-time GPU buffers if the met bracket
    /// changed. Creates the buffers on first call (the 3-D wind grid shape is
    /// only known at first met bracket). Skips entirely when the bracket is
    /// unchanged, since only `alpha` varies within a bracket.
    pub(super) fn upload_dual_wind_if_bracket_changed(
        &mut self,
        met: &MetTimeBracket<'_>,
    ) -> Result<(), TimeLoopError> {
        let bracket_changed = self.current_met_t0_seconds != Some(met.time_t0_seconds)
            || self.current_met_t1_seconds != Some(met.time_t1_seconds);
        if !bracket_changed {
            return Ok(());
        }

        if let Some(buffers) = &self.dual_wind_buffers {
            buffers.upload_t0(&self.gpu_context, met.wind_t0)?;
            buffers.upload_t1(&self.gpu_context, met.wind_t1)?;
        } else {
            self.dual_wind_buffers = Some(DualWindBuffers::from_fields(
                &self.gpu_context,
                met.wind_t0,
                met.wind_t1,
            )?);
        }

        self.current_met_t0_seconds = Some(met.time_t0_seconds);
        self.current_met_t1_seconds = Some(met.time_t1_seconds);
        Ok(())
    }

    /// Stage the current bracket and PBL inputs before the previous-step wait.
    ///
    /// This preserves the existing GPU path and explicit diagnostic override;
    /// it neither submits work nor waits or reads device state.
    pub(super) fn prepare_meteorology(
        &mut self,
        met: &MetTimeBracket<'_>,
        profiling: bool,
    ) -> Result<PreparedMeteorology, TimeLoopError> {
        let interpolation_alpha = interpolation_alpha(
            met.time_t0_seconds,
            met.time_t1_seconds,
            self.current_time_seconds,
            self.config.time_bounds_behavior,
        )?;

        // O-02: upload wind_t0 and wind_t1 once per met bracket.
        let t = profiling.then(Instant::now);
        // Canonical owners are explicitly prepared by #173 before the operator encoder.
        let wind_upload_dur = t.map_or(Duration::ZERO, |t| t.elapsed());
        let wind_interp_dur = Duration::ZERO;

        let use_gpu_pbl = is_gpu_pbl_enabled();
        if let Some(canonical) = met.canonical {
            // The operators record the canonical input on the device. No host field is read.
            if canonical.drives_pbl(use_gpu_pbl)? {
                return Ok(PreparedMeteorology {
                    interpolation_alpha,
                    use_gpu_pbl,
                    wind_upload_dur,
                    wind_interp_dur,
                    surf_interp_dur: Duration::ZERO,
                    pbl_dur: Duration::ZERO,
                    pbl_upload_dur: Duration::ZERO,
                });
            }
        }

        let t = profiling.then(Instant::now);
        let interpolated_surface = interpolate_surface_fields_linear(
            met.surface_t0,
            met.surface_t1,
            met.time_t0_seconds,
            met.time_t1_seconds,
            self.current_time_seconds,
            self.config.time_bounds_behavior,
        )?;
        let surf_interp_dur = t.map_or(Duration::ZERO, |t| t.elapsed());

        let (pbl_dur, pbl_upload_dur) = if use_gpu_pbl {
            let t = profiling.then(Instant::now);
            self.surface_field_buffer
                .upload(&self.gpu_context, &interpolated_surface)?;
            let dur = t.map_or(Duration::ZERO, |t| t.elapsed());
            (dur, Duration::ZERO)
        } else {
            let t = profiling.then(Instant::now);
            let computed_pbl = compute_pbl_parameters_from_met(
                PblMetInputGrids {
                    surface: &interpolated_surface,
                    profile: None,
                },
                self.config.pbl_options,
            )?;
            let pbl_dur = t.map_or(Duration::ZERO, |t| t.elapsed());

            let t = profiling.then(Instant::now);
            self.pbl_buffers[self.pbl_write_index]
                .upload_state(&self.gpu_context, &computed_pbl.pbl_state)?;
            let pbl_upload_dur = t.map_or(Duration::ZERO, |t| t.elapsed());
            (pbl_dur, pbl_upload_dur)
        };

        Ok(PreparedMeteorology {
            interpolation_alpha,
            use_gpu_pbl,
            wind_upload_dur,
            wind_interp_dur,
            surf_interp_dur,
            pbl_dur,
            pbl_upload_dur,
        })
    }

    /// PBL grids of the last submitted step.
    #[cfg(test)]
    pub(crate) async fn test_pbl_state(&self) -> crate::pbl::PblState {
        self.pbl_buffers[1 - self.pbl_write_index]
            .download_state(&self.gpu_context)
            .await
            .unwrap()
    }
}
