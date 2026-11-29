//! Schema-v2 source geometry for columns with explicit half-level heights.

use super::{
    Axis, ContractError, Field, FieldId, FieldTime, HorizontalGrid, HorizontalStaggering,
    StorageOrder, TemporalKind, Unit, VerticalOrdering, VerticalStaggering,
};
use serde::{Deserialize, Serialize};

/// Identifies the source volume named by a geometry validation error.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TerrainFollowingComponent {
    HalfLevelHeight,
    ModelLevelPressure,
}

/// Preserves the source heights and pressures on one terrain-following vertical grid.
///
/// The bound surface fields are canonical orography and surface pressure on the
/// same horizontal grid. The parent coordinate supplies the datum and level order.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct TerrainFollowingGeometry {
    /// Number of native interfaces, including the top and surface.
    pub half_level_count: usize,
    /// Static half-level heights in meters above mean sea level.
    pub half_level_height: TerrainFollowingVolume,
    /// Instantaneous pressure in pascals at the centers of the native layers.
    pub model_level_pressure: TerrainFollowingVolume,
}

/// Carries an X-fastest source volume in double precision to preserve decoded values.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct TerrainFollowingVolume {
    /// Shape in X, Y, Z order.
    pub shape: [usize; 3],
    pub axis_order: [Axis; 3],
    pub storage_order: StorageOrder,
    pub unit: Unit,
    pub horizontal_staggering: HorizontalStaggering,
    pub vertical_staggering: VerticalStaggering,
    pub time: FieldTime,
    /// Provider vertical-grid UUID as 32 lowercase hexadecimal digits.
    pub vertical_grid_id: String,
    /// Original decoded values in native level order.
    pub values: Vec<f64>,
}

impl TerrainFollowingGeometry {
    pub(super) fn validate_volumes(&self, grid: &HorizontalGrid) -> Result<(), ContractError> {
        if self.half_level_count < 2 {
            return Err(ContractError::InvalidHalfLevelCount);
        }
        self.half_level_height.validate(
            TerrainFollowingComponent::HalfLevelHeight,
            [grid.nx, grid.ny, self.half_level_count],
        )?;
        self.model_level_pressure.validate(
            TerrainFollowingComponent::ModelLevelPressure,
            [grid.nx, grid.ny, self.half_level_count - 1],
        )?;
        if self.half_level_height.vertical_grid_id != self.model_level_pressure.vertical_grid_id {
            return Err(ContractError::InconsistentVerticalGridIdentity);
        }
        Ok(())
    }

    // Called after both the volumes and the bound canonical fields pass layout validation.
    #[allow(clippy::float_cmp)] // Exact equality is the #231 surface identity.
    pub(super) fn validate_columns(
        &self,
        ordering: VerticalOrdering,
        orography: &Field,
        surface_pressure: &Field,
    ) -> Result<(), ContractError> {
        let pressure_time = &self.model_level_pressure.time;
        let surface_time = &surface_pressure.time;
        if pressure_time.calendar != surface_time.calendar
            || pressure_time.valid_time_epoch_seconds != surface_time.valid_time_epoch_seconds
        {
            return Err(ContractError::InconsistentSnapshotTime(FieldId::Pressure));
        }

        let horizontal_count = orography.values.len();
        let heights = self.half_level_height.values.chunks_exact(horizontal_count);
        let pressure = self
            .model_level_pressure
            .values
            .chunks_exact(horizontal_count);
        for (level, (first_plane, next_plane)) in
            heights.clone().zip(heights.clone().skip(1)).enumerate()
        {
            for (column, (&first, &second)) in first_plane.iter().zip(next_plane).enumerate() {
                if !ordered(first, second, ordering) {
                    return Err(ContractError::NonMonotonicHalfLevelHeights {
                        column,
                        level: level + 1,
                    });
                }
            }
        }
        for (level, plane) in pressure.clone().enumerate() {
            for (column, &value) in plane.iter().enumerate() {
                if value <= 0.0 {
                    return Err(ContractError::NonPositiveModelLevelPressure { column, level });
                }
            }
        }
        for (level, (first_plane, next)) in
            pressure.clone().zip(pressure.clone().skip(1)).enumerate()
        {
            for (column, (&first, &second)) in first_plane.iter().zip(next).enumerate() {
                if !ordered(second, first, ordering) {
                    return Err(ContractError::NonMonotonicModelLevelPressure {
                        column,
                        level: level + 1,
                    });
                }
            }
        }
        let surface_height = surface_plane(heights, ordering);
        let lowest_pressure = surface_plane(pressure, ordering);
        for (column, ((&height, &terrain), (&pressure, &surface))) in surface_height
            .iter()
            .zip(&orography.values)
            .zip(lowest_pressure.iter().zip(&surface_pressure.values))
            .enumerate()
        {
            if height != f64::from(terrain) {
                return Err(ContractError::HalfLevelOrographyMismatch { column });
            }
            if pressure >= f64::from(surface) {
                return Err(ContractError::ModelLevelPressureAtOrAboveSurface { column });
            }
        }
        Ok(())
    }
}

impl TerrainFollowingVolume {
    fn validate(
        &self,
        component: TerrainFollowingComponent,
        shape: [usize; 3],
    ) -> Result<(), ContractError> {
        let (unit, staggering, time_kind) = match component {
            TerrainFollowingComponent::HalfLevelHeight => (
                Unit::Meter,
                VerticalStaggering::LevelInterface,
                TemporalKind::Static,
            ),
            TerrainFollowingComponent::ModelLevelPressure => (
                Unit::Pascal,
                VerticalStaggering::LevelCenter,
                TemporalKind::Instantaneous,
            ),
        };
        if self.unit != unit {
            return Err(ContractError::TerrainFollowingUnit(component));
        }
        if self.vertical_staggering != staggering
            || self.horizontal_staggering != HorizontalStaggering::CellCenter
        {
            return Err(ContractError::TerrainFollowingStaggering(component));
        }
        if self.shape != shape || self.axis_order != [Axis::X, Axis::Y, Axis::Z] {
            return Err(ContractError::TerrainFollowingShape(component));
        }
        let count = shape
            .into_iter()
            .try_fold(1_usize, usize::checked_mul)
            .ok_or(ContractError::TerrainFollowingShape(component))?;
        if self.values.len() != count {
            return Err(ContractError::TerrainFollowingValueCount(component));
        }
        if self.values.iter().any(|value| !value.is_finite()) {
            return Err(ContractError::TerrainFollowingNonFinite(component));
        }
        if self.time.kind != time_kind
            || self.time.interval_start_epoch_seconds.is_some()
            || self.time.interval_end_epoch_seconds.is_some()
            || self.time.accumulation.is_some()
        {
            return Err(ContractError::TerrainFollowingTime(component));
        }
        let identity = self.vertical_grid_id.as_bytes();
        if identity.len() != 32
            || !identity
                .iter()
                .all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f'))
            || identity.iter().all(|byte| *byte == b'0')
        {
            return Err(ContractError::InvalidVerticalGridIdentity(component));
        }
        Ok(())
    }
}

fn ordered(first: f64, second: f64, ordering: VerticalOrdering) -> bool {
    match ordering {
        VerticalOrdering::Increasing => first < second,
        VerticalOrdering::Decreasing => first > second,
    }
}

fn surface_plane(
    mut planes: std::slice::ChunksExact<'_, f64>,
    ordering: VerticalOrdering,
) -> &[f64] {
    match ordering {
        VerticalOrdering::Increasing => planes.next(),
        VerticalOrdering::Decreasing => planes.next_back(),
    }
    .expect("validated volumes have at least one level")
}
