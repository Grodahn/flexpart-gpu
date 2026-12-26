//! Every number of workers gives the bits and the error of one worker (#588).

use super::super::test_support::geometry_snapshot;
use super::super::{
    reconstruct_vertical_geometry_with_motion, reconstruct_vertical_geometry_with_workers,
    NativeVerticalMotion, NativeVerticalMotionKind, NativeVerticalMotionProvenance,
    NativeVerticalMotionSign, NativeVerticalMotionUnit, VerticalTransformResult,
};
use super::*;
use crate::meteorology::{FieldId, Snapshot, VerticalOrdering, VerticalStaggering};
use std::{
    collections::HashSet,
    panic::{catch_unwind, AssertUnwindSafe},
    sync::Mutex,
};

const COUNTS: [usize; 6] = [2, 3, 4, 6, 7, GeometryWorkers::MAX];

fn workers(count: usize) -> GeometryWorkers {
    GeometryWorkers::new(count)
        .expect("valid count")
        .on_any_grid()
}

/// Two levels over `nx * ny` different columns, with interface pressure velocity.
#[allow(clippy::cast_precision_loss)] // small cell numbers
fn weather(ordering: VerticalOrdering, nx: usize, ny: usize) -> (Snapshot, NativeVerticalMotion) {
    let mut snapshot = geometry_snapshot(ordering);
    snapshot.horizontal_grid.nx = nx;
    snapshot.horizontal_grid.ny = ny;
    let cells = nx * ny;
    for field in &mut snapshot.fields {
        // Relative steps that are no binary fractions, so that every column rounds in its own way.
        let step = match field.id {
            FieldId::SurfacePressure => 1.3e-3,
            FieldId::Orography => 0.07,
            FieldId::SpecificHumidity => 0.011,
            _ => 1.1e-4,
        };
        let column = |value: f32| (0..cells).map(move |cell| value * (1.0 + step * cell as f32));
        // The builder has two columns for each level. The first one is the start of the series.
        field.values = field
            .values
            .chunks(2)
            .flat_map(|level| column(level[0]))
            .collect();
        field.shape[0] = nx;
        field.shape[1] = ny;
    }
    let motion = NativeVerticalMotion {
        kind: NativeVerticalMotionKind::PressureVelocityOmega,
        unit: NativeVerticalMotionUnit::PascalPerSecond,
        sign: NativeVerticalMotionSign::PositivePressureIncreasing,
        vertical_staggering: VerticalStaggering::LevelInterface,
        values: (0..3 * cells)
            .map(|index| 0.3 - 0.017 * index as f32)
            .collect(),
        provenance: NativeVerticalMotionProvenance {
            source_id: "workers".to_string(),
        },
    };
    (snapshot, motion)
}

fn values(snapshot: &mut Snapshot, id: FieldId) -> &mut Vec<f32> {
    let mut fields = snapshot.fields.iter_mut();
    &mut fields.find(|field| field.id == id).expect("field").values
}

/// All result fields as bits. The comparison of floats would accept another sign of zero.
fn bits(geometry: &VerticalTransformResult) -> Vec<Vec<u32>> {
    let motion = geometry.vertical_velocity.as_ref().expect("motion");
    [
        geometry.interface_pressure_pa.values(),
        &geometry.level_pressure_pa,
        &geometry.interface_height_agl_m,
        &geometry.interface_height_asl_m,
        &geometry.height_agl_m,
        &geometry.height_asl_m,
        &geometry.terrain_asl_m,
        &motion.values_ms,
    ]
    .map(|field| field.iter().map(|value| value.to_bits()).collect())
    .into()
}

#[test]
fn test_geometry_workers_keep_every_bit_on_small_and_odd_grids() {
    for ordering in [VerticalOrdering::Increasing, VerticalOrdering::Decreasing] {
        for (nx, ny) in [
            (1, 1),
            (1, 7),
            (7, 1),
            (2, 2),
            (3, 5),
            (5, 3),
            (4, 17),
            (13, 11),
        ] {
            let (snapshot, motion) = weather(ordering, nx, ny);
            let one = reconstruct_vertical_geometry_with_motion(&snapshot, &motion).expect("valid");
            for count in COUNTS {
                let many =
                    reconstruct_vertical_geometry_with_workers(&snapshot, &motion, workers(count))
                        .expect("valid");
                assert_eq!(bits(&one), bits(&many), "{nx} x {ny}, {count} workers");
                // Shape, lineage and identities.
                assert_eq!(one, many, "{nx} x {ny}, {count} workers");
            }
        }
    }
}

/// Text of the error, because a reported NaN does not equal itself.
fn error(snapshot: &Snapshot, motion: &NativeVerticalMotion, count: usize) -> String {
    let result = reconstruct_vertical_geometry_with_workers(snapshot, motion, workers(count));
    format!(
        "{:?}",
        result.expect_err("bad data must return no geometry")
    )
}

