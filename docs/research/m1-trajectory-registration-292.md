# Independent ERA5 trajectory precision registration (#292)

**Status: accepted by the maintainer on 2026-12-23
([PR #297](https://github.com/Grodahn/flexpart-gpu/pull/297)).** No paired trajectory
was run for these cases, and no residual of #288, #325, #422 or #424 enters a limit.

| Item | Result |
| --- | --- |
| Reference | FLEXPART 11.2 `d511c8cf`, `resolute-eccodes-2.34.1`, metre wind coordinate |
| Cases | Five: A to D of the draft and the new noncrossing control E |
| #52 verdict | `INPUT_EQUIVALENT` for all five |
| Numerical budgets | Finite for every scored predictor and corrector position |
| Fate | D leaves through the east edge, proven for step 10, predictor stage. A, B, C and E stay inside |
| Accepted | The scientific ceilings and the registration with its budgets |
| Open | The paired execution, in a separate issue |

The [registration][registration] is the contract. [`m1_registration.py`][tool] derives it from the
committed evidence and rejects every deviation. The derivation of the bounds is in
[`m1_registration_budget.py`][budget].

## Cases

The three analyses, the 65x41 grid, 138 target levels, 16 x 1 kg of `SPECIES_024`, 900 s sync steps
and 1800 s checkpoints are those of `M1-ERA5-DET-320`. Every release is a cell centre and exact in
binary32, so the initial encoding error is zero.

| Case | Longitude, latitude | Height | Start (UTC) | Steps | Cells X, Y, layers | Largest wind U, V | Purpose |
| --- | --- | ---: | --- | ---: | --- | --- | --- |
| A | -1.375, 47.625 | 10 m | 23 Oct 22:00 | 4 | 2, 1, 1 | 4.9, 0.8 m/s | near-ground release below the first wind level |
| B | 2.125, 48.375 | 500 m | 23 Oct 21:30 | 16 | 11, 5, 3 | 12.9, 8.9 m/s | longest run, across the analysis at midnight |
| C | 4.875, 46.875 | 3000 m | 23 Oct 23:30 | 8 | 6, 3, 2 | 14.2, 6.8 m/s | mid-level ascent and descent, across midnight |
| D | 6.125, 49.625 | 8500 m | 23 Oct 22:00 | 12 | 8, 4, 1 | 16.2, 12.7 m/s | upper troposphere, exit at the east edge |
| E | 5.625, 49.625 | 8500 m | 23 Oct 22:00 | 12 | 10, 5, 1 | 16.1, 12.4 m/s | noncrossing control of D, two cells farther west |

"Cells" counts the grid cells or layers that the complete tube of possible positions enters.

- All times lie inside an analysis pair. A pair spans 10800 s, a multiple of 900 s, so the original
  never skips its corrector. At midnight the endpoint uses the old pair and the next step the new pair.
- The field evidence contradicts the draft's plan for D: with 15 m/s westerly wind it cannot stay on
  the grid for 12 steps. D therefore became the crossing case. E is the same release two cells farther
  west and stays inside.
- The winds and gradients of each tube are listed under `coverage`.

## Representation differences

The [#422](m1-json-rounding-422.md) and [#424](m1-pinned-logf-424.md) reruns left the
representation differences as the only #52 field without demonstrated equivalence. For these cases
each one is inactive on the complete tube or bounded in every step:

| Difference | Treatment |
| --- | --- |
| Ground: original reflects, GPU clamps | Inactive. The lowest possible position is 9.5 m above ground |
| Placement at the model top | Inactive. All tubes stay below 9 km, the top is at 76.6 km |
| Lateral edges | Same predicate (`advance_mod.f90:863`). The tube touches no edge or crosses it completely |
| PBL route or upper-air route | Same interpolant in real arithmetic. The rounding bound covers every operation order |
| Binary64 or split binary32 position | Placement and query rounding of both programs is part of every step |
| Cosine and scales | Equal binary32 constants; the registration fixes the Y scale, which is a run setting on the GPU. The original cosine was compared on all 2.9 million binary32 angles of the grid, the shader polynomial has an analytical bound |
| Prepared winds | On the complete grid they differ by at most 2.0e-05, 1.6e-05, 5.6e-06 m/s (U, V, W). The largest node difference of each tube is part of every step |
| Target heights | Bit-identical |

## Numerical error budget

Both programs approximate the same ideal step with step length h, prepared winds w0 and w1 at the
two times, and the diagonal scale S(q) = (`dxconst`/cos latitude, `dyconst`, 1):

    P = q + h S(q) w0(q)
    F = q + h [S(q) - S(P)/2] w0(q) + h/2 S(P) w1(P)

1. **Tube.** Interval arithmetic encloses every position that either program can reach. A
   multilinear field takes its extremes at cell corners and box corners, so these ranges are exact.
   The margin per step is larger than every local defect, which the tool checks.
2. **Local defects.** For each stage: the largest prepared-wind difference in the tube, the sampler
   rounding of both programs, the binary32 query of the original, the cosine and scale errors and
   the placement rounding. The GPU bound allows either neighbour of an inexact sum or product and
   2.5 units for a division, as WGSL does.
3. **Propagation.** A nonnegative recurrence per axis multiplies the previous error by the largest
   wind gradients of the tube, including the latitude dependence of S.

The two field probes sampled 2551 independent points inside the tubes. No sample exceeded its
rounding bound; the largest used fraction was 0.24.

| Case | East, budget / ceiling (m) | North (m) | Vertical (mm) |
| --- | ---: | ---: | ---: |
| A | 0.13 / 18.7 | 0.036 / 27.8 | 0.01 / 10 |
| B | 1.45 / 18.1 | 0.87 / 27.8 | 5.2 / 60 |
| C | 0.59 / 18.9 | 0.30 / 27.8 | 12 / 222 |
| D | 0.92 / 17.7 | 0.74 / 27.8 | 28 / 284 |
| E | 1.37 / 17.7 | 1.27 / 27.8 | 44 / 284 |

The values are maxima over all steps. A trajectory result must meet the budget of each step, stage
and axis for every lane.

## Scientific ceiling

The ceiling is one thousandth of a grid cell, and one thousandth of the thinnest wind layer in the
tube. A smaller displacement changes no interpolation weight by more than 0.001. The draft proposed
this rule before any budget existed. The ceiling is reported separately: a result above the numerical
budget fails, also when it is below the ceiling. The rule is not a statement about the accuracy of
ERA5 or of the dispersion model.

The maintainer accepted this rule together with the registration.

## Fate and mass

D must stop at step 10 in the predictor stage on both sides, before a second wind lookup, and its
16 kg must appear as horizontal exit. The complete predictor tube lies at least 0.128 cells beyond
the edge. All other cases end with 16 kg airborne. The [mass ledger contract](../mass-ledger.md)
owns the exit semantics.

## Excluded

The registration lists the excluded envelope. The main entries are other durations and intervals
(including the 600 s variant of the draft), ground contact, the model top, the other lateral edges
and all physics beyond deterministic advection. Nothing here extends to 24 or 48 hours.

## Reproduce

`verify` is offline and part of the Python suite in CI:

```
python scripts/corpus/m1_registration.py verify
```

The probes need the shared data root, Docker with the locked image and a Vulkan hardware adapter:

```
python scripts/corpus/m1_registration.py collect --run <new directory> --build-status target/oracle-11.2/build-status.json --oracle-checkout <pristine v11.2>
python scripts/corpus/m1_registration.py publish --run <directory>
```

The acceptance holds the hash of the accepted text, so any later change needs a new acceptance.
`verify --for-execution` passes only with this acceptance and unchanged bound sources. `publish` writes
an unaccepted registration again. A separate execution issue has to add the case-driven trajectory runner;
the current one is fixed to `M1-ERA5-DET-320`.

Evidence level: field, geometry and arithmetic. This is not a trajectory validation and not a parity
claim.

[registration]: ../../fixtures/etex/m1-registration-292-v1/registration.json
[tool]: ../../scripts/corpus/m1_registration.py
[budget]: ../../scripts/corpus/m1_registration_budget.py
