//! Coverage, resource lifetime and failure behavior of the weather stream (#579).
//!
//! Required adapter. The analyses are the #186 fixture; the source replaces the file reader only.
#[allow(dead_code)]
#[path = "support/interior_w.rs"]
mod fixture;
#[path = "support/gpu_context.rs"]
mod gpu_context;

use flexpart_gpu::{
    gpu::{meteorology::MeteorologyCompositionError, GpuContext},
    meteorology::{vertical::GeometryWorkers, FieldId},
    simulation::weather::{
        WeatherBracket, WeatherError, WeatherInput, WeatherReadError, WeatherSource, WeatherStream,
        WeatherTimeline,
    },
};
use pollster::block_on;
use std::sync::Arc;

const HOUR: i64 = 3600;

/// Hourly analyses from memory. An absent one stands for a file that cannot be read.
struct Memory {
    timeline: WeatherTimeline,
    analyses: Vec<Option<WeatherInput>>,
    reads: Vec<usize>,
}

impl WeatherSource for Memory {
    fn timeline(&self) -> &WeatherTimeline {
        &self.timeline
    }

    fn read(&mut self, index: usize) -> Result<WeatherInput, WeatherReadError> {
        self.reads.push(index);
        self.analyses[index].clone().ok_or("damaged file".into())
    }
}

/// The two fixture times in turn, so that adjacent analyses differ.
fn analysis(index: usize) -> WeatherInput {
    let memory = 1 + index % 2;
    let mut snapshot = fixture::snapshot(memory);
    for field in &mut snapshot.fields {
        field.time.valid_time_epoch_seconds = i64::try_from(index).unwrap() * HOUR;
    }
    WeatherInput {
        snapshot,
        interface_motion: fixture::native(memory),
    }
}

fn source(count: usize) -> Memory {
    let epochs = (0..count).map(|i| i64::try_from(i).unwrap() * HOUR);
    Memory {
        timeline: WeatherTimeline::new(epochs.collect(), HOUR).unwrap(),
        analyses: (0..count).map(|index| Some(analysis(index))).collect(),
        reads: Vec::new(),
    }
}

fn context() -> Arc<GpuContext> {
    Arc::new(gpu_context::open().expect("required WGSL adapter"))
}

fn stream(source: Memory, start: i64, end: i64) -> Result<WeatherStream<Memory>, WeatherError> {
    block_on(WeatherStream::new(context(), source, start, end))
}

fn next(stream: &mut WeatherStream<Memory>) -> Result<Option<WeatherBracket>, WeatherError> {
    block_on(stream.next_bracket())
}

fn epochs(bracket: &WeatherBracket) -> [i64; 2] {
    bracket.analyses().map(|analysis| analysis.epoch())
}

/// Identities and prepared winds of a bracket, as bits.
fn content(context: &GpuContext, bracket: &WeatherBracket) -> Vec<(String, Vec<u32>)> {
    let prepared = bracket.analyses().map(|analysis| {
        let [u, v] = block_on(analysis.uv().read_winds(context)).unwrap();
        let w = block_on(analysis.w().read_wind(context)).unwrap();
        let bits = [u, v, w].concat().iter().map(|x| x.to_bits()).collect();
        (analysis.snapshot().sha256().to_string(), bits)
    });
    prepared.into()
}

#[test]
fn test_weather_timeline_rejects_gaps_duplicates_and_disorder() {
    for (times, found) in [
        (vec![0, HOUR, 3 * HOUR], 3 * HOUR),
        (vec![0, HOUR, HOUR], HOUR),
        (vec![0, 2 * HOUR, HOUR], 2 * HOUR),
        (vec![HOUR, 0], 0),
    ] {
        let error = WeatherTimeline::new(times, HOUR).unwrap_err();
        assert!(matches!(error, WeatherError::Timeline { found: f, .. } if f == found));
    }
    for cadence in [0, -HOUR] {
        let error = WeatherTimeline::new(vec![0], cadence).unwrap_err();
        assert!(matches!(error, WeatherError::Cadence(_)));
    }
}

