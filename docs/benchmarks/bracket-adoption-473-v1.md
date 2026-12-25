# Identity and adoption of a meteorology bracket (#473)

The driver adopted each bracket by hashing both complete snapshots four times through JSON. An adopted bracket now uses the identity that was computed once from immutable data. The hash function, every recorded identity and all field values stay the same. This is no parity claim and changes nothing in the accepted M1 evidence.

## Result

Workload [`M1-SCALE-B-466-v1`](../../fixtures/scale/m1-scale-b-v1.json): 121 x 81 nodes, 138 interfaces, real ERA5 analyses, Vulkan on an NVIDIA MX150. Medians with minimum and maximum of 3 processes each.

| Quantity | Before | After |
| --- | ---: | ---: |
| Adoption of one bracket | 3294 ms (3247 to 3320) | 235 ms (234 to 238) |
| Complete snapshot encodings and hashes per bracket | 8 | 0 |
| Host memory allocated during one adoption | 1281 MB | 207 MB |
| Highest additional host memory during one adoption | 231 MB | 201 MB |
| Host memory that the adopted bracket keeps | 196 MB | 196 MB |
| Adoption of all 8 brackets, 24 h run, 1,000 particles | 27.7 s (27.0 to 30.4) | 2.1 s (2.0 to 2.3) |
| Reading, decoding and hashing 9 analyses in that run | 1.2 s (1.2 to 1.4) | 4.7 s (4.7 to 5.3) |
| Model time of that run | 62.5 s (62.4 to 71.1) | 38.1 s (37.0 to 43.5) |

The identity is not free: it is now computed once when the caller loads an analysis, about 0.38 s each. The run therefore saves 25.7 s of adoption and pays 3.5 s of this back at loading.

The runs before and after alternate. Both sides use the transport of `aff6740`, before the faster sampling of #471. A build of another task overlapped the third pair, which gives the highest values on both sides. Two earlier attempts were discarded, because foreign load also slowed the parts that this change does not touch, in one of them by about 45 %.

## Cause

One bracket needed 8 complete passes: 2 snapshots, each hashed for the bracket identity and again for U, V and W. The host timers for one snapshot, on the original library:

| Part | Time | Share of one adoption (8 passes) |
| --- | ---: | ---: |
| JSON encoding, 21.7 MB of values to 59.6 MB of text | 147 ms | 36 % |
| SHA-256 of that text | 230 ms | 56 % |
| Everything else: 6 snapshot copies, validation, zero planes, time and geometry checks | | 8 % |

Each encoding also grows a text buffer to 64 MiB. A binary encoding would remove at most the first part and would change every recorded identity. Computing the same hash fewer times removes both.

## Decision

[`IdentifiedSnapshot`](../../src/meteorology/identity.rs) owns a snapshot read-only together with the SHA-256 computed from exactly these data. The bracket accepts it, or a plain snapshot, which it hashes once. The rules that keep the check strict:

- No constructor takes a hash. The type cannot be deserialized and gives no mutable access. `into_snapshot` returns the data and drops the identity.
- A `SnapshotRef` borrows data and identity together, so the data cannot change while the identity is used. The trait behind it is sealed.
- Adoption still compares the identity with the geometry lineage and with the prepared U/V owner, and still checks grid, times, field identities, targets and motion for each component. Nothing is accepted by file name, pointer or time stamp.
- Data without an identity are hashed. There is no path that skips the check.

There is no cache and no new hash. A cache across simulations stays with #167.

## Checks

| Requirement | Check | Result |
| --- | --- | --- |
| Identity follows the data | [`meteorology::identity::tests`](../../src/meteorology/identity.rs) | One bit of a value, a level, a time stamp, the grid, a field identity, the field order and a missing field each give another identity. |
| Changed sources are rejected | [`bracket_identity_tests`](../../src/gpu/meteorology/bracket_identity_tests.rs), driver on Vulkan | One wind value by one bit, one level coordinate by one bit, one terrain height, validity time, grid, exchanged U and V, stale lineage, other U/V and other W are rejected for the expected reason, with and without a carried identity. |
| No repeated hash | same test | 0 hashes with a carried identity, 2 for plain data. |
| Values unchanged | 24 science cases of #466 on Vulkan, two runs | Positions, fates, mass ledgers, heights and the prepared winds of all 9 analyses are bit-identical to the retained runs of #466, before and after the merge with #471. |
| M1 device observation unchanged | [`m1_regression.py`](../../scripts/corpus/m1_regression.py) on the merged code, five cases of #446 | 81,848 compared values, 0 differ. This is no registered result. |

## M1 registration

Three sources that the M1 registration binds have changed: `shared_uv.rs`, `shared_w.rs` and `timeloop/meteorology.rs`. No accepted identity changes. The registration, the evidence of #446 and its report stay untouched and verify as before, because they belong to commit `e9991aad`.

A new registered M1 execution is blocked at these three sources. That is intended. It needs a new binding, its acceptance by the maintainer and new paired evidence, as described in the [registration report](../research/m1-trajectory-registration-292.md#bound-sources-that-changed-after-the-execution). This work grants none of them.

## Remaining limits

- Preparation of one analysis still hashes the snapshot three times: geometry reconstruction, U/V upload and W upload, about 1.1 s of 2.1 s. These functions are bound by the M1 registration too, and preparation belongs to #167. (#486 removed these three hashes later, see [its report](snapshot-preparation-486-v1.md).)
- About 0.23 s of the adoption remains. It copies each snapshot three times and creates empty planes for the prepared components.
- The diagnostic path that uploads native fields (`CanonicalGpuField::upload`) still hashes for itself.
- Only one machine was measured.

## Receipts and reproduction

Numbers are in [`receipt.json`](../../fixtures/scale/bracket-adoption-473-v1/receipt.json). The host memory was counted with a temporary allocator that is not part of the repository. Raw reports are in `Target/issue-473`.

```text
cargo build --release --locked --bin m1-scale-run
m1-scale-run adoption fixtures/scale/m1-scale-b-v1.json <prepared> <new directory> 3
python scripts/scale/m1_scale.py stage fixtures/scale/m1-scale-b-v1.json <prepared> <executable> <run>
python scripts/scale/m1_scale.py candidate <run>
python scripts/scale/m1_scale.py repeat <run> <run of #466>
python scripts/scale/m1_scale_performance.py <run> <new directory> --particles 1000 --scopes ledger --engines candidate
python scripts/corpus/m1_regression.py <accepted #446 run> <new directory>
```

The `adoption` command needs the runner environment of `CANDIDATE_ENV` in [`m1_scale.py`](../../scripts/scale/m1_scale.py). "Before" is commit `768c670`: the library of `aff6740` with the `adoption` mode added to the runner.
