# Paired execution of the registered M1 cases (#446)

**Verdict: PASS for the five registered cases A to E.** FLEXPART 11.2 and the GPU ran in pairs under the accepted
registration `1e5ed607428d37909f688a8cce4286f4ec261fd8b4926327931b1e1a70c5311f`
([acceptance](https://github.com/Grodahn/flexpart-gpu/pull/463#issuecomment-8012192477)). The verdict covers only
[this envelope](#scope). It is not the acceptance of M1, which is a [separate decision](m1-acceptance-263.md) (#263).

| Case | Verdict | Largest error east / north / vertical | Largest share of a budget | Fate of both programs | Mass at the end |
| --- | --- | --- | --- | --- | --- |
| A | PASS | 0.60 mm / 0.84 mm / 0.0007 mm | 27.7 % | airborne | 16 kg airborne |
| B | PASS | 10.2 mm / 4.8 mm / 0.15 mm | 17.2 % | airborne | 16 kg airborne |
| C | PASS | 2.5 mm / 4.4 mm / 0.27 mm | 10.5 % | airborne | 16 kg airborne |
| D | PASS | 4.4 mm / 4.5 mm / 1.3 mm | 42.7 % | east exit in the predictor of step 10 | 16 kg horizontal exit |
| E | PASS | 24.1 mm / 21.6 mm / 2.5 mm | 27.5 % | airborne | 16 kg airborne |

Each error is the maximum over all lanes, steps and stages. The share is the largest error relative to the budget
of its own stage and axis. No case has a failed boundary.

The machine-readable result is [`verdict.json`][verdict], with the signed residuals and the first difference per case.
The [fixture][handoff] also holds the scored evidence, the observed identity, the permit and the #53 manifest.
`python scripts/corpus/m1_registered_run.py verify` scores the committed evidence again.

The [registration](m1-trajectory-registration-292.md) owns the cases, tubes, budgets, ceilings, fates and
projection bounds. The runner adds no limit and changes none.

## Parts

| Part | File | Task |
| --- | --- | --- |
| Tool | [`m1_registered_run.py`][run] | stage, observe, admit, execute, compare, publish, verify |
| Permit | [`m1_execution_permit.py`][permit] | carries the result of the registration verifier to both programs |
| Original | [`m1_reference_11_2_original.sh`][original], stages `cases-build` and `cases` | the #320 runner with the options of each case |
| Observer | [`trace_m1_wind_decision.gdb.py`][trace] | the #320 tracer; `M1_EXIT_TRACE=1` adds the placed predictor and its stop flag |
| Decoder | [`decode_m1_reference_11_2.py`][decode] `--cases` | all trace rows and particle dumps, without a judgement |
| GPU | [`m1_registered_cases.rs`][cases] with the loop of [`m1_paired_production.rs`][loop] | `ForwardTimeLoopDriver`, one `GpuContext` for all cases of a process |
| Score | [`m1_registered_score.py`][score] | one common form of both traces, then the registered rules |

## Order of a run

Every command needs `FLEXPART_DATA_ROOT` and writes into one new directory below its `Target`.

```
python scripts/corpus/m1_registered_run.py stage --run <new directory> --build-status <build-status.json> --source <pristine v11.2>
python scripts/corpus/m1_registered_run.py observe --run <directory>
python scripts/corpus/m1_registered_run.py admit --run <directory>
python scripts/corpus/m1_registered_run.py execute --run <directory>
python scripts/corpus/m1_registered_run.py compare --run <directory>
python scripts/corpus/m1_registered_run.py publish --run <directory>
```

`stage` needs a clean commit. `observe` runs no time step: it builds the traced original, runs the field
probe of the original and prepares the GPU fields and drivers. `admit` calls
`m1_registration.verify(for_execution=True)` with the observed identity. Only its success writes the permit.

## Execution lock

Three places check the permit on their own: `execute` (which also runs the verifier again), the container
stage of the original before its first case, and the GPU harness before its first step. A permit names the
file hash of the registration, the accepted hash and the complete identity. The tool cannot set an acceptance.

## Observed identity

No value is copied from the registration. It selects only which node block of a case is hashed.

| Part | Measured from |
| --- | --- |
| Original build and revision | executable, receipt and `HEAD` inside the container; the artifacts are hashed again on the host |
| Thread settings | environment of the container process |
| Options, ancillary files | staged files, hashed inside the container |
| Analyses | files read by the original, by its field probe and by the GPU process; all three must agree |
| Prepared winds and heights | output of the original field probe; readback of the GPU buffers |
| GPU | adapter evidence of the context, inputs of the step uniform, words of the prepared release |

The uniform of the Petterssen stages has no readback. The harness derives its words from the same inputs as
the production code. As an independent check, the score compares the Y, latitude operand and X scale that the
device stored in every stage. `compare` assembles the identity again from the files of both trajectory processes.

## Scoring rules

- **Join:** case, epoch, step, stage and particle. A duplicate or a missing row gives `BLOCKED`. A program must
  have exactly the stages and wind queries that its own observed fate implies.
- **Initial state:** both programs against the exact registered release, with a budget of zero.
- **Positions:** every lane, step and stage per native axis against the budget; both programs against the tube.
  The scientific ceiling is a separate, worse outcome.
- **Fate:** exact step, stage and edge. A row after an exit is a mismatch or `BLOCKED`, never a filled value.
- **Mass:** exact stock after every step and at the end. The particle dump of the original gives its stock.
- **Projection:** each export against the internal state of the same program, apart from the position verdict.
- **Repeats:** two pristine originals, the observation build and two traces must agree in all native values, and
  both traces in all rows. Two fresh GPU processes must agree in all device words.
- **Provenance:** the #53 manifest is checked against the files before the score. A gap gives `BLOCKED`.

Two properties of the programs need care. FLEXPART 11.2 writes no particle dump at the start
(`timemanager_mod.f90`, `itime.ne.0`), so its first checkpoint is the internal state. After an exit it dumps
the stopped particle once more at its outside position. The score counts these rows and compares no position.
The GPU stores no position of a stopped predictor. Its edge follows from its own wind and stored X scale.

A GPU timeout (#456, #459) ends the process with `GPU_TIMEOUT`. Completed cases keep their raw data, the
interrupted and later cases are `BLOCKED`, and so is the verdict.

## Execution record

| Item | Value |
| --- | --- |
| Candidate | commit `e9991aa`, NVIDIA GeForce MX150, Vulkan, driver 582.42 |
| Original | FLEXPART 11.2 `d511c8cf8877a7fd1e57c48308706d0930687a62`, `resolute-eccodes-2.34.1`, eta=no, one thread |
| Identity | observed before the first step and again from the files of both GPU processes; no difference from the registered one |
| Programs | per case two pristine originals, one observation build and two traces; two GPU processes with all cases |
| Repeats | original: native values and trace rows identical; GPU: all device words identical |
| Attribution | #53 manifest `VERIFIED`, nothing missing |
| Raw data | `Target/issue-446/run-2` below `FLEXPART_DATA_ROOT` |

**An earlier run was not scored.** `run-1` (commit `442ff4b`) executed all programs, but `compare` stopped before the
score. The manifest named the reader envelopes by their data-root path, and the #53 verifier found three files of
that name in the run directory. Commit `e9991aa` names the run copy and hashes the consumed files again. It changes no
scoring rule. The deviations of `run-1` were not inspected before that fix. The lock rejects a run directory after a
runner change, so all programs ran again. Decoded original data and GPU device words of both runs are identical.
`run-1` is retained.

**Second evaluation.** A separate script joined the raw trace rows with the raw GPU lanes without the scorer. Its 2,368
positions have no gap and none lies outside a tube. The largest native errors and budget shares equal the verdict.
In case D all 16 particles stop in step 10, and neither program queries an endpoint wind in that step. This script
is a diagnostic and not part of the fixture.

## Other verification

| Check | Evidence level | Result |
| --- | --- | --- |
| `test_m1_registered_score.py`, `test_m1_registered_run.py` | synthetic controls; both readers on committed #320 and #424 observations; the committed verdict | pass |
| `test_m1_registered_*` in Rust, including the 8x4 exit control | synthetic, on a hardware adapter | pass |
| `M1-ERA5-DET-320` through the shared GPU loop | regression on a hardware adapter | device words equal the #424 observation |
| `M1-ERA5-DET-320` through the case stages of the original (`stage --qualification`, `qualify`) | regression of the original | trace equals the published #320 trace |
| `admit`, `execute` and `compare` before #463 was on the branch (`lock-check-2`) | lock | rejected: changed bound sources, then no permit |

## Scope

The verdict covers the five cases with their analyses, grid, 900 s steps and durations, on the observed adapter.
The registration lists what stays [excluded](../../fixtures/etex/m1-registration-292-v1/registration.json)
(`excluded_envelope`), for example ground contact, the other edges, turbulence, deposition and longer runs.

Three limits of the evidence:

- **GPU projection:** the harness projects the device readback with the `grid_to_geo` function of the crate. Its error
  of zero shows that this function agrees with the registered grid. It is no test of a product writer.
- **Edge of case D on the GPU:** it is derived, as described [above](#scoring-rules).
- **Finding of `M1-ERA5-DET-320` in the open findings:** the registration does not score that case, so the finding stays
  open. #465 owns it since the acceptance of M1; before, #292 did.

[verdict]: ../../fixtures/etex/m1-validation-446-v1/verdict.json
[handoff]: ../../fixtures/etex/m1-validation-446-v1/handoff.json
[run]: ../../scripts/corpus/m1_registered_run.py
[permit]: ../../scripts/corpus/m1_execution_permit.py
[original]: ../../scripts/corpus/m1_reference_11_2_original.sh
[trace]: ../../scripts/corpus/trace_m1_wind_decision.gdb.py
[decode]: ../../scripts/corpus/decode_m1_reference_11_2.py
[cases]: ../../src/gpu/meteorology/m1_registered_cases.rs
[loop]: ../../src/gpu/meteorology/m1_paired_production.rs
[score]: ../../scripts/corpus/m1_registered_score.py
