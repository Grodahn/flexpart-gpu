# Europe, 21 days, 50 million particles (#614)

**Status: complete.** Run 1 failed on 2026-12-30 because of its input. [Run 2](europe-21d-50m-614-run-2.md) was accepted on the same day: [result](europe-21d-50m-614-result.md). This page is the protocol of both runs. The bound plan and the start command below are those of run 1, as written before its start.

Before run 1, the immutable program, full dataset, actual MX150 plan and Windows preflight passed. The original Stage B process-time gate remains **FAIL** at 5%. The maintainer approved the exception for this launch, with the investigation deferred. [Decision](https://github.com/Grodahn/flexpart-gpu/issues/154#issuecomment-8213115828), [qualification](m2-phase-f-integration-v1.md), [follow-up #810](https://github.com/Grodahn/flexpart-gpu/issues/810).

This is a deterministic engineering run. It is no parity claim, no forecast and no acceptance of #116.

## Frozen workload and execution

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

The [execution file of run 1](../../fixtures/scale/europe-21d-50m-614-execution-v1.json) binds the frozen ecCodes 2.34.1 release, the discrete NVIDIA GeForce MX150 (10de:1c90), Vulkan and driver 582.42. Its SHA-256 is `6dcd2768fe6be0d49d0167a987d60d75fd4e3deae868aba666aade8c548e5e33`. The program source is `3c4e8e45d5f6ecbc8759c30fcefd20550fe3bc18` and the executable SHA-256 is `6264393baceae7d899bc05830981f6da230434a9cbb87071bbe88414a35fa6e0`.

### Bound MX150 plan

| Resource or decision | Value |
| --- | --- |
| Partition | 23 sequential single-cohort batches, 2,269,112 particles per full batch, 79,536 in the last |
| Device budget / reserve / requested peak | 2,147,483,648 / 429,496,730 / 1,717,986,900 bytes |
| Host budget / reserve / requested peak | 12,000,000,000 / 1,200,000,000 / 10,763,362,366 bytes |
| Lookahead | Automatically admitted, one 288,353,208-byte slot, 3,247 planned worker analyses |
| Host cache | Partially admitted, 29 entries, 8,362,243,032 bytes and 638 expected hits |
| Weather work | 169 analyses per batch, 3,887 planned device preparations, 3,249 planned host preparations |
| Complete-analysis cache and transport order | #572 disabled based on the #613 allocation failure and partition tradeoff. Direct slot order because #618 applies to the Stage B grid. |

The plan uses the canonical lifetimes from PR #729 and the automatic host decisions from PR #728. The 23-batch model estimate is 12,273 to 24,688 seconds (3.4 to 6.9 h), calculated from #613 without credit for cache or overlap. Plan mode bound the actual hardware limits and program identity. Allocation and throughput for the full Europe horizon remain to be measured.

The local preflight artifacts are under `FLEXPART_DATA_ROOT/Target/issue-614/preflight-v1`. The plan SHA-256 is `64a0334c7fb3329d66c0ede87ccf8699c60b3eb3bf3af7eb251ff77500487b21`. The existing #611 verifier checked all manifest members at the registered dataset identity. The guarded checks before and after the plan reported no obstacles, on mains with zero competing builds or runners. After the plan, available host memory was 17,494,695,936 bytes, free VRAM was 1,808,793,600 bytes and free disk was 283,237,801,984 bytes. The existing Windows sampler commands returned positive dedicated-process memory and temperature from a single sample of an already running process. This sample checks the monitor queries ahead of the campaign.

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

The execution file fixes these limits for the entire run.

| Limit | Value | Reason |
| --- | --- | --- |
| Time of the process | **10 h** (36,000 s) | The 23-batch upper model estimate is 24,688 s and assumes every particle remains active. The 36,000 s cap leaves time for process overhead and variability. |
| Time without a new bracket | **10 min** (600 s) | The longest one of #613 took 9.1 s. A batch with all 50 million particles would need about 1.5 min for a bracket. |
| Free host memory at the start | 14 GB | 12 GB host budget plus 2 GB headroom, as in #613 |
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

**Historical: this was the start of run 1.** The tools now refuse this execution, because it has no admission of the dataset.

The maintainer approved the performance exception for this specific launch. Run from a separate PowerShell terminal after pausing Windows updates, connecting mains power and closing competing programs. The executable is already frozen outside the build tree. Run the following block once:

```powershell
$ErrorActionPreference = 'Stop'
Set-Location 'C:\dev\flexpart-gpu\.worktrees\m2-phase-f'
$env:FLEXPART_DATA_ROOT = 'D:\Dev\FLEXPART-GPU'
$env:PATH = 'C:\dev\flexpart-gpu\.worktrees\579-windows\.local-eccodes\env\Library\bin;' + $env:PATH
Remove-Item Env:ECCODES_DEFINITION_PATH, Env:ECCODES_SAMPLES_PATH -ErrorAction SilentlyContinue
$env:WGPU_FORCE_FALLBACK_ADAPTER = '0'
$execution = 'fixtures/scale/europe-21d-50m-614-execution-v1.json'
$run = "$env:FLEXPART_DATA_ROOT/Target/issue-614/run-1"
$runner = "$env:FLEXPART_DATA_ROOT/Target/issue-614/frozen/3c4e8e45d5f6ecbc8759c30fcefd20550fe3bc18-6264393baceae7d899bc05830981f6da230434a9cbb87071bbe88414a35fa6e0/m1-scale-run.exe"
$dataset = "$env:FLEXPART_DATA_ROOT/Prepared/ERA5/europe-21d/dataset.json"
if (Test-Path -LiteralPath $run) { throw "Run folder already exists: $run" }
python scripts/scale/europe_run.py check $execution $run
if ($LASTEXITCODE -ne 0) { throw 'Europe start conditions failed' }
python scripts/scale/europe_run.py run $execution $run --runner $runner --dataset $dataset
```

Look at `progress.json` if needed. During the run, #810 may use existing evidence and static source analysis only. Keep other GPU execution, builds, tests, benchmarks, intensive CPU work and large filesystem scans off the measurement machine. Defer empirical work until #614 has finished.

After `ACCEPTED`, evaluate:

```powershell
python scripts/scale/europe_scale.py --execution fixtures/scale/europe-21d-50m-614-execution-v1.json report report.json "$env:FLEXPART_DATA_ROOT/Target/issue-614/run-1"
```

After any other state keep the folder, write the first cause into #614 and stop. Do not start again with other values.

The guard keeps the launch inputs, plan, outcome and samples in the new `run-1` directory.

## Checks of the preparation

Offline, with synthetic receipts and a small program in place of the runner. No graphics card, no weather file and no
simulation was used.

```powershell
python scripts/scale/test_europe_scale.py
```

```powershell
python scripts/scale/test_europe_run.py
```

The first one also repeats the retained report of #613 with the extended code. The binding preflight above supplies the separate physical adapter and Windows monitor evidence.
