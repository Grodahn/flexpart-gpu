# Paired execution of the registered M1 cases (#446)

**Status: BLOCKED. The runner is ready, and no registered case has been executed.** Five bound sources
changed on `main` with #460. The maintainer accepted the renewed registration `1e5ed607…`
([comment](https://github.com/Grodahn/flexpart-gpu/pull/463#issuecomment-8012192477)), but #463 is not on `main` yet.
A run needs a checkout that contains both. This page describes the runner. It contains no scientific result.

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

## Verification so far

| Check | Evidence level | Result |
| --- | --- | --- |
| `test_m1_registered_score.py`, `test_m1_registered_run.py` | synthetic controls; both readers on committed #320 and #424 observations | pass |
| `test_m1_registered_*` in Rust, including the 8x4 exit control | synthetic, on a hardware adapter | pass |
| `M1-ERA5-DET-320` through the shared GPU loop | regression on a hardware adapter | device words equal the #424 observation |
| `M1-ERA5-DET-320` through the case stages of the original (`stage --qualification`, `qualify`) | regression of the original | trace equals the published #320 trace |
| `stage`, `observe` for the cases A to E, commit `473a9e1` | observed identity on MX150/Vulkan and in the original container; no time step | no difference from the registered identity |
| `admit`, `execute` and `compare` on the same directory | lock | rejected: changed bound sources, then no permit |

The last two rows are in `Target/issue-446/lock-check-2`, the regression of the original in
`Target/issue-446/qualification-3`, both below `FLEXPART_DATA_ROOT`. The renewed registration has the same cases and the
same execution identity.

These checks do not score a registered case. The exit row of the original has only synthetic controls until
case D runs.

## Scope of a later verdict

A `PASS` would cover the five cases with their analyses, grid, step length and durations, on the observed
adapter. The registration lists what stays [excluded](../../fixtures/etex/m1-registration-292-v1/registration.json)
(`excluded_envelope`), for example ground contact, the other edges, turbulence, deposition and longer runs. #263 keeps
the acceptance of M1.

[run]: ../../scripts/corpus/m1_registered_run.py
[permit]: ../../scripts/corpus/m1_execution_permit.py
[original]: ../../scripts/corpus/m1_reference_11_2_original.sh
[trace]: ../../scripts/corpus/trace_m1_wind_decision.gdb.py
[decode]: ../../scripts/corpus/decode_m1_reference_11_2.py
[cases]: ../../src/gpu/meteorology/m1_registered_cases.rs
[loop]: ../../src/gpu/meteorology/m1_paired_production.rs
[score]: ../../scripts/corpus/m1_registered_score.py
