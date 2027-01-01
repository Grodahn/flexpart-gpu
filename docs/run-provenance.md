# Unified validation run provenance (issue #53)

Authoritative path binding every validation result to the exact execution
and immutable inputs/outputs that produced it:

`declared case/profile (#51) -> concrete execution instance -> immutable input/output bytes`

## Contract

- Schema: `schemas/run-manifest-v1.schema.json`
- Schema id: `flexpart-gpu.run-manifest`, version `1`.
- Library: `scripts/provenance/run_provenance.py` (standard library only).
- Regression: `scripts/provenance/test_run_provenance.py`.

The v1 envelope extends the existing #6 run-manifest/hash infrastructure
(`scripts/write_oracle_run_manifest.py`). Legacy top-level keys are
preserved byte-for-byte for compatibility; the v1 keys (`schema`,
`run_id`, `cases`, `candidate`, `oracle`, `runtime`, `executions`,
`artifacts`, `attribution`, `layout`) are the authoritative path. No
second provenance family exists: the writers delegate hashing,
execution-identity derivation and verification to the library.

Legacy manifests without a v1 `schema` envelope are never silently
reinterpreted. `load_manifest` + `is_v1_manifest` dispatch explicitly;
`migrate_legacy_manifest` refuses blind byte migration. Regenerate with
the v1 writers instead.

## Execution identity

Each concrete candidate/oracle execution, validation-pipeline execution and,
for ensembles, each realization receives its own stable identity:

`execution_id = sha256(canonical_json(binding))`

The binding contains only immutable inputs: schema id/version, role
(`candidate`/`oracle`/`validation`), case id, case-manifest SHA-256 and schema
version, realization (e.g. `seed_index` + Philox key/counter for
candidates, `requested_identity` + repetition for seedable oracle
  runs), candidate revision and content-derived build identity,
  candidate/oracle executable hashes, oracle revision/kind/profile/strategy,
  runtime/adapter identity and the normalized input/output artifact maps.

