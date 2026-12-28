# Historical Europe ERA5 benchmark input (#611)

The [Europe declaration](../fixtures/meteorology/era5-dataset-v1/europe-21d.json)
selects ERA5 Complete over 25° W to 45° E and 30° N to 72° N. It uses a
281 × 169 grid at 0.25°, 137 model levels and three-hourly analyses. The
simulation interval is 2018-12-20 00:00 UTC through 2019-01-10 00:00 UTC.
The 171 planned analyses include one halo analysis at each end, from
2018-12-19 21:00 UTC through 2019-01-10 03:00 UTC. Required hourly rain
interval ends span 2018-12-19 20:00 UTC through 2019-01-10 05:00 UTC.

| Identity | Value |
| --- | --- |
| ID | `europe-21d` |
| Declaration file SHA-256 | `53adf7ffee807f83057ae288a9dde3b3741ef7caaf43f73244d6ce4e170c993a` |
| Planned request SHA-256 | `6798322b7e886a9f7f611e3240e8362ff67e5aed11da14c78be02b94cf442363` |
| Raw data and request receipts | `ERA5/europe-2018-12/complete/` |
| Prepared manifest | `Prepared/ERA5/europe-21d/dataset.json` |
| Local run evidence | `Target/issue-611/`, second check `Target/m2-completion/logs/611-*` |

