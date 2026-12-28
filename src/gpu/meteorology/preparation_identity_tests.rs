//! Preparation of one analysis whose snapshot carries its identity (#486).
//! Required adapter. Geometry, U/V upload and W upload run for plain and for identified data.

use super::{analytic_snapshot, native_motion, START_SECONDS};
use crate::simulation::weather::{
    WeatherInput, WeatherMemory, WeatherReadError, WeatherSource, WeatherStream, WeatherTimeline,
};
use crate::{
    gpu::{
        shared_height::{
            PreparedSharedHeightUv, SharedHeightInitialization, SharedHeightPreparer,
            SharedHeightSource,
        },
        shared_height_w::{SharedHeightWPreparer, SharedHeightWSource},
        GpuContext,
    },
    meteorology::{
        hashes_during, validations_during,
        vertical::{
            reconstruct_vertical_geometry_with_motion, NativeVerticalMotion,
            VerticalTransformResult,
        },
        FieldId, IdentifiedSnapshot, Snapshot, SnapshotSource, TemporalKind,
    },
};
use std::sync::Arc;

/// The hash comparison of the U/V upload.
const NOT_FROM_THIS_SNAPSHOT: &str = "runtime is not derived from this canonical snapshot";
/// The hash comparison of the W upload.
const NOT_THE_PREPARED_UV: &str = "W source snapshot/time/geometry differs from prepared U/V";

struct Preparers {
    ctx: GpuContext,
    uv: SharedHeightPreparer,
    w: SharedHeightWPreparer,
}

/// Everything that one preparation hands on.
struct Prepared {
    geometry: VerticalTransformResult,
    uv: Arc<PreparedSharedHeightUv>,
    identities: [String; 2],
    winds: [Vec<u32>; 3],
}

impl Preparers {
    fn new() -> Self {
        pollster::block_on(async {
            let ctx = GpuContext::new().await.expect("required WGSL adapter");
            Self {
                uv: SharedHeightPreparer::new(&ctx).await.expect("U/V kernel"),
                w: SharedHeightWPreparer::new(&ctx).await.expect("W kernels"),
                ctx,
            }
        })
    }

    /// Prepare one analysis in the order of a production caller, and count the hashes of
    /// geometry, U/V upload and W upload.
    fn prepare<'a, S: SnapshotSource<'a> + Clone>(
        &self,
        source: &S,
        motion: &NativeVerticalMotion,
    ) -> (Prepared, [usize; 3]) {
        let ctx = &self.ctx;
        let (geometry, geometry_hashes) =
            hashes_during(|| reconstruct_vertical_geometry_with_motion(source.clone(), motion));
        let geometry = geometry.expect("geometry");
        let view = geometry.runtime_view().expect("runtime view");
        let (uv_source, uv_hashes) =
            hashes_during(|| SharedHeightSource::upload(ctx, source.clone(), view));
        let uv_source = uv_source.expect("U/V upload");
        let mut encoder = ctx
            .device
            .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
        let target = self
            .uv
            .initialize(
                ctx,
                &uv_source,
                SharedHeightInitialization::RegionalMother,
                &mut encoder,
            )
            .expect("height target");
        let uv = self.uv.prepare(ctx, &uv_source, &target, &mut encoder);
        let uv = Arc::new(uv.expect("U/V preparation"));
        let (w_source, w_hashes) =
            hashes_during(|| SharedHeightWSource::upload(ctx, source.clone(), view, uv.clone()));
        let w_source = w_source.expect("W upload");
        let w = self.w.prepare(ctx, &w_source, &mut encoder);
        let w = w.expect("W preparation");
        ctx.queue.submit(Some(encoder.finish()));
        let bits = |values: Vec<f32>| values.into_iter().map(f32::to_bits).collect();
        let winds = pollster::block_on(async {
            for status in [
                uv.read_status(ctx).await.expect("U/V status"),
                w.read_status(ctx).await.expect("W status"),
            ] {
                assert!(status.iter().all(|word| *word == 2), "incomplete winds");
            }
            let [u, v] = uv.read_winds(ctx).await.expect("U and V");
            [u, v, w.read_wind(ctx).await.expect("W")].map(bits)
        });
        let identities = [
            serde_json::to_string(uv_source.identity()).expect("U/V identity"),
            serde_json::to_string(w_source.identity()).expect("W identity"),
        ];
        let prepared = Prepared {
            geometry,
            uv,
            identities,
            winds,
        };
        (prepared, [geometry_hashes, uv_hashes, w_hashes])
    }

