# M2 hardware campaign: preparation (#154, phase F)

[`m2_campaign.py`](../../scripts/benchmarks/m2_campaign.py) runs the registered hardware qualifications of #573, #618, #662 and #663 one after the other, with one
command, one build and one lock.

**Status: measured on 2026-12-28 and 2026-12-29, all four series passed** ([#154](https://github.com/Grodahn/flexpart-gpu/issues/154)). #573 and #662 are adopted in the
[host plan](../weather-host-plan.md), #663 in the [device plan](../cohort-resource-lifetimes.md#who-states-the-lifetime). #618 is adopted for the runs where it was [measured again](cell-index-order-618.md#decision-on-the-consolidated-program).

**The registries run only at a revision before this adoption**, for #573 and #662 at `b7c43927`, for #663 and #618 at `3f718187`. The present runner refuses the keys `weather_lookahead`,
`weather_host_cache`, `preparation_between_steps` and `transport_order`. It also gives the two-batch arm of #663 a host cache and the one-batch arm none, so its times are not comparable there. The registries, workloads and verdicts stay
unchanged. A new campaign needs a new registry version.

| Series | Protocol, normative | Before the timed runs | Order | Criterion |
| --- | --- | --- | --- | --- |
| #663 | [resource lifetimes](../cohort-resource-lifetimes.md#hardware-check) | `cohort_plan_gpu`, 2 plans | A B B A | every run within the unchanged budgets, also the dedicated memory from outside |
| #618 | [cell index order](cell-index-order-618.md#hardware-measurement-open) | equality tests, 24 cases of #466, 5 cases of #446, 2 plans | D I, I D, D I | median transport time at most 0.90 of direct |
| #573 | [lookahead](../weather-lookahead.md#hardware-measurement-open) | 2 plans | **open** | `process_wall_ms` at most 0.95 of synchronous, and overlap in every run |
| #662 | [host cache](../weather-cache.md#hardware-measurement-of-the-host-cache-open) | 4 plans | R H L B, B L H R, R H L B | median `process_wall_ms` of the host cache at most 0.95 of the reference |

The [registry](../../fixtures/benchmarks/m2-hardware-campaign-v1.json) holds these values with the workloads, digests, plans and counters. It is a transcription. If it
differs from a protocol, the protocol is right and the registry needs a new version. #614 is not part of it.
[Version 2](../../fixtures/benchmarks/m2-hardware-campaign-v2.json) repeats version 1 and adds the series `154` with the [combined workloads](#combined-workloads-registry-version-2).
[Version 3](../../fixtures/benchmarks/m2-hardware-campaign-v3.json) adds the [observed runs of #663](#registry-version-3).
A freeze file selects a version with `registry` and `registry_sha256`.

## Start

These commands reproduce the historical A/B series at their pinned revisions. See the [integrated qualification](m2-phase-f-integration-v1.md) for the canonical runner.

In the root of a clean checkout of the frozen revision, with [ecCodes](../windows-eccodes.md#setup) loaded and `FLEXPART_DATA_ROOT` set. Keep the freeze file and the
campaign folder outside of the checkout.

```powershell
. ./.local-eccodes/env.ps1
```

```powershell
python scripts/benchmarks/m2_campaign.py template "$env:FLEXPART_DATA_ROOT/Target/m2-qualification/freeze.json"
```

Phase F replaces every `null`. The check starts no GPU program and takes no lock:

```powershell
python scripts/benchmarks/m2_campaign.py preflight "$env:FLEXPART_DATA_ROOT/Target/m2-qualification/freeze.json"
```

**The campaign. Only with the authorization:**

```powershell
python scripts/benchmarks/m2_campaign.py run "$env:FLEXPART_DATA_ROOT/Target/m2-qualification/freeze.json" "$env:FLEXPART_DATA_ROOT/Target/m2-qualification/run-1"
```

The same command continues a campaign. The exit code is 0 if every series was measured completely, 2 if something blocks it, otherwise 1. **0 does not mean that a
criterion is met.** Read `report.md`.

## Decisions that phase F must supply

The tool refuses to start until the first five are in the freeze file.

| Decision | Why it is open |
| --- | --- |
| Authorization | Link to the approval of the maintainer. The tool records it and cannot check it. |
| Candidate revision and driver | The #466 cases of #618 require the accepted adapter, so the driver 582.42 |
| Series and their sequence | Matrix of phase F |
| #573: order and statistic | The protocol gives A B B A A B only as an example. The decision on 5 % names no statistic; only the median is implemented. |
| #573, #662, #663: may an interrupted series start again? | Only #618 says so: the round is kept and the whole series starts again |
| More regression gates | `additional_gates` of a series. A gate with the same identity runs once. |
| Combinations beyond the arm `both` of #662 | Series `154` of [registry version 2](#combined-workloads-registry-version-2). Single gains are never added. |
| #573: spread workload if the overlap is not clear | The protocol mentions it. It has no frozen declaration and no limit for "clear". |
| Warm-up | No protocol has one, so there is none. The preflight reads the complete dataset before the first run. |
| #663: allocator by phase | Solved by [registry version 3](#registry-version-3). Versions 1 and 2 do not contain it. |

## Combined workloads, registry version 2

Stage B, 1,000,000 particles, three batches of 400,000, budgets of #662. They hold all options at once. Europe refuses the cell index order, so they say nothing about #614.

| Arm | Content | Planned device peak [bytes] |
| --- | --- | ---: |
| R | `reference` of #662 | - |
| B | `both` of #662: host cache and lookahead | 377,606,568 |
| [C](../../fixtures/scale/deterministic-stage-b-spread-m2-combined-v1.json) | B with the cell index order | 379,246,828 |
| [CP](../../fixtures/scale/deterministic-stage-b-spread-m2-combined-phase-aware-v1.json) | C with the phase-aware plan | 314,246,596 |

- **Expected of C and CP:** the particles and the ledger of #662, 27 device preparations, 18 host cache hits, 7 workers, the host plan of B.
- **Series `154`, fixed before any run:** order R B C CP, CP C B R, R B C CP. R and B run again, because timed arms are never shared between series. Every registered digest,
  plan and counter is required, a sample at least every 100 ms, and at most the budget as dedicated memory.
- **No time threshold.** The maintainer registered none for a combination, so the criterion of the tool covers the resources only. Report the median of `process_wall_ms` of B, C and CP
  against R, and of C against B, with all values. This is a measured combination, never a sum. It adopts nothing by itself.
- **CP has no time question.** The partition is fixed, so its plan changes no work. It shows equality and the smaller budget.
- **Software evidence:** `test_dataset_run_combined_arms_add_the_order_and_the_plan_only` (until `3f718187`), and `test_dataset_run_arms_of_618_are_equal_on_stage_b` with the complete dataset (until `23b95756`). On WARP
  (release build, 2026-12-28, `8eec7d58`) C, CP and the eight arms of #618, #662 and #663 all gave particles `5a888d78…` and ledger `23d83725…`. Compare such digests between release
  builds only: a debug build compiles the DX12 shaders without optimisation, and there both arms of #618, C and CP agreed on `b5f906ef…` and `25b5a58e…`.

## Registry version 3

Version 2 with one addition: `observed_arms` of #663. After the plans and before A B B A the tool runs each arm once with `--observe-allocator` and requires used and reserved bytes of
[every phase](../cohort-resource-lifetimes.md#hardware-check) within the unchanged budget, beside all other requirements of a run. The report lists them by batch and phase and leaves out their times.
A timed run that was observed is refused.

**Still open after the campaign of 2026-12-28:** the complete series of #618 and #663. Both stopped at a test that applied the granularity of storage buffers to uniform buffers
([cause](../cohort-resource-lifetimes.md#what-a-device-counts-for-one-buffer)). The correction changes the revision, so nothing of that campaign is continued: new freeze file, new folder, version 3.

| Series | Everything that must run again |
| --- | --- |
| #663 | `cohort_plan_gpu` (all tests), 2 plans, 2 observed runs, A B B A |
| #618 | `cell_index_order` tests, 24 cases of #466, 5 cases of #446, 2 plans, D I, I D, D I |

`template` writes version 1. Set `registry` to version 3, `registry_sha256` to its hash, and `series` to `["663", "618"]`; the entry `154` under `decisions` may be absent.

## What the tool does

1. **Lock:** creates `Target/gpu-measurement.lock` with its owner. An existing lock is never taken over, also not an own one after a crash. The message says who holds it.
2. **Preflight:** revision and clean checkout, adapter and driver, other programs, mains power, hashes of all inputs, pinned ecCodes, rate of the memory sampler.
   Checkout, adapter, driver and other programs are checked again before every process, and other programs and power after it. Compilers and power count only beside a timed run.
3. **Build:** once. Every process runs a copy with a recorded SHA-256. `m1_regression.py` builds with its own command in the development profile; that program is built here too,
   and the tool must report the same SHA-256.
4. **Device:** Vulkan only, software adapter off, inherited `FLEXPART_GPU_*` and `WGPU_*` variables removed. The program has no selection by name, so its reported adapter
   must be the registered hardware. `cell_index_order` prints no adapter; the following #466 gate does.
5. **Each run:** exit code 0 and `receipt.json`, then identities, the plan of the mode `plan`, registered digests of receipt and files, counters and budgets.
6. **Observation:** dedicated, shared and working memory every 30 to 50 ms, `nvidia-smi` every second, wall time, peak memory. Every arm is observed in the same way. #618 and #663
   require a sample at least every 100 ms. The largest gap is reported, and #663 is not evaluated if one is larger.

It uses the runner of #612, the tests, `m1_regression.py`, the sensors of #466 and the condition checks of #549 and #574. New is only the direct reading of the Windows counters,
because the former PowerShell sampler cannot reach 100 ms.

## States and continuation

| State of a series | Meaning | Next `run` |
| --- | --- | --- |
| `COMPLETE` | All registered processes are measured and accepted | nothing |
| `FAILED` | A registered stop: other digest, plan or counter, no receipt, budget, second program on the device | **never again** in this campaign |
| `BLOCKED` | A condition was missing before the first timed process | continues, finished gates and plans stay |
| `INTERRUPTED` | Cut or disturbed from outside, for example a compiler, battery, the user or a crash | nothing. `--restart-series 618` starts it as a new attempt; after its first timed process only if the protocol or phase F allows it |
| `NOT_RUN` | Not reached | runs |

- After a failure with a report the campaign goes on with the next series. A lost device, a process without a report, a time limit, another adapter or a disturbance ends the call.
- Every attempt stays in the folder and in the report. A changed candidate, driver or decision needs a new freeze file and a new folder.
- **A reference regression is taken over** only inside of one campaign and only if program, revision, arguments, environment, adapter, driver and all input files have the same
  identity. Timed reference arms are never shared, because each belongs to the alternation of its series.
- Time limits against a hanging process are those of the earlier campaigns: 900 s for a run, 3600 s for a gate. They are no criterion.

## Files of a campaign

| File | Content |
| --- | --- |
| `freeze.json`, `registry.json` | What was frozen |
| `status.json` | Current state, progress and running step. Replaced in one step, so it can be read at any time |
| `events.jsonl` | History, only appended |
| `build-N/` | Logs of the build and the frozen programs |
| `series/<issue>/attempt-N/<step>/` | `run.log`, `record.json`, `samples.csv`, `adapter.csv`, and `result/` with `plan.json`, `receipt.json` or `failure.json` of the runner |
| `report.json`, `report.md` | All single values, medians, ranges, resources, compared digests, missing steps and the criteria |

`record.json` names how a process ended: `CONFIRMED`, `FAILURE_RECEIPT`, `NO_REPORT` or `TIMEOUT`. The tool never writes a `failure.json` in the name of the runner
([#665](../dataset-simulations.md#output)).

## Evidence

`python scripts/benchmarks/test_m2_campaign.py` runs offline with synthetic programs and receipts: complete campaign and order, limits, each kind of failure, missing receipts, other
identities, foreign and stale locks, interruption, refused continuation, changed evidence. It also compares the registry with the workloads and protocols. This proves the
orchestration only. No physical GPU run was made with it.
