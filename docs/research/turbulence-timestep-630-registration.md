# Adaptive and fixed turbulence timesteps (#630)

This historical registration is bound to the first-revision PBL inputs.
[#684](../corpus-pbl-retirement.md) records their retrieval identities.
The R2 cases require their own admission before #630/#64 scoring. The candidate base is
`dda921cbb5e51a737f89dfd530d99f1254765fb7`, which includes all four #500 changes.
The original is FLEXPART 11.2 at `d511c8cf8877a7fd1e57c48308706d0930687a62`,
built with `eta=no` in [resolute-eccodes-2.34.1](../reference-environment.md).

## Original chronology and work

Replay the pristine predecessor fixtures PBL-STABLE-004, PBL-NEUTRAL-005 and
PBL-UNSTABLE-006 with their archived original weather, options and default
stochastic state, one OpenMP thread, forward direction, 300 s synchronization,
3,600 s duration, CTL 5, IFINE 4 and CBLFLAG 0. Keep all 1,000, 500 and 1,000
released particles, respectively. Compare native concentration data from an
observer build against the pristine build byte for byte. Repeat the observer
run with identical inputs and require identical trace records.

Record initial and carried step proposals, the used integer step, the
synchronization remainder, and the original variables for both proposed-step
decisions. Use strict comparisons to distinguish a changed step due to the
minimum or remaining time from a tie. Identify physical criterion ties
explicitly when the observed binary32 inputs give the same bound. Classify
executed Hanna regimes by the original h/abs(ol) and ol tests. End each
particle/interval ledger at 300 s, counting any above-PBL remainder
separately. Check all 12 time intervals and all released particles.

Report min, max and empirical nearest-rank P5, P25, P50, P75, P95 and P99 with
histograms for steps and substeps per particle/interval. Use a separate series
for above-PBL time. Report the top ceil(1%) share of substep work, for particles
over the hour and for particle/interval records, and retain counts by limiting
condition. Estimate padded lane work in consecutive groups of 32 and 64 within
each interval, summing group width times maximum per-lane substeps. Count tail
padding and preserve physical slot order for this estimate.

The original trace can characterize a fixture even when its realized regime
differs from its name. Such a fixture does not establish evidence for the
missing regime. An additional controlled original-only replay with prescribed
already-qualified local profiles could fill that gap at the routine level.

## Candidate comparison design

Use the [registered 11.2 successors](../../fixtures/corpus/corpus.json),
the corresponding particle counts, 3,600 s runtime and common 300 s
synchronization and observation times. Use model-native Gaussian PBL,
CBL off, inert tracer, mesoscale disturbances, convection, deposition and
decay off. The intended independent variable is the particle-local integration
step inside each synchronization interval.

| Arm | Local step (s) | Vertical substeps | Inner duration (s) |
| --- | ---: | ---: | ---: |
| Baseline | 300 | 4 | 75 |
| A | 300 | 10 | 30 |
| B | 300 | 20 | 15 |
| C | 60 | 4 | 15 |
| D | 20 | 4 | 5 |
| H300 | 150 | 4 | 37.5 |
| H60 | 30 | 4 | 7.5 |
| H20 | 10 | 4 | 2.5 |
| M60 | 30 | 2 | 15 |
| Original | Adaptive | 4 | Actual signed-interval magnitude / 4 |

Use Baseline/H300, C/H60 and D/H20 for timestep sensitivity. Use B/C and C/M60
to hold the inner duration constant while changing the local refresh cadence.
The fixed arms must retain the outer synchronization and the same sampling,
initialization, and operator boundaries. Changing the corpus driver timestep
also changes outer operator cadence and cannot establish this controlled
contrast. Any such run is only a separate diagnostic.

Candidate members use the ten declared Philox keys of each successor in
order. Original members use #57 identities 1 through 10, one execution per
identity. Same-numbered identities across arms or engines supply no
trajectory pairing. Use the #58 unpaired difference of means (95% Welch
interval). Keep all valid registered members, with no adaptive stopping or
seed replacement. A deliberate rerun of an infrastructure failure must use
the same identity and retain both receipts. Prescribed noise is reserved
for the isolated #500-style arithmetic control.

Require an equivalent initial turbulent velocity distribution in physical
and normalized coordinates before attributing a paired difference to steps.
With a common prescribed initial state, register the initialization and its
proof separately before measurement. The production corpus starts the
candidate at zero and the original with random turbulence. The existing
reference-successor manifests cannot resolve this discrepancy.

## Scoring and stopping

Use #51–#59 including #52 input equivalence, #53 attribution and #54 hard
invariants. Compare #55 particle vertical mean and canonical quantiles at every
common observation time, with declared mass weighting, and record layer mass
fractions. For the #64 combined margins apply the original time-specific output
layer to each agreed quantile. Apply the unchanged mean margin of
`max(50 m, 5% of the original)`, the stricter quantile margin of one layer or
10%, and the 3 percentage point above-BLH margin only once #62 and the BLH
inputs qualify. Use the entire uncertainty interval for a positive verdict.
For each halving pair apply the strict 5% margin to the vertical mean and
each quantile relative to the finer arm. A zero denominator yields
inconclusive unless the interval establishes an exact zero difference.
There is no preregistered original sensitivity exception.

Report variance, standard deviation, vertical velocity distributions and
time evolution as diagnostics with explicit units and seed-level uncertainty.
A well-mixed control requires a stationary released distribution consistent
with the declared density and boundary conditions, with sampling in the
interior and an independently defined expected invariant. The point-release
corpus cannot test stationarity. Report boundary incidence separately and
do not treat selected survivors as an unbiased ensemble. Boundary effects
and CBL remain owned by #62 and #63.

Stop formal scoring when #52 fails or when common initialization, particle
snapshots, boundaries or the distinct local/outer timing cannot be proved.
The canonical candidate physics profile admits a maximum of four substeps,
so A/B require an explicitly scoped diagnostic entry or an authorized
profile change. This registration does not change that production bound.
Missing or inconclusive evidence leaves all architecture choices unqualified.
The work estimates use no device timing and speak only to nominal work.
