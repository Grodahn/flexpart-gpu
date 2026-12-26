//! Storage order, column independence and binary32 limits of provider half-level geometry (#243).
//!
//! The real ICON-EU columns are compared in `tests/icon_eu_vertical_geometry.rs`.

use super::super::super::{
    Axis, HorizontalStaggering, Snapshot, StorageOrder, TemporalKind, TerrainFollowingGeometry,
    TerrainFollowingVolume, Unit, VerticalCoordinate, VerticalCoordinateKind, VerticalReference,
    VerticalStaggering,
};
use super::super::reconstruct_vertical_geometry;
use super::super::test_support::hybrid_snapshot;
use super::*;

const NX: usize = 2;
const NY: usize = 3;
/// Height of the interfaces above the terrain \[m\], from the surface to the top.
const INTERFACES_AGL_M: [f64; 4] = [0.0, 20.0, 80.0, 1_000.0];
/// Model-level pressure relative to surface pressure, from the surface to the top.
const PRESSURE_FACTORS: [f64; 3] = [0.99, 0.95, 0.9];

fn terrain_m(column: usize) -> f32 {
    [250.5, -20.0, 0.0, 1_943.5, -414.0, 3.25][column]
}

fn surface_pressure_pa(column: usize) -> f32 {
    [
        98_000.0, 101_500.0, 101_300.0, 80_000.0, 106_000.0, 101_200.0,
    ][column]
}

/// Six different columns. `from_surface(column, step)` supplies one volume bottom-up.
fn volume(
    ordering: VerticalOrdering,
    levels: usize,
    from_surface: impl Fn(usize, usize) -> f64,
) -> Vec<f64> {
    let mut planes: Vec<Vec<f64>> = (0..levels)
        .map(|step| {
            (0..NX * NY)
                .map(|column| from_surface(column, step))
                .collect()
        })
        .collect();
    if ordering == VerticalOrdering::Decreasing {
        planes.reverse();
    }
    planes.concat()
}

fn terrain_following_snapshot(ordering: VerticalOrdering) -> Snapshot {
    let mut snapshot = hybrid_snapshot(VerticalOrdering::Increasing);
    snapshot.horizontal_grid.nx = NX;
    snapshot.horizontal_grid.ny = NY;
    for field in &mut snapshot.fields {
        field.shape = vec![NX, NY];
        field.values = (0..NX * NY)
            .map(match field.id {
                FieldId::Orography => terrain_m,
                _ => surface_pressure_pa,
            })
            .collect();
    }
    let source = |kind, unit, vertical_staggering, values: Vec<f64>| {
        let mut time = snapshot.fields[0].time.clone();
        time.kind = kind;
        TerrainFollowingVolume {
            shape: [NX, NY, values.len() / (NX * NY)],
            axis_order: [Axis::X, Axis::Y, Axis::Z],
            storage_order: StorageOrder::XFastest,
            unit,
            horizontal_staggering: HorizontalStaggering::CellCenter,
            vertical_staggering,
            time,
            vertical_grid_id: "f".repeat(32),
            values,
        }
    };
    let terrain_following = TerrainFollowingGeometry {
        half_level_count: INTERFACES_AGL_M.len(),
        half_level_height: source(
            TemporalKind::Static,
            Unit::Meter,
            VerticalStaggering::LevelInterface,
            volume(ordering, INTERFACES_AGL_M.len(), |column, step| {
                // Different layers in each column, so that a mixed-up column is visible.
                f64::from(terrain_m(column)) + INTERFACES_AGL_M[step] * (1.0 + column as f64)
            }),
        ),
        model_level_pressure: source(
            TemporalKind::Instantaneous,
            Unit::Pascal,
            VerticalStaggering::LevelCenter,
            volume(ordering, PRESSURE_FACTORS.len(), |column, step| {
                f64::from(surface_pressure_pa(column)) * PRESSURE_FACTORS[step]
            }),
        ),
    };
    snapshot.vertical_coordinate = VerticalCoordinate {
        kind: VerticalCoordinateKind::HeightBasedTerrainFollowing,
        reference: VerticalReference::AboveMeanSeaLevel,
        ordering,
        level_values: Vec::new(),
        interface_values: None,
        hybrid_a_interface_pa: None,
        hybrid_b_interface: None,
        reference_surface_pressure_pa: None,
        surface_pressure_dependency: None,
        terrain_following: Some(terrain_following),
    };
    snapshot
}

fn native(snapshot: &mut Snapshot) -> &mut TerrainFollowingGeometry {
    let native = snapshot.vertical_coordinate.terrain_following.as_mut();
    native.expect("source geometry")
}