    fn upload_uv<'a>(
        &self,
        source: impl SnapshotSource<'a>,
        geometry: &VerticalTransformResult,
    ) -> Result<(), String> {
        let view = geometry.runtime_view().expect("runtime view");
        SharedHeightSource::upload(&self.ctx, source, view)
            .map(drop)
            .map_err(|error| error.to_string())
    }

    fn upload_w<'a>(
        &self,
        source: impl SnapshotSource<'a>,
        geometry: &VerticalTransformResult,
        uv: &Arc<PreparedSharedHeightUv>,
    ) -> Result<(), String> {
        let view = geometry.runtime_view().expect("runtime view");
        SharedHeightWSource::upload(&self.ctx, source, view, Arc::clone(uv))
            .map(drop)
            .map_err(|error| error.to_string())
    }

    /// Require that both uploads refuse a snapshot, geometry and U/V that do not belong together.
    fn reject<'a, S: SnapshotSource<'a> + Clone>(
        &self,
        name: &str,
        source: &S,
        geometry: &VerticalTransformResult,
        uv: &Arc<PreparedSharedHeightUv>,
    ) {
        assert_eq!(
            self.upload_uv(source.clone(), geometry).expect_err(name),
            format!("incompatible canonical composition: {NOT_FROM_THIS_SNAPSHOT}"),
            "{name}"
        );
        self.reject_w(name, source, geometry, uv);
    }

    fn reject_w<'a, S: SnapshotSource<'a> + Clone>(
        &self,
        name: &str,
        source: &S,
        geometry: &VerticalTransformResult,
        uv: &Arc<PreparedSharedHeightUv>,
    ) {
        assert_eq!(
            self.upload_w(source.clone(), geometry, uv).expect_err(name),
            format!("incompatible canonical composition: {NOT_THE_PREPARED_UV}"),
            "{name}"
        );
    }
}

fn motion_of(snapshot: &Snapshot) -> NativeVerticalMotion {
    native_motion(snapshot, "#486 declared synthetic geometry")
}

fn flip_last_bit(value: &mut f32) {
    *value = f32::from_bits(value.to_bits() ^ 1);
}

#[test]
fn test_preparation_consumes_carried_identity_and_hashes_plain_data() {
    let preparers = Preparers::new();
    let plain = analytic_snapshot(START_SECONDS, true);
    let motion = motion_of(&plain);
    let identified = IdentifiedSnapshot::new(plain.clone()).expect("identity");

    let (known, hashes) = preparers.prepare(&&plain, &motion);
    assert_eq!(hashes, [1, 1, 1], "each operation checks plain data");
    let (carried, hashes) = preparers.prepare(&&identified, &motion);
    assert_eq!(hashes, [0, 0, 0], "a carried identity is not hashed again");

    assert_eq!(carried.geometry, known.geometry);
    assert_eq!(carried.identities, known.identities);
    assert_eq!(carried.winds, known.winds);
    assert_eq!(
        carried.uv.source_identity().snapshot_sha256,
        identified.sha256()
    );
}

