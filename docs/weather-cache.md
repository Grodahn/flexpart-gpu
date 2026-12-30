# Caches of prepared analyses (#572, #662)

[`WeatherStream`](../src/simulation/weather.rs) can [keep prepared analyses](../src/simulation/weather/cache.rs) for the
next pass over the same horizon. Sequential batches of the [cohort scheduler](cohort-scheduler.md) then do not prepare the
same weather again. The cache changes how often an analysis is prepared, and nothing else. The first tier is off by default.
[Measurements](benchmarks/weather-cache-572.md)

There are two tiers. This part is about complete analyses on host and device. The [host cache](#host-cache-662) keeps only the
host part and needs no device memory.

```rust,ignore
let budget = WeatherMemory { host_bytes: 540_000_000, gpu_bytes: 147_600_000 };
weather.set_cache_budget(budget)?;
let meteorology = MeteorologyResidency::shared_bracket(nx, ny, levels)
    .with_weather_cache(budget, u32::try_from(weather.analyses_per_pass())?)?; // the same budget in the plan
```

## Boundary

- One entry is one complete `PreparedWeather`: identified snapshot, vertical geometry, U, V and W on the common heights
  and their column status, with density and gradient (#625) with the PBL grids (#667) and with the tropopause (#651) if the stream prepares them. A hit reads, hashes, uploads and dispatches nothing. Only the adoption of the bracket stays.
- The cache lives inside one stream of one process. It has no file, and no handle leaves its device.
- It lies behind the source, so `complete.grib` and `member.f32` use the same one.
- Without a budget, and for every analysis that does not fit, the ordinary preparation runs. It stays the reference.
- A [lookahead](weather-lookahead.md) skips every analysis that the cache has.

## Identity

An entry is found by its position in the timeline of its stream. Before each use the stream compares:

| Property | Compared value |
| --- | --- |
| Content, grid, levels, staggering, time, units | [snapshot digest](benchmarks/meteorology-identity-553-v1.md) of the snapshot, of the U/V source and of the record that the stream wrote when it verified the data |
| Vertical motion | digest of the native motion in the W source and in the record |
| Common heights, their initialization, the first analysis | the height target as an object. It has one initialization, by one first analysis. Equal bytes of another target are refused. |
| Device and context | context token of the resources |
| W, density, PBL grids and tropopause belong to U/V | the same owner object |
| Unchanged buffers | no raw buffer was lent by a public accessor, after which code outside could write to it |

- Transformations, kernels, precision and backend cannot differ within one stream: it uses one program, one device and one
  set of pipelines. They would need a digest of their own in a cache that outlives the process.
- All digests were computed from the data by this process. None is taken from a file name, a manifest or a caller. A hit
  compares them and does not compute them again.
- An entry that fails a check is evicted and the analysis is prepared again.
- Cohort size, count and partition, release, mass, random seed and output interval are not part of the interface. They
  cannot change the preparation.
- **Changed files:** a hit does not read the file again. The run then uses the content that was verified in the first pass.

## Which analyses stay

The batches go through the horizon from the first to the last analysis, again and again. A least-recently-used cache with
fewer entries than the horizon evicts each entry shortly before its next use and never has a hit. This cache admits analyses
until one budget is full and replaces none. So the first *C* of *N* analyses stay, and *B* batches need
*N + (B - 1)(N - C)* preparations instead of *B N*. No order of eviction keeps more than *C* entries for the next pass.

## Memory and lifetime

- Each entry must fit into both budgets, counted in requested bytes. For stage B one analysis has 59.5 MB on the host and
  16.3 MB on the device. The host part is the larger one: snapshot 21.7 MB and geometry 37.8 MB.
- Entries are shared with the current bracket through `Arc`. They are one allocation, not a copy.
- `StillInUse` keeps its meaning: owners outside of the stream count, the cache does not.
- `set_cache_budget` with a smaller budget evicts from the end of the horizon, and only analyses without another owner.
  This includes the winds of the first analysis, which every driver keeps until its end. If that is not enough, it
  returns `StillInUse` and changes nothing.
- An analysis is offered to the cache only after the device has confirmed all column statuses. Failed and incomplete
  preparations never become entries.
- After any error the stream drops all entries and refuses further use. After an error outside of the stream, for example in
  a transport step, the caller drops the stream with the run, as before.

### Plan

`with_weather_cache` adds to the [plan](cohort-planning.md):

| Resource | Amount |
| --- | --- |
| `cached_winds`, `cached_column_status` | min(entries that fit the device budget, *N* - 3) analyses |
| `host_cached_analyses` | the complete host budget |

- Two analyses of the bracket and one that loads are already in the plan. Together with *N* - 3 others they are the whole
  horizon, so a full cache is not counted twice.
- The snapshots and the geometry of the bracket itself stay with the caller, in `HostMemory::declared_fixed_bytes`.
- Cache and cohorts share one device budget. On stage B, one entry costs as much as about 26,500 particle slots at their peak.
  If this memory allows one batch fewer, larger cohorts are better: they save the same preparations and need no cache.
- All numbers are requested bytes. The allocator reserves blocks, which only the reserve of the budget covers
  ([#600](benchmarks/wgpu-31-hardware-600.md#vulkan-allocator-and-memory-observations)). The ceiling of 2,000,000,000 bytes
  for one buffer is unchanged.

## Counters

`cache_statistics()` gives budget, entries, held and peak memory, and two sets of counters: `pass` since the last `restart`,
which is one batch, and `total`. `hits + misses` is the number of requested analyses. `prepared` counts complete preparations
and equals the number of `records()`. Adopted brackets are counted by the scheduler (`CompletedBatch::adopted_brackets`) and
do not change with the cache.

`m1-scale-run --weather-cache HOST_BYTES GPU_BYTES cohorts ...` reports them for the run and for each batch.

## Evidence

| Claim | Check |
| --- | --- |
| Every budget gives the content of the uncached stream over four passes; hits, reads and limits are exact | `test_weather_cache_serves_its_entries_in_every_later_pass` |
| Only released analyses are evicted | `test_weather_cache_evicts_only_released_analyses` |
| The device holds the counted bytes, and nothing after a failure | `test_weather_cache_frees_device_memory_after_eviction_and_failure` |
| Another target, first analysis, source, device or time, and a lent buffer are refused | `test_weather_cache_refuses_every_foreign_analysis` |
| Equal particles, ledgers and balances for three releases and partitions with 1, 2 and 3 of 3 entries | `test_cohort_run_with_weather_cache_equals_the_uncached_run` |
| The plan counts shared entries once and never leaves a cache out | `test_cohort_plan_weather_cache_adds_only_what_the_bracket_does_not_hold` |
| Native files and bundles behave equally, and a hit needs no file | `test_native_weather_and_bundles_share_the_cache_of_the_stream` |

This is regression evidence against the uncached path. It is no FLEXPART parity.

## Not included

Cache on disk or between processes, reuse by another stream, a choice between cache and cohorts by the
planner, rain and other fields of full physics. #167 owns the persistent cache ([handoff](#handoff-to-167)).

# Host cache (#662)

[`with_host_cache(host_budget_bytes)`](../src/simulation/weather/host_cache.rs) keeps the result of `prepare_on_host` in memory for
the next pass. A hit does no read, hash, decoding, identity or geometry. The ordinary upload and device preparation follow.
It is for cards on which the first tier takes the memory of the particles ([Europe](benchmarks/europe-48h-50m-613.md#the-arm-with-the-cache)).
A declared simulation gets it automatically: the [host plan](weather-host-plan.md) gives it the host memory that nothing else needs. With one batch
there is no second pass, so there is no cache.

**Status: adopted for stage B on the MX150.** The [registered measurement](#hardware-measurement-of-the-host-cache-open) passed with 41.4 % less process time and
exact results. Europe is not qualified.

## What an entry is

| Kept, one immutable object behind an `Arc` | 32-bit planes |
| --- | ---: |
| Identified snapshot: 6 surface fields, T, U, V and q on L levels, SHA-256 | 6 + 4 L |
| Geometry: pressure and two heights on levels | 3 L |
| Pressure, two heights and W in m/s on interfaces | 4 (L + 1) |
| Terrain | 1 |
| Digests of snapshot and native motion, level tables, algorithm names | a few kB, not counted |

- With 137 levels these are 1,518 planes: **59,511,672 bytes for stage B, 288,353,208 bytes for Europe at 0.25°.** It is the number
  that `PreparedWeather::memory().host_bytes` always had.
- The native motion (138 planes) is not kept. The geometry has its converted values and its digest, and the upload needs no more. File
  and decoded messages end with the read.
- The entry does not depend on device, height target or number of threads.

## Identity and failures

- An entry is found by its position in the timeline. A hit requires the time, the snapshot digest and the native motion digest of the
  last record of this stream, the same two digests in the geometry, and grid and levels of the first analysis. Nothing is hashed again:
  the digests were computed from these objects, and no interface can change them.
- An entry that fails a check is given up, and the analysis is read again.
- An analysis is offered only after the device has confirmed it. Any error of the stream drops all entries. An early `restart` keeps the
  confirmed ones.
- A changed file is not seen by a hit, as in the first tier.

## Budget

- Admission is that of the first tier, for [its reason](#which-analyses-stay): the first *C* of *N* analyses, without replacement. *B* passes
  need *N + (B - 1)(N - C)* host preparations and always *B N* device preparations.
- The budget counts every entry completely, also one that the bracket uses. That is one allocation, not a copy.
- An analysis without room is prepared the ordinary way and counted in `over_budget`. The [host plan](weather-host-plan.md) gives whole analyses only.
- The plan contains the complete budget once, in `HostMemory::declared_fixed_bytes`, in addition to the three analyses of bracket and loading.
  So it counts up to three analyses more than exist. The plan of the device does not change.

## With the other options

| Option | Rule |
| --- | --- |
| First tier (#572) | It is asked first. What it keeps is not kept here, so no analysis is in both. An analysis that it admits later leaves this tier. |
| [Lookahead](weather-lookahead.md) | It starts no worker for an entry. An analysis from a worker can become an entry. While it waits it is in the budget of the lookahead, afterwards in this one. |

`host_cache_statistics()` gives budget, entries, held and peak bytes, and for `pass` and `total` `hits`, `misses`, `admitted`, `over_budget` and `evictions`.
`hits` is the number of avoided host preparations. A `WeatherRecord` of a hit has `from_host_cache: true` and no host times.

## Policies compared

Host preparations, counted by [this test](../src/simulation/weather/host_cache.rs), not measured in a run:

| Analyses x batches, entries | None | Prefix | LRU of the same size |
| --- | ---: | ---: | ---: |
| Stage B, 9 x 3, 4 | 27 | 19 | 27 |
| Stage B, 9 x 3, all 9 | 27 | 9 | 9 |
| Europe 48 h, 17 x 29, 16 | 493 | 45 | 493 |
| Europe 48 h, 17 x 29, all 17 | 493 | 17 | 17 |
| Europe 21 days, 169 x 29, 43 | 4,901 | 3,697 | 4,901 |

## Plans for Europe

**Calculated, no run.** 50,000,000 particles, `ledger_only`, budgets of [#613](benchmarks/europe-48h-50m-613.md) with 1.2 GB host reserve. These are the entries that the
[host plan](weather-host-plan.md) admits, at most one horizon.
`test_dataset_run_host_cache_plans_for_europe` repeats those of the present plan. The cache changes no number of batches.

**Present plan** with the [lifetimes of the batch loop](cohort-resource-lifetimes.md#effect-on-the-europe-plans), 23 batches in every row. The base of the host is 2.40 GB instead of 2.15 GB, because a cohort is larger:

| Host budget | Entries that fit | Host preparations 48 h | 21 days |
| ---: | ---: | ---: | ---: |
| No cache | 0 | 391 | 3,887 |
| 8 GB | 15 | 61 | 3,557 |
| 12 GB | 29 | 17 (17 entries) | 3,249 |
| 16 GB | 42 | 17 (17 entries) | 2,963 |

**Former conservative plan**, 29 batches in every row. It is the plan of the accepted run of #613:

| Host budget | Entries that fit | Cache | Planned host peak | Host preparations 48 h | 21 days |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 12 GB, no cache | 0 | 0 | 2.15 GB | 493 | 4,901 |
| 8 GB | 16 | 4.61 GB | 6.76 GB | 45 | 4,453 |
| 12 GB | 30 | 8.65 GB | 10.80 GB | 17 (17 entries, 4.90 GB) | 4,061 |
| 16 GB | 43 | 12.40 GB | 14.55 GB | 17 (17 entries, 4.90 GB) | 3,697 |
| Complete horizon | 169 | 48.73 GB | 50.88 GB | | 169 |

- #613 needed 1.8 s for each host part. Upper limits of the saving without a lookahead are therefore 14 min for 48 h, and 13, 25 and 36 min
  for 21 days. This is a projection. With a lookahead a part of the same time is already hidden, so the two savings must not be added.
- The complete horizon of 21 days needs no RAM of this size to run. A partial cache is enough to run and saves less.

## Evidence of the host cache

| Claim | Check |
| --- | --- |
| Equal winds, heights, identities and order over three passes for five budgets, with and without lookahead; exact reads, hits and limits | `test_weather_host_cache_equals_the_uncached_stream` |
| No more device memory in a bracket or between passes; empty after a failure | `test_weather_host_cache_holds_no_device_memory` |
| Another snapshot, motion or time, and mixed snapshot and geometry are refused | `test_weather_host_cache_refuses_every_foreign_analysis` |
| Missing, inconsistent and unusable analyses give the same error | the `invalidate_the_run` tests of the stream |
| Early restart and cancelled worker | `test_weather_host_cache_survives_an_early_restart` |
| Both tiers share no analysis | `test_weather_host_cache_and_device_cache_share_no_analysis` |
| Equal particles, ledgers and balances for three releases and partitions, 0 to 3 of 3 entries, with and without lookahead | `test_cohort_run_with_weather_host_cache_equals_the_uncached_run` |
| Native files: equal `particles.bin` and `ledger.json`, exact counters, memory once in the plan | `test_dataset_run_equals_the_ordinary_driver_for_every_host_budget`, `test_dataset_run_canonical_workloads_admit_the_qualified_options` |
| Three batches on the complete stage B data against the synchronous plan | `test_dataset_run_canonical_batches_equal_the_synchronous_plan_on_stage_b` |
| The four registered workloads on the complete stage B data | `test_dataset_run_arms_of_662_are_equal_on_stage_b` at `3f718187`, result below |

**Stage B on software WGSL** (2026-12-28, WARP on DX12, 1,000,000 particles, 24 h, 3 batches, all four workloads in one process):

- Particles `5a888d78…`, ledger `23d83725…` and all 27 preparations are equal in the four arms. The digests belong to this adapter. The accepted ones of the
  hardware are below.
- The counters are those of the table below. Requested: 535,605,048 bytes for 9 entries, 59,511,672 for the analysis that waits.
- Largest state of the device allocator with and without host cache: 138,739,712 bytes in use, 603,979,776 reserved, in 24 samples each. Not one byte more.
- Exact peak of the resident host memory: 672 MB without (planned 774 MB), 1,156 MB with the host cache (planned 1,314 MB). The difference of 484 MB is less than the
  535.6 MB of the entries, because the bracket shares them. The two later arms ran in the same process, so they have no peak of their own.
- Times of this adapter say nothing about the benefit.

This is regression evidence against the uncached path. It is no FLEXPART parity.

## Hardware measurement of the host cache (open)

**Closed: passed on 2026-12-28.** The title stays, because the frozen [registries](benchmarks/m2-hardware-campaign.md) link to it. The protocol below is the registered one.
Its workloads select the arms with keys that the runner no longer has, so they run only at the measured revision `b7c43927`
([reproduction](weather-host-plan.md#historical-arms)).

| Arm | `process_wall_ms`, median of 3 (range) | Ratio to R | Host peak, median [bytes] |
| --- | ---: | ---: | ---: |
| R reference | 37,745 (37,715 to 40,111) | 1 | 481,124,352 |
| H host cache | 22,124 (22,027 to 22,890) | **0.586** | 913,293,312 |
| L lookahead | 28,461 (28,322 to 28,917) | 0.754 | 495,718,400 |
| B both | 18,332 (18,258 to 18,443) | 0.486 | 913,190,912 |

All twelve runs had the required digests, plans and counters, and equal device memory. GeForce MX150, Vulkan, driver 582.42. Raw evidence:
[#662](https://github.com/Grodahn/flexpart-gpu/issues/662).

[#662](https://github.com/Grodahn/flexpart-gpu/issues/662) owns it, as one task for the [hardware queue](benchmarks.md#hardware-campaign-coordination). It also shows
the lookahead in several batches. The one-batch workloads of [#573](weather-lookahead.md#hardware-measurement-open) stay as they are.

- **Workload:** the accepted spread release of stage B, 24 h, 1,000,000 particles, with the partition of the sequential run of
  [#612](dataset-simulations.md#stage-b-on-hardware): 400,000 particles, one resident cohort, so **3 batches** and 27 preparations of 9 analyses. The four
  declarations differ in `id` and the two options only. All have `simulation_sha256` `dfe92e02…`.
- **Dataset:** `m1-scale-b`, `dataset_sha256` `6a4cdf97…`.
- **Budgets:** host cache 540,000,000 bytes (all 9 entries need 535,605,048), lookahead 60,000,000 bytes, the others as in #612.

| Arm | Workload | Host preparations | Hits | Workers |
| --- | --- | ---: | ---: | ---: |
| R reference | [reference](../fixtures/scale/deterministic-stage-b-spread-662-reference-v1.json) | 27 | - | - |
| H host cache | [host-cache](../fixtures/scale/deterministic-stage-b-spread-662-host-cache-v1.json) | 9 | 18 | - |
| L lookahead | [lookahead](../fixtures/scale/deterministic-stage-b-spread-662-lookahead-v1.json) | 27 | - | 21 |
| B both | [both](../fixtures/scale/deterministic-stage-b-spread-662-both-v1.json) | 9 | 18 | 7 |

Build and variables are those of the [declared simulations](dataset-simulations.md#commands). Hold the measurement lock. Order: R H L B, B L H R, R H L B, one
process each. `$ARM` is the name in the table, `$N` the round:

```powershell
target/release/m1-scale-run.exe plan "fixtures/scale/deterministic-stage-b-spread-662-$ARM-v1.json" $PREPARED_B/dataset.json "out/662-plan-$ARM"
```

```powershell
target/release/m1-scale-run.exe simulate "fixtures/scale/deterministic-stage-b-spread-662-$ARM-v1.json" $PREPARED_B/dataset.json "out/662-$ARM-$N"
```

| Required | Value |
| --- | --- |
| Final particles, every run | `d29ff2eac946c15b8f95125a40749049faa21b61ae06384b6a546774132292c3` |
| Ledger, 97 boundaries, every run | `8a01c69f13ca2c109743ac11204debec7d52cb120e69fed5a981107716dba299` |
| Plan | 3 batches of one cohort, the same `plan.gpu` in all arms; host peak 540,000,000 bytes higher in H and B |
| Counters | as in the table; `cancelled` = `over_budget` = `evictions` = 0; `held_bytes` 535,605,048 |
| Report | `process_wall_ms`, `model_wall_ms`, `stages_ms`, `weather_parts_ms`, `overlapped_ms`, `host_peak_resident_bytes`, allocator peaks, dedicated device memory from outside |

- **Stop** at another digest, plan or counter, a missing receipt, a lost device, a second process on the device or a memory budget that is exceeded. Do
  not raise a budget to pass.
- **Comparison:** H, L and B against R by the median of `process_wall_ms` with all three values. The effect of both is B against R, never a sum.
- **Decision** (criterion of the maintainer, 2026-12-28, registered before the first run): the median `process_wall_ms` of the host cache arm is at least 5 % shorter
  than that of the reference, with identical simulation results and within the declared budgets. Otherwise the uncached path stays the
  recommendation and the rejection is written here. Always report the ranges. The lookahead alone is decided by #573; `both` is reported and never added up from single gains.
- **Europe** is not part of it. A diagnosis needs its own authorization.

## Handoff to #167

What a tier on disk below the host cache would need. Nothing of it exists.

- **Unit:** one host product, the object above. The canonical fields alone would save reading and decoding, but not the geometry.
- **Identity:** inside of one process the stream's own record is enough. Between processes the key must contain the SHA-256 of `complete.grib`, the
  declaration (grid, hybrid tables, preprocessor), the schema version of the snapshot, the identity scheme, the versions of the decoder mapping and the
  algorithm ids of pressure, height and motion. The first analysis is not part of it: heights of the run arise on the device.
- **Verification:** a load must prove the stored bytes. Recomputing the snapshot digest costs what the identity costs today (0.36 s for each Europe analysis in
  #613). `IdentifiedSnapshot` and `VerticalTransformResult` cannot be built from stored data on purpose, so #167 needs a checked constructor for both.
- **IO:** 288 MB for each Europe analysis, 4.9 GB for 48 h, 48.7 GB for 21 days, uncompressed. It replaces 1.8 s of host work. At 1.8 s the break-even is 160 MB/s for
  reading and proving together. This is calculated; bandwidth, cold and warm, was not measured. A file in the cache of the operating system is still an encoded GRIB file
  and saves no decoding.
- **Publication:** staged and atomic, one writer, checksums, fail closed, as #167 already requires.
- **Memory:** a loaded entry is counted as one here. The disk needs its own budget and the same admission without replacement. No swap.
- **Order:** disk below RAM, inside of `prepare_on_host`, so the lookahead can hide the read. No second preparation path.
- **Time-major batches** (all cohorts for one bracket, then the next one) would need one preparation for each analysis and no cache. They need checkpoints of all
  particles between brackets: 96 bytes each, for 50,000,000 particles 4.8 GB out and in for each bracket. Not examined further; the scheduler stays as it is.
