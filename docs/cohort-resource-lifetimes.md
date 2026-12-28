# Lifetimes of the planned cohort resources (#663)

The [cohort plan](cohort-planning.md) added the uploads of a release and those of a weather preparation. This document
traces both and all other labels of the [inventory](../src/simulation/timeloop/cohort_plan/inventory.rs).

**Result:** in a run of `CohortRun` with one `WeatherStream` the two groups never exist together on the device. The planner uses this only if the
request says so: `MeteorologyResidency::with_preparation_between_steps()`. Without the call, capacities, batches and peaks are those of before; a new report only has the
lifetime `construction` and names the assumption. **No runner makes the call yet**, so the partitions of #612, #613 and #573 are unchanged. The hardware check is [open](#hardware-check-open).

## Which bytes

| Quantity | Meaning here |
| --- | --- |
| Requested live bytes | Sum of the `size` of all buffers that `wgpu` has not freed. The plan and this document use only these. |
| Allocator, used | Requested bytes with alignment |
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

**Calculated from the limits and budgets of the #613 receipt. No such partition has run, and none is a proven capacity.** #613 and #614 have the same
plan, because the horizon does not enter it without a cache.

| Request | Particles in a cohort | Batches | Peak, requested bytes |
| --- | ---: | ---: | ---: |
| As recorded in #613: three resident analyses and one loading | 1,756,555 | 29 | 1,717,986,784 |
| The same with the statement | 2,269,112 | 23 | 1,717,986,900 |
| Two resident analyses and one loading, with the statement | 2,397,714 | 21 | 1,717,986,768 |

- The runner declares a third resident analysis for the U and V that the drivers keep. With the statement the loading one already stands for it, so two are enough.
- 48 N L + 8 N = 314,947,048 bytes are excluded at the release. Preparations would fall from 493 to 391 or 357 in #613 (17 per batch), and from 4,901 to 3,887 or 3,549 in #614 (169 per batch).
- A larger cohort uses more of the budget in the release step than any cohort before. The old plan had this part as an unintended reserve. That is why the hardware check comes first.
- A new partition changes no result: index, mass, random address and ledger of a particle do not depend on it ([invariants](cohort-scheduler.md#invariants)).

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
| The recorded #613 plan and the table above | `test_cohort_plan_europe_partition_changes_only_on_request` |

The first two run on software WGSL. They count requested buffers and say nothing about blocks or dedicated memory of a graphics card.

## Hardware check (open)

[#663](https://github.com/Grodahn/flexpart-gpu/issues/663) owns it, as one task of the [hardware queue](benchmarks.md#hardware-campaign-coordination). Fixed before any run.

**Part 1, possible now.** Vulkan, exclusive lock, no other program on the device:

```powershell
$env:WGPU_BACKEND='vulkan'; $env:FLEXPART_GPU_SOFTWARE='0'
cargo test --release --locked --test cohort_plan_gpu -- --nocapture --test-threads=1
```

Required: all tests pass on the hardware adapter that the output names. Keep the printed live bytes, sampled peak, allocator pair and phase plan.

**Part 2, after a runner makes the statement.** Two workload files that differ from
[`deterministic-stage-b-spread-v1.json`](../fixtures/scale/deterministic-stage-b-spread-v1.json) only in `id` and `resources`: the same device budget and reserve in both, chosen so that the
old plan needs two batches and the new one needs one. Freeze both files and their plans (`m1-scale-run plan`) before the first run. Then, in the order A B B A, each in a new folder:

```powershell
target/release/m1-scale-run.exe simulate <workload> $PREPARED_B/dataset.json out/663-<arm>-<n>
```

| Required | Value |
| --- | --- |
| Final particles, ledger | equal in all runs |
| Allocator, reserved | at most the configured device budget (the runner checks it) |
| Process, dedicated | sampled from outside at least every 100 ms, at most the configured budget |
| Report | planned peak, allocator used and reserved, dedicated and shared, for the first bracket, the release step and later brackets |

- **Stop** at a memory error, a lost device, another digest, a missing receipt or a second process on the device. Do not raise a budget or lower the reserve to pass.
- **Decision:** if one run exceeds the budget, no runner uses the statement for this device class until the excess is explained. A pass does not justify a smaller reserve.
- Only then may #614 declare a partition from the new plan. Frozen files and receipts of #612, #613 and #573 stay as they are.

## Interface for later work

- **#618 (sort scratch):** add each buffer of the sorter to `population_resources` as a `Cohort` resource. Buffers that the driver keeps are `Run`, `DeviceStorage`, with
  a monotone `Size`; histogram and prefix buffers of fixed size use `Size::Fixed`. They then count in both phases. The option itself belongs into `CohortRunFeatures`, which must select these
  rows, so that a run without sorting keeps its plan.
- **#664 (plan matrix):** `CohortPlan::new` needs no device. Hypothetical limits go into `CohortDeviceLimits`, budgets into `MemoryBudget` and `HostMemory`. Compute each
  case with and without `with_preparation_between_steps()` and name the variant; `plan.meteorology` records it.
- **A runner that adopts the statement** calls it in its residency, can then declare two resident analyses, and must take the budget of a fixed partition from `batch_peak_bytes` of a plan for exactly these cohorts.
