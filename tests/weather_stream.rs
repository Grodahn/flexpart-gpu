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
        WeatherBracket, WeatherError, WeatherHostCacheStatistics, WeatherInput, WeatherMemory,
        WeatherReadError, WeatherRecord, WeatherSource, WeatherStream, WeatherTimeline,
    },
};
use pollster::block_on;
use std::{
    sync::{mpsc, Arc},
    time::Duration,
};

const HOUR: i64 = 3600;
/// Bound for a test that waits for another thread. No passing test needs it.
const PATIENCE: Duration = Duration::from_secs(60);

/// Hourly analyses from memory. An absent one stands for a file that cannot be read.
struct Memory {
    timeline: WeatherTimeline,
    analyses: Vec<Option<WeatherInput>>,
    reads: Vec<usize>,
    /// Number of reads after which every file is damaged.
    readable: usize,
    /// Called with the position of each analysis before it is read.
    before_read: Box<dyn FnMut(usize) + Send>,
}

impl WeatherSource for Memory {
    fn timeline(&self) -> &WeatherTimeline {
        &self.timeline
    }

    fn read(&mut self, index: usize) -> Result<WeatherInput, WeatherReadError> {
        (self.before_read)(index);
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
        before_read: Box::new(|_| {}),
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

/// Break the third of four analyses. The run gets its first bracket and never a complete one. A
/// lookahead finds the failure earlier and reports the same one at the same request (#573). A host
/// cache changes nothing and keeps nothing (#662).
fn assert_failure_ends_the_stream(
    change: impl Fn(&mut Option<WeatherInput>),
    expected: impl Fn(&WeatherError) -> bool,
) {
    let errors = [(false, false), (true, false), (false, true), (true, true)];
    let errors = errors.map(|(ahead, on_host)| {
        let mut source = source(4);
        change(&mut source.analyses[2]);
        let mut stream = stream(source, 0, 3 * HOUR).unwrap();
        if ahead {
            stream = stream.with_host_lookahead(u64::MAX);
        }
        if on_host {
            stream = stream.with_host_cache(u64::MAX);
        }
        drop(next(&mut stream).unwrap().expect("first bracket"));
        let kept = |stream: &WeatherStream<Memory>| {
            let state = stream.host_cache_statistics();
            state.map(|state| (state.entries, state.total.admitted))
        };
        assert_eq!(kept(&stream), on_host.then_some((2, 2)));
        let error = next(&mut stream).err().expect("broken analysis");
        assert!(expected(&error), "{error}");
        assert_eq!(kept(&stream), on_host.then_some((0, 2)));
        assert!(matches!(next(&mut stream), Err(WeatherError::Failed)));
        assert!(matches!(stream.restart(), Err(WeatherError::Failed)));
        let complete = stream.require_complete();
        assert!(matches!(complete, Err(WeatherError::Failed)));
        assert_eq!(stream.records().len(), 2);
        let taken = stream.lookahead_statistics().map(|state| state.taken);
        assert_eq!(taken, ahead.then_some(1));
        error.to_string()
    });
    assert!(errors.iter().all(|error| *error == errors[0]));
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

/// Everything of the records that does not measure time.
fn identities(stream: &WeatherStream<Memory>) -> Vec<(i64, String, String, usize)> {
    let records = stream.records().iter();
    let identity = |record: &WeatherRecord| {
        (
            record.epoch_s,
            record.snapshot_sha256.clone(),
            record.native_motion_sha256.clone(),
            record.snapshot_value_bytes,
        )
    };
    records.map(identity).collect()
}

/// Two passes over four of six analyses: equal content, order and reads with and without a
/// lookahead, for every cache, and for a budget that is one byte too small (#573).
#[test]
fn test_weather_lookahead_equals_the_synchronous_stream() {
    let context = context();
    let one = room_for(&context, 1).host_bytes;
    let run = |lookahead: Option<u64>, cached: u64| {
        let stream = WeatherStream::new(Arc::clone(&context), source(6), HOUR + 60, 4 * HOUR);
        let mut stream = block_on(stream).unwrap();
        stream.set_cache_budget(room_for(&context, cached)).unwrap();
        if let Some(budget) = lookahead {
            stream = stream.with_host_lookahead(budget);
        }
        let first = pass(&context, &mut stream);
        stream.restart().unwrap();
        let passes = [first, pass(&context, &mut stream)];
        (passes, stream)
    };
    // Analyses of both passes that a worker prepares. The first bracket of a pass needs two at once.
    for (cached, ahead) in [(0, 4), (2, 4), (3, 3), (4, 2)] {
        let (expected, synchronous) = run(None, cached);
        assert!(synchronous.lookahead_statistics().is_none());
        assert!(synchronous.records().iter().all(|r| r.lookahead.is_none()));
        for (budget, started, over_budget) in [(one, ahead, 0), (one - 1, 0, ahead)] {
            let label = format!("{cached} cached, budget {budget}");
            let (found, stream) = run(Some(budget), cached);
            assert!(found == expected, "{label}: content");
            assert_eq!(identities(&stream), identities(&synchronous), "{label}");
            assert_eq!(stream.source().reads, synchronous.source().reads, "{label}");
            assert_eq!(stream.cache_statistics(), synchronous.cache_statistics());
            let state = stream.lookahead_statistics().expect("lookahead");
            assert_eq!((state.started, state.taken), (started, started), "{label}");
            assert_eq!((state.over_budget, state.cancelled), (over_budget, 0));
            let peak = if started > 0 { one } else { 0 };
            assert_eq!(state.peak_host_bytes, peak, "{label}");
            let ran_ahead = stream.records().iter().filter_map(|r| r.lookahead);
            assert_eq!(ran_ahead.count() as u64, started, "{label}");
        }
    }
}

/// A stream whose reader of the third analysis waits. The first end reports that it has started,
/// the second one lets it go on. Later reads of this analysis do not wait.
fn gated_stream(
    context: &Arc<GpuContext>,
    count: usize,
) -> (WeatherStream<Memory>, mpsc::Receiver<()>, mpsc::Sender<()>) {
    let (entered, started) = mpsc::channel();
    let (open, gate) = mpsc::channel();
    let mut gate = Some(gate);
    let mut source = source(count);
    source.before_read = Box::new(move |index| {
        if index != 2 {
            return;
        }
        if let Some(gate) = gate.take() {
            entered.send(()).expect("waiting test");
            gate.recv_timeout(PATIENCE).expect("open gate");
        }
    });
    let end = i64::try_from(count - 1).unwrap() * HOUR;
    let stream = block_on(WeatherStream::new(Arc::clone(context), source, 0, end)).unwrap();
    (stream.with_host_lookahead(u64::MAX), started, open)
}

/// The caller has its bracket while the next analysis is still read, and no other one follows it.
#[test]
fn test_weather_lookahead_overlaps_the_bracket_with_one_analysis() {
    let (mut stream, started, open) = gated_stream(&context(), 5);
    let bracket = next(&mut stream).unwrap().expect("bracket");
    started.recv_timeout(PATIENCE).expect("reader");
    // The reader stands still, so this bracket was delivered without the third analysis.
    bracket.canonical().expect("usable bracket");
    open.send(()).unwrap();
    // This waits for the end of the read.
    assert_eq!(stream.source().reads, [0, 1, 2]);

    // The finished analysis waits until its bracket is due. A refused request changes nothing.
    let refused = next(&mut stream);
    assert!(matches!(refused, Err(WeatherError::StillInUse(0))));
    std::thread::sleep(Duration::from_millis(100));
    assert_eq!(stream.source().reads, [0, 1, 2]);
    let state = stream.lookahead_statistics().unwrap();
    assert_eq!((state.started, state.taken, state.cancelled), (1, 0, 0));
    assert_eq!(stream.records().len(), 2);

    drop(bracket);
    let bracket = next(&mut stream).unwrap().expect("bracket");
    assert_eq!(epochs(&bracket), [HOUR, 2 * HOUR]);
    let state = stream.lookahead_statistics().unwrap();
    assert_eq!((state.started, state.taken, state.cancelled), (2, 1, 0));
}

/// Whoever drops the stream or restarts it early waits for the reader and leaves nothing behind.
#[test]
fn test_weather_lookahead_cancellation_ends_its_worker() {
    let context = context();
    let open_later = |open: mpsc::Sender<()>| {
        std::thread::spawn(move || {
            std::thread::sleep(Duration::from_millis(100));
            open.send(()).unwrap();
        })
    };
    let (mut stream, started, open) = gated_stream(&context, 4);
    drop(next(&mut stream).unwrap().expect("bracket"));
    started.recv_timeout(PATIENCE).expect("reader");
    let opener = open_later(open);
    drop(stream);
    // The source owned the other end, so it and its thread are gone.
    let gone = started.try_recv();
    assert_eq!(gone, Err(mpsc::TryRecvError::Disconnected));
    opener.join().unwrap();

    let (mut stream, started, open) = gated_stream(&context, 4);
    let bracket = next(&mut stream).unwrap().expect("bracket");
    started.recv_timeout(PATIENCE).expect("reader");
    // A refused restart leaves the worker alone.
    assert!(matches!(stream.restart(), Err(WeatherError::StillInUse(0))));
    assert_eq!(stream.lookahead_statistics().unwrap().cancelled, 0);
    drop(bracket);
    let opener = open_later(open);
    stream.restart().unwrap();
    opener.join().unwrap();
    let state = stream.lookahead_statistics().unwrap();
    assert_eq!((state.started, state.taken, state.cancelled), (1, 0, 1));
    let expected = WeatherStream::new(Arc::clone(&context), source(4), 0, 3 * HOUR);
    let expected = pass(&context, &mut block_on(expected).unwrap());
    assert!(pass(&context, &mut stream) == expected);
    assert_eq!(stream.source().reads, [0, 1, 2, 0, 1, 2, 3]);
}

/// A worker that cannot deliver ends the stream with its reason.
#[test]
fn test_weather_lookahead_worker_failure_invalidates_the_run() {
    let mut source = source(4);
    source.before_read = Box::new(|index| assert!(index != 2, "reader of the test"));
    let stream = stream(source, 0, 3 * HOUR).unwrap();
    let mut stream = stream.with_host_lookahead(u64::MAX);
    drop(next(&mut stream).unwrap().expect("first bracket"));
    let error = next(&mut stream).err().expect("panic of the worker");
    assert!(
        matches!(&error, WeatherError::Lookahead { epoch, reason }
            if *epoch == 2 * HOUR && reason.contains("reader of the test")),
        "{error}"
    );
    assert!(matches!(next(&mut stream), Err(WeatherError::Failed)));
    assert!(matches!(
        stream.require_complete(),
        Err(WeatherError::Failed)
    ));
}

fn on_host(stream: &WeatherStream<Memory>) -> WeatherHostCacheStatistics {
    stream.host_cache_statistics().expect("host cache")
}

/// Every budget, with and without a lookahead, gives the content and the identities of the uncached
/// stream. A hit reads nothing and starts no worker, but its device preparation runs (#662).
#[test]
fn test_weather_host_cache_equals_the_uncached_stream() {
    const ANALYSES: usize = 5;
    const PASSES: usize = 3;
    let context = context();
    let one = room_for(&context, 1).host_bytes;
    let run = |budget: Option<u64>, ahead: bool| {
        let stream = WeatherStream::new(Arc::clone(&context), source(ANALYSES), 0, 4 * HOUR);
        let mut stream = block_on(stream).unwrap();
        if let Some(budget) = budget {
            stream = stream.with_host_cache(budget);
        }
        if ahead {
            stream = stream.with_host_lookahead(one);
        }
        let passes: [_; PASSES] = std::array::from_fn(|index| {
            if index > 0 {
                stream.restart().unwrap();
            }
            let content = pass(&context, &mut stream);
            (content, stream.host_cache_statistics())
        });
        (passes, stream)
    };
    let (expected, uncached) = run(None, false);
    assert!(expected.iter().all(|(_, state)| state.is_none()));
    assert!(uncached.records().iter().all(|r| !r.from_host_cache));
    for (budget, entries) in [
        (one - 1, 0),
        (one, 1),
        (3 * one + one / 2, 3),
        (5 * one, 5),
        (u64::MAX, 5),
    ] {
        for ahead in [false, true] {
            let label = format!("{entries} entries, lookahead {ahead}");
            let (found, stream) = run(Some(budget), ahead);
            let mut reads: Vec<usize> = (0..ANALYSES).collect();
            for (index, (content, state)) in found.iter().enumerate() {
                assert!(*content == expected[index].0, "{label}, pass {index}");
                let state = state.expect("host cache");
                let hits = if index == 0 { 0 } else { entries };
                assert_eq!(state.pass.hits, hits as u64, "{label}, pass {index}");
                assert_eq!(state.pass.misses, (ANALYSES - hits) as u64, "{label}");
                assert_eq!(state.pass.over_budget, (ANALYSES - entries) as u64);
                assert_eq!(state.entries, entries, "{label}");
                assert_eq!(state.held_bytes, entries as u64 * one, "{label}");
                assert_eq!(state.peak_bytes, state.held_bytes, "{label}");
                assert!(state.held_bytes <= state.host_budget_bytes);
                if index > 0 {
                    reads.extend(entries..ANALYSES);
                }
            }
            let state = on_host(&stream);
            assert_eq!(
                (state.total.admitted, state.total.evictions),
                (entries as u64, 0)
            );
            assert_eq!(state.total.misses, reads.len() as u64, "{label}");
            assert_eq!(stream.source().reads, reads, "{label}");
            // The device prepares every analysis of every pass, in the same order.
            assert_eq!(identities(&stream), identities(&uncached), "{label}");
            assert_eq!(stream.cache_statistics(), uncached.cache_statistics());
            let hits = stream.records().iter().filter(|r| r.from_host_cache);
            assert_eq!(hits.clone().count() as u64, state.total.hits, "{label}");
            for record in hits {
                assert_eq!(
                    record.read_ms + record.identity_ms + record.geometry_ms,
                    0.0
                );
                assert!(record.lookahead.is_none());
            }
            if ahead {
                // The first bracket of a pass needs two analyses at once.
                let later = (ANALYSES - entries.max(2)) * (PASSES - 1);
                let started = (ANALYSES - 2 + later) as u64;
                let state = stream.lookahead_statistics().unwrap();
                assert_eq!((state.started, state.taken), (started, started), "{label}");
                assert_eq!((state.cancelled, state.over_budget), (0, 0), "{label}");
            }
        }
    }
}

/// A full host cache holds nothing on the device, between the passes and inside of a bracket. After
/// a failure it is empty.
#[test]
fn test_weather_host_cache_holds_no_device_memory() {
    let context = context();
    let settled = || {
        wait_for_submitted_work(&context).expect("completed device work");
        context
            .device
            .get_internal_counters()
            .hal
            .buffer_memory
            .read()
    };
    let budget = room_for(&context, 3).host_bytes;
    // Bytes in the first bracket of the second pass, and after the pass.
    let run = |mut stream: WeatherStream<Memory>| {
        while next(&mut stream).unwrap().is_some() {}
        stream.restart().unwrap();
        let before = settled();
        let bracket = next(&mut stream).unwrap().expect("bracket");
        let inside = settled() - before;
        drop(bracket);
        while next(&mut stream).unwrap().is_some() {}
        stream.restart().unwrap();
        assert_eq!(settled(), before);
        (inside, stream)
    };
    let open = |readable| {
        let mut source = source(4);
        source.readable = readable;
        let stream = WeatherStream::new(Arc::clone(&context), source, 0, 3 * HOUR);
        block_on(stream).unwrap()
    };
    let (uncached, stream) = run(open(usize::MAX));
    drop(stream);
    // Four analyses in the first pass and the last one in the second pass can be read.
    let (cached, mut stream) = run(open(5).with_host_cache(budget));
    assert!(uncached > 0);
    assert_eq!(cached, uncached, "device memory of a bracket");
    let state = on_host(&stream);
    assert_eq!((state.entries, state.held_bytes), (3, budget));

    drop(next(&mut stream).unwrap());
    drop(next(&mut stream).unwrap());
    let error = next(&mut stream).err().expect("damaged file");
    assert!(matches!(error, WeatherError::Read { .. }), "{error}");
    let state = on_host(&stream);
    assert_eq!(
        (state.entries, state.held_bytes, state.pass.hits),
        (0, 0, 3)
    );
    assert_eq!(state.peak_bytes, budget);
    assert!(matches!(next(&mut stream), Err(WeatherError::Failed)));
}

/// An early restart keeps the analyses that were confirmed, and never one of a cancelled worker.
#[test]
fn test_weather_host_cache_survives_an_early_restart() {
    let context = context();
    let (stream, started, open) = gated_stream(&context, 4);
    let mut stream = stream.with_host_cache(u64::MAX);
    let bracket = next(&mut stream).unwrap().expect("bracket");
    started.recv_timeout(PATIENCE).expect("reader");
    // A bracket in use still refuses the restart, although the host cache shares its analyses.
    assert!(matches!(stream.restart(), Err(WeatherError::StillInUse(0))));
    drop(bracket);
    open.send(()).unwrap();
    stream.restart().unwrap();
    assert_eq!(stream.lookahead_statistics().unwrap().cancelled, 1);
    assert_eq!(on_host(&stream).entries, 2);

    let expected = WeatherStream::new(Arc::clone(&context), source(4), 0, 3 * HOUR);
    let expected = pass(&context, &mut block_on(expected).unwrap());
    assert!(pass(&context, &mut stream) == expected);
    let state = on_host(&stream);
    assert_eq!((state.pass.hits, state.pass.admitted), (2, 2));
    stream.restart().unwrap();
    assert!(pass(&context, &mut stream) == expected);
    assert_eq!(on_host(&stream).pass.hits, 4);
    // The cancelled worker may have read the third analysis or not, depending on its time.
    let reads = stream.source().reads.clone();
    assert_eq!(reads[reads.len() - 2..], [2, 3]);
}

/// The cache of complete analyses is asked first, and no analysis is in both caches.
#[test]
fn test_weather_host_cache_and_device_cache_share_no_analysis() {
    let context = context();
    let budget = |count| room_for(&context, count);
    let run = || {
        let stream = WeatherStream::new(Arc::clone(&context), source(5), 0, 4 * HOUR);
        block_on(stream).unwrap()
    };
    let expected = pass(&context, &mut run());
    let mut stream = run().with_host_cache(budget(2).host_bytes);
    stream.set_cache_budget(budget(2)).unwrap();
    let check = |stream: &mut WeatherStream<Memory>, hits: [u64; 2], entries: [usize; 2]| {
        assert!(pass(&context, stream) == expected);
        let (complete, host) = (stream.cache_statistics(), on_host(stream));
        assert_eq!([complete.pass.hits, host.pass.hits], hits);
        assert_eq!([complete.entries, host.entries], entries);
        // Whatever the first cache does not have needs a device preparation.
        assert_eq!(complete.pass.misses, host.pass.hits + host.pass.misses);
        stream.restart().unwrap();
        host
    };
    check(&mut stream, [0, 0], [2, 2]);
    check(&mut stream, [2, 2], [2, 2]);
    // With more memory the first cache takes the two analyses over, and the last one gets their room.
    stream.set_cache_budget(budget(4)).unwrap();
    assert_eq!(check(&mut stream, [2, 2], [4, 1]).pass.evictions, 2);
    check(&mut stream, [4, 1], [4, 1]);
    assert_eq!(stream.source().reads, [0, 1, 2, 3, 4, 4, 4]);
    // What the first cache gives up is read again, and the host cache keeps what fits.
    stream.set_cache_budget(WeatherMemory::NONE).unwrap();
    check(&mut stream, [0, 1], [0, 2]);
    assert_eq!(stream.source().reads[7..], [0, 1, 2, 3]);
}
