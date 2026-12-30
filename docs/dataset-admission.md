# Admission of a prepared dataset (#813)

`m1-scale-run audit` prepares every analysis of a `dataset.json` on the host, as a run does, and writes a receipt. It needs no
device and no workload. Run 1 of [#614](https://github.com/Grodahn/flexpart-gpu/issues/614) ended after 254 s at the first of three analyses that the
decoder rejected. The audit finds all of them before a run.

| Claim | Owner |
| --- | --- |
| Files: bytes, hashes, headers, coverage | [`era5_dataset.py verify`](era5-datasets.md) |
| Values: each value of each canonical field is in its domain, and each normalization is counted and located | this audit |
| Admission: decoder, identity and vertical geometry of a run accept every analysis | this audit |
| Upload, kernels, derived fields | **not checked here**; the run checks its device status itself |

The audit has no decoder and no domain rule of its own. [`DatasetAdmission`](../src/simulation/weather/admission.rs) calls the host preparation of the
[weather stream](native-weather-loader.md). Only after a rejection by the canonical contract it asks the same decoder and the same rule again, for all
rejected values instead of the first one.

## Command

```powershell
target/release/m1-scale-run.exe audit $env:FLEXPART_DATA_ROOT/Prepared/ERA5/europe-21d/dataset.json out/audit 6
```

The last argument is the number of processes, 1 to 16. The result does not depend on it. ecCodes decodes one file at a time in a process, and each process holds one
analysis at a time. The output folder must not exist.

| File | Meaning |
| --- | --- |
| `admission.json`, `ADMITTED` | The receipt. Every analysis was accepted. Exit code 0 |
| `rejection.json`, `REJECTED` | At least one analysis was not. `rejected` has the first cause, the number of rejected values, and field, level, position and value of the first 10,000 for each analysis. Exit code 1 |
| neither | The audit is incomplete: a missing file, a failed process, an analysis without a result. Exit code 1 |

`part-N.json` is the result of one process and no receipt.

## Receipt

| Key | Content |
| --- | --- |
| `schema` | Version of the audit, `flexpart-gpu.dataset-admission.v1` |
| `dataset`, `program`, `decoder_ids` | `dataset_sha256`; hash of the program, ecCodes version, canonical schema; [decoder](prepared-flex-extract-decoder.md) |
| `analyses` | Time, file digest and canonical identity of every analysis |
| `fields` | Number of values and extrema of each field with time, level and position |
| `normalizations` | Cells with [negative humidity](prepared-flex-extract-decoder.md#negative-humidity) and their values, clipped solar radiation, cells without stress |
| `measurement` | Processes, time and memory. It is no part of the claim |

The source revision is not in the receipt, because a program does not know it. The hash of the program identifies the code, and the execution file of a campaign names its revision.

**Validity:** exactly this dataset, program, decoder, schema and ecCodes version. [`dataset_admission.py`](../scripts/scale/dataset_admission.py) compares them and
refuses every other combination:

```powershell
python scripts/scale/dataset_admission.py out/audit/admission.json $env:FLEXPART_DATA_ROOT/Prepared/ERA5/europe-21d/dataset.json target/release/m1-scale-run.exe
```

A receipt replaces no check of a run. The run still verifies each file when it reads it.

The [guarded start of #614](benchmarks/europe-21d-50m-614-run-2.md) refuses a run without such a receipt.

## Verification

```powershell
cargo test --locked --features eccodes --test dataset_admission -- --test-threads=1
```

```powershell
cargo test --locked --features eccodes --bin m1-scale-run dataset_audit
```

```powershell
python scripts/scale/test_dataset_admission.py
```

The tests run the real program on five synthetic analyses. They compare the identities with an ordinary read, and cover several rejected values, a damaged and a missing file, and missing or foreign parts.

## Result for the Europe datasets

Local run on 2026-12-30, Windows, ecCodes 2.34.1, release build of the change of #813, six processes. These are results of that program. A campaign needs a receipt of its own program.

| | [`europe-21d`](era5-europe-21d.md) | `europe-21d-pbl-fluxes` |
| --- | ---: | ---: |
| `dataset_sha256` | `2fb54718…` | `20b0f148…` |
| Analyses admitted | 171 of 171 | 171 of 171 |
| Rejected values | 0 | 0 |
| Cells with negative humidity set to zero | 11 | 11 |
| Negative solar radiation set to zero | no such field | 2,235,707 |
| Cells without stress | no such field | 0 |
| Time | 116 s | 121 s |
| Peak memory of a process | 357 MB | 358 MB |

- The 11 cells, their times and their source values equal the [independent decode](../fixtures/meteorology/prepared-flex-extract-v1/europe-negative-humidity.json) and the [investigation of #614](research/era5-input-domain-614.md).
- **Bounded memory:** one process for all 171 analyses had a peak of 356,274,176 bytes after three analyses and of 357,924,864 after the last one. Its receipt is the same, and it needed 464 s.

**Level:** host only. No device result, no transport and no parity claim.
