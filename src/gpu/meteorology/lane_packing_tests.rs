//! Host lanes of the U/V and W uploads against the column order that defined them (#571).
//! No adapter. The lanes are the uploaded bytes and the content of their digests.

use super::{analytic_snapshot, native_motion, START_SECONDS};
use crate::{
    gpu::{
        meteorology::MeteorologyCompositionError, shared_height::native_center_lanes,
        shared_height_w::physical_interface_lanes, vertical::physical_model_column_from_runtime,
    },
    meteorology::{
        vertical::{
            reconstruct_vertical_geometry_with_motion, NativeVerticalMotion,
            VerticalTransformResult,
        },
        Field, FieldId, Snapshot, VerticalOrdering,
    },
};

type Lanes<const N: usize> = Result<Vec<[u32; N]>, String>;
const COLUMNS: usize = 32;
const LEVELS: usize = 3;

fn field(snapshot: &Snapshot, id: FieldId) -> &Field {
    let field = snapshot.fields.iter().find(|field| field.id == id);
    field.expect("field")
}

fn values_mut(snapshot: &mut Snapshot, id: FieldId) -> &mut Vec<f32> {
    let field = snapshot.fields.iter_mut().find(|field| field.id == id);
    &mut field.expect("field").values
}

/// Repeatable values in [-1, 1) that differ in every cell and use all mantissa bits.
fn noise(state: &mut u32) -> f32 {
    *state ^= *state << 13;
    *state ^= *state >> 17;
    *state ^= *state << 5;
    (*state >> 8) as f32 / 8_388_608.0 - 1.0
}

/// An analysis in which no two columns and no two levels are equal.
fn analysis() -> (Snapshot, NativeVerticalMotion) {
    let mut snapshot = analytic_snapshot(START_SECONDS, true);
    let mut state = 0x9E37_79B9;
    for (id, scale) in [
        (FieldId::WindU, 20.0),
        (FieldId::WindV, 20.0),
        (FieldId::WindU10m, 5.0),
        (FieldId::WindV10m, 5.0),
        (FieldId::SurfacePressure, 1_000.0),
        (FieldId::Temperature, 3.0),
    ] {
        for value in values_mut(&mut snapshot, id) {
            *value += scale * noise(&mut state);
        }
    }
    let mut motion = native_motion(&snapshot, "#571 lanes");
    for value in &mut motion.values {
        *value = noise(&mut state);
    }
    (snapshot, motion)
}

/// The same atmosphere, stored from bottom to top.
fn stored_upwards(
    snapshot: &Snapshot,
    motion: &NativeVerticalMotion,
) -> (Snapshot, NativeVerticalMotion) {
    let turn = |values: &[f32]| -> Vec<f32> {
        let planes = values.as_chunks::<COLUMNS>().0.iter().rev();
        planes.flatten().copied().collect()
    };
    let (mut snapshot, mut motion) = (snapshot.clone(), motion.clone());
    for field in &mut snapshot.fields {
        field.values = turn(&field.values);
    }
    motion.values = turn(&motion.values);
    let vertical = &mut snapshot.vertical_coordinate;
    vertical.ordering = VerticalOrdering::Decreasing;
    vertical.level_values.reverse();
    for table in [
        &mut vertical.interface_values,
        &mut vertical.hybrid_a_interface_pa,
        &mut vertical.hybrid_b_interface,
    ] {
        table.as_mut().expect("hybrid table").reverse();
    }
    (snapshot, motion)
}

fn text(error: &MeteorologyCompositionError) -> String {
    format!("{error:?}")
}

