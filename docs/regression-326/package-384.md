# MET-ANALYTICAL package result (#384)

#384 records the unchanged analytical family `MET-SYNTH-ANALYTICAL`: the
canonical schema snapshot, the synthetic hybrid column, its eta-dot and omega
motions, and the linear temporal scenario. These are hand-constructed inputs
without FLEXPART output, so they are independent of the FLEXPART version.
Nothing is rebound to 11.2. Fixtures, consumers, tolerances, shaders and
production code are unchanged; the inventory only names #384 as the child issue.

The artifacts are byte-identical to the last revision before the 11.2
migration (`1dffafd^`). All 30 active consumers are covered by 33 rows:
32 PASS and 1 OUT_OF_SCOPE.

## What the rows prove

| Statement | Rows | Meaning |
| --- | --- | --- |
| Analytical correctness on the host | 3 `analytical` | Hand-computed values for the linear height profile, the AGL/ASL terrain offset and the linear time series. Not GPU evidence |
| Execution on the hardware GPU | 8 `isolated_gpu`, 5 `production_path` | WGSL execution on NVIDIA GeForce MX150 (Vulkan). Closed-form or hand-derived results: `vertical_gpu`, `resident.rs`, composition, resident queries, time-loop blend and Petterssen displacement |
| Contract or input identity | 15 `source_contract`, 1 `test_infrastructure` | Schema, digests, fail-closed errors, or proof that an original consumed exactly these inputs |
| Paired FLEXPART validation | 1 `paired_original`, OUT_OF_SCOPE | Not claimed by this family. Rows whose consumer also runs a paired comparison name the owning ledger row in `metrics.paired_verdict_owned_by` |

Some device tests use the synthetic column only as a template for field
descriptors or the hybrid coordinate (`shared_height`, `interior_w`,
`surface_flux`, `precipitation_*`). Their rows prove device execution on that
input. Their expected values belong to the paired family named in the row.

Tests with a selectable MET-A or MET-B reference ran with the default
selection, and most also with 11.2. The analytical results pass in both.

## Deviations and owners

- **Fresh 11.2 original on these inputs: #327.** `ci-gate.sh` still replays
  11.1. The input generators reproduce the frozen original inputs exactly.
- **Inventory bindings: #387.** `write_oracle_run_manifest.py`,
  `bench-canonical.rs` and `benchmark_early.py` read fixtures of this family
  through indirect paths and are not declared as consumers. All three check a
  hash or the schema. `horizontal_interpolation.rs` is declared but only
  shares the name `synthetic-linear`; its row is `no-artifact-read`.
- **No independent value behind three checks.** These rows are therefore
  `source_contract`, not `analytical`:
  - `eta-dot-synthetic-v1.json` is checked for admission, zero top boundary
    and finite results. The formula itself has a hand check and the
    `VERT-CALC-ETADOT` reference elsewhere.
  - `vertical_geometry_contract` compares digests captured from the candidate.
  - The model-level report in `integration/vertical_sampling.rs` repeats the
    candidate value as `oracle_value`.
- **Adapter records.** The tests in `resident.rs` and
  `precipitation_temporal.rs` fail without an adapter but write no adapter
  record. Their two rows take the adapter from the preflight run in the same
  environment; every other device row takes it from its own report.

GPU runs were serial because of #307. No crash (#307, #347) occurred in the
focused selections; the broad serial Cargo suite was not run.

## Reproduction

```bash
python scripts/check_regression_ledger.py --package 384
python scripts/reference_inventory.py
```

Each row carries its own test command. Logs and full device reports stay under
`target/issue-384/runs/`; `evidence-384/` keeps the run records with their
hashes and the adapter preflight.
