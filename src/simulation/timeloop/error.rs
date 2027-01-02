//! Driver errors preserve the existing propagation boundary.

use crate::gpu::meteorology::MeteorologyCompositionError;
use crate::gpu::{
    GpuAdvectionError, GpuBufferError, GpuCompactionError, GpuConcentrationGriddingError,
    GpuDecayError, GpuDryDepositionError, GpuError, GpuHannaError, GpuLangevinError,
    GpuLangevinFusedError, GpuPblDiagnosticsError, GpuWetDepositionError,
};
use crate::io::{PblParameterError, TemporalInterpolationError};
use crate::particles::ParticleSortError;
use crate::release::ReleaseError;
use std::time::Duration;
use thiserror::Error;

/// Errors produced by forward time-loop orchestration.
#[derive(Debug, Error)]
pub enum TimeLoopError {
    /// Verified canonical release initialization failed before publication.
    #[error(transparent)]
    ReleaseInjection(#[from] crate::release_injection::ReleaseInjectionError),
    /// Invalid release member identity before particle publication.
    #[error(transparent)]
    LogicalIdentity(#[from] crate::particle_identity::LogicalParticleIdentityError),
    /// Canonical meteorology preflight/preparation failed before physics submission.
    #[error("canonical meteorology preparation failed: {0}")]
    CanonicalMeteorology(#[from] MeteorologyCompositionError),
    #[error("invalid timestamp `{value}`: expected 14 digits YYYYMMDDHHMMSS")]
    InvalidTimestamp { value: String },
    #[error("timestamp out of representable range: seconds={seconds}")]
    TimestampOutOfRange { seconds: i64 },
    #[error("invalid config: start timestamp `{start}` must be <= end timestamp `{end}`")]
    InvalidTimeRange { start: String, end: String },
    #[error("invalid backward config: start timestamp `{start}` must be >= end timestamp `{end}`")]
    InvalidBackwardTimeRange { start: String, end: String },
    #[error("invalid config timestep_seconds: {value} (must be > 0)")]
    InvalidTimestep { value: i64 },
    /// The logical Philox address space admits at most 2^32 integration steps.
    #[error("logical Philox step count exceeds 2^32: {steps}")]
    LogicalPhiloxStepRange { steps: u64 },
    #[error("invalid spatial sort interval_steps: {value} (must be > 0)")]
    InvalidSpatialSortInterval { value: usize },
    #[error(
        "invalid config dry_reference_height_m: {value} (must be finite and strictly positive)"
    )]
    InvalidDryReferenceHeight { value: f32 },
    #[error("invalid config langevin_vertical_substeps: {value} (must be in 1..=4)")]
    InvalidLangevinSubsteps { value: u32 },
    #[error("forward time-loop has reached end time; no remaining steps")]
    SimulationComplete,
    /// The selected inputs request work outside deterministic forward transport.
    #[error("deterministic forward advection: {0}")]
    DeterministicAdvection(&'static str),
    /// The run selects the cell index order (#618), which does not support it.
    #[error("cell index order of the transport sampler: {0}")]
    CellIndexOrder(&'static str),
    /// A species or a step needs a deposition operator that the run configuration disables.
    #[error("{0} deposition is disabled in the configuration of this forward run")]
    DepositionOperatorDisabled(&'static str),
    /// The stable ledger cannot represent a configured boundary or particle range.
    #[error("forward mass ledger index or clock out of range")]
    MassLedgerRange,
    /// Required production accounting inputs are unavailable.
    #[error("forward mass ledger unsupported: {0}")]
    MassLedgerUnsupported(&'static str),
    /// The first failing device boundary and its particle/species lane.
    #[error("forward mass ledger rejected step {step}, code {code}, lane {lane}")]
    MassLedgerRejected { code: u32, step: u32, lane: u32 },
    /// The device refused a step that initialized a turbulent release (#650).
    ///
    /// Most likely a particle was released above the mixing height. Its initial velocity is the open part
    /// of #643. The device does not tell this from another refusal of the same step without a lane.
    #[error(
        "forward step {step} refused (mass ledger code 1, no lane). It initialized a turbulent release: \
         a release above the mixing height is not supported (#643). The same refusal follows from an \
         invalid boundary-layer value, release position or turbulent state, from a particle above the \
         boundary layer without a tropopause, and from a failed transport stage in this step"
    )]
    TurbulentReleaseStepRejected { step: u32 },
    /// An error after the submission of a production step, or its refusal by the device.
    ///
    /// Steps change the particles in place and cannot be undone, so every later step and output of
    /// the run is refused.
    #[error("the forward run has failed: an earlier step was refused or not confirmed")]
    RunFailed,
    /// An output of the complete run was requested before its last step.
    #[error("the forward run is not complete: time steps remain")]
    RunIncomplete,
    /// The cohorts of a population cannot run, or do not form one complete run (#577).
    #[error("cohort run: {0}")]
    CohortRun(&'static str),
    /// The plan of the cohorts does not admit this run.
    #[error("cohort plan: {0}")]
    CohortPlan(#[from] super::cohort_plan::CohortPlanError),
    /// The merged mass ledger of all cohorts does not close.
    #[error("merged mass ledger of all cohorts: {0}")]
    CohortLedger(#[from] crate::validation::mass_ledger::MassLedgerError),
    /// A run output file could not be written or renamed.
    #[error("run output file: {0}")]
    OutputFile(#[from] std::io::Error),
    /// No committed production observation exists.
    #[error("no committed forward mass ledger observation")]
    MassLedgerUnavailable,
    #[error("forcing length mismatch for `{field}`: expected {expected}, got {actual}")]
    ForcingLengthMismatch {
        field: &'static str,
        expected: usize,
        actual: usize,
    },
    #[error("backward config requires at least one receptor release")]
    MissingReceptors,
    #[error(
        "invalid receptor `{name}`: {field}={value} ({reason}); expected physically valid bounds"
    )]
    InvalidReceptor {
        name: String,
        field: &'static str,
        value: f64,
        reason: &'static str,
    },
    #[error("invalid source region `{name}` bounds for `{field}`: min {min} > max {max}")]
    InvalidSourceBounds {
        name: String,
        field: &'static str,
        min: f64,
        max: f64,
    },
    #[error("temporal interpolation failed: {0}")]
    Temporal(#[from] TemporalInterpolationError),
    /// The device refused a turbulence step (#113, #668).
    ///
    /// Either the gate stopped the step before a particle moved, or a turbulence kernel found a
    /// result that is not finite.
    #[error(
        "turbulence step refused: a particle has no valid boundary-layer values or turbulent state"
    )]
    RefusedPblSample,
    /// The density-gradient term of the vertical drift cannot enter a turbulence step (#668).
    #[error("density gradient over density is not finite: {value} 1/m")]
    InvalidDensityGradient { value: f32 },
    #[error("PBL parameter computation failed: {0}")]
    Pbl(#[from] PblParameterError),
    #[error("particle release failed: {0}")]
    Release(#[from] ReleaseError),
    #[error("particle spatial sorting failed: {0}")]
    ParticleSort(#[from] ParticleSortError),
    #[error("GPU initialization failed: {0}")]
    Gpu(#[from] GpuError),
    #[error("GPU buffer operation failed: {0}")]
    GpuBuffer(#[from] GpuBufferError),
    #[error("GPU advection dispatch failed: {0}")]
    GpuAdvection(#[from] GpuAdvectionError),
    #[error("GPU Hanna dispatch failed: {0}")]
    GpuHanna(#[from] GpuHannaError),
    #[error("GPU Langevin dispatch failed: {0}")]
    GpuLangevin(#[from] GpuLangevinError),
    #[error("GPU PBL diagnostics dispatch failed: {0}")]
    GpuPblDiagnostics(#[from] GpuPblDiagnosticsError),
    #[error("GPU dry deposition dispatch failed: {0}")]
    GpuDryDeposition(#[from] GpuDryDepositionError),
    #[error("GPU decay dispatch failed: {0}")]
    GpuDecay(#[from] GpuDecayError),
    #[error("GPU wet deposition dispatch failed: {0}")]
    GpuWetDeposition(#[from] GpuWetDepositionError),
    #[error("GPU concentration gridding failed: {0}")]
    GpuConcentrationGridding(#[from] GpuConcentrationGriddingError),
    #[error("GPU compaction failed: {0}")]
    GpuCompaction(#[from] GpuCompactionError),
    #[error("GPU fused Hanna+Langevin dispatch failed: {0}")]
    GpuLangevinFused(#[from] GpuLangevinFusedError),
}

impl TimeLoopError {
    /// The device failure behind this error, if no later device work can be trusted.
    pub(super) fn device_failure(&self) -> Option<DeviceFailure> {
        let (Self::GpuBuffer(error)
        | Self::CanonicalMeteorology(MeteorologyCompositionError::Buffer(error))
        | Self::GpuCompaction(GpuCompactionError::Buffer(error))
        | Self::GpuDryDeposition(GpuDryDepositionError::Buffer(error))
        | Self::GpuWetDeposition(GpuWetDepositionError::Buffer(error))) = self
        else {
            return None;
        };
        match error {
            GpuBufferError::SubmissionFailed => Some(DeviceFailure::SubmissionRefused),
            GpuBufferError::DeviceWaitTimedOut { waited }
            | GpuBufferError::ReadbackTimedOut { waited } => {
                Some(DeviceFailure::WaitTimedOut(*waited))
            }
            _ => None,
        }
    }
}

/// Device failure that ends every later use of a driver.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) enum DeviceFailure {
    /// The device did not accept a submission.
    SubmissionRefused,
    /// Submitted work was not complete within the wait limit.
    WaitTimedOut(Duration),
}

/// Keeps a driver stopped after a refused submission or a device wait that timed out.
///
/// The device does not remember either of them for the driver. A later wait succeeds when the
/// stalled work ends after all, and a wait for older work succeeds after a refused submission.
#[derive(Debug, Default)]
pub(super) struct DeviceFailureLatch(Option<DeviceFailure>);

impl DeviceFailureLatch {
    /// Fail if the device failed in an earlier call of this driver.
    pub(super) fn check(&self) -> Result<(), TimeLoopError> {
        match self.0 {
            Some(DeviceFailure::SubmissionRefused) => Err(GpuBufferError::SubmissionFailed.into()),
            Some(DeviceFailure::WaitTimedOut(waited)) => {
                Err(GpuBufferError::DeviceWaitTimedOut { waited }.into())
            }
            None => Ok(()),
        }
    }

    /// Remember the first device failure reported by `result` and pass the result on.
    pub(super) fn record<T>(
        &mut self,
        result: Result<T, TimeLoopError>,
    ) -> Result<T, TimeLoopError> {
        if let Err(error) = &result {
            self.0 = self.0.or(error.device_failure());
        }
        result
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_device_failure_latch_timeout_refuses_every_later_call() {
        let waited = Duration::from_secs(60);
        let timeouts: [TimeLoopError; 6] = [
            GpuCompactionError::from(GpuBufferError::ReadbackTimedOut { waited }).into(),
            MeteorologyCompositionError::from(GpuBufferError::ReadbackTimedOut { waited }).into(),
            GpuBufferError::DeviceWaitTimedOut { waited }.into(),
            GpuBufferError::ReadbackTimedOut { waited }.into(),
            GpuDryDepositionError::from(GpuBufferError::ReadbackTimedOut { waited }).into(),
            GpuWetDepositionError::from(GpuBufferError::ReadbackTimedOut { waited }).into(),
        ];
        for timeout in timeouts {
            let mut latch = DeviceFailureLatch::default();
            assert!(latch.record::<()>(Err(timeout)).is_err());
            assert!(latch.record(Ok(())).is_ok());
            for _ in 0..2 {
                assert!(matches!(
                    latch.check(),
                    Err(TimeLoopError::GpuBuffer(
                        GpuBufferError::DeviceWaitTimedOut { waited: reported }
                    )) if reported == waited
                ));
            }
        }
    }

    #[test]
    fn test_device_failure_latch_refused_submission_refuses_every_later_call() {
        let mut latch = DeviceFailureLatch::default();
        let refused = GpuBufferError::SubmissionFailed;
        assert!(latch.record::<()>(Err(refused.into())).is_err());
        // A later timeout must not replace the first failure.
        let waited = Duration::from_secs(60);
        let later = GpuBufferError::DeviceWaitTimedOut { waited };
        assert!(latch.record::<()>(Err(later.into())).is_err());
        for _ in 0..2 {
            assert!(matches!(
                latch.check(),
                Err(TimeLoopError::GpuBuffer(GpuBufferError::SubmissionFailed))
            ));
        }
    }

    #[test]
    fn test_device_failure_latch_ignores_other_errors() {
        let mut latch = DeviceFailureLatch::default();
        for error in [
            TimeLoopError::SimulationComplete,
            GpuBufferError::MapChannelClosed.into(),
        ] {
            assert!(latch.record::<()>(Err(error)).is_err());
            assert!(latch.check().is_ok());
        }
    }
}
