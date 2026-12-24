# Upgrading the FLEXPART reference

Use this playbook only for an explicitly authorized upstream reference upgrade or
reference-environment migration. It is a workflow, not an additional scientific
contract. [Reference environment](reference-environment.md), [GPU contract](GPU_CONTRACT.md),
owning issues and the active reference selection remain authoritative.

## Lessons from 11.1 → 11.2

The migration was tracked in [#316](https://github.com/Grodahn/flexpart-gpu/issues/316),
the modern toolchain in [#354](https://github.com/Grodahn/flexpart-gpu/issues/354),
activation in [#327](https://github.com/Grodahn/flexpart-gpu/issues/327), and
legacy cleanup in [#429](https://github.com/Grodahn/flexpart-gpu/issues/429).
The pre-cleanup state is retained at
[9634d1b0](https://github.com/Grodahn/flexpart-gpu/tree/9634d1b08de0d4544953db4d21bc9520ac7339a1).
The migration accounted for 425 obligations without establishing full model parity.
The later M1 acceptance (#263/#446) covers five registered cases, not the entire
model. An upgrade is not a blanket scientific PASS.

Keep these boundaries: pin → pristine build → inventory → original evidence →
candidate regression → corrective issues → explicit cutover → legacy cleanup.
Do not start a parallel simulator, permanently support two active references,
or change all version strings mechanically.

## 1. Decision and migration tracker

- [ ] Obtain maintainer approval for an exact upstream release/tag/commit; record
  license, pristine source requirements, toolchain/preprocessor target and scope.
  Do not auto-select the latest tag.
- [ ] Freeze the current candidate/reference identities, admitted scopes,
  open findings, registration/acceptance artifacts and benchmark baselines.
- [ ] Create a migration tracking epic and finite child work packages following
  the issue-authoring skill. Distinguish source upgrade from toolchain or
  flex_extract changes; isolate independent claims. Prioritize current milestone
  dependencies without waiting for unrelated unsupported physics.

## 2. Source, build, and data environment

- [ ] Audit the actual selector, release pin, environment manifest, flex_extract
  pin, Docker recipes, image digests, compiler/flags, ecCodes definitions and
  native libraries, execution/OpenMP profile and cache identity.
  Current entry points are listed in [reference-environment.md](reference-environment.md)
  and under [reference/](../reference/). Adapt them rather than add another
  permanent execution path.
- [ ] Fetch and verify a clean exact upstream checkout, compile from a read-only
  source mount, and prove reproducible original execution with attributable
  build/run receipts. Test cold/reused cache, invalidation and mismatched identity
  rejection. Record unsupported build or provider routes rather than hide them.
- [ ] If compiler, ecCodes, definitions or producer changes, qualify actual
  affected data classes and preprocessor/reader routes independently; preserve
  GRIB packing, units, sign, timestamps, vertical geometry and input identity.
  Reuse #354/#357/#359/#360/#361 decisions and recipes where still applicable.
  Same upstream version does not imply same prepared weather.
- [ ] Reuse existing shared raw data in FLEXPART_DATA_ROOT by verified identity
  and follow [meteorological-data-storage.md](meteorological-data-storage.md).
  Keep derived artifacts scoped by source/environment/cache identity; do not
  duplicate large inputs for every worktree.

## 3. Impact inventory and source retrace

- [ ] Use [reference-inventory.json](reference-inventory.json),
  [reference-qualification.json](reference-qualification.json),
  [open-findings.json](open-findings.json), the
  [repository map](agent/repo-map.md) and [test map](agent/test-map.md).
  Enumerate finite reference families, producers, consumers, cases, schemas,
  source anchors, gates, receipts, hashes, scientific decisions and open owners.
- [ ] Classify each family: original routine/full executable, candidate paired
  evidence, analytical, independent provider or flex_extract-only, historical,
  blocked or unsupported. Identify which independent evidence needs a new
  admission check because an upstream consumer changed.
- [ ] Retrace relevant upstream routines and call paths. Use old/new source diff
  where it clarifies changed semantics, not as a substitute for new genuine
  original evidence or as a mandatory blanket scientific comparison.
  Distinguish unchanged behavior, changed arithmetic/order/units/boundaries,
  moved source anchors and newly unsupported behavior.
- [ ] Partition by independently verifiable domains (11.2 example: #319 inventory,
  #320 milestone-specific, #321 meteorology, #322 physics, #323 RNG, #324 corpus).
  Assign concrete owners and dependency order. Avoid duplicate regeneration.

## 4. Original evidence and input equivalence

- [ ] Reproduce admitted reference families using pristine original objects or
  the actual full executable, with attributable observation-only probes where
  required. Version raw/decoded artifacts, inputs, recipes and build/run identity.
  Use separately identified seeded instrumentation only under an approved
  stochastic contract; do not label it pristine.
- [ ] Prove deterministic repeatability and requalify stochastic identity,
  independent realization/seed semantics and applicable statistical tests.
  Original repeats are not automatically independent ensembles.
- [ ] Audit actual candidate/original inputs (#52/#53): normalized options,
  release inventory/timing/species, weather values, geometry, units, output
  windows, physics switches, precision and execution identities. Missing or
  mismatched evidence fails closed.
- [ ] Preserve previous reference values and accepted receipts under their
  original identity. Reuse an unchanged value only with new attributable
  reproduction/qualification evidence. Never generate oracle values from
  candidate outputs, edit expected results to make a test pass, or silently
  relabel historical evidence.

## 5. Candidate regression and corrective work

- [ ] Run existing admitted canonical production cases against the new genuine
  reference on required real device(s), using existing harnesses and scientific
  metrics. Include routine-level and integrated cases as required; software
  adapters are separately classified. Reuse the #325/#326 regression pattern.
- [ ] Record all PASS/FAIL/BLOCKED/OUT_OF_SCOPE rows with scope, exact inputs,
  executable/shader/adapter identity, raw evidence and an owner. Distinguish
  migration regressions, pre-existing discrepancies and unexecuted obligations.
- [ ] Split each actual scientific or technical discrepancy into a focused
  corrective issue; resolve unknown semantics first. Do not introduce new
  physics opportunistically or fit tolerances after seeing results.
- [ ] For registered scientific campaigns (e.g. #292/#445/#446), identify bound
  sources, input and budget applicability, and obtain explicit owner approval
  of new registration identity before running a newly registered verdict.
  Historical registrations/acceptance are immutable; unregistered regression
  does not replace them. Use separately identified performance baselines if
  benchmark workload or reference changes.

## 6. Local source references and structural alignment

The convention is in [AGENTS.md](../AGENTS.md#closeness-to-the-original): the file that owns an
algorithm names the original routine, its core and order, and the differences of the
candidate. There is no separate registry. The comments, the
[routine matrix](agent/reference-semantics-inventory.md#matrix) and the
[repository map](agent/repo-map.md) are the mapping.

**Find the references**

- [ ] List them: `git grep -nE '[A-Za-z0-9_]+\.f90' -- src`. The matrix gives the way back from
  an original routine to the candidate files. Which release an unversioned line means is
  defined under [source citations](reference-environment.md#source-citations).
- [ ] Separate the files bound by a registration first
  ([bindings](agent/reference-semantics-inventory.md#source-bindings)). A comment changes their
  hash too.

**Compare the originals, not the line numbers**

- [ ] For each cited block, compare the old and the new pristine text. Follow its callers and
  callees when the call order or an argument changed. Identical line numbers prove nothing.
- [ ] Sort each block into one of three groups:

| Original block | Action |
| --- | --- |
| Same text, other line, file or name | Update the anchor |
| Text changed, same result (for example `stop` to `error stop`) | Update the anchor and the description if it is affected |
| Formula, order, unit, limit or branch changed | Owning issue decides. Until then the comment states the new original and the open difference |

**Update the local description**

- [ ] Check the described core, order and units against the new text. Check every listed
  difference: it can disappear, change or be new. Never change a comment to hide a difference.
- [ ] Put a change of formulas or execution in its own issue with original evidence. A comment
  update is not a qualification.
- [ ] For a comment-only change, show that the source is identical without comments, or that the
  compiled shader modules are equal. Then run the tests of the domain from the
  [test map](agent/test-map.md).

**Handle the consequences**

- [ ] Bound files: collect anchor updates for the next owner-approved successor binding. Do not
  bypass a hash check and do not register again for comments alone.
- [ ] Fixtures, receipts and historical records keep the identity they were made with. New
  reference values need sections 4 and 5.
- [ ] When the last mention of a retired name leaves a file, remove its entry in
  [reference-inventory.json](reference-inventory.json); the check rejects stale entries.
- [ ] When all unbound files are done, update the source-citation rule and the matrix.
- [ ] Align structure only where it makes the code simpler. Fused kernels, memory layouts and
  device residency are no reason for a change.

Lessons from the 11.2 pass (#489): names of files that no pinned tree contains were a larger
problem than moved lines. A comment in the original can be outdated, so read the code. In
the unbound sources three cited blocks changed between 11.1 and 11.2, two of them in behaviour.

## 7. Explicit cutover and validation

- [ ] Before cutover, settle migration blockers for the intended admitted scope
  and explicitly retain unsupported/blocked owners. Request maintainer decision;
  successful execution alone is not acceptance.
- [ ] Activate the new pin in actual selectors, build/cache/probe/runner and
  validation/CI consumers; synchronize qualification, inventory, open findings,
  current docs and affected issue contracts. No mixed-version artifacts,
  stale selectors or unqualified PASS. Exercise negative controls.
- [ ] Use the current commands and gates in
  [reference-environment.md](reference-environment.md) and [ci-gates.md](ci-gates.md).
  Examples on the current checkout (review for the target version):
  `python scripts/oracle_reference.py`, `python scripts/check_original_fixtures.py`,
  `python scripts/reference_inventory.py`, `python scripts/check_agent_navigation.py`,
  `python scripts/gate_oracle.py originals`. Inspect changed inventory family
  hashes after intentional updates; do not regenerate locks blindly. Run
  affected real-device, corpus, manifest/registration and required CI gates.
- [ ] Record final commit, scope, qualification, unresolved findings, and
  historical baseline location. Do not close scientific milestone or full-parity
  claims merely because the reference upgrade succeeded.

## 8. Separate post-cutover cleanup

- [ ] Once cutover is verified, remove superseded selectors, builds, images,
  fixtures, workflows, compatibility routes and obsolete current docs from
  main in a separate reviewed cleanup (#429 pattern). Retain unique active
  dependencies and required provenance; immutable historical evidence stays
  accessible in Git. No history rewrite or permanent parallel legacy runner.
- [ ] Recheck reference inventory, retired-name dispositions, CI obligations,
  navigation, cache and original execution; prove no supported scientific
  route or required check was lost. Record exact exclusions and unexecuted checks.
- [ ] Close migration tracker with the evidence and update this playbook only
  with reusable lessons not already owned by another contract.

## Stop conditions

Stop or mark affected work BLOCKED when source/build identity is unavailable,
required input equivalence or original evidence is missing, a scientific
contract changes outside the owning issue, or approval of a new registration
is absent. Never use a different upstream version as an implicit substitute.
Do not file changes against the upstream repository from this workflow.
