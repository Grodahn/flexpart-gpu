**Review of `2d5403879e87b8bad462d139f8ab9e8554ba86d9` against `86e00dc9`** (HEAD confirmed, tree clean before and after)

## Verdict

**I found no BLOCKER and no HIGH. The commit can go into `feat/m3-integration`.** Before the merge into `main`:

1. **Correct RR-1.** `ci-gates.md` gives a wrong cause for the red #739 job. This is a text change.
2. **Record a passing run of the corrected C-1 test on the final revision.** I found no such run. The only logs are the failure at `86e00dc9` (`pre-local/1.log`, `3.log`) and the pass on `main` (`bench-main`, 6 of 6). By reading, the test should pass.

RR-2 to RR-10 are LOW. RR-2, RR-4 and RR-5 are one-line text corrections that fit in the same edit.

No kernel, calculation, tolerance, fixture, `binding.json` or `registration.json` changed. No changed statement claims parity or scientific acceptance of M3.

## Findings

**RR-1, MEDIUM: `ci-gates.md` names the wrong cause of the red #739 job**
- **Where:** `docs/ci-gates.md`, new section "Research control, not a gate".
- **Defect:** the text says the job "fails by design until #739 is decided, because the candidate does not limit the numbers to 3 standard deviations". That is not why it fails.
- **Evidence:**
  - The workflow calls the judge with `--expect-unbounded-baseline`. This mode returns 0 for an unlimited candidate if there is no additional failure (`normal_distribution_739.py`, end of `main`).
  - The log of run 52838020843 says "Expected unbounded baseline signature observed", then "additional forced-control failures at zero-based indices [7]", then exit 1.
  - So the job is red because of the inaccurate WGSL logarithm near one. `normal-distribution-739.md` and B1 both say this correctly.
  - If a limit were adopted, this step would still fail, because the baseline signature would be missing.
- **Consequence:** the same section asks people to compare a new failure with the recorded one and treats a new kind as a finding. With the wrong cause, they compare against the wrong signature.
- **Smallest correction:** "The job accepts the missing limit as the expected baseline. It fails because of one additional forced control (index 7, logarithm near one)."

**RR-2, LOW: two facts in "Finding of the coordinator" are wrong**
- **Where:** `docs/research/m3-integration-review.md`, C-1, "Cause" and "Why nobody saw it".
- **Wrong PR:** PR 750 is "Evidence only" and has no driver change. The refusal came with commit `5b304a53` in **PR 755** (`git diff 564333eb 1176ee50 -- src/simulation/timeloop/forward.rs`).
- **Too broad:** "no CI job runs the tests of the programs" is not true. `era5-etex-decoder.yml:43-75` runs tests of `m1-scale-run` and all tests of `standard-run`. True is: no CI job runs the tests of `bench-canonical`.
- **Related text:** the row for `c8574bf3` in `m3-integration-status.md` still says "the program tests pass". C-1 says the earlier regressions left program tests out. That revision contains the new refusal, so "program tests" can only mean `standard-run`. Name it there.

**RR-3, LOW: "The test expects exactly the new refusal" is slightly too strong**
- **Where:** `src/bin/bench-canonical.rs:1402-1410`.
- **Defect:** the pattern is `InjectionEvidence(_)`. Several other release errors use this variant.
- **No gate is weakened:**
  - In this call only the check at `timestep.rs:85` can return it.
  - `turbulent_x_scaling_tests.rs:836-842` checks the message "the fixed X scale".
  - `deterministic_forward_tests.rs:275-280` still covers the old `DeterministicAdvection` refusal for the fixed scale.
- **Smallest correction:** match the text "fixed X scale", or write "expects the type of the new refusal".

**RR-4, LOW: "In 11.2 it stays above" is too absolute**
- **Where:** `docs/standard-runs.md`, second row of the table.
- **Evidence:** above h and below the tropopause, 11.2 sets `wp = 0` but still applies the mean `w` (`advance_mod.f90`, `adv_above_pbl`, `update_z(ipart,(w+wp)*dt)`). Mean descent or a growing h can bring the particle into the layer. The fixture row `above-start` stays above because its wind is zero.
- **Smallest correction:** "In 11.2 the turbulence does not move it into the layer."

**RR-5, LOW: B2-4 is marked "Corrected", but one named place is unchanged**
- **Where:** `docs/science/simulation-flow.md`, overview diagram, boxes 3 and 4 (lines 42-49).
- **Defect:** the diagram still shows only host surface fields and `pbl_diagnostics.wgsl`, without canonical derivation, samplers or gate. B2-4 listed line 44 explicitly.
- **Smallest correction:** relabel both boxes, or mark them "host surface fields only" and add the sampling box.

**RR-6, LOW: the new owner of the unread PBL grids does not know about it**
- **Where:** decision for A2-3/B2-1, `pbl-turbulence-meteorology-migration.md` ("#683 owns their removal"), `canonical-timeloop-meteorology.md`.
- **Evidence:** the body of #683 covers only one derivation per analysis. Its one comment (06:29Z, before the review) says "Check what is left before any work". B2-1 already noted that #683 does not name this work and asked to extend it.
- **Second case:** the status report says "#807 has the current state". The #807 body still lists the #746 correction as open and names only two tests outside CI.
- **Smallest correction:** add the scope to #683 and refresh #807 as part of the merge.