#[test]
fn test_weather_stream_rejects_insufficient_coverage_before_any_read() {
    for (count, start, end) in [
        (3, -1, HOUR),
        (3, 0, 2 * HOUR + 1),
        (3, HOUR, HOUR),
        (3, HOUR, 0),
        (1, 0, 1),
        (0, 0, 1),
    ] {
        let error = stream(source(count), start, end)
            .err()
            .expect("no coverage");
        assert!(matches!(error, WeatherError::Coverage { .. }), "{error}");
    }
}

/// Only the brackets of the run are loaded, each analysis once, and the first one sets the heights.
#[test]
fn test_weather_stream_loads_each_needed_analysis_once() {
    let mut stream = stream(source(6), HOUR + 60, 4 * HOUR).unwrap();
    assert!(block_on(stream.heights()).unwrap().is_none());
    let mut heights = Vec::new();
    for lower in 1..4 {
        assert!(matches!(
            stream.require_complete(),
            Err(WeatherError::Incomplete(_))
        ));
        let bracket = next(&mut stream).unwrap().expect("bracket");
        assert_eq!(epochs(&bracket), [lower * HOUR, (lower + 1) * HOUR]);
        bracket.canonical().expect("canonical bracket");
        heights.push(block_on(stream.heights()).unwrap().expect("heights"));
    }
    assert!(next(&mut stream).unwrap().is_none());
    stream.require_complete().unwrap();
    assert_eq!(stream.source().reads, [1, 2, 3, 4]);
    assert_eq!(stream.records().len(), 4);
    assert!(heights.windows(2).all(|pair| pair[0] == pair[1]));

    // Another first analysis gives other heights, so the anchor is observable here.
    let mut other = self::stream(source(6), 2 * HOUR, 3 * HOUR).unwrap();
    next(&mut other).unwrap();
    assert_ne!(block_on(other.heights()).unwrap().unwrap(), heights[0]);
}

/// A consumer that keeps an old bracket stops the stream, and it can go on after the release.
#[test]
fn test_weather_stream_keeps_at_most_two_analyses() {
    let mut stream = stream(source(4), 0, 3 * HOUR).unwrap();
    let first = next(&mut stream).unwrap().expect("bracket");
    // The next bracket needs the later analysis only, so the earlier one must be released.
    let shared = first.clone();
    drop(first);
    assert!(matches!(
        next(&mut stream),
        Err(WeatherError::StillInUse(0))
    ));
    assert!(matches!(stream.restart(), Err(WeatherError::StillInUse(0))));
    drop(shared);
    let second = next(&mut stream).unwrap().expect("bracket");
    assert_eq!(epochs(&second), [HOUR, 2 * HOUR]);
    assert_eq!(stream.source().reads, [0, 1, 2]);
}

/// The second batch of cohorts samples the same winds on the same heights.
#[test]
fn test_weather_stream_restart_repeats_every_bracket_exactly() {
    let context = context();
    let run = WeatherStream::new(Arc::clone(&context), source(3), 0, 2 * HOUR);
    let mut stream = block_on(run).unwrap();
    let mut batches = Vec::new();
    for _ in 0..2 {
        let mut batch = Vec::new();
        while let Some(bracket) = next(&mut stream).unwrap() {
            batch.push(content(&context, &bracket));
        }
        batch.push(vec![(
            "heights".into(),
            block_on(stream.heights())
                .unwrap()
                .unwrap()
                .iter()
                .map(|z| z.to_bits())
                .collect(),
        )]);
        batches.push(batch);
        stream.restart().unwrap();
    }
    assert_eq!(batches[0].len(), 3);
    assert!(batches[0] == batches[1], "the second batch differs");
    assert_eq!(stream.source().reads, [0, 1, 2, 0, 1, 2]);
}

