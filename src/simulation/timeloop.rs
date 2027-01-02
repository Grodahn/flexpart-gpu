//! Forward time-loop orchestration (I-01).
//!
//! REFERENCE: FLEXPART 11.2 `timemanager_mod.f90`, `timemanager`, loop from line 187.
//!
//! Operator order of one step:
//!
//! | Original | Candidate |
//! | --- | --- |
//! | `getfields` (217), PBL fields at the source times | release |
//! | `wetdepo` (244) | surface fields at the step time, PBL diagnosis |
//! | `convmix`, backward only (259) | resident Petterssen advection |
//! | `releaseparticles` (353) | turbulence |
//! | `convmix`, forward only (369) | dry deposition |
//! | `output_conc` (398) | wet deposition |
//! | `advance` for each particle (516) | decay |
//! | `drydepo_massloss` with decay (589) | mass ledger, compaction |
//! | termination by mass and age | output sampling on request |
//!
//! The comment at line 191 of the original still says that wet deposition comes before the new
//! fields; the calls do not. `advance` mixes turbulence and mean wind in one particle loop. The
//! candidate runs one operator after the other for all particles.
//!
//! Differences and owners: wet deposition position #34, decay coupling #37 and #39, sampling
//! position and weights #41, convection #25. Runs with a mass ledger reject active deposition.
//!
//! It also provides a backward-mode MVP (`ldirect = -1` equivalent) used for
//! receptor-driven source attribution (B-01).
//!
//! ## Assumptions
//! - CBL-specific turbulence branch is not orchestrated yet.
//! - PBL profile cues are not temporally interpolated in this baseline; IO-05 is
//!   driven from interpolated surface fields only.
//! - Deposition forcing vectors are caller-provided per timestep.
//! - Backward mode currently reverses deterministic advection time direction,
//!   while keeping turbulence and deposition dispatch in forward-sign `dt`.
//!   This simplification is intentional for B-01 MVP and documented in the
//!   backward API docs below.

mod backward;
pub mod cohort_plan;
pub mod cohorts;
mod config;
mod error;
mod forcing;
mod forward;
#[cfg(test)]
pub(crate) use forward::{
    LedgerFault, ALL_SUMS, EXIT_SUM, FLAGS_WORD, MASS_WORD, TEST_LEDGER_FAULT, TEST_MISSING_AUDIT,
    TEST_WITHOUT_DENSITY,
};
mod meteorology;
mod options;
mod reports;
mod sampling_order;
pub(crate) mod settling;
mod time;
mod turbulence;
pub use settling::TransportSettlingConfig;
#[cfg(test)]
pub(crate) use turbulence::TEST_STEP_GRID_VALUE;

pub use backward::BackwardTimeLoopDriver;
pub use config::{
    BackwardReceptorConfig, BackwardSourceCollection, BackwardSourceRegionConfig,
    BackwardTimeLoopConfig, ForwardDepositionOperators, ForwardSpatialSortConfig,
    ForwardTimeLoopConfig, ForwardTimeLoopMode, ForwardXDisplacementScaling, TimeDirection,
};
pub use error::TimeLoopError;
pub use forcing::{ForwardStepForcing, ParticleForcingField};
pub use forward::{
    FieldRange, ForwardFieldSample, ForwardInputObservation, ForwardInputObserver,
    ForwardLaneObservation, ForwardTimeLoopDriver, ForwardWeatherObservation, ProvisionalOutput,
};
#[cfg(any(test, feature = "timestep-diagnostic-630"))]
pub use forward::{LocalStepInterval, LocalStepLane};
pub use meteorology::{
    CanonicalMeteorologyBracket, CanonicalMeteorologyIdentity, CanonicalMeteorologyResources,
    CanonicalMeteorologySlot, CanonicalMeteorologyStepTimes, ForwardStepMeteorology,
    MetTimeBracket, PreparedCanonicalMeteorology, CANONICAL_WIND_FIELDS,
};
pub use reports::{BackwardStepReport, ForwardStepReport, StepTimingReport};
pub use sampling_order::{TransportRunFacts, TransportSamplingOrder};

#[cfg(test)]
mod tests;
