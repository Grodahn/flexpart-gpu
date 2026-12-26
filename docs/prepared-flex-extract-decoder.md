# Decoder for prepared flex_extract analyses

[#540](https://github.com/Grodahn/flexpart-gpu/issues/540) reads one prepared analysis (`complete.grib`)
of a declared regional grid in Rust and returns the canonical `Snapshot` and the interface motion. The
[decoder](../src/io/prepared_flex_extract.rs) needs the feature `eccodes`. It states the file class, its
relation to `readwind_ecmwf` of FLEXPART 11.2 and all differences.

## Status

| Requirement | State |
| --- | --- |
| Values, units, order and lineage on a synthetic file | Checked against an independent ecCodes decode and against the bundle reader of `m1-scale-run` |
| Real ERA5 T, U, V and q on 137 levels, 65 x 41 cells | Equal to the retained digests of #237. The other records of that test are synthetic. |
| Rejections | Checked for each class in the table below |
| Genuine prepared analysis in CI | Equal to an independent ecCodes decode: 65 x 41 cells, 137 levels, 693 records ([digests](../fixtures/meteorology/prepared-flex-extract-v1/1994102321.json)) |
| All 11 analyses of stage B equal `member.f32` | Equal bit for bit, with snapshot and motion of `read_bundle` ([receipt](../fixtures/meteorology/prepared-flex-extract-v1/stage-b.json)) |

Genuine `calc_etadot` output of these two grids decodes bit for bit. This is decoder evidence, not transport
parity and no provider admission. The times in the receipt are no benchmark.

## Contract

The caller builds a `PreparedAnalysis` from the preparation receipt: file SHA-256, preprocessor, analysis
time, grid and hybrid A/B of all interfaces. The decoder infers none of them.

| Wrong input | Error |
| --- | --- |
| Other bytes than declared | `SourceIdentity` |
| Cut, damaged or foreign bytes, or several fields in one message | `Frame` |
| Time, step, grid, scan mode, wind orientation, source, unit, number of coefficients or their values | `Key` with the message and the key |
| Unknown parameter or level | `UnknownRecord` |
| Missing or second record, wrong order of the blocks | `MissingRecord`, `DuplicateRecord`, `RecordOrder` |
| Values outside binary32 or outside the canonical domain | `Value`, `Canonical` |
| Other preprocessor, global grid, angles that are no whole millidegrees | `Declaration` |

- There is no tolerance. Angles are compared as the integers of the GRIB headers.
- Rain (142, 143) is required and verified, but has no canonical target here. The provenance lists it as `not_decoded`.
- Parameter 77 in this file is Pa/s, although its GRIB unit says `s**-1`. A header check cannot tell it from raw
  eta-dot. Only the declared file hash and preprocessor do. Parameter 135 is rejected.
- The provenance holds file hashes only. Snapshot identities stay with their owner (#553).

## Local acceptance

Both checks passed on 2026-12-25 with ecCodes 2.34.1 on Ubuntu 24.04. These commands repeat them. CI repeats only the first.
The [#579 Windows acceptance](native-weather-579-windows/README.md) also reproduced all eleven analyses and the
genuine-file check with ecCodes 2.34.1 and a local binding patch. Since #602 the repository contains that patch,
and the CI check `windows-eccodes-decoder` repeats the genuine, synthetic and dataset tests
([Windows setup](windows-eccodes.md)).

Linux or WSL with ecCodes 2.34.1, for example Ubuntu 24.04 with the packages that
[the workflow](../.github/workflows/era5-etex-decoder.yml) installs. No GPU and no download.

| Needed file | SHA-256 |
| --- | --- |
| `$FLEXPART_DATA_ROOT/Target/issue-320/run-4/original/reader/1994102321/complete.grib` | `e77663b63b6e0a6a421ae0d47f05db1c6d0dd82d4f4e02a81a921506dedb4bfd` |
| `complete.grib` and `member.f32` of all 11 members in the prepared stage B folder, the one that `m1_scale.py stage` took as `prepared`; set `PREPARED_STAGE_B` to it | in the [receipt](../fixtures/scale/m1-scale-b-466-v1/preparation.json) |

First install the CI fixture. The tool refuses any other file and decodes it independently:

```bash
/usr/bin/python3 -I scripts/fixtures/prepared_flex_extract.py install "$FLEXPART_DATA_ROOT/Target/issue-320/run-4/original/reader/1994102321/complete.grib"
```

```bash
cargo test --locked --features eccodes --test prepared_flex_extract
```

Then compare all stage B analyses. The report is written only if every analysis is equal, and never over an
existing file, so a repetition needs another output path:

```bash
FLEXPART_GPU_540_PREPARED="$PREPARED_STAGE_B" FLEXPART_GPU_540_OUTPUT="$PWD/fixtures/meteorology/prepared-flex-extract-v1/stage-b.json" cargo test --release --locked --features eccodes --bin m1-scale-run -- --ignored --exact --nocapture prepared_decoder::test_prepared_decoder_equals_all_stage_b_bundles
```

Add the new files to the index and renew the family hash of the reference inventory, otherwise the offline suites fail:

```bash
git add fixtures/meteorology/prepared-flex-extract-v1
```

```bash
python3 scripts/reference_inventory.py --write
```

Commit `1994102321.grib`, `1994102321.json`, `stage-b.json` and `docs/reference-inventory.json`, and update the status table. If a value differs,
stop and report the field; do not add a tolerance.

## Handoff

- **#519 (old readers), done:** this decoder replaces what `src/io/grib2.rs` was kept for. The MVP GRIB2 and
  NetCDF readers and their transform are [removed](research/m2-operational-meteorology.md#f-legacy-readers-519).
  Pressure levels and NetCDF input have no successor here.
- **#167 (cache):** key an entry on the `file_sha256`, `decoder_id`, `schema` and `preprocessor` of the provenance,
  the complete declaration, and the snapshot and motion identities of #553. `decoder_id` changes with every
  change of values. The crate and ecCodes versions are recorded for the same purpose. Rain is not in the snapshot.
- **Runtime (#579):** the [native weather loader](native-weather-loader.md) uses this decoder. `m1-scale-run` reads `member.f32` unless it
  is started with `--native-grib`.
