# Cache of prepared analyses (#572)

[`WeatherStream`](../src/simulation/weather.rs) can [keep prepared analyses](../src/simulation/weather/cache.rs) for the
next pass over the same horizon. Sequential batches of the [cohort scheduler](cohort-scheduler.md) then do not prepare the
same weather again. The cache changes how often an analysis is prepared, and nothing else. It is off by default.
[Measurements](benchmarks/weather-cache-572.md)

```rust,ignore
let budget = WeatherMemory { host_bytes: 540_000_000, gpu_bytes: 147_600_000 };
weather.set_cache_budget(budget)?;
let meteorology = MeteorologyResidency::shared_bracket(nx, ny, levels)
    .with_weather_cache(budget, u32::try_from(weather.analyses_per_pass())?)?; // the same budget in the plan
```

## Boundary

- One entry is one complete `PreparedWeather`: identified snapshot, vertical geometry, U, V and W on the common heights
  and their column status, with density and gradient if the stream prepares them (#625). A hit reads, hashes, uploads and dispatches nothing. Only the adoption of the bracket stays.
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
| W and density belong to U/V | the same owner object |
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
planner, rain and other fields of full physics. #167 owns the persistent cache.
