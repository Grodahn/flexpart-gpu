//! Derivation of u\*, 1/L, w\* and the mixing height on real ERA5 analyses (#667). Required adapter and
//! the prepared dataset `m1-scale-b-pbl-fluxes`, so it is a local test.
//!
//! `calcpar-real-667-v1` holds the rule for a sample of 275 columns, committed before the first original
//! and device value, and the words of the unmodified `calcpar`.

#[allow(clippy::wildcard_imports)]
use super::*;
use crate::{
    io::prepared_flex_extract::decode_prepared_analysis,
    meteorology::vertical::{reconstruct_vertical_geometry_with_workers, GeometryWorkers},
    simulation::weather::PreparedDatasetSource,
};
use serde::Deserialize;
use std::time::Instant;

const DATASET_SHA256: &str = "e3fd201b16a20b62452e1b8561ceb28df5dbb7fe1f6882f266a33c1921aa57b2";
const HEIGHT_LIMITS_M: [f32; 2] = [100.0, 4500.0];
/// Limit of |L| in `calcpar`.
const OBUKHOV_LIMIT_M: f32 = 9999.0;
const FRICTION_VELOCITY_FLOOR_M_S: f32 = 1.0e-8;

/// Admissible results of the sampled columns, by `<analysis> <x> <y>`.
#[derive(Deserialize)]
struct Cases {
    cases: BTreeMap<String, Vec<Path>>,
}

/// One result that rounding admits.
#[derive(Deserialize)]
#[serde(untagged)]
enum Path {
    /// Level, sublevel, iterations, then u\*, 1/L, w\*, height and their four bounds.
    Complete([f64; 11]),
    NoStableLayer(String),
}

impl Path {
    fn admits(&self, selection: PblSelection, values: [f32; 4]) -> bool {
        match self {
            Self::NoStableLayer(text) => text == "no stable layer" && selection.status == 5,
            Self::Complete(row) => {
                let found = [selection.level, selection.sublevel, selection.iterations];
                selection.status == 2
                    && found.map(f64::from) == row[..3]
                    && within(values, &row[3..7], &row[7..])
            }
        }
    }
}

fn within(values: [f32; 4], expected: &[f64], bounds: &[f64]) -> bool {
    let mut pairs = values.into_iter().zip(expected).zip(bounds);
    pairs.all(|((value, expected), bound)| (f64::from(value) - expected).abs() <= *bound)
}

fn fixture(name: &str) -> String {
    let directory = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/fixtures/turbulence/calcpar-real-667-v1/"
    );
    std::fs::read_to_string(format!("{directory}{name}")).unwrap()
}

/// Words of the original by column. Its rows have the order of the sample: analysis, y, x.
fn originals(cases: &Cases) -> BTreeMap<String, [f32; 4]> {
    let mut names: Vec<_> = cases.cases.keys().cloned().collect();
    names.sort_by_key(|name| {
        let mut numbers = name.split(' ').map(|word| word.parse::<u64>().unwrap());
        let [stamp, x, y] = [(); 3].map(|()| numbers.next().unwrap());
        (stamp, y, x)
    });
    let output = fixture("output.txt");
    assert_eq!(output.lines().count(), names.len());
    let rows = output.lines().map(|line| {
        let mut words = line.split_whitespace().skip(2);
        [(); 4].map(|()| f32::from_bits(u32::from_str_radix(words.next().unwrap(), 16).unwrap()))
    });
    names.into_iter().zip(rows).collect()
}

fn distribution<'a>(values: impl IntoIterator<Item = &'a f32>) -> serde_json::Value {
    let mut values: Vec<f32> = values.into_iter().copied().collect();
    values.sort_by(f32::total_cmp);
    json!([values.first(), values.get(values.len() / 2), values.last()])
}

fn count(values: &ndarray::Array2<f32>, condition: impl Fn(f32) -> bool) -> usize {
    values.iter().filter(|value| condition(**value)).count()
}

