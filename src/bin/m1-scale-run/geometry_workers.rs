//! Time, bits and allocations of the vertical geometry for each number of workers (#588).
//!
//! It exists in test builds only and needs no adapter. It calls the production function on the
//! prepared analyses of stage B, and on small parts of the first one for the break-even. Every
//! result must equal the one of a single worker. The integrated evidence comes from the runner.

use super::{
    identity_cost::{allocations, timed},
    read_bundle, sha256_hex, Preparation,
};
use flexpart_gpu::meteorology::{
    vertical::{reconstruct_vertical_geometry_with_workers, GeometryWorkers, NativeVerticalMotion},
    ContentIdentityScheme, IdentifiedSnapshot, Requirements, Snapshot,
};
use serde_json::{json, Value};
use std::{fs, path::PathBuf};

const PREPARED: &str = "FLEXPART_GPU_588_PREPARED";
const OUTPUT: &str = "FLEXPART_GPU_588_OUTPUT";
const COUNTS: [usize; 5] = [1, 2, 3, 4, 6];
const REPETITIONS: usize = 5;
/// The analyses of the 24 h run of stage B.
const USED: std::ops::RangeInclusive<&str> = "1994102318"..="1994102418";
/// Columns in each direction of the small grids. All keep the 137 levels.
const SMALL_GRIDS: [usize; 7] = [4, 6, 8, 12, 16, 24, 40];
const SMALL_REPETITIONS: usize = 40;

/// The south-western `nx * ny` columns as an analysis of their own.
fn corner(
    snapshot: &Snapshot,
    motion: &NativeVerticalMotion,
    nx: usize,
    ny: usize,
) -> (Snapshot, NativeVerticalMotion) {
    let grid = &snapshot.horizontal_grid;
    let (row, plane) = (grid.nx, grid.nx * grid.ny);
    let cut = |values: &[f32]| -> Vec<f32> {
        let levels = values.chunks_exact(plane);
        let rows = levels.flat_map(|level| level.chunks_exact(row).take(ny));
        rows.flat_map(|row| &row[..nx]).copied().collect()
    };
    let (mut part, mut part_motion) = (snapshot.clone(), motion.clone());
    part.horizontal_grid.nx = nx;
    part.horizontal_grid.ny = ny;
    for field in &mut part.fields {
        field.shape[0] = nx;
        field.shape[1] = ny;
        field.values = cut(&field.values);
    }
    part_motion.values = cut(&motion.values);
    (part, part_motion)
}

/// Milliseconds of each repetition for each count, in alternating order.
fn times(snapshot: Snapshot, motion: &NativeVerticalMotion, repetitions: usize) -> Value {
    let snapshot = IdentifiedSnapshot::new(snapshot).expect("identity");
    let run = |count: usize| {
        let workers = GeometryWorkers::new(count).expect("count").on_any_grid();
        reconstruct_vertical_geometry_with_workers(&snapshot, motion, workers).expect("geometry")
    };
    let expected = run(1);
    let bits = |geometry: &_| serde_json::to_vec(geometry).expect("geometry as text");
    let digest = sha256_hex(&bits(&expected));
    let mut rows = vec![Vec::new(); COUNTS.len()];
    for repetition in 0..repetitions {
        for index in 0..COUNTS.len() {
            let index = (index + repetition) % COUNTS.len();
            let (geometry, ms) = timed(|| run(COUNTS[index]));
            // All values are finite, so equality can only miss the sign of a zero. The digest does not.
            assert!(geometry == expected, "{} workers", COUNTS[index]);
            if repetition == 0 {
                assert_eq!(sha256_hex(&bits(&geometry)), digest);
            }
            rows[index].push(ms);
        }
    }
    let grid = &snapshot.horizontal_grid;
    let (_, identity) = timed(|| ContentIdentityScheme::CURRENT.sha256(motion));
    let none = Requirements {
        required_fields: std::collections::BTreeSet::new(),
    };
    let ((), validate) = timed(|| snapshot.validate(&none).expect("valid"));
    let used: Vec<_> = COUNTS
        .iter()
        .map(|count| {
            let workers = GeometryWorkers::new(*count).expect("count");
            workers.used_for(
                grid.nx,
                grid.ny,
                snapshot.vertical_coordinate.level_values.len(),
            )
        })
        .collect();
    json!({"grid": [grid.nx, grid.ny, snapshot.vertical_coordinate.level_values.len()],
        "workers": COUNTS, "production_would_use": used, "geometry_ms": rows,
        "motion_identity_ms": identity, "one_validation_ms": validate, "geometry_sha256": digest})
}

#[test]
#[ignore = "timing on prepared analyses, needs FLEXPART_GPU_588_PREPARED and _OUTPUT"]
fn measure_geometry_workers() {
    let path = |name: &str| PathBuf::from(std::env::var(name).unwrap_or_else(|_| panic!("{name}")));
    let prepared = path(PREPARED);
    let text = fs::read(prepared.join("preparation.json")).expect("preparation");
    let preparation: Preparation = serde_json::from_slice(&text).expect("preparation");
    let mut analyses = serde_json::Map::new();
    let (mut small, mut allocated) = (Vec::new(), serde_json::Map::new());
    for (stamp, member) in &preparation.members {
        if !USED.contains(&stamp.as_str()) {
            continue;
        }
        let file = prepared.join("members").join(stamp);
        let file = file.join(&preparation.bundle.file);
        let (snapshot, motion) = read_bundle(&preparation, member, &file).expect("bundle");
        if small.is_empty() {
            for size in SMALL_GRIDS {
                let (part, part_motion) = corner(&snapshot, &motion, size, size);
                small.push(times(part, &part_motion, SMALL_REPETITIONS));
            }
            let source = IdentifiedSnapshot::new(snapshot.clone()).expect("identity");
            for count in COUNTS {
                let workers = GeometryWorkers::new(count).expect("count");
                let run = || {
                    drop(reconstruct_vertical_geometry_with_workers(
                        &source, &motion, workers,
                    ));
                };
                allocated.insert(count.to_string(), allocations(run));
            }
        }
        analyses.insert(stamp.clone(), times(snapshot, &motion, REPETITIONS));
    }
    assert_eq!(analyses.len(), 9);
    let report = json!({"schema": "flexpart-gpu.geometry-workers.v1", "issue": 588,
        "preparation_sha256": sha256_hex(&text), "analyses": analyses, "small_grids": small,
        "allocations_of_one_geometry": allocated,
        "threads_available": std::thread::available_parallelism().map_or(0, usize::from)});
    super::write_new(&path(OUTPUT), &report).expect("new report");
}
