# Historical ERA5 datasets of a declared region

[#578](https://github.com/Grodahn/flexpart-gpu/issues/578) replaces the fixed domains of #466 with a declaration.
From region and period, [`era5_dataset.py`](../scripts/scale/era5_dataset.py) derives the requests, retrieves and
verifies them. [`prepare_era5_dataset.py`](../scripts/scale/prepare_era5_dataset.py) runs the pinned flex_extract
routines through the accepted #466 tool and publishes the analyses with one manifest. There is no new
preprocessing, no new provider, no forecast and no runtime loader (#579).

## Status

| Requirement | State |
| --- | --- |
| Requests of stages B and C | Equal to `retrieve_m1_scale.py`, checked offline |
| Europe, 14 and 21 days | #578 planned both declarations offline. [#611 tracks acquisition and verification for 21 days](era5-europe-21d.md). |
| Order of work, continuation, rejections | Checked in CI on synthetic values with the original source code of `calc_etadot` and `deacc_fluxes`. This build is not the qualified executable. |
| Decoder of #540 | Reads the prepared synthetic files bit for bit like `member.f32`. The manifest of stage B declares what it needs. |
| **Real Stage B through the new path** | **PASS.** All 10 raw hashes and all 11 prepared `complete.grib` hashes matched the reference. See the [local acceptance receipt](#stage-b-receipt). |

## Declaration

Example: [`m1-scale-b.json`](../fixtures/meteorology/era5-dataset-v1/m1-scale-b.json). Every key is required, and an
unknown key is an error.

| Key | Meaning |
| --- | --- |
| `schema` | `flexpart-gpu.era5-dataset.v1` |
| `id` | Name of the dataset: lower-case letters, digits, `.` and `-` |
| `product` | Only `reanalysis-era5-complete` |
| `region` | Outermost grid points `west`, `east`, `south`, `north` in degrees, multiples of 0.25. West and east lie inside ±180, south and north inside ±90. The region cannot cross 180° or touch a pole. |
| `grid_spacing_deg`, `model_levels`, `analysis_interval_hours` | Only 0.25, 137 and 3. No other value has evidence, and nothing is interpolated to look finer. |
| `start_utc`, `end_utc` | Simulation period, `1994-10-23T18:00:00Z` |
| `raw_directory`, `prepared_directory` | Separate directories below `FLEXPART_DATA_ROOT`. Raw data lie below `ERA5`. |

## Time coverage

- **Analyses:** the two that enclose the period, all between them and one more on each side.
- **Rain:** the hourly amounts from 1 h before the first to 2 h after the last analysis. `deacc_fluxes` with
  `RRINT=0` reads four of them for each analysis.
- **Forecast cycles:** steps 1 to 12 of the runs at 06 and 18 UTC. ERA5 amounts are hourly, so no
  difference is taken over a reset.
- There is one request per UTC day and field group, and one per forecast run. The rules are the same over
  day, month, year and leap day.

## Commands

Set `FLEXPART_DATA_ROOT` ([storage contract](meteorological-data-storage.md)). The dry run needs neither the root nor a network:

```bash
python3 scripts/scale/era5_dataset.py plan --summary fixtures/meteorology/era5-dataset-v1/europe-21d.json
```

Without `--summary` it lists every request. Retrieval needs `cdsapi` and a CDS key in `CDS_API` or in the file of the client:

```bash
python3 scripts/scale/era5_dataset.py retrieve --jobs 4 DECLARATION.json
```

```bash
python3 scripts/scale/era5_dataset.py verify-raw DECLARATION.json
```

The preparation runs in the locked flex_extract image, with a clean checkout of the pinned release:

```bash
python3 scripts/scale/prepare_era5_dataset.py --jobs 4 DECLARATION.json CALC_ETADOT FLEX_EXTRACT_CHECKOUT
```

```bash
python3 scripts/scale/era5_dataset.py verify --declaration DECLARATION.json PREPARED/dataset.json
```

`--bundle` also writes `member.f32`. Only the historical runs need it.

## Supplement with the surface flux parameters

[#622](https://github.com/Grodahn/flexpart-gpu/issues/622) adds the four accumulated fields that
[PBL diagnosis](pbl-turbulence-meteorology-migration.md#b4-proposed-additive-dataset-extension) needs. A dataset
that is already on disk stays as it is: only the new fields are requested.

**State: the [small test dataset](#evidence-of-the-small-dataset) and [Europe, 21 days](#evidence-of-the-europe-dataset) are
retrieved, verified and prepared.** If CDS rejects a parameter or answers in another form, stop and record that in #622.

| MARS parameter | Short name | Field, accumulated over the hour before each step |
| --- | --- | --- |
| 146.128 | `sshf` | surface sensible heat flux |
| 180.128, 181.128 | `ewss`, `nsss` | eastward and northward turbulent surface stress |
| 176.128 | `ssr` | surface net solar radiation |

### Supplement declaration

The declaration format `flexpart-gpu.era5-dataset.v1` stays unchanged. A second format, `flexpart-gpu.era5-supplement.v1`,
names a declared dataset as its base. Region, period and steps come from the base and cannot be stated again.

| Key | Meaning |
| --- | --- |
| `schema`, `id` | `flexpart-gpu.era5-supplement.v1` and a name other than that of the base |
| `base.declaration` | File name of the base declaration in the same folder |
| `base.declaration_sha256` | SHA-256 of the base declaration as JSON with sorted keys and without spaces |
| `base.request_sha256` | `request_sha256` from the `plan` of the base |
| `parameters` | Exactly `146.128`, `180.128`, `181.128`, `176.128`, the order of flex_extract 7.1.2 |
| `raw_directory` | Folder of the new files below `ERA5`, separate from both folders of the base |
| `prepared_directory` | Folder of the [extended prepared dataset](#extended-prepared-dataset), separate from the base |

Any change of the base declaration breaks the binding and is an error. The committed supplements:

| Supplement | Requests | Messages | Additional raw data | Base raw data, reused |
| --- | ---: | ---: | ---: | ---: |
| [`m1-scale-b-pbl-fluxes`](../fixtures/meteorology/era5-dataset-v1/m1-scale-b-pbl-fluxes.json), the small test dataset | 4 | 136 | 2.68 MB | 0.17 GB |
| [`europe-21d-pbl-fluxes`](../fixtures/meteorology/era5-dataset-v1/europe-21d-pbl-fluxes.json) | 43 | 2,056 | 195.5 MB | 11.61 GB |

The sizes assume 16 bits per value, as in the accepted rain files. The complete
[dry run for Europe](../fixtures/meteorology/era5-dataset-v1/europe-21d-pbl-fluxes.plan.json) lists every request with its identity.

### Requests, receipts and checks

- There is one request for each forecast run of the base, equal to its rain request except for `param`.
  The files are called `era5-<date>-<hour>-pbl-fluxes.grib` and have receipts like all other raw files.
- The supplement has its own folder and its own lock. `retrieve` reads and writes nothing in the folder of the base, so it does not
  need the lock of a retrieval that still runs there.
- A file is accepted only if its GRIB 1 headers hold every parameter and step once, with the declared forecast start,
  hourly interval, grid, class, type, stream and final `expver`. These are the header values of the accepted rain files.
  The values of the fields are not checked.
- `verify-raw` checks the supplement and its whole base. It reports `COMPLETE` only if both are right.
  `extended_request_sha256` identifies all requests, `extended_raw_sha256` all requests and bytes. No directory is part of them.
- `verify-raw --supplement-only` does not read the base. It and `retrieve` report `SUPPLEMENT_COMPLETE` and give no extended identity.

### Commands for the supplement

**`retrieve` sends requests to CDS and needs the approval of the maintainer.** Start with the small dataset. It proves the request form:

```bash
python scripts/scale/era5_dataset.py retrieve --jobs 1 fixtures/meteorology/era5-dataset-v1/m1-scale-b-pbl-fluxes.json
```

```bash
python scripts/scale/era5_dataset.py verify-raw fixtures/meteorology/era5-dataset-v1/m1-scale-b-pbl-fluxes.json
```

Then Europe, best after the retrieval of #611 has ended, because both share the CDS queue of the account:

```bash
python scripts/scale/era5_dataset.py retrieve --jobs 2 fixtures/meteorology/era5-dataset-v1/europe-21d-pbl-fluxes.json
```

```bash
python scripts/scale/era5_dataset.py verify-raw --supplement-only fixtures/meteorology/era5-dataset-v1/europe-21d-pbl-fluxes.json
```

With the base complete, this gives the identity of the extended raw data:

```bash
python scripts/scale/era5_dataset.py verify-raw fixtures/meteorology/era5-dataset-v1/europe-21d-pbl-fluxes.json
```

### Extended prepared dataset

[#623](https://github.com/Grodahn/flexpart-gpu/issues/623) prepares base and supplement together. The command is the one of a
dataset, with the supplement as declaration. It starts only if all files of both are complete (`verify_extended`).

- `deacc_fluxes` of the pinned flex_extract reads the rain and the flux files in one run, with its own parameter group
  `LSP/CP/SSHF/EWSS/NSSS/SSR` and `RRINT=0`. No value is changed afterwards.
- `complete.grib` holds the four fields between rain and surface fields. **Without them it is byte for byte the analysis of the base.**
  `without_fluxes_sha256` in `evidence` is the hash to compare.
- The result lies in the `prepared_directory` of the supplement. The folders of the base are only read. A deterministic run keeps
  using the base dataset and has no additional work or memory.
- `--bundle` and `adopt` are not available for a supplement.

The manifest keeps its schema. A manifest without fluxes has none of these additions:

| Key | Content |
| --- | --- |
| `id`, `request_sha256`, `raw` | Name of the supplement, and all requests and files of base and supplement |
| `supplement` | Name and requests of the base, own requests, parameters, and `extended_raw_sha256` of `verify-raw` |
| `preparation.surface_fluxes` | Parameter group, units, sign and meaning of the prepared values |

#### What the prepared values are

| Property | Prepared value | GRIB header |
| --- | --- | --- |
| Unit of 146 and 176 | W/m² | `J m**-2`, unchanged from the provider |
| Unit of 180 and 181 | N/m² | `N m**-2 s`, unchanged from the provider |
| Sign | As the provider: heat flux and radiation are positive downward | cannot show it |
| Time | The analysis time, step 0 | `stepType` is still `accum` |
| Meaning | `dapoly`: (-a + 7b + 7c - d) / 12 of the four hourly means that end 1 h before to 2 h after the analysis | cannot show it |

As for parameter 77, the header is not enough. The preprocessor and the manifest declare the meaning. `deacc_fluxes` also writes
plain hourly means at the start of its period. None of them is an analysis here: the preparation compares every
value with the equation above, within the packing of the file, and stops if it differs.

`dapoly` is not monotonic. Around sunrise and sunset the solar radiation can be slightly negative, down to -5.4 W/m² in the
test dataset. The prepared file keeps that. The FLEXPART reader sets it to zero (`windfields_mod.f90:2190`).

#### Evidence of the small dataset

On 2026-12-27 `m1-scale-b-pbl-fluxes` was verified (4 files, 136 messages, 2,680,560 bytes) and prepared twice in the locked image
with the qualified `calc_etadot`. This proves that CDS serves the four parameters in the requested form.

| Check | Result |
| --- | --- |
| Identity of the raw data | `b003bca47fe8788c8c2a37ce928199d9de7235444cdc92337ce9fab2c6498c9e` |
| Identity of both preparations | `e3fd201b16a20b62452e1b8561ceb28df5dbb7fe1f6882f266a33c1921aa57b2`, [manifest](../fixtures/meteorology/era5-dataset-v1/m1-scale-b-pbl-fluxes.dataset.json) |
| Analyses without the fluxes | All 11 equal the accepted stage B hashes |
| Prepared fields | 44 records in the [listing of `grib_ls`](../fixtures/meteorology/era5-dataset-v1/m1-scale-b-pbl-fluxes.inventory.txt) |
| Grid points with zero stress in both components | None |

The files are in `Prepared/ERA5/m1-scale-b-pbl-fluxes` below `FLEXPART_DATA_ROOT`, the logs in `Target/issue-623`.
To repeat it, use the `docker run` command of the [local acceptance](#local-acceptance) with the supplement as declaration.
This is evidence of the preparation. It admits no value scientifically.

#### Evidence of the Europe dataset

On 2026-12-27 `europe-21d-pbl-fluxes` was retrieved without a failed request and verified together with its complete base. It was
prepared once at `54e0df6301d47e3843c7b36bcde49d4ec58e04f1`, in the same image with the same `calc_etadot` and four workers, in 1 h 49 min.

| Check | Result |
| --- | --- |
| Raw data of the supplement | 43 files, 2,056 messages, 195,496,816 bytes, as planned |
| Raw data of the base | All 112 files valid, with the same hashes before and after the retrieval |
| Identity of the raw data | `202625f9278c2696bbd4663605415e8f009d7b1dba25b3a84ea28f9c465c353d` |
| Identity of the preparation | `20b0f148d42fc1d150fbb190546172ab1fd4b079ea23c1b1276a58d6a3f33220`, 171 analyses, 11,476,785,250 bytes. `verify` passed. |
| Analyses without the fluxes | All 171 equal the prepared base, identity `2fb54718feba3f3d7728735492228e866929f6a20ec695b3bef8a067ff5e5e0b` |
| Flux values | All agree with the `dapoly` equation within the packing of the file |

Range of the prepared values over all analyses and grid points, with the sign of the provider:

| Field | Minimum | Maximum |
| --- | ---: | ---: |
| `sshf`, W/m² | -499.2 | 222.3 |
| `ewss`, N/m² | -5.41 | 10.66 |
| `nsss`, N/m² | -9.64 | 6.83 |
| `ssr`, W/m² | -7.3 | 599.3 |

The extreme values were not examined further. As above, this is evidence of the preparation and admits no value scientifically.
The files are in `Prepared/ERA5/europe-21d-pbl-fluxes` below `FLEXPART_DATA_ROOT`, the logs in `Target/issue-622/europe-21d-pbl-fluxes`.

To repeat it, first complete and verify base and supplement as above. Then, in the same image:

```bash
python3 scripts/scale/prepare_era5_dataset.py --jobs 4 fixtures/meteorology/era5-dataset-v1/europe-21d-pbl-fluxes.json CALC_ETADOT FLEX_EXTRACT_CHECKOUT
```

It needs about 11.5 GB for the result, as much as the base.

## Failures and continuation

- A raw file becomes visible only with the right number of complete GRIB messages, together with its receipt.
  `retrieve` keeps good files and repeats only the failed ones. The retrieval is complete only if `verify-raw` passes.
- The preparation works in `<prepared_directory>.staging`. The final directory appears in one rename with all analyses
  and `dataset.json`. A repeated command keeps finished analyses if their inputs and bytes are the same.
- One writer holds a lock. After a kill or a power loss the lock stays. If that writer has really stopped, repeat with `--take-over`.
- A stored file that differs from its receipt is an error. It stays for inspection.
- Periods that ended less than 92 days ago are refused, because CDS may return preliminary data (ERA5T). The preparation
  also checks this in every message.
- Error texts are printed without the CDS key.

## Resources

Calculated by the dry run from the packing of accepted files:

| Dataset | Analyses | Raw | Prepared | Scratch of the preparation |
| --- | ---: | ---: | ---: | ---: |
| Stage B, 121 x 81 | 11 | 0.17 GB | 0.16 GB | 0.35 GB |
| Stage C, 201 x 141 | 19 | 0.78 GB | 0.76 GB | 0.97 GB |
| Europe, 281 x 169, 14 days | 115 | 7.80 GB | 7.68 GB | 1.60 GB |
| Europe, 281 x 169, 21 days | 171 | 11.61 GB | 11.42 GB | 1.60 GB |

`member.f32` would add 131 MB per Europe analysis, 22.5 GB over 21 days.

Memory does not grow with the period, because the preparation reads one UTC day at a time. Measured on synthetic
values with an unqualified build:

| Columns | One `calc_etadot` | Preparation tool, two analyses per day |
| ---: | ---: | ---: |
| 2,665 | 156 MB | 135 MB |
| 9,801 | 207 MB | 270 MB |
| 47,489 | 476 MB | 968 MB |

The estimate `preparation_memory_bytes` of `plan --jobs N` adds up a full day of raw messages, the checks and N processes.

## Manifest

`dataset.json` has the schema `flexpart-gpu.prepared-dataset.v1`. Example: the
[manifest of the accepted stage B](../fixtures/meteorology/era5-dataset-v1/m1-scale-b.dataset.json).

| Key | Content |
| --- | --- |
| `dataset_sha256` | Identity of the dataset: SHA-256 of the manifest without this key and `evidence`, as JSON with sorted keys and without spaces |
| `id`, `provider`, `coverage` | Declaration, product, period, interval and halo |
| `grid` | Fields of `HorizontalGrid` |
| `model_levels`, `hybrid_a_interface_pa`, `hybrid_b_interface` | 137 levels, 138 interfaces from top to bottom |
| `preprocessor` | Fields of `Preprocessor` of the decoder |
| `preparation` | flex_extract version and source hashes, ecCodes, namelist, `RRINT`, meaning of parameter 77 |
| `request_sha256`, `raw` | Every raw file with request and SHA-256 |
| `analyses` | In order of time: `valid_time_utc`, `valid_time_epoch_seconds`, `file` relative to the manifest, `bytes`, `sha256` of `complete.grib` |
| `evidence` | Results of the checks and optional hashes of `member.f32`. Not part of the identity. |

Two preparations of one declaration have the same identity only if all files are the same. The directories are not part of
it, so a dataset can move. `verify` derives times, requests and paths again from grid and period. Missing, repeated or
shifted analyses are therefore errors even if the identity in the file fits.

### Stage B without a new preparation

`adopt` checks the files of an accepted `preparation.json` and writes `dataset.json` next to it. The receipt stays unchanged:

```bash
python3 scripts/scale/era5_dataset.py adopt fixtures/meteorology/era5-dataset-v1/m1-scale-b.json "$PREPARED_STAGE_B"
```

## Handoff

- **#579 (loader):** one `PreparedAnalysis` is `grid`, both hybrid lists and `preprocessor` of the manifest with
  `sha256` and `valid_time_epoch_seconds` of the entry. The
  [test](../tests/prepared_flex_extract.rs) `test_prepared_dataset_manifest_declares_a_genuine_analysis` shows it.
  The loader must check `schema` and `dataset_sha256`, and that the analyses follow each other at the declared interval
  and enclose the run. The decoder checks the file hash, grid, time, levels and coefficients. Files are immutable after publication.
  Start with `adopt` on stage B, or with the committed manifest where no files are needed.
- **#572 (cache):** `dataset_sha256` names the dataset, `sha256` of an entry the source of one analysis. Key an analysis
  on the latter with the other parts that the [decoder](prepared-flex-extract-decoder.md#handoff) lists, not on
  the dataset. Then overlapping datasets can share entries.
- **Surface fluxes** (#624): the loader takes them from an extended dataset if `preparation.surface_fluxes` is exactly what this
  tool writes. The [decoder](prepared-flex-extract-decoder.md#surface-fluxes) makes the canonical fields.
- **Rain** is in `complete.grib` and verified, but the decoder does not use it.

## Local acceptance

This check reproduces the accepted Stage B files from the real raw data. It needs Docker, the raw
data in `$FLEXPART_DATA_ROOT/ERA5/ETEX-1994/complete-m1-scale-b` and a clean checkout of flex_extract at the
[pin](../reference/flex-extract.json) in `$FLEX_EXTRACT`. It retrieves nothing. First check the raw data:

```bash
python3 scripts/scale/era5_dataset.py verify-raw fixtures/meteorology/era5-dataset-v1/m1-scale-b.json
```

Copy the declaration to `$BUILD_PARENT/declaration.json` in a new build folder. Set only
`prepared_directory` to a new path relative to `FLEXPART_DATA_ROOT`. The output path is outside the identity,
so a reproduction can use a fresh destination every time. Build `calc_etadot` in the locked image:

```bash
docker run --rm --pull never --network none -v "$PWD:/repo:ro" -v "$FLEX_EXTRACT:/flex_extract:ro" -v "$BUILD_PARENT:/build" ghcr.io/grodahn/flexpart-gpu-oracle-flex-extract@sha256:48a1510aad40fea78ec8f1223a73b63045233cadf0a024fda33d8504fd63d7dc python3 /repo/scripts/flex_extract_probe.py build --checkout /flex_extract --out /build/calc_etadot
```

```bash
docker run --rm --pull never --network none -e FLEXPART_DATA_ROOT=/data -v "$PWD:/repo:ro" -v "$FLEX_EXTRACT:/flex_extract:ro" -v "$BUILD_PARENT:/build:ro" -v "$FLEXPART_DATA_ROOT:/data" ghcr.io/grodahn/flexpart-gpu-oracle-flex-extract@sha256:48a1510aad40fea78ec8f1223a73b63045233cadf0a024fda33d8504fd63d7dc python3 /repo/scripts/scale/prepare_era5_dataset.py --jobs 4 /build/declaration.json /build/calc_etadot/calc_etadot_fast.out /flex_extract
```

Set `$PREPARED` to the new output directory. Rehash the published files against the declaration and compare `raw`, `analyses` and
`dataset_sha256` with the [reference manifest](../fixtures/meteorology/era5-dataset-v1/m1-scale-b.dataset.json).

```bash
python3 scripts/scale/era5_dataset.py verify --declaration "$BUILD_PARENT/declaration.json" "$PREPARED/dataset.json"
```

PASS means exactly this identity, the one of the committed manifest:

```text
"dataset_sha256": "6a4cdf9747a76dfbc00333ccd53c26a6c2b1300ca25a4878f5dcdafa2c81a2f1"
```

It covers the raw hashes and all 11 `complete.grib`. #540 decoded files with the same hashes bit for bit
([receipt](../fixtures/meteorology/prepared-flex-extract-v1/stage-b.json)), so this check needs no second decode.
If the identity differs, compare `raw` and `analyses` of both manifests and report the first difference.

### Stage B receipt

On 2026-12-26 the offline run at `6803aced5558b0123902abfa1b2684cd60f1770c` verified all ten raw files
(169,078,114 bytes) and prepared eleven analyses (159,351,962 GRIB bytes) with four workers in the locked
image above. The clean `flex_extract` checkout was at `e0005c99ac81d12faa45a8ff799debbd592b0dc0`.
The rebuilt executable had SHA-256 `5fc45a08bd2ef3bdce939efb3d1b5afc739f7283fd2e7b04f8128f3299f0435e`.

The post-publication `verify` command passed. The entire identity-bearing manifest, including every raw
request and hash and every analysis timestamp, size and hash, equaled the committed manifest.
The eleven prepared GRIB hashes and eleven `fort.15` hashes also matched the existing #540 decoder
receipt. The published `dataset.json` has file SHA-256
`a2f391648bff3e099d314f503b9ce24d7168a59ba4f5ec79df5c94d358c3c1e2` and the dataset identity listed above.

Under `$FLEXPART_DATA_ROOT/Target/issue-578/acceptance-6803aced`, the retained evidence includes
`declaration.json`, `verify-raw.json`, `calc_etadot/result.json`, `prepare.log`, `prepared/dataset.json`,
`verify-prepared.json` and `compare-reference.json`. The output directory in the copied declaration
was the only declaration change.
