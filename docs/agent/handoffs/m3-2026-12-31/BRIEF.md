# Common brief for worker agents (M3, repository Grodahn/flexpart-gpu, tracker #807)

You are one of at most two workers. A coordinator dispatches, reviews results and merges. You do not start other agents.

## Authority
- Read `AGENTS.md` (your injected copy counts), `docs/GPU_CONTRACT.md` for GPU work, `.agents/skills/implementation/SKILL.md`, and your owning issue with all comments. The owning issue decides scope and proof.
- Original: FLEXPART 11.2 `d511c8cf8877a7fd1e57c48308706d0930687a62`, environment `resolute-eccodes-2.34.1`.
- Maintainer rule: choose what represents 11.2 best. Finite defects of the original are reproduced first (#681). No new limits, no silent corrections, no changed formulas.
- Register comparison rules in a commit before you look at any new candidate value. Never relax a tolerance after a result. A failed comparison is a valid result: report it.
- Never edit historical fixtures, registrations, receipts, or M1 source bindings (`binding.json`, `registration.json` of M1). Check before editing a file whether it is bound (`docs/agent/reference-semantics-inventory.md#source-bindings`). If a bound file must change and no existing mechanism (`CHANGED_AFTER_EXECUTION`) covers it, stop and report.
- Deterministic mode keeps particles, ledger, buffers, pipelines, dispatches and resource plan. No CPU fallback. Invalid or missing input ends the run.
- Stop and report instead of deciding: #630 (time step, passes), #625 E (M1 successor binding), #682 (profile version 2), or any new scientific policy.
- Not in scope for anybody: #825, #826, #712, #713, #669 (CBLFLAG=1), deposition, decay, convection, M2 performance, large Europe runs.

## Working place
- Work only in the worktree and branch named in your task. The shell may start elsewhere: use absolute paths or `cd` in the same command. Never touch other worktrees, the stash, or other branches.
- `gh` needs `-R Grodahn/flexpart-gpu` always.
- Never set a shared CARGO_TARGET_DIR.

## Machine rules (strict)
- Every cargo build/test/clippy, Docker or Fortran run, software-WGSL run and other CPU-heavy script: `bash /d/Dev/FLEXPART-GPU/Target/m3-qualification/heavy.sh <task> <absolute log> <command...>`.
- Every run on the physical MX150: build first with heavy.sh, then `bash /d/Dev/FLEXPART-GPU/Target/m3-qualification/gpu.sh <task> <absolute log> <command...>`. It holds the shared `gpu-measurement.lock` and sets Vulkan. Tools that take that lock themselves are started with heavy.sh.
- Never delete a lock that you did not create. Never stop processes that you did not start.
- Long commands: run them in the background of your shell tool, or with a long timeout; do not poll fast.
- Software WGSL locally is WARP: `WGPU_BACKEND=dx12 FLEXPART_GPU_SOFTWARE=1`. Lavapipe runs in CI. Compare digests of release builds with release builds only.
- Logs go to `/d/Dev/FLEXPART-GPU/Target/m3-qualification/logs/<issue>/`. Keep failed logs.
- Known local traps: `scripts/windows/test_decoder_checks.py` needs `GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.autocrlf GIT_CONFIG_VALUE_0=false`; two tests of `--test integration` always ask for a software adapter; build `standard-run` with ecCodes after changing it.

## Quality
- Smallest canonical implementation. No second solver, no unneeded abstraction. One owner per formula, with the 11.2 routine and lines named there.
- Positive and negative controls: show that each negative control fails for the wrong rule.
- A skipped or filtered-out test is not a pass: check the number of executed tests.
- Before the push: `cargo fmt --all -- --check`, clippy (no new warnings against the base), affected tests, the tests of `python scripts/check_ci_test_coverage.py --local-commands` that your change affects, and the evidence your issue demands, on the final commit.
- Update `docs/scientific-changelog.md` for scientific behaviour, and the owning documents. Plain short English, no parity claims from kernel tests.
- Commits: English, imperative. End each message with:
  `Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>`

## Delivery
- Push the branch once when stable, open a PR against `main` (not draft) that states scope, original routine, evidence with revision/adapter/driver/commands/counts, limits and what stays open. Use `Part of #N`; never `Closes #N` unless your task says so. End the PR body with:
  `🤖 Generated with [Claude Code](https://claude.com/claude-code)`
- Do not merge, do not close or edit issues, do not wait for CI.
- Write a handoff to `/d/Dev/FLEXPART-GPU/Target/m3-qualification/state/<issue>.md`: revision, files, what is proven at which level with log paths, what is open, deviations from the issue, risks for the reviewer to look at.
- Your final message: the same in at most 40 lines. State failures and skipped checks plainly.
