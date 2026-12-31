# Independent review of the M3 integration (#807)

Four independent reviewers read the branch `feat/m3-integration` before its merge into `main`. **They found no BLOCKER and no HIGH.**
The hardware regression after them found one HIGH, a test with an outdated expectation (C-1), which is corrected.
This is a review of an integration. It is **no scientific acceptance of M3**: no run with turbulence was compared with FLEXPART 11.2.

## Frozen candidate

| Item | Value |
| --- | --- |
| Reviewed revision | `86e00dc95dcad7ad5565dadc4cd9adf2a29ef5f9` |
| `main` in it | `bf0efff6de814cf1aab5d95f92571c65a34eb625` |
| Merge base before | `3c4e8e45d5f6ecbc8759c30fcefd20550fe3bc18` |
| Change against `main` | 292 files, 45,203 lines added, 1,710 removed |
| Change against the merge base | 342 files, 57,844 lines added, 1,841 removed |
| Pull requests | 27: 731-736, 738, 741, 742, 745, 747, 748, 750, 752, 753, 755, 756, 759, 761, 762, 803, 804, 808, 819-822 |
| Original | FLEXPART 11.2 `d511c8cf8877a7fd1e57c48308706d0930687a62` |

Every reviewer got the same [brief](m3-integration-review/BRIEF.md), only read, had written none of the packages and did not see the other
reports. The reports are stored unchanged, except for line ends. They were written by AI agents (Claude Opus 5.6).
The brief names a local file `candidate.json`; the table above has its content.

| Report | Subject | Findings |
| --- | --- | --- |
| [A1](m3-integration-review/A1.md) | scientific correctness | 1 MEDIUM, 3 LOW |
| [A2](m3-integration-review/A2.md) | GPU architecture and execution | 5 LOW |
| [B1](m3-integration-review/B1.md) | validation and evidence | 5 LOW |
| [B2](m3-integration-review/B2.md) | architecture and redundancy | 2 MEDIUM, 7 LOW |
| [PR 822](m3-integration-review/P1-822.md) | #625 D, before the freeze | 1 LOW |
| [PR 821](m3-integration-review/P1-821.md) | #520 observer, before the freeze | 3 MEDIUM, 2 LOW, resolved in the pull request |

## Finding of the coordinator

**C-1, HIGH, corrected.** `test_bench_canonical_driver_rejects_legacy_paths_and_unprovenanced_w` in
[`bench-canonical.rs`](../../src/bin/bench-canonical.rs) passed on `main` and failed on the candidate, on the MX150.

- **Cause:** since #743 (PR 755) a canonical driver with the stage-local X scale refuses a legacy diagnostic step before every other check. The
  step was and is refused, nothing moves and no other path takes over. Only the type of the error changed: `ReleaseInjection` instead of
  `DeterministicAdvection`. The test still expected the old type.
- **Why nobody saw it:** no CI job runs the tests of this program, and the earlier regressions of this branch ran only those of `standard-run`.
  The reviewers ran no tests.
- **Severity:** no production defect. HIGH because a required local check failed.
- **Correction:** the test expects the new refusal with its reason, the fixed X scale. #724 owns the question which local tests move into a regular gate.

## Decisions

The coordinator checked each finding in the code. The 23 findings of A1 to B2 have 18 subjects. None was rejected. Where two reports
rate one subject differently, the higher severity counts.

| Findings | Severity | Subject | Decision |
| --- | --- | --- | --- |
| A1-1 | MEDIUM | `standard-run` moves a particle above the mixing height into the layer, and its receipt did not say so | **Corrected**: receipt, guide and #650 report. The behaviour stays with #642, #643 |
| A1-2, B2-2 | MEDIUM | The list of missing physics did not name #739, the height of the first profile and the corrector | **Corrected** in receipt and guide. The note in the shader header stays with #739, because it changes the hash of the shader |
| A2-3, B2-1 | MEDIUM | Canonical steps compute PBL grids at the step time that only tests read | Results are correct. Owner is now #683; the documents say so |
| A1-3 | LOW | Two texts said that the decoder rejects negative humidity | Report corrected. The comment in `shared_height_density.wgsl` stays with #625 (hash) |
| A1-4, B2-4 | LOW | Flow documents described the PBL route before M3 | **Corrected** |
| A2-1 | LOW | Memory table from before the density pair | **Corrected** with measured values |
| A2-2 | LOW | A part of `TurbulenceSampling::new` has no error scope: a device error ends the process without `failure.json` | Deferred to #113. It fails closed, and the plan admits the memory before |
| A2-4 | LOW | GPU contract did not name the permit of the samples | **Corrected** |
| A2-5 | LOW | Finite test by comparison in `tropopause_height.wgsl` | Deferred to #651, before a consumer reads the height |
| B1-01, B1-03, B2-3 | LOW | Status report older than the candidate, list of tests outside CI incomplete | **Corrected** |
| B1-02 | LOW | Two documents disagreed about the hardware runs of #746 | **Corrected** after the registered procedure ran |
| B1-04 | LOW | The red #739 job was not explained beside the gates | **Corrected** in [ci-gates](https://github.com/Grodahn/flexpart-gpu/blob/7140d99ef6bd6d99eaade57ee6a6ffb5042a46e0/docs/ci-gates.md#research-control-not-a-gate) |
| B1-05 | LOW | Three logs of CI steps are not in the checked artifact list | Deferred to #724. The steps ran and passed |
| B2-5 | LOW | New owners were missing in the navigation | **Corrected** |
| B2-6 | LOW | The #520 observer had no removal condition | **Corrected** in the [#520 report](corpus-runner-520.md) |
| B2-7 | LOW | One driver limit is defined twice | Deferred to #132 |
| B2-8 | LOW | Two functions with one name have different neutral rules | Deferred to #132 |
| B2-9 | LOW | An unused test accessor and an unused error variant | Deferred to #132 |
| R822-1 | LOW | The #625 D test writes its own evidence format without the hash of `hanna_params.wgsl` | Deferred to #625 |

The corrections change documents, the list of missing physics in the receipt of `standard-run`, one test of it, and the test of C-1. No kernel, no
calculation, no tolerance and no fixture changed.

## Review of the corrections

A fifth reviewer, who wrote none of them, read the corrections at `2d540387` ([report](m3-integration-review/RR.md)): no BLOCKER, no HIGH,
one MEDIUM and nine LOW, all in texts and in the precision of one test. All ten are corrected. The MEDIUM was a wrong cause for the red
#739 job in `ci-gates.md`.

## Not covered by the reviews

- The reviewers built and ran nothing. The results of tests and hardware are in the [status report](m3-integration-status.md).
- Read in samples only: large test files, most fixtures, and the Fortran drivers beyond their calls and structure.
- One hardware adapter, the NVIDIA MX150.
