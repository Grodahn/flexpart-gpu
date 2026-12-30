# Decoder for prepared flex_extract analyses

[#540](https://github.com/Grodahn/flexpart-gpu/issues/540) reads one prepared analysis (`complete.grib`)
of a declared regional grid in Rust and returns the canonical `Snapshot` and the interface motion. The
[decoder](../src/io/prepared_flex_extract.rs) needs the feature `eccodes`. It states the file class, its
relation to `readwind_ecmwf` of FLEXPART 11.2 and all differences. Since #624 it also reads the four
[surface fluxes](#surface-fluxes), if the caller declares them.

## Status

| Requirement | State |
| --- | --- |
| Values, units, order and lineage on a synthetic file | Checked against an independent ecCodes decode and against the bundle reader of `m1-scale-run` |
| Real ERA5 T, U, V and q on 137 levels, 65 x 41 cells | Equal to the retained digests of #237. The other records of that test are synthetic. |
| Rejections | Checked for each class in the table below |
| Genuine prepared analysis in CI | Equal to an independent ecCodes decode: 65 x 41 cells, 137 levels, 693 records ([digests](../fixtures/meteorology/prepared-flex-extract-v1/1994102321.json)) |
| Genuine surface fluxes in CI | Sunrise and noon of stage B equal an independent ecCodes decode ([digests](../fixtures/meteorology/prepared-flex-extract-v1/stage-b-fluxes.json)). The rest of these files is synthetic. |
| All 11 prepared stage B files with fluxes | Checked locally: fluxes equal the independent decode, everything else equals the accepted `member.f32` |
| Negative humidity of real ERA5 files | Checked locally on three analyses of both Europe datasets: all fields equal the independent decode, and the heights of the 11 affected columns equal those of FLEXPART 11.2 bit for bit ([digests](../fixtures/meteorology/prepared-flex-extract-v1/europe-negative-humidity.json)) |
| All 11 analyses of stage B equal `member.f32` | Equal bit for bit, with snapshot and motion of `read_bundle` ([receipt](../fixtures/meteorology/prepared-flex-extract-v1/stage-b.json)) |

Genuine `calc_etadot` output of these two grids decodes bit for bit. This is decoder evidence, not transport
parity and no provider admission. The times in the receipt are no benchmark.

## Contract

The caller builds a `PreparedAnalysis` from the preparation receipt: file SHA-256, preprocessor, analysis
time, grid, hybrid A/B of all interfaces and whether the file has surface fluxes. The decoder infers none of them.

| Wrong input | Error |
| --- | --- |
| Other bytes than declared | `SourceIdentity` |
| Cut, damaged or foreign bytes, or several fields in one message | `Frame` |
| Time, step, grid, scan mode, wind orientation, source, unit, number of coefficients or their values | `Key` with the message and the key |
| Unknown parameter or level | `UnknownRecord` |
| Missing or second record, wrong order of the blocks | `MissingRecord`, `DuplicateRecord`, `RecordOrder` |
| Values outside binary32 or outside the canonical domain, except [negative humidity](#negative-humidity) | `Value`, `Canonical` |
| Declared flux records that are missing | `MissingRecord` |
| Flux records that are not declared | `UnknownRecord` |
| Heat flux, or both stress components, zero everywhere | `AbsentFlux` |
| Other preprocessor, global grid, angles that are no whole millidegrees | `Declaration` |

- There is no tolerance. Angles are compared as the integers of the GRIB headers.
- Rain (142, 143) is required and verified, but has no canonical target here. The provenance lists it as `not_decoded`.
- Parameter 77 in this file is Pa/s, although its GRIB unit says `s**-1`. A header check cannot tell it from raw
  eta-dot. Only the declared file hash and preprocessor do. Parameter 135 is rejected.
- The provenance holds file hashes only. Snapshot identities stay with their owner (#553).

## Negative humidity

ERA5 has a few slightly negative values of specific humidity. FLEXPART 11.2 sets every negative value to zero directly after it reads the
record (`windfields_mod.f90:2080-2081`), and so does this decoder (#812, [investigation](https://github.com/Grodahn/flexpart-gpu/blob/a7570880bc36d58db3b3bd29db6f8264839b3d3e/docs/research/era5-input-domain-614.md)).

- The rule has no limit for the size, because the original has none. It is for parameter 133 only.
- `negative_humidity` in the provenance holds the number of changed cells, the smallest source value, and level, x, y and source value of the
  first 64 cells. A file without such cells says so with a count of zero.
- Humidity above one, a missing cell and a value that is not a number stay errors. The original accepts them.
- The canonical contract does not change: a snapshot with negative humidity is invalid. Other readers have no such rule.

## Surface fluxes

| Record | Canonical field | Conversion |
| --- | --- | --- |
| 146 SSHF | `sensible_heat_flux`, W/m², positive upward | Sign changed, because the provider counts downward as positive |
| 180 EWSS | `surface_stress_eastward`, N/m² | None |
| 181 NSSS | `surface_stress_northward`, N/m² | None |
| 176 SSR | `surface_solar_radiation`, W/m², not negative | Negative values become zero, as `windfields_mod.f90:2190` does |

**Time: point value at the analysis time** (`Instantaneous`, no interval). The GRIB header still says `accum`, J/m² and
N s/m², so it cannot decide this. The rule of [#120](temporal-interpolation.md#surface-flux-eligibility-120) does: `dapoly`
of flex_extract makes the value at the analysis time from the four hourly means around it. That is no mean over an interval.
The plain hourly means that `deacc_fluxes` writes at the edges of a period are no point values. The
[preparation](era5-datasets.md#what-the-prepared-values-are) checks every value against the `dapoly` equation, so they cannot enter.

**Declaration:** `SurfaceFluxes::PointValues`. The loader sets it only if the dataset manifest has exactly the description
that this preparation writes. Any other description is an error. `SurfaceFluxes::Absent` is the normal case for transport.

**Identity:** a file with fluxes has `decoder_id` `…decoder.v4`, a file without them `…decoder.v3`. Before #812 these were `v2` and `v1`, which
rejected negative humidity. Every file that they accepted has the same values now, so receipts with the old names stay valid. The entry
`surface_fluxes` of the provenance names the time support (2 h before to 2 h after), the sign change, the number of cells
where negative radiation became zero, and the number of cells where both stress components are zero.

**Zero stress stays zero.** FLEXPART replaces a pair of zeros by the mean of its neighbours (`windfields_mod.f90:2371-2410`).
This belongs to the PBL derivation for each analysis, not to the decoder ([#649](research/zero-surface-stress-649.md)). The canonical PBL
input (#113 P5) fills them there. Any other consumer must reject an analysis whose count is not zero. It is zero in all stage B analyses.

**Requirements:** with fluxes, `Snapshot::missing_fields` for `Requirements::pbl_turbulence()` no longer names the heat flux
and the stresses. It still names the fields that a diagnosis must make, such as `friction_velocity`. A file without
fluxes stays valid for transport, but the PBL set names them as missing. Nothing replaces a missing flux.

**Cost:** four more fields in host memory, only for files that have them. Only the fields that a consumer selects go to the GPU.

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

Compare the fluxes of all stage B files of #623, `Prepared/ERA5/m1-scale-b-pbl-fluxes` below `FLEXPART_DATA_ROOT`.
The second command writes the committed digests again, so it must leave no difference:

```bash
FLEXPART_GPU_624_PREPARED="$FLEXPART_DATA_ROOT/Prepared/ERA5/m1-scale-b-pbl-fluxes" cargo test --locked --features eccodes --test prepared_flex_extract -- --ignored --exact --nocapture test_prepared_fluxes_of_all_stage_b_analyses_match_independent_decode
```

```bash
/usr/bin/python3 -I scripts/fixtures/prepared_flex_extract.py fluxes "$FLEXPART_DATA_ROOT/Prepared/ERA5/m1-scale-b-pbl-fluxes"
```

Compare the three Europe analyses with negative humidity. The second command writes the committed digests again. `HEIGHTS` is the
folder `output` of the experiment with the original routines (#614):

```bash
FLEXPART_GPU_812_PREPARED="$FLEXPART_DATA_ROOT/Prepared/ERA5" cargo test --locked --features eccodes --test prepared_flex_extract -- --ignored --exact --nocapture test_prepared_europe_negative_humidity_matches_independent_decode_and_original
```

```bash
/usr/bin/python3 -I scripts/fixtures/prepared_flex_extract.py humidity "$FLEXPART_DATA_ROOT/Prepared/ERA5" "$HEIGHTS"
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