/// What the derivation gives in all columns of one analysis.
fn census(state: &PblState, selection: &[PblSelection]) -> serde_json::Value {
    let mut status = BTreeMap::new();
    let mut iterations = BTreeMap::new();
    for column in selection {
        *status.entry(column.status).or_insert(0) += 1;
        *iterations.entry(column.iterations).or_insert(0) += 1;
    }
    let levels = selection.iter().map(|column| column.level);
    json!({
        "status": status,
        "iterations": iterations,
        "highest_level": levels.max(),
        "min_median_max": {
            "ustar_m_s": distribution(&state.ustar),
            "inverse_obukhov_per_m": distribution(&state.oli),
            "wstar_m_s": distribution(&state.wstar),
            "wstar_m_s_where_positive": distribution(state.wstar.iter().filter(|w| **w > 0.0)),
            "height_m": distribution(&state.hmix),
        },
        "ustar_at_floor": count(&state.ustar, |u| u <= FRICTION_VELOCITY_FLOOR_M_S),
        "wstar_positive": count(&state.wstar, |w| w > 0.0),
        "height_at_100_m": count(&state.hmix, |h| h == HEIGHT_LIMITS_M[0]),
        "height_at_4500_m": count(&state.hmix, |h| h == HEIGHT_LIMITS_M[1]),
        "obukhov_length_at_9999_m": count(&state.oli, |l| l == 1.0 / OBUKHOV_LIMIT_M),
        "obukhov_length_at_minus_9999_m": count(&state.oli, |l| l == -1.0 / OBUKHOV_LIMIT_M),
    })
}

/// Host part of a snapshot, then the derivation in a submission of its own.
fn derive(
    ctx: &GpuContext,
    preparer: &PblSurfacePreparer,
    snapshot: &Snapshot,
    geometry: &VerticalTransformResult,
) -> (Arc<PreparedPblSurface>, [f64; 2]) {
    let view = geometry.runtime_view().unwrap();
    let source = SharedHeightSource::upload(ctx, snapshot, view).unwrap();
    let winds = pollster::block_on(SharedHeightPreparer::new(ctx)).unwrap();
    let mut encoder = ctx
        .device
        .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
    let mother = SharedHeightInitialization::RegionalMother;
    let target = winds
        .initialize(ctx, &source, mother, &mut encoder)
        .unwrap();
    let uv = Arc::new(winds.prepare(ctx, &source, &target, &mut encoder).unwrap());
    let columns = SharedHeightDensitySource::upload(ctx, snapshot, view, uv).unwrap();
    ctx.submit(encoder.finish()).unwrap();
    wait_for_submitted_work(ctx).expect("completed device work");

    let milliseconds = |timer: Instant| timer.elapsed().as_secs_f64() * 1.0e3;
    let timer = Instant::now();
    let source = PblSurfaceSource::upload(ctx, snapshot, &columns).unwrap();
    let upload = milliseconds(timer);
    let timer = Instant::now();
    let mut encoder = ctx
        .device
        .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
    let prepared = preparer.prepare(ctx, source, &mut encoder).unwrap();
    ctx.submit(encoder.finish()).unwrap();
    wait_for_submitted_work(ctx).expect("completed device work");
    (Arc::new(prepared), [upload, milliseconds(timer)])
}

