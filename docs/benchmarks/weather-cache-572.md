# Cache of prepared analyses, stage B on the MX150 (#572)

**Result: with all nine analyses in the cache, three sequential batches take 14.06 s instead of 20.75 s. With four analyses they take 17.28 s.** Particles and ledgers are equal in all runs. The cache is [off by default](../weather-cache.md). This is no parity claim.

- **What is saved:** only weather preparation. Transport takes 10.0 s in every arm.
- **What it costs:** 536 MB of host memory and 147 MB of device memory for all nine analyses.
- **Native GRIB gains more:** 20.9 s instead of 40.3 s, because decoding is the largest part of its preparation.

## Setup

| Item | Value |
| --- | --- |
| Workload | [`M1-SCALE-B-SPREAD-574-v1`](../../fixtures/scale/m1-scale-b-spread-v1.json): 24 h, steps of 900 s, 1,000,000 particles, seed 3, nine analyses per pass |
| Batches | 400,000, 400,000 and 200,000 particles, one after the other |
| Program | commit `71aafa9f`, wgpu 31.0.1, release build |
| Device | NVIDIA GeForce MX150, driver 582.42, Vulkan |
| Processes | one warm-up, three timed per arm in alternating order, one more per arm for memory |
| Isolation | `gpu-measurement.lock` held for the whole campaign, no build beside it |

| Arm | Budget, host / device bytes | Entries |
| --- | ---: | ---: |
| A, no cache | 0 / 0 | 0 |
| B, partial | 240,000,000 / 65,600,000 | 4 |
| C, complete | 540,000,000 / 147,600,000 | 9 |

## Time

Seconds, median with minimum and maximum of three processes.

| | A, no cache | B, 4 of 9 | C, 9 of 9 |
| --- | ---: | ---: | ---: |
| **Process** | 20.75 (19.85-20.96) | 17.28 (17.25-17.50) | **14.06 (13.97-14.14)** |
| Model | 20.09 (19.22-20.25) | 16.68 (16.59-16.85) | 13.42 (13.35-13.52) |
| Weather preparation | 9.33 (8.51-9.49) | 6.06 (5.99-6.23) | 2.82 (2.80-2.97) |
| Bracket adoption | 0.23 (0.20-0.23) | 0.21 (0.20-0.21) | 0.22 (0.21-0.22) |
| Transport with ledger | 10.06 (10.05-10.06) | 10.02 (10.02-10.03) | 10.02 (10.02-10.05) |

| Per batch | A | B | C |
| --- | --- | --- | --- |
| Complete preparations | 9 + 9 + 9 = 27 | 9 + 5 + 5 = 19 | 9 + 0 + 0 = 9 |
| Hits | 0 + 0 + 0 | 0 + 4 + 4 | 0 + 9 + 9 |
| Hit rate, all requests | 0 % | 30 % | 67 % |
| Evictions | 0 | 0 | 0 |

