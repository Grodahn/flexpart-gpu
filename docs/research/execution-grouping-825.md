# Offline execution grouping (#825, part A)

Rebuilding a global order from the entry step proposal every 300 s reduced
analytical padded inner work by **17.3–47.0% at width 32** and **21.4–45.6%
at width 64** across the three archived R1 cases. Rebuilding every second
interval still reduced padding in each case. Initial-only grouping matched
the baseline. Height-only grouping was case-dependent. The traces have no
horizontal cell or position fields, so they cannot test whether spatial
grouping preserves weather-sampling locality or predicts work.

## Evidence and trace coverage

The [registration](execution-grouping-825-registration.md) was committed at
`4a0429c8` on base `a9e04125` at 13:06:00 UTC on 2027-01-01. The saved first
pass with the ascending hindsight comparator was written by 13:08:29 UTC
according to the local file timestamps. The [tail correction](execution-grouping-825-registration-amendment.md)
was committed at `aaacbbdc` at 13:09:28 UTC. The earliest retained corrected
output was created at 13:09:58 UTC according to the same timestamps. Commit
`8e06d103` first recorded the results in Git at 13:15:27 UTC. This chronology
places the amendment after the first pass and before the earliest retained
corrected output.

Each group is charged for its full width, including any empty slots in the
final group. Ascending actual work can leave the heaviest lanes in that
partial group, raising the sum of group maxima. Descending actual work packs
the heaviest lanes into full groups first and attains the minimum by placing
the smallest lanes in the tail. The analysis retains the originally
registered ascending order as a separate comparator. Comparing the retained
outputs confirmed identical per-interval padding for the baseline, control
and all predictor orders across all registered samples, widths and cadences.
The [result](../../fixtures/turbulence/execution-grouping-825-v1/result.json)
binds the [original #630 archives](turbulence-timestep-630.md#reproduce) by
ZIP and member SHA-256, with the original summary digest and FLEXPART 11.2
revision `d511c8cf8877a7fd1e57c48308706d0930687a62`. The #630 receipt
records the `eta=no` pinned environment, executable, source and archived
inputs. These are one-hour synthetic, point-release Gaussian PBL cases with
CTL 5, IFINE 4, CBL off, forward integration and one original OpenMP thread.
Fixture names and realized regimes differ in two cases.

| Realized regime | Archive case | Particles | Particle-intervals | Useful inner substeps |
| --- | --- | ---: | ---: | ---: |
| Unstable | PBL-STABLE-004 | 1,000 | 12,000 | 815,024 |
| Neutral | PBL-NEUTRAL-005 | 500 | 6,000 | 199,364 |
| Stable | PBL-UNSTABLE-006 | 1,000 | 12,000 | 1,470,472 |

| Field | Coverage |
| --- | --- |
| Slot, time, proposal | `ipart`, outer start, local clock, direction and carried proposal from `S`. `I` and `N` supply the initial and next proposals. Used local time is the carried proposal clipped to remaining time. |
| Height and profile | Entry AGL height comes from the first `T.zts`. `I`, `T` and `N` also log heights at other source positions. `I` and `N` supply mixing height, Obukhov length, timescale, normalized vertical turbulent velocity, `sigma_w`, its gradient, `u*` and `w*`. `N` additionally logs mean vertical wind, density and its gradient. |
| Inner work and identity | `T` gives IFINE, inner duration and Gaussian table cursor. `R` gives reflection/modulo events. `N` gives the updated clock and cursor. `ipart` identifies the same archived lane across all 12 intervals. |
| Spatial gaps | No x/y, longitude/latitude, native grid/cell ID or interpolation footprint. There is also no vertical model-level or stencil ID. A height span is a geometric proxy for vertical co-location. |

The original order matched ascending ID in every interval. The analyzer
checks the member hashes, proposal carry across intervals, time closure,
IFINE and Gaussian cursor progression with the #630 ledger. It checks every
permutation for complete ID coverage and canonical equality of the hashes
of each particle's event bytes, including boundary events. Total useful
work and baseline padded work at both widths reproduce #630 exactly. These
are permutations of intact archived sequences. Re-executing the original
in a different thread order may change its RNG draws, as described in the
[#630 source crosswalk](turbulence-timestep-630.md#random-number-consumption).
The [diagnostic route](timestep-route-630.md) checks logical RNG addresses in
its own workload and supplies no extra samples here.

## Work prediction and persistence

The entry predictor is `ceil(300 / carried_seconds)`. The carried seconds
are an input to the sort and are never substituted for local durations.
Each interval's realized count includes all subsequent adaptive changes and
clipping. With IFINE fixed, the rank correlations for local steps and inner
substeps coincide.

| Realized regime | Entry proposal seconds P5 / P50 / P95 (min–max) | All proposals seconds P5 / P50 / P95 (min–max) | Actual local steps P5 / P50 / P95 | Spearman, predicted / actual | Error MAE / bias in local steps |
| --- | --- | --- | --- | ---: | ---: |
| Unstable | 6 / 45 / 116 (6–229) | 6 / 6 / 88 (6–229) | 3 / 7 / 50 | 0.971 | 3.50 / +1.75 |
| Neutral | 32 / 39 / 45 (6–53) | 29 / 39 / 45 (6–55) | 7 / 8 / 10 | 0.946 | 0.10 / −0.04 |
| Stable | 6 / 10 / 40 (6–111) | 6 / 6 / 25 (6–112) | 8 / 30 / 50 | 0.936 | 3.45 / +1.10 |

The Spearman correlations of entry proposal seconds with realized work were
−0.971, −0.897 and −0.936 in unstable, neutral and stable order. Entry
`z/h` correlations with work were −0.971, −0.897 and −0.935. The same
height ranks result in meters because `h = 4,500 m` throughout. Median and
P95 entry `z/h` were 0.067 / 0.438, 0.011 / 0.015 and 0.024 / 0.117,
respectively. Hanna regime stayed constant for all particles in each case.
A regime effect cannot be separated from case differences.

| Realized regime | Median proposal Spearman, 300 / 600 s | Median work Spearman, 300 / 600 s | Median `z/h` Spearman, 300 / 600 s | Same work class %, 300 / 600 s | Same height slice %, 300 / 600 s |
| --- | ---: | ---: | ---: | ---: | ---: |
| Unstable | 0.922 / 0.806 | 0.910 / 0.793 | 0.923 / 0.805 | 54.2 / 37.9 | 80.1 / 67.6 |
| Neutral | 0.949 / 0.870 | 0.886 / 0.809 | 0.953 / 0.874 | 95.8 / 93.2 | 100 / 100 |
| Stable | 0.848 / 0.701 | 0.882 / 0.732 | 0.851 / 0.701 | 72.1 / 60.3 | 97.8 / 96.5 |

Rows pair IDs across adjacent boundaries and boundaries two intervals apart.
For example, unstable work correlations ranged from 0.719 to 0.921 at
300 s and 0.484 to 0.811 at 600 s. The result retains every pairwise
coefficient and the pooled category numerators and denominators.

## Analytical grouping results

The model sums `width × max(inner substeps)` over consecutive groups and
includes the partially occupied final group. The saved quantity is padded
inner-substep slots. Widths 32 and 64 are illustrative. No device times,
cache traffic, branch costs or synchronization costs were measured.

| Realized regime | Width | A padded slots | A useful lanes % | Exact D useful lanes %, 300 s rebuild | Exact D padded reduction %, 600 / 300 s rebuild | Hindsight useful lanes % |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Unstable | 32 | 2,394,496 | 34.0 | 64.2 | 35.3 / 47.0 | 95.5 |
| Unstable | 64 | 2,450,432 | 33.3 | 61.2 | 34.2 / 45.6 | 91.6 |
| Neutral | 32 | 291,200 | 68.5 | 82.8 | 16.3 / 17.3 | 89.6 |
| Neutral | 64 | 334,848 | 59.5 | 75.9 | 21.0 / 21.6 | 81.9 |
| Stable | 32 | 2,456,704 | 59.9 | 77.9 | 16.3 / 23.2 | 97.3 |
| Stable | 64 | 2,457,600 | 59.8 | 76.2 | 14.4 / 21.4 | 95.3 |

The fixed hash-order control changed full-population padding by −0.5% to
+2.4% relative to A. Exact D's reduction held in both nested samples. With a
300 s rebuild, 25% populations gave reductions of 41.8–45.0% unstable,
9.4–9.6% neutral and 16.6–21.4% stable across widths. The 50% populations
gave 44.1–46.2%, 12.0–12.7% and 19.4–22.0%, respectively. The hindsight
order uses each interval's actual future work and is unattainable as an
entry predictor.

| Realized regime | Width | D 4 / 8 / merged 8 classes, padding reduction % | V 4 / 8 / 16 slices, padding reduction % | P95 `z/h` span A / exact D / V16 |
| --- | ---: | ---: | ---: | ---: |
| Unstable | 32 | 43.8 / 46.0 / 46.0 | 14.4 / 30.0 / 42.8 | 0.847 / 0.481 / 0.136 |
| Unstable | 64 | 41.5 / 44.4 / 44.1 | 14.7 / 30.7 / 42.3 | 0.901 / 0.564 / 0.233 |
| Neutral | 32 | 11.9 / 12.7 / 10.2 | 0 / 0 / 0 | 0.016 / 0.007 / 0.016 |
| Neutral | 64 | 16.7 / 17.7 / 10.4 | 0 / 0 / 0 | 0.018 / 0.008 / 0.018 |
| Stable | 32 | 15.6 / 19.2 / 19.2 | 0 / 3.7 / 14.2 | 0.229 / 0.032 / 0.093 |
| Stable | 64 | 14.5 / 17.3 / 17.2 | 0 / 2.6 / 12.6 | 0.248 / 0.066 / 0.120 |

These are full populations with a rebuild every interval. All neutral lanes
occupied the same slice even at 16 slices. Unstable V16 gave the smallest
P95 span of the three shown orders and less padding reduction than exact D.
With continuous packing, partial groups contributed 288 empty lane slots
per hour in the 1,000-particle cases and 144 in neutral at each width.
The maximum group workload stayed at 200 inner substeps. Neutral P95 of
group maximums dropped from 88 to 48 at width 32 and 140 to 72 at width 64
under exact D. In stable and unstable it stayed at 200.

At width 64, fixed D with eight classes had 25 undersized occupied bins
across the 12 unstable builds and 19 each in neutral and stable. The
registered merge eliminated these undersized bins in the full populations
at some cost to the continuous-stream proxy, especially in neutral. Separate
group boundaries at each fixed eight-class bin added 150,016, 57,600 and
68,864 padded slots, respectively, compared with continuous packing at
width 64. At width 32 in stable, separate boundaries reduced the proxy by
6,912 slots because the changed boundaries grouped heavy lanes differently.
The result retains occupancy histograms, split-bin deltas, tails and vertical
footprints for all registered sample sizes, widths and available cadences.

## Smallest additional spatial diagnostic

B, C and E remain blocked. Add one read-only row per `(ipart, outer start)`
at the original outer horizontal sampling entry, after choosing the native
grid and its enclosing horizontal cell and before local turbulence. Join
that row to the existing first `S` and `T` events. Record the native grid
ID and integer cell `i, j` with a run-level grid geometry identity, index
origin and edge/wrap convention. The existing `z/h` supplies the third
ordering dimension. These fields suffice to compute occupied horizontal
tiles and their persistence at the registered granularity. Exact cache
footprint would require separate evidence of the interpolation accesses.

For a future diagnostic, use the same pinned source and build environment,
the original retained weather and options, the same thread count and the
original release identities. Record hashes for the observer patch,
executable, inputs and new rows. Require one joined row per registered ID
and interval, original trace hashes after stripping the new rows, and
byte-equal native concentration outputs. This would test the join and the
observer's passivity on R1. A claim about native-weather populations needs
an admitted sample and its own provenance. The original R1 input audit
recorded a mismatch, and R2 formal comparison belongs to #151 and #650.

## Input for the GPU feasibility part of #630

Global entry-predicted work is the supported offline candidate for a future
within-cohort experiment. Exact D gives a reference and four/eight-class D
gives bounded-key alternatives. The 300 s rebuild evaluated and wrote keys
and indices for 6,000 or 12,000 lanes per case. A 600 s rebuild halved those
counts. The nominal lower bound for one u32 key and one u32 index is 4 or
8 kB per resident population in these cases. Exact D saved 8.4–93.7 padded
substep slots per index entry built at 300 s and 15.8–140.9 at 600 s across
the regimes and widths. The ratio has no timing conversion.

A future comparison would need the net cost of key generation, grouping
scratch and histogram/prefix/scatter or sort, indirection, cache footprint,
register pressure and synchronization. It also needs per-ID state, RNG
identity and time-ledger equality after executing the permuted workload.
The deterministic [#589 benchmark](../benchmarks/wind-sampling-589.md) and
[#618 adoption](https://github.com/Grodahn/flexpart-gpu/issues/618) provide
an index-indirection precedent. [#818](https://github.com/Grodahn/flexpart-gpu/issues/818)
studies one-time memory cohort partitioning. The present evidence can
prioritize analytical comparisons inside a cohort and leaves device
benefit and the fixed-versus-adaptive decision open.

## Reproduce

```sh
python scripts/turbulence/test_execution_grouping_825.py
python scripts/turbulence/test_summarize_timestep.py
python scripts/turbulence/execution_grouping_825.py --check fixtures/turbulence/execution-grouping-825-v1/result.json
python scripts/check_agent_navigation.py
```

The analyzer also emits the JSON result to standard output without
`--check`. It reads only the existing archive members and the #630 receipt.
The six focused tests cover permutation identity, partial-group accounting,
cadence, class merging, the trace parser and archive hash rejection.
