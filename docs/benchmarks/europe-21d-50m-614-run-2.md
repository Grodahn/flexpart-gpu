# Second run of the Europe campaign (#614)

**Status: complete, `ACCEPTED` on 2026-12-30.** [Result](europe-21d-50m-614-result.md). The text below was written before the start.

Run 1 ended `FAILED` after 254 s, because the decoder rejected an analysis with negative humidity ([investigation](../research/era5-input-domain-614.md)). Its folder and its execution file stay unchanged. This page binds a new attempt with a new program. The workload, the evaluation and the limits are those of the [protocol](europe-21d-50m-614.md).

## What changed since run 1

| | Run 1 | Run 2 |
| --- | --- | --- |
| Program source | `3c4e8e45d5f6ecbc8759c30fcefd20550fe3bc18` | `d9c6e20a99c82829a250140b11a3a6939089460d` |
| Program SHA-256 | `6264393baceae7d899bc05830981f6da230434a9cbb87071bbe88414a35fa6e0` | `f30268d896983667c3e107f77fd3d10d2be6bbe3223c5ad0eb4bb723ce75f46f` |
| Negative humidity | rejected | zero, as FLEXPART 11.2, and [recorded](../prepared-flex-extract-decoder.md#negative-humidity) (#812) |
| Admission of all analyses before the start | none | [receipt](../dataset-admission.md) (#813) |
| Plan | compared with the time limit | must also equal the bound plan |

**Unchanged:** workload file, dataset, adapter and driver, budgets, reserves, stop limits, and the [performance exception](https://github.com/Grodahn/flexpart-gpu/issues/154#issuecomment-8213115828) of the maintainer. The failed 5 % gate of phase F stays failed, [#810](https://github.com/Grodahn/flexpart-gpu/issues/810) owns it. The performance campaign was not repeated for the new program.

## Execution

[`europe-21d-50m-614-execution-v2.json`](../../fixtures/scale/europe-21d-50m-614-execution-v2.json), schema `flexpart-gpu.europe-scale-execution.v2`, SHA-256 `a1352eabf0f5278e77e857dda9f123dea90f7aba4851328bebc172bf66c51129`. It adds two parts to the first schema:

| Part | Content |
| --- | --- |
| `admission` | File and hash of the [receipt](../../fixtures/scale/europe-21d-50m-614-run-2-v1/admission.json), and the identities it must have: dataset, program, decoder, canonical schema, ecCodes version, 11 normalized cells |
| `plan` | Batches, cohort capacity, device and host peak of the plan on the MX150 |

Only an execution with both parts can start. That of run 1 stays readable for the evaluation.

| Plan on the MX150 | Value |
| --- | --- |
| Batches | 23, one after the other |
| Particles per batch | 2,269,112, the last 79,536 |
| Device budget / reserve / planned peak | 2,147,483,648 / 429,496,730 / 1,717,986,900 bytes |
| Host budget / reserve / planned peak | 12,000,000,000 / 1,200,000,000 / 10,763,362,366 bytes |
| Model time, calculated from #613 | 12,273 to 24,688 s, limit 36,000 s |

## Checks of the device path

The three analyses that the first program rejected went through the real path of a run on the MX150: decoder, host preparation, upload, device kernels and device status ([report](../../fixtures/scale/europe-21d-50m-614-run-2-v1/device-check.json)). Two short simulations with 100,000 particles and the budgets of the campaign read them. Both ended `COMPLETE` with a mass ledger that passes.

| Analysis (UTC) | Cells set to zero | Canonical identity equals the receipt |
| --- | ---: | --- |
| 2018-12-30 06 | 2 | yes |
| 2019-01-04 03 | 5 | yes |
| 2019-01-04 09 | 4 | yes |

This shows that the device accepts the analyses. It is no comparison with FLEXPART and says nothing about the full horizon.

## Preflight

`preflight` does every step of the [guarded start](europe-21d-50m-614.md#guarded-start) with the same code, takes one sample of the monitor and ends before the simulation. `READY` is its only good end. It writes no result of a run.

```powershell
python scripts/scale/europe_run.py preflight fixtures/scale/europe-21d-50m-614-execution-v2.json "$env:FLEXPART_DATA_ROOT/Target/issue-614/preflight-v2" --runner $runner --dataset $dataset
```

## Start

Only the maintainer starts the run, once, from a separate PowerShell window. Before: pause Windows updates, connect mains power, close other programs.

```powershell
$ErrorActionPreference = 'Stop'
Set-Location 'D:\Dev\worktree\flexpart-gpu\issue-614-run-2'
$env:FLEXPART_DATA_ROOT = 'D:\Dev\FLEXPART-GPU'
$env:PATH = 'C:\dev\flexpart-gpu\.worktrees\579-windows\.local-eccodes\env\Library\bin;' + $env:PATH
Remove-Item Env:ECCODES_DEFINITION_PATH, Env:ECCODES_SAMPLES_PATH -ErrorAction SilentlyContinue
$env:WGPU_FORCE_FALLBACK_ADAPTER = '0'
$execution = 'fixtures/scale/europe-21d-50m-614-execution-v2.json'
$run = "$env:FLEXPART_DATA_ROOT/Target/issue-614/run-2"
$runner = "$env:FLEXPART_DATA_ROOT/Target/issue-614/frozen/d9c6e20a99c82829a250140b11a3a6939089460d-f30268d896983667c3e107f77fd3d10d2be6bbe3223c5ad0eb4bb723ce75f46f/m1-scale-run.exe"
$dataset = "$env:FLEXPART_DATA_ROOT/Prepared/ERA5/europe-21d/dataset.json"
if (Test-Path -LiteralPath $run) { throw "Run folder already exists: $run" }
python scripts/scale/europe_run.py check $execution $run
if ($LASTEXITCODE -ne 0) { throw 'Europe start conditions failed' }
python scripts/scale/europe_run.py run $execution $run --runner $runner --dataset $dataset
```

After `ACCEPTED`, evaluate:

```powershell
python scripts/scale/europe_scale.py --execution fixtures/scale/europe-21d-50m-614-execution-v2.json report report.json "$env:FLEXPART_DATA_ROOT/Target/issue-614/run-2"
```

After any other state keep the folder, write the first cause into #614 and stop.
