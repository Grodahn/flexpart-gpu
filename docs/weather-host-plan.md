# Host memory of the weather preparation (#573, #662)

[`HostWeatherPlan::admit`](../src/simulation/weather/host_plan.rs) decides from the host budget of a run whether the
[lookahead](weather-lookahead.md) and the [host cache](weather-cache.md#host-cache-662) get memory. It is the only place that gives memory to them.
There is one weather preparation, [`WeatherStream`](../src/simulation/weather.rs). The decision changes when and how often its host part runs, never what it
computes. A [declared simulation](dataset-simulations.md) cannot select either option.

**Qualified:** stage B, 1,000,000 particles, 24 h, on the GeForce MX150 with driver 582.42, for one batch and for three batches. **Europe is not qualified.** Its plans are
calculated.

## Rule

*N* analyses for one pass, *B* batches, *a* host bytes for one analysis, *K* analyses in the [cache of complete analyses](weather-cache.md) (#572).

1. **Cohorts, bracket and lookahead** are planned together, with 3 *a*. This is the partition that a run always had.
2. If the budgets refuse this, they are planned once more **without the lookahead**, with 2 *a*. The preparation is then synchronous. If this is refused too, the run is refused.
   With *N* = 2 there is no coming analysis, so only this second plan exists.
3. **The host cache gets what is left:** *C* = min(*N* - *K*, floor((budget - reserve - planned peak) / *a*)) whole analyses. Without a second batch *C* = 0.
4. The plan is calculated once more with *C* entries. Particles, cohorts, batches and device plan must be equal to those before. Otherwise the run is refused.

These are at most three calculations. There is no search and no feedback: the cache cannot change the number of batches that justifies it.

| Question | Answer |
| --- | --- |
| Why does the lookahead come before the cache? | The same memory *a* hides up to *B* (*N* - 2) host preparations there and avoids *B* - 1 in the cache. On stage B with 3 batches: 21 against 2. |
| Why do the particles come before both? | The qualified runs had this partition. More batches repeat transport overhead and device preparations, which no host cache avoids. No run has measured the opposite. |
| Can both count the same free memory? | No. The cache sees only what the plan with the lookahead leaves. An entry in the bracket is one allocation, but the plan counts it in both. So it can count up to three analyses too much, never too little. |
| What if the computer has less free memory than the budget? | The [start check](dataset-simulations.md#memory-policy) refuses the run. The plan depends only on the declaration, so equal declarations have equal plans. |
| What without a host budget? | The library then admits no cache, because it would have no limit. A declared simulation always has a budget. |

**Not admitted is no error.** It is a result of the planning, before any weather is read. **An error of a run is never answered with another plan:** the run ends with
`failure.json`, which contains the plan, and nothing is repeated.

## In the receipt

`host_weather_plan` is in `plan.json`, in `receipt.json` and, after the planning, in `failure.json`.

| Field | Content |
| --- | --- |
| `analysis_host_bytes`, `analyses_per_pass`, `batches` | *a*, *N*, *B* |
| `lookahead` | `decision`, `host_bytes`, `expected_analyses` of the worker in all batches |
| `host_cache` | `decision`, `entries`, `host_bytes`, `reusable_analyses` = *N* - *K*, `expected_hits` = (*B* - 1) *C* |
| `expected_host_preparations` | *N* + (*B* - 1)(*N* - *K* - *C*) |
| `host_budget_bytes`, `host_reserve_bytes`, `planned_host_peak_bytes` | Budget, reserve and peak of all planned host memory together |
| `free_before_cache_bytes` | What step 3 could distribute |

| `decision` | Meaning |
| --- | --- |
| `admitted` | All that the run can use |
| `admitted_in_part` | Entries for a part of the reusable analyses |
| `host_budget` | No room for one analysis |
| `single_bracket`, `single_batch`, `complete_cache` | Nothing to prepare ahead; nothing used twice; everything kept already |

The actual counters are in `weather_lookahead` and `weather_host_cache`. These keys exist only if the option was admitted.

## Evidence

| Claim | Check |
| --- | --- |
| One batch has no cache; budgets for both, for a part, for the lookahead only, for none and for no run, each exact to one byte; the partition never changes; overflow is refused | `test_weather_host_plan_*`, with the real planner and without a device |
| The canonical workloads admit what the qualified arms had; the removed keys are refused | `test_dataset_run_canonical_workloads_admit_the_qualified_options` |
| Particles and ledger of the ordinary driver for every decision; actual counters equal to the expected ones | `test_dataset_run_equals_the_ordinary_driver_for_every_host_budget` |
| A damaged coming analysis fails without a retry | `test_dataset_run_with_a_damaged_coming_analysis_fails_without_a_retry` |
| The plans of [#664](benchmarks/memory-class-plans-664.md) keep their partition | `test_memory_class_plans_have_the_partition_of_the_canonical_plan` |
| Missing, inconsistent, foreign and cancelled analyses; cache with lookahead | tests of the [lookahead](weather-lookahead.md#evidence) and the [host cache](weather-cache.md#evidence-of-the-host-cache), unchanged |

This is regression evidence of the candidate. It is no FLEXPART parity.

### Check on the hardware

Rules, fixed before the first run. The present program runs the two canonical workloads. The frozen program of #573 and #662 (`b7c43927`) runs the arms with both options
that these replace: [lookahead](../fixtures/scale/deterministic-stage-b-point-573-lookahead-v1.json) and [both](../fixtures/scale/deterministic-stage-b-spread-662-both-v1.json).

- Order old, new, new, old, old, new for each workload, one process each, under the measurement lock and without a build beside it.
- **Required in every run:** the registered particles and ledger, 7 analyses from the worker, 0 or 18 hits, the same device plan, all within the budgets. Another value stops the check.
- **Time:** the median `process_wall_ms` of the present program is at most 1.05 of that of the frozen one. So the measured gains are kept. This is no new qualification of a gain.

**Passed on 2026-12-29** with revision `8189bb2f`, GeForce MX150, Vulkan, driver 582.42 ([receipt](../fixtures/scale/weather-host-plan-v1/receipt.json)):

| Workload | Admitted plan | Frozen, median of 3 (range) [ms] | Present, median of 3 (range) [ms] | Ratio |
| --- | --- | ---: | ---: | ---: |
| [Point](../fixtures/scale/deterministic-stage-b-point-v1.json), 1 batch | lookahead 59,511,672 bytes; no cache, `single_batch` | 10,416 (10,356 to 10,424) | 10,449 (10,402 to 10,524) | 1.003 |
| [Spread](../fixtures/scale/deterministic-stage-b-spread-batches-v1.json), 3 batches | lookahead 59,511,672 bytes; cache 9 entries, 535,605,048 bytes | 18,411 (18,377 to 18,459) | 18,555 (18,503 to 18,555) | 1.008 |

- Planned host peak 1,071,980,798 and 1,309,985,846 bytes in a budget of 4,000,000,000 with a reserve of 1,000,000,000. Observed peak at most 679,084,032 and 913,682,432 bytes.
- The device allocator had the same peaks in both programs. Dedicated memory was not sampled from outside.

## Historical arms

The registered measurements compared arms that a workload selected with `weather_lookahead` and `weather_host_cache`. These keys and the code for them are removed. The
workloads, registries and verdicts are unchanged and stay in the repository as evidence.

| Evidence | Revision that runs it |
| --- | --- |
| #573 and #662, registries version 1 and 2 | `b7c43927`, measured; also every later one up to `3f718187` |
| #663 and #618, registry version 3; combined workloads C and CP | `3f718187` |

```powershell
git worktree add ../flexpart-m2-evidence b7c43927
```

Then follow the [campaign document](benchmarks/m2-hardware-campaign.md#start) of that revision. The present runner refuses the workloads with these keys, so it cannot run another arm by mistake.

For a synchronous run with the present program, raise `host_reserve_bytes` until the plan says `host_budget`, as the tests do. This is a diagnosis and no mode.

## Handoff to #663

- **Interface:** `HostWeatherPlan::admit(demand, plan_cohorts)`. `plan_cohorts` gets the host bytes of all analyses and returns the partition. The choice of the device plan belongs inside of it, so
  that the host cache is decided after the final number of batches.
- `preparation_between_steps` is still a key of the workload. Nothing here selects it.
- Its two registered arms now differ in more than the option: the arm with two batches gets a host cache, the one with one batch does not. Compare the results there, not the times, or measure at `3f718187`.
- **Open finding on the MX150, older than this change:** `test_dataset_run_with_allocator_observation_shows_the_transients_of_each_phase` fails there in a debug build and passes in a release build.
  In the debug build the release step is only 13,442,128 bytes above the other steps, less than the planned transients of the release. Revision `3f718187` gives the same bytes. The cause is not
  known; probably it is when `wgpu` frees used buffers. It belongs to #663.
- The reserves stay. #663 measured 234 MB of allocator memory above the plan in the release step.
