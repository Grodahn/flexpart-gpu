# FLEXPART 11.2 regression campaign: closing report (#326)

As of 2026-12-22, candidate `f3c5452`. Machine-readable result:
[consolidation.json](consolidation.json).

## Result

- **Coverage is complete.** All 113 families of the reference inventory are
  accounted for: 66 are covered by the ten packages, 44 are superseded by an
  11.2 successor and 3 are historical only. The 518 rows cover all 425 pairs of
  family and consumer.
- **The scientific status stays NONPASSING.** 394 rows PASS, 8 FAIL, 99 are
  BLOCKED and 17 are OUT_OF_SCOPE.
- **No remaining FAIL is attributed to the migration.** The 3 numerical ones are
  identical against 11.1 and 11.2. The 5 crashes happen without a comparison
  against FLEXPART; 3 of them were not tried on an older revision. BLOCKED rows
  have no valid comparison, so they neither show nor exclude a regression.
- **Every remaining problem has an open issue.** One was missing and is now
  [#409](https://github.com/Grodahn/flexpart-gpu/issues/409).

This report is not a parity claim and not an M1 acceptance. The M1 verdict stays
`NOT_ACCEPTED`. No tolerance, physics, fixture or default selection changed, and
FLEXPART was not run.

## Scope

The report covers the 11.2 references of the Jammy environment (Ubuntu 22.04,
ecCodes 2.24.2). The modern environment `resolute-eccodes-2.34.1` is not part of
it; #360 and #361 decide its effects. #316 stays open, and 11.1 stays the default
until #327.

## Repeated checks

The checks ran on Windows 11 at `f3c5452`, which contains all four fixes. The
runs are in [evidence-326/runs.json](evidence-326/runs.json).

| Fix | Repeated check | Result |
| --- | --- | --- |
| #380 (PR #393) | `test_generate_fortran_fixtures.py` | 121 tests pass. The recorded runs had 110 tests with 10 failures and 2 errors |
| #391 (PR #401) | Same suite and `cargo test --lib validation::case` | The upper-boundary tests pass in Python and Rust; 131 Rust tests pass |
| #404 (PR #407) | Same two suites | Both validators and the release manager agree on the shared table of origins |
| #403 (PR #406) | Inventory lock, its controls and the benchmark suite | The indirect consumer is declared, and its removal is rejected |

Six rows change from FAIL to PASS, all for the fixture-generator suite: two in
#376 and four in #385. The other 17 rows that use a file touched by these fixes
keep their verdict. The package files are unchanged and still show the recorded
FAIL; the consolidation holds both verdicts.

Other merged changes touched 24 further consumers after their evidence was
recorded. For 13 of them the offline suites were repeated and pass. For 11 the
recorded evidence is kept, with a reason for each in `later_consumer_changes`.
No GPU run was repeated. In particular, the `corpus-run` ensembles and the #270
forward replay keep their recorded revision.

## Remaining FAIL rows

| Rows | Problem | Why it is not a migration regression | Owner |
| ---: | --- | --- | --- |
| 1 | 2 prepared shared-V points outside the policy | The 11.2 originals equal the 11.1 ones on every consumed surface, and the counts against 11.1 are identical | #312 |
| 2 | W slope correction (100, 90 and 54 points) and the resulting `INPUT_MISMATCH` | Same | #313 |
| 1 | Crash of the serial library test process | Unchanged `main` crashes as well | #347 |
| 3 | WARP crash of the deposition boundary test | Unchanged `main` crashes in mode 0-0; the other two modes were not tried there | #348 |
| 1 | `corpus-run` crash in the second realization | The process reads no FLEXPART original. It was seen once, and the cause is unknown | #409 |

## Remaining BLOCKED rows

- **Known existing problems (8 rows).** Six concern the undecided ETEX release
  mass, 340000 against 340 kg (#392). Two concern WET-008, where the candidate
  runs without dry deposition and the original with it (#34). Both are already
  in the 11.1 cases.
- **Unqualified scope (91 rows).** An original, an admission, an acceptance rule
  or a production route is missing. The largest groups are the ETEX and restart
  references (#362, #363, #364), the CI and default routes that still select
  11.1 (#327), and real-file ingestion (#32).

## Corrected owners

For ten rows the recorded owner was closed or does not cover the problem. The
package files keep the recorded owner.

| Rows | Recorded | Now | Reason |
| ---: | --- | --- | --- |
| 1 | #321 | #327 | #321 is closed. It kept the ICON-EU time control as 11.1 evidence |
| 3 | #117 | #7, #64, #37 | #117 removes CPU meteorology code. The physics owners must prove the production path that `corpus-run` does not use yet |
| 2 | #327 | #57 | #57 owns repeated original runs |
| 3 | #327 | #60 | The 11.2 mode of `agent_validation.py` exists since #379. The stochastic path is missing |
| 1 | #347 | #409 | #347 covers only the serial library tests |

Of the 17 OUT_OF_SCOPE rows, 11 have an open owner, 4 are covered by rows of
another package and 2 are final decisions.

## Technical failures named by #326

| Issue | State |
| --- | --- |
| #305 | Closed. PR #341 restored the benchmark build |
| #306 | Open. The repaired test passes; the cause of the original mismatch is not attributed |
| #307 | Open. Parallel test processes can crash on Windows and on Linux. The campaign GPU runs were serial |

## Completion criteria of #326

| Requirement | Evidence |
| --- | --- |
| Bind reference | `check_regression_ledger.py` rejects mixed revisions, stale artifacts and 11.1 originals behind a PASS |
| Execute | Ten packages with run records, adapters and hashes per row |
| Triage | `triage` and `out_of_scope` list each nonpassing row once, with class, basis and owner |
| Aggregate | `check_regression_consolidation.py` recomputes coverage and counts; its negative controls run in CI |

These criteria concern coverage and triage. They are met although the scientific
status is NONPASSING.

## Reproduction

```bash
python scripts/check_regression_ledger.py
python scripts/check_regression_consolidation.py
python scripts/test_check_regression_consolidation.py
```

The consolidation locks the package files by hash. If a package or the inventory
coverage changes, update `consolidation.json` and refresh the tables with
`python scripts/check_regression_consolidation.py --write`. Owner states were
read from GitHub on 2026-12-22; the check does not query GitHub.

<!-- BEGIN GENERATED: scripts/check_regression_consolidation.py --write -->

### Verdicts by package

| Package | Rows | PASS | FAIL | BLOCKED | OUT_OF_SCOPE | FAIL recorded |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| #344 | 35 | 24 | 4 | 6 | 1 | 4 |
| #365 | 44 | 32 | 0 | 9 | 3 | 0 |
| #371 | 24 | 21 | 0 | 0 | 3 | 0 |
| #372 | 29 | 23 | 0 | 5 | 1 | 0 |
| #373 | 96 | 90 | 3 | 2 | 1 | 3 |
| #376 | 52 | 42 | 0 | 5 | 5 | 2 |
| #384 | 36 | 35 | 0 | 0 | 1 | 0 |
| #385 | 88 | 65 | 1 | 22 | 0 | 5 |
| #386 | 72 | 58 | 0 | 12 | 2 | 0 |
| #397 | 42 | 4 | 0 | 38 | 0 | 0 |
| **Total** | 518 | 394 | 8 | 99 | 17 | 14 |

### Open owners

| Owner | FAIL | BLOCKED | OUT_OF_SCOPE | Class of FAIL/BLOCKED | Next step |
| --- | ---: | ---: | ---: | --- | --- |
| #7 | 0 | 3 | 0 | UNQUALIFIED_SCOPE | Establish WIND input equivalence, then score horizontal transport on the production path. |
| #19 | 0 | 1 | 0 | UNQUALIFIED_SCOPE | Decide the scope of candidate restart. |
| #32 | 0 | 10 | 1 | UNQUALIFIED_SCOPE | Add admitted decoders and vertical-motion preprocessing for real files. |
| #33 | 0 | 1 | 0 | UNQUALIFIED_SCOPE | Provide wet-deposition rates from canonical meteorology. |
| #34 | 0 | 2 | 0 | KNOWN_EXISTING_PROBLEM | Align the WET-008 species physics and integrate wet deposition. |
| #36 | 0 | 1 | 0 | UNQUALIFIED_SCOPE | Port the dry-deposition resistance and tables with the corrected 11.2 values. |
| #37 | 0 | 5 | 0 | UNQUALIFIED_SCOPE | Integrate settling and dry deposition; establish DRY-007 input equivalence. |
| #44 | 0 | 4 | 0 | UNQUALIFIED_SCOPE | Establish ETEX input equivalence, then compare with observations. |
| #57 | 0 | 2 | 0 | UNQUALIFIED_SCOPE | Run and retain repeated 11.2 originals under the #49 criterion. |
| #58 | 0 | 3 | 0 | UNQUALIFIED_SCOPE | Define and compute ensemble statistics. |
| #59 | 0 | 1 | 0 | UNQUALIFIED_SCOPE | Version an acceptance gate for the paired deterministic case. |
| #60 | 0 | 3 | 0 | UNQUALIFIED_SCOPE | Provide the paired stochastic path for registered successors. |
| #64 | 0 | 2 | 0 | UNQUALIFIED_SCOPE | Prove PBL vertical transport on the production path. |
| #151 | 0 | 1 | 0 | UNQUALIFIED_SCOPE | Establish input equivalence for the PBL cases. |
| #212 | 0 | 2 | 0 | UNQUALIFIED_SCOPE | Decide the numpf=3 timestamp alignment for the 11.2 pin. |
| #240 | 0 | 1 | 0 | UNQUALIFIED_SCOPE | Admit ICON-EU component precipitation. |
| #243 | 0 | 1 | 0 | UNQUALIFIED_SCOPE | Derive runtime heights from the HHL coordinate. |
| #292 | 0 | 2 | 0 | UNQUALIFIED_SCOPE | Preregister a trajectory tolerance. |
| #303 | 0 | 2 | 0 | UNQUALIFIED_SCOPE | Implement the GPU point-value reconstruction. |
| #306 | 0 | 0 | 1 | - | Record the original mismatch and its first differing operation. |
| #312 | 1 | 0 | 0 | KNOWN_EXISTING_PROBLEM | Attribute the two remaining shared-V points. |
| #313 | 2 | 0 | 0 | KNOWN_EXISTING_PROBLEM | Attribute the W slope-correction exceedances. |
| #327 | 0 | 17 | 9 | UNQUALIFIED_SCOPE | Activate 11.2 in CI and default routes; classify the historical producers. |
| #345 | 0 | 1 | 0 | UNQUALIFIED_SCOPE | Define mass accounting when a deposited slot is reused. |
| #347 | 1 | 0 | 0 | KNOWN_EXISTING_PROBLEM | Attribute the serial library test crash. |
| #348 | 3 | 0 | 0 | KNOWN_EXISTING_PROBLEM | Attribute the WARP crash of the deposition test. |
| #357 | 0 | 1 | 0 | UNQUALIFIED_SCOPE | Execute the remaining GRIB2 CP classes. |
| #362 | 0 | 3 | 0 | UNQUALIFIED_SCOPE | Qualify or reject the seed instrument for the ETEX release. |
| #363 | 0 | 19 | 0 | UNQUALIFIED_SCOPE | Generate the ETEX 11.2 original once #362 admits a seed; #392 decides the mass unit. |
| #364 | 0 | 5 | 0 | UNQUALIFIED_SCOPE | Decide the admission of RESTART-010. |
| #392 | 0 | 6 | 0 | KNOWN_EXISTING_PROBLEM | Decide the native ETEX release mass unit. |
| #409 | 1 | 0 | 0 | KNOWN_EXISTING_PROBLEM | Reproduce and attribute the multi-realization crash. |

### Coverage of the reference inventory

| Family | Status | Package | Consumers | Rows | PASS | FAIL | BLOCKED | OUT_OF_SCOPE |
| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| M1-CASE-277 | SUPERSEDED by M1-CASE-277-V2 | - | - | - | - | - | - | - |
| M1-CASE-277-V2 | COVERED | #373 | 14 | 14 | 14 | 0 | 0 | 0 |
| M1-SOURCE-ERA5 | COVERED | #373 | 21 | 21 | 21 | 0 | 0 | 0 |
| M1-ETAW-264 | SUPERSEDED by M1-ETAW-264-V2 | - | - | - | - | - | - | - |
| M1-ETAW-264-V2 | COVERED | #373 | 5 | 5 | 5 | 0 | 0 | 0 |
| M1-READER-266 | SUPERSEDED by M1-READER-266-V2 | - | - | - | - | - | - | - |
| M1-READER-266-V2 | COVERED | #373 | 7 | 7 | 6 | 0 | 0 | 1 |
| M1-INIT-272 | SUPERSEDED by M1-INIT-272-V2 | - | - | - | - | - | - | - |
| M1-INIT-272-V2 | COVERED | #373 | 1 | 1 | 1 | 0 | 0 | 0 |
| M1-GEOM-293-ORIG | SUPERSEDED by M1-GEOM-293-ORIG-V2 | - | - | - | - | - | - | - |
| M1-GEOM-293-ORIG-V2 | COVERED | #373 | 1 | 1 | 1 | 0 | 0 | 0 |
| M1-WIND-294-ORIG | SUPERSEDED by M1-WIND-294-ORIG-V2 | - | - | - | - | - | - | - |
| M1-WIND-294-ORIG-V2 | COVERED | #373 | 0 | 1 | 1 | 0 | 0 | 0 |
| M1-ATTR-311 | SUPERSEDED by M1-ATTR-311-V2 | - | - | - | - | - | - | - |
| M1-ATTR-311-V2 | COVERED | #373 | 2 | 2 | 2 | 0 | 0 | 0 |
| M1-PETT-270-ORIG | SUPERSEDED by M1-PETT-270-ORIG-V2 | - | - | - | - | - | - | - |
| M1-PETT-270-ORIG-V2 | COVERED | #373 | 3 | 3 | 3 | 0 | 0 | 0 |
| M1-TRAJ-280 | SUPERSEDED by M1-TRAJ-280-V2 | - | - | - | - | - | - | - |
| M1-TRAJ-280-V2 | COVERED | #373 | 5 | 7 | 6 | 0 | 1 | 0 |
| M1-PETX-284-ORIG | SUPERSEDED by M1-PETX-284-ORIG-V2 | - | - | - | - | - | - | - |
| M1-PETX-284-ORIG-V2 | COVERED | #373 | 3 | 4 | 4 | 0 | 0 | 0 |
| M1-DEV-270 | SUPERSEDED by M1-DEV-270-V2 | - | - | - | - | - | - | - |
| M1-DEV-272 | SUPERSEDED by M1-DEV-272-V2 | - | - | - | - | - | - | - |
| M1-DEV-281 | SUPERSEDED by M1-DEV-281-V2 | - | - | - | - | - | - | - |
| M1-DEV-286 | SUPERSEDED by M1-DEV-286-V2 | - | - | - | - | - | - | - |
| M1-PAIRED-288 | SUPERSEDED by M1-PAIRED-288-V2 | - | - | - | - | - | - | - |
| M1-IEQ-291 | SUPERSEDED by M1-IEQ-291-V2 | - | - | - | - | - | - | - |
| M1-GEOM-293-CMP | SUPERSEDED by M1-GEOM-293-CMP-V2 | - | - | - | - | - | - | - |
| M1-WIND-294-CMP | SUPERSEDED by M1-WIND-294-CMP-V2 | - | - | - | - | - | - | - |
| M1-FLP-314 | HISTORICAL_ONLY | - | - | - | - | - | - | - |
| MET-INTERP-071 | SUPERSEDED by MET-INTERP-071-V2 | - | - | - | - | - | - | - |
| MET-INTERP-071-V2 | COVERED | #365 | 27 | 27 | 21 | 0 | 4 | 2 |
| MET-ACC-075 | SUPERSEDED by MET-ACC-075-V2 | - | - | - | - | - | - | - |
| MET-ACC-075-V2 | COVERED | #365 | 3 | 3 | 3 | 0 | 0 | 0 |
| MET-WPROD-080 | SUPERSEDED by MET-WPROD-080-V2 | - | - | - | - | - | - | - |
| MET-WPROD-080-V2 | COVERED | #365 | 9 | 11 | 6 | 0 | 4 | 1 |
| MET-ERA5-OMEGA-257 | SUPERSEDED by MET-ERA5-OMEGA-257-V2 | - | - | - | - | - | - | - |
| MET-ERA5-OMEGA-257-V2 | COVERED | #365 | 2 | 3 | 2 | 0 | 1 | 0 |
| MET-ERA5-NATIVE-237 | COVERED | #386 | 11 | 15 | 12 | 0 | 2 | 1 |
| VERT-CALC-ETADOT | COVERED | #386 | 1 | 3 | 3 | 0 | 0 | 0 |
| MET-SHH-118 | SUPERSEDED by MET-SHH-118-V2 | - | - | - | - | - | - | - |
| MET-SHH-118-V2 | COVERED | #371 | 13 | 13 | 11 | 0 | 0 | 2 |
| MET-INTW-186 | SUPERSEDED by MET-INTW-186-V2 | - | - | - | - | - | - | - |
| MET-INTW-186-V2 | COVERED | #371 | 7 | 7 | 6 | 0 | 0 | 1 |
| MET-SFLUX-120 | SUPERSEDED by MET-SFLUX-120-V2 | - | - | - | - | - | - | - |
| MET-SFLUX-120-V2 | COVERED | #371 | 4 | 4 | 4 | 0 | 0 | 0 |
| MET-PRECIP-MAP-202 | SUPERSEDED by MET-PRECIP-MAP-202-V2 | - | - | - | - | - | - | - |
| MET-PRECIP-MAP-202-V2 | COVERED | #372 | 4 | 4 | 4 | 0 | 0 | 0 |
| MET-DARAIN-207 | COVERED | #372 | 8 | 8 | 8 | 0 | 0 | 0 |
| MET-PRECIP-TIME-119 | SUPERSEDED by MET-PRECIP-TIME-119-V2 | - | - | - | - | - | - | - |
| MET-PRECIP-TIME-119-V2 | COVERED | #372 | 3 | 7 | 4 | 0 | 2 | 1 |
| MET-CP-211 | SUPERSEDED by MET-CP-211-V2 | - | - | - | - | - | - | - |
| MET-CP-211-V2 | COVERED | #372 | 1 | 4 | 2 | 0 | 2 | 0 |
| MET-RRINT-212 | COVERED | #372 | 0 | 1 | 0 | 0 | 1 | 0 |
| MET-GRIBPACK-216 | COVERED | #372 | 5 | 5 | 5 | 0 | 0 | 0 |
| ICON-AUDIT-230 | COVERED | #386 | 10 | 12 | 11 | 0 | 1 | 0 |
| ICON-VERT-231 | COVERED | #386 | 6 | 9 | 8 | 0 | 1 | 0 |
| ICON-PRECIP-232 | COVERED | #386 | 1 | 3 | 2 | 0 | 1 | 0 |
| ICON-FLUX-233 | COVERED | #386 | 4 | 6 | 5 | 0 | 1 | 0 |
| ICON-W-234 | COVERED | #386 | 0 | 3 | 2 | 0 | 1 | 0 |
| ICON-PTIME-235 | COVERED | #386 | 0 | 4 | 2 | 0 | 1 | 1 |
| ICON-PIFC-242 | COVERED | #386 | 1 | 3 | 2 | 0 | 1 | 0 |
| ICON-FLUXPT-244 | COVERED | #386 | 2 | 5 | 4 | 0 | 1 | 0 |
| ICON-CDO-302 | COVERED | #386 | 3 | 5 | 4 | 0 | 1 | 0 |
| IFS-OPEN-238 | COVERED | #386 | 2 | 4 | 3 | 0 | 1 | 0 |
| MET-SYNTH-ANALYTICAL | COVERED | #384 | 33 | 36 | 35 | 0 | 0 | 1 |
| PHYS-SETTLING-035 | SUPERSEDED by PHYS-SETTLING-035-V2 | - | - | - | - | - | - | - |
| PHYS-TOP-180 | SUPERSEDED by PHYS-TOP-180-V3 | - | - | - | - | - | - | - |
| PHYS-TOP-213 | SUPERSEDED by PHYS-TOP-213-V3 | - | - | - | - | - | - | - |
| PHYS-STOP-203 | SUPERSEDED by PHYS-STOP-203-V2 | - | - | - | - | - | - | - |
| PHYS-PREC-204 | SUPERSEDED by PHYS-PREC-204-V2 | - | - | - | - | - | - | - |
| PHYS-LEDGER-038 | SUPERSEDED by PHYS-LEDGER-038-V2 | - | - | - | - | - | - | - |
| PHYS-LEDGER-ANALYTICAL | COVERED | #344 | 2 | 2 | 2 | 0 | 0 | 0 |
| PHYS-DEPO-INV-114 | SUPERSEDED by PHYS-DEPO-INV-114-V2 | - | - | - | - | - | - | - |
| STOCH-IDENTITY-050 | SUPERSEDED by STOCH-IDENTITY-050-V2 | - | - | - | - | - | - | - |
| STOCH-IDENTITY-050-V2 | COVERED | #385 | 11 | 11 | 11 | 0 | 0 | 0 |
| CORPUS-REPEAT-009 | SUPERSEDED by CORPUS-REPEAT-009-V2 | - | - | - | - | - | - | - |
| CORPUS-REPEAT-009-V2 | COVERED | #385 | 13 | 13 | 12 | 0 | 1 | 0 |
| CORPUS-ADV-001 | SUPERSEDED by CORPUS-ADV-001-V2 | - | - | - | - | - | - | - |
| CORPUS-ADV-001-V2 | COVERED | #376 | 35 | 36 | 28 | 0 | 5 | 3 |
| CORPUS-WIND-002-003 | SUPERSEDED by CORPUS-WIND-002-003-V2 | - | - | - | - | - | - | - |
| CORPUS-WIND-002-003-V2 | COVERED | #385 | 30 | 34 | 27 | 1 | 6 | 0 |
| CORPUS-PBL-004-006 | SUPERSEDED by CORPUS-PBL-004-006-V2 | - | - | - | - | - | - | - |
| CORPUS-PBL-004-006-V2 | COVERED | #385 | 8 | 12 | 6 | 0 | 6 | 0 |
| CORPUS-DEPO-007-008 | SUPERSEDED by CORPUS-DEPO-007-008-V2 | - | - | - | - | - | - | - |
| CORPUS-DEPO-007-008-V2 | COVERED | #385 | 13 | 18 | 9 | 0 | 9 | 0 |
| CORPUS-RESTART-010 | COVERED | #397 | 5 | 6 | 0 | 0 | 6 | 0 |
| CORPUS-MASS-PROOF | SUPERSEDED by CORPUS-MASS-PROOF-V2 | - | - | - | - | - | - | - |
| CORPUS-MASS-PROOF-V2 | COVERED | #376 | 2 | 2 | 2 | 0 | 0 | 0 |
| CORPUS-SPECIES | SUPERSEDED by CORPUS-SPECIES-V2 | - | - | - | - | - | - | - |
| CORPUS-SPECIES-V2 | COVERED | #376 | 3 | 4 | 3 | 0 | 0 | 1 |
| CORPUS-SYNTH-GRIB | COVERED | #376 | 7 | 7 | 7 | 0 | 0 | 0 |
| CORPUS-ETEX-MINI-013 | COVERED | #397 | 25 | 30 | 0 | 0 | 30 | 0 |
| ETEX-OBS | COVERED | #397 | 4 | 6 | 4 | 0 | 2 | 0 |
| BENCH-EARLY-V2 | SUPERSEDED by BENCH-EARLY-V2-FP112 | - | - | - | - | - | - | - |
| BENCH-EARLY-V2-FP112 | COVERED | #376 | 3 | 3 | 2 | 0 | 0 | 1 |
| BENCH-EARLY-HIST | HISTORICAL_ONLY | - | - | - | - | - | - | - |
| BENCH-LEGACY-HIST | HISTORICAL_ONLY | - | - | - | - | - | - | - |
| PHYS-SETTLING-035-V2 | COVERED | #344 | 4 | 6 | 5 | 0 | 1 | 0 |
| PHYS-TOP-180-V3 | COVERED | #344 | 3 | 7 | 5 | 1 | 0 | 1 |
| PHYS-TOP-213-V3 | COVERED | #344 | 3 | 5 | 5 | 0 | 0 | 0 |
| PHYS-STOP-203-V2 | COVERED | #344 | 1 | 2 | 1 | 0 | 1 | 0 |
| PHYS-PREC-204-V2 | COVERED | #373 | 0 | 1 | 1 | 0 | 0 | 0 |
| PHYS-LEDGER-038-V2 | COVERED | #344 | 1 | 3 | 2 | 0 | 1 | 0 |
| PHYS-DEPO-INV-114-V2 | COVERED | #344 | 1 | 10 | 4 | 3 | 3 | 0 |
| M1-DEV-270-V2 | COVERED | #373 | 0 | 1 | 1 | 0 | 0 | 0 |
| M1-DEV-272-V2 | COVERED | #373 | 3 | 3 | 3 | 0 | 0 | 0 |
| M1-DEV-281-V2 | COVERED | #373 | 2 | 2 | 2 | 0 | 0 | 0 |
| M1-DEV-286-V2 | COVERED | #373 | 3 | 4 | 4 | 0 | 0 | 0 |
| M1-GEOM-293-CMP-V2 | COVERED | #373 | 4 | 4 | 4 | 0 | 0 | 0 |
| M1-WIND-294-CMP-V2 | COVERED | #373 | 3 | 3 | 3 | 0 | 0 | 0 |
| M1-PAIRED-288-V2 | COVERED | #373 | 6 | 8 | 6 | 2 | 0 | 0 |
| M1-IEQ-291-V2 | COVERED | #373 | 2 | 4 | 2 | 1 | 1 | 0 |

<!-- END GENERATED -->
