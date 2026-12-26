//! Issue #601 probe: optional capabilities of `wgpu` 31 on one adapter.
//!
//! This binary is **not** part of the production path. It opens its own devices, because the
//! production `GpuContext` must not request optional features. Modes:
//!
//! * `inventory` lists the features, limits and downlevel flags of every adapter of the backend,
//!   and what the production context requests;
//! * `checks` runs one small kernel per capability and compares every result word with the host.
//!   A capability that the adapter does not offer is `unsupported`, never passed;
//! * `timing` measures the few costs that a recommendation of the report depends on.
//!
//! Report: `docs/research/wgpu-31-capabilities-601.md`.
//!
//! Run: `cargo run --release --bin wgpu-capability-probe -- checks <new-report.json>`.
//! `WGPU_BACKEND` is `vulkan` or `dx12`. `PROBE_ADAPTER` is a part of the adapter name.
//! `PROBE_DXC` is the path of a `dxcompiler.dll`; without it DX12 uses FXC like production.

#![warn(clippy::all, clippy::pedantic)]
// Bit patterns, wrapped integers and rounded counts are the subject of this probe.
#![allow(
    clippy::cast_possible_truncation,
    clippy::cast_precision_loss,
    clippy::cast_sign_loss
)]

use anyhow::{bail, ensure, Context, Result};
use serde_json::json;
use std::path::Path;

#[path = "wgpu-capability-probe/checks.rs"]
mod checks;
#[path = "wgpu-capability-probe/device.rs"]
mod device;
#[path = "wgpu-capability-probe/inventory.rs"]
mod inventory;
#[path = "wgpu-capability-probe/timing.rs"]
mod timing;

fn main() -> Result<()> {
    let arguments: Vec<String> = std::env::args().skip(1).collect();
    let [mode, output] = arguments.as_slice() else {
        bail!("usage: wgpu-capability-probe <inventory|checks|timing> <new-report.json>");
    };
    ensure!(!Path::new(output).exists(), "{output} already exists");
    let result = match mode.as_str() {
        "inventory" => inventory::run()?,
        "checks" => checks::run()?,
        "timing" => timing::run()?,
        other => bail!("unknown mode {other}"),
    };
    let report = json!({
        "schema": format!("flexpart-gpu.wgpu-capabilities-601.{mode}.v1"),
        "wgpu": "31.0.1",
        "revision": std::env::var("FLEXPART_GPU_CANDIDATE_REVISION").ok(),
        "backend": std::env::var("WGPU_BACKEND").ok(),
        "dx12_compiler": std::env::var("PROBE_DXC").map_or("fxc".into(), |path| format!("dxc {path}")),
        "result": result,
    });
    std::fs::write(output, serde_json::to_string_pretty(&report)? + "\n")
        .with_context(|| format!("cannot write {output}"))?;
    println!("{output}");
    // The report keeps the details of a failed check. The process must fail as well.
    ensure!(
        mode != "checks" || report["result"]["failed"] == 0,
        "a capability check failed, see {output}"
    );
    Ok(())
}
