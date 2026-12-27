//! Coverage, resource lifetime and failure behavior of the weather stream (#579).
//!
//! Required adapter. The analyses are the #186 fixture; the source replaces the file reader only.
#[allow(dead_code)]
#[path = "support/interior_w.rs"]
mod fixture;
#[path = "support/gpu_context.rs"]
mod gpu_context;

use flexpart_gpu::{
    gpu::{buffers::wait_for_submitted_work, meteorology::MeteorologyCompositionError, GpuContext},
    meteorology::{vertical::GeometryWorkers, FieldId},
    simulation::cohort_plan::MeteorologyResidency,
    simulation::weather::{
        WeatherBracket, WeatherError, WeatherInput, WeatherMemory, WeatherReadError, WeatherSource,
        WeatherStream, WeatherTimeline,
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
    /// Number of reads after which every file is damaged.
    readable: usize,
}

impl WeatherSource for Memory {
    fn timeline(&self) -> &WeatherTimeline {
        &self.timeline
    }

    fn read(&mut self, index: usize) -> Result<WeatherInput, WeatherReadError> {
        if self.reads.len() == self.readable {
            return Err("damaged later".into());
        }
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
        readable: usize::MAX,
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

/// Memory of one prepared analysis of the fixture, `count` times.
fn room_for(context: &Arc<GpuContext>, count: u64) -> WeatherMemory {
    let run = WeatherStream::new(Arc::clone(context), source(2), 0, HOUR);
    let bracket = next(&mut block_on(run).unwrap()).unwrap().expect("bracket");
    let one = bracket.analyses()[0].memory();
    assert!(one.host_bytes > 0 && one.gpu_bytes > 0);
    WeatherMemory {
        host_bytes: count * one.host_bytes,
        gpu_bytes: count * one.gpu_bytes,
    }
}

fn pass(context: &GpuContext, stream: &mut WeatherStream<Memory>) -> Vec<(String, Vec<u32>)> {
    let mut batch = Vec::new();
    while let Some(bracket) = next(stream).unwrap() {
        batch.extend(content(context, &bracket));
    }
    let heights = block_on(stream.heights()).unwrap().unwrap();
    batch.push((
        "heights".into(),
        heights.iter().map(|z| z.to_bits()).collect(),
    ));
    stream.require_complete().unwrap();
    batch
}

/// Every budget gives the content of the uncached stream. One that is smaller than the horizon
/// still serves each of its entries in every later pass, although the passes are linear (#572).
#[test]
fn test_weather_cache_serves_its_entries_in_every_later_pass() {
    const ANALYSES: usize = 5;
    let context = context();
    let budget = |count| room_for(&context, count);
    let half = |count, host, gpu| WeatherMemory {
        host_bytes: budget(count).host_bytes / host,
        gpu_bytes: budget(count).gpu_bytes / gpu,
    };
    let mut expected = None;
    for (name, budget, entries) in [
        ("disabled", WeatherMemory::NONE, 0),
        ("too small", half(1, 1, 2), 0),
        ("host only", half(5, 1, usize::MAX as u64), 0),
        ("device only", half(5, usize::MAX as u64, 1), 0),
        ("partial", budget(2), 2),
        ("host limits", half(4, 2, 1), 2),
        ("device limits", half(4, 1, 2), 2),
        ("full", budget(5), 5),
        ("larger", budget(50), 5),
    ] {
        let run = WeatherStream::new(Arc::clone(&context), source(ANALYSES), 0, 4 * HOUR);
        let mut stream = block_on(run).unwrap();
        assert_eq!(stream.analyses_per_pass(), ANALYSES);
        stream.set_cache_budget(budget).unwrap();
        for index in 0..4 {
            let found = pass(&context, &mut stream);
            assert!(
                *expected.get_or_insert_with(|| found.clone()) == found,
                "{name}, pass {index}"
            );
            let hits = if index == 0 { 0 } else { entries };
            let state = stream.cache_statistics();
            assert_eq!(state.pass.hits, hits as u64, "{name}, pass {index}");
            assert_eq!(state.pass.prepared, (ANALYSES - hits) as u64, "{name}");
            assert_eq!(state.pass.misses, state.pass.prepared, "{name}");
            assert_eq!((state.entries, state.total.evictions), (entries, 0));
            assert_eq!(state.held, state.peak, "{name}: nothing was replaced");
            assert_eq!(state.held, room_for(&context, entries as u64), "{name}");
            assert!(state.held.host_bytes <= budget.host_bytes);
            assert!(state.held.gpu_bytes <= budget.gpu_bytes);
            stream.restart().unwrap();
        }
        // The source sees the misses only, and always the same analyses.
        let mut reads: Vec<usize> = (0..ANALYSES).collect();
        for _ in 1..4 {
            reads.extend(entries..ANALYSES);
        }
        assert_eq!(stream.source().reads, reads, "{name}");
        assert_eq!(stream.records().len(), reads.len(), "{name}");
    }
}

/// Entries in use are not evicted, and the rules for released brackets stay as without a cache.
#[test]
fn test_weather_cache_evicts_only_released_analyses() {
    let context = context();
    let budget = |count| room_for(&context, count);
    let run = WeatherStream::new(Arc::clone(&context), source(4), 0, 3 * HOUR);
    let mut stream = block_on(run).unwrap();
    stream.set_cache_budget(budget(4)).unwrap();
    let first = next(&mut stream).unwrap().expect("bracket");
    assert!(matches!(
        next(&mut stream),
        Err(WeatherError::StillInUse(0))
    ));
    assert!(matches!(stream.restart(), Err(WeatherError::StillInUse(0))));
    drop(first);
    while next(&mut stream).unwrap().is_some() {}
    stream.restart().unwrap();

    let bracket = next(&mut stream).unwrap().expect("bracket");
    let before = content(&context, &bracket);
    let state = stream.cache_statistics();
    for count in [0, 1] {
        let refused = stream.set_cache_budget(budget(count));
        assert!(matches!(refused, Err(WeatherError::StillInUse(_))));
        assert_eq!(
            stream.cache_statistics(),
            state,
            "a refusal changes nothing"
        );
    }
    // The two released analyses are enough for this budget.
    stream.set_cache_budget(budget(2)).unwrap();
    let state = stream.cache_statistics();
    assert_eq!((state.entries, state.pass.evictions), (2, 2));
    assert_eq!((state.held, state.peak), (budget(2), budget(4)));
    assert!(content(&context, &bracket) == before);
    // A driver keeps the winds of the first analysis, whose eviction would free nothing.
    let winds = Arc::clone(bracket.analyses()[0].uv());
    drop(bracket);
    while next(&mut stream).unwrap().is_some() {}
    stream.restart().unwrap();
    let refused = stream.set_cache_budget(WeatherMemory::NONE);
    assert!(matches!(refused, Err(WeatherError::StillInUse(0))));
    drop(winds);
    stream.set_cache_budget(WeatherMemory::NONE).unwrap();
    let state = stream.cache_statistics();
    assert_eq!((state.entries, state.held), (0, WeatherMemory::NONE));

    // The stream goes on without a cache.
    let bracket = next(&mut stream).unwrap().expect("bracket");
    assert!(content(&context, &bracket) == before);
}

/// The counted memory is what the device holds, and a failed stream holds nothing.
#[test]
fn test_weather_cache_frees_device_memory_after_eviction_and_failure() {
    let context = context();
    let settled = || {
        wait_for_submitted_work(&context).expect("completed device work");
        let counters = context.device.get_internal_counters();
        u64::try_from(counters.hal.buffer_memory.read()).expect("byte count")
    };
    let budget = room_for(&context, 3);
    let mut source = source(4);
    source.readable = 8;
    let run = WeatherStream::new(Arc::clone(&context), source, 0, 3 * HOUR);
    let mut stream = block_on(run).unwrap();
    // The target of the run stays without a cache, too.
    while next(&mut stream).unwrap().is_some() {}
    stream.restart().unwrap();
    let empty = settled();
    stream.set_cache_budget(budget).unwrap();
    while next(&mut stream).unwrap().is_some() {}
    stream.restart().unwrap();
    let held = stream.cache_statistics().held;
    assert_eq!(held, budget);
    let counted = settled() - empty;
    println!("cache: {held:?}, device {counted} bytes");
    // The device can round each of the 15 buffers up to a page.
    assert!(counted >= held.gpu_bytes && counted <= held.gpu_bytes + 15 * 65_536);

    // The last analysis is not cached. After its failure the three others are of no use, either.
    drop(next(&mut stream).unwrap());
    drop(next(&mut stream).unwrap());
    assert_eq!(stream.cache_statistics().pass.hits, 3);
    let error = next(&mut stream).err().expect("damaged file");
    assert!(matches!(error, WeatherError::Read { .. }), "{error}");
    let state = stream.cache_statistics();
    assert_eq!((state.entries, state.held), (0, WeatherMemory::NONE));
    assert_eq!((state.pass.misses, state.pass.prepared), (1, 0));
    assert!(matches!(
        stream.set_cache_budget(budget),
        Err(WeatherError::Failed)
    ));
    assert!(matches!(next(&mut stream), Err(WeatherError::Failed)));
    assert_eq!(settled(), empty, "the failed stream still holds buffers");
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

fn density_stream(
    context: &Arc<GpuContext>,
    source: Memory,
    end: i64,
) -> Result<WeatherStream<Memory>, WeatherError> {
    let run = WeatherStream::new(Arc::clone(context), source, 0, end);
    block_on(block_on(run)?.with_air_density())
}

/// Without a request nothing is added. With it exactly two fields and one status are added (#625).
#[test]
fn test_weather_stream_prepares_density_only_on_request() {
    const COLUMNS: u64 = 9;
    const LEVELS: u64 = 4;
    let context = context();
    let counters = || {
        wait_for_submitted_work(&context).expect("completed device work");
        let hal = context.device.get_internal_counters().hal;
        [
            hal.compute_pipelines.read(),
            hal.buffers.read(),
            hal.buffer_memory.read(),
        ]
    };
    // `wgpu` keeps one upload from opening the device until the first submission.
    let encoder = context
        .device
        .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
    context.submit(encoder.finish()).expect("first submission");
    let empty = counters();
    let mut plain = block_on(WeatherStream::new(Arc::clone(&context), source(2), 0, HOUR)).unwrap();
    let bracket = next(&mut plain).unwrap().expect("bracket");
    let expected = content(&context, &bracket);
    let used = counters().map(|value| value as i64);
    let used: Vec<_> = used.iter().zip(empty).map(|(a, b)| a - b as i64).collect();
    // U/V, W remap and W slope. Per analysis U, V, W and two statuses, and two buffers of the target.
    assert_eq!(used[..2], [3, 12], "pipelines and buffers");
    for analysis in bracket.analyses() {
        assert!(analysis.density().is_none());
        let bytes = 4 * COLUMNS * (3 * LEVELS + 2);
        assert_eq!(analysis.memory().gpu_bytes, bytes);
    }
    assert!(bracket.canonical().unwrap().identity().density.is_none());
    let host = bracket.analyses()[0].memory().host_bytes;
    drop((bracket, plain));

    let before = counters();
    let mut stream = density_stream(&context, source(2), HOUR).unwrap();
    let bracket = next(&mut stream).unwrap().expect("bracket");
    let after = counters();
    assert_eq!(after[0] - before[0], 4, "one more pipeline");
    assert_eq!(after[1] - before[1], 18, "three more buffers per analysis");
    assert!(content(&context, &bracket) == expected, "same winds");
    assert!(bracket.canonical().unwrap().identity().density.is_some());
    for analysis in bracket.analyses() {
        let density = analysis.density().expect("density");
        let status = block_on(density.read_status(&context)).unwrap();
        assert_eq!(status, [2; COLUMNS as usize]);
        let added = 4 * COLUMNS * (2 * LEVELS + 1);
        let bytes = 4 * COLUMNS * (3 * LEVELS + 2) + added;
        assert_eq!(analysis.memory().gpu_bytes, bytes);
        assert_eq!(analysis.memory().host_bytes, host);
        // The plan counts the same bytes: one analysis more fits, and one byte less does not.
        let plan = |gpu_bytes, density: bool| {
            let bracket = MeteorologyResidency::shared_bracket(3, 3, 4);
            let bracket = if density {
                bracket.with_air_density()
            } else {
                bracket
            };
            let budget = WeatherMemory {
                host_bytes: 1,
                gpu_bytes,
            };
            let planned = bracket.with_weather_cache(budget, 9).unwrap();
            planned.cached_analyses
        };
        assert_eq!([plan(bytes, true), plan(bytes - 1, true)], [1, 0]);
        assert_eq!(plan(bytes - added, false), 1);
    }
}

/// Cached analyses keep their density, and whoever holds it keeps the entry in use.
#[test]
fn test_weather_cache_serves_density_with_its_winds() {
    let context = context();
    let mut stream = density_stream(&context, source(3), 2 * HOUR).unwrap();
    let unlimited = WeatherMemory {
        host_bytes: u64::MAX,
        gpu_bytes: u64::MAX,
    };
    stream.set_cache_budget(unlimited).unwrap();
    let fields = |stream: &mut WeatherStream<Memory>| {
        let mut bits = Vec::new();
        while let Some(bracket) = next(stream).unwrap() {
            for analysis in bracket.analyses() {
                let density = analysis.density().expect("density");
                let values = block_on(density.read_fields(&context)).unwrap().concat();
                bits.extend(values.iter().map(|value| value.to_bits()));
            }
        }
        stream.restart().unwrap();
        bits
    };
    let first = fields(&mut stream);
    assert!(fields(&mut stream) == first);
    assert_eq!(stream.cache_statistics().total.hits, 3);
    assert_eq!(stream.source().reads, [0, 1, 2]);

    let bracket = next(&mut stream).unwrap().expect("bracket");
    let held = Arc::clone(bracket.analyses()[0].density().unwrap());
    drop(bracket);
    while next(&mut stream).unwrap().is_some() {}
    stream.restart().unwrap();
    let refused = stream.set_cache_budget(WeatherMemory::NONE);
    assert!(matches!(refused, Err(WeatherError::StillInUse(0))));
    drop(held);
    stream.set_cache_budget(WeatherMemory::NONE).unwrap();
    assert_eq!(stream.cache_statistics().entries, 0);
}

#[test]
fn test_weather_stream_rejects_a_late_density_request() {
    let mut stream = stream(source(3), 0, 2 * HOUR).unwrap();
    drop(next(&mut stream).unwrap());
    let error = block_on(stream.with_air_density()).err().expect("too late");
    assert!(matches!(error, WeatherError::LateDensityRequest));
}

/// The density reads only fields that the vertical geometry of every run needs already (#625).
#[test]
fn test_density_needs_no_field_beyond_those_of_the_geometry() {
    let context = context();
    for id in [
        FieldId::Temperature,
        FieldId::SpecificHumidity,
        FieldId::SurfacePressure,
        FieldId::Temperature2m,
        FieldId::Dewpoint2m,
    ] {
        let incomplete = || {
            let mut source = source(2);
            let input = source.analyses[1].as_mut().unwrap();
            input.snapshot.fields.retain(|field| field.id != id);
            source
        };
        let plain = stream(incomplete(), 0, HOUR).unwrap();
        let density = density_stream(&context, incomplete(), HOUR).unwrap();
        for mut stream in [plain, density] {
            let error = next(&mut stream).err().expect("missing field");
            assert!(matches!(error, WeatherError::Geometry { .. }), "{error}");
            assert!(matches!(next(&mut stream), Err(WeatherError::Failed)));
        }
    }
}
