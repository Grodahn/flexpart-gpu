# One complete validation for each immutable snapshot (#586)

Stage B of #466 validated its nine weather analyses 91 times. Now it validates each one once.
The adoption of the eight brackets takes 0.06 s instead of 0.40 s, and all results are bit-identical.

"Before" is `6803aced`, "now" is `00bfa121`. They differ only in this change; neither contains #571 or #588.

## What changed

`Snapshot::validate` has two parts:

- **A, content:** schema, grid, coordinate, and for every field unit, sign, staggering, shape, finite values, time
  metadata, value range and one common validity time. The result depends on the data alone. This part reads every value.
- **B, consumer:** the required fields. This part reads no values.

[`IdentifiedSnapshot` and `SnapshotRef`](../../src/meteorology/identity.rs) keep the success of part A next to their data.
`SnapshotSource::require_valid` runs part A only if this proof is missing, and part B always. It returns the same errors in
the same order as `Snapshot::validate`.

**Why the proof cannot be wrong**

- Only a passed part A records it. A failure records nothing, so the next consumer sees the same error.
- It has a private type without constructor, and nothing can deserialize it. No digest and no flag is accepted for it.
- The data next to it cannot change: the type owns them without mutable access, or a shared borrow protects them.
  `into_snapshot` gives the data back and drops the proof.
- Threads and cohorts share it with the data. A plain `&Snapshot` has none and is validated completely each time.

**For the cache of #572:** loaded data are a plain `Snapshot`. They get their proof from the same validation as all other
data, whatever a file says about itself.

## Inventory of the validations

Complete validations (A and B) on the production path. *L* is one loaded analysis, *K* one adopted bracket.

| Call | Before | Now | Why |
| --- | ---: | ---: | --- |
| Geometry, `reconstruct_vertical_geometry` | 1 L | **1 L** | The one necessary validation. No arithmetic starts before it |
| Pressure inside the geometry | 1 L | 0 | Same borrow, validated in the line before |
| U/V upload, `SharedHeightSource::upload` | 1 L | 0 | Same owned snapshot. Its five required fields are still checked |
| Bracket, `from_shared_height_vector` | 2 K | 0 | Same two snapshots. U and V are still required |
| Adoption of U, V and W, `adopt_shared_height` | 6 K | 0 | Same two snapshots, three times. The field is still required |
| **Stage B, 9 L and 8 K** | **91** | **9** | counted |

**These checks stay**, because they depend on the consumer or on other data:

| Check | Owner |
| --- | --- |
| Validity time, grid and coordinate against the run | `WeatherStream` |
| Order and coverage of the two times | bracket, `ValidatedTemporalSeries` |
| Snapshot identity against geometry, U/V and W | uploads and adoption |
| Height target, device context, exact prepared owners | adoption, driver slot |
| Vertical motion: unit, sign, shape, finite values, lineage | geometry, W upload, adoption |
| Pressure, heights and lanes derived from the data | geometry and uploads |
| Prepared winds on the device | qualification of #476 |

**These repeated reads also stay:**