**RR-7, LOW: three inexact entries in the regression table**
- **Where:** `docs/research/m3-integration-status.md`.
- **"73 of 73 in 12 programs":** 11 programs ran tests. `shared_height_era5_gpu` had 0 passed and 1 ignored (`pre-func/7.log`).
- **"13 further tests are ignored without their archived inputs":** each of the two runs ignored 13, but not the same 13. The union is 20. Three of them ran separately (two timeouts, #739). **17 were not run**, and some of these are timing or helper tests, not missing archives.
- **"Two tests that need a software adapter, on WARP":** `late-warp.log` shows both passing on the Basic Render Driver (Dx12), but it has no receipt with revision or clean tree. The table also does not say that both failed in the MX150 run (`pre-func/9.log`, exit 101), because they request a software adapter. That is an adapter error, not a numerical one, and it should be stated.

**RR-8, LOW: step 3 of #746 did not follow the registered procedure exactly**
- **Where:** `docs/research/turbulence-substep-500.md`, result table, row 3.
- **Defect:** the procedure says "Head only", which is `10cc1414`. The step ran at `86e00dc9`. The table names that revision, but its reason, "equal formulas; one unused word got a name", holds only for `hanna_profiles.wgsl`. `langevin_fused.wgsl`, `langevin.wgsl` and `hanna_params.wgsl` also gained the density quotient, and step 3 tests these kernels.
- **What stands:** steps 1, 2 and 4 are sound. I repeated the comparison: 7 of 7 reports are equal except `shader_sha256`.
- **Smallest correction:** say that step 3 ran on the later integrated kernels with #625 D.

**RR-9, LOW: stale text beside corrected text**
- `release-initialization-650.md`, handoff table: P6a "on an unmerged branch", P6b and P7 "open", #667 "in work, not merged". All are integrated according to the status report. The table is dated 2026-12-29, but this commit edited the row below them.
- `normal-distribution-739.md:7`: "device measurements are pending", although the commit adds the MX150 measurement.

**RR-10, LOW: the advice on `core.autocrlf` moves the failure to another test**
- **Where:** `m3-integration-status.md`, "Known limits".
- **Evidence:** I ran both scripts in this checkout, which has CRLF files.

| Setting | `test_decoder_checks.py` | `test_check_original_fixtures.py` |
| --- | --- | --- |
| `true` | 1 failure | OK |
| `false`, set only for the command | OK | 1 failure, 3 errors ("stale original") |

- The coordinator's `f1-off.log` shows the same second failure. It comes from the setting, not from this commit. Here the setting is in the repository's `.git/config`, not in the global one.
- **Smallest correction:** say that the working tree must be checked out with `false`, not only the command run with it.

## What I checked

**1. C-1: correct in substance**
- `forward.rs:541-544` clears the legacy schedule for the stage-local scale, and `timestep.rs:85-92` refuses before the mode check. Nothing is submitted, and the test still asserts that the clock does not move.
- On `main` the same call reached the `DeterministicAdvection` refusal.
- HIGH as "failed required check, no production defect" is fair.

**2. List of missing physics: all nine entries hold**
- I compared them with the Fortran and the shaders:
  - `gasdev1` clips at ±3; the candidate's Box-Muller does not.
  - The original profile uses the start height; the candidate reads `pos_z` after the transport.
  - The original corrector has three conditions; the candidate's always runs.
  - `turb_u` and `turb_v` in the predictor come from the previous step.
- "missing" and "differs" are used sensibly. Only the wording in RR-4 is off.
- The mesoscale part is off by default in 11.2 (`com_mod.f90:161`). That entry existed before.
- Nothing outside `standard-run` and its tests reads `missing_physics`.

**3. Documents**
- Correct: the new `GPU_CONTRACT.md` row and "Not counted" sentence, `GPU_PIPELINE.md`, `architecture.md`, `lagrangian-particle-dispersion.md`, `canonical-timeloop-meteorology.md`, `air-density-gradient-625.md`, the inventory rows, `repo-map.md`, and the removal condition in `corpus-runner-520.md`.
- All new numbers in `cohort-planning.md` match `pre-func/6.log`.
- Relative links resolve, and the navigation check passes.

**4. Evidence**
- Counts in the table match the logs, except for RR-7.
- M2: all four workloads are equal. The differing receipt keys are only times, host memory and the program hash.
- The `standard-run` digests are the documented ones. The transport matrix has 48 cases in each of three configurations.
- The six linked CI runs are on `86e00dc9`: five succeeded, #739 failed.
- #739 on the MX150: hash, range, 12 of 66, logarithm and radius all match. The stable-log result had no log, so I repeated the judge on a scratch copy: 1,560 changed components, largest change 2.22e-5, control passes.
- No failure is called a pass. The #739 failure is clearly separated from a production gate; only its cause is wrong (RR-1).

**5. Decisions**
- 23 findings, 18 subjects, 27 pull requests and the diff sizes are right. The stored reports equal the originals.
- Severities match the reports and none is softened. No finding is missing. The deferrals are reasonable, except for RR-6.

## Not checked

- I ran no build, no Cargo test and no GPU job. Whether the changed Rust compiles and passes rests on reading.
- I ran four repository scripts read-only: navigation, CI coverage and the two in RR-10. I also ran the #739 judge on a copy.
- I did not recheck the untouched parts of the documents, the older regression column for `67755dab`, or the receipts of earlier package runs (#625 D, #520) beyond their revisions.
- I did not evaluate the later work in `m3-merge`, which is still running.

