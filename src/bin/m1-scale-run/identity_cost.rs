//! Host-only comparison of snapshot identity implementations on the stage B analyses (#547).
//!
//! * A: compact JSON in one buffer, then SHA-256. The recorded identity.
//! * B: the same JSON bytes, streamed into SHA-256.
//! * C: the versioned binary research candidate of [`canonical_binary`].
//!
//! It exists in test builds only, so the counting allocator never reaches the runner. The timing
//! needs the prepared stage B data and is ignored by default; see
//! `docs/benchmarks/snapshot-identity-547-v1.md`.

use super::canonical_binary;
use super::{milliseconds, read_bundle, sha256_hex, Preparation};
use flexpart_gpu::meteorology::{
    vertical::NativeVerticalMotion, Accumulation, FieldId, IdentifiedSnapshot, Requirements,
    Snapshot, Unit, VerticalOrdering,
};
use serde::Serialize;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    alloc::{GlobalAlloc, Layout, System},
    collections::BTreeSet,
    fs,
    hint::black_box,
    io::{BufWriter, Write},
    path::PathBuf,
    sync::atomic::{AtomicUsize, Ordering::Relaxed},
    time::Instant,
};

const BUFFER_BYTES: usize = 64 * 1024;
const REPETITIONS: usize = 3;

struct CountingAllocator;
static CALLS: AtomicUsize = AtomicUsize::new(0);
static REQUESTED: AtomicUsize = AtomicUsize::new(0);
static LIVE: AtomicUsize = AtomicUsize::new(0);
static PEAK: AtomicUsize = AtomicUsize::new(0);

#[global_allocator]
static ALLOCATOR: CountingAllocator = CountingAllocator;

fn count(added: usize, removed: usize) {
    CALLS.fetch_add(1, Relaxed);
    REQUESTED.fetch_add(added, Relaxed);
    LIVE.fetch_add(added, Relaxed);
    let live = LIVE.fetch_sub(removed, Relaxed) - removed;
    PEAK.fetch_max(live, Relaxed);
}

// SAFETY: every call goes unchanged to the system allocator. The counters touch no memory of it.
unsafe impl GlobalAlloc for CountingAllocator {
    unsafe fn alloc(&self, layout: Layout) -> *mut u8 {
        count(layout.size(), 0);
        System.alloc(layout)
    }
    unsafe fn alloc_zeroed(&self, layout: Layout) -> *mut u8 {
        count(layout.size(), 0);
        System.alloc_zeroed(layout)
    }
    unsafe fn realloc(&self, pointer: *mut u8, layout: Layout, size: usize) -> *mut u8 {
        count(size, layout.size());
        System.realloc(pointer, layout, size)
    }
    unsafe fn dealloc(&self, pointer: *mut u8, layout: Layout) {
        LIVE.fetch_sub(layout.size(), Relaxed);
        System.dealloc(pointer, layout);
    }
}

/// Allocation calls, requested bytes and highest additional live bytes of one action.
/// A buffer that moves while it grows needs its old size on top for a moment.
fn allocations(action: impl FnOnce()) -> Value {
    let (calls, requested, live) = (
        CALLS.load(Relaxed),
        REQUESTED.load(Relaxed),
        LIVE.load(Relaxed),
    );
    PEAK.store(live, Relaxed);
    action();
    json!({"calls": CALLS.load(Relaxed) - calls, "requested_bytes": REQUESTED.load(Relaxed) - requested,
        "peak_additional_bytes": PEAK.load(Relaxed) - live})
}

fn json_then_digest<T: Serialize>(value: &T) -> String {
    sha256_hex(&serde_json::to_vec(value).expect("json"))
}

fn json_streamed<T: Serialize>(value: &T, buffer_bytes: usize) -> String {
    let mut writer = BufWriter::with_capacity(buffer_bytes, Sha256::new());
    serde_json::to_writer(&mut writer, value).expect("json");
    format!("{:x}", writer.into_inner().expect("digest").finalize())
}

fn json_unbuffered<T: Serialize>(value: &T) -> String {
    let mut digest = Sha256::new();
    serde_json::to_writer(&mut digest, value).expect("json");
    format!("{:x}", digest.finalize())
}

/// Counts bytes and discards them: the streamed JSON without its digest.
#[derive(Debug)]
struct Discard(u64);