- **Finite U and V in the time series.** Each adoption still reads the wind values ten times, one field each. They belong to
  the temporal contract (#475), which also serves plain snapshots. They are included in the remaining 0.06 s.
- **Provider checks.** The native reader of #540 validates what it decoded before it hands over a plain snapshot. The stream
  cannot know that and validates again. The numbers here are for `member.f32`, which has no such check.
- **Diagnostic routes** (`CanonicalMeteorologyBracket::new`, `CanonicalGpuField::upload`, eta-dot) take plain snapshots
  and validate as before.

## Cost

Stage B, 24 h, 1,000,000 particles, ledger only. NVIDIA MX150, Vulkan. Three runs for each revision in alternating order.
Median with minimum and maximum, in seconds.

| | Before | Now |
| --- | ---: | ---: |
| Bracket adoption | 0.401 (0.389-0.410) | **0.061 (0.061-0.065)** |
| Geometry | 1.273 (1.236-1.315) | 1.206 (1.181-1.307) |
| Upload to submission | 1.539 (1.531-1.648) | 1.507 (1.475-1.595) |
| Read and identity, not changed | 2.044 (2.029-2.112) | 2.055 (2.040-2.375) |
| Meteorology, all parts | 5.365 (5.336-5.609) | 4.945 (4.898-5.466) |
| Transport, not changed | 2.425 (2.417-2.434) | 2.415 (2.405-2.419) |
| Model run time | 7.844 (7.821-8.076) | 7.411 (7.366-7.919) |

| One more run for each revision, with a counter | Before | Now |
| --- | ---: | ---: |
| Complete validations | 91 | 9 |
| Their time | 0.483 s | 0.055 s |

- **The saving is about 0.43 s**, as #570 estimated (0.35-0.45 s). The counter gives the same amount directly.
- **The adoption is the certain part:** 0.34 s, in all runs. The differences of geometry and upload are smaller than their
  spread.
- **The ranges of the run time overlap.** One run of the new revision took 7.919 s. It read its files 0.32 s slower, a part
  that did not change. The reason is not known.
- With #571 and #588 the other parts get shorter. The number of validations does not depend on them.

## The results are the same

| Check | State of the code | Result |
| --- | --- | --- |
| Particles at every checkpoint, 1,000,000 records, ledgers, heights | before and now | bit-identical, final SHA-256 `77cd286b…35fb` |
| The same final particles | with #571, #587 and #588 | the same SHA-256 |
| 24 science cases of #466 and one repetition, with prepared winds and ledgers | with #571, #587 and #588 | bit-identical |
| M1 device observation, five cases of #446 | with #571, #587 and #588 | 81,796 compared values, 0 differ. This is no registered result |
| Validations counted in the [weather stream](../../src/gpu/meteorology/preparation_identity_tests.rs), four analyses, each bracket adopted twice | tests | 4 |

**Rejections.** The tests require the same error for plain, identified and already validated data:

| Case | Test |
| --- | --- |
| Schema, grid, level, unit, not a number, value count, duplicate field, two validity times | [`identity`](../../src/meteorology/identity.rs) |
| Data changed after the proof, data loaded from a file that claims a proof | [`identity`](../../src/meteorology/identity.rs) |
| Missing field, although another consumer has validated the data | `identity`, U/V upload, adoption |
| Another content, time, grid, geometry, height target or device; exchanged analyses | [`bracket_identity_tests`](../../src/gpu/meteorology/bracket_identity_tests.rs) |

## Limits

- One laptop, one adapter, one workload. No comparison with an original FLEXPART run and no parity claim.
- **M1 needs a successor binding.** Three
  [bound sources](../research/m1-trajectory-registration-292.md#bound-sources-that-changed-after-the-execution) changed.
  The registration is not edited. This was already so before #586.

## Receipts and reproduction

[`receipt.json`](../../fixtures/scale/snapshot-validation-586-v1/receipt.json) holds all runs, the counts and the hashes,
[`repeat-466.json`](../../fixtures/scale/snapshot-validation-586-v1/repeat-466.json) and
[`m1-regression-446.json`](../../fixtures/scale/snapshot-validation-586-v1/m1-regression-446.json) the comparisons at `0f780472`. Raw
data are in `Target/issue-586` under `FLEXPART_DATA_ROOT`. The counter was a temporary line in a copy of the sources: it
printed the time of each complete validation.

```text
cargo test --lib meteorology::identity::tests
cargo test --lib identity_tests -- --test-threads=1
python scripts/scale/m1_scale.py stage fixtures/scale/m1-scale-b-v1.json <prepared> <m1-scale-run> <stage>
python scripts/scale/m1_scale_performance.py <stage> <new directory> --engines candidate --particles 1000000 --scopes ledger --repetitions 1 --no-warmup
python scripts/scale/m1_scale.py candidate <stage>
python scripts/scale/m1_scale.py repeat <stage> <run of #466>
python scripts/corpus/m1_regression.py <accepted #446 run> <new directory>
```
