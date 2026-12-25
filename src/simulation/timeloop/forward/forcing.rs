//! Capacity-sized forcing validation/materialization and explicit GPU uploads.

use super::ForwardTimeLoopDriver;
use crate::simulation::timeloop::error::TimeLoopError;
use crate::simulation::timeloop::forcing::{ForwardStepForcing, ParticleForcingField};
use crate::simulation::timeloop::time::timestep_seconds_f32;
use std::time::{Duration, Instant};

/// Validated timestep magnitude, forcing skip decisions and upload durations.
pub(super) struct PreparedForcing {
    pub(super) step_dt_seconds: f32,
    pub(super) skip_dry_deposition: bool,
    pub(super) skip_wet_deposition: bool,
    pub(super) skip_decay: bool,
    pub(super) forcing_dur: Duration,
    pub(super) dep_upload_dur: Duration,
}

impl ForwardTimeLoopDriver {
    pub(super) fn prepare_deterministic_forcing(
        &self,
        forcing: &ForwardStepForcing,
    ) -> Result<PreparedForcing, TimeLoopError> {
        if forcing.check_species_shape()? != 1 {
            return Err(TimeLoopError::DeterministicAdvection(
                "forcing must bind to exactly one species",
            ));
        }
        if forcing.settling_enabled {
            return Err(TimeLoopError::DeterministicAdvection("settling override"));
        }
        if !forcing.skip_dry_deposition() {
            return Err(TimeLoopError::DeterministicAdvection(
                "dry deposition forcing",
            ));
        }
        if !forcing.wet_scavenging_coefficient_s_inv[0].is_zero()
            || !forcing.wet_precipitating_fraction.is_zero()
        {
            return Err(TimeLoopError::DeterministicAdvection(
                "wet deposition forcing",
            ));
        }
        if forcing.decay_constant_s_inv[0] != 0.0 {
            return Err(TimeLoopError::DeterministicAdvection("decay forcing"));
        }
        if forcing.rho_grad_over_rho != 0.0 {
            return Err(TimeLoopError::DeterministicAdvection(
                "Langevin density-gradient forcing",
            ));
        }
        Ok(PreparedForcing {
            step_dt_seconds: timestep_seconds_f32(self.config.timestep_seconds)?,
            skip_dry_deposition: true,
            skip_wet_deposition: true,
            skip_decay: true,
            forcing_dur: Duration::ZERO,
            dep_upload_dur: Duration::ZERO,
        })
    }

    /// Refuse forcing for an operator that this run disables, before the step changes anything.
    ///
    /// Only uniform zero is no request. Explicit per-slot values and a single nonzero wet input
    /// are refused as well, although the kernels might find nothing to remove.
    pub(super) fn require_enabled_deposition(
        &self,
        forcing: &ForwardStepForcing,
    ) -> Result<(), TimeLoopError> {
        if self.dry_deposition.is_none() && !forcing.skip_dry_deposition() {
            return Err(TimeLoopError::DepositionOperatorDisabled("dry"));
        }
        let wet_requested = !forcing.wet_precipitating_fraction.is_zero()
            || !forcing
                .wet_scavenging_coefficient_s_inv
                .iter()
                .all(ParticleForcingField::is_zero);
        if self.wet_deposition.is_none() && wet_requested {
            return Err(TimeLoopError::DepositionOperatorDisabled("wet"));
        }
        Ok(())
    }

    /// Validate and stage capacity-sized species forcing before the previous-step wait.
    ///
    /// Uniform caches retain the original upload-elision semantics. Failures
    /// propagate without advancing time or submitting physics operators.
    pub(super) fn prepare_forcing(
        &mut self,
        forcing: &ForwardStepForcing,
        profiling: bool,
    ) -> Result<PreparedForcing, TimeLoopError> {
        let step_dt_seconds = timestep_seconds_f32(self.config.timestep_seconds)?;

        forcing.check_species_shape()?;
        let skip_dry_deposition = forcing.skip_dry_deposition();
        let skip_wet_deposition = forcing.skip_wet_deposition();
        let skip_decay = forcing.skip_decay();

        let t = profiling.then(Instant::now);
        // The operators upload for their full capacity, not for the dispatch count.
        if let Some(dry) = self
            .dry_deposition
            .as_mut()
            .filter(|_| !skip_dry_deposition)
        {
            dry.upload(&self.gpu_context, forcing)?;
        }
        if let Some(wet) = self
            .wet_deposition
            .as_mut()
            .filter(|_| !skip_wet_deposition)
        {
            wet.upload(&self.gpu_context, forcing)?;
        }
        let forcing_dur = t.map_or(Duration::ZERO, |t| t.elapsed());
        let dep_upload_dur = Duration::ZERO;

        Ok(PreparedForcing {
            step_dt_seconds,
            skip_dry_deposition,
            skip_wet_deposition,
            skip_decay,
            forcing_dur,
            dep_upload_dur,
        })
    }
}