/// The U/V loop before #571: one column after the other, with the first failed check.
fn center_lanes_by_column(snapshot: &Snapshot, geometry: &VerticalTransformResult) -> Lanes<4> {
    let runtime = geometry.runtime_view().expect("view");
    let (nx, ny, nz) = runtime.dimensions();
    let [u, v, u10, v10, pressure] = [
        FieldId::WindU,
        FieldId::WindV,
        FieldId::WindU10m,
        FieldId::WindV10m,
        FieldId::SurfacePressure,
    ]
    .map(|id| &field(snapshot, id).values);
    let invalid = |reason| text(&MeteorologyCompositionError::Incompatible(reason));
    let mut lanes = vec![[0; 4]; nx * ny * (nz + 1)];
    for y in 0..ny {
        for x in 0..nx {
            let column = x + nx * y;
            let ps = pressure[column];
            if !ps.is_finite() || ps <= 0.0 {
                return Err(invalid("invalid shared-height surface pressure"));
            }
            let read = |id, values| {
                physical_model_column_from_runtime(runtime, id, values, x, y)
                    .map_err(|error| text(&error.into()))
            };
            let (heights, us) = read(FieldId::WindU, u)?;
            let (_, vs) = read(FieldId::WindV, v)?;
            if heights[0] <= 0.0 {
                return Err(invalid(
                    "real native levels must lie above artificial ground",
                ));
            }
            lanes[column] = [0.0, u10[column], v10[column], ps].map(f32::to_bits);
            for z in 0..nz {
                lanes[(z + 1) * nx * ny + column] =
                    [heights[z], us[z], vs[z], ps].map(f32::to_bits);
            }
        }
    }
    Ok(lanes)
}

/// The W loop before #571.
fn interface_lanes_by_column(geometry: &VerticalTransformResult) -> Lanes<2> {
    let runtime = geometry.runtime_view().expect("view");
    let (nx, ny, nz) = runtime.dimensions();
    let motion = runtime.vertical_velocity().expect("motion").values_ms();
    let mut lanes = vec![[0; 2]; nx * ny * (nz + 1)];
    for y in 0..ny {
        for x in 0..nx {
            let column = x + nx * y;
            let mut previous = -1.0;
            for z in 0..=nz {
                let canonical = match runtime.provenance().source_vertical_ordering {
                    VerticalOrdering::Increasing => nz - z,
                    VerticalOrdering::Decreasing => z,
                };
                let point = runtime.interface(x, y, canonical).expect("interface");
                let (height, value) = (point.height_agl_m, motion[canonical * nx * ny + column]);
                if !height.is_finite()
                    || height <= previous
                    || !value.is_finite()
                    || (z == 0 && height != 0.0)
                {
                    return Err(text(&MeteorologyCompositionError::Incompatible(
                        "nonfinite/unordered W interface geometry or values",
                    )));
                }
                lanes[z * nx * ny + column] = [height, value].map(f32::to_bits);
                previous = height;
            }
        }
    }
    Ok(lanes)
}

fn bits<const N: usize>(lanes: Result<Vec<[f32; N]>, MeteorologyCompositionError>) -> Lanes<N> {
    let lanes = lanes.map_err(|error| text(&error))?;
    Ok(lanes.iter().map(|lane| lane.map(f32::to_bits)).collect())
}

fn center_lanes(snapshot: &Snapshot, geometry: &VerticalTransformResult) -> Lanes<4> {
    let surface = [
        FieldId::WindU10m,
        FieldId::WindV10m,
        FieldId::SurfacePressure,
    ];
    bits(native_center_lanes(
        geometry.runtime_view().expect("view"),
        &field(snapshot, FieldId::WindU).values,
        &field(snapshot, FieldId::WindV).values,
        surface.map(|id| field(snapshot, id)),
    ))
}

fn interface_lanes(geometry: &VerticalTransformResult) -> Lanes<2> {
    let runtime = geometry.runtime_view().expect("view");
    let motion = runtime.vertical_velocity().expect("motion");
    bits(physical_interface_lanes(runtime, motion))
}

#[test]
fn test_lane_packing_equals_column_order_for_both_storage_orders() {
    let (snapshot, motion) = analysis();
    let geometry = reconstruct_vertical_geometry_with_motion(&snapshot, &motion).expect("geometry");
    let expected = center_lanes_by_column(&snapshot, &geometry).expect("U/V lanes");
    assert_eq!(expected.len(), COLUMNS * (LEVELS + 1));
    assert_eq!(center_lanes(&snapshot, &geometry), Ok(expected.clone()));
    let interfaces = interface_lanes_by_column(&geometry).expect("W lanes");
    assert_eq!(interface_lanes(&geometry), Ok(interfaces));

    let (snapshot, motion) = stored_upwards(&snapshot, &motion);
    let geometry = reconstruct_vertical_geometry_with_motion(&snapshot, &motion).expect("geometry");
    assert_eq!(center_lanes(&snapshot, &geometry), Ok(expected));
    let interfaces = interface_lanes_by_column(&geometry).expect("W lanes");
    assert_eq!(interface_lanes(&geometry), Ok(interfaces));
}

