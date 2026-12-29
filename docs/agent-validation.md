# Compact oracle and validation execution

Issue #92 adds an agent-facing command around the existing #6/#48 corpus
runner. It does not define another oracle, evaluator, threshold, case manifest,
or evidence schema.

## Start here

Run the smallest paired check for one canonical corpus case:

```bash
python scripts/agent_validation.py --check comparison --case ADV-ANA-001
```

The [#455 archive](research/retained-producer-455.md) provides the original
input and output root for #108. The compact runner retains the producer
manifest, independent input selection, bound #52 report and current validator
context with the evaluation. For host-only verification use the [focused
provenance and equivalence checks](run-provenance.md#verification).

The successful default output is one JSON line. `state` describes execution
(`PASS`, `FAIL`, `BLOCKED`, or `ERROR`); it is not a scientific parity verdict.
`scientific_verdict` is copied from the existing corpus comparison report and
remains `DIAGNOSTIC_NO_PARITY_VERDICT`. The JSON names the candidate revision,
the pinned FLEXPART 11.2 commit, build-cache disposition, elapsed time, complete
stage logs, and evidence directories.

The reference is FLEXPART 11.2. The comparison maps the case to its registered deterministic successor
(`ADV-ANA-001-FP112`) and never builds or runs FLEXPART. It

1. Materializes the verified original producer archive and stages its native and decoded outputs.
2. Runs the candidate and the existing input audit under the successor identity.
3. Writes the #53 producer manifest and selects the two output owners. The candidate
   binds the case, physics profile and species contract actually used by #52.
4. Creates the bound #52 report from the two producers' exact files and #536
   validator context, then runs the [evaluator](evaluation.md) with the expected
   producer run ID. The summary requires paired scoring to be `ELIGIBLE`.
5. Runs the existing diagnostic corpus comparison for its comparison report.

All artifacts stay in the run directory. `ELIGIBLE` means that both sides are
bound and their inputs are equivalent; it is not parity. The comparison remains
diagnostic until its owner registers [acceptance rules](scientific-verdicts.md). It rejects `--clean`, stochastic
successors and cases without a retained deterministic original.

Use an oracle-only check when candidate execution is irrelevant. It builds and
runs the 11.2 original in the active environment:

```bash
python scripts/agent_validation.py --check oracle --case ADV-ANA-001
```

The selector accepts only implemented cases owned by the synthetic corpus
runner and having both canonical candidate and Fortran fixtures. Blocked,
candidate-only (`REPEAT-009`), and ETEX cases fail at argument validation
instead of starting an unrelated or incomplete workflow.

Use `--verbose` only after the compact result or bounded failure tail is not
enough. It mirrors complete logs to stderr while preserving the same log files.
The summary labels this mode `verbose-plus-json` and counts both mirrored log
bytes and the final JSON line; compact mode counts only the JSON line.
Use `--clean` for a reproducibility check; it forces a no-cache Docker image
build and a clean Fortran compile. A clean run is deliberately not the normal
development loop.

Full CI, corpus, ETEX, repeatability, and seed-identity gates remain separate:
run the gate required by the owning issue. In particular, this focused command
does not replace `scripts/ci-gate.sh`, `scripts/run-corpus.sh all`, or the #60/#61
production/CI orchestration once those issues require them.

Focused deposition comparisons also run and audit `ADV-ANA-001`, the inert
same-grid oracle case already consumed by the existing budget calibration.
The comparison is restricted to the requested case plus that declared
dependency, and the focused manifest hashes both oracle input/output trees.
This prevents unrelated retained oracle results from changing a focused run.

## Agent workflow policy

This is the shared verification policy for repository agents. `AGENTS.md` and
the implementation/review skills route here; #92 / PR #95 supply the existing
compact execution infrastructure. This policy changes neither its scientific
semantics nor the required CI gates.

Choose the smallest check that can falsify the issue's claim:

| Task or claim | First check | Stable final verification |
| --- | --- | --- |
| Instructions/documentation only | Check local links, skill frontmatter, current-main rule preservation, and `git diff --check` | Review the complete diff and confirm only instruction/documentation files changed; explain omitted executable checks in the PR. |
| Rust or WGSL change | Relevant unit/integration target and exact test or narrow filter | `cargo fmt --all -- --check`, `cargo clippy`, the affected tests, the [tests that CI does not run](#who-runs-what), plus every issue-owned device/oracle/production gate. |
| Supported focused corpus comparison | `python scripts/agent_validation.py --check comparison --case <CASE>` | Required broader corpus, production, and CI gates once the change is stable. |
| Oracle-only investigation | `python scripts/agent_validation.py --check oracle --case <CASE>` | The owning oracle/reproducibility check; oracle-only success proves no candidate comparison. |
| Scripts, workflows, fixtures, or build inputs | Directly affected checks and artifact/provenance audits | Required consumer and CI gates; these changes do not qualify for the documentation-only exception. |

### Who runs what

- **While developing:** run affected tests only. Use local physical Vulkan
  for admissible WGSL checks; WARP is optional, not the default. CPU-only
  checks can proceed independently. Coordinate local GPU use through the
  [shared hardware lock](benchmarks.md#hardware-campaign-coordination).
- **Before the push:** run formatting, Clippy and issue-owned functional and
  scientific evidence once on the stable state. Prefer the actual local
  hardware for eligible device regressions, including large runs. Record the
  candidate revision, relevant source/input/fixture identities, command,
  adapter/backend/driver, exit status, elapsed time and evidence paths. Verify
  actual adapter provenance; use software only when explicit and admissible.
  Do not repeat equivalent local tests on both adapters without a separate
  proof obligation. CI has no hardware GPU and no Clippy step.
  Follow the [GPU qualification policy](GPU_CONTRACT.md#hardware-and-backend-policy)
  for formal hardware/adapter-specific verification. Run binding pre-merge
  gates; do not silently reclassify them. If a split is authorized, link the
  pending qualification. Keep all applicable scientific and host checks.
  `python scripts/check_ci_test_coverage.py --local-commands` prints the Cargo
  tests that no CI job runs completely. They stay mandatory when affected.
- **After the push:** existing required CI (including full software-WGSL
  regressions) remains binding during transition. A complete local
  `cargo test` in addition is not necessary unless the owning gate requires it.
  [#724](https://github.com/Grodahn/flexpart-gpu/issues/724) owns mapping each
  eligible hosted regression to a revision-bound, enforced local hardware
  gate, retaining compact independent Lavapipe smoke on PRs and complete
  software regression at defined periodic and milestone boundaries. No gate
  moves until the replacement is qualified and its coverage verified.
- A passing check is not repeated while its inputs are unchanged.
- **Complete advection matrix:** the library tests use a [reduced scenario set](ci-gates.md#8-regular-and-exhaustive-test-scope).
  Run the exhaustive mode for a scientific qualification and for a change of wgpu, of the
  advection kernels or of the forward or backward driver.

For a supported focused corpus check, use `agent_validation.py` by default
instead of manually chaining candidate, oracle, audit, comparison, and manifest
commands. Select the issue-relevant case; `ADV-ANA-001` is an example, not a
universal scientific test. Check selectors against the current runner and
corpus index. Unsupported cases require their owning documented path, not a
substituted case or a candidate-only result presented as paired validation.

Normal iterations keep Cargo, Docker, and the validated oracle cache. Let the
existing cache identity checks rebuild stale inputs. Do not delete `target/`,
run `cargo clean`, force Docker rebuilds, or pass `--clean` routinely. Use a
clean run only for an explicit reproducibility obligation or a diagnosed cache
problem. Do not duplicate oracle-building or comparison semantics in a new
agent-specific wrapper.

Start with compact JSON and the process exit status. Read `state`,
`scientific_verdict`, case/revision identity, stage results, and evidence paths.
`PASS` proves successful execution of the selected path only; the current
comparison verdict remains `DIAGNOSTIC_NO_PARITY_VERDICT`. `FAIL`, `BLOCKED`,
`ERROR`, non-zero exit, missing evidence, or skipped required execution cannot
be described as passing validation. Keep actual WGSL/device execution and
scientific comparison evidence separate as required by `GPU_CONTRACT.md`.

Retain full output under `target/` and inspect the compact diagnostic first.
Then inspect only the failed stage's named log and a bounded relevant excerpt
(normally at most 30 lines of at most 500 characters each). Widen the excerpt
or use `--verbose` only when that evidence is insufficient. For other commands,
redirect stdout/stderr to a named log, preserve the subprocess exit status,
and report the command, outcome, and log path; never let a tail/filter command
mask failure. A filtered test with zero executed tests proves nothing.

Run broader required checks once at the stable final state. Reuse a passing
result only while its relevant source, fixtures, inputs, dependencies,
toolchain, adapter/backend, and configuration remain valid; a relevant rebase
or merge requires affected checks again. Record omitted, blocked, or unrelated
failing checks with concise evidence rather than weakening a gate or expanding
the task. Confirm that required CI checks belong to the pushed PR head, poll
status no more often than every 60 seconds, and fetch failed-step logs only
when needed. Green technical CI is not scientific parity.

## Retained artifacts

- Compact summary and complete stage logs:
  `target/agent-validation/<CASE>/<RUN-ID>/`. Each default invocation creates
  a new run directory, so later checks do not overwrite earlier transcripts.
  An explicit `--output-dir` must likewise be empty.
- Candidate and raw/decoded oracle evidence (unchanged existing layout):
  `target/corpus/candidate/<CASE>/` and `target/corpus/oracle/<CASE>/`.
- Focused existing-format comparison report:
  `target/agent-validation/<CASE>/<RUN-ID>/comparison-report.json`.
- Focused existing-format provenance manifest:
  `target/agent-validation/<CASE>/<RUN-ID>/run-manifest.json`.
- Oracle build identity and full build transcript:
  retained cache copies named `<STAGE>-build.json` and `<STAGE>-build.log` in
  the run directory. The active cache also remains at
  `target/oracle-cache/build.json` and `target/oracle-cache/build.log`.

Failure output contains the failed stage and at most 30 trailing log lines of
at most 500 characters each. The complete transcript is never truncated on
disk.

## Cache identity

The original build is reused only while every identity in its receipt matches; see
[build cache](reference-environment.md#build-cache). Scientific executions and
comparison or provenance checks always run again. Before a case runs, only its own
candidate and oracle directories are cleared.

## Compact domain test orchestration

Issue #174 adds `python scripts/agent_tests.py --domain DOMAIN --level focused|domain`.
Use `--list` for the exact finite selection and the
[profile table](agent/test-map.md#compact-domain-runner) for ownership. Supported
v1 domains are `meteorology-resident`, `transport-advection`, `simulation`, and
`validation-provenance`. There is no generic full profile. Existing final
formatting, Clippy, Cargo, production, pinned-oracle and CI gates still apply.

Each invocation creates `target/agent-tests/<domain>/<unique-run-id>/` with a
versioned `summary.json`, exact commands/environment, complete combined binary
stdout/stderr stage logs, subprocess exit codes, elapsed seconds, output bytes,
test counts where available, and retained device reports. Success emits one
JSON line; failure includes at most eight assertion lines and the existing
30-line/500-character bounded tail. `terminal_bytes` measures this JSON line.
`state` is `PASS`, `FAIL`, `BLOCKED` or `ERROR`; stages additionally distinguish
`SKIPPED` and `NOT_RUN`. Unknown test counts are null per stage (preflight and
paired scripts are not libtest suites); aggregate counts sum known tests only.
A subprocess nonzero exit is returned unchanged, including Unix signals.
Wrapper evidence failures return 1 while retaining the subprocess's actual 0.
An absent executable returns 127 with a null subprocess status.

Missing adapters, zero tests, skipped selections, stale resident reports and
missing/malformed mandatory evidence never pass. Resident evidence is checked
against existing #171 identities and execution fields; advection requires the
existing adapter/displacement markers and successful exact test. Paired checks
delegate to `agent_validation.py`, retain its pinned identity and diagnostic
scientific verdict, and consume its existing reports. The shared provenance
validator checks manifest bindings and artifact hashes, including the consumed
comparison report. Dirty-checkout attribution remains explicitly `PARTIAL`;
missing mandatory identity or artifact evidence fails. This adds no comparison
algorithm, tolerance, fixture, or oracle build path.

Normal Cargo/Docker caches remain intact. The resident producer has a fixed
report path: runner invocations use an exclusive `target/agent-tests/resident.lock`,
reject unchanged evidence, and copy the fresh report into their run directory.
Do not run the legacy resident command concurrently in the same checkout.
After a killed runner, inspect the lock and remove it only after confirming no
resident invocation remains. Other test-owned artifacts keep their existing
locations; paired manifests/reports live inside the unique run, while raw
corpus outputs retain the existing shared lifecycle. The runner similarly locks paired profiles with `target/agent-tests/paired.lock`.
Avoid concurrent legacy paired corpus invocations in one checkout as required
by that existing lifecycle.
`PASS` means selected checks executed, never scientific parity or hardware GPU
performance. Software-device wall times measure orchestration only.

The simulation domain profile runs both full forward variants and backward,
but currently returns `BLOCKED` for backward: that legacy test can return early
on `NoAdapter` without a device execution marker. A separate owner-provided
backward execution-evidence prerequisite is needed; #174 does not rewrite the
test. Simulation focused uses the required forward order marker and preflight.
Likewise, the existing manifest tests skip when a pinned FLEXPART checkout is
absent at the repository sibling `../flexpart`. This makes the
validation-provenance domain profile nonzero with an explicit `SKIPPED` stage.
Provide that existing prerequisite; do not treat a skipped profile as validation. These limitations leave mandatory CI gates unchanged.

Forward selections explicitly set `FLEXPART_GPU_VALIDATION=0` for the normal
path and `=1` for the separated path, so an inherited debugging setting cannot
collapse both checks into one. Output-directory, stage-log, and summary-write
failures emit compact `ERROR` JSON. When no summary can be persisted, `summary`
is null; an already observed nonzero subprocess status is retained.
