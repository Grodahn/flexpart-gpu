# Cohort and cache plans for several memory classes (#664)

What would the planner do with the Europe workloads if a device had more memory than the MX150? **Everything here is calculated.** Only one
plan has run: 2 GiB, conservative, no cache, 48 h, 29 batches of at most 1,756,555 particles ([#613](europe-48h-50m-613.md)).
The tables give no time, no minimum memory and no advice which device to use.

| Label in the matrix | Meaning |
| --- | --- |
| `qualified_on_hardware` | The accepted run of #613. No other line. |
| `failed_on_hardware` | The device plan that ran out of memory in #613: 2 GiB, conservative, complete device cache |
| `calculated_for_mx150_limits` | 2 GiB and a host budget that this computer can declare. **No run.** |
| `hypothetical` | Declared limits without a device |

**Inputs:** 50,000,000 particles, 281 x 169 columns, 137 levels, `ledger_only`. *48 h* is the frozen workload of #613 with 17 analyses. *21 days* is the period of #614
with 169 analyses. It is analysed only; #614 declares its own workload. Device budgets are in GiB (2^30), host budgets in GB (10^9), as in #613. Reserve: 20 % of the
device and 10 % of the host. All classes use the buffer limits that the MX150 reported. The policy ceiling of 2,000,000,000 bytes per buffer is lower, so larger
limits change nothing. Memory that a graphics unit shares with the host is not a device budget of this kind.

**A run now always has the phase-aware plan** ([#663](../cohort-resource-lifetimes.md)). The conservative lines stay for comparison and as the plan of the accepted run of #613. No declared simulation can select them any more.
The matrix is unchanged.

The [matrix](../../fixtures/scale/memory-class-plans-664-v1/matrix.json) has every number, with identities and assumptions.

## What limits each class

No cache, enough host memory, conservative / phase-aware [device plan](../cohort-resource-lifetimes.md#model). Without a cache the plan is the same for both periods.

| Device | Particles in a cohort, million | Batches | Resident cohorts | Preparations 48 h | 21 days | Limit |
| ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 2 GiB | 1.76 / 2.27 | 29 / 23 | 1 | 493 / 391 | 4,901 / 3,887 | device budget |
| 4 GiB | 4.55 / 5.07 | 11 / 10 | 1 | 187 / 170 | 1,859 / 1,690 | device budget |
| 6 GiB | 7.35 / 7.86 | 7 / 7 | 1 | 119 | 1,183 | device budget |
| 8 GiB | 10.14 / 10.66 | 5 / 5 | 1 | 85 | 845 | device budget |
| 12 GiB | 15.74 / 16.25 | 4 / 4 | 1 | 68 | 676 | device budget |
| 16 GiB | 19.79 | 3 | 1 | 51 | 507 | one buffer (`particles`), then device budget |
| 24 GiB | 19.79 | 2 | 2 | 34 | 338 | the same |
| 48 GiB | 19.79 | 1 | 3 | 17 | 169 | one buffer; all particles are resident |

- **Phase-aware plan:** fewer batches only at 2 and 4 GiB. It frees 315 MB of weather uploads, which is little in a larger class.
- **Host memory** is the next limit. A resident particle needs 496 bytes there in the release step. With 12 GB no class has fewer than 3 batches, and
  a cohort ends at 19.20 million particles. With 24 GB the 48 GiB class stays at 2 batches. One batch needs 26.1 GB.
- **One buffer:** from 16 GiB on, more memory gives more resident cohorts and not larger ones.

## Cache or batches

A pass needs *N* analyses. With *C* of them in a cache, *B* batches need *N + (B - 1)(N - C)* preparations. The device cache (#572) saves the complete preparation and takes
79 MB of device memory and 288 MB of host memory for each analysis. The host cache (#662) saves only the host part and takes only the 288 MB. The column "device / host" counts both parts.

48 h, phase-aware, 24 GB host:

| Device | No cache: batches, preparations | Complete device cache | Host cache with 17 entries, device / host |
| ---: | ---: | ---: | ---: |
| 2 GiB | 23, 391 | 406, 17 | 23, 391 / 17 |
| 4 GiB | 10, 170 | 15, 17 | 10, 170 / 17 |
| 6 GiB | 7, 119 | 9, 17 | 7, 119 / 17 |
| 8 GiB | 5, 85 | 6, 17 | 5, 85 / 17 |
| 12 GiB | 4, 68 | 4, 17 | 4, 68 / 17 |
| 16 GiB | 3, 51 | 3, 17 | 3, 51 / 17 |
| 24 GiB | 2, 34 | 2, 17 | 2, 34 / 17 |

21 days, phase-aware. The device cache has the size below *N* with the fewest preparations:

| Device | No cache | Device cache, 24 GB host | Host cache, 24 GB host, device / host | Host cache, 64 GB host |
| ---: | ---: | ---: | ---: | ---: |
| 2 GiB | 3,887 | 1 entry: 4,033 | 66 entries: 3,887 / 2,435 | 169 entries: 3,887 / 169 |
| 4 GiB | 1,690 | 4: 1,819 | 61: 1,690 / 1,141 | 169: 1,690 / 169 |
| 8 GiB | 845 | 5: 825 | 53: 845 / 633 | 169: 845 / 169 |
| 12 GiB | 676 | 29: 589 | 48: 676 / 532 | 169: 676 / 169 |
| 16 GiB | 507 | 40: 427 | 41: 507 / 425 | 166: 507 / 175 |
| 24 GiB | 338 | 18: 320 | 18: 338 / 320 | 143: 338 / 195 |

- **No cache is right** if all particles fit into one batch (48 GiB with 48 GB host), because no analysis is used twice. **No device cache is right** for 21 days at
  2 and 4 GiB: every size needs more preparations than none. The same holds for 48 h at 2 GiB with the conservative plan, except for the complete cache that failed.
  With the phase-aware plan two entries save 14 of 391 preparations and cost two more batches.
- **A complete device cache for 48 h** costs 5, 2 and 1 more batches at 4, 6 and 8 GiB, and none above. For 21 days it needs 13.4 GB on the device and 48.7 GB on the host: impossible up to 12 GiB,
  317 batches at 16 GiB, 5 instead of 2 at 24 GiB.
- **The host cache adds no batch** by its rule in the matrix. With 12 GB of host memory it competes with the particles from 6 GiB on. At 16 GiB only 4 entries fit.
- The [lookahead](../weather-lookahead.md) changes no plan and no count. It needs 288,353,208 bytes, which every plan contains.
- Fewer preparations are not a shorter run: transport, uploads and the number of batches have a cost that this analysis does not know.

## Sensitivity

| Changed | Result |
| --- | --- |
| Device reserve 10 / 20 / 30 % | Batches at 2 GiB: 24 / 29 / 36 conservative, 20 / 23 / 27 phase-aware. 4 GiB: 10 / 11 / 13 and 9 / 10 / 12. 8 GiB: 5 / 5 / 6. 24 GiB: 2 / 2 / 3. |
| Release peak | A cohort needs 327 bytes per particle during the run and 288 more in the release step. This short peak limits every class up to 12 GiB. A declared simulation has one release instant, and the planner has no input for a smaller peak, so there is no such plan. |
| Cache at 2 GiB, conservative, 1 / 4 / 8 / 12 / 17 entries | 31 / 41 / 69 / 235 / 591 batches, as recorded in #613 |
| Largest binding of 1 GiB | 10.63 million particles in a cohort. More cohorts, equal batches at 2, 8, 24 and 48 GiB. |
| WebGPU default buffers (128 MiB binding) with 16 storage buffers | 1.33 million particles, 38 cohorts. 37 batches at 2 GiB and 6 at 8 GiB, but still 2 and 1 at 24 and 48 GiB |
| WebGPU default with 8 storage buffers | Refused in every class: the transport needs 11 |

**Cell index order (#618):** 4 bytes per particle and 40 kB for each cohort on the stage B grid. The planner refuses it for Europe, so no line has it.

## Worth a later hardware check

1. 2 GiB: the phase-aware plan and the host cache, in the order below.
2. 4 to 12 GiB: complete device cache against host cache for a short period. Both need 17 host preparations, but the first one also saves the uploads and can cost batches.
3. 16 GiB and more: cohorts near the ceiling of one buffer, and several resident cohorts. No device has run either at this size.

## Handoff to #614

21 days on the MX150, 2 GiB with 20 % reserve. Planned device peak 1,717,986,784 bytes (conservative) and 1,717,986,900 (phase-aware), with and without host cache.

| Plan | Host budget | Entries | Batches | Preparations, device / host | Planned host peak | Needs first |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| Conservative | 12 GB | - | 29 | 4,901 / 4,901 | 2.15 GB | cannot be selected any more. It ran for 48 h, not for 21 days |
| Phase-aware | 12 GB | - | 23 | 3,887 / 3,887 | 2.40 GB | an own check for Europe. [#663](../cohort-resource-lifetimes.md#hardware-check) qualified the plan for stage B only |
| Conservative, host cache | 12 GB | 30 | 29 | 4,901 / 4,061 | 10.80 GB | [#662](../weather-cache.md#hardware-measurement-of-the-host-cache-open) |
| Conservative, host cache | 16 GB | 42 | 29 | 4,901 / 3,725 | 14.26 GB | #662 |
| Phase-aware, host cache | 12 GB | 29 | 23 | 3,887 / 3,249 | 10.76 GB | as phase-aware. This is what the runner plans. |
| Phase-aware, host cache | 16 GB | 41 | 23 | 3,887 / 2,985 | 14.22 GB | the same |

- The planned host peak must be free at the start. #613 had 19.1 of 34.1 GB free. The lines with 24 GB plan 21.4 GB, so the runner would have refused them there.
- The [table of #662](../weather-cache.md#plans-for-europe) has 43 entries for 16 GB, because its reserve is 1.2 GB. Here it is 10 %.
- No device cache for #614 on this device. A lookahead can be added to each line without a change; the [host plan](../weather-host-plan.md) admits it automatically.

## Reproduce

[The tests](../../src/bin/m1-scale-run/memory_class_plans.rs) call the function that `m1-scale-run plan` uses, with declared limits instead of a device. They need ecCodes for the build, but no adapter and no weather.
The CI job of the native decoder runs them.

```text
cargo test --release --locked --features eccodes --bin m1-scale-run -- memory_class_plans
```

| Check | Test |
| --- | --- |
| The planner still gives every line of the matrix | `test_memory_class_plans_equal_the_committed_matrix` |
| Budgets, partition and peaks of the #613 receipt, and its 12 cache plans | `test_memory_class_plans_reproduce_the_accepted_run` |
| Invalid limits and budgets are errors; an infeasible line has a reason and no batches | `test_memory_class_plans_refuse_invalid_limits` |
| The canonical plan of a run has the partition of the line without a cache, the lookahead and the entries that this partition leaves room for | `test_memory_class_plans_have_the_partition_of_the_canonical_plan` |

After an accepted change of the planner, run the first test with `FLEXPART_WRITE_MEMORY_CLASS_PLANS=1`, review the difference, renew the hash in the
[inventory](../reference-inventory.json) with `python scripts/reference_inventory.py --write` and correct the tables here. The earlier matrix stays in the Git history. The matrix names the digests of the
planner sources that wrote it. A changed comment changes a digest but no plan, so the check compares the plans.
