# Declared simulations on prepared datasets (#612)

`m1-scale-run simulate` runs a declared deterministic simulation on any verified
[`dataset.json`](era5-datasets.md#manifest). It needs no `preparation.json` and no `member.f32` of a historical stage.
It is a declaration, a memory policy and a receipt around existing components, not another engine:

| Part | Owner |
| --- | --- |
| Weather, brackets | [native weather loader](native-weather-loader.md) (#579) |
| Cohorts and batches, ledger, confirmation | [plan](cohort-planning.md) (#575) and [scheduler](cohort-scheduler.md) (#577) |
| Reuse between batches | [weather cache](weather-cache.md) (#572), off unless declared |
| Host data that stay between batches | [host cache](weather-cache.md#host-cache-662) (#662), [planned](weather-host-plan.md) from the host budget |
| Reading ahead during the transport | [weather lookahead](weather-lookahead.md) (#573), [planned](weather-host-plan.md) from the host budget |
| Declaration, receipt | [`dataset_run.rs`](../src/bin/m1-scale-run/dataset_run.rs); the batch loop is the one of the mode `cohorts` |

**Scope:** deterministic forward transport of one neutral species from one release. No concentration output, no other
physics, no parity claim. Every historical mode of `m1-scale-run` stays as it was.

## Commands

The build needs the feature `eccodes` ([Windows setup](windows-eccodes.md)) and a hardware Vulkan adapter:

```powershell
cargo build --release --locked --features eccodes --bin m1-scale-run
```

```powershell
$env:WGPU_BACKEND='vulkan'; 'PROFILE','PBL_CPU','VALIDATION','COMPACTION','SOFTWARE' | ForEach-Object { Set-Item "env:FLEXPART_GPU_$_" 0 }
```

A long run needs a dataset whose every analysis is admitted: [`audit`](dataset-admission.md) proves it on the host.

Check a declaration first. `plan` admits the complete run on the device and writes `plan.json`. It reads no weather:

```powershell
target/release/m1-scale-run.exe plan fixtures/scale/deterministic-stage-b-spread-v1.json $PREPARED_B/dataset.json out/plan
```

```powershell
target/release/m1-scale-run.exe simulate fixtures/scale/deterministic-stage-b-spread-v1.json $PREPARED_B/dataset.json out/run
```

- Start both in the root of the checkout, because the species file is relative to it. The output folder must not exist.
- `--geometry-workers N` before the mode sets the threads of the vertical geometry. No other option is allowed: the
  workload declares the rest.
- Hold `Target/gpu-measurement.lock` below `FLEXPART_DATA_ROOT` for every run on the hardware, without a build beside it.
- One line per bracket goes to the standard error output, for example `bracket 17 of 432, 210 s`.

## Workload

Schema `flexpart-gpu.deterministic-workload.v1`. Example: the
[1M spread release of stage B](../fixtures/scale/deterministic-stage-b-spread-v1.json). An unknown key is an error.

| Key | Meaning |
| --- | --- |
| `id` | Name: letters, digits, `.`, `_`, `-` |
| **`simulation`** | **Everything that can change a result** |
| `dataset` | `id` and `dataset_sha256` of the manifest. Both must agree with the file. |
| `start_utc`, `end_utc`, `dt_seconds` | Period, `1994-10-23T18:00:00Z`. It must be a multiple of the step, lie inside the dataset, and have each analysis at a step. |
| `physics` | Only `deterministic_advection` |
| `particles`, `mass_kg` | Complete logical population and complete mass |
| `species` | `file` and its `sha256`. A species that settles is refused. |
| `release` | `id`, `time_utc` at a step, and `geometry` |
| `geometry` | `{"point": {"lon_deg", "lat_deg", "z_m_agl"}}`, or `{"spread": {...}}` with two bounds for each and `sampling_seed` |
| **`resources`** | **Memory and execution. No result depends on it.** |
| `host_budget_bytes`, `host_reserve_bytes`, `gpu_budget_bytes`, `gpu_reserve_bytes` | Budgets and the part of them that the plan must leave free |
| `weather_cache` | `null`, or `host_bytes` and `gpu_bytes` |
| `partition` | `null` for the automatic plan. For diagnosis `max_cohort_particles` and `max_resident_cohorts`. |
| **`output`** | `ledger_only` or `final_particles` |

A point release has no seed: this physics draws no random number after the release.

## Memory policy

- **Budgets are limits.** The plan must fit into budget minus reserve. The run then compares, at every bracket, the peak
  resident memory of the process with the host budget, and the memory that the `wgpu` allocator has reserved with the device
  budget. Beyond a budget the run fails, usually in the first batch.
- **Reserves have no default.** On the host the reserve covers the program, the driver and the decoder. On the device it
  covers allocator blocks of up to 256 MiB, pipelines and descriptors ([details](cohort-planning.md#what-the-reserve-must-cover)).
- **Real memory.** The host budget may not exceed the physical memory, and the planned host peak must be available at the start.
  Free device memory cannot be read portably, so the device budget stays a declaration.
- **Per buffer** the ceiling of 2,000,000,000 bytes, the limits of the device and the margin of 5 % apply. A workload cannot change them.
- The plan contains, in addition to the resources of the planner: snapshot and geometry of the bracket, of the coming analysis and of
  the host cache, one file and its native motion, and the winds of the first analysis, which every driver keeps.
- **`ledger_only`** keeps no particle on the host beyond the resident batch. **`final_particles`** plans 312 bytes per logical
  particle and is meant for small regressions. A population that does not fit is refused, never reduced.
- **Cache:** its complete host budget and the entries that fit the device budget are part of the plan. The automatic
  partition can therefore have more batches with a cache than without.
- **Host memory of the weather:** the [host plan](weather-host-plan.md) admits the lookahead and the host cache from `host_budget_bytes` and `host_reserve_bytes`, after the partition.
- **Uploads:** the plan does not add the uploads of a release to those of a weather preparation, because the [batch loop](cohort-resource-lifetimes.md#who-states-the-lifetime) never lets them meet. Budgets, reserves and
  margins are not affected. This is [qualified](cohort-resource-lifetimes.md#hardware-check) for stage B on the MX150, not for Europe.
- **Order of the transport sampler:** it [follows from the run](resident-advection.md#cell-index-order-618) and never changes the partition.
- **No key selects any of this.** `weather_lookahead`, `weather_host_cache`, `preparation_between_steps` and `transport_order` of earlier workloads are refused as unknown, with every value.
- **`partition`** can only lower the automatic plan. Several resident cohorts need at least *16 x columns x (levels + 1) / 96*
  particles each, because one buffer limit applies to cohorts and weather: 226,000 for stage B, 1,093,000 for Europe at 0.25°.

## Output

The folder contains exactly one of three reports. Its `state` and its name say the same.

| File | Content |
| --- | --- |
| `plan.json`, `PLANNED` | Result of `plan` |
| `receipt.json`, `COMPLETE` | Written last, only after the scheduler has confirmed the complete population |
| `failure.json`, `FAILED` | `stage`, `error`, `prepared_brackets` and everything known so far. The process returns an error. |
| `ledger.json` | The merged ledger of all boundaries. Same bytes and digest as in the mode `cohorts` |
| `particles.bin` | Only with `final_particles`: 24 bytes per particle in the order of the logical index |

**How a process can end** ([#665](https://github.com/Grodahn/flexpart-gpu/issues/665)):

| End | Report in the folder | Exit code |
| --- | --- | --- |
| Confirmed run | `receipt.json` | 0 |
| Handled error: declaration, budget, weather, missing device memory, ledger | `failure.json` with the first cause | 1 |
| Ended without control: a panic, `abort`, a kill from outside, loss of power | none | 101 after a panic, otherwise that of the system. A killed process can have 1, too. |

- **Accept a run only with exit code 0 and `receipt.json`.** Without the receipt the other files are no result.
- If no report exists, only the exit code and the log of the calling script tell what happened. The script must keep both, as
  the one of [#613](benchmarks/europe-48h-50m-613.md#the-arm-with-the-cache) did. Nothing restarts a run or changes its budgets.
- A [lost device](GPU_CONTRACT.md) is reported by `wgpu` as an error or as a panic. It never gives a receipt.
- A report gets its name only when it is complete. An interrupted write leaves `*.unconfirmed`.
- An existing folder is refused with exit code 1 and stays unchanged, with the report of its earlier run.

**Missing device memory** ends the run with `failure.json`, stage `simulation`. `error` names the analysis or the cohort,
`Out of Memory` and the refused buffer. A budget is a plan: other programs and the allocator of the driver also need
memory, so the device can refuse a run that its plan admits. Then declare a smaller cache or a larger reserve.

| Key of the receipt | Content |
| --- | --- |
| `workload` | Digest of the file, the declaration, and `simulation_sha256` of the part `simulation`. Runs with another cache or partition keep the latter. |
| `dataset`, `executable_sha256`, `adapter`, `device_limits` | Identities |
| `plan` | The complete plan of #575 |
| `host_weather_plan` | What the host budget admits for the weather and why, expected reuse, planned host peak and reserve ([fields](weather-host-plan.md#in-the-receipt)). Also in `plan.json`, and in `failure.json` after the planning. |
| `transport_order` | `effective`, `slot` or `cell_index`, and the `reason`: the first condition of the [cell index order](resident-advection.md#cell-index-order-618) that the run does not meet. Also in `plan.json`, and in `failure.json` after the planning. |
| `particle_steps` | `logical` = population x intervals, `active` = particles in the domain at the start of each interval, `dispatched` = slots of all cohorts x intervals |
| `population` | `active_by_interval`, `exits_by_interval`, `released`, `final_active`. Counted from the exact ledger, because all particles have one mass. |
| `cohort_execution` | Cohorts, batches, adopted brackets, ledger readbacks |
| `batches` | Times of each batch and step, and its cache counters. With `--observe-allocator` also `device_allocator_by_phase` |
| `ledger` | Digest, number of boundaries, terminal balance |
| `weather` | Preparations, cache counters, one record per preparation, lineage of each file, heights |
| `weather_lookahead` | Only with a lookahead: its counters, `worker_ms`, `wait_ms` and `overlapped_ms`. The parts of the weather in `timing` then overlap the transport. |
| `weather_host_cache` | Only with a host cache: its counters and `avoided_host_preparations`. `weather.preparations` still counts the device preparations. |
| `timing` | `model_wall_ms` from the admission of the population to the audited ledger, stages, parts of the weather, startup |
| `memory` | Peak resident memory of the process, allocator peak, planned peaks |
| `unmeasured` | Name and reason of each metric that this program cannot give |
| `process_wall_ms` | From the start of the mode to the report |

- **`--observe-allocator simulate`** is a diagnostic run (#663). It reads the device allocator before every submission and reports used and reserved bytes by phase of each batch. The results
  are the same, and its peaks also count against the device budget. The reading costs host time, so never use its times; `unmeasured` says so.
- **What the times mean.** Every time starts from prepared `complete.grib` files. Retrieval and `flex_extract` are
  in none of them. A cache hit saves a repeated preparation in a later batch, never the first one.
- Wind sampling and the ledger readback are parts of `transport_with_ledger_readback` and cannot be separated.
- Dedicated and shared device memory of the process can only be sampled from outside, as
  [`m1_scale_cohorts.py`](../scripts/scale/m1_scale_cohorts.py) does.

## Evidence

| Claim | Check |
| --- | --- |
| Automatic plan, partition, cache off, partial and complete give the particles and the ledger of the ordinary driver; `ledger_only` gives the same ledger and no particle | `test_dataset_run_equals_the_ordinary_driver_for_every_partition_and_cache`, production path, 3,000 particles with exits |
| Another dataset, missing coverage, other physics, a settling species, a release outside, budgets that are too small or do not exist have no result | `test_dataset_run_refuses_what_it_cannot_run` |
| Every admission of lookahead and host cache gives the particles and the ledger of the ordinary driver, for one and three batches, at each limit and one byte below | `test_dataset_run_equals_the_ordinary_driver_for_every_host_budget` |
| A damaged coming analysis fails the run without a retry | `test_dataset_run_with_a_damaged_coming_analysis_fails_without_a_retry` |
| The canonical phase-aware plan gives the ordinary driver's particles and ledger with each cache and lookahead, for two release times and for resident cohorts | `test_dataset_run_equals_the_ordinary_driver_for_release_times_and_caches`, `test_dataset_run_with_resident_cohorts_equals_the_ordinary_driver` |
| `plan` reads no weather, and a damaged file ends the run without a receipt | `test_dataset_run_plan_reads_no_weather` |
| Missing device memory during preparation, allocation, adoption, a step or the confirmation is an error with its cause | `test_cohort_run_without_device_memory_returns_the_cause` with an injected error; the tests `test_device_errors_*` with a genuine error of `wgpu` on a device that only allocates |
| A failure names stage, cause, workload, dataset, program, adapter, plan and memory | `test_dataset_run_plan_reads_no_weather` |
| A killed process leaves no report, and a second run changes nothing in the folder of the first | `test_dataset_run_killed_process_leaves_no_report`, `test_dataset_run_keeps_the_folder_of_an_earlier_run` |
| Strict declaration, budgets, partitions and counts | the tests in `dataset_run.rs` |
| Established results of stage B on hardware | below |

This is regression evidence against accepted paths of this program. It is no FLEXPART parity and no scientific validation.

### Stage B on hardware

2026-12-26, GeForce MX150, driver 582.42, Vulkan, 24 h, 1,000,000 particles, native GRIB, `gpu-measurement.lock` held.
[Receipt](../fixtures/scale/dataset-simulations-612-v1/receipt.json)

| Run | Batches x cohorts | Preparations | Final particles | Ledger, 97 boundaries | Process, s | Peak host, MB |
| --- | --- | ---: | --- | --- | ---: | ---: |
| Automatic plan | 1 x 1 | 9 | `d29ff2ea` | `8a01c69f` | 21.5 | 678 |
| 400,000, resident | 1 x 3 | 9 | `d29ff2ea` | `8a01c69f` | 20.3 | 523 |
| 400,000, sequential | 3 x 1 | 27 | `d29ff2ea` | `8a01c69f` | 38.4 | 481 |
| the same, cache | 3 x 1 | 9 | `d29ff2ea` | `8a01c69f` | 21.1 | 913 |
| the same, cache, `ledger_only` | 3 x 1 | 9 | none | `8a01c69f` | 20.6 | 859 |
| the same, no cache, `ledger_only` | 3 x 1 | 27 | none | `8a01c69f` | 41.5 | 443 |
| Point release, automatic plan | 1 x 1 | 9 | `77cd286b` | `448febf3` | 13.7 | 672 |

- `d29ff2ea…` and `8a01c69f…` are the established values of the [spread release](benchmarks/weather-cache-572.md#equality), `77cd286b…`
  that of the [point release](benchmarks/integrated-transport-v3.md). The mode `cohorts` of the same program still gives the first two.
- Of 96,000,000 dispatched particle steps of the spread release 65,787,120 were active. 387,318 particles stay in the domain.
- The allocator reserved 503 to 542 MB, up to 125 MB more than the plan of its run. The device reserve must cover this.
- One process per row without a warm-up, so the times only show the order of magnitude.

The dataset is the one of the [local acceptance of #578](era5-datasets.md#stage-b-receipt), without `preparation.json` and `member.f32`. The
example workload is the first row. The other rows change `resources` and `output` only, except the point release.

## Large runs

For [#613](https://github.com/Grodahn/flexpart-gpu/issues/613) (Europe, 48 h, 50,000,000 particles):

1. Write the workload with the identity of the verified dataset, `ledger_only`, `partition: null` and `weather_cache: null`.
2. Run `plan`. Read `plan.batch_count`, `plan.gpu.batch_peak_bytes`, `plan.host.batch_peak_bytes`, `capacity_limit`.
3. Repeat `plan` with a cache. One Europe analysis needs 288 MB on the host and 79 MB on the device (calculated). Compare the
   avoided preparations with the additional batches.
4. Freeze the workload, hold the lock, stop all builds, run `simulate`. The first run without cache is the baseline.
5. Sample the device memory of the process from outside. Accept only a folder with `receipt.json`.