#[test]
fn test_preparation_rejects_resources_of_changed_data() {
    let preparers = Preparers::new();
    let original = analytic_snapshot(START_SECONDS, true);
    let motion = motion_of(&original);
    let (prepared, _) = preparers.prepare(&&original, &motion);
    let identified_original = IdentifiedSnapshot::new(original.clone()).expect("identity");

    let changes: [(&str, fn(&mut Snapshot)); 3] = [
        ("one wind value by one bit", |s| {
            let wind = s.fields.iter_mut().find(|f| f.id == FieldId::WindU);
            flip_last_bit(&mut wind.expect("U").values[7]);
        }),
        ("one level coordinate by one bit", |s| {
            flip_last_bit(&mut s.vertical_coordinate.level_values[0]);
        }),
        ("one time stamp", |s| {
            for field in &mut s.fields {
                if field.time.kind != TemporalKind::Static {
                    field.time.valid_time_epoch_seconds += 1;
                }
            }
        }),
    ];
    for (name, change) in changes {
        let mut changed = original.clone();
        change(&mut changed);
        assert_ne!(changed, original, "{name} is no change");
        let identified = IdentifiedSnapshot::new(changed.clone()).expect("identity");
        let geometry = reconstruct_vertical_geometry_with_motion(&identified, &motion)
            .expect("geometry of the changed data");

        // Changed data with the geometry and the winds of the original.
        preparers.reject(name, &&changed, &prepared.geometry, &prepared.uv);
        preparers.reject(name, &&identified, &prepared.geometry, &prepared.uv);
        // The original with the geometry of the changed data.
        preparers.reject(name, &&original, &geometry, &prepared.uv);
        preparers.reject(name, &&identified_original, &geometry, &prepared.uv);
        // Changed data with their own geometry are a valid U/V source, but no source of
        // W for the winds of the original.
        assert_eq!(preparers.upload_uv(&identified, &geometry), Ok(()));
        preparers.reject_w(name, &&changed, &geometry, &prepared.uv);
        preparers.reject_w(name, &&identified, &geometry, &prepared.uv);
    }
}

#[test]
fn test_uv_upload_requires_its_fields_from_validated_data() {
    let preparers = Preparers::new();
    let mut plain = analytic_snapshot(START_SECONDS, true);
    plain.fields.retain(|field| field.id != FieldId::WindU10m);
    let motion = motion_of(&plain);
    let identified = IdentifiedSnapshot::new(plain.clone()).expect("identity");
    let (geometry, scans) =
        validations_during(|| reconstruct_vertical_geometry_with_motion(&identified, &motion));
    let geometry = geometry.expect("the geometry needs no 10 m wind");
    assert_eq!(scans, 1);
    let (carried, scans) = validations_during(|| preparers.upload_uv(&identified, &geometry));
    assert_eq!(scans, 0, "the geometry has proven these data");
    assert_eq!(carried, preparers.upload_uv(&plain, &geometry));
    let error = carried.expect_err("missing 10 m wind");
    assert!(error.contains("missing required field WindU10m"), "{error}");
}

/// Analyses from memory, one second apart.
struct Memory {
    timeline: WeatherTimeline,
    analyses: Vec<WeatherInput>,
}

impl WeatherSource for Memory {
    fn timeline(&self) -> &WeatherTimeline {
        &self.timeline
    }

    fn read(&mut self, index: usize) -> Result<WeatherInput, WeatherReadError> {
        Ok(self.analyses[index].clone())
    }
}

fn memory(count: i64) -> Memory {
    let epochs = (0..count).map(|i| START_SECONDS + i);
    let analysis = |epoch| {
        let mut snapshot = analytic_snapshot(epoch, true);
        for field in &mut snapshot.fields {
            field.time.valid_time_epoch_seconds = epoch;
        }
        WeatherInput {
            interface_motion: motion_of(&snapshot),
            snapshot,
        }
    };
    Memory {
        timeline: WeatherTimeline::new(epochs.clone().collect(), 1).expect("timeline"),
        analyses: epochs.map(analysis).collect(),
    }
}

