//! Time of byte-identical SHA-256 implementations on the digests of the meteorology preparation (#587).
//!
//! `sha256-benchmark <prepared folder> <new report> [--synthetic]`
//!
//! Every implementation computes the five production digests of each analysis: file, snapshot, motion,
//! U/V lanes and W lanes. The encoder, the reader and the lane packing are the production sources
//! (`generate.rs`). A wrong digest stops the run. Without `--synthetic` the snapshot and motion
//! identities must also equal the receipt of #553, under both schemes.

mod implementations;
mod portable;
mod workload;

use anyhow::{ensure, Context, Result};
use implementations::{Digest, Output, Writer};
use serde_json::{json, Value};
use std::{
    alloc::{GlobalAlloc, Layout, System},
    collections::BTreeMap,
    fs,
    hint::black_box,
    path::Path,
    sync::atomic::{AtomicUsize, Ordering::Relaxed},
    time::Instant,
};

struct CountingAllocator;
static CALLS: AtomicUsize = AtomicUsize::new(0);
static REQUESTED: AtomicUsize = AtomicUsize::new(0);
#[global_allocator]
static ALLOCATOR: CountingAllocator = CountingAllocator;

// SAFETY: every call goes unchanged to the system allocator.
unsafe impl GlobalAlloc for CountingAllocator {
    unsafe fn alloc(&self, layout: Layout) -> *mut u8 {
        CALLS.fetch_add(1, Relaxed);
        REQUESTED.fetch_add(layout.size(), Relaxed);
        System.alloc(layout)
    }
    unsafe fn dealloc(&self, pointer: *mut u8, layout: Layout) {
        System.dealloc(pointer, layout);
    }
}

/// CPU time of this process, all threads [s].
#[cfg(windows)]
fn cpu_seconds() -> f64 {
    #[link(name = "kernel32")]
    extern "system" {
        fn GetCurrentProcess() -> isize;
        fn GetProcessTimes(p: isize, c: *mut u64, e: *mut u64, k: *mut u64, u: *mut u64) -> i32;
    }
    let mut times = [0_u64; 4];
    let [created, exited, kernel, user] = &mut times;
    // SAFETY: four valid FILETIME targets of 8 bytes.
    let ok = unsafe { GetProcessTimes(GetCurrentProcess(), created, exited, kernel, user) };
    assert_ne!(ok, 0, "GetProcessTimes");
    (times[2] + times[3]) as f64 * 1e-7
}
#[cfg(not(windows))]
fn cpu_seconds() -> f64 {
    let text = fs::read_to_string("/proc/self/schedstat").expect("schedstat");
    let nanoseconds: f64 = text.split(' ').next().expect("time").parse().expect("time");
    nanoseconds * 1e-9
}

/// Digest of a contiguous buffer in updates of the given size.
fn chunked<H: Digest>(bytes: &[u8], size: usize) -> Output {
    let mut hash = H::new();
    bytes.chunks(size).for_each(|chunk| hash.update(chunk));
    hash.finalize()
}

fn one_update<H: Digest>(bytes: &[u8]) -> Output {
    let mut hash = H::new();
    hash.update(bytes);
    hash.finalize()
}

/// The JSON identity of evidence from before #553, with its production buffer.
fn historical_json<H: Digest>(value: &impl serde::Serialize) -> String {
    let mut text = std::io::BufWriter::with_capacity(64 * 1024, Writer(H::new()));
    serde_json::to_writer(&mut text, value).expect("json");
    let Ok(writer) = text.into_inner() else {
        panic!("a digest accepts all bytes")
    };
    format!("{:x}", writer.0.finalize())
}

#[derive(Clone, Copy)]
struct Implementation {
    name: &'static str,
    contiguous: fn(&[u8]) -> Output,
    chunked: fn(&[u8], usize) -> Output,
    snapshot: fn(&workload::Analysis) -> String,
    motion: fn(&workload::Analysis) -> String,
    json: fn(&workload::Analysis) -> [String; 2],
    #[cfg_attr(not(test), allow(dead_code))]
    vector: fn(&str, &str) -> [String; 2],
}

