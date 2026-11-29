//! Canonical schema identity and shared fail-closed boundary errors.

use super::{FieldId, TerrainFollowingComponent};
use serde::{Deserialize, Serialize};
use thiserror::Error;

/// Stable canonical meteorology schema id.
pub const SCHEMA_ID: &str = "flexpart-gpu.canonical-meteorology";
/// Current canonical meteorology schema version.
pub const SCHEMA_VERSION: u32 = 2;
/// Original canonical schema version used by existing provider snapshots.
pub const SCHEMA_V1: u32 = 1;
/// Identifies the canonical meteorology schema accepted by consumers.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct SchemaIdentity {
    pub id: String,
    pub version: u32,
}

impl Default for SchemaIdentity {
    fn default() -> Self {
        Self {
            id: SCHEMA_ID.to_string(),
            version: SCHEMA_VERSION,
        }
    }
}

impl SchemaIdentity {
    /// Identify a legacy snapshot that still writes the schema-v1 contract.
    #[must_use]
    pub fn v1() -> Self {
        Self {
            version: SCHEMA_V1,
            ..Self::default()
        }
    }
}
/// Preserves the shared fail-closed errors of canonical snapshot validation.
#[derive(Debug, Error, PartialEq, Eq)]
pub enum ContractError {
    #[error("unsupported canonical meteorology schema")]
    UnsupportedSchema,
    #[error("invalid horizontal grid")]
    InvalidHorizontalGrid,
    #[error("invalid vertical coordinate")]
    InvalidVerticalCoordinate,
    #[error("height-based terrain-following coordinates require schema v2")]
    TerrainFollowingRequiresSchemaV2,
    #[error("missing height-based terrain-following geometry")]
    MissingTerrainFollowingGeometry,
    #[error("terrain-following geometry requires its own coordinate kind")]
    UnexpectedTerrainFollowingGeometry,
    #[error("terrain-following heights require an above-mean-sea-level reference")]
    InvalidTerrainFollowingReference,
    #[error("legacy profiles or hybrid metadata conflict with terrain-following coordinates")]
    ConflictingTerrainFollowingCoordinates,
    #[error("terrain-following geometry needs at least two half levels")]
    InvalidHalfLevelCount,
    #[error("invalid shape or axis order for terrain-following {0:?}")]
    TerrainFollowingShape(TerrainFollowingComponent),
    #[error("invalid staggering for terrain-following {0:?}")]
    TerrainFollowingStaggering(TerrainFollowingComponent),
    #[error("invalid unit for terrain-following {0:?}")]
    TerrainFollowingUnit(TerrainFollowingComponent),
    #[error("invalid time metadata for terrain-following {0:?}")]
    TerrainFollowingTime(TerrainFollowingComponent),
    #[error("invalid value count for terrain-following {0:?}")]
    TerrainFollowingValueCount(TerrainFollowingComponent),
    #[error("non-finite value in terrain-following {0:?}")]
    TerrainFollowingNonFinite(TerrainFollowingComponent),
    #[error("invalid vertical-grid identity for terrain-following {0:?}")]
    InvalidVerticalGridIdentity(TerrainFollowingComponent),
    #[error("half-level heights and model-level pressure name different vertical grids")]
    InconsistentVerticalGridIdentity,
    #[error(
        "half-level heights are not strictly ordered in column {column} at half level {level}"
    )]
    NonMonotonicHalfLevelHeights { column: usize, level: usize },
    #[error("surface half-level height differs from orography in column {column}")]
    HalfLevelOrographyMismatch { column: usize },
    #[error("model-level pressure is not positive in column {column} at level {level}")]
    NonPositiveModelLevelPressure { column: usize, level: usize },
    #[error("model-level pressure is not strictly ordered in column {column} at level {level}")]
    NonMonotonicModelLevelPressure { column: usize, level: usize },
    #[error("lowest model-level pressure must be below surface pressure in column {column}")]
    ModelLevelPressureAtOrAboveSurface { column: usize },
    #[error("terrain-following pressure conflicts with a standalone pressure field")]
    ConflictingTerrainFollowingPressure,
    #[error("duplicate field {0:?}")]
    DuplicateField(FieldId),
    #[error("missing required field {0:?}")]
    MissingRequiredField(FieldId),
    #[error("unit mismatch for {0:?}")]
    UnitMismatch(FieldId),
    #[error("sign mismatch for {0:?}")]
    SignMismatch(FieldId),
    #[error("invalid staggering for {0:?}")]
    InvalidStaggering(FieldId),
    #[error("shape or axis mismatch for {0:?}")]
    ShapeMismatch(FieldId),
    #[error("value count mismatch for {0:?}")]
    ValueCountMismatch(FieldId),
    #[error("non-finite value in {0:?}")]
    NonFiniteValue(FieldId),
    #[error("invalid temporal metadata for {0:?}")]
    InvalidTemporalMetadata(FieldId),
    #[error("dynamic field {0:?} does not share the snapshot validity time/calendar")]
    InconsistentSnapshotTime(FieldId),
    #[error("invalid value domain for {0:?}")]
    InvalidValueDomain(FieldId),
    /// The optional source-quantization record is malformed (#219).
    #[error("malformed source-quantization provenance for {0:?}")]
    InvalidSourceQuantization(FieldId),
}