/// More geometry threads change neither the identities nor the prepared winds nor the heights.
#[test]
fn test_weather_stream_geometry_workers_keep_every_bit() {
    let context = context();
    let run = |workers: GeometryWorkers| {
        let run = WeatherStream::new(Arc::clone(&context), source(3), 0, 2 * HOUR);
        let mut stream = block_on(run).unwrap().with_geometry_workers(workers);
        assert_eq!(stream.geometry_workers(), workers);
        let mut brackets = Vec::new();
        while let Some(bracket) = next(&mut stream).unwrap() {
            brackets.push(content(&context, &bracket));
        }
        let heights = block_on(stream.heights()).unwrap().unwrap();
        let motions = stream.records().iter();
        let motions: Vec<_> = motions.map(|r| r.native_motion_sha256.clone()).collect();
        let heights: Vec<_> = heights.iter().map(|z| z.to_bits()).collect();
        (brackets, heights, motions)
    };
    let serial = run(GeometryWorkers::SERIAL);
    for count in [2, 3, 4] {
        let workers = GeometryWorkers::new(count).unwrap().on_any_grid();
        assert!(run(workers) == serial, "{count} workers");
    }
}

/// Break the third of four analyses. The run gets its first bracket and never a complete one.
fn assert_failure_ends_the_stream(
    change: impl FnOnce(&mut Option<WeatherInput>),
    expected: impl FnOnce(&WeatherError) -> bool,
) {
    let mut source = source(4);
    change(&mut source.analyses[2]);
    let mut stream = stream(source, 0, 3 * HOUR).unwrap();
    drop(next(&mut stream).unwrap().expect("first bracket"));
    let error = next(&mut stream).err().expect("broken analysis");
    assert!(expected(&error), "{error}");
    assert!(matches!(next(&mut stream), Err(WeatherError::Failed)));
    assert!(matches!(stream.restart(), Err(WeatherError::Failed)));
    let complete = stream.require_complete();
    assert!(matches!(complete, Err(WeatherError::Failed)));
    assert_eq!(stream.records().len(), 2);
}

#[test]
fn test_weather_stream_read_failure_invalidates_the_run() {
    assert_failure_ends_the_stream(
        |analysis| *analysis = None,
        |error| matches!(error, WeatherError::Read { epoch, .. } if *epoch == 2 * HOUR),
    );
}

#[test]
fn test_weather_stream_changed_grid_levels_or_time_invalidate_the_run() {
    type Change = fn(&mut WeatherInput);
    let changes: [(&str, Change); 3] = [
        ("horizontal grid", |a| {
            a.snapshot.horizontal_grid.xlon0_deg += 0.25;
        }),
        ("vertical coordinate", |a| {
            let table = &mut a.snapshot.vertical_coordinate.hybrid_a_interface_pa;
            table.as_mut().unwrap()[1] += 1.0;
        }),
        ("validity time", |a| {
            a.snapshot.fields[3].time.valid_time_epoch_seconds += 1;
        }),
    ];
    for (name, change) in changes {
        assert_failure_ends_the_stream(
            |analysis| change(analysis.as_mut().unwrap()),
            |error| matches!(error, WeatherError::Inconsistent { property, .. } if *property == name),
        );
    }
}

/// Valid data that the device cannot bring to the heights of the first analysis.
#[test]
fn test_weather_stream_failed_device_preparation_invalidates_the_run() {
    assert_failure_ends_the_stream(
        |analysis| {
            for field in &mut analysis.as_mut().unwrap().snapshot.fields {
                if matches!(
                    field.id,
                    FieldId::Temperature | FieldId::Temperature2m | FieldId::Dewpoint2m
                ) {
                    field.values.fill(100.0);
                }
            }
        },
        |error| {
            matches!(
                error,
                WeatherError::Preparation {
                    source: MeteorologyCompositionError::IncompletePreparation(_),
                    ..
                }
            )
        },
    );
}
