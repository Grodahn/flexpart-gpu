//! Produced scientific output contracts (#40, #170, #484).
//!
//! [`schema`] defines the versioned meaning of a produced concentration and
//! deposition dataset; [`geometry`] reconstructs the cell area and volume its
//! metadata declares; [`accumulation`] defines how independently executed
//! particle cohorts assemble into one such dataset without changing its
//! scientific meaning. All three are pure host-side contracts: they define and
//! audit what a produced dataset means and perform no gridding. The production
//! GPU accumulation path is owned by #41, serialization by #42, and the
//! requested output grid and window by the #51 validation-case manifest.

pub mod accumulation;
mod dyadic;
pub mod geometry;
pub mod schema;

#[cfg(test)]
pub(crate) mod test_support;

pub use accumulation::{
    AccumulatedUnit, AccumulationContractRef, AccumulationEnvelope, AccumulationError,
    AccumulationKey, AccumulationLaneRef, AccumulationRole, CohortAccumulator,
    DeviceAccumulatorLane, FixedPointFormat, ParticleContributionLimits, PopulationAccumulator,
    ACCUMULATION_CONTRACT_VERSION, ACCUMULATOR_LANE_WORDS, ACCUMULATOR_WIDTH_BITS,
    DEVICE_ATOMIC_WIDTH_BITS, FAULT_NEGATIVE, FAULT_NONE, FAULT_NONFINITE, FAULT_OVERFLOW,
    FAULT_RANGE, LEGACY_ACCUMULATION_CONTRACT_VERSION, MAX_ADMITTED_CELL_QUANTA,
    MAX_SCALE_EXPONENT_BITS,
};
pub use geometry::{cell_area_m2, cell_volume_m3, layer_center_m, FLEXPART_EARTH_RADIUS_M};
pub use schema::{
    CellReference, DepositedFieldTimeReference, DomainCoverage, HorizontalCoordinateReference,
    LongitudeConvention, MeteorologyProvenance, OutputAxis, OutputDimension, OutputGridGeometry,
    OutputMode, OutputProvenance, OutputSpecies, OutputVariable, OutputWindow, PhysicalUnit,
    ProducedQuantity, RemovalPath, RequestedOutputRef, ScientificOutputDataset,
    ScientificOutputError, ScientificOutputFields, StochasticProvenance, ValueRepresentation,
    WindowMassBalance, WindowSemantics, DERIVATION_RELATIVE_BOUND,
    GEOMETRY_RECONSTRUCTION_RELATIVE_BOUND, MASS_BALANCE_RELATIVE_CEILING,
    SCIENTIFIC_OUTPUT_SCHEMA_ID, SCIENTIFIC_OUTPUT_SCHEMA_VERSION,
};
