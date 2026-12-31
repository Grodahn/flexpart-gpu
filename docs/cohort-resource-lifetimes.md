# Lifetimes of the planned cohort resources (#663)

The [cohort plan](cohort-planning.md) added the uploads of a release and those of a weather preparation. This document
traces both and all other labels of the [inventory](../src/simulation/timeloop/cohort_plan/inventory.rs).

**Result:** in a run of `CohortRun` with one `WeatherStream` the two groups never exist together on the device, so the plan counts only the larger one. The request must state this:
`MeteorologyResidency::with_preparation_between_steps()`. Without the statement the planner adds both. The loop of the runner always states it, so every
[declared simulation](dataset-simulations.md#memory-policy) has this plan and no key selects it. It is [qualified](#hardware-check) for stage B on the GeForce MX150. **Europe is not qualified.**

## Which bytes

| Quantity | Meaning here |
| --- | --- |
| Requested live bytes | Sum of the `size` of all buffers that `wgpu` has not freed. The plan and this document use only these. |
| Allocator, used | Requested bytes with alignment. The alignment depends on the [use of the buffer](#what-a-device-counts-for-one-buffer). |
| Allocator, reserved | Blocks that the allocator holds. A block stays reserved while one buffer in it lives, and freed parts can be too small for the next buffer. |
| Process, dedicated / shared | What the operating system sees, with pipelines and driver memory |
| Host bytes | Memory of the process outside of the device. Staging counts in the plan for both. |

A lower requested peak proves only that the buffers need less at the same time. It does **not** prove that the reserved or the dedicated peak
falls by the same amount: the next phase may need new blocks although the last one freed as many bytes. The reserve of the caller covers this and is unchanged.

A buffer lives until its last handle is dropped **and** the host has polled the end of the last submission that uses it. `wgpu` 31 keeps the
command buffers, and with them the buffers, in the active submission until a poll or a later submission finds it complete.

## Why the two groups exclude each other

| Step | Code | Guarantee |
| --- | --- | --- |
| Preparation ends | `WeatherStream::load`, `PreparedSharedHeightW::release_native_uploads` | The status readback waits for a copy that was submitted after the preparation. Then the native uploads are dropped. `next_bracket` returns after that. A failure ends the stream. |
| Release ends | `CohortBatch::run_timestep` | It steps all cohorts and then reads the ledger of **each** one. Every readback waits for a copy that was submitted after all steps. This wait has always existed. A failure ends the run. |
| Order | caller | One task alternates between both calls, as `run_batches` of `m1-scale-run` does. The planner cannot check this, so it is the statement that the request makes. |

This holds for deterministic transport, any release profile and number of resident cohorts, sequential batches, both particle outputs, air
density, the #572 cache and the #573 lookahead. No wait was added.

## Crosswalk

C, N and L as in the [plan](cohort-planning.md#resources). "Ledger wait" and "status wait" are the two waits above.

| Label | Allocated in | Last use | Freed | Meets a preparation | Meets a release |
| --- | --- | --- | --- | --- | --- |
| `particles`, `transport_status`, `retirement_records`, `mass_partial_sums`, `pbl_surface_input`, `pbl_fields`, ledger | driver constructor | last step or readback | `CohortRun::complete` drops the driver and waits | yes | yes |
| `transport_queries`, `transport_winds`, `transport_predictor_state` | first transport step | every step | with the driver | yes, from the second bracket | yes |
| `turbulence_queries`, `turbulence_lane_status`, `turbulence_pbl_samples`, `turbulence_density_samples`, `turbulence_start_winds`, `turbulence_start_wind_status`, `turbulence_control`, only [with turbulence](cohort-planning.md#one-cohort-with-turbulence) | first step with turbulence | every step | with the driver | yes, from the second bracket | yes |
| `observer_*`, only with the [input observer](research/candidate-export-520.md), which owns them | `ForwardInputObserver::new` before the first step; the staging buffers in each readback | every observed step | with the observer; a staging buffer after its download | yes | yes |
| `cell_index_slot_order`, `cell_index_cursors`, `cell_index_control`, only with this [order](resident-advection.md#cell-index-order-618) | driver constructor | every step | with the driver | yes | yes |
| `particles_upload`, `pbl_fields_upload` | driver constructor | the next submission | with the poll that finds it complete | **yes**, the first one of each batch | **yes**, if a cache serves the first bracket |
| `release_templates` | release step | ledger check of that step | the next step replaces the handle, then its ledger wait | yes | yes |
| `release_sampling`, `release_templates_upload`, `release_sampling_upload` | release step | same step | ledger wait of this step | **no** | yes |
| `particle_readback` | `sync_particle_store` in `complete` | its copy | at the end of the download, one cohort after the other | no | no, `finalize` waits first |
| `prepared_winds`, `wind_column_status` | preparation | last step of the bracket | when bracket, stream and cache have dropped it | yes | yes |
| `loading_winds`, `loading_column_status` | preparation | become part of the bracket | as above | yes | **yes**, see below |
| `cached_winds`, `cached_column_status` | preparation | later passes | with cache or stream | yes | yes |
| `target_heights`, `preparation_control` | first preparation | whole run | with the stream | yes | yes |
| `native_*_upload` | preparation | same submission | status wait and `release_native_uploads` | yes | **no** |
| `native_*_staging` | same | same submission | status wait | yes | **no** |
| `column_status_readback` | status readback | its copy | at the end of the download | yes | **no** |
| `native_*_retained` | caller without `release_native_uploads` | | with the bracket | yes | yes, so the statement is refused |

### Counterexamples that stay in the plan

- **The third analysis.** Each driver keeps U, V and one status of the first analysis until its end (`CanonicalRunTarget`). From the third analysis on, a release that
  starts later meets these *and* the two analyses of the bracket. A complete cache holds one analysis more than the plan lists as cached. So only the *uploads* of the
  loading analysis are excluded, never its winds. `loading_winds` therefore has the lifetime `run`.
- **Uploads of the constructor.** They meet the first preparation. With a cache hit they meet the first step instead. They count in both phases.
  Without any cache they never meet the release. The planner does not use this, because a horizon of up to three analyses with a cache looks the same in its input.
- **A driver outside of `CohortBatch`.** `ForwardTimeLoopDriver::run_timestep` returns with the step in flight. A preparation then meets the release.
  `ReplicatedPerCohort` has the same problem. Such callers must not make the statement, and the planner refuses it for replicated weather.
- **A preparation in parallel with a step**, on another thread or by a later lookahead on the device. Not covered.
- **Host.** `ReleaseProducer` keeps the sampling geometry (48 C) until the next step. It does meet the next preparation, and a lookahead works during the steps. The host
  estimate still adds everything. The #573 lookahead and a host-only cache (#662) add nothing to the device; their bytes belong to the host budget.

## Model

With the statement the device peak of a batch is the larger of

- **preparation:** `run` + `construction` + `preparation`;
- **transport:** `run` + the larger of `construction` + `release` and `particle_readback`, for each cohort.

All resident cohorts still coincide in each phase. Buffer caps, margins, reserve and checked arithmetic did not change. Both sums grow with the capacity,
so the search still finds the maximum. `shared_bytes` and `cohort_peak_bytes` in the report still name each part by itself. **Their sum is then more than
`batch_peak_bytes`**: a budget made from this sum can admit more cohorts than intended.

## Effect on the Europe plans

**Calculated from the limits and budgets of the #613 receipt. The new partition has not run and is no proven capacity.** #613 and #614 have the same
plan, because the horizon does not enter it without a cache.

| Request | Particles in a cohort | Batches | Peak, requested bytes |
| --- | ---: | ---: | ---: |
| As recorded in #613: three resident analyses and one loading | 1,756,555 | 29 | 1,717,986,784 |
| Canonical plan, with the statement | 2,269,112 | 23 | 1,717,986,900 |

- 48 N L + 8 N = 314,947,048 bytes are excluded at the release. Preparations would fall from 493 to 391 in #613 (17 per batch), and from 4,901 to 3,887 in #614 (169 per batch).
- **23 batches are a calculation, not a capacity that hardware has confirmed.** The [hardware check](#hardware-check) has a smaller case. Europe itself needs its own accepted run.
- A larger cohort uses more of the budget in the release step than any cohort before. The old plan had this part as an unintended reserve. On stage B the allocator reserved 234 MB more than the plan in this step.
- A new partition changes no result: index, mass, random address and ledger of a particle do not depend on it ([invariants](cohort-scheduler.md#invariants)).

### Hypothesis, not implemented: two resident analyses

The runner declares a third resident analysis for the U and V that the drivers keep. With the statement the loading one might already stand for it. Two would then be enough, and the calculation gives
2,397,714 particles, 21 batches and 1,717,986,768 bytes. This is a separate optimisation. **No code uses it, no result above contains it**, and the maintainer decided on 2026-12-28 to keep three. It needs its own
issue, live-buffer check and hardware evidence.

## Who states the lifetime

`batch_loop_residency` in [`cohorts.rs`](../src/bin/m1-scale-run/cohorts.rs), beside `run_batches`, the only batch loop of the runner. One task alternates `next_bracket` and `run_timestep` there, and every
cohort is part of a `CohortBatch`. The statement is a property of this loop. It is no option of a workload, and a loop that prepares weather on the device during a step must not use this function.

- **Declared simulations and the mode `cohorts`** take their residency from it. `plan_request` in [`dataset_run.rs`](../src/bin/m1-scale-run/dataset_run.rs) builds the only request of a declared simulation.
- **Conservative accounting** stays the default of the planner for every caller without the statement, and the planner refuses the statement where the table below says so.
- **Fixed partition:** its budget is `batch_peak_bytes` of a plan for exactly the resident cohorts. The sum `shared_bytes + n * cohort_peak_bytes` would be too large.
- **Host memory:** the device plan is made inside of `plan_cohorts` of [`HostWeatherPlan::admit`](weather-host-plan.md#rule). The lookahead and the host cache follow from its final number of batches and cannot change it.
- **The former key `preparation_between_steps`** is refused as unknown, with `true`, `false` and `null`. A workload that never had the key was planned conservatively before. It keeps its schema and
  its digest, and its automatic partition can now have fewer batches. No result depends on the partition.

| Combination | Status |
| --- | --- |
| No cache, #572 cache (complete, partial), #573 lookahead, #662 host cache, #662 with #573, all three | proven |
| Release at the first step, in a later bracket | proven |
| Release over several brackets | proven for `CohortRun`; a declared simulation has one instant only |
| Several resident cohorts, several batches | proven |
| Replicated weather, retained native uploads, no loading analysis | refused by the planner; cannot be declared |
| Cell index order of the transport sampler (#618), alone and with #662 and #573 in three batches | proven: its three buffers live as long as the driver, no step creates or frees one, and they count in both phases. Stage B only, as the order itself |
| Other physics, another sampling order | not part of this proof; a new option needs its own row and check |

A host cache hit skips reading, decoding and geometry. The device then does the same uploads, the same status wait and the same release of the uploads, so nothing in the table of the two waits changes.

## Evidence

| Claim | Check |
| --- | --- |
| Uniform release from the second to the third bracket, four cohorts, one or two resident, several batches: after each `run_timestep` and `next_bracket` a further wait frees nothing | `test_cohort_plan_preparation_between_steps_matches_the_live_buffers` |
| Each later preparation starts below the bytes of the last step; the uploads of the constructors meet the first one; the winds of the first analysis stay | same test |
| Equal particles, ledgers and balances for both plans in the same budget, with a complete cache and with a lookahead | same test |
| The release of a single driver does meet the next upload | `test_cohort_plan_release_of_a_single_driver_meets_the_next_preparation` |
| Larger phase, density, cache, unchanged parts and host | `test_cohort_plan_preparation_between_steps_uses_the_larger_phase`, `test_cohort_plan_third_analysis_stays_in_the_transport_phase` |
| Exact budget, one byte less, refusal | `test_cohort_plan_preparation_between_steps_keeps_exact_budgets` |
| Refused combinations | `test_cohort_plan_preparation_between_steps_needs_the_bracket_of_a_stream` |
| The same handoffs and equal results for releases at the first step, in the last bracket and staggered, with host cache, lookahead, #572 cache and all together | `test_cohort_plan_preparation_between_steps_holds_for_release_times_and_caches` |
| Runner: particles and ledger of the ordinary driver for each cache and lookahead, two release times, three batches | `test_dataset_run_equals_the_ordinary_driver_for_release_times_and_caches` |
| Runner: the same with two resident cohorts in two batches | `test_dataset_run_with_resident_cohorts_equals_the_ordinary_driver` |
| Runner: the plan has the lifetimes of the loop; the qualified plan in its budget; the key is refused | `test_dataset_run_plan_uses_the_lifetimes_of_the_batch_loop`, `test_dataset_run_device_budget_admits_the_qualified_plan` |
| The host cache follows the final number of batches | `test_weather_host_plan_follows_the_lifetimes_of_the_device_plan` |
| One and three batches of the complete stage B data are equal | `test_dataset_run_canonical_partitions_are_equal_on_stage_b` (needs the dataset) |
| The cell index order adds the same three buffers after every step; equal results of a stage B run with the order, host cache and lookahead | `test_cell_index_order_adds_no_buffer_with_the_lifetime_of_a_step`; [hardware runs of #618](benchmarks/cell-index-order-618.md#result-on-the-consolidated-program) |
| The counted size of any mix of uses, sizes and uploads is exact, and one more or longer living buffer of 4 bytes is visible | `test_allocated_bytes_explain_every_live_buffer_and_nothing_else` |
| The rule of the MX150 explains the excess of the failed gate | `test_cohort_plan_control_bytes_depend_on_the_use_of_each_buffer` |
| Runner: an observed run has equal files, and its release step contains the transients of [at least one cohort](#why-the-peak-of-several-cohorts-varies) | `test_dataset_run_with_allocator_observation_shows_the_transients_of_each_phase` |
| The recorded #613 plan and the table above | `test_cohort_plan_europe_partition_changes_only_on_request` |

The device tests ran on software WGSL (WARP). In 15 combinations the sampled peak was between 41.2 and 65.7 MB.

**The plan is reached, not only bounded.** With a complete #572 cache and a release at the first step, uploads of the constructors, release and cache exist together: 65,667,072 sampled bytes against a plan of
62,620,328. The plan leaves small control buffers to the reserve or counts only their requested bytes, and DX12 counts every buffer in pages of 64 KiB. The large buffers rounded to pages give 62,849,024; the remaining 2,818,048 bytes
are 43 pages, one for each small buffer of this step. On Lavapipe, which counts 4 bytes, the same step reached 62,600,404 bytes and stayed below the plan. There the small buffers are 7,020 bytes.
It grows with the number of resident cohorts, not with particles or grid. The reserve must cover it, as before.

They count requested buffers and say nothing about blocks or dedicated memory of a graphics card.

### What a device counts for one buffer

`wgpu` counts the size that the driver requires. It depends on the requested size **and** on the usage flags. Asked directly through Vulkan (`vkGetBufferMemoryRequirements`, without `wgpu`, memory or GPU work, 2026-12-29):

| Driver | Storage | Uniform | Staging and readback |
| --- | --- | --- | --- |
| GeForce MX150, 582.42 | multiple of 16 bytes | multiple of 256 bytes | multiple of 16 bytes |
| Intel UHD 630 | multiple of 64 bytes | multiple of 64 bytes | multiple of 64 bytes |

The tests used the size of one storage word for every buffer. That is right only where all uses have one granularity, as on WARP and Lavapipe. On the MX150 it gave a bound that was 3,552 bytes too small here and 240 bytes too
small in #618. [`allocated_bytes.rs`](../tests/support/allocated_bytes.rs) now creates one buffer of exactly the same size and use, or one internal upload, and reads the counter. It contains no value of
an adapter and no tolerance. The planner did not change: its small buffers are allowances, and the reserve covers what a device adds.

### Why the peak of several cohorts varies

`test_dataset_run_with_allocator_observation_shows_the_transients_of_each_phase` failed on the MX150 in debug builds. It demanded the release transients of **both** resident cohorts at once. The cause is
the expectation of the test. It is no error of a lifetime, of `wgpu` or of the driver.

1. Every cohort has its own submission in a step. At the start of its step the second cohort confirms its previous submission with a `poll`. This wait has always existed.
2. The same `poll` also frees the uploads of the first cohort if the GPU has finished them by then. A debug build needs about 30 ms to prepare the second cohort, a release build 8 ms. The release step of the GPU takes about 20 ms.
3. So the same program can show one or two cohorts, depending on this race. One debug binary passed twice and failed twice. A release build with a wait after each submission shows one cohort every time.

| Release step, 2 x 70,000 particles, MX150 | Both cohorts | One cohort |
| --- | ---: | ---: |
| Planned transients, requested bytes | 26,880,000 | 13,440,000 |
| Allocator, used | 85,500,928 | 72,058,640 |
| Buffer memory counted by the HAL | 85,500,448 | 72,058,160 |
| Allocator, reserved | 234,881,024 | 234,881,024 |

- **The plan stays right.** Freeing earlier only lowers the peak. That no upload of a release meets a preparation rests on the ledger wait of every cohort, not on this race, and the tests of the handoffs check it.
- **The test** now demands the transients of one cohort. This is the exact amount that every order contains, no tolerance.
- **An observed peak of several resident cohorts is a lower bound.** Another timing can reach the planned sum. The qualified runs have one resident cohort and are not affected.
- Dedicated memory was not sampled from outside for this test.

## Hardware check

**Qualified on 2026-12-29** at `3f718187`: GeForce MX150, Vulkan, driver 582.42, stage B, 1,000,000 particles, spread release, 24 h, budget 1,282,000,000 bytes with the reserve of 600,000,000. The registered
[protocol](https://github.com/Grodahn/flexpart-gpu/blob/3f718187f416272eb6096ba59a671e85674a3789/docs/cohort-resource-lifetimes.md#hardware-check-open) ran completely
([report](https://github.com/Grodahn/flexpart-gpu/issues/663)). `cohort_plan_gpu` passed 6 of 6 tests.

| Value | [Conservative](../fixtures/scale/deterministic-stage-b-spread-663-conservative-v1.json) | [Phase-aware](../fixtures/scale/deterministic-stage-b-spread-663-phase-aware-v1.json) |
| --- | ---: | ---: |
| Cohorts, batches | 895,382 + 104,618, two | 1,000,000, one |
| Weather preparations | 18 | 9 |
| Planned device peak [bytes] | 681,999,928 | 681,284,020 |
| Allocator, reserved, largest | 637,534,208 | 915,751,936 |
| Dedicated, from outside | 576,364,544 | 860,958,720 |
| Process time, two runs [ms] | 34,151 and 32,306 | 20,563 and 20,828 |

- All runs have the same particles and ledger. The time is 37.7 % lower because one batch prepares the weather once. **This follows from the partition in this budget and is no general gain.**
- **The reserve is needed.** The allocator reserved 234 MB more than the plan in the release step. Nothing here justifies a smaller reserve.
- Both arms need the former key, so **they run only at `3f718187`**. Use a separate checkout of this revision. The present runner refuses the file with the key. The other file is still valid
  and gets the present plan with one batch.

### Check of the canonical plan

The present program without a key, on the state that also contains the automatic host plan. Rules, fixed before the first run. The former program is that of `ec50cb57`, the last revision with the key.

| Part | Runs | Purpose |
| --- | --- | --- |
| Device budget | former program with the phase-aware arm, present program with the [canonical workload](../fixtures/scale/deterministic-stage-b-spread-device-budget-v1.json); order former, present, present, former, former, present | the same plan without the key, and its time |
| Before | former program with the conservative arm, once before and once after the six runs | report only: what a workload without the key got until now |
| Three batches | present program with the [batch workload](../fixtures/scale/deterministic-stage-b-spread-batches-v1.json), once | host cache and lookahead after the partition |
| Phases | present program with `--observe-allocator`, once for the device budget and once for three batches | allocator by phase. Their times count for nothing. |

One process each, under the measurement lock, without a build beside it. **Required, another value stops the check:**

| Required | Device budget | Three batches |
| --- | --- | --- |
| Exit code, report | 0 and `receipt.json` | the same |
| Final particles, hashed again | `d29ff2eac946c15b8f95125a40749049faa21b61ae06384b6a546774132292c3` | the same |
| Ledger, 97 boundaries, hashed again | `8a01c69f13ca2c109743ac11204debec7d52cb120e69fed5a981107716dba299` | the same |
| Batches, device preparations | 1 and 9; conservative arm 2 and 18 | 3 and 27 |
| Planned device peak [bytes] | 681,284,020; conservative arm 681,999,928 | 312,606,336 |
| Lookahead, host cache | 7 analyses; no entry, `single_batch` | 7 analyses; 9 entries, 18 hits |
| Allocator reserved, and dedicated memory from outside with no gap above 100 ms | at most the budget of the workload | the same |

- **Time:** the median `process_wall_ms` of the present program is at most 1.05 of that of the former one for the device budget. This shows that the measured gain is kept. It is no new qualification of a gain.
- The conservative arm gets a host cache from the automatic host plan, so its time is **not** the isolated comparison of the campaign above.

**Passed on 2026-12-29** with revision `e5628967`, GeForce MX150, Vulkan, driver 582.42 ([receipt](../fixtures/scale/canonical-device-plan-663-v1/receipt.json)):

| Runs | Batches, host cache | Process time, median (range) [ms] | Allocator, reserved, in the observed run | Dedicated, from outside | Host peak, largest |
| --- | --- | ---: | ---: | ---: | ---: |
| Former program, phase-aware arm, 3 | 1, none | 13,549 (13,512 to 13,550) | - | 860,958,720 | 672,890,880 |
| Present program, canonical, 3 | 1, none | 13,551 (13,531 to 14,391) | 915,751,936 | 860,958,720 | 705,261,568 |
| Former program, conservative arm, 2 | 2, 9 entries | 15,318 (14,825 to 15,811) | - | 576,364,544 | 1,150,832,640 |
| Present program, three batches, 1 | 3, 9 entries | 18,633 | 541,716,480 | 485,625,856 | 913,715,200 |

- Every required value was met. The ratio of the times is 1.000. The largest sample gap was 46 ms.
- **The gain is smaller than in the campaign:** against the conservative arm the median is 11.5 % lower here, not 37.7 %. The lookahead and the host cache already avoid most of the repeated
  preparation of a second batch. The number has two runs of the former arm and no criterion.
- **The plan trades memory:** one batch has 285 MB more dedicated memory and does not need the 536 MB of the host cache.

| Allocator by phase, used / reserved [bytes] | Device budget | Three batches, largest |
| --- | ---: | ---: |
| Cohort allocation | 224,560,096 / 246,994,944 | 91,082,560 / 273,281,024 |
| First preparation | 305,832,144 / 616,093,696 | 172,354,224 / 290,058,240 |
| Release | 552,633,600 / 915,751,936 | 241,555,920 / 541,716,480 |
| Other steps | 360,631,200 / 503,316,480 | 164,753,248 / 503,316,480 |
| Later preparations | 340,450,592 / 503,316,480 | 202,172,960 / 503,316,480 |
| Confirmation | 355,179,808 / 637,534,208 | 159,302,128 / 503,316,480 |

## Interface for later work

- **#618 (sort scratch):** done. `CohortRunFeatures::sampling_order` selects the three `cell_index_*` rows, and the [run decides](resident-advection.md#cell-index-order-618) which order it has. If the rows would change the partition, the run is direct. They have the lifetime `Run` and count in both phases. A run without the order keeps its plan. Its qualified arms and the combined workloads C and CP ran at `3f718187`.
- **#664 (plan matrix):** done. [Plans for memory classes](benchmarks/memory-class-plans-664.md) have both variants and name them. The canonical plan is the phase-aware one. `plan.meteorology` of a receipt records the statement.
- **Another runner that makes the statement** needs the same loop, and must take the budget of a fixed partition from `batch_peak_bytes` of a plan for exactly these cohorts.
