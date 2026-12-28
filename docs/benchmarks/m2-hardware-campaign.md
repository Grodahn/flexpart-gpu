# Common hardware campaign of #573, #618, #662 and #663

One bounded campaign for the four optimisations of deterministic transport that are complete in software. **It has not run.** The software
evidence is in the documents of the owners. This page adds the common order, the combined arms and one tool that runs and judges everything.

| Question | Owner | Criterion, fixed before the first run |
| --- | --- | --- |
| Does the lookahead shorten the run? | [#573](../weather-lookahead.md#hardware-measurement-open) | median `process_wall_ms` at least 5 % shorter, and measured overlap in every run |
| Does the cell index order shorten the transport? | [#618](cell-index-order-618.md#hardware-measurement-open) | median `transport_with_ledger_readback` at least 10 % shorter |
| Does the host cache shorten a run with several batches? | [#662](../weather-cache.md#hardware-measurement-of-the-host-cache-open) | median `process_wall_ms` at least 5 % shorter |
| Is the phase-aware plan safe on the device? | [#663](../cohort-resource-lifetimes.md#hardware-check-open) | parts 1 and 2: planned batches, all memory within the budgets |
| What do they give together? | this page | no threshold. Reported, never added up from single gains |

Every run must have the accepted particles and ledger, the expected plan and counters, and stay within its budgets.

## Arms

All on stage B, 24 h, 1,000,000 particles, dataset `m1-scale-b`, `dataset_sha256` `6a4cdf97…`.

| Series | Arms | Batches | Order |
| --- | --- | ---: | --- |
| 1. Phase-aware plan, memory sampled | A [conservative](../../fixtures/scale/deterministic-stage-b-spread-663-conservative-v1.json), P [phase-aware](../../fixtures/scale/deterministic-stage-b-spread-663-phase-aware-v1.json) | 2, 1 | A P P A |
| 2. Lookahead, point release | S [synchronous](../../fixtures/scale/deterministic-stage-b-point-573-synchronous-v1.json), W [lookahead](../../fixtures/scale/deterministic-stage-b-point-573-lookahead-v1.json) | 1 | S W W S S W |
| 3. Cell index order | D [direct](../../fixtures/scale/deterministic-stage-b-spread-v1.json), I [indexed](../../fixtures/scale/deterministic-stage-b-spread-618-cell-index-v1.json) | 1 | D I I D D I |
| 4. Host cache and combinations | R, H, L, B of #662 and C [combined](../../fixtures/scale/deterministic-stage-b-spread-m2-combined-v1.json) | 3 | R H L B C, C B L H R, R H L B C |
| 5. Memory, sampled, not timed | S W D I R H L B C and [combined with the phase-aware plan](../../fixtures/scale/deterministic-stage-b-spread-m2-combined-phase-aware-v1.json) | as above, 3 | once each |

- **C is B with the cell index order.** C against R is the common effect, C against B the part of the order beside the weather options. The order of
  R, H, L and B is the registered one of #662.
- **The phase-aware plan has no timed combination.** With a fixed partition it changes the plan and no work. The last arm shows that its smaller budget
  holds together with the other options.
- **Host cache:** only series 4 can measure it, because one batch uses no analysis twice.
- **Series 1 comes first**, so all weather files were read once before the first timed process.
- **Europe** is not part of it. The cell index order is refused there.

## Procedure

Mains power, no other program on the device, no build. Use a clean checkout of one revision for everything. `FLEXPART_DATA_ROOT` is set, and `$PREPARED_B` holds the dataset.

1. Build, with the [ecCodes environment](../windows-eccodes.md#setup) loaded, and keep a copy of the program. The tests of step 2 build it again without ecCodes:

```powershell
cargo build --release --locked --features eccodes --bin m1-scale-run
```

```powershell
New-Item -ItemType Directory out; Copy-Item target/release/m1-scale-run.exe out/m1-scale-run.exe
```

```powershell
cargo test --release --locked --no-run --lib --bin m1-scale-run --test cohort_plan_gpu
```

2. Take `Target/gpu-measurement.lock` and run the device checks that are no simulation of this tool: part 1 of
   [#663](../cohort-resource-lifetimes.md#hardware-check-open), and steps 1 and 2 of [#618](cell-index-order-618.md#hardware-measurement-open) (equality on this
   device and the five cases of #446). Release the lock. If a check of an owner fails, that owner is not accepted, whatever the times say.
3. All series. The tool takes the lock itself:

```powershell
python scripts/scale/m2_hardware_campaign.py run out/m1-scale-run.exe $PREPARED_B/dataset.json out/m2-campaign
```

The 41 processes need about 20 minutes, estimated from the times of [#612](../dataset-simulations.md#stage-b-on-hardware) and not measured. One process may take
300 s. The checks of step 2 are not in this estimate.

## Budgets

| Budget | Series 1 | All others |
| --- | ---: | ---: |
| Device, with reserve | 1,282,000,000, 600,000,000 | 2,000,000,000, 600,000,000 |
| Host, with reserve | 4,000,000,000, 1,000,000,000 | the same |
| Host cache | - | 540,000,000 in H, B and C |
| Lookahead | - | 60,000,000 in W, L, B and C |

## Result and stop rules

`summary.json` has all values, medians and quotients, the sampled memory, the receipts' digests, program and adapter, and a decision for each owner.
`evaluate <folder>` judges the kept records again.

- **A series ends at its first failure**: exit code, missing receipt, other digest, plan or counter, a budget that is exceeded, a time limit, a build beside it. The others go on.
  An incomplete series decides nothing, and the tool ends with an error. Keep the folder. A repetition runs the complete campaign in a new one.
- **Never** raise a budget, lower a reserve or drop a run to pass.
- **Memory** is read from the Windows counters about every 20 ms. A gap of more than 100 ms is a failure. `scripts/benchmarks/process_memory.py` gives one value per second,
  too few for this check. How often the driver itself renews the counter is not known, so report the number of samples with the peak.
- **Rejected** means: the option does not become normal behaviour, and its owner writes the result down.
- A pass holds for stage B on this device. What follows is the adoption by each owner, phase F of its issue. #614 may use only what was qualified and applies to Europe.

## Software evidence

| Claim | Check |
| --- | --- |
| The combined arms differ from arm B in the named keys only, have the same partition and host plan | `test_dataset_run_combined_arms_add_the_order_and_the_plan_only` |
| Direct, indexed and both combined arms give equal particles, ledger and population on the complete data; 18 hits, 7 workers | `test_dataset_run_arms_of_618_are_equal_on_stage_b` (needs the dataset) |
| R, H, L and B are equal, A and P are equal | `test_dataset_run_arms_of_662_are_equal_on_stage_b`, `test_dataset_run_arms_of_663_are_equal_on_stage_b` |
| Order, checks, criteria and failures of the tool | [`test_m2_hardware_campaign.py`](../../scripts/scale/test_m2_hardware_campaign.py), with a stand-in program |

All ten arms of the ignored tests gave particles `5a888d78…` and ledger `23d83725…` on WARP (release build, 2026-12-28, `8eec7d58`). Compare such digests between release builds only:
a debug build compiles the DX12 shaders without optimisation, and there the four arms of the first test agreed on `b5f906ef…` and `25b5a58e…`.
WARP times say nothing about the hardware.
