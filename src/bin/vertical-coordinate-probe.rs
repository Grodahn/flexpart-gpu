//! Issue #405 probe: representations of the vertical particle coordinate.
//!
//! This binary is **not** part of the production path. It compares storage formats of the
//! height above ground [m] with the same binary32 displacements:
//!
//! * `numerics` adds predeclared displacement sequences on the device, compares every stored
//!   state with binary64 additions of the same operands and with a host emulation of the
//!   kernel, and replays retained vertical operands of the pinned FLEXPART 11.2 original;
//! * `performance` times one vertical Petterssen update per particle on resident 96-byte
//!   records.
//!
//! Report and decision: `docs/research/vertical-coordinate-precision-405.md`.
//!
//! Run: `cargo run --release --bin vertical-coordinate-probe -- numerics <new-report.json>`.

#![warn(clippy::all, clippy::pedantic)]
// Rounding to binary32 and back is the subject of this probe.
#![allow(clippy::cast_possible_truncation, clippy::cast_precision_loss)]

use anyhow::{bail, ensure, Context, Result};
use flexpart_gpu::gpu::{GpuAdapterEvidence, GpuContext};
use serde_json::{json, Value};
use std::path::Path;

#[path = "vertical-coordinate-probe/cases.rs"]
mod cases;
#[path = "vertical-coordinate-probe/device.rs"]
mod device;
#[path = "vertical-coordinate-probe/heights.rs"]
mod heights;
#[path = "vertical-coordinate-probe/numerics.rs"]
mod numerics;
#[path = "vertical-coordinate-probe/performance.rs"]
mod performance;

/// SHA-256 of a byte string as lowercase hexadecimal text.
fn sha256(bytes: &[u8]) -> String {
    use sha2::{Digest, Sha256};
    use std::fmt::Write;
    Sha256::digest(bytes)
        .iter()
        .fold(String::new(), |mut text, byte| {
            let _ = write!(text, "{byte:02x}");
            text
        })
}

/// Hash of a kernel source with LF line ends, equal on every checkout.
fn source_hash(source: &str) -> String {
    sha256(source.replace("\r\n", "\n").as_bytes())
}

/// Hash of every kernel source, so that a report names the exact shaders it measured.
fn shader_hashes() -> Value {
    let mut hashes = serde_json::Map::new();
    for height in heights::ALL {
        hashes.insert(height.name().into(), source_hash(height.wgsl()).into());
    }
    for (name, source) in [
        ("accumulate", numerics::KERNEL),
        ("benchmark", performance::KERNEL),
    ] {
        hashes.insert(name.into(), source_hash(source).into());
    }
    hashes.into()
}

fn main() -> Result<()> {
    let arguments: Vec<String> = std::env::args().skip(1).collect();
    let [mode, output] = arguments.as_slice() else {
        bail!("usage: vertical-coordinate-probe <numerics|performance> <new-report.json>");
    };
    ensure!(!Path::new(output).exists(), "{output} already exists");
    let context = pollster::block_on(GpuContext::new())?;
    let result = match mode.as_str() {
        "numerics" => numerics::run(&context)?,
        "performance" => performance::run(&context)?,
        other => bail!("unknown mode {other}"),
    };
    let info = context.adapter_info();
    let report = json!({
        "schema": format!("flexpart-gpu.vertical-coordinate-405.{mode}.v1"),
        "revision": std::env::var("FLEXPART_GPU_CANDIDATE_REVISION").ok(),
        "adapter": GpuAdapterEvidence::from_context(&context),
        "driver": [info.driver, info.driver_info],
        "software_adapter": context.is_software_adapter(),
        "shader_sha256": shader_hashes(),
        "result": result,
    });
    std::fs::write(output, serde_json::to_string(&report)? + "\n")
        .with_context(|| format!("cannot write {output}"))?;
    println!("{output}");
    Ok(())
}