/// Damage of a cell of the wind, the surface pressure and the level heights.
type Damage = fn(&mut Snapshot, &mut Vec<f32>);

#[test]
fn test_center_lanes_reject_with_the_first_failure_in_column_order() {
    let (snapshot, motion) = analysis();
    let geometry = reconstruct_vertical_geometry_with_motion(&snapshot, &motion).expect("geometry");
    let damages: [(&str, Damage); 14] = [
        ("NaN in U", |s, _| {
            values_mut(s, FieldId::WindU)[40] = f32::NAN;
        }),
        ("infinite V", |s, _| {
            values_mut(s, FieldId::WindV)[95] = f32::INFINITY;
        }),
        ("short U", |s, _| values_mut(s, FieldId::WindU).truncate(95)),
        ("long V", |s, _| values_mut(s, FieldId::WindV).push(0.0)),
        ("NaN pressure", |s, _| {
            values_mut(s, FieldId::SurfacePressure)[31] = f32::NAN;
        }),
        ("no pressure", |s, _| {
            values_mut(s, FieldId::SurfacePressure)[0] = 0.0;
        }),
        ("NaN height", |_, h| h[33] = f32::NAN),
        ("infinite top", |_, h| h[5] = f32::INFINITY),
        ("equal heights", |_, h| h[7] = h[7 + COLUMNS]),
        ("lowest level on the ground", |_, h| {
            h[2 * COLUMNS + 3] = 0.0;
        }),
        ("lowest level below the ground", |_, h| {
            h[2 * COLUMNS + 3] = -1.0;
        }),
        // The later column fails in an earlier plane.
        ("two winds", |s, _| {
            let u = values_mut(s, FieldId::WindU);
            (u[4], u[2 * COLUMNS + 9]) = (f32::NAN, f32::NAN);
        }),
        ("V before U", |s, _| {
            values_mut(s, FieldId::WindV)[2] = f32::NAN;
            values_mut(s, FieldId::WindU)[2 * COLUMNS + 6] = f32::NAN;
        }),
        ("height before pressure", |s, h| {
            values_mut(s, FieldId::SurfacePressure)[20] = -1.0;
            h[COLUMNS + 19] = f32::NAN;
        }),
    ];
    for (name, damage) in damages {
        let (mut snapshot, mut geometry) = (snapshot.clone(), geometry.clone());
        damage(&mut snapshot, geometry.heights_agl_mut()[0]);
        let expected = center_lanes_by_column(&snapshot, &geometry).expect_err(name);
        assert_eq!(center_lanes(&snapshot, &geometry), Err(expected), "{name}");
    }
}

#[test]
fn test_interface_lanes_reject_what_the_column_order_rejects() {
    let (snapshot, motion) = analysis();
    let geometry = reconstruct_vertical_geometry_with_motion(&snapshot, &motion).expect("geometry");
    let ground = LEVELS * COLUMNS;
    let damages: [(&str, usize, f32); 6] = [
        ("NaN", 40, f32::NAN),
        ("infinite top", 0, f32::INFINITY),
        ("ground above zero", ground + 1, 0.5),
        ("ground below zero", ground + 31, -0.5),
        ("NaN ground", ground, f32::NAN),
        ("interface on the ground", 2 * COLUMNS + 8, 0.0),
    ];
    for (name, index, height) in damages {
        let mut geometry = geometry.clone();
        geometry.heights_agl_mut()[1][index] = height;
        let expected = interface_lanes_by_column(&geometry).expect_err(name);
        assert_eq!(interface_lanes(&geometry), Err(expected), "{name}");
    }
    // Both orders accept the negative zero and keep its sign.
    let mut geometry = geometry.clone();
    geometry.heights_agl_mut()[1][ground] = -0.0;
    let expected = interface_lanes_by_column(&geometry);
    assert!(expected.is_ok());
    assert_eq!(interface_lanes(&geometry), expected);
}
