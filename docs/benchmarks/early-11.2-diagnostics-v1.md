# Early FLEXPART 11.2 benchmark diagnostics (#199)

**Verdict: NON_COMPARABLE.** The paired performance baseline is blocked by
different meteorological representations, measured initial states and outputs.
The two diagnostic series time the existing workloads separately. Both use
forward, inert-tracer transport for 12 steps of 300 s at each registered count.

## Workload admission

| Field | GPU candidate | Original FLEXPART |
| --- | --- | --- |
| Release | 10° E, 50° N, 100 m AGL, instant at 2024-01-01 00:00 UTC | Same point and release time |
| Particles and mass | 100,000 or 1,000,000 AIRTRACER particles, 1 kg each | Same declared counts, inventory and SPECIES_024 |
| Wind and pressure | Uniform U 10 m/s, V 0, interface omega 0, 101325 Pa | Uniform 10/0/0 and 101325 Pa in the registered GRIB |
| Horizontal meteorology | Regional 72×32, origin 6° E and 47° N, 0.25° increments | Global GRIB 32×32 at 11.25° × 5.806° as encoded. The original reports 5.80645° and a 33-column wrap grid |
| Vertical meteorology | Three native hybrid levels, four interfaces, different thermodynamics and terrain, four shared AGL heights | Twelve hybrid wind levels and thirteen hybrid interfaces in the input profile. The reader reports thirteen levels in its runtime layout |
| Meteorological times | 00:00 UTC and 00:00 UTC the next day | 00:00 and 03:00 UTC |
| Clock and warm-up | In-process warm-up advances the same driver past the initial release. The receipt gives the actual start and end of the following hour | Integrates from the release at 00:00 to 01:00 UTC on every invocation |
| Physics and boundaries | Stage-local latitude and canonical shared-height advection, regional boundary and transport top, no turbulence, convection, deposition, decay or settling | Meter-coordinate transport on a global domain. Turbulence, subgrid terrain and convection disabled, inert gas species, no deposition or decay. Original boundary and integration logic apply |
| Output | Final binary particle buffer, strict per-step particle download and host audit | Two time-averaged concentration fields, native initial particle output, diagnostics and totals |

The GPU runner calls [ForwardTimeLoopDriver::run_timestep](../../src/simulation/timeloop/forward/timestep.rs)
and adopts [shared-height U/V/W](../../src/bin/bench-canonical.rs) on the same
driver device. The measured samples exercised a discrete NVIDIA GeForce MX150
through Vulkan with NVIDIA driver 582.42. Prepared target and member status
checks succeeded, the Philox counter stayed unchanged, and the per-step audits
confirmed finite state, active count, exact unit particle mass and no boundary
contact. The original reported every particle alive and none terminated at
each post-release checkpoint. Its decoded release header confirms the input
mass. The native `totals.nc` contains no time records for these cases, and the
initial particle dump has coordinates but no mass variable. The original's
particle census and release mass are documented. Direct time-resolved native
mass closure remains unverified. The resolved inputs and outputs follow the
[GPU workload](../../fixtures/benchmarks/early-11.1-v2.json) and
[original workload](../../fixtures/benchmarks/early-11.2-oracle-v1.json).

