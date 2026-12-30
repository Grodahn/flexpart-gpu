# Cell index order of the transport sampler (#618)

**Adopted for one workload.** The accepted spread release of stage B in one cohort has this order on the GeForce MX150 without any key: 18 % less transport time and 12 % less process time
([result](#result-on-the-consolidated-program)). Every other run is direct. In three batches the gain did not reach the process.
The [contract](../resident-advection.md#cell-index-order-618) says what it does and which run may select it.
The [prototype of #589](wind-sampling-589.md) needed 17 % less transport time. That number was the expectation for this code.

## Evidence on software WGSL

2026-12-28, WARP on DX12, serial tests.

| Claim | Check | Result |
| --- | --- | --- |
| Every slot occurs once. Winds and status of both stages have equal bits, for 1 to 6,000 slots, full, half active and empty | `test_cell_index_order_is_a_permutation_with_equal_sample_bits` | equal |
| A missing pass or workgroup, and an order of an earlier step, are fatal in both stages | `test_cell_index_order_missing_pass_or_workgroup_is_fatal_in_both_stages`, `test_cell_index_order_missing_scatter_rejects_the_run` | refused |
| Queries, winds, status, predictor state, corrected and published particles, retirement and ledger are equal after each of 13 boundaries, and the final output. 900 particles released over 1 h, exits, 100 slots never used, also in two cohorts | `test_cell_index_order_repeats_every_state_of_a_stage_b_run` | equal |
| Every other run or plan, a missing adapter, missing bindings and a budget that is too small are errors | `test_cell_index_order_is_refused_before_a_device_and_never_falls_back`, `test_cohort_plan_cell_index_order_*`, `test_sampling_order_refuses_every_other_run_by_name` | refused by name |
| Both arms below on the complete data: 1,000,000 particles, 24 h, native GRIB | `test_dataset_run_arms_of_618_are_equal_on_stage_b` (ignored) | particles `5a888d78…` and ledger `23d83725…` in both, 387,318 particles left. These digests belong to this adapter. |
| The order together with the [phase-aware plan](../cohort-resource-lifetimes.md#who-states-the-lifetime), host cache and lookahead in three batches | the same test, third run | the same digests |
| The 24 cases of #466, each step and ledger | `test_m1_scale_science_cases_do_not_depend_on_the_transport_order` (ignored) | orders equal. The accepted values belong to the hardware. |

- **Requested memory:** 4,000,008 bytes for the order, 40,236 for the cursors, 16 of control, together 4,040,260 more than the direct order. In the run with
  1,000,000 particles the allocator had 4,194,304 bytes more in use and the same 603,979,776 reserved. Another adapter can reserve more.
- **Limit of this adapter:** in one long process with the complete serial library suite, WARP rounds two shader modules with equal
  arithmetic differently in the last bit. The tests that compare modules then fail, on unchanged main the two of #471 and #647, here also two of the above.
  They pass in a process of their own. The cause inside WARP is not known. Run them with a filter.

This is regression evidence against the direct order. It is no FLEXPART parity and says nothing about time.

The two ignored tests of the complete data ran until `23b95756`. Now `test_dataset_run_canonical_partitions_are_equal_on_stage_b` has the canonical workloads.

## Hardware measurement (open)

**State: passed on 2026-12-29** at `3f718187` ([report](https://github.com/Grodahn/flexpart-gpu/issues/618#issuecomment-8176478370)): transport time 0.822, process time 0.921 of the direct order, all digests and all
cases of #466 and #446 exact. **It runs only at this revision or up to `23b95756`**, because the present runner refuses the key of arm I. This section retains the historical protocol for reproduction. See the [integrated qualification](m2-phase-f-integration-v1.md) for the four canonical workloads.

The first gate had failed on 2026-12-28, so nothing else of this protocol ran then ([#618](https://github.com/Grodahn/flexpart-gpu/issues/618)). The test expected 44,272 more bytes and the MX150 counted 44,512, because
this driver aligns the uniform buffer of the order to 256 bytes and not to 16 ([cause](../cohort-resource-lifetimes.md#what-a-device-counts-for-one-buffer)). The test now uses the size that the device counts for each buffer
and still requires equality. Criteria did not change.

[#618](https://github.com/Grodahn/flexpart-gpu/issues/618) owns it, as one task of the [hardware queue](../benchmarks.md#hardware-campaign-coordination).
Fixed before any hardware run of this code.

| Item | Value |
| --- | --- |
| Device | GeForce MX150, Vulkan. Record the driver; #589 used 582.42. |
| Dataset | `m1-scale-b`, `dataset_sha256` `6a4cdf9747a76dfbc00333ccd53c26a6c2b1300ca25a4878f5dcdafa2c81a2f1` |
| Arm D, direct | [accepted spread release](../../fixtures/scale/deterministic-stage-b-spread-v1.json): 1,000,000 particles, seed 3, 96 x 900 s, complete ledger, one cohort |
| Arm I, indexed | [the same](../../fixtures/scale/deterministic-stage-b-spread-618-cell-index-v1.json) with `resources.transport_order` = `cell_index`. Only this key and `id` differ. |
| Budgets, both arms | device 2,000,000,000 bytes with reserve 600,000,000; host 4,000,000,000 with reserve 1,000,000,000 |
| Order | D I, I D, D I: three rounds, one process each, one executable for all |

Build and variables are those of the [declared simulations](../dataset-simulations.md#commands). `$P466` is `Target/issue-466` below
`FLEXPART_DATA_ROOT`. Hold `gpu-measurement.lock` for everything after the builds.

1. **Equality on this device**, before any timing:

```powershell
$env:WGPU_BACKEND='vulkan'; $env:FLEXPART_GPU_SOFTWARE='0'
$env:FLEXPART_GPU_618_PREPARED="$P466/prepared-b"; $env:FLEXPART_GPU_618_ACCEPTED="$P466/science-b-2/candidate/report.json"
cargo test --release --locked --lib cell_index_order -- --nocapture --test-threads=1
cargo test --release --locked --bin m1-scale-run -- --ignored --exact --nocapture tests::test_m1_scale_science_cases_do_not_depend_on_the_transport_order
```

2. **The five accepted cases of #446.** Their grid is not stage B, so they run in the direct order only. The folder is the accepted run, the output is new:

```powershell
python scripts/corpus/m1_regression.py "$RUN_446" out/618-m1-regression
```

3. **Plans**, then the six processes. `$ARM` is `spread` or `spread-618-cell-index`, `$N` the round:

```powershell
target/release/m1-scale-run.exe plan "fixtures/scale/deterministic-stage-b-$ARM-v1.json" $PREPARED_B/dataset.json "out/618-plan-$ARM"
target/release/m1-scale-run.exe simulate "fixtures/scale/deterministic-stage-b-$ARM-v1.json" $PREPARED_B/dataset.json "out/618-$ARM-$N"
```

| Required | Value |
| --- | --- |
| Final particles, every run | `d29ff2eac946c15b8f95125a40749049faa21b61ae06384b6a546774132292c3` |
| Ledger, 97 boundaries, every run | `8a01c69f13ca2c109743ac11204debec7d52cb120e69fed5a981107716dba299` |
| `simulation_sha256`, `executable_sha256`, adapter | equal in all runs |
| Plan | one cohort; `plan.gpu.batch_peak_bytes` 4,040,260 bytes higher in I |
| SCIENCE-B-618 | `accepted adapter true, accepted values true` |
| **Transport time** | **median of `timing.stages_ms.transport_with_ledger_readback` of I at most 0.90 x that of D** |

- **The time** contains histogram, prefix sum, scatter, indirection, encoding, submission and the ledger readback of every step. Report all six values, the
  ranges, and particle steps per second, dispatched and active.
- **Weather brackets:** sum `batches[0].step_ms` over the steps 0 to 11 (first bracket) and 84 to 95 (last one). Entry 96 is the closing boundary without
  transport. #589 lost time in the last two brackets, so report both sums separately. They have no threshold.
- **Memory:** report side by side the requested bytes (`plan.gpu`), used and reserved bytes of the allocator (`memory.device_allocator_peak`), the host peak, and
  the dedicated and shared device memory of the process, sampled from outside at least every 100 ms. The reserved bytes must stay below the device budget.
  #589 saw 256 MiB more reserved memory.
- **Stop** at another digest or plan, a missing receipt, a lost device, a memory budget that is exceeded, or a second process on the device. Do not raise a
  budget to pass. An interrupted round is kept and the whole series starts again.
- **Decision:** below the threshold the order stays an option without a recommendation, and the result is written here. A pass holds for this workload and
  device only. Another grid, population or an automatic choice needs its own issue.

## Decision on the consolidated program

The qualification above ran at `3f718187`, before the automatic [host plan](../weather-host-plan.md) and the [device plan](../cohort-resource-lifetimes.md) of #573, #662 and #663. The gain
must exist on top of them. **These rules were committed before the first run.**

**Program:** `23b95756`, unchanged, one executable for all runs. Device, driver, dataset and required digests are those of the measurement above. Two arms of a pair differ only in
`resources.transport_order`. Every process has the automatic weather plan, the same budgets and the same reserve.

| Pair | Direct | Indexed | Purpose |
| --- | --- | --- | --- |
| One batch | [accepted spread release](../../fixtures/scale/deterministic-stage-b-spread-v1.json) | [registered arm](../../fixtures/scale/deterministic-stage-b-spread-618-cell-index-v1.json) | adoption |
| Three batches | [batch workload](../../fixtures/scale/deterministic-stage-b-spread-batches-v1.json) | the same with the key | adoption for this partition, with host cache and lookahead |
| Point | [point release](../../fixtures/scale/deterministic-stage-b-point-v1.json) | the same with the key | report only: the particles are together already, so the difference is the net cost of the order |

- **Order** for each pair: D I, I D, D I. One process each, under `gpu-measurement.lock`, without a build, a software adapter or another measurement beside it.
- **Then**, not timed: one run with `--observe-allocator` for both arms of the first two pairs, and the plan of the [device budget workload](../../fixtures/scale/deterministic-stage-b-spread-device-budget-v1.json) with and without the order.

| Required in every spread run, another value stops the series | Value |
| --- | --- |
| Final particles and ledger, hashed again | `d29ff2ea…` and `8a01c69f…` as registered above, 97 boundaries |
| Plan of a pair | equal cohorts, batches, host plan and reserve; device peak higher by the bytes of the order only (4,040,260 for 1,000,000 slots) |
| Batches, host cache hits | 1 and 0; 3 and 18 |
| Allocator reserved, and dedicated memory from outside with no gap above 100 ms | at most the device budget |

The two point runs of a pair must agree with each other.

**Adoption criteria, for each spread pair by itself:**

1. The median transport time of I is at most **0.90** of D. This is the registered criterion.
2. The median `process_wall_ms` of I is at most **0.95** of D. The two consolidations before accepted 1.05 as an unchanged time, so a gain has to be larger than this margin. Transport is about 70 %
   of the process now, so a gain of 10 % there can give 7 %. A gain that does not reach the process is no reason for a second canonical strategy.
3. No resource regression: reserved and dedicated memory of I exceed D by at most 256 MiB, the extra block that #589 saw, and stay within the budget. The number of batches does not grow.

**What follows from the result:**

| One batch | Three batches | Decision |
| --- | --- | --- |
| meets all | meets all | the order is canonical for both measured partitions |
| meets all | exact, but misses criterion 1 or 2 | canonical for one cohort only; several batches stay direct |
| misses one | any | no adoption. The option is removed, the direct order stays |

- **Scope of an adoption:** exactly the measured conditions as facts of the run (grid, heights, step, intervals, population, release, partition, device). No threshold between measured points is derived, and
  nothing changes the order during a run.
- **A partition has priority over the order:** if the buffers of the order do not fit into the partition that the run has without them, the run is direct.
- A missed criterion is not repeated or tuned. An interruption from outside repeats the complete pair, and the first attempt is reported.

### Result on the consolidated program

2026-12-29, GeForce MX150, Vulkan, driver 582.42 ([receipt](../../fixtures/scale/cell-index-order-618-v1/receipt.json)). All 18 timed and 4 observed runs were exact, none was repeated. Medians of three runs [ms]:

| Value | One batch, D | I | I / D | Three batches, D | I | I / D | Point, I / D |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| **Transport with ledger readback** (limit 0.90) | 9,607 | 7,877 | **0.820** | 10,061 | 8,592 | **0.854** | 1.083 |
| **Complete process** (limit 0.95) | 13,485 | 11,853 | **0.879** | 18,404 | 17,579 | **0.9552** | 1.007 |
| First weather bracket | 1,807 | 1,249 | 0.691 | 1,847 | 1,390 | 0.753 | 1.064 |
| Last weather bracket | 785 | 870 | 1.108 | 842 | 904 | 1.074 | 1.089 |
| Particle steps per second, dispatched [million] | 9.99 | 12.19 | 1.220 | 9.54 | 11.17 | 1.171 | 0.923 |
| Particle steps per second, active [million] | 6.85 | 8.35 | 1.220 | 6.54 | 7.66 | 1.171 | 0.923 |

| Memory [bytes] | One batch, D | I | Three batches, D | I |
| --- | ---: | ---: | ---: | ---: |
| Planned device peak | 681,284,020 | 685,324,280 | 312,606,336 | 314,246,596 |
| Allocator reserved, observed run | 915,751,936 | 915,751,936 | 541,716,480 | 541,716,480 |
| Dedicated, from outside | 860,958,720 | 860,958,720 | 485,625,856 | 485,625,856 |
| Host peak, median | 672,862,208 | 675,336,192 | 913,448,960 | 917,692,416 |

**Decision by the rules above:**

- **One batch: adopted.** All three criteria are met.
- **Three batches: direct.** Criterion 2 is missed by half a percentage point and stays missed. The transport saves 1,469 ms, but 585 ms of it are lost, because the run then waits longer for the
  weather: the lookahead has less transport to hide behind. The rule was fixed before, so there is no second series and no other limit.
- **Net cost of the order:** the point release has nothing to gain and needs 207 ms more, 2.2 ms for each step. This is why a point release is direct.
- **Smaller device budget:** with 1,282,000,000 bytes the order would need cohorts of 994,624 particles, so two batches instead of one. This run is direct.
- The gain in the process is larger than the 7.9 % of the first qualification, because the lookahead already shortened the rest of the process. Gains of different options must not be added.

### Check of the canonical order

Rules, committed before the first run. P is the present program without a key, D and I are the arms above with the program of `23b95756`. Order D I P, P D I, I P D for the spread release in one
batch and in three, one process each, under the same conditions and with the same required values. Then P once with `--observe-allocator` for both.

| Required | One batch | Three batches | Device budget workload, plan only |
| --- | --- | --- | --- |
| `transport_order.effective` of P | `cell_index` | `slot` | `slot` |
| Plan and host plan of P equal those of | I | D | D |
| Median transport and process time of P | at most 0.90 and 0.95 of D, and 1.05 of I | at most 1.05 of D | - |

**Passed on 2026-12-29** with revision `3d21779b` and the device and driver above ([receipt](../../fixtures/scale/cell-index-order-618-v1/receipt.json), `canonical_series`). All 20 runs were exact and the plans as required. Medians of three runs [ms]:

| Value | One batch, D | I | P | P / D | P / I | Three batches, D | I | P | P / D |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Transport | 9,587 | 7,874 | 7,880 | 0.822 | 1.001 | 10,069 | 8,594 | 10,070 | 1.000 |
| Process | 13,401 | 11,771 | 11,760 | 0.878 | 0.999 | 18,291 | 17,464 | 18,331 | 1.002 |

- P has the memory of I in one batch (planned 685,324,280, reserved 915,751,936 in the observed run, dedicated 860,958,720 bytes) and that of D in three (312,606,336, 541,716,480 and 485,625,856).
- The first process of P was slower in both pairs (12,622 and 19,305 ms), its transport was not. The reason was not examined.
- In three batches I has 0.9548 of the process time of D, again above the limit. The decision stays.
- A first start stopped in the third plan command, because the script named a program file that did not exist. Nothing had been measured.
- On the same device: `cell_index_order` 10 of 10, 24 cases of #466 with `accepted adapter true, accepted values true`, 5 cases of #446 without a differing value, `dataset_run_tests` 10 of 10, and the canonical
  workloads on the complete data equal in both orders.
