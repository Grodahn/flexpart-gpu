# Lookahead for the coming analysis (#573)

[`WeatherStream`](../src/simulation/weather.rs) can [prepare the coming analysis on the host](../src/simulation/weather/lookahead.rs)
while the device moves the particles through the current bracket. This changes when the host works, and nothing else.
A declared simulation has it whenever the [host plan](weather-host-plan.md) has room for one more analysis. The path without it is the reference.

**Status: adopted for stage B on the MX150.** The [registered measurement](#hardware-measurement-open) passed with 15.6 % less process time and exact
results. Europe is not qualified. The reason for the work was the
[Europe run](benchmarks/europe-48h-50m-613.md#bottlenecks-and-recommendation): 2.3 s of preparation and 2.8 s of transport alternate
in each bracket.

```rust,ignore
let mut weather = WeatherStream::new(context, source, start, end).await?
    .with_host_lookahead(host_budget_bytes); // the source must be `Send + 'static`
```

A [declared simulation](dataset-simulations.md) has no key for it. Its receipt says in `host_weather_plan` whether the lookahead was admitted, and why not.

## What runs where

| Part | Without | With lookahead |
| --- | --- | --- |
| Read, verify, decode, check of grid and time, identity, geometry | in `next_bracket` | on one thread, after the bracket before was delivered |
| Upload, encoding, submission, wait, status | in `next_bracket` | in `next_bracket` |

- Both ways call the same function, `prepare_on_host`. It has no access to the device. So a lookahead adds no submission and no
  wait, neither per step nor per bracket.
- **Exactly one analysis.** The stream starts a worker only when it delivers a bracket, for the later analysis of the next one.
  It starts none before it has taken the last result. This is the backpressure: a slow transport makes the finished
  analysis wait, a slow worker makes `next_bracket` wait.
- **No worker:** both analyses of the first bracket of each pass, and analyses that a [cache](weather-cache.md) or the
  [host cache](weather-cache.md#with-the-other-options) has. After the last analysis nothing is read. The stream does not know whether another batch follows.
- **Order:** the device gets the same submissions in the same order. Records, cache and counters are the same.
- **Threads:** the worker uses the threads of `with_geometry_workers`. The [decoder lock](windows-eccodes.md#threads) is
  sufficient, because only one thread reads.

## Failures and end

- A failure of the worker is reported by the `next_bracket` that needs the analysis, with the error of the synchronous path. The
  steps before it have then run, as without a lookahead. The stream has failed, and the run has no result.
- A panic of the reader, a thread that cannot start and an analysis beyond the budget are `WeatherError::Lookahead`.
- `restart` before the end of a pass, a failure and the drop of the stream cancel the worker and **wait for it**. It stops before its next
  part (read, identity, geometry). One part cannot be interrupted, so the wait is at most as long as the longest one.
  No thread and no open file outlives the stream.
- `StillInUse` is unchanged and leaves the worker alone. `source()` waits while a worker reads.

## Memory

| | Without | With lookahead |
| --- | --- | --- |
| Device | bracket, and one analysis while it loads | the same |
| Host during the transport | 2 analyses | 3 analyses, and the memory of the reader while it works |
| Host while loading | 2 analyses and the reader | 2 analyses |

- `host_budget_bytes` limits the finished analysis that waits: snapshot and geometry, `PreparedWeather::memory().host_bytes`. Stage B
  needs 59.5 MB, Europe at 0.25° 288 MB. All analyses of a run have one size, so the stream compares before it starts. If one does not fit, it is
  prepared the ordinary way and counted in `over_budget`.
- The file, its decoded fields and the native motion are not in this budget. They exist without a lookahead too, but then not
  during the transport.
- The plan of a declared simulation contains three analyses with a lookahead and two without, and one file and one native motion on the host.
- Other callers add the third analysis to `HostMemory::declared_fixed_bytes`. The
  [residency on the device](cohort-planning.md) does not change.

## Counters and times

- `lookahead_statistics()`: `started`, `taken`, `cancelled`, `over_budget`, budget and peak.
- `WeatherRecord::lookahead`, only for an analysis that was prepared ahead: `worker_ms`, and `wait_ms`, for which the stream had to wait.
  The overlap is `worker_ms - wait_ms`. The read, identity and geometry times of such a record are parts of `worker_ms`. They must not be
  added to the times of the caller.
- The receipt of a declared simulation has the entry `weather_lookahead` with both sums and `overlapped_ms`. `timing.stages_ms.weather` is
  the time that the run really stood still for the weather.

Times on a software adapter say nothing about the benefit: device and worker then use the same processor.

## Evidence

| Claim | Check |
| --- | --- |
| Equal winds, heights, identities, order and reads over two passes, for four cache sizes and for a budget that is one byte too small; nothing after the end is read | `test_weather_lookahead_equals_the_synchronous_stream` |
| The bracket is delivered while the next analysis is still read; only one is read ahead; a refused request changes nothing | `test_weather_lookahead_overlaps_the_bracket_with_one_analysis` |
| Missing, inconsistent and unusable analyses give the same error at the same request | `test_weather_stream_read_failure_invalidates_the_run`, `test_weather_stream_changed_grid_levels_or_time_invalidate_the_run`, `test_weather_stream_failed_device_preparation_invalidates_the_run` |
| A panic of the worker ends the stream | `test_weather_lookahead_worker_failure_invalidates_the_run` |
| Drop and early restart end the worker, and a restarted pass is complete | `test_weather_lookahead_cancellation_ends_its_worker`, `test_weather_lookahead_stops_before_the_next_step` |
| Equal particles, ledgers, balances and order for three releases and partitions, with and without a cache | `test_cohort_run_with_weather_lookahead_equals_the_synchronous_run` |
| A damaged coming analysis leaves no result | `test_cohort_run_with_damaged_lookahead_has_no_result` |
| Native files: equal `particles.bin` and `ledger.json` for one and three batches, with and without it | `test_dataset_run_equals_the_ordinary_driver_for_every_host_budget` |
| A damaged coming analysis ends a declared simulation, which is not repeated without the lookahead | `test_dataset_run_with_a_damaged_coming_analysis_fails_without_a_retry` |

This is regression evidence against the synchronous path. It is no FLEXPART parity.

## Hardware measurement (open)

**Closed: passed on 2026-12-28.** The title stays, because the frozen [registries](benchmarks/m2-hardware-campaign.md) link to it. The protocol below is the registered one.
Its lookahead workload has a key that the runner no longer has, so it runs only at the measured revision `b7c43927`
([reproduction](weather-host-plan.md#historical-arms)). The maintainer fixed the order A B B A A B and the median before the first run.

| | Synchronous | Lookahead |
| --- | ---: | ---: |
| `process_wall_ms`, median of 3 | 12,789 | **10,789** (ratio 0.844) |
| All values | 12,789 / 12,949 / 12,721 | 10,620 / 10,789 / 10,815 |
| `overlapped_ms` | - | 2,387 (2,333 to 2,403) |
| Host peak, median [bytes] | 672,653,312 | 672,501,760 |

All six runs had the required digests, plans and counters, and equal device memory. GeForce MX150, Vulkan, driver 582.42. Raw evidence:
[#573](https://github.com/Grodahn/flexpart-gpu/issues/573).

[#573](https://github.com/Grodahn/flexpart-gpu/issues/573) owns it. It is one task for the
[hardware queue](benchmarks.md#hardware-campaign-coordination). The question: does the overlap shorten the run on a real graphics card?

- **Workload:** stage B, 24 h, 1,000,000 particles from one point. The [synchronous](../fixtures/scale/deterministic-stage-b-point-573-synchronous-v1.json) and
  the [lookahead](../fixtures/scale/deterministic-stage-b-point-573-lookahead-v1.json) workload differ in `id` and `weather_lookahead` only. Both have
  `simulation_sha256` `a3eaf530…`, as the [point run of #612](../fixtures/scale/dataset-simulations-612-v1/receipt.json).
- **Dataset:** `m1-scale-b`, `dataset_sha256` `6a4cdf97…`. The workloads refuse any other one.
- **Several batches:** the [comparison of #662](weather-cache.md#hardware-measurement-of-the-host-cache-open) measures the lookahead there, alone and with the host cache.
- **Second workload only if needed:** the point release has 10.1 s of weather and 2.5 s of transport, so at most the transport can overlap. If
  this shows no clear overlap, add the key to the [spread workload](../fixtures/scale/deterministic-stage-b-spread-v1.json), which has 10.0 s and 9.7 s.

Build and variables are those of the [declared simulations](dataset-simulations.md#commands). Run the arms in turn, for example A B B A A B, each in a new folder:

```powershell
target/release/m1-scale-run.exe simulate fixtures/scale/deterministic-stage-b-point-573-synchronous-v1.json $PREPARED_B/dataset.json out/573-sync-1
```

```powershell
target/release/m1-scale-run.exe simulate fixtures/scale/deterministic-stage-b-point-573-lookahead-v1.json $PREPARED_B/dataset.json out/573-ahead-1
```

| Required | Value |
| --- | --- |
| Final particles, every run | `77cd286b7340eecc028b37c88218163d719d0862654597a575d4b65e473335fb` |
| Ledger, 97 boundaries, every run | `448febf35759fc4cd65dba556aa311838aa5e9165512b657eca3f8bc0be2f277` |
| Plan | equal in both arms |
| Lookahead | `started` = `taken` = 7 of 9 analyses, `cancelled` = `over_budget` = 0 |
| Report | `process_wall_ms`, `model_wall_ms`, `stages_ms`, `worker_ms`, `wait_ms`, `overlapped_ms`, host and allocator peaks, dedicated device memory from outside |

- **Stop** at another digest, another plan, a missing receipt, a lost device or a second process on the device. Do not raise a budget to pass.
- **Decision** (criterion of the maintainer, 2026-12-28, registered before the first run): `process_wall_ms` of the lookahead arm is at least 5 % shorter than that
  of the synchronous arm, with identical simulation results and unchanged budgets. The actual overlap is proven separately. Otherwise the synchronous path stays the
  recommendation, and the rejection is written here.
- **Still open:** the order above is an example, and the criterion names no statistic over the repetitions.
  [Phase F](benchmarks/m2-hardware-campaign.md#decisions-that-phase-f-must-supply) fixes both before the first run.

## Not included

Upload or preparation on the device during the transport, more than one analysis ahead, a lookahead across `restart`, a persistent
cache (#167), staging of cohorts (#163). The modes of `m1-scale-run` that read `preparation.json` have no such option.
