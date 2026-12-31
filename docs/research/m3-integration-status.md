# M3 integration status, 2026-12-30

State of the M3 packages at the merge of the branch `feat/m3-integration` into `main`. Planning, open packages and acceptance gates:
[M3 tracker #807](https://github.com/Grodahn/flexpart-gpu/issues/807). This file holds only what was integrated and measured. It is a
dated record; #807 has the current state.

**M3 is not scientifically accepted.** Its parts have evidence at the level that the table names. No run with
turbulence was compared with FLEXPART 11.2. The merge brings a development state to `main`.

- Start: `3c4e8e45d5f6ecbc8759c30fcefd20550fe3bc18` (`main`)
- Reviewed candidate: `86e00dc95dcad7ad5565dadc4cd9adf2a29ef5f9`, with `main` at `bf0efff6` ([independent review](m3-integration-review.md))
- After it, only documents and the list of missing physics in the receipt of `standard-run` changed, and the test of C-1. The merge pull request names the
  final revision and the runs on it.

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
| #746 | #752, #819 | [Floor of u\*](turbulence-substep-500.md#hardware-qualification-746) only in neutral columns | isolated kernel |
| #113 P7 | #756, #804 | Memory plan and [first run with turbulence on native weather](../standard-runs.md) | production composition |
| #625 D | #759, #822 | [Density term of the drift](density-drift-625.md) from the values at each particle | isolated kernel, production composition |
| #757 | #761 | [Horizontal turbulence along and across the wind](turbulence-wind-frame-757.md) | original evidence, design |
| #760 | #762 | Density pair compared within a rounding bound | validation tool |
| #668 | #803 | Regime as in 11.2, invalid values end the step | isolated kernel, production composition |
| #739 | #820 | [Normal numbers](normal-distribution-739.md): registered rule and measurement. The candidate does not limit them to 3 standard deviations | research, no production change |
| #520 | #821 | [Observer](corpus-runner-520.md) of the resolved PBL inputs; the export is refused until its inputs are qualified | production composition, no corpus result |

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
| #746 | `716c7ed3`, `10cc1414` | registered procedure: 7 of 7 reports equal except the shader hash |
| #625 D | `2d507dd1`, `38c5d3da` | see its [report](density-drift-625.md) |
| #520 | `f53f2772` | 4 of 4 tests, equal particles with and without the observer |
| Branch as a whole, first time | `c8574bf3` | 6 test steps and the tests of `standard-run` pass; 4 M2 workloads equal the start revision |

The runs of #648 are in its [issue](https://github.com/Grodahn/flexpart-gpu/issues/648). Two early runs do not count: one started no test, and
one had five wrong test expectations, which were corrected before the repeat.

## Regression of the branch

MX150, Vulkan, driver 582.42. The first run used `c8574bf3`, which has the files of `67755dab`. The second one used the reviewed candidate,
which has #746, #625 D, #520 and the present `main`.

| Check | `67755dab` | `86e00dc9` |
| --- | --- | --- |
| Complete library (`cargo test --lib`) | 845 of 845 | 855 of 855 |
| Regime, boundaries, substeps, time step, release state, floor of u\*: `turbulence_*` | 9 of 9 | 11 of 11 |
| Density, gradient and tropopause against the originals | 17 of 17 | 17 of 17 |
| Forward and backward driver, canonical weather, mass ledger | 29 of 29 | 29 of 29 |
| Forward driver with separated kernels (`FLEXPART_GPU_VALIDATION=1`) | - | 12 of 12 |
| Weather stream, cohort plan, bracket memory | 32 of 32 | 32 of 32 |
| Shared heights, U, V, W, time, settling, surface fluxes | all of 11 programs | 73 of 73 in 11 programs |
| Program `standard-run` on a small native dataset | 5 of 5 | 5 of 5 |
| `standard-run` on [stage B](../standard-runs.md), 10,000 particles over 6 h, twice | - | equal bytes, the documented digests |
| Transport matrix in its [exhaustive scope](../ci-gates.md), three configurations | - | 48 of 48 cases in each |
| Real columns of #667 on stage B | 275 of 275 | pass |
| Time limits of device waits | - | 2 of 2 |
| All programs and tests that CI does not run | - | 322 of 323; see below |
| The same with ecCodes: programs and decoders | - | 137 of 138; see below |
| Two tests that always request a software adapter, on WARP (D3D12) | - | 2 of 2. With the Vulkan setting of the other rows they stop: no such adapter |

The one failure is the same test in both rows, with an outdated expectation. It is [finding C-1](m3-integration-review.md#finding-of-the-coordinator)
and corrected after `86e00dc9`. 17 further tests of these programs are marked as ignored and did not run: they need archived inputs or
measure times. They are no pass.

CI passed on both revisions in the technical gate, software WGSL, native decoder, navigation and extended validation with the profile
`synthetic-validate`. On `86e00dc9`:
[gate](https://github.com/Grodahn/flexpart-gpu/actions/runs/52838004494),
[software WGSL](https://github.com/Grodahn/flexpart-gpu/actions/runs/52838009010),
[decoder](https://github.com/Grodahn/flexpart-gpu/actions/runs/52838013002),
[navigation](https://github.com/Grodahn/flexpart-gpu/actions/runs/52838016909),
[extended](https://github.com/Grodahn/flexpart-gpu/actions/runs/52838024761).
The [research control of #739](https://github.com/Grodahn/flexpart-gpu/actions/runs/52838020843)
[fails as recorded](https://github.com/Grodahn/flexpart-gpu/blob/7140d99ef6bd6d99eaade57ee6a6ffb5042a46e0/docs/ci-gates.md#research-control-not-a-gate); this is no pass.

## Effect on the deterministic mode, M1 and M2

Twice, `main` and the branch ran the same frozen M2 workloads of stage B, each with 1,000,000 particles over 24 h:
`deterministic-stage-b-spread-v1`, `-spread-batches-v1`, `-spread-device-budget-v1` and `-point-v1`. First `3c4e8e45` against `c8574bf3`, then `bf0efff6` against `86e00dc9`, with the same result:

- **Equal in all four:** `particles.bin`, `ledger.json`, and in the receipt the plan, cohorts, batches, device memory and particle steps.
- **Different:** only times, the memory of the host process and the hash of the program.
- `deterministic-stage-b-spread-m2-combined-phase-aware-v1` cannot run on either revision: the start
  revision already refuses its key `weather_lookahead`.
- The Europe workloads were not run for M3. The accepted runs of #614 belong to their own revisions. The failed performance gate of
  #810 stays as it is.
- Programs, workloads and receipts of M2 (`src/bin/m1-scale-run*`, `fixtures/scale/deterministic-*`, `europe-*`) have no change
  against the start revision.
- Four files bound by M1 changed: `scripts/corpus/input_equivalence.py`, `src/simulation/timeloop/meteorology.rs`,
  `src/simulation/timeloop/forward/operators.rs` and `src/gpu/meteorology/resident.rs`. Their reviewed states are in the
  [registration report](m1-trajectory-registration-292.md). The registration and `binding.json` are unchanged.

## Known limits

- WARP and Lavapipe confirm the kernels on software adapters. All hardware evidence is from one adapter.
- On WARP the removal of the lower limit of w\* (#668) changes two corpus cases by at most 0.0006 m in height. On the MX150 all bits stay equal.
- `turbulence_substep_500`, `turbulence_boundaries_62`, `turbulence_regime_668`, `turbulence_timestep_630` and
  `turbulence_release_state_635` run in no CI job. They passed in the regression above. `python scripts/check_ci_test_coverage.py --local-commands`
  lists all such tests.
- `scripts/windows/test_decoder_checks.py` fails with the Git setting `core.autocrlf=true`, also on `main`. It passes with `false`, but in a
  working tree with CRLF files that setting makes `scripts/test_check_original_fixtures.py` fail. CI runs both without this conflict.
- A particle above the mixing height is moved into the boundary layer (#642, #643). The normal numbers of this
  revision have no limit; the [limit of #739](normal-distribution-739.md) came later.
- The backward driver still needs the legacy weather bracket, and a run in several cohorts refuses turbulence.