impl Write for Discard {
    fn write(&mut self, bytes: &[u8]) -> std::io::Result<usize> {
        self.0 += black_box(bytes).len() as u64;
        Ok(bytes.len())
    }
    fn flush(&mut self) -> std::io::Result<()> {
        Ok(())
    }
}

fn timed<T>(action: impl FnOnce() -> T) -> (T, f64) {
    let timer = Instant::now();
    let result = black_box(action());
    (result, milliseconds(timer))
}

/// All variants on one value. `warm` keeps its pages, so it shows JSON without allocation.
fn measure<T: Serialize>(value: &T, warm: &mut Vec<u8>) -> Value {
    let (bytes, a_serialize) = timed(|| serde_json::to_vec(value).expect("json"));
    let (digest, a_digest) = timed(|| sha256_hex(&bytes));
    let json_bytes = bytes.len();
    drop(bytes);
    let (a_total_digest, a_total) = timed(|| json_then_digest(value));
    warm.clear();
    let ((), warm_serialize) = timed(|| serde_json::to_writer(&mut *warm, value).expect("json"));
    let (discarded, b_serialize) = timed(|| {
        let mut writer = BufWriter::with_capacity(BUFFER_BYTES, Discard(0));
        serde_json::to_writer(&mut writer, value).expect("json");
        writer.into_inner().expect("discard").0
    });
    let (streamed, b_total) = timed(|| json_streamed(value, BUFFER_BYTES));
    let (unbuffered, b_unbuffered) = timed(|| json_unbuffered(value));
    let ((_, binary_bytes), c_total) = timed(|| canonical_binary::identity(value).expect("binary"));
    assert_eq!(discarded, json_bytes as u64);
    for other in [a_total_digest, streamed, unbuffered] {
        assert_eq!(
            other, digest,
            "same JSON bytes must give the recorded identity"
        );
    }
    json!({"sha256": digest, "json_bytes": json_bytes, "binary_bytes": binary_bytes,
        "a_serialize_ms": a_serialize, "a_serialize_without_allocation_ms": warm_serialize,
        "a_digest_ms": a_digest, "a_total_ms": a_total, "b_serialize_ms": b_serialize,
        "b_total_ms": b_total, "b_unbuffered_total_ms": b_unbuffered, "c_total_ms": c_total})
}

fn counted<T: Serialize>(value: &T) -> Value {
    json!({
        "a": allocations(|| drop(json_then_digest(value))),
        "b": allocations(|| drop(json_streamed(value, BUFFER_BYTES))),
        "c": allocations(|| drop(canonical_binary::identity(value).expect("binary"))),
    })
}

#[test]
#[ignore = "timing on the prepared stage B analyses, needs FLEXPART_GPU_547_PREPARED and _OUTPUT"]
fn measure_stage_b_identity_cost() {
    let folder =
        |name: &str| PathBuf::from(std::env::var(name).unwrap_or_else(|_| panic!("{name}")));
    let prepared = folder("FLEXPART_GPU_547_PREPARED");
    let output = folder("FLEXPART_GPU_547_OUTPUT");
    let text = fs::read(prepared.join("preparation.json")).expect("preparation");
    let preparation: Preparation = serde_json::from_slice(&text).expect("preparation");
    // The nine analyses of the 24 h run.
    let used = "19941023180000".."19941024180001";
    let wind = Requirements {
        required_fields: std::iter::once(FieldId::WindU).collect(),
    };
    let mut warm = Vec::new();
    let mut rows = Vec::new();
    for (stamp, member) in &preparation.members {
        if !used.contains(&format!("{stamp:0<14}").as_str()) {
            continue;
        }
        let path = prepared
            .join("members")
            .join(stamp)
            .join(&preparation.bundle.file);
        let (snapshot, motion) = read_bundle(&preparation, member, &path).expect("bundle");
        // One excluded warm-up pass before everything else.
        for repetition in usize::from(!rows.is_empty())..=REPETITIONS {
            let snapshot_row = measure(&snapshot, &mut warm);
            let motion_row = measure(&motion, &mut warm);
            let ((), validate) = timed(|| snapshot.validate(&wind).expect("valid"));
            if repetition > 0 {
                rows.push(
                    json!({"analysis": stamp, "repetition": repetition, "validate_ms": validate,
                    "snapshot": snapshot_row, "motion": motion_row}),
                );
            }
        }
        let recorded = json_then_digest(&snapshot);
        let last = rows.last_mut().expect("row");
        last["allocations"] = json!({"snapshot": counted(&snapshot), "motion": counted(&motion)});
        // The production function on the same data, with its own time.
        let (identified, production) =
            timed(|| IdentifiedSnapshot::new(snapshot).expect("identity"));
        assert_eq!(identified.sha256(), recorded);
        last["production_ms"] = json!(production);
    }
    assert_eq!(rows.len(), 9 * REPETITIONS, "nine analyses");
    let report = json!({"schema": "flexpart-gpu.snapshot-identity-547.v1", "workload": "M1-SCALE-B-466-v1",
        "preparation_sha256": sha256_hex(&text), "buffer_bytes": BUFFER_BYTES, "rows": rows});
    fs::write(output, serde_json::to_vec_pretty(&report).expect("report")).expect("output");
}