/// The production path of a run: load, prepare and adopt, for two cohorts (#586).
#[test]
fn test_weather_stream_validates_each_analysis_once() {
    let context = Arc::new(pollster::block_on(GpuContext::new()).expect("required WGSL adapter"));
    let run = |source, end| {
        let stream = WeatherStream::new(Arc::clone(&context), source, START_SECONDS, end);
        pollster::block_on(stream).expect("stream")
    };
    let mut stream = run(memory(4), START_SECONDS + 3);
    let (brackets, scans) = validations_during(|| {
        let mut brackets = 0;
        while let Some(bracket) = pollster::block_on(stream.next_bracket()).expect("bracket") {
            for _cohort in 0..2 {
                bracket.canonical().expect("canonical bracket");
            }
            brackets += 1;
        }
        brackets
    });
    assert_eq!(
        (brackets, scans),
        (3, 4),
        "one validation for each analysis"
    );

    // A failed check in the source of the run stops it before any resource exists.
    let mut damaged = memory(2);
    damaged.analyses[1].snapshot.fields[0].values[0] = f32::NAN;
    let mut stream = run(damaged, START_SECONDS + 1);
    let error = pollster::block_on(stream.next_bracket()).err();
    let error = error.expect("invalid analysis").to_string();
    assert!(error.contains("vertical geometry"), "{error}");
}

/// One pass over the horizon. Returns epoch, identities and wind bits of every analysis.
fn pass(ctx: &GpuContext, stream: &mut WeatherStream<Memory>) -> Vec<(i64, String, Vec<u32>)> {
    let mut content = Vec::new();
    while let Some(bracket) = pollster::block_on(stream.next_bracket()).expect("bracket") {
        for analysis in bracket.analyses() {
            let [u, v] = pollster::block_on(analysis.uv().read_winds(ctx)).expect("U and V");
            let w = pollster::block_on(analysis.w().read_wind(ctx)).expect("W");
            let bits = [u, v, w].concat().into_iter().map(f32::to_bits).collect();
            content.push((analysis.epoch(), analysis.snapshot().sha256().into(), bits));
        }
    }
    stream.restart().expect("released brackets");
    content
}

/// A cached analysis is used only with the target, source, time and device of this stream (#572).
#[test]
fn test_weather_cache_refuses_every_foreign_analysis() {
    const INDEX: usize = 2;
    let open = || Arc::new(pollster::block_on(GpuContext::new()).expect("required WGSL adapter"));
    let (context, other_device) = (open(), open());
    let cached = |context: &Arc<GpuContext>, source, first: i64| {
        let (start, end) = (START_SECONDS + first, START_SECONDS + 3);
        let stream = WeatherStream::new(Arc::clone(context), source, start, end);
        let mut stream = pollster::block_on(stream).expect("stream");
        let unlimited = WeatherMemory {
            host_bytes: u64::MAX,
            gpu_bytes: u64::MAX,
        };
        stream.set_cache_budget(unlimited).expect("budget");
        let content = pass(context, &mut stream);
        (stream, content)
    };
    let mut changed = memory(4);
    let mut fields = changed.analyses[INDEX].snapshot.fields.iter_mut();
    let wind = fields.find(|field| field.id == FieldId::WindU);
    flip_last_bit(&mut wind.expect("U").values[7]);

    let (mut stream, expected) = cached(&context, memory(4), 0);
    // The same bytes, but a target of their own.
    let (other_target, same) = cached(&context, memory(4), 0);
    assert!(same == expected);
    let (other_anchor, _) = cached(&context, memory(4), 1);
    let (other_source, _) = cached(&context, changed, 0);
    let (elsewhere, _) = cached(&other_device, memory(4), 0);
    // Hits, preparations and evictions of one more pass, whose content must not change.
    let served = |stream: &mut WeatherStream<Memory>, name: &str| {
        let before = stream.cache_statistics().total;
        assert!(pass(&context, stream) == expected, "{name}: content");
        let after = stream.cache_statistics().total;
        [
            after.hits - before.hits,
            after.prepared - before.prepared,
            after.evictions - before.evictions,
        ]
    };
    assert_eq!(served(&mut stream, "own"), [4, 0, 0]);
    for (name, foreign) in [
        ("target", other_target.cached(INDEX)),
        ("anchor", other_anchor.cached(INDEX)),
        ("source", other_source.cached(INDEX)),
        ("device", elsewhere.cached(INDEX)),
    ] {
        drop(stream.replace_cached(INDEX, foreign));
        assert_eq!(served(&mut stream, name), [3, 1, 1], "{name}");
        assert_eq!(served(&mut stream, name), [4, 0, 0], "{name}");
    }

    // Target and device are right, but two analyses have changed places.
    let own = stream.cached(INDEX);
    let earlier = stream.replace_cached(INDEX - 1, own);
    drop(stream.replace_cached(INDEX, earlier));
    assert_eq!(served(&mut stream, "time"), [2, 2, 2]);
    assert_eq!(served(&mut stream, "time"), [4, 0, 0]);

    // Whoever got the raw buffer could have written to it.
    let _ = stream.cached(INDEX).uv().u();
    assert_eq!(served(&mut stream, "lent"), [3, 1, 1]);
    assert_eq!(served(&mut stream, "lent"), [4, 0, 0]);
}

