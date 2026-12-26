# Declared simulations on prepared datasets (#612)

`m1-scale-run simulate` runs a declared deterministic simulation on any verified
[`dataset.json`](era5-datasets.md#manifest). It needs no `preparation.json` and no `member.f32` of a historical stage.
It is a declaration, a memory policy and a receipt around existing components, not another engine:

| Part | Owner |
| --- | --- |
| Weather, brackets | [native weather loader](native-weather-loader.md) (#579) |
| Cohorts and batches, ledger, confirmation | [plan](cohort-planning.md) (#575) and [scheduler](cohort-scheduler.md) (#577) |
| Reuse between batches | [weather cache](weather-cache.md) (#572), off unless declared |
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
| **`resources`** | **Memory. No result depends on it.** |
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
- The plan contains, in addition to the resources of the planner: snapshot and geometry of three analyses, one file and its
  native motion, and the winds of the first analysis, which every driver keeps.
- **`ledger_only`** keeps no particle on the host beyond the resident batch. **`final_particles`** plans 312 bytes per logical
  particle and is meant for small regressions. A population that does not fit is refused, never reduced.
- **Cache:** its complete host budget and the entries that fit the device budget are part of the plan. The automatic
  partition can therefore have more batches with a cache than without.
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

A process that was killed leaves none of the three reports. Its run has no result.

| Key of the receipt | Content |
| --- | --- |
| `workload` | Digest of the file, the declaration, and `simulation_sha256` of the part `simulation`. Runs with another cache or partition keep the latter. |
| `dataset`, `executable_sha256`, `adapter`, `device_limits` | Identities |
| `plan` | The complete plan of #575 |
| `particle_steps` | `logical` = population x intervals, `active` = particles in the domain at the start of each interval, `dispatched` = slots of all cohorts x intervals |
| `population` | `active_by_interval`, `exits_by_interval`, `released`, `final_active`. Counted from the exact ledger, because all particles have one mass. |
| `cohort_execution` | Cohorts, batches, adopted brackets, ledger readbacks |
| `batches` | Times of each batch and step, and its cache counters |
| `ledger` | Digest, number of boundaries, terminal balance |
| `weather` | Preparations, cache counters, one record per preparation, lineage of each file, heights |
| `timing` | `model_wall_ms` from the admission of the population to the audited ledger, stages, parts of the weather, startup |
| `memory` | Peak resident memory of the process, allocator peak, planned peaks |
| `unmeasured` | Name and reason of each metric that this program cannot give |
| `process_wall_ms` | From the start of the mode to the report |

- **What the times mean.** Every time starts from prepared `complete.grib` files. Retrieval and `flex_extract` are
  in none of them. A cache hit saves a repeated preparation in a later batch, never the first one.
- Wind sampling and the ledger readback are parts of `transport_with_ledger_readback` and cannot be separated.
- Dedicated and shared device memory of the process can only be sampled from outside, as
  [`m1_scale_cohorts.py`](../scripts/scale/m1_scale_cohorts.py) does.

## Evidence

@@EVIDENCE@@