/// Snapshots that use every optional part of the contract.
fn fixtures() -> [Snapshot; 2] {
    [
        include_str!("../../../fixtures/vertical/synthetic-column-v1.json"),
        include_str!("../../../fixtures/meteorology/era5-etex-native-v1.json"),
    ]
    .map(|text| serde_json::from_str(text).expect("fixture"))
}

fn binary(value: &impl Serialize) -> String {
    canonical_binary::identity(value).expect("binary").0
}

#[test]
fn test_streamed_json_equals_recorded_identity() {
    for snapshot in fixtures() {
        let recorded = json_then_digest(&snapshot);
        for buffer in [1, 63, 64, 65, BUFFER_BYTES] {
            assert_eq!(json_streamed(&snapshot, buffer), recorded, "{buffer}");
        }
        assert_eq!(json_unbuffered(&snapshot), recorded);
        assert_eq!(
            IdentifiedSnapshot::new(snapshot)
                .expect("identity")
                .sha256(),
            recorded
        );
    }
}

/// Every single leaf of the serialized snapshot changes the binary identity.
#[test]
fn test_binary_identity_covers_every_serialized_value() {
    fn leaves(value: &Value, path: String, found: &mut Vec<String>) {
        match value {
            Value::Object(map) => map
                .iter()
                .for_each(|(k, v)| leaves(v, format!("{path}/{k}"), found)),
            // The ends of a long array stand for its elements.
            Value::Array(items) => {
                for index in BTreeSet::from([0, items.len().saturating_sub(1)]) {
                    if let Some(item) = items.get(index) {
                        leaves(item, format!("{path}/{index}"), found);
                    }
                }
            }
            _ => found.push(path),
        }
    }
    let mut changed_leaves = 0;
    for snapshot in fixtures() {
        let original = serde_json::to_value(&snapshot).expect("value");
        let expected = binary(&snapshot);
        assert_eq!(binary(&snapshot.clone()), expected, "deterministic");
        let mut paths = Vec::new();
        leaves(&original, String::new(), &mut paths);
        for path in paths {
            let mut changed = original.clone();
            let leaf = changed.pointer_mut(&path).expect("leaf");
            let candidates = match &*leaf {
                Value::Number(n) if n.is_f64() => vec![json!(n.as_f64().expect("float") + 0.5)],
                Value::Number(n) => vec![json!(n.as_i64().expect("integer") + 1)],
                Value::Bool(b) => vec![json!(!b)],
                Value::Null => vec![
                    json!(1),
                    json!([1.0]),
                    json!("orography"),
                    json!({"reset_epoch_seconds": 1}),
                ],
                // Another variant of whichever enum it is, or free text.
                _ => [
                    "pascal",
                    "meter",
                    "y",
                    "z",
                    "wind_u",
                    "wind_v",
                    "positive_upward",
                    "non_negative",
                    "gregorian",
                    "proleptic_gregorian",
                    "static",
                    "instantaneous",
                    "pressure",
                    "geometric_height",
                    "model_native",
                    "above_ground_level",
                    "increasing",
                    "decreasing",
                    "level_center",
                    "level_interface",
                    "cell_center",
                    "x_face",
                    "zero_to360",
                    "minus180_to180",
                ]
                .map(|text| json!(text))
                .to_vec(),
            };
            let before = leaf.clone();
            let mut parsed = 0;
            for candidate in candidates.into_iter().filter(|c| *c != before) {
                *changed.pointer_mut(&path).expect("leaf") = candidate;
                let Ok(other) = serde_json::from_value::<Snapshot>(changed.clone()) else {
                    continue;
                };
                assert_ne!(binary(&other), expected, "{path}");
                assert_ne!(
                    json_then_digest(&other),
                    json_then_digest(&snapshot),
                    "{path}"
                );
                parsed += 1;
            }
            // `storage_order` has one variant only, so no other value exists.
            assert!(
                parsed > 0 || path.ends_with("storage_order"),
                "{path} was not changed"
            );
            changed_leaves += parsed;
        }
    }
    assert!(changed_leaves > 100, "{changed_leaves}");
}