A candidate execution of a revised PBL case also holds `candidate_route`: execution path, registration, dataset, build and integration
([canonical-corpus-route.md](canonical-corpus-route.md#what-a-run-names)). It enters the identity only where it is present, so all earlier identities stay.

`run_id = sha256(canonical_json(sorted(execution_ids)))`.

Timestamps, pids, absolute working directories and other incidental
state are never identity inputs (`created_utc` is informational only).
`execution_run_dir(base, case_id, execution_id)` maps an identity to
`<base>/<case_id>/<short-id>/` where `short-id` is the first 16 hex
characters.

## Artifact layout

- Portable artifact keys are case-scoped relative paths
  (`<case_id>/<basename>`), never absolute paths and never bare
  basenames that collide across cases.
- Distinct source paths that normalize to the same portable key are rejected,
  even when their bytes have the same hash; normalization never silently
  collapses two artifacts.
- `artifacts.inputs` / `artifacts.outputs` exactly merge every execution's
  maps. Extra unowned entries and a shared key with two hashes are
  provenance errors.
- Corpus execution identities include every file consumed by the workflow:
  canonical cases, Fortran fixtures, meteorology, thresholds, corpus/oracle
  manifests, and the comparison report. These hashes are authoritative;
  similarly named legacy fields are compatibility metadata only.
- Writers use `ensure_non_overwriting_write`: byte-identical reruns are
  idempotent; a new run with a different `run_id` refuses to overwrite
  an existing manifest (`--output` must point at a new
  execution-identity directory).
- `verify_run_manifest` resolves portable keys against caller-supplied
  `search_roots` (candidate, oracle, meteo, case-fixture directories).
  Reports must additionally call `verify_artifact_set` with the exact
  consumed `(label, path, role)` list before calculating any verdict.
  Candidate, oracle and validation-pipeline coverage is role-scoped, so one
  producer's output cannot establish another producer's attribution.
- Oracle-manifest callers declare candidate, oracle and validation output
  files or directory roots explicitly. The most-specific nested root wins;
  ambiguous, unmatched and unowned outputs fail closed without filename
  heuristics.
- `verify_manifest_integrity` checks the manifest against its own
  recorded execution identities without touching disk. It re-derives each
  `execution_id` from the immutable binding and rejects run_id staleness,
  changed bindings, mutable summary mismatches, mixed candidate revisions,
  mixed oracle builds, pruned or unowned artifact maps, and an explicit
  INVALID state.

## Attribution states

- `VERIFIED`: every recorded input/output hash matches the bytes on
  disk with complete coverage. Only this state may back a scientific
  verdict.
- `PARTIAL`: machine-readable gaps in `attribution.missing` (e.g. no
  candidate revision, no executable hash, no runtime identity, an
  execution without input/output hashes, a consumed artifact without
  manifest coverage, a placeholder case binding). Never promoted to
  verified.
- `INVALID`: raised as `ProvenanceError` (fail-closed, never a
  verdict). Triggered by output substitution after manifest creation,
  changed inputs, mismatched candidate revisions, mismatched oracle
  identity/build, stale reuse under a new run (`run_id` mismatch),
  missing artifacts, duplicate artifact identities and hash mismatches.

## Verified execution selection (#108)

`verify_execution_artifacts` reuses the v1 verifiers for a particular producer
execution. The caller independently supplies the expected run ID, execution ID,
case ID, role, and exact artifacts as `label: (path, normalized key, direction)`
with direction `inputs` or `outputs`. The key must be scoped and match the
actual path relative to a supplied artifact root. The full manifest must verify
as `VERIFIED`, and every requested file must be covered by the appropriate map
of that one execution. Output ownership must resolve to exactly that execution.
Shared input bytes may occur in multiple executions, but each selected input
must be recorded by the intended execution itself. Selection uses the same
manifest snapshot and rejects stale or changed identities, incomplete coverage,
ambiguous ownership and changed bytes. It returns the run, execution, role,
case ID and case-manifest digest, plus the exact selected label/key/direction/
SHA-256 tuples from the existing maps. This is a projection, without a new
manifest schema. The caller must select the producer independently of evidence
being consumed.

### #52 input-equivalence reports

The existing unbound v1 report is still a declared-vs-resolved input diagnostic.
Its field verdicts and conversions are unchanged. The optional
`provenance_binding` member of the report schema identifies the verified
candidate and oracle execution and their exact inputs, including the case,
species contract, applicable candidate/oracle profile manifests, resolved
COMMAND, RELEASES, OUTGRID, SPECIES, METEO_ARGS and INPUT_DERIVATION. Registered
successors also verify their registry, predecessor case, reference selection
and reference manifest before applying the existing reference-successor rule.
A report with unestablished #53 provenance remains diagnostic.

To generate the bound report, provide the **producer** run manifest (created
before the report), an explicit selection JSON, and the actual paths and roots:

```text
python scripts/corpus/input_equivalence.py --case-file CASE.json --oracle-dir OPTIONS --run-manifest PRODUCERS.json --selection SELECTION.json --search-root ARTIFACT_ROOT --output BOUND.json
```

`SELECTION.json` is a caller argument, not a second provenance document. It has
five fields: `run_id`, `candidate_execution_id`, `oracle_execution_id`,
`candidate_keys` and `oracle_keys`. Each keys map has exactly the labels returned
by `input_equivalence.equivalence_input_paths(case_path, case, oracle_dir)` for
that role; values are the producer manifest's normalized input keys. Missing,
extra and wrong-direction entries are errors. The optional sixth field
`field_evidence` is the path of an [evidence record](input-field-evidence.md) (#673). The record
and its artifacts then belong to the required labels of both roles. A matching verified input set
preserves the existing field verdict, including mismatch and inconclusive
verdicts. A refused binding emits `INTEGRITY_ERROR`, omits a binding and exits
nonzero. `audit_corpus_inputs.py --case CASE --run-manifest PRODUCERS.json
--selection SELECTION.json --oracle-input-dir OPTIONS --equivalence-output BOUND.json`
provides the same verified report from the input audit (repeat `--search-root`
as needed).

The `corpus-seeds` evaluator requires `--run-manifest`, `--expected-run-id`,
`--input-equivalence-selection SELECTION.json`, `--input-equivalence-oracle-dir OPTIONS`
and `--require-input-equivalence BOUND.json` for v1 paired eligibility. It selects
the actual candidate and oracle execution identities from their consumed output
files, checks the independent input selection, and recomputes the bound
input-equivalence report before granting eligibility. Physical path hints in
the report are informational; select the relocated artifact paths explicitly.
Supply additional artifact roots with `--provenance-search-root`.
A report from another run or producer, an unbound diagnostic, or a report with
changed fields fails as `INPUT_EQUIVALENCE_INTEGRITY_ERROR`. One bound #52 report
covers one candidate/oracle execution pair; an ensemble consumer needs explicit
bindings for its distinct producer pairs. Legacy/no-manifest reports remain
unary diagnostics and cannot grant paired eligibility. The report is downstream
of the producer manifest, so its digest must not be added to that same
manifest's immutable producer binding (which would change `run_id`).

### #308 allocation receipt bridge

The host-only bridge is `verify_release_allocation_receipt` and the
`release_allocation_receipt.py` CLI. Given an independently selected producer
run and execution plus the three exact paths and keys, it verifies the two
inputs and one output and returns a JSON object with `binding` (the selected
#53 identities) and `receipt` (the existing five `ReleaseAllocationReceipt`
fields). A caller deserializes the receipt member into the Rust type only after
successful bridge execution. It then invokes `VerifiedReleaseAllocation::verify`
with independent authoritative inputs and the expected producer run and key.
See [release allocation](release-allocation.md#verified-consumption-308) for the
artifact bytes. #27 owns injection and artifact registration in that workflow.

### Retained original artifact root

The [#455 archive](research/retained-producer-455.md) materializes all 47
artifacts from the original `ADV-ANA-001-FP112` execution at their exact #53
keys. The original receipt travels with the archive and retains `PARTIAL`
paired attribution. The [#457 compact runner](agent-validation.md) binds the
candidate's concrete inputs before generating the report. The evaluation
recomputes the #536 validator context from its own selected producer and
archive. The oracle's archived species-migration receipt binds the candidate
contract to the actual historical SPECIES file through its recorded hashes.
The diagnostic comparator still uses its existing standalone input audit.

#### Admission of retained producer evidence (#536)

The December 17 producer resolved its reference through the selection registry.
Its `qualified_inputs` records the resulting release manifest and build receipt,
the actual Fortran options and meteorology, and the repository inputs used to
derive them. The current writer also records the environment manifest and image
lock. Both writers use the registry to resolve a reference before execution.
The current registry selects the active toolchain and has independent authority
for today's validation. It cannot be used as evidence of what a past producer
read.

For retained deterministic evidence, `retained_validator_context` checks all
archived hashes, the pristine source, the recorded executable and runtime
through the existing retained receipt checks, and exact equality with the
oracle execution selected from the consumed outputs. It audits the current
qualification and checks the successor against the active release. The current
qualification permits comparisons with a retained deterministic original. The
#360/#361 evidence behind this policy compares the admitted output fields after
the toolchain change. The archived build stays identified by its original
image, compiler, libraries and executable.

The returned context records the current selection, qualification, handoff and
successor registry digests alongside the retained receipt and execution IDs.
The #457 consumer recomputes it from independent inputs before accepting a
bound report. Future historical receipts need a verified producer artifact root
and explicit admission in the current handoff for their validation use. The #57
ensemble continues to verify its own current-environment member receipts with
the shared #53 contract.

## Oracle distinction

`oracle.kind` is `pristine-oracle` or `seedable-validation-oracle`,
reusing the #50 contract vocabulary (`reference/oracle-stochastic-identity-11.2-v1.json`). The two are never
collapsed: seedable runs additionally carry the `strategy`
(`flexpart-oracle-validation-seed-offset` v1) and the requested
identity; pristine runs must not carry one. The RNG-state mapping
itself stays owned by #50; provenance only records the identity.

An 11.2 original run records one pristine oracle
execution in the same v1 envelope. The input map hashes the selected pin,
build receipt and every staged input. The output map covers the runtime
profile, native outputs, process log and decoded summary. The
`execution_receipt` records the successful process exit, the executable
path, the qualified runtime and the two pristine source checks. The
oracle-only result carries `PARTIAL` paired attribution. See the
[reference environment](reference-environment.md#build-and-execution)
for the shared cache and execution paths.

## Case binding (#51)

`cases[]` references the canonical #51 case files (`case_id`,
`case_manifest_sha256`, `case_schema_version: 2`, `manifest_path`).
Case semantics, execution-profile references, stochastic intent and
expected artifact classes are referenced, never copied into a second
schema. Without `--case-manifest` the binding stays an explicit `PARTIAL` gap.

## Verification

Focused provenance/hash checks plus the smallest representative
workflow — no expensive oracle/model reruns:

- `python scripts/provenance/test_run_provenance.py` (regressions: valid
  verify, output substitution, input mutation, mixed revisions/builds,
  stale/missing/duplicate rejection, oracle-kind distinction, identity
  determinism, pruned-map rejection, manifest integrity, partial
  promotion, case-scoped consumed-set disambiguation).
- #108: `python scripts/corpus/test_input_equivalence.py`,
  `python scripts/corpus/test_audit_corpus_inputs.py`,
  `python scripts/evaluate/test_invariants.py`, `cargo test --test release_allocation`.
  The Rust test retains the synthetic producer manifest, exact three source/
  allocation artifacts and checked binding under
  `target/ci-gate/release-allocation/provenance-108/`.
- `python scripts/test_write_oracle_run_manifest_v1.py` (12 tests:
  synthetic case binding, strategy resolution, output partition).
- `python scripts/evaluate/test_evaluate.py` (42 tests, incl. v1
  manifest consumption: attribution, empty-artifact coverage, dirty
  candidate, tampered output, stale run_id).
- `python scripts/test_oracle_run_manifest.py` (oracle writer).
- Synthetic end-to-end writer check (see PR): focused corpus manifest
  for `ADV-ANA-001` verifies `VERIFIED`, then fails closed after output
  mutation.

`scripts/evaluate/evaluate_case.py` consumes v1 manifests through
`run_provenance.verify_artifact_set` (dispatched by explicit version
check; legacy manifests keep the legacy path). Reports verify consumed
artifacts before use; partial attribution is never promoted. The #54
deterministic-invariant gate then calls
`run_provenance.executions_for_artifact` to bind each realization to
exactly one execution record of its role (case id, case-manifest hash and
`seed_index` must agree); it adds no second verifier.

## Non-scope (owned elsewhere)

- #52: `INPUT_EQUIVALENT`, representation comparison, unit/sign
  semantics, meteorology-equivalence logic — never implemented here.
- #51: case semantics, execution-profile references, stochastic
  intent, expected artifact classes — referenced only.
- #57: the index of repeated and multi-identity originals
  ([oracle ensembles](oracle-ensembles.md)); it refers to these manifests.
- #56: the index of the candidate realizations
  ([candidate ensembles](candidate-ensembles.md)); it refers to these manifests.
- Scientific metrics/thresholds, ensemble aggregation and oracle
  execution redesign are out of scope.
