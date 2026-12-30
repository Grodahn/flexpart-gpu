# Native weather loader

[#579](https://github.com/Grodahn/flexpart-gpu/issues/579) streams prepared `flex_extract` analyses
(`complete.grib`) into the canonical brackets of the forward driver. The [stream](../src/simulation/weather.rs) and
its [native source](../src/simulation/weather/prepared_dataset.rs) take any regional grid and period that the
[decoder](prepared-flex-extract-decoder.md) accepts. The stream holds no science: geometry, height target and
U/V/W preparation come from their [existing owners](canonical-timeloop-meteorology.md).

## Status

| Requirement | State |
| --- | --- |
| Coverage, order, gaps, consistency, bounded lifetime, failure of reader and device | Checked on a device with the #186 fixture (`weather_stream`) |
| Declarations, missing or damaged files, wrong hash, foreign preprocessor | Checked on the host (`prepared_weather_dataset`) |
| Native files equal `member.f32` in identities, prepared winds, particles and ledgers | Checked on the production path with the genuine analysis of #540 at three times. Two of the times are relabelled, so this compares the paths and is no weather evidence. |
| All 11 stage B analyses equal their bundles | [Receipt of #540](../fixtures/meteorology/prepared-flex-extract-v1/stage-b.json) |
| Stage B, 24 h, 1,000,000 particles, `member.f32` through the stream | On an MX150 with Vulkan the final particles (`77cd286b…`), all 97 ledger boundaries, the final balance and the heights equal the runs of [benchmark V3](benchmarks/integrated-transport-v3.md). 9 analyses, 8 brackets. |
| The same run with the native files on hardware | **PASS.** Native Windows, NVIDIA GeForce MX150 with Vulkan and ecCodes 2.34.1. Final particles, 138 heights and the full observations of all 97 ledger boundaries were equal. [Receipt](native-weather-579-windows/comparison.json) |
| Dataset manifest of [#578](era5-datasets.md#manifest) | Identity equals the one that Python wrote for stage B; changed content, other schema, gaps and files outside the folder are rejected (`prepared_weather_dataset`) |

No parity with FLEXPART is claimed and no provider is admitted.

## Data path

`complete.grib` → `decode_prepared_analysis` → `Snapshot` and interface motion → `IdentifiedSnapshot` →
`reconstruct_vertical_geometry_with_motion` → `SharedHeightPreparer`, `SharedHeightWPreparer` → `WeatherBracket` →
`ForwardTimeLoopDriver`

| Interface in `simulation::weather` | Purpose |
| --- | --- |
| `PreparedDatasetSource::open(manifest)` | Takes all declarations from `dataset.json` and checks `schema` and `dataset_sha256` |
| `PreparedDatasetSource::new(analyses, cadence_seconds)` | The same checks for declarations (`DeclaredAnalysis`) of the caller |
| `WeatherStream::new(context, source, start, end)` | Checks the coverage and selects the analyses. Reads nothing. |
| `next_bracket()` | The next `WeatherBracket`, or `None` after the one that contains the end |
| `WeatherBracket::canonical()` | The bracket that a driver adopts |
| `with_geometry_workers(workers)` | Threads of the vertical geometry of one analysis. No result depends on it ([#588](benchmarks/geometry-workers-588-v1.md)) |
| `restart()` | Back to the first bracket, for the next batch of cohorts |
| `set_cache_budget(budget)`, `cache_statistics()` | Keep prepared analyses for the next pass. Off by default ([contract](weather-cache.md)) |
| `with_host_plan(plan)` | Lookahead and host cache as the host budget admits them ([contract](weather-host-plan.md)). The canonical way of a run |
| `with_host_cache(host_budget_bytes)`, `host_cache_statistics()` | Keep the host part of prepared analyses for the next pass. Off by default ([contract](weather-cache.md#host-cache-662)) |
| `with_host_lookahead(host_budget_bytes)`, `lookahead_statistics()` | Prepare the host part of the coming analysis during the transport. Off by default ([contract](weather-lookahead.md)) |
| `require_complete()` | Fails unless every bracket was delivered and nothing failed. Call it before a result is published. |
| `records()`, `PreparedDatasetSource::provenance()` | Identities, times and bytes of each loaded analysis; lineage of each file |
| `WeatherSource` | One analysis by position. The native files and the bundles of `m1-scale-run` implement it. |

## Rules

- **Selection:** the first analysis is the last one at or before the start. The last analysis is the first one at or
  after the end. Others are not read.
- **Heights:** the first analysis of the run defines the height target, as before. A run that starts at another
  analysis has other heights. All cohorts of a run must therefore use the same start of the stream, also if a cohort
  releases later. `restart` keeps the target.
- **Time:** the declared interval between analyses must hold exactly, so a gap cannot pass as a longer bracket.
- **Consistency:** grid, hybrid coefficients and preprocessor are equal in all declarations. The stream compares grid,
  coordinate and time of the decoded data again.
- **Content:** each file is hashed and verified when it is read, also after `restart`. An analysis from the
  [cache](weather-cache.md) is not read again. A bad file late in the period is
  therefore found late, and it invalidates the run. The [admission audit](dataset-admission.md) finds it before (#813).
- **Failure:** every error of a read or a preparation ends the stream for good. There is no fallback and no retry. The
  caller must drop the drivers; files stay `.unconfirmed` (`ProvisionalOutput`).
- **Scope:** deterministic forward transport. Parameter 77 is a pressure velocity only through the declared file hash
  and preprocessor. Parameter 135 is rejected. Rain is verified and not decoded.

## Resource lifetime

- A bracket owns its analyses through `Arc`. Its canonical form and the adopted device resources borrow from it, so the
  compiler keeps it alive until the last driver has released them.
- The next bracket reuses the later analysis. The stream loads another one only after the last owner of the earlier one
  is gone, and returns `StillInUse` otherwise. At most two prepared analyses exist, for any length of the period, plus
  those that a [cache](weather-cache.md) keeps within its budget.
- The native uploads are released after the device has confirmed the preparation (#542). While an analysis is loaded,
  they exist for this one only.
- Each driver keeps the U and V of the first analysis until its end, because they carry the height target. This is
  unchanged, and cohorts of one stream share the same buffers.
- With a [lookahead](weather-lookahead.md#memory) the host has a third analysis during the transport. The device has none.

Calculated with the [volume model](../scripts/scale/met_volume_model.py), for two analyses, without particles and
without the retained first U and V (two thirds of the prepared winds of one analysis):

| Grid with 137 levels | Host | GPU between loads | GPU while loading |
| --- | ---: | ---: | ---: |
| Stage B, 121 x 81 | 119.0 MB | 32.6 MB | 65.1 MB |
| Stage C, 0.25° | 344.2 MB | 94.3 MB | 188.2 MB |
| Europe, 0.25° | 576.7 MB | 158.0 MB | 315.3 MB |

The decoder holds the file and its fields in addition while it reads one analysis.

## Runner

`m1-scale-run --native-grib MODE ...` reads the `complete.grib` files of a prepared stage. It needs the feature
`eccodes`. Without the option every mode reads `member.f32`, as its registered records did. Both use the stream, so the
reader is the only difference. The native report has the additional entry `native_weather`. The declarations come from
the `dataset.json` of the stage. [`adopt`](era5-datasets.md#stage-b-without-a-new-preparation) writes it next to the
frozen `preparation.json` of #466. The runner requires that both declare the same analyses.

`m1-scale-run simulate` needs only `dataset.json` and a [declared workload](dataset-simulations.md) (#612).

## Local acceptance

The standard build uses Linux with ecCodes and a hardware Vulkan adapter. Native Windows has its own [setup](windows-eccodes.md).
The [native Windows acceptance procedure](native-weather-579-windows/README.md) uses a local binding patch.
Both need the prepared stage B folder with
the hashes of the [receipt](../fixtures/scale/m1-scale-b-466-v1/preparation.json). No download of weather data.
Acquire the shared `gpu-measurement.lock` directory in `$FLEXPART_DATA_ROOT/Target` before probing or running on the
GPU. If another agent owns it, coordinate before proceeding. Check the ecCodes version with
`pkg-config --modversion eccodes` and enumerate physical devices with `vulkaninfo --summary` in the same environment
as the runner. Require the runner's selected device to be a hardware Vulkan adapter.

If the folder has no `dataset.json` yet, write it:

```bash
python scripts/scale/era5_dataset.py adopt fixtures/meteorology/era5-dataset-v1/m1-scale-b.json "$PREPARED_STAGE_B"
```

```bash
export FLEXPART_GPU_PROFILE=0 FLEXPART_GPU_PBL_CPU=0 FLEXPART_GPU_VALIDATION=0 FLEXPART_GPU_COMPACTION=0 FLEXPART_GPU_SOFTWARE=0 WGPU_BACKEND=vulkan
```

```bash
cargo build --release --locked --features eccodes --bin m1-scale-run
```

```bash
target/release/m1-scale-run performance fixtures/scale/m1-scale-b-v1.json "$PREPARED_STAGE_B" bundle checkpoints-when-due 1000000
```

```bash
target/release/m1-scale-run --native-grib performance fixtures/scale/m1-scale-b-v1.json "$PREPARED_STAGE_B" native checkpoints-when-due 1000000
```

```bash
python scripts/scale/compare_weather_sources.py bundle native
```

The comparison requires equal final particles, heights and complete ledgers, the same workload, receipt, executable and
adapter, and nine loaded analyses in both runs.

### Docker Desktop hardware preflight

On 2026-12-26, the Windows host with an NVIDIA GeForce MX150 had one WSL2 distribution, `docker-desktop` (Docker
Desktop engine 29.9.3). The Linux probe used Debian 13 and ecCodes 2.41.0. With Docker `--gpus all`, the container could see
`/dev/dxg` and had no `/dev/dri`. Mesa 25.0.7 exposed one Vulkan device,
`llvmpipe (LLVM 19.1.7, 256 bits)`, with type `PHYSICAL_DEVICE_TYPE_CPU`. The available ICDs included lavapipe
and had no Dozen or NVIDIA Vulkan ICD.

The locked release build with feature `eccodes` passed on source revision
`6803aced5558b0123902abfa1b2684cd60f1770c` with Rust 1.100.1. The Linux runner SHA-256 was
`0554809fdd5396ae6f51479215fae78ed0fe02a8e753e1131a60d1ec1e1e6dd2`.
With the acceptance settings, its adapter check selected Vulkan `llvmpipe` and classified it as
`SoftwareWgsl` (`software_fallback_requested: false`). The runner exited with code 1 and
`hardware Vulkan required` before any Stage B simulation. The shared GPU lock was held for enumeration
and runner admission and released after each check. The native Windows run used the host Vulkan driver.

The local logs are under `$FLEXPART_DATA_ROOT/Target/issue-579/acceptance-6803aced`.
The probe used the retained `rust:latest` image
`sha256:d8efef4176c256ac3b3a94cb964ce570e37906df5a818b4e8a0993a886b5932f`
and installed `libeccodes-dev libclang-dev pkg-config vulkan-tools mesa-vulkan-drivers` from Debian.
The relevant commands inside that environment are `pkg-config --modversion eccodes` and
`XDG_RUNTIME_DIR=/tmp vulkaninfo --summary`. Build with the command under local acceptance, then run
the bundle invocation for adapter admission with the retained Stage B directory mounted read-only and
a fresh output path. Use `--gpus all` on the container and hold the shared GPU lock during both checks.
The receipt logs are `build.log`, `vulkaninfo-gpus-all.log`, `runner-admission.log` and `lock.log`.

### Native Windows result

The Windows decoder reproduced all eleven Stage B bundles and matched the provenance in the existing
#540 receipt. The genuine-file checks and dataset tests passed serially with the pinned Windows DLL.
The two 24-hour runs each advanced 1,000,000 particles on the same MX150 (driver 582.42) with a single
runner build. The native stream read and decoded nine files and both routes prepared nine analyses
and eight brackets. Each native snapshot retained 21,719,016 bytes of field values. The total host and
device storage boundaries are given in [resource lifetime](#resource-lifetime).

The existing comparator matched the final particle file, heights, and ledgers exactly. The ledger
receipt patch recorded the complete phase observations at all 97 boundaries. Local reports retain
the per-analysis read and preparation observations. [Build and reproduction](native-weather-579-windows/README.md) ·
[Comparison](native-weather-579-windows/comparison.json) · [Artifact hashes](native-weather-579-windows/receipt.json)

## Handoff

- **#578 (manifest):** the [reader](../src/simulation/weather/dataset_manifest.rs) uses `id`, `dataset_sha256`, the
  analysis interval, `grid`, both hybrid lists, `preprocessor` and the entries of `analyses`. It does not derive the
  declaration again; `era5_dataset.py verify` does. A dataset that lacks analyses is rejected if the run needs them.
- **#577 (cohorts):** all cohorts of a resident batch adopt one bracket: clone `canonical()` and use one
  `CanonicalMeteorologySlot`, as the [cohort scheduler](cohort-scheduler.md) does. All drivers need the device context of the
  stream. Drop the slot and the resources before `next_bracket`. For the next batch, create new drivers and call
  `restart`. An error ends all cohorts.
- **#571 (copies):** `read` moves the decoded fields into the stream, and `IdentifiedSnapshot` takes them without a copy.
  The uploads pack their lanes [in storage order](benchmarks/meteorology-packing-571-v1.md) for both readers.
- **#572 (cache):** the stream has a [cache of prepared analyses](weather-cache.md) for one process. A persistent cache of
  decoded data (#167) can implement `WeatherSource` around another source. Its key is in
  [the decoder handoff](prepared-flex-extract-decoder.md#handoff). Prepared winds also depend on the first analysis.
- **#573 (lookahead):** `read` is synchronous and independent of the device, so it can move to a thread. A third
  resident analysis would change the rule of `StillInUse` and the memory table. The geometry takes its threads from
  `GeometryWorkers`, so a lookahead can pass the part of the processor budget that it does not use itself.