#[test]
fn test_binary_identity_keeps_float_bits_and_structure() {
    let [snapshot, _] = fixtures();
    let expected = binary(&snapshot);
    let with = |change: &dyn Fn(&mut Snapshot)| {
        let mut changed = snapshot.clone();
        change(&mut changed);
        binary(&changed)
    };
    let changes: [&dyn Fn(&mut Snapshot); 8] = [
        &|s| s.fields[0].values[0] = f32::from_bits(s.fields[0].values[0].to_bits() ^ 1),
        &|s| s.fields.swap(0, 1),
        &|s| drop(s.fields.pop()),
        &|s| s.fields[0].shape.push(1),
        &|s| s.fields[0].unit = Unit::PerMeter,
        &|s| s.schema.version += 1,
        &|s| {
            s.vertical_coordinate.ordering = match s.vertical_coordinate.ordering {
                VerticalOrdering::Increasing => VerticalOrdering::Decreasing,
                VerticalOrdering::Decreasing => VerticalOrdering::Increasing,
            }
        },
        &|s| {
            s.fields[0].time.accumulation = Some(Accumulation {
                reset_epoch_seconds: 0,
            });
        },
    ];
    let mut seen = BTreeSet::from([expected]);
    for (index, change) in changes.iter().enumerate() {
        assert!(seen.insert(with(*change)), "change {index} is not covered");
    }
    // One value may move over a boundary without changing the plain byte sequence.
    let pairs = [
        (
            binary(&(vec![1.0_f32], vec![2.0_f32, 3.0])),
            binary(&(vec![1.0_f32, 2.0], vec![3.0_f32])),
        ),
        (binary(&["ab", "c"]), binary(&["a", "bc"])),
        (binary(&0.0_f32), binary(&-0.0_f32)),
        (binary(&1.0_f32), binary(&1.0_f64)),
        (binary(&1_u64), binary(&1_i64)),
        (binary(&None::<f32>), binary(&Some(0.0_f32))),
    ];
    for (index, (left, right)) in pairs.iter().enumerate() {
        assert_ne!(left, right, "pair {index}");
    }
    // JSON writes both as null. Validation rejects them, but the binary form keeps them apart.
    assert_eq!(
        json_then_digest(&f32::NAN),
        json_then_digest(&f32::INFINITY)
    );
    assert_ne!(binary(&f32::NAN), binary(&f32::INFINITY));
    assert!(
        canonical_binary::identity(&[Some(1), None]).is_err(),
        "mixed sequence"
    );
    assert!(
        canonical_binary::identity(&'x').is_err(),
        "type outside the contract"
    );
}

/// A changed encoding needs a new format version, and then a new value here. The value was also
/// computed by a separate program that follows only the format description.
#[test]
fn test_binary_identity_is_pinned_to_its_version() {
    let motion: NativeVerticalMotion = serde_json::from_value(json!({
        "kind": "pressure_velocity_omega", "unit": "pascal_per_second",
        "sign": "positive_pressure_increasing", "vertical_staggering": "level_interface",
        "values": [0.0, -0.0, 1.5, 1e-45], "provenance": {"source_id": "pinned"}
    }))
    .expect("motion");
    assert_eq!(
        binary(&motion),
        "d4c295b0fb2b6b9ddccc7c8d30e9a22138bf28836bff68e292332ab1cebf4432"
    );
}
