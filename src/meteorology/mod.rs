//! Stable provider-independent canonical meteorology facade.
//!
//! Provider/file adapters normalize into these types before validation. Physics
//! consumers use this boundary without provider names or implicit unit/sign rules.
//!
//! Private metadata owners define schema/fields, source grids/coordinates/times
//! and snapshot validation. Public domain modules retain their established
//! sampling, accumulated-interval and derived-runtime-geometry contracts.

mod content_identity;
mod coordinate;
mod field;
mod grid;
mod identity;
mod quantization;
mod schema;
mod snapshot;
mod terrain_following;
mod time;

pub mod accumulation;
pub mod horizontal;
pub mod temporal;
pub mod vertical;
pub mod vertical_sampling;

pub use content_identity::{CanonicalContent, ContentIdentityError, ContentIdentityScheme};
pub use coordinate::{
    VerticalCoordinate, VerticalCoordinateKind, VerticalOrdering, VerticalReference,
    VerticalStaggering,
};
pub use field::{
    Axis, Field, FieldId, FieldSpec, HorizontalStaggering, RequirementSet, Requirements,
    SignConvention, StorageOrder, TemporalPolicy, Unit, FIELD_SPECS, FLEXPART_LAND_USE_CLASS_COUNT,
};
pub use grid::{HorizontalGrid, LongitudeDomain};
pub(crate) use identity::snapshot_sha256;
#[cfg(test)]
pub(crate) use identity::tests::hashes_during;
pub use identity::{IdentifiedSnapshot, SnapshotRef, SnapshotSource};
pub use quantization::{
    Grib2ComponentProvenance, GribMessageQuantization, GribPackingProvenance, IconEuComponentSum,
    SourceQuantization, CANONICAL_KG_PER_SQUARE_METER_PER_METRE, CONVECTIVE_PRECIPITATION_PARAM_ID,
    F64_DECODE_UNIT_SCALE_THEN_F32_NEAREST, GRIB1_GRID_SIMPLE_ENCODING,
    LARGE_SCALE_PRECIPITATION_PARAM_ID, MARS_CLASS_OPERATIONAL, SOURCE_UNIT_METRE,
};
pub use schema::{ContractError, SchemaIdentity, SCHEMA_ID, SCHEMA_V1, SCHEMA_VERSION};
#[cfg(test)]
pub(crate) use snapshot::tests::validations_during;
pub use snapshot::{Provenance, Snapshot};
#[cfg(test)]
pub(crate) use temporal::tests::scans_during;
pub use terrain_following::{
    TerrainFollowingComponent, TerrainFollowingGeometry, TerrainFollowingVolume,
};
pub use time::{Accumulation, Calendar, FieldTime, TemporalKind};