macro_rules! implementations {
    ($($name:ident)*) => {
        mod encoders {
            $(pub mod $name { include!(concat!(env!("OUT_DIR"), "/encoder_", stringify!($name), ".rs"));
                pub fn identity<T: serde::Serialize>(value: &T) -> String {
                    sha256(value).expect("canonical content")
                } })*
        }
        const ALL: &[Implementation] = &[$({
            use implementations::$name::Sha256;
            Implementation {
                name: stringify!($name),
                contiguous: one_update::<Sha256>,
                chunked: chunked::<Sha256>,
                snapshot: |a| encoders::$name::identity(&a.snapshot),
                motion: |a| encoders::$name::identity(&a.motion),
                json: |a| [historical_json::<Sha256>(&a.snapshot), historical_json::<Sha256>(&a.motion)],
                vector: |kind, text| {
                    use flexpart_gpu::meteorology::{vertical::NativeVerticalMotion, Snapshot};
                    if kind == "snapshot" {
                        let value: Snapshot = serde_json::from_str(text).expect("snapshot");
                        [historical_json::<Sha256>(&value), encoders::$name::identity(&value)]
                    } else {
                        let value: NativeVerticalMotion = serde_json::from_str(text).expect("motion");
                        [historical_json::<Sha256>(&value), encoders::$name::identity(&value)]
                    }
                },
            }
        }),*];
    };
}
implementations!(sha2_010 sha2_011 ring aws_lc portable portable_bmi2 system no_hash);

const NO_HASH: &str = "no_hash";
const REPETITIONS: usize = 2;
/// 65,536 is the block of the canonical encoder, 64 one SHA-256 block, 1,000 is not aligned to it.
const CHUNK_BYTES: [usize; 5] = [64, 1_000, 4_096, 65_536, 1 << 20];

fn available() -> impl Iterator<Item = &'static Implementation> {
    ALL.iter()
        .filter(|one| cfg!(windows) || one.name != "system")
}

fn timed<T>(action: impl FnOnce() -> T) -> (T, f64) {
    let timer = Instant::now();
    let result = black_box(action());
    (result, timer.elapsed().as_secs_f64())
}

/// The five digests of one analysis with their wall times [s].
fn five(one: &Implementation, analysis: &workload::Analysis) -> [(String, f64); 5] {
    let contiguous = |bytes: &[u8]| {
        let (digest, seconds) = timed(|| (one.contiguous)(black_box(bytes)));
        (format!("{digest:x}"), seconds)
    };
    [
        contiguous(&analysis.file),
        timed(|| (one.snapshot)(analysis)),
        timed(|| (one.motion)(analysis)),
        contiguous(bytemuck::cast_slice(&analysis.uv_lanes)),
        contiguous(bytemuck::cast_slice(&analysis.w_lanes)),
    ]
}
const PARTS: [&str; 5] = ["file", "snapshot", "motion", "uv_lanes", "w_lanes"];

fn features() -> BTreeMap<&'static str, bool> {
    #[cfg(target_arch = "x86_64")]
    macro_rules! detect { ($($f:tt)*) => { BTreeMap::from([$(($f, is_x86_feature_detected!($f))),*]) } }
    #[cfg(target_arch = "x86_64")]
    return detect!("sha" "ssse3" "avx" "avx2" "bmi1" "bmi2" "avx512f");
    #[cfg(not(target_arch = "x86_64"))]
    BTreeMap::new()
}

