# ERA5 input-domain failure of Europe run 1 (#614)

Research for [#614](https://github.com/Grodahn/flexpart-gpu/issues/614) and [#32](https://github.com/Grodahn/flexpart-gpu/issues/32).
Investigation version 1, 2026-12-30, on main `3c4e8e45d5f6ecbc8759c30fcefd20550fe3bc18`. Nothing in the runtime, the dataset or the
run 1 evidence changed. No GPU was used and no FLEXPART simulation ran.

| Verdict | |
| --- | --- |
| DATASET AUDIT | **COMPLETE**: 171 of 171 analyses, every value of every record |
| REFERENCE BEHAVIOR | **ESTABLISHED**: `readwind_ecmwf` sets `q < 0` to zero before any other routine reads it |
| INPUT POLICY | **RECOMMENDED**, not approved: the same rule at the same place, in the prepared-analysis decoder |
| EUROPE-614 | **BLOCKED** until the maintainer approves a policy and it is implemented and qualified |

**Result**

- The candidate rejects three analyses, not one. They hold 11 negative values of specific humidity. Nothing else in the dataset is outside its domain.
- The values are in the ERA5 files as delivered. Neither our preparation nor GRIB packing made them.
- With these 11 cells set to zero, the host path accepts all three analyses, and the heights of all 11 affected columns
  equal those of the original **bit for bit**.
- [`src/io/prepared_flex_extract.rs`](../../src/io/prepared_flex_extract.rs) already documented this difference from the original as a deliberate error.
  No check looked for such values before the run: the dataset verifier checks files and headers, and #611 decoded only the first and last analysis.

## A. The failure

Run 1 stopped at 2018-12-30 06 UTC, analysis index 83, after 81 brackets. The hashes of `outcome.json`, `failure.json`, the executable, the
dataset manifest, `members/2018123006/complete.grib` and `era5-2018-12-30-ml.grib` equal the
[run 1 report](https://github.com/Grodahn/flexpart-gpu/issues/614#issuecomment-8213473632).

**Rejection:** `decode_prepared_analysis` → `Snapshot::validate` → `validate_domain` in [`field.rs`](../../src/meteorology/field.rs).
Specific humidity has the sign convention `NonNegative`, so any value below zero is `InvalidValueDomain(SpecificHumidity)`. There is no tolerance.

**Metadata**, equal in the raw and the prepared record: parameter 133, `q`, kg/kg, GRIB2, class `ea`, stream `oper`, type `an`, instantaneous,
`grid_simple`, 16 bits, E = -27, D = 0. One packing step is 7.45e-9 kg/kg.

| Valid time, UTC | Level | Height | Cells (longitude, latitude) | Value, kg/kg | Packing steps below zero |
| --- | ---: | ---: | --- | ---: | ---: |
| 2018-12-30 06 | 84 | 8.3 km | (15.00, 45.00) | -4.349634536993108e-07 | 58.4 |
| | 84 | 8.3 km | (15.00, 45.25) | -2.7105068056698656e-07 | 36.4 |
| 2019-01-04 03 | 86 | 8.5 km | (-19.50, 45.25), (-19.50, 45.50), (-19.50, 45.75), (-19.50, 46.00), (-19.25, 45.50) | -1.5879777492955327e-09 | 0.2 |
| 2019-01-04 09 | 85 | 8.8 km | (-18.00, 45.25), (-18.00, 45.50), (-18.00, 45.75), (-17.75, 45.00) | -7.108610589057207e-09 | 1.0 |

### Cause

| Explanation | Finding |
| --- | --- |
| Our preparation | Excluded. The raw files hold the same 11 values. `calc_etadot` reads q and writes it back (`calc_etadot.f90:593-594, 690`) |
| Our decoder | Excluded. The Python binding of ecCodes 2.34.1 gives the same values as the Rust decoder |
| Packing of the delivered files | Excluded for a packer that works like ecCodes. The reference value is the minimum of the field, and here it is negative in all three records. In a [control](era5-input-domain-614/packing.py) with ecCodes 2.34.1, the same field with its minimum raised to 0, 1e-12 or 3.3e-9 packs without any negative value. The error of rounding is at most half a step |
| Model, analysis, or processing at ECMWF before delivery | **What remains.** The delivered data cannot separate the three |

Supporting only: MARS documents [linear interpolation](https://confluence.ecmwf.int/spaces/UDOC/pages/153389795/interpolation+-+keyword+in+MARS+Dissemination+request)
as its default. Linear weights that are not negative cannot create a value below the minimum of their inputs, which points to the archived field. Users report
[negative ERA5 humidity on model levels down to about -1.2e-5](https://forum.ecmwf.int/t/era5-lat-lon-pressure-negative-specific-humidity/2028).
That thread has no answer from ECMWF, and we found no statement by ECMWF about the cause. The FLEXPART source calls such values "spurious".

## B. Audit of all analyses

Machine-readable: [`audit.json`](era5-input-domain-614/audit.json), with coverage, extrema with coordinates, all violations, raw files and identities.

| | `europe-21d`, used by #614 | `europe-21d-pbl-fluxes`, for M3 |
| --- | --- | --- |
| `dataset_sha256` | `2fb54718…` | `20b0f148…` |
| Analyses and records for each | 171, 693 | 171, 697 |
| Admitted by the production decoder and host preparation | 168 | 168 |
| Rejected | 3 | The same 3 |
| Humidity below 0 / above 1 | 11 / 0 | The same 11 / 0 |
| Not finite, missing-value code, or other domain violation | 0 | 0 |
| Negative solar radiation, which the decoder already sets to zero | No such record | 2,235,707 cells, minimum -7.26 W/m² |
| Cells with zero in both stress components (#649) | No such record | 0 |

**Method.** The [tool](era5-input-domain-614/audit.rs) calls the production `PreparedDatasetSource::read` and the host preparation (identity, validation and vertical geometry).
It also decodes each record again and lists **every** violation, because the production path stops at the first. For admitted analyses both
decodes must have equal bits. For rejected ones it sets only the listed cells to zero in memory and requires that validation then passes.
A second [scan](era5-input-domain-614/raw_scan.py) of all 155 raw files (11.8 GB) shares no code with it and finds the same 11 values.
It finds no missing point, no bitmap and no value that is not finite.

| Fields | State |
| --- | --- |
| T, U, V, q, interface motion, surface pressure, orography, 10 m wind, T2m, Td2m | Fully checked, and used by the host path |
| Heat flux, both stresses, solar radiation | Fully checked in the flux dataset |
| Rain 142 and 143 | Finite and never negative. The production decoder has no canonical target for them |
| Uploads, kernels and derived fields on the device (common heights, W, density, `u*`, 1/L, mixing height, `w*`, tropopause) | **Not checked**, because no GPU run was allowed |

## C. Original behaviour

FLEXPART 11.2 `d511c8cf8877a7fd1e57c48308706d0930687a62`, environment `resolute-eccodes-2.34.1`.

| Question | Answer |
| --- | --- |
| 1. What happens to a negative q? | It becomes zero, whatever its size. It is not rejected and not reported |
| 2. Where? | In the reader, directly after the GRIB value is stored: `windfields_mod.f90:2080-2081`. The comment there: "necessary because the gridded data may contain spurious negative values" |
| 3. Do paths differ? | The nested ECMWF reader has the same rule (3593-3594). The GFS reader derives q from relative humidity and has no such rule (3236-3250). No consumer has its own rule. All read the normalized `qvh` |
| 4. Is the size material? | No, see the experiment. In the two analyses of January no height, density or wind changes at all |
| 5. Finite results for the real inputs? | Yes, for all three analyses |

Consumers of `qvh`: heights and density of ECMWF columns (`verttransform_mod.f90:328, 2030`), interpolated `qv` (535-603), mixing height and `w*`
(`getfields_mod.f90:1020`, 1599), tropopause (1093), convection (`conv_mod.f90:356-366`).
Convection returns without a result if the parcel level has `q <= 0` (`conv_mod.f90:1427`), so there zero and a small positive number are different inputs.
This is one reason not to replace negatives by an epsilon.

### Experiment

[`oracle.f90`](era5-input-domain-614/oracle.f90) links the verified, unmodified 11.2 objects. It reads the real prepared files with `readwind_ecmwf` and then runs `calcpar` and
`verttransform_ecmwf`. The second table overwrites the cells **after** the reader, to show what its rule prevents. All results: [`oracle.json`](era5-input-domain-614/oracle.json).

| Humidity in the file | Stored by the original reader |
| --- | --- |
| The observed negatives, all three analyses | 0 |
| 0 | 0 |
| 1e-6 | 1.003e-6, the packed value |
| -0.01 | 0 |
| 2 | 2, accepted |
| Missing point (bitmap) | 9999, accepted |
| NaN | NaN, accepted |

| Value put in the cells of 2018-12-30 06 | Largest change against the reader state |
| --- | --- |
| 0 | None, every bit equal |
| 1e-9 | Only interpolated q |
| Observed negatives | Height 0.005 m, density 3.3e-7 kg/m³, W 4.2e-6 m/s, wind 3.9e-5 m/s, tropopause and PBL none |
| Same magnitudes, positive | Height 0.012 m, density 7.7e-7 kg/m³, W 1.3e-5 m/s |
| -4.35e-7 in the 24 lowest model levels and at the ground of both columns, against 0 there | Height 0.008 m, tropopause 0.003 m; mixing height, `u*`, `w*` and 1/L none |
| -0.01 | Height 1.7 m |
| 9999 | Finite nonsense: height 377 km, wind 33 m/s |
| -2 or NaN | 168 model-level heights and 518 W values are not finite. The original does not stop |

The candidate heights with zero in these cells equal the original in all 137 levels of all 11 columns, 1507 of 1507 values.

The original is finite and well defined for the observed inputs, so the
[policy on reference discrepancies](../GPU_CONTRACT.md#known-reference-discrepancies) asks for its behaviour, not for a correction.
For missing points, NaN and `q > 1` the original gives no usable result. The stricter candidate checks stay right.

## D. Recommended policy

**Reproduce the reader rule in the decoder for prepared flex_extract analyses.** This is a recommendation. It needs approval.

| Item | Rule |
| --- | --- |
| Scope | Parameter 133 in `decode_prepared_analysis`, the counterpart of `readwind_ecmwf`. No other provider and no other field |
| Rule | A finite binary32 value `< 0` becomes `0`. No threshold, because the original has none |
| Canonical contract | Unchanged. A `Snapshot` still accepts q only in [0, 1]. The other decoders and the bundle reader still reject negative q |
| Still an error | Not finite, bitmap or missing point, `q > 1` |
| Provenance | For each analysis: number of changed cells, smallest source value, and level and cell of each up to a fixed limit |
| Identity | New `decoder_id` for files with and without fluxes. The snapshot identity covers the normalized values, the file hash the source values |
| Guard against damaged input | The dataset receipt (part E) records the expected 11 cells. A run with another count is refused before it starts |

The decoder already does this for negative solar radiation, with a count in the provenance. Nothing is added to GPU code.

| Alternative | Why not |
| --- | --- |
| Keep the rejection | Correct as a safeguard, but it refuses input that the original accepts with a defined result. #614 could not use this dataset |
| Accept only down to a limit, such as one packing step | The limit would be ours. One packing step would not even admit the two values of run 1 |
| Allow negative q in the canonical contract | Changes the input of every consumer, and is not what the original consumers see |
| Clamp in shaders or in the vertical transform | Hides provider data in physics, several times, and the snapshot would differ from what is computed |
| Repair or replace the dataset | Breaks its registered identity. Other ERA5 periods can have such values too |

### Consequences

| Area | Effect |
| --- | --- |
| M1 and M2 results | None. Every analysis they used was admitted, so it held no negative q, and the rule changes nothing in it. This covers the 11 stage B analyses, the ETEX analyses and the first 48 h of this dataset (#613) |
| M1 source bindings | None. The [binding](../../fixtures/etex/m1-registration-292-v1/binding.json) lists neither the decoder nor `field.rs` or `snapshot.rs` |
| Historical receipts | They keep the old `decoder_id`. No rewrite. [`stage-b.json`](../../fixtures/meteorology/prepared-flex-extract-v1/stage-b.json) stays valid for v1 |
| Tests | `tests/prepared_flex_extract.rs:484` asserts the rejection of -1e-6 and must change. Lines 207 and 972 name the decoder identities |
| Documents | Decoder header, [decoder contract](../prepared-flex-extract-decoder.md), [scientific changelog](../scientific-changelog.md) |
| #614 execution | The bound executable cannot run this dataset. A new build, a new binding and the pre-run gates are needed. The dataset identity stays |
| M3 (#625, #667) | Density and PBL kernels read canonical q, so they get the zero that the original consumers get. The flux dataset has the same three analyses and is blocked in the same way until the rule exists |
| Convection, wet deposition | Later consumers of q. Zero, not a small number, is the value that `conv_mod.f90:1427` tests |

## E. Finding this before a run

Three claims are different, and today only the first is checked for a whole dataset:

| Stage | Claim | Today | Proposal |
| --- | --- | --- | --- |
| 1. Files | Bytes, hashes, headers, coverage | `era5_dataset.py verify` | Keep |
| 2. Values | Every value is in its domain; every normalization is counted and located | Nothing | Host-only audit |
| 3. Admission | This decoder and this host preparation accept every analysis | Only analyses that a run reaches | Same audit, with the production functions |

**Audit command:** one host-only command that calls `PreparedDatasetSource::read` and the host preparation for each analysis. It adds no second
decoder and no own domain rules. After an error it goes on with the next analysis and ends with a failure if there was any.
For a rejected analysis it lists all violations of the canonical field rules, not only the first.

**Cost, measured here:** 154 s for 171 analyses and 172 s with fluxes, with six processes on the workstation of #614. One process
holds one analysis at a time and used 0.6 GB in a check with three analyses. Run 1 needed 254 s to reach the first bad analysis and could not show the other two.

**Receipt:** valid only for the exact combination of `dataset_sha256`, source revision or executable hash, `decoder_id`, canonical schema, ecCodes version and
audit version. It holds the number of analyses, the counts and extrema of each field and every normalized cell. Any other combination needs a new audit. The guard of
[`europe_run.py`](../../scripts/scale/europe_run.py) can then require a matching receipt before it takes the measurement lock.
A receipt never replaces the checks at run time. It says nothing about device kernels, whose status checks stay as they are.

## Before run 2

Nothing here starts without approval of part D.

1. **Decoder** ([#812](https://github.com/Grodahn/flexpart-gpu/issues/812)): the rule, provenance, new identities. Tests: negative, zero, `-0.0`, small positive, -0.01, `q > 1`, NaN and bitmap; a genuine record
   with a negative value against an independent decode; stage B still equal bit for bit.
2. **Audit and receipt** ([#813](https://github.com/Grodahn/flexpart-gpu/issues/813)): the command and the receipt.
3. **Qualification**, host only: 171 of 171 analyses admitted in both datasets with exactly the 11 listed cells normalized; column heights equal to the original as in part C.
4. **#614**: new ecCodes release build, new execution file that names the receipt, a guard that checks it, the existing pre-run gates, and a short device check that the three
   analyses pass preparation. Then a separate launch decision. Run 1 stays a failed run.

## Repeat

Outputs of this investigation are in `$FLEXPART_DATA_ROOT/Target/issue-614-input-domain`. Environments: ecCodes 2.34.1 from the
[Windows setup](../windows-eccodes.md), and the locked images of [resolute-eccodes-2.34.1](../reference-environment.md).

```bash
cp docs/research/era5-input-domain-614/audit.rs examples/era5_domain_audit.rs
cargo run --release --locked --features eccodes --example era5_domain_audit -- "$FLEXPART_DATA_ROOT/Prepared/ERA5/europe-21d/dataset.json" 0 1 shard-0.jsonl
python3 -I docs/research/era5-input-domain-614/raw_scan.py ml.json "$FLEXPART_DATA_ROOT"/ERA5/europe-2018-12/complete/*-ml.grib
```

The experiment needs copies of the prepared files `2018123006`, `2019010403` and `2019010409` of the flux dataset and `base.grib` of `europe-21d` in `RUN/input`, with one
`.cells` file for each day (`x y level value`, from the violations in `audit.json`):

```bash
python3 -I docs/research/era5-input-domain-614/controls.py RUN/input/2018123006.grib RUN/input/2018123006.cells RUN/input
python scripts/oracle_routine_probe.py view --build-status BUILD_STATUS --output VIEW
python scripts/oracle_routine_probe.py run --view VIEW --output RUN -- bash /workspace/flexpart-gpu/docs/research/era5-input-domain-614/oracle.sh
```

[`summarize.py`](era5-input-domain-614/summarize.py) makes both JSON files from these outputs and fails if an analysis or a case is missing.