#[test]
#[allow(clippy::cast_possible_truncation, clippy::float_cmp)] // exact storage rounding
fn test_terrain_following_keeps_every_column_in_both_storage_orders() {
    let nz = PRESSURE_FACTORS.len();
    for ordering in [VerticalOrdering::Increasing, VerticalOrdering::Decreasing] {
        let snapshot = terrain_following_snapshot(ordering);
        let geometry = reconstruct_vertical_geometry(&snapshot).expect("geometry");
        let runtime = geometry.runtime_view().expect("runtime");
        assert_eq!(runtime.dimensions(), (NX, NY, nz));
        for column in 0..NX * NY {
            let (x, y) = (column % NX, column / NX);
            let scale = 1.0 + column as f64;
            let terrain = f64::from(terrain_m(column));
            let stored = |step: usize, count: usize| match ordering {
                VerticalOrdering::Increasing => step,
                VerticalOrdering::Decreasing => count - 1 - step,
            };
            for step in 0..=nz {
                let k = stored(step, nz + 1);
                let agl = INTERFACES_AGL_M[step] * scale;
                let interface = runtime.interface_height(x, y, k).expect("interface");
                assert_eq!(
                    [interface.height_agl_m, interface.height_asl_m],
                    [agl as f32, (terrain + agl) as f32]
                );
                let pressure = runtime.interface_pressure_pa(x, y, k);
                if step == 0 {
                    assert_eq!(pressure, Ok(surface_pressure_pa(column)));
                } else {
                    assert_eq!(
                        pressure,
                        Err(VerticalTransformError::UnsupportedInterfacePressure {
                            x,
                            y,
                            interface: k,
                            surface_interface: stored(0, nz + 1),
                        })
                    );
                }
            }
            for step in 0..nz {
                let level = runtime.level(x, y, stored(step, nz)).expect("level");
                let agl = INTERFACES_AGL_M[step].midpoint(INTERFACES_AGL_M[step + 1]) * scale;
                let pressure = f64::from(surface_pressure_pa(column)) * PRESSURE_FACTORS[step];
                assert_eq!(
                    [level.height_agl_m, level.height_asl_m, level.pressure_pa],
                    [agl as f32, (terrain + agl) as f32, pressure as f32]
                );
            }
        }
    }
}

#[test]
fn test_terrain_following_result_does_not_depend_on_the_workers() {
    let snapshot = terrain_following_snapshot(VerticalOrdering::Decreasing);
    let one = reconstruct_vertical_geometry(&snapshot).expect("geometry");
    for count in [2, 3, 8] {
        let workers = GeometryWorkers::new(count).expect("count").on_any_grid();
        assert_eq!(
            derive_terrain_following_geometry(&snapshot, workers).as_ref(),
            Ok(&one)
        );
    }
}

/// The source is valid in binary64, but two of its interfaces are one binary32 height.
#[test]
fn test_terrain_following_rejects_heights_that_collapse_in_storage() {
    let mut snapshot = terrain_following_snapshot(VerticalOrdering::Increasing);
    let heights = &mut native(&mut snapshot).half_level_height.values;
    heights[3 * NX * NY] = heights[2 * NX * NY] + 1.0e-9;
    assert!(matches!(
        reconstruct_vertical_geometry(&snapshot),
        Err(VerticalTransformError::InvalidHeightColumn {
            x: 0,
            y: 0,
            z: 3,
            ..
        })
    ));
}

#[test]
fn test_terrain_following_rejects_values_outside_of_the_storage() {
    let mut snapshot = terrain_following_snapshot(VerticalOrdering::Increasing);
    native(&mut snapshot).half_level_height.values[3 * NX * NY + 1] = 1.0e39;
    assert!(matches!(
        reconstruct_vertical_geometry(&snapshot),
        Err(VerticalTransformError::InvalidAbsoluteHeight {
            x: 1,
            y: 0,
            z: 3,
            ..
        })
    ));

    // Below surface pressure in binary64, equal to it in binary32.
    let mut snapshot = terrain_following_snapshot(VerticalOrdering::Increasing);
    native(&mut snapshot).model_level_pressure.values[0] =
        f64::from(surface_pressure_pa(0)) - 1.0e-9;
    assert_eq!(
        reconstruct_vertical_geometry(&snapshot),
        Err(VerticalTransformError::InvalidPressureColumn {
            x: 0,
            y: 0,
            index: 0
        })
    );
}

#[test]
fn test_terrain_following_view_rejects_a_damaged_surface_pressure() {
    let snapshot = terrain_following_snapshot(VerticalOrdering::Decreasing);
    let mut geometry = reconstruct_vertical_geometry(&snapshot).expect("geometry");
    let InterfacePressure::SurfaceOnly {
        surface_pressure_pa,
        ..
    } = &mut geometry.interface_pressure_pa
    else {
        panic!("this coordinate has surface pressure only");
    };
    surface_pressure_pa.pop();
    assert!(matches!(
        geometry.runtime_view(),
        Err(VerticalTransformError::RuntimeShapeMismatch {
            field: "interface_pressure_pa",
            expected: 6,
            actual: 5,
        })
    ));
}