The distinct case identities in the [#53 manifest](../../fixtures/benchmarks/early-11.2-diagnostics-v1/run-manifest.json)
bind artifact ownership. The registered comparison needs a shared physical and
output workload admissible under [#52](../run-provenance.md#52-input-equivalence-reports).
The measured windows differ even with stationary wind, and the two weather
grids and products cannot establish that input-equivalence verdict. The
campaign applies no new scientific tolerances.

## Execution

The candidate was built at
[926c4a9](https://github.com/Grodahn/flexpart-gpu/commit/926c4a9d9fc234dea351bf8ce1880fe244241f02)
with Rust 1.98.1 for Windows MSVC, optimization level 3 and thin LTO. The
original used pristine FLEXPART 11.2 [d511c8c](https://gitlab.phaidra.org/flexpart/flexpart/-/commit/d511c8cf8877a7fd1e57c48308706d0930687a62),
gfortran 15.2.0, -O3, OpenMP and the locked resolute-eccodes-2.34.1 image.
Both ran on the same Windows 26H2 host with an Intel Core i7-9850H and 12 logical
CPUs. The original ran in Docker Desktop with the qualified one-thread runtime
profile. The build supports OpenMP. The qualified guard requires one thread,
so a comparable multithread arm was unavailable. The optional 10M size was
outside the two registered manifests.

Each size used a discarded process warm-up per engine followed by three fresh
processes per engine with alternating order. GPU processes additionally ran
their registered minimum three-second warm-up with strict auditing. The
candidate warm-up advances simulated time, which accounts for the different
initial states and measured epochs. End-to-end GPU times include this warm-up
and the host write and hash. Original Docker wall time includes container
startup, the runtime guard and the complete original executable. Its native
output decode and hashing are performed after the timed Docker command.
The shared host was checked before launch and the timing window was
coordinated with #466, #363 and PR #462. The visible background database
container was idle at preflight. Host exclusivity was observational.

## Timing boundaries

| Area | GPU observation | Original observation |
| --- | --- | --- |
| Start / initialization | External process wall and `driver_init_seconds` | External Docker wall, model process wall and internal total. Initialization is not independently timed |
| Meteorology | `meteorology_source_seconds` combines JSON load, source assembly and host geometry. Shared-height encode/submit, prepared-status readback and bracket adoption have separate fields | `Read wind fields` combines native decode and preparation |
| Compilation / upload | Pipeline creation and initial allocations are bundled into initialization. Individual shader compilation and GPU upload times are unavailable | CPU build and synthetic GRIB generation are completed before timing |
| Simulation | 12 individual host walls. The measured wall also includes audits and driver finalization | Native timemanager and first-timestep timers. The timemanager includes more than transport, including meteorology and output. A clean transport-only time and subsequent individual latencies are unavailable |
| Synchronization and readback | Encode/submit, host device wait and the strict particle readback window have separate per-step fields. Ledger status is outside the particle readback timer | No GPU transfers or synchronization |
| Output | Final particle write and hash are timed together. Process wall also includes JSON serialization | Original output is included in model wall. The native particle file timer covers a subset of output. Offline decode is separately timed |
| Resources | Windows peak process working set and 1 Hz NVIDIA adapter-wide memory used, utilization, graphics/memory clocks and temperature | Linux child peak RSS inside the container. Host-wide CPU clocks and temperature were not recorded |

The GPU wait field is host wall time. GPU timestamps and instrumented
process VRAM peak are unavailable. Adapter-wide memory is sampled, can include
other users of the adapter and can miss the actual peak. The receipt's
particle buffer estimate is a lower bound, separate from measured memory.

`sync_particle_store_each_step` is enabled. Every timed step waits for the
production submission, reads ledger status and downloads the full 96-byte
particle records. Each readback has its own submit, map and wait boundary.
That gives 12 production waits, 12 ledger readbacks and 12 full particle
readbacks in the timed loop, plus a ledger readback during finalization.
Derived particle payload alone is 115.2 MB at 100k or 1.152 GB at 1M.
The six prepared-height/status downloads occur before the measured loop.
Host-to-device and total transfer bytes were not instrumented. No alternate
readback series was run. The same driver retains the #456/#459 error and
timeout paths.

## Results

Medians with observed min–max in brackets. The aggregate JSON also carries sample standard deviations.

| Arm | Particles | Runs | Process wall (s) | Measured window (s) | Particle-steps/s | Simulated s/wall s | Peak process memory (MiB) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Vulkan strict | 100,000 | 3 | 4.78 [4.74–4.81] | 1.18 [1.18–1.19] | 1,014,007 [1,012,544–1,021,184] | 3,042.0 [3,037.6–3,063.6] | 296 [295–296] |
| Original, 1 thread | 100,000 | 3 | 6.57 [6.47–6.73] | 5.82 [5.75–6.02] | 206,155 [199,191–208,567] | 618.5 [597.6–625.7] | 114 [114–114] |
| Vulkan strict | 1,000,000 | 3 | 34.59 [30.15–42.41] | 28.51 [24.89–35.77] | 420,954 [335,454–482,142] | 126.3 [100.6–144.6] | 1,833 [1,833–1,833] |
| Original, 1 thread | 1,000,000 | 3 | 55.19 [54.28–55.26] | 54.01 [53.50–54.31] | 222,174 [220,939–224,309] | 66.7 [66.3–67.3] | 402 [402–402] |

The GPU window comprises the measured timesteps, audits and finalization. The original window covers
the executable, including native output. Its particle-step rate uses the observed census at 12
synchronization steps. Original internal substeps are not counted. The end-to-end columns have
different boundaries and support no ratio between engines.

| GPU particle count | Step wall (s) | Encode/submit (s) | Host submit-to-poll wait (s) | Particle readback (s) | Run host audit (s) | Adapter memory max (MiB) |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 100,000 | 0.097 [0.093–0.104] | 0.022 [0.019–0.028] | 0.056 [0.051–0.063] | 0.016 [0.015–0.020] | 0.011 [0.011–0.012] | 398 |
| 1,000,000 | 2.140 [1.854–7.429] | 0.382 [0.337–0.526] | 1.584 [1.330–6.820] | 0.165 [0.149–0.214] | 0.122 [0.112–0.129] | 1941 |

- GPU measured-window time grew 24.09× for 10× the particle count.
- Original model-wall time grew 9.28× for 10× the particle count.
- At 1M the original timemanager took 53.66 [53.23–53.98] s.
  The read-wind and particle-file timers overlap that window and are not additive.
- Failed execution attempts: 0. Blocked series: paired, multithread and matched 10M.

At 1M the largest profiled GPU component was the host wait after submission. Full
readback was measurable at each step. The phase breakdown cannot attribute the wait
to a particular kernel or establish memory pressure as the cause of the scaling.
Separate per-run and per-step timings are in [runs.json](../../fixtures/benchmarks/early-11.2-diagnostics-v1/runs.json).

## Reproduce

From the repository root at candidate revision 926c4a9, provide the existing
pinned source checkout and the retained #324 decks under
`Target/benchmarks/early-11.2-oracle-v1/issue-324` in the data root.
The script uses the existing reference/build and meteorology tooling and
audits the exact retained deck before invoking the pristine executable.
Use a fresh destination for each repeat campaign. To keep the candidate
checkout pinned while using the versioned replay tools, copy the three
Python files from the [evidence directory](../../fixtures/benchmarks/early-11.2-diagnostics-v1/) into its ignored
`target/issue-199/` directory.

~~~powershell
$archive = Join-Path $env:FLEXPART_DATA_ROOT 'Target/benchmarks/early-11.2-oracle-v1/issue-324'
$source = Join-Path $env:FLEXPART_DATA_ROOT 'Target/oracle-cache/sources/flexpart-11.2'
$env:FLEXPART_DATA_ROOT = $null
$out = 'target/issue-199'
cargo build --release --locked --offline --bin bench-canonical --target-dir "$out/release-build"
python scripts/oracle_ci_images.py fortran --checkout $source --status-output "$out/oracle-build-status.json"
$arguments = @('--archive-data', $archive, '--checkout', $source, '--build-status',
    "$out/oracle-build-status.json", '--candidate', "$out/release-build/release/bench-canonical.exe",
    '--output', "$out/diagnostics-v1", '--repetitions', '3')
$members = python "$out/replay.py" @arguments --prepare-only | Select-Object -Last 1
python "$out/replay.py" @arguments
python "$out/package.py" "$out/diagnostics-v1" "$out/compact"
$build = Get-Content "$out/oracle-build-status.json" -Raw | ConvertFrom-Json
$mounts = @(
    '--mount', "type=bind,source=$((Get-Location).Path),target=/repo,readonly",
    '--mount', "type=bind,source=$((Resolve-Path $out).Path),target=/audit,readonly",
    '--mount', "type=bind,source=$((Resolve-Path "$out/diagnostics-v1").Path),target=/runs,readonly",
    '--mount', "type=bind,source=$members,target=/weather,readonly"
)
docker run --rm --network none @mounts $build.docker_image_id python3 /audit/original-audit.py /runs /weather > "$out/compact/original-audit.json"
~~~

Full raw reports, particle bytes, runtime logs, decks, native original
concentrations and NetCDF files for this run are retained locally under
`target/issue-199/diagnostics-v1/`. The versioned artifacts contain the raw
timing receipts, hashes, adapter samples and aggregate results. The [native audit](../../fixtures/benchmarks/early-11.2-diagnostics-v1/original-audit.json) records the decoded weather fields and the variables present in the original NetCDF files.

## Verification

The four `bench-canonical` tests passed. Formatting, focused Clippy, agent
navigation, #52 audit tests, the 50 #53 unit tests, the 13 corpus reference
audit tests and the archive integrity check passed. The focused Clippy command
reported existing library warnings. The archive check requires Docker and the
existing native output store. The focused PR contains benchmark evidence and its replay tools.
