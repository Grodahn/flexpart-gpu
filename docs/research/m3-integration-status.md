# M3 integration status, 2026-12-30

State of the branch `feat/m3-integration` at the end of the first M3 workflow. Planning, open packages and acceptance gates:
[M3 tracker #807](https://github.com/Grodahn/flexpart-gpu/issues/807). This file holds only what was integrated and measured.

**The branch is not scientifically qualified.** Its parts have evidence at the level that the table names. No run with
turbulence was compared with FLEXPART 11.2.

- Start: `3c4e8e45d5f6ecbc8759c30fcefd20550fe3bc18` (`main`)
- Head of the regression: `67755dabc83bbe23c6c312f75deffeb15e9abb8e`
- Nothing is merged into `main`. All issues stay open.

## Integrated packages

| Issue | PR | Result | Level |
| --- | --- | --- | --- |
| #647 | #731 | Density and gradient sampler: 344 original rows inside the rule on the MX150 | isolated kernel |
| #673 | #732 | Evidence for each field in the #52 gate, fails closed | validation tool |
| #648 | #733 | Exponents 0.33333 and 0.66666 of `hanna` and `hanna_short` | isolated kernel |
| #113 P5 | #734 | [Zero-stress fill](zero-surface-stress-649.md) in the scan order of 11.2 | device, production producer |
| #151 | #735 | [Resolved inputs of the original](pbl-input-equivalence-151.md) for the three R2 cases. Verdict stays `INPUT_EQUIVALENCE_NOT_DEMONSTRATED` | original evidence |
| #651 | #736, #748 | [Tropopause height](tropopause-height-651.md) of each analysis. Nothing reads it yet | device, production producer |
| #650 | #738 | [Start velocities](release-initialization-650.md): original evidence, rule, design | original evidence |
| #113 P6 | #741, #753 | Boundary-layer values at the start position of each particle | production composition |
| #667 | #742, #745 | u\*, 1/L, mixing height, w\* as `calcpar`; 275 columns of 11 real analyses inside the rule | device, production producer |
| #744 | #747 | Start velocities equal by distribution, as a rule of the gate | validation tool |
| #743 | #750, #755 | [Local latitude for the X displacement](turbulent-x-scaling-743.md), selected by the run | production composition |
| #746 | #752 | Floor of u\* only in neutral columns | original evidence |
| #113 P7 | #756, #804 | Memory plan and [first run with turbulence on native weather](../standard-runs.md) | production composition |
| #625 D | #759 | [Density term of the drift](density-drift-625.md) | original evidence, design. Implemented after this record, see the document |
| #757 | #761 | [Horizontal turbulence along and across the wind](turbulence-wind-frame-757.md) | original evidence, design |
| #760 | #762 | Density pair compared within a rounding bound | validation tool |
| #668 | #803 | Regime as in 11.2, invalid values end the step | isolated kernel, production composition |

## Hardware runs

NVIDIA GeForce MX150, Vulkan, driver 582.42, clean trees, one worker with `gpu-measurement.lock`.

| Package | Revision | Result |
| --- | --- | --- |
| #647 | `3c4e8e45` | 14 of 14 tests |
| #113 P5 | `0d24b75f` | 5 of 5 steps |
| #651 | `9e372f6d`, `5b1815ae` | 4 of 4, 10 of 10 steps |
| #113 P6 | `834bb771`, `193db8f0` | 6 of 6, 16 of 16 steps |
| #667 | `90976cde`, `c838e790` | 11 of 11 steps; 275 real columns |
| #743 | `71d2b9ef` | 5 of 5 steps |
| #113 P7 | `08a14723`, `865c898c` | 17 of 17 tests; 8 of 8 steps with the registered stage B run |
| #668 | `aa52870b` | 20 of 20 steps |
| Branch as a whole | `c8574bf3` | 6 test steps and the program tests pass; 4 M2 workloads equal the start revision |

The runs of #648 are in its [issue](https://github.com/Grodahn/flexpart-gpu/issues/648). Two early runs do not count: one started no test, and
one had five wrong test expectations, which were corrected before the repeat.

## Regression of the branch

MX150, Vulkan, driver 582.42. The revision `c8574bf3` has the same files as the head above.

| Check | Result |
| --- | --- |
| Complete library (`cargo test --lib`) | 845 of 845 |
| Regime, boundaries, substeps, time step, release state: `turbulence_*` | 9 of 9 |
| Density, gradient and tropopause against the originals | 17 of 17 |
| Forward and backward driver, canonical weather, mass ledger | 29 of 29 |
| Weather stream, cohort plan, bracket memory | 32 of 32 |
| Shared heights, U, V, W, time, settling, surface fluxes | all of 11 programs |
| Program `standard-run` on a small native dataset | 5 of 5 |

CI ran on `67755dab` itself and passed in all five workflows: [technical gate](https://github.com/Grodahn/flexpart-gpu/actions/runs/52694818115),
[software WGSL](https://github.com/Grodahn/flexpart-gpu/actions/runs/52694814730), [native decoder](https://github.com/Grodahn/flexpart-gpu/actions/runs/52694811150),
[navigation](https://github.com/Grodahn/flexpart-gpu/actions/runs/52694807588) and [extended validation](https://github.com/Grodahn/flexpart-gpu/actions/runs/52694821329) with the profile
`synthetic-validate`. A merge into this branch starts no CI, so start these workflows by hand after later merges.

## Effect on the deterministic mode, M1 and M2

The start revision and the branch ran the same frozen M2 workloads of stage B, each with 1,000,000 particles over 24 h:
`deterministic-stage-b-spread-v1`, `-spread-batches-v1`, `-spread-device-budget-v1` and `-point-v1`.

- **Equal in all four:** `particles.bin`, `ledger.json`, and in the receipt the plan, cohorts, batches, device memory and particle steps.
- **Different:** only times, the memory of the host process and the hash of the program.
- `deterministic-stage-b-spread-m2-combined-phase-aware-v1` cannot run on either revision: the start
  revision already refuses its key `weather_lookahead`.
- The Europe workloads were not run. #614 was not started.
- Programs, workloads and receipts of M2 (`src/bin/m1-scale-run*`, `fixtures/scale/deterministic-*`, `europe-*`) have no change
  against the start revision.
- Four files bound by M1 changed: `scripts/corpus/input_equivalence.py`, `src/simulation/timeloop/meteorology.rs`,
  `src/simulation/timeloop/forward/operators.rs` and `src/gpu/meteorology/resident.rs`. Their reviewed states are in the
  [registration report](m1-trajectory-registration-292.md). The registration and `binding.json` are unchanged.

## Known limits

- WARP and Lavapipe confirm the kernels on software adapters. All hardware evidence is from one adapter.
- On WARP the removal of the lower limit of w\* (#668) changes two corpus cases by at most 0.0006 m in height. On the MX150 all bits stay equal.
- `turbulence_substep_500` and `turbulence_boundaries_62` run in no CI job. They passed in the regression above.
- `scripts/windows/test_decoder_checks.py` fails on the local machine, also on the start revision. Its CI job passes.
- The backward driver still needs the legacy weather bracket, and a run in several cohorts refuses turbulence.
