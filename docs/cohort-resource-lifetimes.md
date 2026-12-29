# Lifetimes of the planned cohort resources (#663)

The [cohort plan](cohort-planning.md) added the uploads of a release and those of a weather preparation. This document
traces both and all other labels of the [inventory](../src/simulation/timeloop/cohort_plan/inventory.rs).

**Result:** in a run of `CohortRun` with one `WeatherStream` the two groups never exist together on the device. The planner uses this only if the
request says so: `MeteorologyResidency::with_preparation_between_steps()`. Without the call, capacities, batches and peaks are those of before; a new report only has the
lifetime `construction` and names the assumption. [Declared simulations](dataset-simulations.md#workload) can
[select it](#the-option-of-the-runner). It is off by default, so the partitions of #612, #613, #573 and #662 are unchanged. The hardware check is [open](#hardware-check-open).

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
| `cell_index_slot_order`, `cell_index_cursors`, `cell_index_control`, only with this [order](resident-advection.md#cell-index-order-opt-in-618) | driver constructor | every step | with the driver | yes | yes |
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

- 48 N L + 8 N = 314,947,048 bytes are excluded at the release. Preparations would fall from 493 to 391 in #613 (17 per batch), and from 4,901 to 3,887 in #614 (169 per batch).
- **23 batches are a calculation, not a capacity that hardware has confirmed.** Part 2 below checks a smaller case. Europe itself needs its own accepted run.
- A larger cohort uses more of the budget in the release step than any cohort before. The old plan had this part as an unintended reserve. That is why the hardware check comes first.
- A new partition changes no result: index, mass, random address and ledger of a particle do not depend on it ([invariants](cohort-scheduler.md#invariants)).

### Hypothesis, not implemented: two resident analyses

The runner declares a third resident analysis for the U and V that the drivers keep. With the statement the loading one might already stand for it. Two would then be enough, and the calculation gives
2,397,714 particles, 21 batches and 1,717,986,768 bytes. This is a separate optimisation. **No code uses it, no result above contains it**, and the maintainer decided on 2026-12-28 to keep three. It needs its own
issue, live-buffer check and hardware evidence.

## The option of the runner

`"preparation_between_steps": true` in `resources` of a [declared simulation](dataset-simulations.md#workload). Absent or `false` is the conservative plan, and the declaration, its digest and its partition stay
as they were. The receipt names the option in `workload.resources` and `plan.meteorology`; both keys are absent for the conservative plan. Reserve, margins and limits are the same.

- **Why it is valid there:** `run_batches` is the only loop of the runner. One task alternates `next_bracket` and `run_timestep`, and every cohort is part of a `CohortBatch`.
- **Fixed partition:** its budget is `batch_peak_bytes` of a plan for exactly the resident cohorts. For the conservative plan this is the sum `shared_bytes + n * cohort_peak_bytes` of before, byte for byte. With the
  option the sum would be too large. The historical mode `cohorts` has no option and keeps the sum.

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
| Runner: equal particles and ledger of both plans for each cache and lookahead, two release times, three batches | `test_dataset_run_with_phase_aware_plan_equals_the_conservative_plan` |
| Runner: the same with two resident cohorts in two batches | `test_dataset_run_with_phase_aware_plan_keeps_resident_cohorts` |
| Option absent: same declaration and budget; option set: same partition, host plan and reserve | `test_dataset_run_phase_aware_plan_is_optional_and_keeps_partitions` |
| The two workloads of part 2 and their plans; both complete on software WGSL | `test_dataset_run_arms_of_663_differ_in_the_option_only`, `test_dataset_run_arms_of_663_are_equal_on_stage_b` (needs the dataset) |
| The cell index order adds the same three buffers after every step; equal results of a stage B run with the option, the order, host cache and lookahead | `test_cell_index_order_adds_no_buffer_with_the_lifetime_of_a_step`, `test_dataset_run_arms_of_618_are_equal_on_stage_b` (needs the dataset) |
| The counted size of any mix of uses, sizes and uploads is exact, and one more or longer living buffer of 4 bytes is visible | `test_allocated_bytes_explain_every_live_buffer_and_nothing_else` |
| The rule of the MX150 explains the excess of the failed gate | `test_cohort_plan_control_bytes_depend_on_the_use_of_each_buffer` |
| Runner: an observed run has equal files, and its peak of each phase contains the transients that the plan lists | `test_dataset_run_with_allocator_observation_shows_the_transients_of_each_phase` |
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

## Hardware check (open)

**State:** part 1 failed on 2026-12-28 with the wrong test bound, so part 2 did not run ([#663](https://github.com/Grodahn/flexpart-gpu/issues/663)). Both causes are corrected and tested on software WGSL only.
**Both parts must run completely in a new campaign** with [registry version 3](benchmarks/m2-hardware-campaign.md#registry-version-3). Criteria, budgets and reserve are the same.

[#663](https://github.com/Grodahn/flexpart-gpu/issues/663) owns it, as one task of the [hardware queue](benchmarks.md#hardware-campaign-coordination). Fixed before any run.

**Part 1, possible now.** Vulkan, exclusive lock, no other program on the device:

```powershell
$env:WGPU_BACKEND='vulkan'; $env:FLEXPART_GPU_SOFTWARE='0'
cargo test --release --locked --test cohort_plan_gpu -- --nocapture --test-threads=1
```

Required: all tests pass on the hardware adapter that the output names. Keep the printed live bytes, sampled peak, allocator pair and phase plan.

**Part 2.** The accepted spread release of stage B, 24 h, 1,000,000 particles, `final_particles`, in one device budget of 1,282,000,000 bytes with the reserve of #612
(600,000,000). Both declarations have `simulation_sha256` `dfe92e02…` and differ in `id` and the option only. They are frozen; the plans are calculated for the limits of the MX150:

| Arm | Workload | Cohorts, batches | Weather preparations | Planned device peak |
| --- | --- | --- | ---: | ---: |
| A conservative | [conservative](../fixtures/scale/deterministic-stage-b-spread-663-conservative-v1.json) | 895,382 and 104,618, two batches | 18 | 681,999,928 |
| B phase-aware | [phase-aware](../fixtures/scale/deterministic-stage-b-spread-663-phase-aware-v1.json) | 1 x 1,000,000, one batch | 9 | 681,284,020 |

Build and variables are those of the [declared simulations](dataset-simulations.md#commands). `$PREPARED_B` holds `m1-scale-b`, `dataset_sha256` `6a4cdf97…`. First both plans, then the
one observed run of each arm, then the order A B B A, one process each; `$ARM` is `conservative` or `phase-aware`, `$N` the number of the run:

```powershell
target/release/m1-scale-run.exe plan "fixtures/scale/deterministic-stage-b-spread-663-$ARM-v1.json" $PREPARED_B/dataset.json "out/663-plan-$ARM"
```

```powershell
target/release/m1-scale-run.exe --observe-allocator simulate "fixtures/scale/deterministic-stage-b-spread-663-$ARM-v1.json" $PREPARED_B/dataset.json "out/663-observed-$ARM"
```

```powershell
target/release/m1-scale-run.exe simulate "fixtures/scale/deterministic-stage-b-spread-663-$ARM-v1.json" $PREPARED_B/dataset.json "out/663-$ARM-$N"
```

**Observed runs** give the allocator by phase. `batches[].device_allocator_by_phase` has the peak of used and reserved bytes for the construction of the cohorts, the first preparation, the release step, the other steps,
the later preparations and the confirmation. The program reads the allocator before every submission and at the end of each phase. `wgpu` frees a used buffer only during a submission or a poll, so the memory of recorded work
is largest at this point and a short peak is not missed. No submission, wait or lifetime is added. The reading costs host time: the times of these runs count for nothing, and the four runs of A B B A have no observation.

| Required | Value |
| --- | --- |
| Exit code, report | 0 and `receipt.json` in every run |
| Final particles, every run | `d29ff2eac946c15b8f95125a40749049faa21b61ae06384b6a546774132292c3` |
| Ledger, 97 boundaries, every run | `8a01c69f13ca2c109743ac11204debec7d52cb120e69fed5a981107716dba299` |
| Plan and preparations | as in the table above |
| Allocator, reserved | at most the configured device budget (the runner checks it) |
| Process, dedicated | sampled from outside at least every 100 ms, at most the configured budget |
| Report | planned peak; allocator used and reserved for the first bracket, the release step and later brackets from the observed runs; dedicated and shared from outside for every run |

- **Stop** at a memory error, a lost device, another digest or plan, a missing receipt or a second process on the device. Do not raise a budget or lower the reserve to pass.
- **Decision:** if one run exceeds the budget, no declaration for this device class uses the option until the excess is explained. A pass does not justify a smaller reserve.
- Only then may #614 declare a partition from the new plan. Frozen files and receipts of #612, #613 and #573 stay as they are.

## Interface for later work

- **#618 (sort scratch):** done. `CohortRunFeatures::sampling_order` selects the three `cell_index_*` rows. They have the lifetime `Run` and count in both phases. A run without the order keeps its plan.
- **#664 (plan matrix):** done. [Plans for memory classes](benchmarks/memory-class-plans-664.md) have both variants and name them; `plan.meteorology` records the choice.
- **Another runner that adopts the statement** needs the same loop, and must take the budget of a fixed partition from `batch_peak_bytes` of a plan for exactly these cohorts.
