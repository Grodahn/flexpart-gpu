# Europe, 21 days, 50 million particles (#614)

**Status: execution gated.** The workload, the evaluation and the guarded start exist. There is no measurement, no plan of a
device and no acceptance of [#614](https://github.com/Grodahn/flexpart-gpu/issues/614). The [integrated hardware qualification](m2-phase-f-integration-v1.md) missed the process-time limit. The execution remains gated on a pass.

This will be a deterministic engineering run. It is no parity claim, no forecast and no acceptance of #116.

## Fixed now, decided later

| Fixed: [`europe-21d-50m-614-v1.json`](../../fixtures/scale/europe-21d-50m-614-v1.json) | Value |
| --- | --- |
| Period | 2018-12-20 00:00 to 2019-01-10 00:00 UTC, steps of 900 s |
| Work | 2,016 transport intervals, 2,017 ledger boundaries, 169 analyses for one pass |
| Particles, mass | 50,000,000, 5,000,000 kg, all released at the start |
| Release | `EUROPE-BOX` of [#613](europe-48h-50m-613.md#workload), seed 3 |
| Species, physics, output | those of #613, `ledger_only` |
| Weather | [`europe-21d`](../era5-europe-21d.md), SHA-256 `2fb54718feba3f3d7728735492228e866929f6a20ec695b3bef8a067ff5e5e0b` |
| Rules of the evaluation | [below](#rules-fixed-in-advance) |

`check` compares this file with that of #613. Only the end may differ.

The **execution file** does not exist yet. The [template](../../fixtures/scale/europe-21d-50m-614-execution-template.json) shows its form. The tools
refuse it until every line is decided:

| Open | Owner |
| --- | --- |
| Weather cache | #572 |
| Lookahead, host cache | No key any more: the [host plan](../weather-host-plan.md) decides from the host budget. The decision names the admitted plan. Not qualified for Europe. |
| Phase-aware plan | No key any more: every run has [this plan](../cohort-resource-lifetimes.md#who-states-the-lifetime). Calculated 23 batches instead of 29. Not qualified for Europe. |
| Memory budgets and reserves | the qualified adapter, with the [calculated plans of #664](memory-class-plans-664.md#handoff-to-614) |
| Program (SHA-256, revision), adapter and driver | phase F of #154 |
| Stop limits | [proposal below](#limits) |

- Each decision is a sentence with its evidence. "Not used, because ..." is a decision, too.
- If phase F makes a strategy the normal behaviour and removes its key, `resources` has no such key and the decision says so.
- The cell index order of [#618](../resident-advection.md#cell-index-order-618) is excluded. It is qualified for stage B only, so the runner always gives Europe the direct order. No key selects it any more.

## Evaluation

[`europe_scale.py`](../../scripts/scale/europe_scale.py) evaluates both campaigns with the same code. A process must pass the
[acceptance of #613](europe-48h-50m-613.md#acceptance-of-a-process), with 2,017 boundaries, and must have the qualified program, adapter and driver. The report of
#614 adds:

| Part | Content |
| --- | --- |
| `course` | For each day: active and dispatched particle-steps, living particles, exits, transport time and its cost for both kinds of steps. Hours with at least 50 % living particles |
| `costs` | Parts of each batch, number of cohorts, and the last full batch against the first one |
| `weather` | Requested, prepared and repeated analyses, counters of all caches, time for which the transport stood still. The counters must explain every analysis of every batch. |
| `memory` | Peaks of the receipt, and the samples from outside: median of each third of the run, peaks, lowest free memory, builds, temperature |
| `against_baseline` | [Comparison with #613](#fewer-particles-are-no-better-performance) |

The report is `PASS` only if the memory was seen during the whole run and did not grow, and no build ran beside it. Otherwise it is `FAIL` or
`INCOMPLETE` and the command ends with an error.

### Fewer particles are no better performance

In #613 a living particle cost about 150 ns for a step all the time. The cost for a *dispatched* step still fell from 146 to
109 ns, only because a third of the particles had left. After 21 days this effect will be much larger. Therefore:

- **Only the first 48 h compare performance.** Both campaigns have the same work there. The numbers of living and leaving particles must be equal
  at all 192 boundaries. If not, the program computes something else, and there is no comparison.
- A finding `faster` or `slower` also needs two processes on each side, separate ranges and at least 10 % difference, as in #613. With one process the report
  has the numbers and no finding.
- The values of the whole run are for the attribution of the costs. The report marks that their load is not comparable.
- If less than half of the dispatched steps are active, the report says that the load was not sustained. #614 then proves duration and
  stability. A sustained load needs its own bounded case. The workload is not changed.

### Rules fixed in advance

| Rule | Value | Reason |
| --- | --- | --- |
| Sustained load, bottleneck, time difference | 50 %, 20 %, 10 % | as #613 |
| Processes for a time finding | 2 | as #613 |
| Unplanned growth of memory | median of the last third more than 10 % above that of the first third, for dedicated device memory or the working set | In #613 these medians differed by at most 3.5 %. |

## Expected time

**Calculated from the receipts of #613, not measured.** `estimate` repeats it:

| | 29 batches, the plan of #613 | 23 batches, [calculated for #663](../cohort-resource-lifetimes.md#effect-on-the-europe-plans) |
| --- | ---: | ---: |
| Weather, every batch prepares all 169 analyses | 3.2 h | 2.5 h |
| Transport, everything has left after 48 h | 0.8 h | 0.8 h |
| Transport, nothing leaves | 4.3 h | 4.3 h |
| **Model time** | **4.1 to 7.5 h** | **3.4 to 6.9 h** |

- A cache or an overlap makes the run shorter. The estimate does not contain them, because their benefit is not qualified.
- It assumes that a living particle costs the same after day 2. Other positions can change the cost of the wind sampling.

## Limits

**Proposal.** The maintainer fixes the values in the execution file before the run.

| Limit | Proposal | Reason |
| --- | --- | --- |
| Time of the process | **10 h** (36,000 s) | 1.3 times the upper estimate for 29 batches, which already assumes that nothing leaves. **The 4 h of #613 are below the lower estimate.** |
| Time without a new bracket | **10 min** (600 s) | The longest one of #613 took 9.1 s. A batch with all 50 million particles would need about 1.5 min for a bracket. |
| Free host memory at the start | host budget + 2 GB | as #613 |
| Free host memory during the run | 2 GB, in three samples | The runner watches its own budget. This protects against other programs. #613 never had less than 15.9 GB. |
| Free space on the drive | 5 GB | The evidence needs less than 10 MB (calculated). The rest is a margin for the system. |

- The start is refused if the upper estimate for the actual number of batches exceeds the time limit. This is known after the plan, not after ten hours.
- A run that reaches a limit has no result. No limit and no budget changes during or after a run. A new attempt needs a new decision and a new folder.

## Guarded start

[`europe_run.py`](../../scripts/scale/europe_run.py) replaces the local script of #613. It runs one process and never repeats it. In this order:

1. Take `FLEXPART_DATA_ROOT/Target/gpu-measurement.lock`. A foreign lock ends the start.
2. Check workload, program, adapter, driver, mains power, free host memory, device memory and drive, and that no compiler, Docker client or other runner works.
3. Hash all 171 files of the dataset with the existing [verifier](../era5-europe-21d.md#verified-state). Nothing is downloaded or prepared.
4. Write the workload, run the plan mode, compare the estimate with the time limit, check the machine again.
5. Simulate. Windows stays awake.
6. Judge the end, free the lock, evaluate.

| File in the evidence folder | Content |
| --- | --- |
| `outcome.json` | **Last file: state, exit code, reason, identities, hashes.** If it is missing, there is no result. |
| `progress.json` | Brackets, elapsed time, time left. New after each bracket |
| `campaign.log`, `run.log`, `plan.log` | Steps of the script, complete output of the runner with times |
| `samples.csv` | Every 15 s: device memory of the process, working set, free host memory, compilers, clock, temperature, load |
| `workload.json`, `plan/`, `run/` | Input and reports of the runner |

**Time left:** the runner prints a line for each bracket. During the first batch the estimate uses the mean bracket and is too high, because
particles leave. After it, the batch before is the measure.

| State | Meaning |
| --- | --- |
| `ACCEPTED` | Exit code 0, `receipt.json`, no `failure.json`, and the evaluation accepts the receipt |
| `NOT_ACCEPTED` | Confirmed by the runner, refused by the evaluation |
| `FAILED` | [Failure report](../dataset-simulations.md#output) of the runner with stage and cause, or an end without any report: panic, abort, kill |
| `STOPPED` | A limit or an interruption with Ctrl+C |
| `REFUSED` | The simulation did not start. `step` and `error` say why. |

Only `ACCEPTED` ends with exit code 0.

The start check and the samples of the card use `nvidia-smi`. An adapter of another vendor needs its own query first.

If the script itself is killed, the runner can go on and the lock stays, with `owner.json`. End the process `m1-scale-run`
first, then remove the lock. Such a run has no `outcome.json` and no result.

## Start after the qualification

Conditions: phase F has decided all strategies, the hardware checks have passed, and the maintainer has approved the run.

1. Build the qualified revision with `eccodes` ([commands](../dataset-simulations.md#commands), [Windows](../windows-eccodes.md)). Copy the program out of `target`, so that no build replaces it.
2. Copy the template to `fixtures/scale/europe-21d-50m-614-execution-v1.json`. Fill in every value and decision, and add the file to the family
   `EUROPE-CAMPAIGN-614` of the [inventory](../reference-inventory.json). Commit it **before** the run.
3. Pause Windows updates, connect mains power, close other programs. Use a console of its own, because a program inside an editor or app ends with it.
4. Check without the lock. Every line of `obstacles` must be solved:

```powershell
python scripts/scale/europe_run.py check fixtures/scale/europe-21d-50m-614-execution-v1.json "$env:FLEXPART_DATA_ROOT/Target/issue-614/run-1"
```

5. Start once:

```powershell
python scripts/scale/europe_run.py run fixtures/scale/europe-21d-50m-614-execution-v1.json "$env:FLEXPART_DATA_ROOT/Target/issue-614/run-1" --runner $runner --dataset "$env:FLEXPART_DATA_ROOT/Prepared/ERA5/europe-21d/dataset.json"
```

6. Look at `progress.json` if needed. No build, test suite or download runs beside it.
7. After `ACCEPTED`, evaluate:

```powershell
python scripts/scale/europe_scale.py --execution fixtures/scale/europe-21d-50m-614-execution-v1.json report report.json "$env:FLEXPART_DATA_ROOT/Target/issue-614/run-1"
```

8. After any other state keep the folder, write the first cause into #614 and stop. Do not start again with other values.

The folder `Target/issue-614` must exist, `run-1` must not. `$runner` is the full path of the copied program.

## Checks of the preparation

Offline, with synthetic receipts and a small program in place of the runner. No graphics card, no weather file and no
simulation was used.

```powershell
python scripts/scale/test_europe_scale.py
```

```powershell
python scripts/scale/test_europe_run.py
```

The first one also repeats the retained report of #613 with the extended code. The queries of device memory and driver have not run
against a card here. They are those of the script of #613, except the free memory of the card.
