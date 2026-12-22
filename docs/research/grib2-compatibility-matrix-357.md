# GRIB2 producer/reader compatibility of flex_extract 7.1.2 and FLEXPART 11.2 (#357)

Evidence level: execution of the unmodified flex_extract 7.1.2 `process_output`
and of the unmodified FLEXPART 11.2 `gridcheck_ecmwf` and `readwind_ecmwf`,
under ecCodes 2.24.2 and 2.34.1. No GPU execution, no candidate comparison and
no parity claim. Nothing upstream is patched and no value is rescaled.

## Decision

The [admission matrix](../../fixtures/accumulation/grib2-compatibility-matrix-v1.json)
decides each combination separately. It is computed from the
[decoded evidence](../../fixtures/accumulation/grib2-compatibility-matrix-evidence-v1.json).

| Input (flex_extract 7.1.2) | Reader `jammy-eccodes-2.24.2` | Reader `resolute-eccodes-2.34.1` |
| --- | --- | --- |
| GRIB1 (control) | correct: **ACCEPT** | correct: **ACCEPT** |
| GRIB2 converted by ecCodes 2.24.2 | CP stored at 1000 × mm/h: **REJECT** | CP stored at 1000 × mm/h: **REJECT** |
| GRIB2 converted by ecCodes 2.34.1 | CP and LSP not recognised, reader stops: **REJECT** | correct: **ACCEPT** |

