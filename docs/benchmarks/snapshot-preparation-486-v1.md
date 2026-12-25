# Preparing an analysis without hashing its snapshot again (#486)

A snapshot that already carries its identity is no longer hashed during preparation. A 24 h run with
9 analyses takes **10.1 s instead of 20.2 s**, and all results are bit-identical. This is no parity
claim and changes nothing in the accepted M1 evidence.

## Result

Workload [`M1-SCALE-B-466-v1`](../../fixtures/scale/m1-scale-b-v1.json): 121 x 81 nodes, 138
interfaces, real ERA5, 24 h, 1,000 particles, Vulkan on an NVIDIA MX150. Medians with minimum and
maximum of 3 processes each.

| Quantity, 24 h run | Before | After | Saved |
| --- | ---: | ---: | ---: |
| Model time | 20.19 s (20.14 to 20.55) | 10.15 s (9.93 to 10.16) | 10.04 s |
| Meteorology on the host, complete | 19.51 s (19.46 to 19.87) | 9.69 s (9.55 to 9.71) | 9.82 s |
| of this: geometry (`geometry_ms`) | 5.20 s (5.16 to 5.31) | 1.98 s (1.96 to 1.99) | 3.22 s |
| of this: U, V and W (`upload_encode_submit_ms`) | 7.95 s (7.92 to 8.11) | 1.54 s (1.52 to 1.54) | 6.41 s |
| Complete snapshot hashes | 36 | 9 | 27 |

| Quantity, one analysis | Before | After |
| --- | ---: | ---: |
| `geometry_ms` | 577 ms (574 to 587) | 220 ms (217 to 221) |
| `upload_encode_submit_ms` | 883 ms (880 to 898) | 170 ms (168 to 171) |

The estimate in #486 was about 10 s. The two changed parts save **9.63 s** together, which is 0.36 s
for each of the 27 hashes and agrees with the 0.36 s that one hash takes. The other 0.4 s are
shorter device waits and steps. This change does not touch them, and their cause was not examined.

The 9 remaining hashes are the one identity of each analysis, computed when it is loaded.

## Host memory

Counted in a separate program with a counting allocator, for one analysis:

| | Before | After |
| --- | ---: | ---: |
| Allocated during geometry | 266 MB | 132 MB |
| Allocated during the uploads | 322 MB | 54 MB |
| Highest additional memory during geometry | 99 MB | 71 MB |
| Highest additional memory during the uploads | 67 MB | 22 MB |
| Highest heap use of the complete run | 323 MB | 323 MB |

- **The peak of the run does not fall.** It occurs outside these two parts. The peak working set is
  also the same, 545 MB.
- **The peak of committed memory is higher:** 974 MB instead of 907 MB, in all three runs. The
  counted heap does not show this, so it comes from outside the Rust allocator. The cause is not known.

## What changed

Geometry reconstruction and the uploads of U, V and W accept a
[`SnapshotSource`](../../src/meteorology/identity.rs), as bracket adoption does since #473.

- **`IdentifiedSnapshot`:** lends the identity that was computed from its immutable data.
- **Plain `Snapshot`:** is hashed in each of the three steps, as before.
- **No new way to state an identity:** the trait is sealed, and no function takes a hash.

The hash function, the recorded identities, their comparisons, the canonical data and the
reconstruction are the same. There is no cache across simulations; that stays with #167.

## Checks

| Requirement | Check | Result |
| --- | --- | --- |
| No repeated hash | [`preparation_identity_tests`](../../src/gpu/meteorology/preparation_identity_tests.rs), counted for geometry, U/V and W | 0, 0, 0 with a carried identity |
| Plain data are still checked | same test | 1, 1, 1 |
| Same preparation for both sources | same test | geometry, identities and prepared winds are bit-identical |
| Changed data are rejected | same file: one wind value by one bit, one level coordinate by one bit, the time stamps | U/V and W uploads reject changed data with the old geometry, and the original data with the changed geometry. The W upload also rejects changed data with their own geometry for the old U/V. Each case ran with plain and with identified data |
| The tests can fail | a copy with an additional hash in the U/V upload and without the comparisons in the W upload | both tests fail |
| Values unchanged | 24 cases of #466 on Vulkan, two runs, 2,304 particle-steps each | bit-identical to the accepted run: positions, fates, mass ledgers, heights and prepared winds |
| M1 device observation unchanged | [`m1_regression.py`](../../scripts/corpus/m1_regression.py), five cases of #446 | 81,848 values, 0 differ. This is no registered result |

The counter covers every function that hashes a complete snapshot. The numbers of the 24 h run come
from the same counters in a temporary build.

## M1 registration

`shared_height.rs`, `shared_height_w.rs` and `gpu/meteorology.rs` are bound by the M1 registration
and had already changed after its execution. Their new state is
[recorded](../research/m1-trajectory-registration-292.md#bound-sources-that-changed-after-the-execution).
The registration and its evidence are untouched. A new registered run stays blocked until the
maintainer accepts a new binding (#499).

## Limits

- One laptop, one workload and 1,000 particles. The saving depends on the number and size of the
  analyses, not on the particles.
- A caller saves time only if it creates the `IdentifiedSnapshot` before the preparation.
  `m1-scale-run` does, `bench-canonical` still passes plain snapshots.
- `CanonicalGpuField::upload`, the diagnostic path for native fields, still hashes for itself.
- Meteorology still takes most of this run. The largest parts are now loading with the one hash
  (4.3 s), geometry (2.0 s), bracket adoption (1.7 s) and the uploads (1.5 s).

## Receipts and reproduction

[`receipt.json`](../../fixtures/scale/snapshot-preparation-486-v1/receipt.json) holds every run, the
counts, programs and revisions, and
[`repeat-466.json`](../../fixtures/scale/snapshot-preparation-486-v1/repeat-466.json) the comparison
of the 24 cases. [`m1-regression-446.json`](../../fixtures/scale/snapshot-preparation-486-v1/m1-regression-446.json)
is marked `dirty` because this report was not committed yet; the source code was `e1d0715`. "Before" is `d9d84d7`, "after" is `e1d0715`. One warm-up run for each side is excluded, and
the order alternated. No build ran during the times. Raw reports are in `Target/issue-486` under
`FLEXPART_DATA_ROOT`.

```text
cargo test --lib preparation_identity_tests
python scripts/scale/m1_scale.py stage fixtures/scale/m1-scale-b-v1.json <prepared> <m1-scale-run> <run>
python scripts/scale/m1_scale.py candidate <run>
python scripts/scale/m1_scale.py repeat <run> <accepted run of #466>
python scripts/scale/m1_scale_performance.py <run> <new directory> --particles 1000 --scopes ledger --engines candidate --repetitions 1 --no-warmup
python scripts/corpus/m1_regression.py <accepted run of #446> <new directory>
```
