//! #651: the tropopause of the weather stream, on real ERA5 columns and synthetic wind (zero).

use super::{gpu_context, original, original::Group, snapshot};
use flexpart_gpu::{
    gpu::{
        buffers::wait_for_submitted_work, tropopause::PreparedTropopause, GpuAdapterEvidence,
        GpuContext,
    },
    meteorology::{
        vertical::{
            NativeVerticalMotion, NativeVerticalMotionKind, NativeVerticalMotionProvenance,
            NativeVerticalMotionSign, NativeVerticalMotionUnit,
        },
        Field, FieldId, Snapshot, VerticalStaggering, FIELD_SPECS,
    },
    simulation::{
        cohort_plan::MeteorologyResidency,
        weather::{
            WeatherBracket, WeatherError, WeatherInput, WeatherMemory, WeatherReadError,
            WeatherSource, WeatherStream, WeatherTimeline,
        },
    },
};
use pollster::block_on;
use serde_json::json;
use std::sync::Arc;

const HOUR: i64 = 3600;
const COMPLETE: u32 = 2;
const MISSING: u32 = 4;
const UNLIMITED: WeatherMemory = WeatherMemory {
    host_bytes: u64::MAX,
    gpu_bytes: u64::MAX,
};

struct Memory {
    timeline: WeatherTimeline,
    snapshots: Vec<Snapshot>,
}

impl WeatherSource for Memory {
    fn timeline(&self) -> &WeatherTimeline {
        &self.timeline
    }

    fn read(&mut self, index: usize) -> Result<WeatherInput, WeatherReadError> {
        let snapshot = self.snapshots[index].clone();
        let grid = &snapshot.horizontal_grid;
        let interfaces = snapshot.vertical_coordinate.level_values.len() + 1;
        let interface_motion = NativeVerticalMotion {
            kind: NativeVerticalMotionKind::PressureVelocityOmega,
            unit: NativeVerticalMotionUnit::PascalPerSecond,
            sign: NativeVerticalMotionSign::PositivePressureIncreasing,
            vertical_staggering: VerticalStaggering::LevelInterface,
            values: vec![0.0; grid.nx * grid.ny * interfaces],
            provenance: NativeVerticalMotionProvenance {
                source_id: "#651 synthetic zero motion".into(),
            },
        };
        Ok(WeatherInput {
            snapshot,
            interface_motion,
        })
    }
}

/// Hourly analyses with the fields of `snapshots`.
fn stream(ctx: &Arc<GpuContext>, mut snapshots: Vec<Snapshot>) -> WeatherStream<Memory> {
    let epochs: Vec<_> = (0..snapshots.len() as i64).map(|i| i * HOUR).collect();
    for (snapshot, epoch) in snapshots.iter_mut().zip(&epochs) {
        for field in &mut snapshot.fields {
            field.time.valid_time_epoch_seconds = *epoch;
        }
    }
    let end = *epochs.last().unwrap();
    let timeline = WeatherTimeline::new(epochs, HOUR).unwrap();
    let source = Memory {
        timeline,
        snapshots,
    };
    block_on(WeatherStream::new(Arc::clone(ctx), source, 0, end)).unwrap()
}

fn context() -> Arc<GpuContext> {
    Arc::new(gpu_context::open().expect("required device execution cannot skip"))
}

fn etex() -> Group {
    let mut groups = original::load("real-columns.txt");
    let index = groups.iter().position(|group| group.name == "etex");
    groups.swap_remove(index.unwrap())
}

/// Bits of the heights and the status of every column.
fn result(ctx: &GpuContext, field: &PreparedTropopause) -> (Vec<u32>, Vec<u32>) {
    let heights = block_on(field.read_heights(ctx)).unwrap();
    let bits = heights.iter().map(|height| height.to_bits()).collect();
    (bits, block_on(field.read_status(ctx)).unwrap())
}

/// Original heights of the cells of `snapshot(group)`.
fn expected(group: &Group) -> Vec<u32> {
    let cells = group.columns.len().max(4);
    let columns = group.columns.iter().cycle().take(cells);
    columns.map(|c| c.tropopause.unwrap().to_bits()).collect()
}

/// Winds of a bracket, as bits.
fn winds(ctx: &GpuContext, bracket: &WeatherBracket) -> Vec<u32> {
    let bits = |analysis: &flexpart_gpu::simulation::weather::PreparedWeather| {
        let [u, v] = block_on(analysis.uv().read_winds(ctx)).unwrap();
        let w = block_on(analysis.w().read_wind(ctx)).unwrap();
        [u, v, w].concat()
    };
    let values = bracket.analyses().map(bits).concat();
    values.into_iter().map(f32::to_bits).collect()
}