An `ACCEPT` holds only for the exact pair in the table. A missing, unknown or
mixed identity is rejected, and no conversion makes a rejected pair
admissible. The decisions of #334 (v2) and #346 are unchanged. Every other
release stays `UNRESOLVED` and `REJECT`: 2.25–2.30, any other release from
2.31 on, the 2.50.0 producer of #334, GRIB2 from another producer, and
`numpf=3` (#212).

## Inputs and comparison

- `issue-211` holds the controlled #211 files. The rebuilt GRIB1 and 2.24.2
  GRIB2 files are byte-identical to the frozen #334 inputs.
- `sd-tcc-control` holds the same files with other snow depth (SD) and cloud
  cover (TCC) values. The #211 files have constant SD = 0 and TCC = 0.5, which
  cannot show a factor, a lost SD or a wrong node order. The control uses SD
  from 0 to 10 m water equivalent and TCC from 0 to 1, different at each node.
- Every producer converts the same pre-conversion bytes.
- The comparison policy is the one of #71, #211 and #334:
  `|d| <= 1e-6 + 1e-5 * |prepared|`, with power-of-1000 ratios for values from
  1e-3.

A combination is correct only if all 36 rows of LSP, CP, SD and TCC match,
no message is unrecognised and all other reader fields equal the GRIB1 control
bit for bit. The driver presets every array between `gridcheck_ecmwf` and
`readwind_ecmwf`, so a field that the reader skips is visible. The reader only
warns about a lost SD or TCC; it does not stop.

## What the files contain

| Field | GRIB1 | GRIB2 by 2.24.2 | GRIB2 by 2.34.1 |
| --- | --- | --- | --- |
| LSP [mm/h] | 142 | 192/128/142, `paramId` 142 | 0/1/196, `paramId` 142 |
| CP [mm/h] | 143 | 0/1/10, `paramId` 3063, **values × 1000** | 0/1/195, `paramId` 143 |
| SD [m water equivalent] | 141 | 0/1/254, `paramId` 141 | 0/1/254, `paramId` 141 |
| TCC [1] | 164 | 192/128/164, `paramId` 164 | 0/6/192, `paramId` 164 |

The `units` labels say `m` for LSP and CP although the values are mm/h. They
are no evidence for a conversion. With the 2.24.2 reader, ecCodes returns
`paramId` 0 for 0/1/195, 0/1/196 and 0/6/192. `grib2_to_grib1_param`
(`windfields_mod.f90:4302-4401`) then ignores the messages and
`check_precip_fields` stops the reader. TCC would be lost too.

The reader stores all four fields unscaled: LSP and CP at
`windfields_mod.f90:2152-2173`, SD at 2104 and TCC at 2118.

## Cause: ecCodes or toolchain?

The two reader images differ in ecCodes, compiler (gfortran 11.4 and 15.2) and
NetCDF. These controls separate the effects:

| Control | Result |
| --- | --- |
| ecCodes 2.34.1 built independently by Ubuntu 24.04 converts the same input | files byte-identical to the #358 build |
| ecCodes 2.34.1 with only the ECMWF `paramId.def` of 2.24.2 converts the same input | CP becomes 0/1/10 with values × 1000 |
| Both ecCodes versions decode every file | identical values; only `paramId` and labels differ |
| `grib2_to_grib1_param` of both builds gets the same 37 key tuples | identical results |
| Both readers read the 8 files that both can store | all stored fields bit-identical |
| 2.24.2 reader with only the `paramId.def` of 2.34.1 reads the 2.34.1 files | LSP, CP, SD and TCC stored correctly |
| 2.34.1 reader with only the `paramId.def` of 2.24.2 reads the 2.34.1 files | reader stops, as the 2.24.2 reader does |

Both the factor 1000 and the reader stop therefore come from one ecCodes
definition file, `grib2/localConcepts/ecmf/paramId.def`. **No additional
compiler or toolchain effect was found.** This matrix leaves nothing for #356
to resolve. #356 would be needed if a later run shows different stored values
for identical decoded keys and values.

Limits: the reverse producer control, ecCodes 2.24.2 with the 2.34.1
`paramId.def`, aborts on `paramId` 160 and shows nothing. Exchanged definition
files are diagnostic and never admitted. The independent build covers 2.34.1
only.

## Official upstream regression

`tests/run_grib2_precip_test.sh` of the pinned release ran unmodified with
`FLEXPART_ETA` (`eta=yes`), the upstream CI build arguments and the upstream
`EC2009*` files.

| FLEXPART and reader | Re-encoder (`grib_filter`) | Result |
| --- | --- | --- |
| Jammy, ecCodes 2.24.2 | 2.24.2 | **FAIL**: wet deposition, dry deposition and concentration differ from GRIB1 |
| Resolute, ecCodes 2.34.1 | 2.34.1 | **FAIL**: the upstream filter aborts, no GRIB2 input is made |
| Resolute, ecCodes 2.34.1 | 2.45.0 (Ubuntu 26.04 archive) | **PASS**: 0 failed checks |

These are three different situations:

- **Supported upstream regression:** the third row. The 11.2 reader handles the
  modern ECMWF encoding with ecCodes 2.34.1.
- **Legacy compatibility issue:** the first row. The re-encoded CP has a
  maximum of 5059.38 instead of 5.05933, the same factor 1000 as above.
- **Unresolved support:** the second row. `grib_filter` 2.34.1 cannot set
  `typeOfStatisticalProcessing` in the upstream filter. This concerns the test
  tool, not the reader. The `grib_set` call of flex_extract works with 2.34.1.

The test re-encodes with `grib_filter` and never runs flex_extract. It is not a
#53 run of the qualified `eta=no` profile and admits no combination. The
upstream README does not allow redistribution of the weather files, so only
hashes, message keys and logs are committed.

## Receipts

Each reader environment has its own #53 manifest:
[`jammy-eccodes-2.24.2`](../../fixtures/accumulation/grib2-compatibility-357-v1/readers/jammy-eccodes-2.24.2/run_manifest.json)
and
[`resolute-eccodes-2.34.1`](../../fixtures/accumulation/grib2-compatibility-357-v1/readers/resolute-eccodes-2.34.1/run_manifest.json).
Attribution is `PARTIAL`, because an oracle run has no candidate. The second
manifest names the environment, its manifest hash and its build receipt.
`oracle_routine_probe.py` rejects it without `--environment`, and rejects the
first one with it.

## Handoff

- **#32:** GRIB2 is acceptable only with a recorded flex_extract 7.1.2 producer
  under ecCodes 2.34.1 and the `resolute-eccodes-2.34.1` reference. For the
  Jammy reference, #346 stays in force.
- **Regression worklist (#326):** the closed campaign compared no GRIB2 class,
  and `EXCLUDE` stays the routing. A later comparison issue has to route by
  exact producer and reader identity and keep both rejection codes.
- **#359:** `process_output` is covered here in both environments.
  `calc_etadot` and `deacc_fluxes` under the modern toolchain are not.

## Reproduction

Needs Docker, both build statuses of `oracle_release_build.py` and a
flex_extract checkout with the pinned commit. The regression also needs the
upstream `EC2009010100` and `EC2009010106` files.

```bash
python scripts/precipitation/run_grib2_matrix_357.py \
  --jammy-status <status> --modern-status <status> \
  --flex-extract <flex_extract checkout> target/357/run
bash scripts/precipitation/run_grib2_regression_357.sh jammy \
  <11.2 checkout> <EC2009 directory> target/357/regression-jammy
bash scripts/precipitation/run_grib2_regression_357.sh resolute \
  <11.2 checkout> <EC2009 directory> target/357/regression-resolute
python scripts/precipitation/grib2_matrix_357.py freeze target/357/run \
  --regression target/357/regression-jammy --regression target/357/regression-resolute
```

`freeze` refuses to overwrite committed fixtures. The offline check needs none
of these tools:

```bash
python scripts/precipitation/grib2_matrix_357.py check
python scripts/precipitation/test_grib2_matrix_357.py
```
