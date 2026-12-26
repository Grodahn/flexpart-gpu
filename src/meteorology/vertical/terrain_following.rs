//! Runtime geometry of schema-v2 columns with explicit half-level heights (#243).
//!
//! The provider heights are the coordinate, so nothing is integrated or reconstructed here. The
//! only transformations are those of the ICON-EU decision (#231, `docs/research/icon-eu-vertical-231.md`):
//!
//! * terrain ASL = `orography`, which equals the surface half level exactly;
//! * interface ASL = half-level height, AGL = half-level height - terrain;
//! * model-level ASL = mean of the two bounding half levels (ICON release-2024.10-public
//!   `mo_vertical_grid.f90:170-174`), AGL = ASL - terrain;
//! * model-level pressure = provider full-level pressure, surface interface pressure =
//!   `surface_pressure`. Interior and top interface pressure does not exist (#242).
//!
//! FLEXPART 11.2 has no counterpart for this coordinate. Its hypsometric integration and its
//! `wzlev` construction (`verttransform_mod.f90:2018-2050`) were rejected in #231 and are not used.
//!
//! The source volumes are binary64. Every result is calculated in binary64 and rounded once for
//! the binary32 runtime storage.

use super::super::{FieldId, Requirements, SnapshotSource, VerticalOrdering};
use super::layout::{field_values, interface_offset, surface_offset, volume_offset};
use super::runtime::InterfacePressure;
use super::workers::for_each_column;
use super::{
    GeometryWorkers, VerticalTransformError, VerticalTransformProvenance, VerticalTransformResult,
};
use std::collections::BTreeSet;

/// Derive heights, terrain and the admitted pressures of a height-based terrain-following snapshot.
///
/// Storage order and all levels are kept. The schema-v2 contract has already required the exact
/// surface identity and strictly ordered columns. This function rejects columns whose order does
/// not survive the binary32 storage.
#[allow(clippy::needless_pass_by_value)] // every source is a reference
pub(super) fn derive_terrain_following_geometry<'a>(
    source: impl SnapshotSource<'a>,
    workers: GeometryWorkers,
) -> Result<VerticalTransformResult, VerticalTransformError> {
    // Orography and surface pressure are mandatory for this coordinate kind itself.
    source.require_valid(&Requirements {
        required_fields: BTreeSet::new(),
    })?;
    let snapshot = source.snapshot();
    let native = snapshot
        .vertical_coordinate
        .terrain_following
        .as_ref()
        .ok_or(VerticalTransformError::UnsupportedVerticalCoordinate)?;
    let terrain = field_values(snapshot, FieldId::Orography)?;
    let surface_pressure = field_values(snapshot, FieldId::SurfacePressure)?;
    let half_level_height = native.half_level_height.values.as_slice();
    let source_pressure = native.model_level_pressure.values.as_slice();

    let nx = snapshot.horizontal_grid.nx;
    let ny = snapshot.horizontal_grid.ny;
    let nz = native.half_level_count - 1;
    let ordering = snapshot.vertical_coordinate.ordering;
    let mut level_pressure_pa = vec![0.0_f32; source_pressure.len()];
    let mut height_agl_m = vec![0.0_f32; source_pressure.len()];
    let mut height_asl_m = vec![0.0_f32; source_pressure.len()];
    let mut interface_height_agl_m = vec![0.0_f32; half_level_height.len()];
    let mut interface_height_asl_m = vec![0.0_f32; half_level_height.len()];

    for_each_column(
        workers,
        [nx, ny, nz],
        [
            &mut level_pressure_pa,
            &mut height_agl_m,
            &mut height_asl_m,
            &mut interface_height_agl_m,
            &mut interface_height_asl_m,
        ],
        |x, y, [level_pressure, level_agl, level_asl, interface_agl, interface_asl]| {
            let horizontal = surface_offset(x, y, nx);
            let terrain_asl_m = terrain[horizontal];
            let half_level = |k| half_level_height[interface_offset(x, y, k, nx, ny)];

            let mut below_agl_m = None;
            for step in 0..=nz {
                let k = index_from_surface(ordering, nz + 1, step);
                let [agl, asl] = stored_height([x, y, k], half_level(k), terrain_asl_m)?;
                require_rising([x, y, k], agl, below_agl_m.replace(agl))?;
                interface_agl.set(x, y, k, agl);
                interface_asl.set(x, y, k, asl);
            }

            let mut below_agl_m = 0.0;
            let mut below_pressure_pa = surface_pressure[horizontal];
            for step in 0..nz {
                let k = index_from_surface(ordering, nz, step);
                let mean_asl_m = half_level(k).midpoint(half_level(k + 1));
                let [agl, asl] = stored_height([x, y, k], mean_asl_m, terrain_asl_m)?;
                require_rising([x, y, k], agl, Some(below_agl_m))?;
                #[allow(clippy::cast_possible_truncation)] // the admitted storage rounding
                let pressure_pa = source_pressure[volume_offset(x, y, k, nx, ny)] as f32;
                if pressure_pa <= 0.0 || pressure_pa >= below_pressure_pa {
                    return Err(VerticalTransformError::InvalidPressureColumn { x, y, index: k });
                }
                level_agl.set(x, y, k, agl);
                level_asl.set(x, y, k, asl);
                level_pressure.set(x, y, k, pressure_pa);
                below_agl_m = agl;
                below_pressure_pa = pressure_pa;
            }
            Ok(())
        },
    )?;

    Ok(VerticalTransformResult {
        nx,
        ny,
        nz,
        interface_pressure_pa: InterfacePressure::SurfaceOnly {
            surface_interface: index_from_surface(ordering, nz + 1, 0),
            surface_pressure_pa: surface_pressure.to_vec(),
        },
        interface_height_asl_m,
        interface_height_agl_m,
        level_pressure_pa,
        terrain_asl_m: terrain.to_vec(),
        height_asl_m,
        height_agl_m,
        vertical_velocity: None,
        provenance: VerticalTransformProvenance::from_terrain_following(&source.bind()?, nz),
    })
}

