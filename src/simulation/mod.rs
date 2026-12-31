//! Simulation orchestration modules.
//!
//! The integration layer wires already-implemented kernels and physics helpers
//! into end-to-end timestep workflows.

pub mod timeloop;
pub mod weather;

pub use timeloop::{cohort_plan, cohorts};
pub use timeloop::{
    BackwardReceptorConfig, BackwardSourceCollection, BackwardSourceRegionConfig,
    BackwardStepReport, BackwardTimeLoopConfig, BackwardTimeLoopDriver,
    CanonicalMeteorologyBracket, CanonicalMeteorologyIdentity, CanonicalMeteorologyResources,
    CanonicalMeteorologySlot, CanonicalMeteorologyStepTimes, FieldRange,
    ForwardDepositionOperators, ForwardFieldSample, ForwardInputObservation, ForwardInputObserver,
    ForwardLaneObservation, ForwardSpatialSortConfig, ForwardStepForcing, ForwardStepMeteorology,
    ForwardStepReport, ForwardTimeLoopConfig, ForwardTimeLoopDriver, ForwardTimeLoopMode,
    ForwardWeatherObservation, ForwardXDisplacementScaling, MetTimeBracket, ParticleForcingField,
    PreparedCanonicalMeteorology, ProvisionalOutput, StepTimingReport, TimeDirection,
    TimeLoopError, TransportRunFacts, TransportSamplingOrder, TransportSettlingConfig,
    CANONICAL_WIND_FIELDS,
};