/// The whole column cools by 0.0021 K/m, so no level is below the limit of 0.002 K/m.
///
/// The ground is warm, because the preparation of W refuses a column whose top is below the
/// second-highest common height, about 70 km here.
fn remove_tropopause(snapshot: &mut Snapshot, column: usize) {
    const GROUND_K: f32 = 320.0;
    /// The lapse times the gas constant of dry air, divided by gravity.
    const EXPONENT: f32 = 0.0021 * 287.05 / 9.81;
    let columns = snapshot.horizontal_grid.nx * snapshot.horizontal_grid.ny;
    let pressures = snapshot.vertical_coordinate.level_values.clone();
    for field in &mut snapshot.fields {
        match field.id {
            FieldId::SurfacePressure => field.values[column] = 100_000.0,
            FieldId::Temperature2m => field.values[column] = GROUND_K,
            FieldId::Dewpoint2m => field.values[column] = 200.0,
            FieldId::Temperature | FieldId::SpecificHumidity => {
                let is_temperature = field.id == FieldId::Temperature;
                for (level, pressure) in pressures.iter().enumerate() {
                    let temperature = GROUND_K * (pressure / 100_000.0).powf(EXPONENT);
                    let value = if is_temperature { temperature } else { 0.0 };
                    field.values[level * columns + column] = value;
                }
            }
            _ => {}
        }
    }
}

/// The stream gives the registered height of every real column, at both analyses of a bracket.
#[test]
fn test_stream_prepares_the_tropopause_of_the_original() {
    let ctx = context();
    let (mut compared, mut different) = (0, 0);
    for group in original::load("real-columns.txt") {
        let analyses = vec![snapshot(&group); 2];
        let mut stream = stream(&ctx, analyses).with_tropopause().unwrap();
        let bracket = block_on(stream.next_bracket()).unwrap().unwrap();
        let expected = expected(&group);
        for analysis in bracket.analyses() {
            let field = analysis.tropopause().unwrap();
            let snapshot = &field.metadata().prepared_uv.source.snapshot_sha256;
            assert_eq!(snapshot, analysis.snapshot().sha256());
            let (heights, status) = result(&ctx, field);
            assert_eq!(status, vec![COMPLETE; expected.len()], "{}", group.name);
            compared += expected.len();
            let pairs = heights.iter().zip(&expected);
            different += pairs.filter(|(a, b)| a != b).count();
        }
    }
    let adapter = GpuAdapterEvidence::from_context(&ctx);
    let report = json!({"scope": "production weather stream; no consumer", "cells": compared,
        "different": different, "adapter": adapter});
    println!("TROPOPAUSE-651 stream {report}");
    let directory = std::path::Path::new("target/ci-gate/tropopause-651");
    std::fs::create_dir_all(directory).unwrap();
    std::fs::write(directory.join("stream.json"), report.to_string()).unwrap();
    // 25 + 90 columns and two single ones on 2 x 2 cells, at two analyses each.
    assert_eq!((compared, different), (2 * (25 + 90 + 4 + 4), 0));
}

/// A column without a tropopause has a status. It does not end the run, and the others keep their bits.
#[test]
fn test_stream_continues_with_a_column_without_a_tropopause() {
    let ctx = context();
    let group = etex();
    let expected = expected(&group);
    let mut analyses = vec![snapshot(&group); 3];
    remove_tropopause(&mut analyses[1], 7);
    remove_tropopause(&mut analyses[2], 0);
    remove_tropopause(&mut analyses[2], 24);
    let without: [&[usize]; 3] = [&[], &[7], &[0, 24]];
    let mut stream = stream(&ctx, analyses).with_tropopause().unwrap();
    for lower in 0..2 {
        let bracket = block_on(stream.next_bracket()).unwrap().unwrap();
        bracket.canonical().unwrap();
        for (analysis, missing) in bracket.analyses().into_iter().zip(&without[lower..]) {
            let field = analysis.tropopause().unwrap();
            assert_eq!(block_on(field.confirm(&ctx)).unwrap(), missing.len());
            let (heights, status) = result(&ctx, field);
            for column in 0..expected.len() {
                if missing.contains(&column) {
                    assert_eq!(status[column], MISSING, "column {column}");
                    assert!(f32::from_bits(heights[column]).is_nan());
                } else {
                    let found = (status[column], heights[column]);
                    assert_eq!(found, (COMPLETE, expected[column]), "column {column}");
                }
            }
        }
    }
    assert!(block_on(stream.next_bracket()).unwrap().is_none());
    stream.require_complete().unwrap();
}

