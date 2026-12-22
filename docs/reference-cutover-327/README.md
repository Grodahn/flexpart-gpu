# Default-reference cutover to FLEXPART 11.2 (#327)

As of 2026-12-22. Machine-readable record: [cutover.json](cutover.json).

FLEXPART 11.2 (`d511c8cf`) in the environment `resolute-eccodes-2.34.1` is the
default reference of the project. The basis is the
[#361 qualification](../environment-qualification-361/README.md). How to select a
reference is described in the
[reference environment](../reference-environment.md#reference-selection).

This is a change of defaults. It claims no parity, accepts no M1 result and
changes no physics, tolerance or fixture.

## Default routes

`default_routes` in the record lists every entry point that now resolves to 11.2
without a version or an environment. Routes marked `offline` are resolved by the
check below. Routes marked `ci` are executed by the per-PR workflows; `ci_runs`
names the runs.

The gate compiles the unmodified original once per pull request. That build must
equal the committed #358 receipt, and its routines must reproduce the committed
11.2 fixtures byte for byte. Candidate tests then use those fixtures, so no
consumer repeats an original build.

## Ledger rows

The [#326 consolidation](../regression-326/consolidation.md) assigned 26 rows to
#327. It stays unchanged; `ledger` in the record holds the outcome.

| Outcome | Rows | Meaning |
| --- | --- | --- |
| `RESOLVED` | 15 | The consumer runs on 11.2 by default |
| `RESOLVED_NOT_EXECUTED` | 2 | The cache audit is migrated, but its manual workflow has not run yet |
| `RETAINED_HISTORICAL` | 6 | An 11.1 producer or suite that only runs by its own name |
| `REASSIGNED` | 3 | Open work of another issue: ICON-EU time oracle (#32, two rows), 11.2 candidate timing (#199) |

A resolved row says that the route is active. The scientific state of the
corpus families stays `PENDING` in the gate report.

## Restrictions

`restrictions` lists what a user of the defaults has to know, and `open_families`
the obligations without an admitted 11.2 original. The candidate regression stays
nonpassing with the owners named in the consolidation.

## Remaining 11.1 and Jammy mentions

`legacy_references` lists every code, recipe and workflow file that still names the
old reference, with one reason per file. A new mention fails the check. The
separate cleanup can work through this list.

`ci-contract.json` lists the workflow blocks that #327 replaced. The two frozen CI
contracts stay unchanged and are compared through this list.

## Check

```bash
python scripts/check_reference_cutover_327.py
python scripts/test_check_reference_cutover_327.py
```
