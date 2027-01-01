# Registration for the original R2 timestep ensemble (#630)

This registers the original arm of the [#630 experiment](turbulence-timestep-630-registration.md)
on the [#151 R2 inputs](pbl-input-equivalence-151.md). The reference is
FLEXPART 11.2 at `d511c8cf8877a7fd1e57c48308706d0930687a62`, built with
`eta=no` in [resolute-eccodes-2.34.1](../reference-environment.md), with
one OpenMP thread and the manifest's full runtime settings. Use the
[#57 ensemble contract](../oracle-ensembles.md) and its qualified #323
version 1 identity mapping. The unobserved control for each identity is
the qualified seedable executable with the same requested identity.

| Case | Expected Hanna branch | Particles per member | Identities |
| --- | --- | ---: | --- |
| `PBL-STABLE-004-R2` | Stable | 1,000 | 1–10 |
| `PBL-NEUTRAL-005-R2` | Neutral | 500 | 1–10 |
| `PBL-UNSTABLE-006-R2` | Unstable | 1,000 | 1–10 |

Keep one observed realization per identity in ascending order for each
case. Run its unobserved control and repeat the observed identity 3 once
per case, following the repeat identity in the seed contract. Controls
and repeats do not enter ensemble summaries. Use the existing instantaneous
point release, model-native turbulent release velocity, forward 3,600 s
run, 300 s synchronization, CTL 5, IFINE 4, CBLFLAG 0 and inert tracer.

## Input and output binding

The [input lock](turbulence-timestep-630-original-r2-inputs.json) records
the case hashes, the versioned Fortran fixture hashes and the exact options,
pathnames, AVAILABLE, weather members and weather cache receipt read back
from the archived #151 run inputs and shared cache. These are expected
inputs. For every new execution, hash the inputs actually passed to
FLEXPART and check them against the lock. Any separately registered diagnostic
output options must have exact byte hashes and be common to all arms of
that control. Record the reference checkout and image identity, build and
executable hashes, seed mapping and applied state, observer source and
executable hashes, runtime settings and raw/decoded artifact hashes in
per-member receipts. Match inputs by hash even if the case ID survives a
future #520 revision.

- Keep every particle's native position, decoded geographic position,
  AGL height and species mass at elapsed 0 s after release and at
  300, 600, 900, 1,200, 1,500, 1,800, 2,100, 2,400, 2,700, 3,000, 3,300
  and 3,600 s after advancement. Preserve stable Fortran particle IDs.
  Keep native concentration files at the unchanged 1,800 s and 3,600 s
  output times and verify identical native outputs with and without the
  observer. If native particle output does not cover every boundary, use
  matching native state controls following #151 and bind their options
  separately. Require byte equality of the native state files for that
  control and reconcile the observer snapshots to the native state.
- Record each initial and carried proposal, used step, synchronization
  remainder, all limiting operands, selected condition, floor, clipping
  and exact physical ties using observed binary32 values. Retain the
  actual duration and clock position of every Langevin substep with its
  parent local step. Record executed Hanna branch, h, u*, 1/L and w*
  at the samples used by the original, in m, m/s, 1/m and m/s. Account
  separately for above-PBL remainder and boundary interactions.
- Follow the [PR #846 spatial diagnostic](https://github.com/Grodahn/flexpart-gpu/blob/05e25aba3eac535ca4ff3402d469368e79ff382d/docs/research/execution-grouping-825.md#smallest-additional-spatial-diagnostic).
  Capture one read-only row per `(ipart, outer start)` after the original
  selects the grid and enclosing horizontal cell and before local turbulence.
  Include native grid ID and integer i, j and bind the run-level geometry,
  index origin and edge/wrap convention. Join to the first S and T events
  and retain z/h from the trace. Verify that stripping the cell records
  reproduces the trace from the same observation with cell logging off
  for identity 3 of each case.

## Checks and reporting

Require the registered particle count at each boundary, unique complete
particle and grid-row keys, valid finite position, height and mass, and
the inert-tracer mass ledger. Check time closure for each of the 12
intervals per particle, strictly positive local steps, IFINE substeps for
each PBL step, carry and native boundary accounting. Require byte equality
of matched native output files for observer passivity. The repeated
identity must reproduce all native outputs, particle records, trace and
cell rows byte for byte. Archive any realized regime differences with counts
and do not label them by the case name. The ensemble must contain exactly
ten attributable realizations per case with ten distinct stochastic
realization fingerprints.

At each boundary use the [#55 contract](../evaluation.md#distributional-metric-contract-issue-55)
with native particle mass for weighted mean height, canonical height
quantiles, interquartile and P10–P90 ranges and layer mass fractions.
Report the fraction above mixing height only with an attributable
per-particle mixing height at the output position and time. Report the
gridded vertical mean and layer fractions separately at native concentration
times, with the #55 field definitions. For each scalar across the ten
realizations report mean, sample standard deviation and observed minimum and
maximum. Retain member values. For timing report per-member and pooled
histograms with min, max and empirical nearest-rank P5, P25, P50, P75, P95
and P99 for used local durations, substep duration, step and substep work
per particle/interval, above-PBL remainder and limiting-condition counts.
Also report the top ceil(1%) substep shares and analytical work padding at
widths 32 and 64 as in the original registration. These are original-only
descriptions.

Start only after unchanged case and runtime admission accepts the R2
identity request. Report refusals and retain diagnostics. Missing or
inconsistent evidence, changed inputs, nonzero execution exit, failed
controls or an incomplete member set block the corresponding results.
Keep all registered identities. If infrastructure permits retry, use the
same identity, separate directories and both receipts. Keep full run
artifacts under `FLEXPART_DATA_ROOT` and compact hashed receipts in Git.
Run CPU-heavy jobs through the shared `heavy.sh` with an absolute log and
temporary storage on D:.