/// Without a request nothing is added. With it one pipeline and two small buffers per analysis stay.
#[test]
fn test_stream_prepares_the_tropopause_only_on_request() {
    const COLUMNS: u64 = 25;
    let ctx = context();
    let counters = || {
        wait_for_submitted_work(&ctx).unwrap();
        let hal = ctx.device.get_internal_counters().hal;
        let counters = [&hal.compute_pipelines, &hal.buffers];
        counters.map(|counter| counter.read() as i64)
    };
    let analyses = vec![snapshot(&etex()); 2];
    // `wgpu` keeps one upload from opening the device until the first submission.
    let encoder = ctx.device.create_command_encoder(&Default::default());
    ctx.submit(encoder.finish()).unwrap();
    let empty = counters();
    let mut plain = stream(&ctx, analyses.clone());
    let bracket = block_on(plain.next_bracket()).unwrap().unwrap();
    assert!(bracket.analyses()[0].tropopause().is_none());
    let expected = winds(&ctx, &bracket);
    let memory = bracket.analyses()[0].memory();
    let used = counters();
    drop((bracket, plain));

    let before = counters();
    let mut requested = stream(&ctx, analyses).with_tropopause().unwrap();
    let bracket = block_on(requested.next_bracket()).unwrap().unwrap();
    assert!(winds(&ctx, &bracket) == expected, "same winds");
    let after = counters();
    assert_eq!(after[0] - before[0], used[0] - empty[0] + 1, "pipelines");
    // The uploads of temperature and humidity are gone.
    assert_eq!(after[1] - before[1], used[1] - empty[1] + 4, "buffers");
    let levels = snapshot(&etex());
    let levels = levels.vertical_coordinate.level_values.len() as u32 + 1;
    for analysis in bracket.analyses() {
        let bytes = memory.gpu_bytes + 2 * 4 * COLUMNS;
        assert_eq!(analysis.memory().gpu_bytes, bytes);
        assert_eq!(analysis.memory().host_bytes, memory.host_bytes);
        // The plan counts the same bytes: one analysis more fits, and one byte less does not.
        let cached = |gpu_bytes| {
            let met = MeteorologyResidency::shared_bracket(5, 5, levels).with_tropopause();
            let budget = WeatherMemory {
                host_bytes: 1,
                gpu_bytes,
            };
            met.with_weather_cache(budget, 9).unwrap().cached_analyses
        };
        assert_eq!([cached(bytes), cached(bytes - 1)], [1, 0]);
    }
}

/// A hit keeps the field, whoever holds it keeps the entry, and an evicted one is prepared again.
#[test]
fn test_cache_serves_and_evicts_the_tropopause_with_its_winds() {
    let ctx = context();
    let group = etex();
    let mut analyses = vec![snapshot(&group); 3];
    remove_tropopause(&mut analyses[1], 7);
    let mut stream = stream(&ctx, analyses).with_tropopause().unwrap();
    stream.set_cache_budget(UNLIMITED).unwrap();
    let pass = |stream: &mut WeatherStream<Memory>| {
        let mut results = Vec::new();
        while let Some(bracket) = block_on(stream.next_bracket()).unwrap() {
            let fields = bracket.analyses().map(|a| a.tropopause().unwrap().clone());
            results.extend(fields.map(|field| result(&ctx, &field)));
        }
        stream.restart().unwrap();
        results
    };
    let first = pass(&mut stream);
    assert_eq!(first[0].0, expected(&group));
    assert_eq!(first[1].1[7], MISSING);
    assert!(pass(&mut stream) == first);
    let counts = stream.cache_statistics().total;
    assert_eq!((counts.hits, counts.prepared, counts.evictions), (3, 3, 0));

    let bracket = block_on(stream.next_bracket()).unwrap().unwrap();
    let held = Arc::clone(bracket.analyses()[0].tropopause().unwrap());
    drop(bracket);
    while block_on(stream.next_bracket()).unwrap().is_some() {}
    stream.restart().unwrap();
    let refused = stream.set_cache_budget(WeatherMemory::NONE);
    assert!(matches!(refused, Err(WeatherError::StillInUse(0))));
    drop(held);
    stream.set_cache_budget(WeatherMemory::NONE).unwrap();
    assert_eq!(stream.cache_statistics().total.evictions, 3);
    assert!(pass(&mut stream) == first, "prepared again");
    assert_eq!(stream.cache_statistics().total.prepared, 6);
}