- The saving of C in weather preparation is 6.5 s, or 0.36 s for each of the 18 avoided preparations. B avoids 8 and saves 3.3 s.
- In the second and third batch of C, weather takes less than 0.01 s.
- [#577](cohort-scheduler-577.md) measured 5.5 s of extra weather time for sequential batches, with wgpu 24 and another build. The cache removes this repetition completely.

## Memory

Four different quantities. They must not be added or compared as if they were one. MB are 10^6 bytes.

| MB | A | B | C | Kind |
| --- | ---: | ---: | ---: | --- |
| Cache content, device | 0 | 65.2 | 146.8 | requested bytes |
| Cache content, host | 0 | 238.0 | 535.6 | requested bytes |
| Peak in the plan, device | 361.3 | 426.5 | 459.2 | requested bytes, calculated |
| Peak in the plan, host | 263.9 | 503.9 | 803.9 | requested bytes, calculated |
| Allocator, in use | 137.2 | 191.6 | 240.5 | largest of 24 samples, one per bracket |
| Allocator, reserved | 503.3 | 541.7 | 541.7 | the same samples |
| Process, dedicated + shared GPU | 529.5 | 529.5 | 529.5 | largest of 13 to 18 samples |
| Process, host working set | 384.8 | 633.3 | 785.4 | the same samples |

- The plan of C grows by 97.9 MB, not by 146.8 MB: three of the nine analyses are already in the plan of the bracket and its loader.
- The allocator reserves blocks. The cache fills blocks that A has reserved too, so B and C reserve only 38.4 MB more.
- The process samples show no difference between the arms. They are coarse and can miss short peaks. This does not prove that the cache needs no more memory.
- All arms, also A, use more device memory than their plan. The plan counts requested bytes; the difference belongs to the reserve of the budget, which this change does not set.

## Equality

| Compared | Result |
| --- | --- |
| Final particles of all 13 processes and of the five below | `d29ff2ea…2c3`, equal to the V3 reference |
| Mass ledger with all 97 boundaries, all 18 processes | `8a01c69f…299`, equal to #577 and #600 |
| Common heights, native GRIB and bundles | equal |
| Snapshot and motion digests of the nine native analyses, with and without cache | equal |

The [tests of the contract](../weather-cache.md#evidence) compare winds, heights, identities, ledgers and time boundaries for more partitions and budgets.

## Native GRIB

The same workload from `complete.grib` with ecCodes 2.34.1. Two processes per arm, so these times are indicative.

| Seconds | No cache | 9 of 9 | Bundles, 9 of 9 |
| --- | ---: | ---: | ---: |
| Process | 39.73, 40.94 | 20.84, 20.96 | 15.71 |
| Weather preparation | 28.42, 29.53 | 9.69, 9.79 | 3.96 |
| of which reading, decoding and file digest | 24.11, 25.13 | 8.26, 8.35 | 2.15 |

The bundle run is a single process without warm-up, from another copy of the data. The campaign above is the better value for bundles.

## Is a persistent cache worth it?

It could only shorten the first pass, which the cache in memory does not avoid.

| First pass | Weather today | A persistent cache could avoid |
| --- | ---: | --- |
| Native GRIB | 9.7 s | up to about 6.9 s (*estimate*: the difference to bundles, which are already decoded) |
| Bundles | 2.8 s | geometry, 0.6 s. Its result has 37.8 MB per analysis, which must be read and hashed instead, so little or nothing remains (*estimate*) |

- **It helps only for repeated runs on the same native files.** Bundles already are such a store of decoded fields.
- It would need its own digests for transformations, kernels, precision and backend, which one process does not need.
- It stays in the scope of [#167](https://github.com/Grodahn/flexpart-gpu/issues/167). Nothing of it is implemented here.

## Limits

- One device, one backend, one workload. DX12 and other adapters have the functional tests only.
- The gain is proportional to the number of sequential batches. A run with one batch gains nothing and only pays the memory.
- Three processes per arm. The range of A is wider than that of B and C, from weather preparation. It is still far from the values of B.

## Reproduce

```powershell
python scripts/scale/m1_scale.py stage fixtures/scale/m1-scale-b-spread-v1.json <prepared-b> <m1-scale-run.exe> <stage>
python scripts/scale/m1_scale_cohorts.py run <stage> <campaign> --arms sequential cached-part cached-all
python scripts/scale/m1_scale_cohorts.py report <campaign> <report.json> --particles-sha256 d29ff2eac946c15b8f95125a40749049faa21b61ae06384b6a546774132292c3
```

For native files, build with `--features eccodes` and run `m1-scale-run --native-grib --weather-cache 540000000 147600000 cohorts ...`.

Local receipts are in `Target/issue-572` under `FLEXPART_DATA_ROOT`:

| File | SHA-256 |
| --- | --- |
| `wgpu31-71aafa9f/stage/stage.json` | `a672753aedeebd0206d3323171009ead018cf6956e423805cdf296f2ef1e3b5a` |
| `wgpu31-71aafa9f/campaign/campaign.json` | `2381d9601b559eed6f7afbf314855a0c815a2dbc894e328f529848c1a87a5cc3` |
| `wgpu31-71aafa9f/report.json` | `53e61919eb29fdc9e3cc66ad90c8b213d994137c25789395d6edcbe29a344784` |
| Program of the campaign | `e76695660b4b4dff83160775f960184d991e4135b7d868c10e0705c83bbf51f1` |
| Program for native files | `e9d7bca61f6ce1b08c983f1f829804ccdf580d540fc92cecec5dca6edf59a892` |