#[test]
#[ignore = "needs the prepared stage B with fluxes: FLEXPART_GPU_624_PREPARED"]
fn test_calcpar_derivation_is_complete_and_meets_the_rule_on_real_analyses() {
    let folder = std::env::var_os("FLEXPART_GPU_624_PREPARED").expect("prepared folder");
    let manifest = std::path::Path::new(&folder).join("dataset.json");
    let dataset = PreparedDatasetSource::open(&manifest).expect("published dataset");
    let identity = dataset.identity().expect("identity");
    assert_eq!(identity.dataset_sha256, DATASET_SHA256);
    assert_eq!(dataset.analyses().len(), 11);
    let cases: Cases = serde_json::from_str(&fixture("cases.json")).unwrap();
    let originals = originals(&cases);

    let ctx = pollster::block_on(GpuContext::new()).expect("required WGSL adapter");
    let adapter = GpuAdapterEvidence::from_context(&ctx);
    println!("CALCPAR-REAL-667 adapter: {}", json!(adapter));
    let preparer = PblSurfacePreparer::new(&ctx);
    let workers = GeometryWorkers::new(GeometryWorkers::RECOMMENDED).unwrap();
    let [mut compared, mut single, mut equal_words] = [0; 3];
    let mut largest_part = [0.0_f64; 4];
    let mut other_height_m = 0.0_f32;
    let mut problems = Vec::new();
    for analysis in dataset.analyses() {
        let stamp = analysis.path.parent().unwrap().file_name().unwrap();
        let stamp = stamp.to_str().unwrap();
        // The decoder verifies the hash of the file.
        let decoded = decode_prepared_analysis(&analysis.path, &analysis.declaration).unwrap();
        let snapshot = &decoded.snapshot;
        let motion = &decoded.interface_motion;
        let geometry =
            reconstruct_vertical_geometry_with_workers(snapshot, motion, workers).unwrap();
        let (prepared, [upload_ms, derivation_ms]) = derive(&ctx, &preparer, snapshot, &geometry);
        let state = pollster::block_on(prepared.read_grids(&ctx)).unwrap();
        let selection = pollster::block_on(prepared.read_selection(&ctx)).unwrap();
        let stress = pollster::block_on(prepared.read_zero_stress_evidence(&ctx)).unwrap();
        println!(
            "CALCPAR-REAL-667 {stamp}: {}",
            json!({"columns": selection.len(), "census": census(&state, &selection),
                "zero_stress_pairs": stress.zero_pairs, "surface_upload_ms": upload_ms,
                "derivation_ms": derivation_ms})
        );

        let (nx, ny) = prepared.shape();
        assert_eq!(selection.len(), nx * ny);
        for (index, column) in selection.iter().enumerate() {
            if column.status != 2 {
                let (x, y) = (index / ny, index % ny);
                problems.push(format!("{stamp} x {x} y {y}: {column:?}"));
            }
        }
        for (name, paths) in &cases.cases {
            let Some(cell) = name.strip_prefix(stamp) else {
                continue;
            };
            let cell: Vec<usize> = cell
                .split_whitespace()
                .map(|w| w.parse().unwrap())
                .collect();
            let (x, y) = (cell[0], cell[1]);
            let device = [&state.ustar, &state.oli, &state.wstar, &state.hmix].map(|g| g[[x, y]]);
            let column = selection[x * ny + y];
            let original = originals[name];
            compared += 1;
            equal_words += usize::from(device.map(f32::to_bits) == original.map(f32::to_bits));
            if !paths.iter().any(|path| path.admits(column, device)) {
                problems.push(format!(
                    "{name}: {column:?} {device:?}, original {original:?}"
                ));
            }
            if let [Path::Complete(row)] = paths.as_slice() {
                single += 1;
                for index in 0..4 {
                    let difference = (f64::from(device[index]) - f64::from(original[index])).abs();
                    let bound = row[7 + index];
                    if difference > bound {
                        problems.push(format!("{name} value {index}: {device:?}, {original:?}"));
                    } else if bound > 0.0 {
                        largest_part[index] = largest_part[index].max(difference / bound);
                    }
                }
            } else {
                let difference = (device[3] - original[3]).abs();
                other_height_m = other_height_m.max(difference);
            }
        }
        // The production check of the status accepts what this test accepts.
        let released = pollster::block_on(prepared.release_native_uploads(&ctx));
        assert_eq!(released.is_ok(), selection.iter().all(|c| c.status == 2));
    }
    println!(
        "CALCPAR-REAL-667 comparison: {}",
        json!({"columns": compared, "with_one_path": single, "equal_words": equal_words,
            "largest_part_of_bound": largest_part,
            "largest_height_difference_of_the_others_m": other_height_m, "problems": problems.len()})
    );
    assert_eq!(compared, 275);
    assert!(problems.is_empty(), "{problems:#?}");
}