/// Surface fluxes for the PBL derivation. The columns stay as they are.
fn with_fluxes(mut snapshot: Snapshot) -> Snapshot {
    for (id, value) in [
        (FieldId::SurfaceStressEastward, 0.1),
        (FieldId::SurfaceStressNorthward, 0.05),
        (FieldId::SensibleHeatFlux, 40.0),
        (FieldId::SurfaceSolarRadiation, 200.0),
    ] {
        let spec = FIELD_SPECS.iter().find(|spec| spec.id == id).unwrap();
        let mut fields = snapshot.fields.iter();
        let template = fields.find(|field| field.id == FieldId::Temperature2m);
        let mut field = template.unwrap().clone();
        (field.id, field.unit, field.sign) = (id, spec.unit, spec.sign);
        field.values.fill(value);
        snapshot.fields.push(field);
    }
    snapshot
}

/// Density, PBL grids and tropopause read one upload, and none of them changes another. The request for
/// the PBL grids includes the tropopause, because turbulence needs both (#643).
#[test]
fn test_density_pbl_and_tropopause_share_one_upload() {
    let ctx = context();
    let group = etex();
    let analyses = vec![with_fluxes(snapshot(&group)); 2];
    let run = |[density, pbl, tropopause]: [bool; 3]| {
        let mut run = stream(&ctx, analyses.clone());
        if density {
            run = block_on(run.with_air_density()).unwrap();
        }
        if pbl {
            run = run.with_pbl_surface().unwrap();
        }
        if tropopause {
            run = run.with_tropopause().unwrap();
        }
        let bracket = block_on(run.next_bracket()).unwrap().unwrap();
        bracket.canonical().unwrap();
        let winds = winds(&ctx, &bracket);
        let [analysis, _] = bracket.analyses();
        let density = analysis.density().map(|field| {
            let values = block_on(field.read_fields(&ctx)).unwrap().concat();
            values.into_iter().map(f32::to_bits).collect::<Vec<_>>()
        });
        let pbl = analysis.pbl_surface().map(|field| {
            let state = block_on(field.read_grids(&ctx)).unwrap();
            let grids = [state.ustar, state.wstar, state.hmix, state.oli];
            let words = grids.iter().flatten().map(|value| value.to_bits());
            words.collect::<Vec<_>>()
        });
        let tropopause = analysis.tropopause().map(|field| result(&ctx, field));
        (winds, density, pbl, tropopause, analysis.memory().gpu_bytes)
    };
    let plain = run([false; 3]);
    let density = run([true, false, false]);
    let pbl = run([false, true, false]);
    let tropopause = run([false, false, true]);
    let all = run([true; 3]);
    assert!([&density, &pbl, &tropopause, &all].map(|r| r.0 == plain.0) == [true; 4]);
    assert!(all.1.is_some() && all.1 == density.1, "density");
    assert!(all.2.is_some() && all.2 == pbl.2, "PBL grids");
    assert!(all.3.is_some() && all.3 == tropopause.3, "tropopause");
    assert_eq!(all.3.as_ref().unwrap().0, expected(&group));
    assert!(pbl.3 == tropopause.3, "tropopause of the PBL request");
    let added = [density.4, pbl.4].map(|bytes| bytes - plain.4);
    assert_eq!(all.4 - plain.4, added.iter().sum::<u64>());
}

#[test]
fn test_stream_rejects_a_late_request_and_absent_or_nonfinite_fields() {
    let ctx = context();
    let analyses = vec![snapshot(&etex()); 2];
    let mut late = stream(&ctx, analyses.clone());
    drop(block_on(late.next_bracket()).unwrap());
    let error = late.with_tropopause().err();
    assert!(matches!(error, Some(WeatherError::LateTropopauseRequest)));

    // The geometry of every run needs the same fields already.
    let refused = |change: &dyn Fn(&mut Vec<Field>)| {
        let mut analyses = analyses.clone();
        change(&mut analyses[1].fields);
        let mut stream = stream(&ctx, analyses).with_tropopause().unwrap();
        let error = block_on(stream.next_bracket()).err().unwrap();
        assert!(matches!(error, WeatherError::Geometry { .. }), "{error}");
        assert!(matches!(
            block_on(stream.next_bracket()),
            Err(WeatherError::Failed)
        ));
    };
    refused(&|fields| fields.retain(|field| field.id != FieldId::Temperature));
    for value in [f32::NAN, f32::INFINITY, f32::NEG_INFINITY] {
        for id in [FieldId::Temperature, FieldId::SurfacePressure] {
            refused(&|fields| {
                let mut fields = fields.iter_mut();
                fields.find(|field| field.id == id).unwrap().values[0] = value;
            });
        }
    }
}
