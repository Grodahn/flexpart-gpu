# Qualification of `resolute-eccodes-2.34.1` for the 11.2 cutover (#361)

As of 2026-12-22. Machine-readable record: [qualification.json](qualification.json).

## Decision

**Qualified with restrictions.** `resolute-eccodes-2.34.1` is the admitted
reference environment for FLEXPART 11.2 and is handed over to
[#327](https://github.com/Grodahn/flexpart-gpu/issues/327). Only #327 changes the
default. This is a toolchain decision: it is no parity claim and no M1 acceptance.

The exact source, image, profile and executable identities are in `environment`,
all evidence with its hash in `receipts`.

## Evidence

| Question | Result | Source |
| --- | --- | --- |
| Are the 11.2 references still valid? | 45 of 66 active families reproduced or derived from reproduced ones, 17 independent of the environment, 4 open (below). The other 47 families are superseded or historical | [#360 matrix](../environment-impact-360/README.md) |
| Is the seed instrument admitted? | Yes, for the seven stochastic `-FP112` cases: 28 official runs and 5 rejected seeds. All 33 retained receipts and the 28 raw outputs were hashed again for this record | [#413 receipt](../../fixtures/corpus/proofs/corpus-environment-413-v1/report.json) |
| Do the images and the original run on GitHub? | Yes. [Run 51114602074](https://github.com/Grodahn/flexpart-gpu/actions/runs/51114602074) used the same Git tree as `main` at `0b2ad34` and equals the committed evidence. Both falsified digests ended red | [retained comparison](ci-comparison.json) |
| Do M1 and MET-C still need Jammy? | No | [#415 receipt](../environment-impact-360/recipes-415.json) |
| Must a GPU comparison be repeated? | No. The consumed original bytes, `src`, `benches` and the Cargo files are unchanged since the consolidation | [#326 consolidation](../regression-326/consolidation.md) |

GitHub Actions executes the build, `ADV-ANA-001` and the `darain` route. All other
modern executions, including the seed instrument, come from one workstation.

Eight consumer files of the ledger changed after the consolidation. The changes
concern original runners, receipts, test discovery and a line-ending rule, not a
candidate calculation. Their offline checks were repeated and pass.

## Input classes

A class is admitted only for the exact producer and reader. Every other pair is
rejected, and no conversion makes a rejected class valid (#32, #346).

| flex_extract 7.1.2 output | Decision | Limit or reason |
| --- | --- | --- |
| GRIB1 | accepted | The #211 classes |
| GRIB2, written and read with ecCodes 2.34.1 | accepted | LSP, CP, SD and TCC of class `od` |
| The same for class `EA`, `RRINT 0` | accepted | Only the 21 observed fields. Cloud water is not verified |
| GRIB2 written with ecCodes 2.24.2 | rejected | CP is 1000 times too large in the file |
| GRIB2 from 2.34.1 read with 2.24.2 | rejected | Mixed pair, the reader stops |
| GRIB2 with `RRINT 1` | blocked | The reader stops (#212) |
| Other ecCodes releases or producers | unresolved, rejected | Not executed as an original pair |

## Open obligations

These remain open in both environments. None becomes a PASS here.

| Family | State | Owner |
| --- | --- | --- |
| `MET-RRINT-212` | BLOCKED, no 11.2 original | #212 |
| `CORPUS-RESTART-010` | BLOCKED, no 11.2 original | #364 |
| `CORPUS-ETEX-MINI-013` | contract missing, no 11.2 original | #392, then #362 and #363 |
| `BENCH-EARLY-V2-FP112` | output unchanged, wall times are Jammy measurements | #199 |

The candidate regression stays **NONPASSING**: 394 PASS, 8 FAIL, 99 BLOCKED,
17 OUT_OF_SCOPE. No FAIL is attributed to the migration. BLOCKED rows have no
valid comparison, so they do not exclude a regression. The owners are in the
[consolidation](../regression-326/consolidation.md#open-owners), with one change:
#357 is closed, so #32 now owns its row on undecided GRIB2 classes.

## Handoff to #327

1. Select 11.2 with this environment as the default in the selector, `run-corpus`,
   the CI gates, the workflows and the cache configuration.
2. Resolve the 26 consolidation rows assigned to #327 (17 BLOCKED,
   9 OUT_OF_SCOPE).
3. Do not edit the [environment manifest](../../reference/environments/resolute-eccodes-2.34.1.json),
   although its `role` says "Not the default environment". The build, the #413
   admission and all run receipts bind its hash. The default belongs in the selector.
4. Decide which modern checks gate every pull request. `modern-oracle.yml` runs
   only for listed paths and on manual dispatch.

After the activation, a separate cleanup removes 11.1 and Jammy from the active
project, without permanent compatibility and without an archive. Compact
provenance that active 11.2 evidence reads stays.

## Check

```bash
python scripts/check_environment_qualification.py
python scripts/test_check_environment_qualification.py
```

The check is offline. It derives counts, open families, input classes and
identities from the locked receipts. A changed receipt therefore needs a new
decision here. The GitHub artifacts expire on 2027-03-22; the comparison is
retained in this directory.
