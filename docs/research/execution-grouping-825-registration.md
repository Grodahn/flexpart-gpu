# Offline execution grouping registration (#825, part A)

See the [subsequent tail correction](execution-grouping-825-registration-amendment.md)
for the amended hindsight bound. The original protocol follows below.

This registration uses the three complete [original #630 R1 traces](turbulence-timestep-630.md#reproduce)
from FLEXPART 11.2 at `d511c8cf8877a7fd1e57c48308706d0930687a62`.
The existing [receipt](../../fixtures/turbulence/timestep-630-v1/summary.json)
binds their exact bytes and independent repeat. Use the realized Hanna regimes,
with the as-named stable and unstable fixtures interpreted as unstable and
stable, respectively. Analyze each case separately. The experiment is
descriptive and has no within-case independent realizations for uncertainty
estimation. The [#630 registration](turbulence-timestep-630-registration.md)
and [diagnostic route](timestep-route-630.md) have separate proof obligations.

## Population and keys

- The unit is a particle in one 300 s outer interval. Use all registered IDs
  for all 12 intervals of each case. Pair rows by original `ipart` and interval
  start. Treat `ipart` as an archived slot and within-case trace identity.
- Baseline order is ascending `ipart` as in #630. Require that it matches the
  observed first-start order. Break every key tie by ascending `ipart`.
  For sample-size sensitivity, repeat all available arms on nested 25%, 50%
  and 100% populations. Select the first ceiling of the fraction times the
  population after sorting IDs by SHA-256 of ASCII `case:id` and then by ID.
  Keep the same subset at every time. Each subset has its own ascending-ID
  baseline, using the same reduced population for every arm.
- At each sort boundary take the first `S` proposal `p` before clipping.
  Predicted work is `ceil(300 / p)` local steps and four times that many
  inner updates under this trace's IFINE. This assumes a constant proposal
  only for the key. Score against the entire original adaptive interval.
- Use first `T.zts` as the entry AGL height `z`. Read `h` and `ol` from
  the interval's `N` records only after verifying that both are constant
  within each particle/interval. The source crosswalk places those inputs at
  the outer boundary, before the first local update. Classify Hanna regime
  using the original binary32 ratio `h / abs(ol)` and the sign of `ol`.
  The height key is `floor(k * z/h)` clipped to `[0, k-1]`, with
  `k = 4, 8, 16`. These are equal normalized-height slices.
- Use the original logged proposals and their order. Derive a used duration
  only as `min(p, remaining)` and cross-check the inner duration and count.
  Validate the original #630 ledger, including carry, clocks and recorded
  Gaussian cursor progression. Reject above-PBL intervals in this registered
  population. Associate each lane with its immutable original event sequence.
  Validate all permutations for exact ID coverage and compare the digest of
  the original per-ID sequences in canonical ID order. Keep the whole event
  sequence, including clipping, carry, inner updates and recorded random
  cursors. This verifies preservation of archived events under an offline
  permutation. The original thread RNG is order-dependent if executed anew.

## Orders and cadence

| Arm | Ordering key and grouping rule |
| --- | --- |
| A | Ascending original ID. |
| B | Horizontal cell order. Use lexicographic `(grid, floor(j/t), floor(i/t))` on native sample-entry grid indices, `t = 1, 4, 16` cells. Block if grid/cell is missing. |
| C | B's horizontal key followed by one of the registered normalized-height slices. Block if grid/cell is missing. |
| D | Global ascending predicted local work. Also use four fixed classes with inclusive upper edges 4, 8, 16 and infinity, and eight with edges 2, 3, 4, 6, 9, 14, 24 and infinity. Merge adjacent occupied classes left to right until the merged occupancy reaches the tested lane width in a separate eight-class variant. Append a trailing undersized class to the preceding merged class, or keep it if it is the only one. Use ID order within each final class. |
| E | Coarse horizontal tile first (`t = 4, 16`), then D's four or eight classes, including the same width-aware eight-class merge within each tile. Block if grid/cell is missing. |
| V | Normalized-height slice only, using the three registered slice counts. This is a vertical-only diagnostic for the available trace fields. |
| Control | Fixed permutation by SHA-256 of ASCII `control:case:id`, then ID. It uses no proposal, height, or realized work. |
| Oracle | Ascending actual interval substeps with ID tie-break, recomputed at every interval. This hindsight order minimizes the padded-work proxy for a contiguous stream and is an unattainable upper bound on useful lane fraction in that model. |

Build an available predictor or spatial order at interval 0 only, at intervals
0, 2, 4, 6, 8 and 10, or at every interval. Reuse the full last permutation
between rebuilds without updating its keys. At all evaluation intervals, use
the current actual work and current spatial fields for scoring. Keep cases
and intervals separate during ordering. Fill consecutive groups of width 32
or 64 from the single ordered stream, allowing a group to cross class
boundaries. Retain class occupancy and quantify the extra padding if each
class instead closes on its own group boundary.

## Metrics and interpretation

- Describe entry and all local proposals in seconds, actual local work and
  inner work, and interval-start `z`, `z/h` and Hanna regime. Report empirical
  nearest-rank percentiles and ranges. Quantify work prediction with Spearman
  correlation (average tied ranks), mean absolute error and signed mean
  error for predicted versus actual local steps. Report rank associations of
  entry proposal, `z` and `z/h` with actual work per case. For any spatially
  supported arm report distinct tiles per group as a footprint. For available
  traces report real-lane `z/h` spans and distinct eight-slice counts per
  group. Compare across orders, granularity and sample sizes.
- For persistence, pair the same IDs in adjacent intervals and at a
  two-interval lag. Report the min, median and max over connected interval
  pairs for proposal, actual work and `z/h` Spearman correlations, and the
  pooled fraction of IDs staying in the same fixed eight-class proposal
  bucket, eight-slice height bucket or Hanna regime. Report undefined
  correlations explicitly. One regime within a case provides no within-case
  regime-effect estimate.
- For each lane width and order, useful work is the sum of original inner
  substeps. Padded work is the sum of width times the maximum lane work in
  each group. Report their ratio, padded work relative to A, total unused
  lane slots due to partial groups, and the P95 and maximum group workload
  (maximum per-lane substeps). Report class/tile occupancy, counts below the
  lane width and extra padded work if groups cannot span bins, wherever bins
  apply. Use nearest-rank P5, P50, P95 and P99 with min/max for compact
  distribution summaries. Keep the full aggregate counts in the result.
- Account for regrouping separately with build counts, key evaluations,
  index entries written, and nominal storage of one u32 key and one u32
  index per lane for available one-dimensional keys. These are counts and
  lower bounds, excluding implementation-dependent scratch, allocator
  headroom and reads/writes. For a hypothetical lane-proxy saving, report
  saved padded substep slots per index entry rebuilt. A benefit over A
  and the control across both widths and cadences can motivate a later
  feasibility question. A conflicting, absent or weak result remains
  diagnostic. Missing horizontal evidence blocks any spatial-order
  recommendation based on these traces.

All work and cost quantities are analytical proxies. The comparison uses no
new run, weather download, GPU execution, schedule modification or candidate
scientific scoring. Report horizontal metrics as unavailable if the archived
observer lacks the fields and specify the smallest read-only diagnostic
needed. This is an execution-order study inside a fixed cohort, distinct from
[#818](https://github.com/Grodahn/flexpart-gpu/issues/818) memory cohort
partitioning. The deterministic [#589](../benchmarks/wind-sampling-589.md)
and [#618](https://github.com/Grodahn/flexpart-gpu/issues/618) results do not
calibrate cost for this workload.
