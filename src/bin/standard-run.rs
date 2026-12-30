//! A declared forward run with turbulence on native weather (#113 P7).
//!
//! `standard-run plan|simulate WORKLOAD DATASET.json NEW_FOLDER`. One release, one driver, one cohort:
//! `PreparedDatasetSource` -> `WeatherStream` with PBL grids and air density -> `ForwardTimeLoopDriver`.
//! Every step gets the canonical bracket alone. This program declares, plans, checks and reports. It has no physics.
//!
//! **The turbulence is not complete.** [`MISSING`] names the missing parts. Each receipt repeats them, so no
//! result of this program is a comparison with FLEXPART 11.2.
//!
//! The memory plan comes before any allocation on the device. `receipt.json` is written last, and only for
//! a run whose device verdict, mass ledger and final particles agree. Every error leaves `failure.json`.
//! `docs/standard-runs.md` owns the format.
#![warn(clippy::all, clippy::pedantic)]

#[cfg(feature = "eccodes")]
#[path = "m1-scale-run/host_memory.rs"]
mod host_memory;

#[cfg(feature = "eccodes")]
#[path = "standard-run/run.rs"]
mod run;

const USAGE: &str = "usage: standard-run plan|simulate WORKLOAD.json DATASET.json NEW_FOLDER";

/// Switches that select another path or wait after every step. `FLEXPART_GPU_SOFTWARE` is read apart.
#[cfg(feature = "eccodes")]
const DISABLED_SWITCHES: [&str; 4] = [
    "FLEXPART_GPU_PROFILE",
    "FLEXPART_GPU_PBL_CPU",
    "FLEXPART_GPU_VALIDATION",
    "FLEXPART_GPU_COMPACTION",
];

#[cfg(feature = "eccodes")]
fn main() -> anyhow::Result<()> {
    use anyhow::{bail, ensure};
    let arguments: Vec<_> = std::env::args().skip(1).collect();
    let [mode, workload, dataset, folder] = arguments.as_slice() else {
        bail!("{USAGE}");
    };
    let plan_only = match mode.as_str() {
        "plan" => true,
        "simulate" => false,
        _ => bail!("{USAGE}"),
    };
    for name in DISABLED_SWITCHES {
        ensure!(
            std::env::var(name).as_deref() == Ok("0"),
            "{name} must be explicitly 0"
        );
    }
    let adapter = match std::env::var("FLEXPART_GPU_SOFTWARE").as_deref() {
        Ok("0") => run::Adapter::HardwareVulkan,
        Ok("1") => run::Adapter::Software,
        _ => bail!("FLEXPART_GPU_SOFTWARE must be explicitly 0 or 1"),
    };
    pollster::block_on(run::execute(&run::Request {
        plan_only,
        workload: workload.into(),
        dataset: dataset.into(),
        folder: folder.into(),
        adapter,
    }))
}

#[cfg(not(feature = "eccodes"))]
fn main() -> anyhow::Result<()> {
    anyhow::bail!("standard-run needs a build with the feature eccodes; {USAGE}")
}