fn main() -> Result<()> {
    let arguments: Vec<String> = std::env::args().skip(1).collect();
    let (prepared, output, synthetic) = match arguments.as_slice() {
        [prepared, output] => (prepared, output, false),
        [prepared, output, flag] if flag == "--synthetic" => (prepared, output, true),
        _ => anyhow::bail!("usage: sha256-benchmark <prepared folder> <new report> [--synthetic]"),
    };
    ensure!(!Path::new(output).exists(), "{output} exists");
    let analyses = workload::load(Path::new(prepared))?;
    ensure!(
        analyses.len() == 9,
        "stage B has nine analyses, found {}",
        analyses.len()
    );
    let receipt: Value = serde_json::from_str(include_str!(
        "../../../../fixtures/scale/meteorology-identity-553-v1/receipt.json"
    ))?;

    let implementations: Vec<_> = available().collect();
    let mut rows = Vec::new();
    let mut digests = Vec::new();
    for (index, analysis) in analyses.iter().enumerate() {
        let mut expected: Option<Vec<String>> = None;
        // One excluded pass at the start. The order moves by one place for each repetition.
        for repetition in usize::from(index > 0)..=REPETITIONS {
            for place in 0..implementations.len() {
                let one = implementations[(place + index + repetition) % implementations.len()];
                let cpu = cpu_seconds();
                let results = five(one, analysis);
                let cpu = cpu_seconds() - cpu;
                if one.name != NO_HASH {
                    let found: Vec<String> = results.iter().map(|(d, _)| d.clone()).collect();
                    let expected = expected.get_or_insert_with(|| found.clone());
                    ensure!(found == *expected, "{} differs", one.name);
                }
                if repetition > 0 {
                    let wall: BTreeMap<_, _> = PARTS
                        .into_iter()
                        .zip(results.iter().map(|(_, s)| *s))
                        .collect();
                    rows.push(json!({"analysis": analysis.stamp, "repetition": repetition,
                        "implementation": one.name, "wall_s": wall, "cpu_s": cpu}));
                }
            }
        }
        let expected = expected.context("digests")?;
        ensure!(
            expected[0] == analysis.recorded_file_sha256,
            "file differs from its receipt"
        );
        if !synthetic {
            for (part, found) in [("snapshot", &expected[1]), ("motion", &expected[2])] {
                let recorded = &receipt["host"][part]["identities"][&analysis.stamp];
                ensure!(
                    recorded["canonical-binary-v1"] == **found,
                    "{part} differs from #553"
                );
            }
        }
        digests.push(json!({"analysis": analysis.stamp,
            "sha256": PARTS.into_iter().zip(expected).collect::<BTreeMap<_, _>>()}));
    }

    let first = &analyses[0];
    let mut chunks = Vec::new();
    for size in CHUNK_BYTES {
        for repetition in 0..3 {
            for place in 0..implementations.len() {
                let one = implementations[(place + repetition) % implementations.len()];
                let (digest, seconds) = timed(|| (one.chunked)(black_box(&first.file), size));
                ensure!(
                    one.name == NO_HASH || format!("{digest:x}") == first.recorded_file_sha256,
                    "{} differs in chunks of {size}",
                    one.name
                );
                chunks.push(
                    json!({"implementation": one.name, "chunk_bytes": size, "wall_s": seconds}),
                );
            }
        }
    }

    let mut allocations = BTreeMap::new();
    for one in &implementations {
        let mut count = |part: &str, action: &dyn Fn()| {
            let before = (CALLS.load(Relaxed), REQUESTED.load(Relaxed));
            action();
            let after = (CALLS.load(Relaxed), REQUESTED.load(Relaxed));
            allocations.insert(
                format!("{}/{part}", one.name),
                json!({
                "calls": after.0 - before.0, "requested_bytes": after.1 - before.1}),
            );
        };
        count("file", &|| {
            black_box((one.contiguous)(&first.file));
        });
        count("snapshot", &|| {
            black_box((one.snapshot)(first));
        });
        // The historical JSON identities of one analysis, not timed.
        if !synthetic && one.name != NO_HASH {
            let [snapshot, motion] = (one.json)(first);
            for (part, found) in [("snapshot", snapshot), ("motion", motion)] {
                let recorded = &receipt["host"][part]["identities"][&first.stamp];
                ensure!(
                    recorded["canonical-json-v1"] == *found,
                    "{} JSON {part}",
                    one.name
                );
            }
        }
    }

    let bytes: BTreeMap<_, _> = PARTS
        .into_iter()
        .zip([
            first.file.len(),
            workload::encoded_bytes(first.snapshot.fields.iter().map(|f| f.values.len()).sum()),
            workload::encoded_bytes(first.motion.values.len()),
            size_of_val(first.uv_lanes.as_slice()),
            size_of_val(first.w_lanes.as_slice()),
        ])
        .collect();
    let report = json!({"schema": "flexpart-gpu.sha256-benchmark-587.v1", "synthetic": synthetic,
        "os": std::env::consts::OS, "cpu_features": features(), "bytes_per_analysis": bytes,
        "frozen_identities_checked": !synthetic, "rows": rows, "chunks": chunks,
        "allocations": allocations, "digests": digests});
    fs::write(output, serde_json::to_vec_pretty(&report)?)?;
    Ok(())
}

#[cfg(test)]
mod tests;
