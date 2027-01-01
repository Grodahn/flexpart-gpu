# AGENTS.md — Coding Guidelines for FLEXPART-GPU

## Project Overview

FLEXPART-GPU is a standalone Rust/WebGPU reimplementation of the FLEXPART Lagrangian
particle dispersion model. The current development priority is to close the scientific and
behavioral gap to the pinned FLEXPART 11.2 reference through reproducible, oracle-backed
validation while retaining a GPU-oriented execution architecture. FLEXPART 11.2 in the
environment `resolute-eccodes-2.34.1` is the only reference of every selector, runner,
fixture consumer and gate ([selection contract](docs/reference-environment.md#reference-selection)).
Retired references cannot be selected; never attribute evidence of a former reference to 11.2.

Scientific correctness and reproducibility take precedence over performance. Do not claim
parity with the FLEXPART reference, production readiness, or operational suitability from successful
execution, isolated kernel tests, or benchmarks alone. Such claims require the explicitly
defined production-path validation evidence and gates owned by the relevant issue.

The project is independent and unofficial and is not affiliated with or endorsed by the
official FLEXPART development team.

**Stack**: Rust + wgpu + WGSL shaders

**Maintainer**: Andre Schmitz (`andre_schmitz@web.de`)

---

## GPU Contract

For any task that implements, modifies, composes, or reviews GPU execution code, read and obey
`docs/GPU_CONTRACT.md` before making changes. That document is the normative repository-level
GPU architecture, memory/transfer, execution/error, numerical, and verification contract.

**Scientific production calculations are GPU-by-default.** Any issue that implements a
physics-relevant or numerical calculation used by the supported production path must execute
that calculation on the GPU and satisfy `docs/GPU_CONTRACT.md`, including proof of actual
device execution and the issue-owned authoritative oracle/validation evidence.

A CPU implementation does not satisfy such an issue merely because the issue omits the word
"GPU". CPU-only completion is permitted only when the issue explicitly defines the work as a
CPU reference implementation, oracle generation, validation tooling, research/decision work,
data/provider infrastructure, or another non-production calculation.

Silent CPU fallback must never turn an unsupported or failed GPU production path into successful
execution. Existing CPU implementations may remain temporarily for migration diagnostics where
explicitly useful, but they are not the normative production implementation unless the owning
issue explicitly says otherwise.

When an issue is ambiguous about whether a calculation belongs to the production GPU path,
resolve that ambiguity at the issue/architecture level before implementation rather than
defaulting to CPU.

Do not introduce ticket-local GPU runtime abstractions, hidden host/device transfers, silent CPU
fallbacks, or numerical policies that conflict with `docs/GPU_CONTRACT.md`. If a task requires a
GPU-contract change, stop that path and update the owning contract issue/document explicitly
rather than silently diverging.

The pinned FLEXPART oracle owned by the relevant issue is authoritative for scientific parity
when it provides adequate coverage. A separate CPU reference implementation is not a general
prerequisite for GPU work. Existing CPU implementations may be retained temporarily and compared
for migration diagnostics, but CPU/GPU agreement must not replace the required FLEXPART-oracle
proof unless the owning issue explicitly defines CPU parity as normative.

---

## Hardware-first development and hardware qualification

The ordinary local device-test route is now hardware-first (maintainer
decision 2026-12-29, superseding the scheduling default of #653). Use an
explicit physical Vulkan adapter for affected WGSL tests and larger functional
regressions whenever available and admitted by the owning contract. Verify
actual adapter/backend provenance. The MX150 is the current constrained local
reference device, not a required vendor or an architectural target.

Keep CPU-only checks parallel and use the smallest applicable test first.
Serialize physical GPU tests across worktrees using the existing shared
measurement lock and one designated local hardware worker. Build outside
exclusive benchmark windows. Follow the [GPU evidence contract](docs/GPU_CONTRACT.md#hardware-and-backend-policy),
[verification policy](docs/agent-validation.md#agent-workflow-policy) and
[hardware campaign coordination](docs/benchmarks.md#hardware-campaign-coordination).
Do not have several agents poll or reserve the same GPU. Local queue
automation is tracked by [#725](https://github.com/Grodahn/flexpart-gpu/issues/725);
until qualified, coordinate a single worker directly.

WARP is optional, not the routine Windows test backend. Use explicit
software-WGSL only for required software/backend checks, focused portability
or failure diagnosis, or when hardware is unavailable and the contract admits
software evidence. Do not silently substitute it for hardware. Preserve
independent Lavapipe verification. Do not rerun a passing check on both local
adapters merely by habit; a distinct adapter-specific obligation still applies.

Separate functional verification from measured hardware qualification and
performance. Where an owning contract permits a split, link any pending
hardware follow-up with commands, implementation/input/fixture identities,
adapter/backend, unchanged criteria and required artifacts. Merge only with
the required gates satisfied or an explicitly authorized re-slicing. Missing,
skipped, stale or failed evidence remains non-passing. Downstream work may
proceed only when its prerequisites are satisfied.

Move eligible repeated hosted checks toward a compact per-PR software smoke
and revision-bound local hardware gates, retaining complete independent
software regressions at defined qualification boundaries. This migration is
owned by [#724](https://github.com/Grodahn/flexpart-gpu/issues/724). Until its
replacement gates are qualified and adopted, all existing CI jobs and
explicit software/hardware obligations remain binding. Do not disable tests
or weaken evidence, numerical thresholds, or branch protection to save time.

## Code Quality Standards

### Readability First

- **Meaningful names**: variables, functions, and types must carry intent.
  `particle_position` not `pp`. `wind_field_u` not `wfu`.
- **Small functions**: each function does one thing. If it needs a comment
  explaining *what* it does, it should be split or renamed.
- **Flat over nested**: prefer early returns and guard clauses over deep nesting.
- **Constants over magic numbers**: all physical constants and tuning parameters
  must be named constants with units in the name or doc-comment.

### Language

- **All code comments, doc-comments, documentation files, and commit messages
  must be written in English.** No exceptions.

### Documentation

- Every public function, struct, and module gets a `///` doc-comment explaining
  **why** it exists and **what physical quantity** it represents when applicable.
- Reference the FLEXPART Fortran source file and line range when porting a routine
  (e.g. `/// Ported from advance.f90:120-185`).
- Cite the scientific reference for non-trivial formulas
  (e.g. `/// Hanna (1982), Eq. 4.12`).
- Internal implementation comments explain *why*, never *what*.

### Rust Conventions

- Use `rustfmt` defaults. No custom formatting rules.
- Use `clippy` with `#![warn(clippy::all, clippy::pedantic)]`.
- Prefer strong typing: newtypes for physical quantities when confusion is possible
  (e.g. `Meters(f32)` vs `Seconds(f32)`).
- Error handling: use `thiserror` for library errors, `anyhow` only in binaries/tests.
- No `unwrap()` in library code. Use `expect("reason")` only when the invariant
  is proven and documented.

### WGSL Shader Conventions

- One compute kernel per file in `src/shaders/`.
- Name the file after the physical process: `advection.wgsl`, `hanna_turbulence.wgsl`.
- Group bindings logically: group 0 = particles, group 1 = wind field, group 2 = parameters.
- Comment the physical equation being implemented at the top of each kernel.
- Use the floating-point precision and numerical policy defined by `docs/GPU_CONTRACT.md`.
- Formulas that several kernels need may live in one WGSL file without an entry point that the
  hosts prepend at compile time, for example `hanna_profiles.wgsl`.

### Closeness to the Original

Closeness to FLEXPART is a tool for understanding and upgrades, not a goal.

- **Local reference semantics (default):** the file that owns a ported algorithm says which
  11.2 routine it follows (module, routine, lines), what the original computes and in which
  order, and where the candidate differs and who owns that difference. Examples:
  `src/shaders/hanna_profiles.wgsl`, `src/shaders/settling_velocity.wgsl`.
- **One owner:** dispatch code, copies and documents link to that file and do not repeat it.
  Trivial helpers need no reference. Never paste original source text.
- **Explicit divergence:** write a difference down when you find it. Do not fix it in passing;
  changed results need their own issue and evidence.
- **Structure:** align it with the original only where that makes the code simpler to follow.
  Never split fused kernels or add dispatches, transfers, buffers or wrappers for similarity.
- A comment changes the content hash of the file. Before you edit, check that the file is not
  bound by a registration ([bindings](docs/agent/reference-semantics-inventory.md#source-bindings)).


### Canonical implementation and legacy retirement

Preserve scientific evidence, not obsolete live implementations. For each
supported capability, maintain one canonical scientific implementation and
execution contract; tests and diagnostics should exercise those components
directly. Distinct kernels or execution strategies may be justified by
measured needs or different supported contracts, but shared scientific
semantics must have one owner. Do not retain duplicate solvers, obsolete
compatibility paths, or unsupported modes merely because they once existed.

Temporary migration or diagnostic implementations require a concrete owning
issue and a linked removal/migration issue (reuse existing owners), with a
named replacement, retirement trigger and proof obligations. Create these
when introducing the temporary path, not after it becomes permanent. Keep
experiment-only code out of production APIs and never silently fall back to
it. Prefer observation, prescribed test inputs and shared production
components over patching or reimplementing production physics for tests.

When a replacement is qualified, migrate remaining callers and remove the
obsolete code, flags, wrappers, fixtures used only by the obsolete path, and
stale tests/docs. Superseded or erroneous cases must not remain active
scientific alternatives. Preserve immutable historical evidence, identities,
registered source bindings and reproducibility through pinned retrievable
revisions or an existing explicit evidence mechanism; never rewrite a prior
verdict. Keep independent FLEXPART oracle drivers, analytical controls,
necessary independent reference checks and useful instrumentation. Do not
remove unique proof coverage or break a supported external contract without
an explicit migration.

Use architecture tracker [#132](https://github.com/Grodahn/flexpart-gpu/issues/132)
for scoped cleanup ownership and periodic debt inventories. Reuse an existing
cleanup issue rather than creating duplicate work. Audit first, then retire
independently verifiable surfaces; no broad deletion PR or relaxation of
scientific, functional or hardware gates to simplify the code.

### Optimization adoption and retirement

Treat experimental performance switches and A/B execution paths as temporary.
The owning issue must define the supported envelope, qualification criteria,
adoption/rejection decision and retirement trigger before measurement.

- After the required correctness, hardware and resource gates pass, make a
  beneficial optimization canonical and mandatory where its prerequisites
  hold. Where benefit depends on workload or resource limits, prefer one
  deterministic, budget-aware execution policy over user-facing tuning flags.
  Record the effective strategy and resource plan in run provenance.
- Retain distinct execution strategies only for documented, qualified
  workload/resource/capability differences. A zero-capacity cache or an
  ineligible optimization is a normal planned case, not a second scientific
  implementation. Unsupported or failed execution must fail explicitly;
  never silently retry with a different policy or fall back to the CPU.
- After the adoption/rejection decision, remove superseded or rejected
  experimental code, temporary switches and exclusive test/fixture/docs
  surfaces once supported consumers and unique proof coverage are migrated.
  Preserve independent checks and reproduce historical A/B arms from pinned
  revisions and immutable evidence rather than maintaining them indefinitely.
- Do not infer portability or combined benefit from isolated measurements.
  Qualify the intended envelope and relevant compositions under unchanged
  scientific, resource, provenance and CI gates. Keep any necessary
  retained alternative explicitly justified and scoped in its owning issue.
  No speculative hardware-specific workaround or unbounded auto-tuning.

### Known numerical discrepancies in the reference

FLEXPART 11.2 remains the pinned scientific parity oracle even when its
implementation exhibits a documented numerical defect or questionable
physical convention. Follow the [reference discrepancy policy](docs/GPU_CONTRACT.md#known-reference-discrepancies).
Reproduce admissible finite reference behavior within the owning issue's
registered comparison contract first. Do not silently correct a formula,
unit convention, precision, or branch merely because a different result
appears more mathematically accurate.

When a discrepancy is discovered, record the pinned routine and source
location, reproducer/evidence, affected scope and limitations in the owning
issue. Create or reuse a bounded open reevaluation issue with the proposed
investigation, upstream issue/MR link when known, and a revisit trigger.
Annotate the owning implementation site with the intentional reference
behavior and that issue number when implementing it; preserve source
bindings and historical evidence. If that site does not yet exist, put the
annotation obligation in its implementation issue. Do not report a suspected
upstream defect as established or an upstream ticket as filed without evidence.

Do not propagate invalid/nonfinite state or count a nonfinite comparison as
passing merely to imitate the reference. Fail closed on the affected path
under the current contract and preserve the original evidence. Any corrected
finite behavior, altered scientific semantics or reference upgrade needs an
explicitly authorized, separately versioned and qualified change. This policy
does not extend supported physics, remove an existing gate or change a
registered tolerance.

---

## Task Navigation

Before implementation or review, select the relevant domain in
[the repository map](docs/agent/repo-map.md) and its
[focused verification entry](docs/agent/test-map.md). Read those listed
implementation/contract/test surfaces first; follow named dependencies only when
the task crosses their handoff. Use scoped symbol searches before broad discovery.
The map locates current code and evidence; it does not supersede global hard
rules, the GPU contract, or the owning issue's proof obligations.
[Navigation dry runs](docs/agent/navigation-dry-runs.md) show bounded working sets.
Keep mapped paths current and run `python scripts/check_agent_navigation.py`
when changing a navigation surface or moving a mapped file.

## Shared Meteorological Inputs

Follow the [shared data storage contract](docs/meteorological-data-storage.md).
When `FLEXPART_DATA_ROOT` is configured, inspect the relevant direct provider
directory (`ERA5`, `ICON-EU`, or `IFS`) and its existing request and provenance
before requesting data. Select a dataset-specific directory by source/product,
cycle or time range, domain/resolution, levels/fields and request identity as
applicable. Reuse complete, matching inputs only. Preserve verified raw bytes,
retrieval manifests, checksums and licensing. Keep derived data and run evidence
separate, coordinate a single writer per dataset, and keep staged downloads
unavailable to consumers. Never overwrite another worktree's dataset or perform
recursive operations on the root. Scientific admission follows the owning issue.

## Reference Upgrades

For an explicitly authorized upstream reference upgrade or reference-environment
migration, follow [the upgrade playbook](docs/reference-upgrade.md). Ordinary
implementation and review tasks do not need to load it.

## Required Agent Workflows

Workflow-specific instructions live under `.agents/skills/` and are mandatory when applicable:

- For implementing an issue or scoped change, read and apply
  [implementation](.agents/skills/implementation/SKILL.md) (`$implementation`).
- For reviewing a pull request, including authorized review-and-repair work, read and apply
  [code-review](.agents/skills/code-review/SKILL.md) (`$code-review`).
- For creating, refining, splitting, or re-scoping GitHub issues, read and apply
  [issue-authoring](.agents/skills/issue-authoring/SKILL.md) (`$issue-authoring`).
- A PR review that includes repairs uses `$code-review` alone unless a distinct implementation task is explicitly requested.
- Treat an already-injected current `AGENTS.md` as read; inspect it again only to edit it,
  resolve conflicts, or verify that supplied instructions match the current checkout.

These skills govern execution workflow. The GPU contract, scientific requirements,
code-quality rules, and **Issue Definition & Task Slicing** below remain normative.
Read the linked file directly if named skill invocation is unavailable.

## Opportunistic CodeRabbit review

Default budget: one CodeRabbit review per PR (or its prospective branch), shared
across agents, sessions, commits, CLI and GitHub. An automatic PR review counts
toward this budget; a new commit or replenished hourly quota does not reset it.

After implementation and local validation, optionally run `coderabbit review --agent --deep` only if:

- The CLI is installed and authenticated, and `coderabbit usage --agent` reports
  `includedReviews.state == "available"` and `includedReviews.remaining > 0`.
- No CodeRabbit PR review is queued, running, or known to be scheduled. Check
  GitHub checks, review results and prior requests where a PR exists.
- The PR-wide review budget has not been used. Reuse existing findings; a
  successful check alone is not proof of a completed review.

Only the task's designated review owner may initiate CodeRabbit. Record CLI
attempts and their reviewed revision in the shared task/PR handoff so later
agents can detect them, including reviews performed before PR creation.
An attempted request counts even if rate-limited or otherwise unsuccessful.
Do not trigger PR reviews via GitHub comments unless explicitly requested by
the maintainer; the same budget still applies.

Exception: one additional review is permitted after an independently confirmed,
serious CodeRabbit finding has been fixed (e.g. a material scientific or
numerical correctness defect, invalid acceptance evidence, data loss, security
vulnerability, or production-blocking failure). Document the finding and fix
before requesting the follow-up. Minor findings, routine fixes, new commits,
and quota replenishment do not justify another review. Further requests require
explicit maintainer authorization.

If quota, prior attempts, or applicable review status cannot be established,
skip CodeRabbit. Never poll or wait for quota or review completion, retry
rate-limited requests, use paid credits, or initiate review/fix loops.
A completed, substantive CodeRabbit review of the relevant change counts as the
independent code review; do not commission another generic independent review
solely because CodeRabbit performed it. Inspect the review coverage and findings,
verify them against the code and issue contract, and repair only within the
authorized scope. After routine fixes, use targeted verification rather than a
new full review cycle. If CodeRabbit was skipped, failed, or lacks material
coverage, perform the ordinary independent review or review the uncovered scope.
CodeRabbit does not replace explicitly required specialist or human reviews,
tests, pinned-oracle/device evidence, or scientific acceptance gates.

## Agent Execution Efficiency

Minimize model/tool round trips and command output without weakening correctness or scientific verification.

- Batch independent repository and GitHub inspections where practical.
- Prefer targeted searches, bounded snippets, filenames, diff statistics, failing assertions, and the last relevant failure lines.
- Read the complete applicable contract and changed behavior when needed for correctness;
  bound displayed output, not the evidence considered. Prefer selected GitHub JSON fields.
- Retain full verification logs on disk; display concise results and artifact paths.
  Do not dump complete successful test logs, API responses, or CI logs by default.
- Make related in-scope changes together rather than repeatedly alternating between inspection, editing, and broad verification.
- Run the narrowest tests that can falsify the changed behavior first. Follow
  [docs/agent-validation.md](docs/agent-validation.md#agent-workflow-policy) for the
  default compact oracle/comparison path and the final verification decision.
- Run broader required verification once after the implementation is stable. Required
  production-path, pinned-oracle, device-execution, and CI gates still apply.
- Reuse passing checks only while their relevant source, fixtures, inputs, dependencies,
  toolchain, adapter/backend, and configuration remain valid. A relevant rebase or merge
  invalidates that evidence. Re-run affected checks, not every check automatically.
- On failure, inspect only the relevant failing test, step, or log section before widening the investigation.
- Distinguish failures caused by the requested change from established unrelated baseline or infrastructure failures.
- When CI confirmation is part of the task, poll no more frequently than once per 60 seconds and request concise status fields.
- Normally push once after stable local verification. Repush for an in-scope repair,
  required base update, or user request; use an explicit `--force-with-lease` when a
  requested rebase rewrites the existing remote branch.
- Prefer one autonomous agent run for one bounded task. Delegate only when explicitly
  requested or required by applicable instructions. Continue authorized repairs without
  extra approval pauses; a review-only request does not authorize repairs or publishing.
- Do not optimize against an arbitrary maximum number of tool calls; minimize redundant calls while preserving correctness and required evidence.

---

## Issue Definition & Task Slicing

When creating, refining, or implementing GitHub issues, optimize for **small, atomic,
independently verifiable claims**, not for broad feature descriptions. An issue should
ideally prove one thing.

### Milestone tracking and feature inventories

Use a normal GitHub issue titled `M<n> TRACKING: ...` (or
`M_<reference-version> TRACKING: ...` for a compatibility milestone) as the
authoritative planning and acceptance tracker for each major milestone. Use
existing trackers where they already serve that role; #263 is the M1 example.
Link the relevant parent epic and the roadmap. Native GitHub Milestones may
supplement this convention but are not the required source of truth.

- Define a bounded goal, supported envelope, dependencies, linked work packages,
  required proof levels, acceptance criteria, optional/deferred scope, and stop
  rule. Keep technical and scientific ownership in the existing child issues.
- A tracker is not a single implementation task. Select the smallest unblocked
  child, preserve its verification contract, and update the tracker at each
  integration or disposition. Do not duplicate child contracts, reports, or
  full task lists in several competing roadmaps.
- Reconcile live checklists against the owning issue's actual state, closure
  reason and evidence. Distinguish completed, deferred, cancelled, blocked,
  reference-only, branch-integrated, and accepted-on-main work. Do not mark
  scientific acceptance from closed issues, a green CI result, or an unmerged
  integration branch alone. Historical registrations and evidence remain intact.
- Keep a feature inventory separate from milestone acceptance: #763 is the
  extended FLEXPART 11.2 register, #19 owns its existing admission decisions,
  and #805 (M_11.2) owns the complete-compatibility verdict. A closed reference
  investigation does not imply implemented or qualified production support.
- Close a milestone only after its owning acceptance contract passes on the
  admitted integrated revision and the maintainer approves the final evidence.
  Record revision, required artifacts, supported limits and remaining external
  obligations. Do not silently expand an active milestone to absorb future
  feature requests.

### Split aggressively at verification boundaries

Do **not** combine multiple independent claims such as:

- build/reproducibility infrastructure;
- input-equivalence or unit-conversion logic;
- raw-output capture/decoding;
- comparison semantics;
- provenance/manifests;
- CI orchestration;
- scientific parity of a physical process.

If each claim can fail independently, prefer separate issues with explicit dependencies.
A large child issue that contains several such tracks should be treated as a sub-epic,
not as one implementation task.

### Issue-authoring hard rules

The following rules are intended to prevent review-driven scope expansion and long
implementation/correction loops:

1. **One issue owns one fachlich coherent contract.**
   Define one behavioral or scientific contract that can be implemented and verified as
   a unit. If the issue needs several independently provable contracts, split it or make
   it a sub-epic with child issues.

2. **Separate contract definition, data migration, and consumer adoption.**
   Defining a schema/API, migrating existing fixtures/data, updating all consumers, and
   removing compatibility fallbacks are different verification boundaries. Do not bundle
   them into one implementation issue unless they are genuinely inseparable and the issue
   names the exact combined proof obligation.

3. **Do not use open-ended negative acceptance criteria.**
   Requirements such as "no hidden defaults", "all ambiguity removed", or "fully
   equivalent" are not finite unless the issue enumerates the concrete defaults,
   ambiguities, or fields in scope. Treat newly discovered semantics outside that list as
   follow-up work unless they invalidate the current issue's stated claim.

4. **Make normative references executable and unambiguous.**
   When parity with FLEXPART or another oracle is required, state exactly what counts as
   the normative reference: pinned revision, routine/binary/artifact, invocation path,
   inputs, and comparison. A reimplementation of the same equations is not an independent
   oracle unless the issue explicitly says that it is sufficient.

5. **Specify downstream handoff surfaces concretely.**
   Avoid wording such as "usable by #N" without defining what #N receives. Name the
   required API/artifact fields, ownership of interpolation/conversion/validation,
   mutability/lifetime expectations where relevant, and fail-closed behavior. Downstream
   code should not need to reconstruct semantics that this issue owns.

6. **Resolve scientific or architectural unknowns before implementation.**
   If a required conversion, reference behavior, data provenance, or oracle semantics are
   not independently known, create a prerequisite research/decision/oracle issue first.
   The implementation issue may explicitly fail closed on the unresolved path rather than
   inventing behavior during coding.

7. **Give implementation agents an explicit stop rule.**
   If implementation discovers that satisfying the issue would require a new
   physics-relevant semantic, a previously unnamed runtime consumer, a new external data
   source/reference, or ownership of another issue's contract, stop expanding the current
   scope. Record the dependency or create a follow-up issue. Expand the current issue only
   when the newly discovered work is necessary to make its original claim correct.

These rules favor **decision and proof boundaries** over line-count or component boundaries.
A small diff can still contain several independent claims; a larger diff can be acceptable
when it proves one tightly bounded contract.

### Every acceptance criterion needs a proof obligation

For each acceptance criterion, define how completion is demonstrated. Prefer an explicit
mapping of:

`requirement -> implementation surface -> test/check -> required artifact/result`

Avoid vague criteria such as "reproducible", "equivalent", "validated", "works in CI",
or "parity achieved" unless the issue also states exactly what evidence makes that claim true.

Examples:

- "Equivalent inputs" must identify the canonical source of truth, required unit conversions,
  normalized fields to compare, and a fail-closed equality/audit check.
- "Reproducible oracle build" must state pinned revisions/environment, required hashes and
  the postcondition that the oracle checkout remains clean after build/run.
- "Workflow succeeds" must state which missing/stale artifacts or failed subprocesses make
  the workflow exit non-zero.
- "Scientific parity" must name the production path, cases/ensembles, metrics, thresholds,
  uncertainty treatment, and raw evidence required for the verdict.

### Test the production path when the claim is about production behavior

An isolated kernel/helper test is not evidence for end-to-end production-path behavior.
Issues and PRs must state whether evidence is:

- analytical/unit-level;
- isolated kernel-level;
- production-path integration;
- paired FLEXPART 11.2 oracle validation;
- observational validation.

Do not substitute a lower validation level for a higher one unless the issue explicitly
allows it.

### Fail closed

Validation, CI, comparison, and provenance workflows must never turn missing prerequisites,
skipped execution, absent adapters, absent oracle outputs, stale artifacts, decoder failures,
or incomplete metrics into a successful result. Candidate-only execution may exist as an
explicit mode, but it must not be reported as paired validation.

### Define artifact and provenance contracts explicitly

If an issue depends on generated files or manifests, enumerate the required consumed inputs
and produced outputs. For scientific comparisons, this normally includes the case/config
source, derived oracle/candidate inputs, meteorology, executable/revision identity, seeds,
adapter provenance, raw outputs, decoded outputs, comparison report, and hashes where
reproducibility requires them.

### Keep PRs aligned with issue boundaries

A PR should normally satisfy one atomic issue or one clearly stated slice of a sub-epic.
Do not claim completion of adjacent scientific or infrastructure issues merely because the
same branch contains partial work for them. If review reveals a separate independently
verifiable problem, prefer a follow-up issue/PR rather than silently expanding scope.

---

## Testing Requirements

### What Must Be Tested

1. **Physics/GPU calculations**: validate GPU results against the authoritative analytical or
   pinned FLEXPART oracle owned by the relevant issue. A separate CPU implementation is optional
   unless the issue explicitly requires it.
2. **Interpolation**: validate the supported GPU interpolation production path against the pinned
   FLEXPART interpolation oracle/fixtures and issue-specific boundary cases.
3. **Turbulence (Hanna)**: verify sigma_u, sigma_v, sigma_w, TL against published
   tables for stable/neutral/unstable conditions.
4. **Particle conservation**: total particle mass must be conserved within the tolerance defined
   by the owning issue/GPU contract when deposition is disabled.
5. **GPU execution proof**: GPU issues must prove both numerical correctness and actual device
   execution. CPU/GPU comparison may be used diagnostically during migration but is not a
   substitute for authoritative oracle validation.

### Test Organization

```
tests/
├── unit/              # Pure function tests (interpolation, Hanna, RNG)
├── integration/       # Multi-step tests (advection + turbulence pipeline)
└── validation/        # Comparison against FLEXPART Fortran reference output

benches/               # Performance benchmarks (criterion) — at crate root, not under tests/
└── advection.rs
```

### Test Naming

- `test_{module}_{scenario}_{expected}` e.g. `test_hanna_stable_sigma_w_matches_table`
- Benchmark names: `bench_{kernel}_{particle_count}` e.g. `bench_advection_1M`

---

## Git & Collaboration

- **Commits**: imperative mood, concise subject line. Body references the Fortran
  source or scientific paper when relevant.
- **Commit language policy**: commit subject and body must be written in English.
  If a non-English commit message is discovered in local history, rewrite it to
  English before sharing the branch.
- **Branches**: `feat/`, `fix/`, `refactor/`, `bench/`, `docs/` prefixes.
- **PR descriptions**: state what Fortran routine is being ported and how validation
  was performed.

---

## Multi-Agent Workflow

### Model requirement

All sub-agents **must** use the **most capable model available**. This project
involves scientific computing (atmospheric physics, GPU kernel programming,
Fortran→Rust translation) that requires strong reasoning capabilities. Lighter
or faster models may only be used for trivial tasks (formatting, file moves,
renaming).

### Per-task protocol

1. Treat current injected instructions as read, and apply the matching workflow skill
   from **Required Agent Workflows** before starting the task.
2. For any GPU implementation, modification, composition, or review task, read and obey
   `docs/GPU_CONTRACT.md` before touching GPU code.
3. When creating or refining issues, follow **Issue Definition & Task Slicing** above before implementation starts.
4. For benchmarking/performance tasks, read `docs/benchmarks.md` first and follow
   its methodology (scenario sizing, warm-up/sample settings, and GPU/CPU recipe separation).
5. Read the referenced Fortran source to understand the algorithm being ported.
6. Write tests before or alongside the implementation (not after).
7. Once implementation is stable, run `cargo fmt --all -- --check`, `cargo clippy`, the
   affected tests and the tests that CI does not run ([who runs what](docs/agent-validation.md#who-runs-what))
   for code changes, plus the issue-owned validation gates. For a strictly
   instruction/documentation-only diff, verify links, skill manifests, rule preservation,
   and diff scope instead; explain omitted Cargo/oracle runs in the PR. This exception
   does not apply to scripts, workflows, fixtures, build settings, or executable behavior.
8. Document any deviation from the Fortran reference in `docs/scientific-changelog.md`.