/// Host data are used only for the analysis that this stream verified: same time, snapshot, geometry
/// and native motion (#662). Everything else is prepared from the source again.
#[test]
fn test_weather_host_cache_refuses_every_foreign_analysis() {
    const INDEX: usize = 2;
    let context = Arc::new(pollster::block_on(GpuContext::new()).expect("required WGSL adapter"));
    let cached = |source| {
        let (start, end) = (START_SECONDS, START_SECONDS + 3);
        let stream = WeatherStream::new(Arc::clone(&context), source, start, end);
        let mut stream = pollster::block_on(stream)
            .expect("stream")
            .with_host_cache(u64::MAX);
        let first_pass = pass(&context, &mut stream);
        (stream, first_pass)
    };
    let mut changed = memory(4);
    let mut fields = changed.analyses[INDEX].snapshot.fields.iter_mut();
    let wind = fields.find(|field| field.id == FieldId::WindU);
    flip_last_bit(&mut wind.expect("U").values[7]);
    let mut moved = memory(4);
    flip_last_bit(&mut moved.analyses[INDEX].interface_motion.values[7]);

    let (mut stream, expected) = cached(memory(4));
    let own = stream.cached_on_host(INDEX);
    let (other_source, _) = cached(changed);
    let (other_motion, _) = cached(moved);
    let other_time = stream.cached_on_host(INDEX - 1);
    // Hits, complete host preparations and evictions of one more pass.
    let mut seen = [0, 4, 0];
    let mut served = |stream: &mut WeatherStream<Memory>, name: &str| {
        assert!(pass(&context, stream) == expected, "{name}: content");
        let after = stream.host_cache_statistics().expect("host cache").total;
        let count = [after.hits, after.misses, after.evictions];
        let before = std::mem::replace(&mut seen, count);
        [0, 1, 2].map(|part| count[part] - before[part])
    };
    assert_eq!(served(&mut stream, "own"), [4, 0, 0]);
    let source = other_source.cached_on_host(INDEX);
    for (name, foreign) in [
        ("snapshot", Arc::clone(&source)),
        ("native motion", other_motion.cached_on_host(INDEX)),
        ("time", Arc::clone(&other_time)),
        ("geometry of another snapshot", own.mixed(&source)),
        ("geometry of another time", own.mixed(&other_time)),
        ("snapshot of another geometry", source.mixed(&own)),
    ] {
        stream.replace_on_host(INDEX, foreign);
        assert_eq!(served(&mut stream, name), [3, 1, 1], "{name}");
        assert_eq!(served(&mut stream, name), [4, 0, 0], "{name}");
    }
}
