//! Host-only comparison of snapshot identity implementations on the stage B analyses (#547).
//!
//! * A: compact JSON in one buffer, then SHA-256. The recorded identity.
//! * B: the same JSON bytes, streamed into SHA-256. The verifier of historical evidence.
//! * C: the versioned binary identity of all new data (#553).
//!
//! C runs the production function, and B is compared with the production verifier.
//!
//! It exists in test builds only, so the counting allocator never reaches the runner. The timing
//! needs the prepared stage B data and is ignored by default; see
//! `docs/benchmarks/meteorology-identity-553-v1.md`.

use super::{milliseconds, read_bundle, sha256_hex, Preparation};
use flexpart_gpu::meteorology::{
    CanonicalContent, ContentIdentityScheme, FieldId, IdentifiedSnapshot, Requirements,
};
use serde::Serialize;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    alloc::{GlobalAlloc, Layout, System},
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
pub(super) fn allocations(action: impl FnOnce()) -> Value {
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

fn binary<T: CanonicalContent>(value: &T) -> String {
    ContentIdentityScheme::CURRENT
        .sha256(value)
        .expect("binary")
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

pub(super) fn timed<T>(action: impl FnOnce() -> T) -> (T, f64) {
    let timer = Instant::now();
    let result = black_box(action());
    (result, milliseconds(timer))
}

/// All variants on one value. `warm` keeps its pages, so it shows JSON without allocation.
fn measure<T: CanonicalContent>(value: &T, warm: &mut Vec<u8>) -> Value {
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
    let (binary, c_total) = timed(|| binary(value));
    assert_eq!(discarded, json_bytes as u64);
    for other in [a_total_digest, streamed, unbuffered] {
        assert_eq!(
            other, digest,
            "same JSON bytes must give the recorded identity"
        );
    }
    json!({"sha256": digest, "json_bytes": json_bytes, "binary_sha256": binary,
        "a_serialize_ms": a_serialize, "a_serialize_without_allocation_ms": warm_serialize,
        "a_digest_ms": a_digest, "a_total_ms": a_total, "b_serialize_ms": b_serialize,
        "b_total_ms": b_total, "b_unbuffered_total_ms": b_unbuffered, "c_total_ms": c_total})
}

fn counted<T: CanonicalContent>(value: &T) -> Value {
    json!({
        "a": allocations(|| drop(json_then_digest(value))),
        "b": allocations(|| drop(json_streamed(value, BUFFER_BYTES))),
        "c": allocations(|| drop(binary(value))),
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
        let recorded = binary(&snapshot);
        ContentIdentityScheme::CanonicalJsonV1
            .verify(&snapshot, &json_then_digest(&snapshot))
            .expect("historical identity");
        let last = rows.last_mut().expect("row");
        last["allocations"] = json!({"snapshot": counted(&snapshot), "motion": counted(&motion)});
        // The production function on the same data, with its own time.
        let (identified, production) =
            timed(|| IdentifiedSnapshot::new(snapshot).expect("identity"));
        assert_eq!(identified.sha256(), recorded);
        last["production_ms"] = json!(production);
    }
    assert_eq!(rows.len(), 9 * REPETITIONS, "nine analyses");
    let report = json!({"schema": "flexpart-gpu.meteorology-identity-553.v1", "workload": "M1-SCALE-B-466-v1",
        "preparation_sha256": sha256_hex(&text), "buffer_bytes": BUFFER_BYTES, "rows": rows});
    fs::write(output, serde_json::to_vec_pretty(&report).expect("report")).expect("output");
}
