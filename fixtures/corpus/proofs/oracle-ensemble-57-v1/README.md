# Real FLEXPART 11.2 ensemble executions (#57)

Original executions of 2026-12-25 with revision `d511c8cf8877a7fd1e57c48308706d0930687a62` in
`resolute-eccodes-2.34.1`, made with `scripts/corpus/oracle_ensemble.py`. The
[contract](../../../../docs/oracle-ensembles.md) explains the fields.

| Directory | Case and selection | Members | Result |
| --- | --- | --- | --- |
| `declared/` | WIND-UNI-002-FP112, `declared` | identity 1, five times | complete; all logical native values equal |
| `prescribed/` | WIND-UNI-002-FP112, `prescribed` | identities 1 to 10 | complete; all 45 pairs differ, ten distinct concentration sets |
| `pristine-repeats/` | ADV-ANA-001-FP112, `pristine-repeats` | five pristine runs | complete; all logical native values equal |
| `failed/` | ADV-ANA-001-FP112, `declared` | one pristine run | incomplete; the checkout had the wrong revision on purpose |

Each complete directory holds the index, the characterization and the #53 run manifest of every
member. "Logical native values equal" is the #323 criterion: only the NetCDF attribute `history`
may differ. The native output stays in the shared data root; the run manifests hold its hashes.

This shows execution identity and repeatability. It does not show statistical independence or
parity with the candidate.
