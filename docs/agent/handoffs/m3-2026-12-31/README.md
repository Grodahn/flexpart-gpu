# M3 workflow: handoff of 2026-12-31

Status for continuing the M3 workflow (tracker [#807](https://github.com/Grodahn/flexpart-gpu/issues/807)) on another machine.
The maintainer ended the workflow on the first machine: no new packages, both running packages finished and pushed, their
reviews left for the next machine. **Overall result: PARTIAL. M3 is not scientifically accepted.**

This folder lives on the branch `docs/m3-handoff-2026-12-31` only. It is a working note, not evidence, and is not meant for `main`.

## 1. State of the repository

`main` is `3adeaf99` (#836). The workflow started at `7dfb4638`.

**Finished and merged on 2026-12-31**, each after an independent review and green CI:

| Package | PR | Merge | Issue |
| --- | --- | --- | --- |
| Tropopause height, finite test by exponent bits | #827 | `da299d3c` | #651 closed |
| Rounding rule of the density pair, also at the release height | #829 | `94955812` | #760 closed |
| Regional native weather of the R2 cases | #831 | `285971a5` | part of #520, #151 |
| Further sample heights of the original | #833 | `fd197cb8` | part of #151 |
| Horizontal turbulence along and across the wind, one pass in each step | #830 | `936e9702` | #757 closed |
| Rounding rules for surface values and wind of the R2 cases | #834 | `f914337d` | part of #151 |

**Pushed, not merged:**

| Package | PR | Head | CI | Review |
| --- | --- | --- | --- | --- |
| Exit from the boundary layer with the mean wind (#642) | [#835](https://github.com/Grodahn/flexpart-gpu/pull/835) | `a42fdf60` | 8 of 8 green | **outstanding**, point 1 of 6 done |
| Export of the inputs that the candidate used (#520, #151) | [#841](https://github.com/Grodahn/flexpart-gpu/pull/841) | `dd53f6ac` | running when this was written | **outstanding**, not started |

Both branches merge without conflict with `main` and with each other (checked with `git merge-tree`; the combination is not built and not run).
The texts of both PRs stand alone. PR #837 and the issues #838 to #840 belong to the CI work of #724, not to this workflow.

## 2. First steps on the next machine

1. **Finish the review of PR #835.** Notes so far: [reviews/642.md](reviews/642.md). Use a reviewer that did not implement it.
   - Done: the registered comparison `order` failed because the rows A of #62 were made with 1 substep, not 4. An own calculation
     confirms both values, so the kernel is right and the registered input was wrong. The failure stays on record, and no criterion of #642 rests on it.
   - **Open and decisive:** `cargo test --bins --examples` crashed on WARP in `bench-canonical` (`0xc0000005`): 2 of 5 runs with parallel
     tests, 0 of 5 with one thread. Whether `main` does the same is **not known**. Run base and head equally often. No CI job runs these tests.
   - Open: physics above the layer and every reader of the negative mixing height that the gate writes as a mark; fused, separated, forward,
     backward, host winds; visible message about the missing turbulence above the layer; clippy, the complete library suite and the
     offline suites on the final code. None of the last three ran on the final head locally.
2. **Review PR #841.** Look first at `input_observer.rs` and `observation.rs` (is the extra pass really the one of the step; U and V are tied
   to the transport only in a library test, W is zero in these cases), then at `corpus-run/canonical.rs` (the program compares only six
   compiled files with the checkout). The new CI step runs on Lavapipe for the first time, so check that it was really executed.
3. **Merge one after the other, without squash or rebase.** The registration commits (`2e82181a`, `b26284b1`) have to stay before their code.
4. After both merges repeat the three exports and compare `particle_words_sha256` with the stored ones. #642 changes the turbulence shaders,
   and by reading alone the exported values cannot change.
5. Record the results on #642, #520, #151 and #807. Close none of these issues: each keeps open parts.

## 3. What is open for M3

| Package | State | Waits for | Next work |
| --- | --- | --- | --- |
| #642 exit from the layer | REVIEW | review of #835 | time of the exit and remaining time stay with #630 |
| #643 transport above the layer, stratosphere | BLOCKED | #642 | sampling of the tropopause height (checklist in the last comment of #643), ground reflection above h |
| #650 start velocities, inside the layer | READY | nothing | production release path; distribution rule with 65,536 particles for each cell and level 0.001. Overlaps with the drivers |
| #650 start velocities above the layer | BLOCKED | #643 | |
| #113 P7 several cohorts, error scope of `TurbulenceSampling::new` | READY | nothing | overlaps with #650 in the drivers and in the cohort inventory |
| #113 backward driver on canonical weather | READY | nothing | still needs the legacy bracket |
| #520 candidate export | REVIEW | review of #841 | afterwards: canonical route as default, consumers, route check of the gate |
| #151 original samples above 468.12 m | READY after #841 | - | in the stable case a candidate particle is at 483.90 m, and the original has no sample there. Other realizations can need more heights |
| #151 `INPUT_EQUIVALENT` for all three R2 cases | BLOCKED | #841, #650, the samples above | no case is equivalent now. Stable: vertical check and representation open. Neutral and unstable: representation open |
| #630 comparison of the time steps | BLOCKED | #151, #650 | then a decision record for the maintainer |
| #625 E removal of the global density value | DECISION | #630, M1 successor binding | |
| #685, #117, rest of #520, #758 | LATER | #630, migration of consumers | |
| #682 profile version 2 | DECISION | accepted packages | inventory of the changes is not written yet |
| #7, #64, #8, #62, #63, #113 final ensembles | BLOCKED | all above | unchanged margins |

```text
#835 -> #643 -> #650 above the layer
#841 + samples above 468.12 m + #650 -> #151 -> #630 comparison -> maintainer decision
accepted packages -> #682 -> final ensembles -> aggregate verdict of #807
```

Two packages must never change the turbulence kernels or the same driver at the same time. After the two reviews a good pair is
#643 (kernels) beside the further samples of the original for #151 (corpus tools only).

**Small open points, none blocks a merge:** four LOW items a to d in [reviews/151-rule.md](reviews/151-rule.md); `shared_advection_evidence.py:119`
accepts a row of #197 with one missing fatal word (older); the header of `native_column.wgsl` names old lines of `richardson` (older); two
legacy tests in `turbulence_tests.rs` fail with compaction on the card, also with the kernels before #642 (CI does not run them so); a draft
for an issue about the logarithm in the mixing height is in [packages/151-rule.md](packages/151-rule.md), not created.

## 4. Decisions

**Taken by the maintainer:** surface values of the R2 cases as close to FLEXPART 11.2 as possible (2026-12-31). It is applied to the wind by
the same principle; the maintainer named only the surface, and the wind rule is a separate file that can be withdrawn alone.
Focused merges into `main` are authorized after independent review, complete evidence, device qualification and green CI.

**Still needed, none is ready to be asked:** production time step and passes (#630, after its comparison); successor of the M1 binding for
`forward/operators.rs` (#625 E); composition of profile version 2 (#682).

## 5. The next machine

**Graphics card.** All hardware evidence is from one NVIDIA GeForce MX150, Vulkan, driver 582.42. Evidence of finished packages stays valid for
its revisions. New runs on another card are evidence of that card, with its own name and driver; do not compare digests between cards.
WARP exists only on Windows, and Lavapipe runs in CI. Compare WARP digests of release builds only.

**Setup:** Rust, Docker for the original (`docs/reference-environment.md`), ecCodes 2.34.1 (`docs/windows-eccodes.md`), `gh` with
`-R Grodahn/flexpart-gpu` in every call, `FLEXPART_DATA_ROOT` (`docs/meteorological-data-storage.md`). Use one `target` folder for each worktree and never a shared
`CARGO_TARGET_DIR`: Cargo then links the library of another worktree without a notice.

**Data that Git does not have.** The reviews of #835 and #841 need none of it for the core checks.

| Needed for | Folder on the first machine | Size | Without a copy |
| --- | --- | --- | --- |
| `standard-run` on real weather | `D:/Dev/FLEXPART-GPU/Prepared/ERA5/m1-scale-b-pbl-fluxes` | 153 MB | prepare again, `docs/standard-runs.md` |
| Replay of #197 against the original | `D:/Dev/FLEXPART-GPU/Target/issue-292/run-2/view` | 380 MB | `docs/shared-advection.md`; CI makes its own |
| Dataset tests of #618 and #662 | `D:/Dev/FLEXPART-GPU/Target/issue-578/acceptance-6803aced/prepared` | 153 MB | prepare again |
| ecCodes for Windows | `C:/dev/flexpart-gpu/.worktrees/579-windows/.local-eccodes` | 942 MB | install again, do not copy |
| Raw run of the original at all heights (#833) | `D:/Dev/FLEXPART-GPU/Target/m3-qualification/data/151/heights-a` | 0.7 GB | `docs/research/pbl-input-equivalence-151.md`; its result is in the repository |

The final M2 comparison (four stage B workloads) and the 11 real analyses of #667 also use local data. They are not needed before the next change
of these parts. Logs of all runs are in `D:/Dev/FLEXPART-GPU/Target/m3-qualification/logs`; copy them only to follow up a single number.

**Known local traps on Windows**
- `scripts/windows/test_decoder_checks.py` needs `core.autocrlf=false`, and `test_check_original_fixtures.py` needs the default setting. One of both fails in each complete offline run.
- Two tests of `--test integration` always ask for a software adapter: run them with `WGPU_BACKEND=dx12 FLEXPART_GPU_SOFTWARE=1`.
- No CI job runs the tests of `bench-canonical` and four `turbulence_*` programs: `python scripts/check_ci_test_coverage.py --local-commands`.
- The driver tests on WARP take about 33 minutes for each mode and about 1.5 minutes on the MX150. Run what CI repeats on Lavapipe only there, unless the issue asks for local evidence.
- `offline-decoder` in CI can reach its limit of 25 minutes when the Ubuntu package server is slow. If no test step has started, repeat only this job.

## 6. Files here

| File | Content |
| --- | --- |
| [BRIEF.md](BRIEF.md), [REVIEW.md](REVIEW.md) | instructions for workers and reviewers. **The paths are those of the first machine: adapt them first** |
| [packages/](packages) | handoff of every package |
| [reviews/](reviews) | independent reviews; `642.md` is unfinished |
| [tools/](tools) | queue for heavy jobs and card runs, CI wait, runner for single CI steps, two scripts of the unfinished review. Same note about paths |

The worktrees `m3q-a` (#642) and `m3q-b` (#520) on the first machine are clean and hold nothing that is not on GitHub.

## 7. Prompt to continue

```text
Continue the M3 workflow of Grodahn/flexpart-gpu (tracker #807) as coordinator.

Read first: AGENTS.md on main, and docs/agent/handoffs/m3-2026-12-31/README.md on the branch
docs/m3-handoff-2026-12-31 with its BRIEF.md and REVIEW.md. Check the handoff against the real state
of main, the open PRs, the issues and other running sessions before you act on it.

Setup: find the graphics card, driver, FLEXPART_DATA_ROOT, Docker and ecCodes of this machine. Create the
state folder, the job queue and two worktrees here, and adapt the paths of BRIEF.md and tools/. Report what is missing.

Rules: Claude Opus 5.6 with high effort for coordinator and agents, no weaker substitute. At most two active
agents, including reviewers. Implementers work in their own worktree; reviewers are read-only and did not
implement the package. Only one job on the card at a time, under gpu-measurement.lock. FLEXPART 11.2 decides:
use what is closest to it. Register a comparison before the first new value, never relax a tolerance after a
failure, change no historical fixture, registration or M1 binding, no CPU fallback, no parity claim from kernel tests.
You may merge focused PRs into main with a merge commit after independent review with all BLOCKER and HIGH findings
fixed and checked again, complete evidence and green CI. Do not close partly finished issues.

Order:
1. Review PR #835 (#642) from point 2 on, first the bench-canonical crash on WARP, base against head.
   Then review PR #841 (#520, #151). Fix, check again, merge one after the other, repeat the exports.
2. Continue with the open packages of section 3 in the order of the graph, as far as they are not blocked.
3. Ask me only for the decisions on #630, #625 E and #682, each when its evidence is ready, or for a new
   scientific policy.

Not in scope: #825, #712, #713, #669 and the skewed closure, deposition, decay, convection, M2 performance,
large Europe runs, another milestone.

Keep #807 and the issues in step with main. Stop when M3 is accepted, all remaining work is blocked, or the
budget is used up, and then write a handoff like this one.
```