Paths are relative to [`FLEXPART_DATA_ROOT`](meteorological-data-storage.md).
The [prepared dataset identity](era5-datasets.md#manifest) is calculated from
the published manifest and binds the raw and prepared files.

## Verified state

**The dataset is complete and verified.** The checks ran on 2026-12-27 and again, with the tools of `main`, on 2026-12-28.
All of them only read the published folders.

| Check | Result |
| --- | --- |
| Raw data, `verify-raw` | `COMPLETE`, all 112 requests, 11,605,368,170 bytes GRIB |
| Prepared data, `verify --declaration` | `COMPLETE`, 171 analyses, every file hashed, times and requests equal to the declaration |
| **Dataset SHA-256** | `2fb54718feba3f3d7728735492228e866929f6a20ec695b3bef8a067ff5e5e0b` |
| File SHA-256 of `dataset.json` | `6b7ccaa0c04b31d025ce644ec9bb969ad539ca1c386ad8c238a68855d1c1e931` |
| [Native loader](#native-loader-handoff), first and last analysis | Read with ecCodes 2.34.1. File and `fort.15` hashes equal the manifest. |

This proves the acquisition and preparation. It is no result of a simulation and no claim about FLEXPART parity.

### Disk and time

| Part | Size |
| --- | ---: |
| Raw GRIB files and 112 request receipts | 11,605,438,015 bytes |
| 171 prepared analyses and the manifest | 11,416,198,635 bytes |
| **Together** | **23,021,636,650 bytes** |

The staging folder of the preparation is gone. Its peak size was not measured; the plan estimates 1.6 GB.

| Work | Wall time | Source |
| --- | ---: | --- |
| Acquisition, 65 files, 2 parallel requests | 4 h 6 min | Start marker 2026-12-26 19:27:46 UTC to the last receipt before the interruption |
| Acquisition, other 47 files | at least 24 min | First to last receipt on 2026-12-27, 07:43:12 to 08:07:35 UTC. The restart itself was not logged. |
| Preparation, 4 workers | 1 h 24 min | Timer of the process, 5,050 s. It reused the one analysis of an earlier attempt that ended after 434 s with exit code 137. |

No file arrived for 8 h 9 min between the two parts. None of these times is part of the
[model runtime](benchmarks/europe-48h-50m-613.md).

### Tools

Host: CPython 3.12.10 and `cdsapi` 0.7.7 for the acquisition. Locked image of the preparation: Python 3.14.4, ecCodes 2.34.1,
gfortran 15.2.0. `flex_extract` was clean at `e0005c99ac81d12faa45a8ff799debbd592b0dc0`, and `calc_etadot_fast.out` had the hash
given below. The preparation scripts were those of `3c698127c3f8748672d3a9f887f9149bbdde03e7`.

## Plan and acquisition

These commands repeat the work elsewhere. Where the dataset exists, only `verify-raw` and `verify` are needed.

The plan has 112 raw requests. The estimated space requirement is
11,605,368,170 bytes raw, 11,415,925,458 bytes prepared GRIB and
1,602,341,600 bytes scratch, or 24,623,635,228 bytes in total. The largest
estimated raw file is 527,603,440 bytes. At four preparation workers,
the estimated memory requirement is 3,335,436,532 bytes. Check headroom
on the data volume and available RAM before running.

From the repository root in PowerShell, with the existing CDS credentials
available to the client and `cdsapi` installed:

```powershell
$declaration = 'fixtures/meteorology/era5-dataset-v1/europe-21d.json'
$evidence = Join-Path $env:FLEXPART_DATA_ROOT 'Target/issue-611'
New-Item -ItemType Directory -Force $evidence | Out-Null
python scripts/scale/era5_dataset.py plan --jobs 4 $declaration > "$evidence/plan.json"
python scripts/scale/era5_dataset.py retrieve --jobs 2 $declaration
python scripts/scale/era5_dataset.py verify-raw $declaration > "$evidence/verify-raw.json"
```

Require exit status zero from each command before continuing. On retry the
downloader verifies and reuses previously published files and receipts.
Use `--take-over` only after confirming that the prior writer has stopped
and that its staging lock or incomplete files remain. The raw verifier must
report `COMPLETE` with 112 files.

## Preparation and verification

Use the [pinned flex_extract checkout](../reference/flex-extract.json)
and the [locked Stage B build procedure](era5-datasets.md#local-acceptance)
to obtain `calc_etadot_fast.out`. Its SHA-256 must be
`5fc45a08bd2ef3bdce939efb3d1b5afc739f7283fd2e7b04f8128f3299f0435e`.
The verified Stage B executable with that hash can be reused. Set
`$flexExtract` to the clean checkout and `$calcDirectory` to the folder
containing the executable.

Wait for exclusive hardware timing on the host to finish. Hold the shared lock for the
preparation, including any build of the preprocessor on the host.
Run the following with the raw verification complete and the executable
available:

```powershell
$image = 'ghcr.io/grodahn/flexpart-gpu-oracle-flex-extract@sha256:48a1510aad40fea78ec8f1223a73b63045233cadf0a024fda33d8504fd63d7dc'
$lock = Join-Path $env:FLEXPART_DATA_ROOT 'Target/gpu-measurement.lock'
$manifest = Join-Path $env:FLEXPART_DATA_ROOT 'Prepared/ERA5/europe-21d/dataset.json'
New-Item -ItemType Directory -Path $lock -ErrorAction Stop | Out-Null
try {
    docker run --rm --pull never --network none -e FLEXPART_DATA_ROOT=/data `
        -v "${PWD}:/repo:ro" -v "${flexExtract}:/flex_extract:ro" `
        -v "${calcDirectory}:/calc:ro" -v "${env:FLEXPART_DATA_ROOT}:/data" `
        $image python3 /repo/scripts/scale/prepare_era5_dataset.py --jobs 4 `
        "/repo/$declaration" /calc/calc_etadot_fast.out /flex_extract
    if ($LASTEXITCODE -ne 0) { throw 'ERA5 preparation failed' }
    python scripts/scale/era5_dataset.py verify --declaration $declaration $manifest > "$evidence/verify-prepared.json"
    if ($LASTEXITCODE -ne 0) { throw 'Prepared ERA5 verification failed' }
} finally {
    Remove-Item -LiteralPath $lock -ErrorAction Stop
}
```

Pass the original declaration, without `--bundle`. Require exit status
zero and `COMPLETE` with 171 analyses from the prepared verifier. Compare
the raw hashes in the verified raw receipt and the prepared manifest, and
record both `dataset_sha256` and the file SHA-256 of `dataset.json`.
Record the actual raw, prepared and staging bytes and elapsed acquisition
and preparation times separately.

## Native loader handoff

The [native source](native-weather-loader.md#data-path) can check the first
and last analyses on the host. With [ecCodes configured](windows-eccodes.md),
save this probe as a temporary `examples/era5_endpoint_check.rs` in the
worktree:

```rust
use flexpart_gpu::simulation::weather::{PreparedDatasetSource, WeatherSource};
use serde_json::json;
use std::path::PathBuf;

fn main() -> anyhow::Result<()> {
    let path = PathBuf::from(std::env::args_os().nth(1).expect("dataset.json path"));
    let mut source = PreparedDatasetSource::open(&path)?;
    let identity = source.identity().expect("manifest identity").clone();
    let count = source.timeline().epochs().len();
    let mut endpoints = Vec::new();
    for index in [0, count - 1] {
        let epoch = source.timeline().epochs()[index];
        source.read(index).map_err(|error| anyhow::anyhow!("{error}"))?;
        let decoded = &source.provenance()[&epoch];
        endpoints.push(json!({
            "valid_time_epoch_seconds": epoch,
            "file_sha256": decoded.file_sha256,
            "file_bytes": decoded.file_bytes,
            "fort15_sha256": decoded.fort15_sha256,
            "eccodes_api_version": decoded.eccodes_api_version,
        }));
    }
    println!("{}", serde_json::to_string_pretty(&json!({
        "dataset_sha256": identity.dataset_sha256,
        "analysis_count": count,
        "endpoints": endpoints,
    }))?);
    Ok(())
}
```

```powershell
cargo run --locked --features eccodes --example era5_endpoint_check -- $manifest > "$evidence/native-endpoints.json"
```

Require exit status zero, 171 analyses and endpoint epochs
`1545253200` and `1547089200`. Match their file SHA-256 values to the
verified manifest and the `fort15_sha256` values to its preparation evidence.
Keep the probe output with the local run evidence.

## Consumers

Both use the prepared manifest above with its dataset SHA-256. Keep the manifest and its GRIB files together.

- [#613](benchmarks/europe-48h-50m-613.md) used 2018-12-20 00:00 UTC to 2018-12-22 00:00 UTC.
- [#614](benchmarks/europe-21d-50m-614.md) uses the complete period to 2019-01-10 00:00 UTC. It is prepared and has not run.
