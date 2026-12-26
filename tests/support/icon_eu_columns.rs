//! The retained real ICON-EU columns of #231 as canonical schema-v2 snapshots.

use flexpart_gpu::meteorology::{
    Axis, Calendar, Field, FieldId, FieldTime, HorizontalGrid, HorizontalStaggering,
    LongitudeDomain, SchemaIdentity, SignConvention, Snapshot, StorageOrder, TemporalKind,
    TerrainFollowingGeometry, TerrainFollowingVolume, Unit, VerticalCoordinate,
    VerticalCoordinateKind, VerticalOrdering, VerticalReference, VerticalStaggering,
};
use serde::Deserialize;

pub const VERTICAL_GRID_ID: &str = "f4e27f3af03da229299dca84d11c2e40";
pub const HALF_LEVELS: usize = 75;
const ICON_GRID_SPACING_DEGREES: f64 = 0.0625;
const ICON_VALID_TIME_EPOCH_SECONDS: i64 = 1_793_664_000; // 2026-11-03 00:00 UTC

/// The source values that the coordinate contract needs, as decoded.
#[derive(Deserialize)]
pub struct SourceColumn {
    pub lon_deg: f64,
    pub lat_deg: f64,
    pub p_pa: Vec<f64>,
    pub hhl_m: Vec<f64>,
    pub hsurf_m: f32,
    pub ps_pa: f32,
}

fn time(kind: TemporalKind) -> FieldTime {
    FieldTime {
        calendar: Calendar::Gregorian,
        kind,
        valid_time_epoch_seconds: ICON_VALID_TIME_EPOCH_SECONDS,
        interval_start_epoch_seconds: None,
        interval_end_epoch_seconds: None,
        accumulation: None,
    }
}

fn volume(
    values: &[f64],
    unit: Unit,
    vertical_staggering: VerticalStaggering,
    kind: TemporalKind,
    vertical_grid_id: &str,
) -> TerrainFollowingVolume {
    TerrainFollowingVolume {
        shape: [1, 1, values.len()],
        axis_order: [Axis::X, Axis::Y, Axis::Z],
        storage_order: StorageOrder::XFastest,
        unit,
        horizontal_staggering: HorizontalStaggering::CellCenter,
        vertical_staggering,
        time: time(kind),
        vertical_grid_id: vertical_grid_id.to_owned(),
        values: values.to_vec(),
    }
}

fn surface(id: FieldId, value: f32, unit: Unit, sign: SignConvention, kind: TemporalKind) -> Field {
    Field {
        id,
        shape: vec![1, 1],
        axis_order: vec![Axis::X, Axis::Y],
        storage_order: StorageOrder::XFastest,
        unit,
        sign,
        horizontal_staggering: HorizontalStaggering::CellCenter,
        vertical_staggering: VerticalStaggering::NotApplicable,
        time: time(kind),
        values: vec![value],
        source_quantization: None,
    }
}

/// One retained column as a schema-v2 snapshot, with the decoded values unchanged.
pub fn snapshot(column: &SourceColumn, height_grid: &str, pressure_grid: &str) -> Snapshot {
    Snapshot {
        schema: SchemaIdentity::default(),
        horizontal_grid: HorizontalGrid {
            nx: 1,
            ny: 1,
            xlon0_deg: column.lon_deg,
            ylat0_deg: column.lat_deg,
            dx_deg: ICON_GRID_SPACING_DEGREES,
            dy_deg: ICON_GRID_SPACING_DEGREES,
            longitude_domain: LongitudeDomain::Minus180To180,
        },
        vertical_coordinate: VerticalCoordinate {
            kind: VerticalCoordinateKind::HeightBasedTerrainFollowing,
            reference: VerticalReference::AboveMeanSeaLevel,
            ordering: VerticalOrdering::Decreasing,
            level_values: Vec::new(),
            interface_values: None,
            hybrid_a_interface_pa: None,
            hybrid_b_interface: None,
            reference_surface_pressure_pa: None,
            surface_pressure_dependency: None,
            terrain_following: Some(TerrainFollowingGeometry {
                half_level_count: HALF_LEVELS,
                half_level_height: volume(
                    &column.hhl_m,
                    Unit::Meter,
                    VerticalStaggering::LevelInterface,
                    TemporalKind::Static,
                    height_grid,
                ),
                model_level_pressure: volume(
                    &column.p_pa,
                    Unit::Pascal,
                    VerticalStaggering::LevelCenter,
                    TemporalKind::Instantaneous,
                    pressure_grid,
                ),
            }),
        },
        fields: vec![
            surface(
                FieldId::Orography,
                column.hsurf_m,
                Unit::Meter,
                SignConvention::SignedScalar,
                TemporalKind::Static,
            ),
            surface(
                FieldId::SurfacePressure,
                column.ps_pa,
                Unit::Pascal,
                SignConvention::NonNegative,
                TemporalKind::Instantaneous,
            ),
        ],
    }
}
