# Packing the wind lanes in storage order (#571)

The host now writes the upload lanes of U, V and W plane by plane. **Packing nine analyses takes 0.087 s instead of
0.374 s**, and the reader of `member.f32` needs 27 MB less memory for each analysis. All results are bit-identical.
This is no parity claim.

## Result

Stage B of [#466](../../fixtures/scale/m1-scale-b-v1.json): 24 h, nine analyses of 121 x 81 x 137, NVIDIA MX150 with
Vulkan, i7-9850H. Three processes for each side in alternating order. Median with minimum and maximum, seconds for
all nine analyses.

| Part, measured alone in the [probe](../../src/bin/m1-scale-run/preparation_cost.rs) | Before | After |
| --- | ---: | ---: |
| Packing U/V | 0.270 (0.268-0.272) | **0.047** (0.047-0.048) |
| Packing W | 0.104 (0.103-0.105) | **0.039** (0.039-0.040) |
| Decoding `member.f32` | 0.080 | **0.047** (0.046-0.048) |

| Complete run, 1,000,000 particles, ledger only | Before | After |
| --- | ---: | ---: |
| Upload of U, V and W, with packing | 1.71 (1.63-1.84) | **1.36** (1.36-1.37) |
| Reading, check and identity | 2.24 (2.12-2.40) | 2.13 (2.06-2.21) |
| Vertical geometry, not changed | 1.43 (1.29-1.45) | 1.33 (1.28-1.37) |
| Weather preparation, complete | 5.98 (5.57-6.29) | 5.36 (5.19-5.51) |
| Transport | 2.41 (2.41-2.44) | 2.43 (2.39-2.43) |
| **Model time** | 8.43 (8.06-8.75) | **7.84** (7.66-7.95) |

- **About 0.3 s of the run come from this change.** The probe gives 0.29 s for the packing and 0.03 s for the decoder.
- The model time fell by 0.59 s, but unchanged parts such as the geometry were also faster in these runs. That part
  is scatter of the laptop and no gain.
- W was measured on its own. It had no vectors for each column, but the same access across the storage order.

## Memory and copies, for each analysis

| | Before | After |
| --- | ---: | ---: |
| Reader: allocations | 54 | 53 |
| Reader: requested, also its peak | 81.4 MB | **54.3 MB** |
| Reader: sample data written | 54.3 MB | 27.1 MB |
| U/V upload: allocations | 39,265 | **60** |
| U/V upload: requested | 43.1 MB | **21.7 MB** |
| U/V upload: peak | 21.7 MB | 21.7 MB |
| W upload: allocations and requested | 28, 10.8 MB | 28, 10.8 MB |
| **Host peak of the complete process** (working set) | 823 MiB | **823 MiB** |

**The peak of the process does not fall**, and its commit is also equal (1,311 and 1,310 MiB). So it must occur outside
of the parts that changed. Where was not examined.

## What changed

- [`native_center_lanes`](../../src/gpu/shared_height.rs) and
  [`physical_interface_lanes`](../../src/gpu/shared_height_w.rs) read whole planes of the geometry and the fields.
  Order and bits of the lanes, their digests, the target identity and the reuse checks are the same.
- **The same rejections.** The U/V loop only notes that a check failed. The old check for each column then names the
  first failure, so the message is the one of before.
- The runtime view lends the heights of one plane (`level_heights_agl_m`, `interface_heights_agl_m`).
- `read_bundle` decodes each field from the bytes after their hash is verified. It computes the expected size with
  checked arithmetic. Before, sizes that overflow could wrap in a release build.

The packing serves both readers. The decoder serves `member.f32` only; the
[native GRIB reader](../native-weather-loader.md) does not use it, so nothing more was optimized there.

## Checks

| Requirement | Check | Result |
| --- | --- | --- |
| Lanes, both storage orders of the levels | [`lane_packing_tests`](../../src/gpu/meteorology/lane_packing_tests.rs) against the column loop of before | every bit equal |
| First rejection | same file: 14 damaged U/V inputs, several with two faults, and 6 for W | same errors |
| Lane digests on real data | the probe rebuilds the lanes of all nine analyses, before and after | equal to the production digests |
| Fields | the probe compares the decoded fields of all nine analyses | equal |
| Bundle files | [tests of `m1-scale-run`](../../src/bin/m1-scale-run.rs): truncated, extended, wrong hash, wrong layout, overflow, bits of special values, nonfinite values | rejected, or kept bit by bit |
| 24 cases of #466, two runs | positions, fates, ledgers, heights, prepared U, V and W | bit-identical |
| 1,000,000 particles after 24 h | final particles `77cd286b...35fb`, all ledger records, heights | bit-identical, also to [V3](integrated-transport-v3.md) |
| M1 device observation, five cases of #446 | 81,796 values | 0 differ. This is no registered result |

One old property stays as it was: a bundle with one to three additional bytes is accepted if its receipt names the
hash of exactly this file.

## Not adopted

- **Access to single points in storage order**, as in the experiment of
  [#570](../research/meteorology-preparation-cost-570.md): 0.069 s for U/V in the same campaign. Whole planes take 0.047 s.
- **Decoding while the file is read**, without the buffer of the file. Fields would exist before the hash is verified,
  and only the old input path would gain.
- **Packing directly into mapped GPU memory** was not tried. The digest reads the same bytes again, and the copy
  takes only 0.02 s.

Validation, hashing, geometry threads and caching belong to #586, #587, #588 and #572.

## Limits

- One laptop, one grid. The times are of revision `741d1d98`. The comparisons of the results ran on the merge with
  #577, which was not timed. The geometry workers of [#588](geometry-workers-588-v1.md) came later and are in none of these times.
- `gpu/shared_height.rs` and `gpu/shared_height_w.rs` are bound by the M1 registration. Their new state is
  [recorded](../research/m1-trajectory-registration-292.md#bound-sources-that-changed-after-the-execution); the
  registration and its evidence are untouched.

## Receipts and reproduction

[`receipt.json`](../../fixtures/scale/meteorology-packing-571-v1/receipt.json) holds all runs, programs and revisions.
Beside it are the comparisons with [#466](../../fixtures/scale/meteorology-packing-571-v1/repeat-466.json) and
[#446](../../fixtures/scale/meteorology-packing-571-v1/m1-regression-446.json). Raw data are in `Target/issue-571` under
`FLEXPART_DATA_ROOT`. The campaign held `gpu-measurement.lock`. It checked for running builds before, between and
after its two parts, and found none.

```text
cargo test --lib lane_packing
cargo test --bin m1-scale-run
python scripts/scale/m1_scale.py stage fixtures/scale/m1-scale-b-v1.json <prepared> <m1-scale-run> <stage>
python scripts/scale/m1_scale_performance.py <stage> <new directory> --before <stage before> --engines before candidate --particles 1000000 --scopes ledger
python scripts/scale/meteorology_preparation_cost.py run <prepared> <new directory> <test program before> <test program>
python scripts/scale/m1_scale.py candidate <stage>
python scripts/scale/m1_scale.py repeat <stage> <accepted run of #466>
python scripts/corpus/m1_regression.py <accepted run of #446> <new directory>
```