/// Storage index of the entry `step` positions above the surface.
///
/// This coordinate declares the order of **heights**. The hybrid coordinate declares the order of
/// pressures, so its traversal in `layout` has the opposite direction for the same `ordering`.
const fn index_from_surface(ordering: VerticalOrdering, count: usize, step: usize) -> usize {
    match ordering {
        VerticalOrdering::Increasing => step,
        VerticalOrdering::Decreasing => count - 1 - step,
    }
}

/// Round `[AGL, ASL]` of one height once each. AGL is not derived from the rounded ASL value.
#[allow(clippy::cast_possible_truncation)] // the admitted storage rounding
fn stored_height(
    [x, y, z]: [usize; 3],
    height_asl_m: f64,
    terrain_asl_m: f32,
) -> Result<[f32; 2], VerticalTransformError> {
    let stored = [
        (height_asl_m - f64::from(terrain_asl_m)) as f32,
        height_asl_m as f32,
    ];
    if stored.iter().any(|height| !height.is_finite()) {
        return Err(VerticalTransformError::InvalidAbsoluteHeight {
            x,
            y,
            z,
            height_asl_m: stored[1],
            terrain_asl_m,
        });
    }
    Ok(stored)
}

/// Consumers need strictly rising heights, also after the storage rounding.
fn require_rising(
    [x, y, z]: [usize; 3],
    height_agl_m: f32,
    below_agl_m: Option<f32>,
) -> Result<(), VerticalTransformError> {
    if below_agl_m.is_some_and(|below| height_agl_m <= below) {
        return Err(VerticalTransformError::InvalidHeightColumn {
            x,
            y,
            z,
            height_agl_m,
        });
    }
    Ok(())
}

#[cfg(test)]
#[path = "tests/terrain_following.rs"]
mod tests;