#[test]
fn test_geometry_workers_report_the_error_of_one_worker() {
    type Change = fn(&mut Snapshot, &mut NativeVerticalMotion);
    // 5 x 9 columns. Several bad columns are always in different rows, the later one first here.
    let changes: [(&str, Change); 9] = [
        ("InvalidPressureColumn { x: 2, y: 3", |s, _| {
            // The smallest number: two interfaces round to the same pressure.
            for cell in [41, 17] {
                values(s, FieldId::SurfacePressure)[cell] = f32::from_bits(1);
            }
        }),
        ("InvalidSurfaceThermodynamics { x: 1, y: 2", |s, _| {
            for cell in [44, 11] {
                values(s, FieldId::Temperature2m)[cell] = f32::MAX;
            }
        }),
        ("InvalidThermodynamics { x: 4, y: 0", |s, _| {
            for cell in [40, 4] {
                values(s, FieldId::Temperature)[cell] = f32::MAX;
            }
        }),
        ("InvalidThermodynamics { x: 0, y: 8", |s, _| {
            values(s, FieldId::Temperature)[40] = f32::MAX;
        }),
        ("InvalidHeightColumn { x: 3, y: 4", |s, _| {
            // Heights beyond the range of binary32.
            for cell in [38, 23] {
                values(s, FieldId::Temperature)[cell] = 2.0e38;
            }
        }),
        // A later pass fails in an earlier row. The earlier pass still counts first.
        ("InvalidPressureColumn { x: 1, y: 8", |s, _| {
            values(s, FieldId::Temperature2m)[0] = f32::MAX;
            values(s, FieldId::SurfacePressure)[41] = f32::from_bits(1);
        }),
        ("InvalidNativeVerticalMotionValue { index: 7", |_, m| {
            m.values[99] = f32::INFINITY;
            m.values[7] = f32::NAN;
        }),
        ("ShapeMismatch", |_, m| {
            m.values.pop();
        }),
        ("Contract", |s, _| {
            values(s, FieldId::Temperature).pop();
        }),
    ];
    for (expected, change) in changes {
        let (mut snapshot, mut motion) = weather(VerticalOrdering::Increasing, 5, 9);
        change(&mut snapshot, &mut motion);
        let one = error(&snapshot, &motion, 1);
        assert!(one.contains(expected), "{expected}: {one}");
        for count in COUNTS {
            assert_eq!(error(&snapshot, &motion, count), one, "{count} workers");
        }
    }
}

/// Bad column of the conversion of the motion, which no valid geometry can contain.
#[test]
fn test_geometry_workers_report_the_first_bad_derivative() {
    use super::super::interfaces::pressure_velocity_interfaces_to_geometric as convert;
    let (snapshot, motion) = weather(VerticalOrdering::Increasing, 5, 9);
    let mut geometry =
        reconstruct_vertical_geometry_with_motion(&snapshot, &motion).expect("valid");
    for cell in [43, 12] {
        geometry.height_agl_m[cell] = -1.0;
    }
    for count in [1, 2, 3, 4, 9] {
        assert_eq!(
            convert(&snapshot, &geometry, &motion.values, workers(count)),
            Err(VerticalTransformError::InvalidPressureToHeightDerivative { x: 2, y: 2, z: 1 }),
            "{count} workers"
        );
    }
}

/// Each column once, on no more threads than allowed, and each value where the serial index puts it.
#[test]
#[allow(clippy::cast_precision_loss)]
fn test_geometry_workers_visit_every_column_once_on_bounded_threads() {
    let [nx, ny, levels] = [3, 10, 4];
    for count in [1, 2, 4, 10, GeometryWorkers::MAX] {
        let mut field = vec![0.0_f32; nx * ny * levels];
        let threads = Mutex::new(HashSet::new());
        for_each_column(
            workers(count),
            [nx, ny, levels],
            [&mut field],
            |x, y, [out]| {
                threads.lock().unwrap().insert(thread::current().id());
                for level in 0..levels {
                    assert_eq!(out.get(x, y, level).to_bits(), 0);
                    out.set(x, y, level, (x + nx * (y + ny * level) + 1) as f32);
                }
                Ok(())
            },
        )
        .expect("valid");
        assert_eq!(threads.into_inner().unwrap().len(), count.min(ny));
        let expected: Vec<_> = (1..=field.len()).map(|value| value as f32).collect();
        assert_eq!(field, expected);
    }
}

/// A panic of a worker ends the caller, and an error of earlier rows counts before it.
#[test]
fn test_geometry_workers_pass_on_a_panic_in_row_order() {
    let run = |bad_row: usize, panic_row: usize| {
        let mut field = vec![0.0_f32; 8];
        catch_unwind(AssertUnwindSafe(|| {
            for_each_column(workers(4), [1, 8, 1], [&mut field], |x, y, _| {
                assert!(y != panic_row, "broken worker");
                if y == bad_row {
                    return Err(VerticalTransformError::InvalidPressureColumn { x, y, index: 0 });
                }
                Ok(())
            })
        }))
    };
    for row in [0, 5, 7] {
        let panic = run(8, row).expect_err("the panic must not be lost");
        let message = panic.downcast_ref::<&str>().copied();
        assert_eq!(message, Some("broken worker"));
    }
    assert!(run(6, 3).is_err(), "the panic is in earlier rows");
    let error = VerticalTransformError::InvalidPressureColumn {
        x: 0,
        y: 3,
        index: 0,
    };
    assert_eq!(run(3, 6).expect("no panic before the error"), Err(error));
}

#[test]
fn test_geometry_workers_are_bounded_and_spare_small_grids() {
    for count in [0, GeometryWorkers::MAX + 1, usize::MAX] {
        let error = GeometryWorkers::new(count).expect_err("out of bounds");
        assert_eq!(error, VerticalTransformError::InvalidWorkerCount { count });
    }
    let four = GeometryWorkers::new(4).expect("valid");
    assert_eq!(four.count(), 4);
    assert_eq!(four.used_for(121, 81, 137), 4);
    assert_eq!(four.used_for(3, 3, 3), 1);
    assert_eq!(four.used_for(POINTS_PER_WORKER, 3, 1), 3);
    assert_eq!(four.used_for(POINTS_PER_WORKER * 4, 1, 1), 1);
    assert_eq!(four.used_for(0, 0, 0), 1);
    assert_eq!(GeometryWorkers::SERIAL.used_for(121, 81, 137), 1);
    assert!((1..=4).contains(&GeometryWorkers::recommended().count()));
}
