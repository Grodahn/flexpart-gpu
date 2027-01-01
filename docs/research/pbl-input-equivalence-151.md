# Inputs of the stable, neutral and unstable PBL cases (#151)

**Result:** the revised cases `PBL-STABLE-004-R2`, `PBL-NEUTRAL-005-R2` and `PBL-UNSTABLE-006-R2` run the intended
turbulence regime in FLEXPART 11.2, and the case declares the values that the original derives.
The #52 verdict stays `INPUT_EQUIVALENCE_NOT_DEMONSTRATED`. The open points and their owners are listed below.
This report compares inputs. It makes no statement about transport parity.

Reference: 11.2 `d511c8cf8877a7fd1e57c48308706d0930687a62`, `resolute-eccodes-2.34.1`, metre build (`eta=no`).

## What was wrong in the first revision

| Problem | Original | Effect in the recorded 11.2 runs |
| --- | --- | --- |
| The heat flux of the case (positive upward) was written unchanged into GRIB parameter 146 | reads it as positive downward (`getfields_mod.f90:1391-1457`) | the stable case ran unstable (L = -138.3 m), the unstable case ran stable (L = +18.4 m) |
| The temperature column was upside down, 220 K at the lowest level | finds the mixing height on this column (`getfields_mod.f90:1459-1701`) | 4500 m, the upper limit, in all three cases; air density grew with height near the ground |
| 2 m temperature, dew point, stress, radiation and pressure of the case were not written | reads them from the weather | u* = 0.341 m/s for stable and unstable alike |
| The neutral heat flux was zero in every cell | drops heat flux and stress if one of them is zero everywhere, and uses a profile method (`windfields_mod.f90:2412-2437`) | u* = 0.01 m/s instead of the declared 0.35 m/s |
| The mixing height was written as parameter 159 | does not use it for ECMWF weather | none; the candidate used 500, 1500 and 2000 m |

The #151 observations preserve the original measurements. [#684](../corpus-pbl-retirement.md)
archives the first revision with its exact inputs and source identities.

## What changed

- Weather profile [`flexpart-synthetic-grib-v2`](../../reference/oracle-meteorology/synthetic-grib-v2.json), written by
  [`generate_pbl_grib.py`](../../scripts/generate_pbl_grib.py). Every surface field that the original reads comes from the
  case. The heat flux changes sign once, there. A named column gives a mixed or stable layer below a stable one.
- Three revised cases, listed in [`case-revisions.json`](../../fixtures/corpus/case-revisions.json). They are the current PBL cases in corpus v2.
- The neutral case has a heat flux of -0.01 W/m2, so that the original keeps the stress.
- u*, 1/L, w*, mixing height and tropopause height of a case are results of the original, not chosen values.
- The #52 gate knows the new profile. Its verdict rules are unchanged.

## What the original resolves

[Registration](../../fixtures/corpus/pbl-inputs-151-v1/registration.json), committed before the first run;
[observation](../../fixtures/corpus/pbl-inputs-151-v1/observation.json).

| Case | u* [m/s] | L [m] | w* [m/s] | Mixing height [m] | Regime of all releases and local steps |
| --- | --- | --- | --- | --- | --- |
| `PBL-STABLE-004-R2` | 0.25327 | 72.87 | 0 | 484.1 | stable (1,000 and 440,387) |
| `PBL-NEUTRAL-005-R2` | 0.40563 | 9999 | 0 | 1476.4 | neutral (500 and 131,449) |
| `PBL-UNSTABLE-006-R2` | 0.31768 | -19.12 | 2.1640 | 2054.8 | unstable (1,000 and 199,970) |

- `calcpar` gives one set of values for all 2,112 cell records of each run.
- The wind at the particles is (5, -3, 0) m/s in every local step, within the registered rule.
- The replay of the documented rule (#63) from the decoded weather gives the same values. The largest relative
  difference is 1.2e-7; the registered rule allows 1e-4.
- With the opposite flux sign the replay selects the other regime for the stable and the unstable case.
- A pristine repeat and two observer runs give the concentration bytes of the archived pristine run.
- Air density now falls with height. The quotient gradient/density is -8.2e-5 to -1.0e-4 per metre.

**Correction to one table of this observation.** `density_by_height` sorts the density by the height *after* the local
step, but the original samples density at the height *before* it. Some values are therefore in a neighbouring band. No
check uses the bands. The stored evidence stays as it is. The correct bands are in the
[newer observation](../../fixtures/corpus/original-resolved-151-v1/observation.json).

## Resolved inputs of the original

A second logging-only observer writes what the original resolves, in the
[form of the evidence gate](../../schemas/resolved-inputs-v1.schema.json).
[Registration](../../fixtures/corpus/original-resolved-151-v1/registration.json), committed before the first run, with one
amendment to the control runs;
[one export per case and the receipt](../../fixtures/corpus/original-resolved-151-v1/).
This is one side only. It is no evidence about the candidate and changes no verdict.

**The observer changes no particle bit.** The original can write its complete particle state: position in binary64,
turbulent velocity, next time step and mass. With that option on, the pristine program and the observer give
byte-identical files after each of the 12 outer steps. All six runs of a case give the concentration bytes of the archived
pristine run, and all observer runs give the same particle records.

| | Stable | Neutral | Unstable |
| --- | --- | --- | --- |
| Longitude of all particles [deg] | 10.0000 to 10.1713 | 10.0000 to 10.1822 | 10.0000 to 10.2030 |
| Latitude of all particles [deg] | 9.8978 to 10.0000 | 9.8903 to 10.0000 | 9.8623 to 10.0030 |
| Highest particle [m] | 468.12 | 1470.78 | 2054.84 |
| Heights with a sample | 23 | 45 | 51 |
| sigma_w at release [m/s] | 0.3053 | 0.5245 | 0.8098 |

- The grid is 33 x 32 cells of 11.25 x 5.806 degrees, with 38 stored heights and analyses at 0 and 10,800 s.
- Surface values, wind, density and density gradient have one value in all 2,112 cells of each height.
- No step ran above the mixing height.
- The original stores the vertical turbulent velocity divided by sigma_w. The export holds the product in m/s, because the
  form asks for m/s. u is along the wind and v across it. A candidate export has to use the same convention.
- The samples cover the heights that the gate requires if the candidate stores the wind heights of the case and no candidate
  particle rises above the highest particle of the original. Otherwise the original has to be observed again with the
  additional heights. This was the case with the [density rule](../input-field-evidence.md#state-of-the-pbl-cases), which
  needs the stored heights of the original in both programs. The next section has these heights.

### Further sample heights

If both programs store the heights of the original, some layers are no longer split by a wind height of the case, and the gate needs
the midpoints of the whole layers. [`original_resolved_heights.py`](../../scripts/corpus/original_resolved_heights.py) derives the list with the function
of the gate itself, from the first export and the release height only. No candidate value is used.
[Registration](../../fixtures/corpus/original-resolved-151-v2/registration.json), committed before the run;
[complete exports and receipt](../../fixtures/corpus/original-resolved-151-v2/).

| | Stable | Neutral | Unstable |
| --- | --- | --- | --- |
| Heights that the gate requires | 21 | 39 | 43 |
| Missing in the first export [m] | 83.133 | 85.300, 521.256, 974.042 | 87.198, 532.849, 995.715, 1966.357 |
| Heights with a sample now | 24 | 48 | 55 |

- The observer is the same program: sources, build and executable have the hashes of the first receipt. It only reads a longer list of heights.
- All criteria of the first registration hold again. Concentrations, particle states and particle records have the hashes of the first run.
- Without the samples at the added heights, each trace has the hash of the first one. So all earlier samples have their stored words at 5 positions and
  3 times.
- With these files the gate finds a sample of the original at every required height. This was tested with a **synthetic candidate** made from the
  original, which says nothing about the program. The gate refuses a removed height, the file of another case and a stale hash.
- `check` demands a revision of 40 digits and hashes of 64 digits in the receipt. This tests the form only. The receipt names the tool by its revision
  `9eccda09`, which still has the version that made the run, and not by a hash. So this later check of the tool changes no statement of the receipt.

A record names the file of this folder as `original_resolved`. The first export stays for the evidence that is bound to it. This is one side only,
and all three cases stay `INPUT_EQUIVALENCE_NOT_DEMONSTRATED`.

The [v3 sampling extension](r2-vertical-sampling-151.md) covers the higher stable seed-0 maxima from PR #841 and the original
mixing-height endpoints and midpoints for all three cases.

**If a candidate particle rises above the highest one of the original**, the gate reports missing samples of the original.
[`trajectory_heights.py original`](trajectory-heights-151.md#procedure) writes the registration for steps 1 and 2 from the runs of the candidate. By hand:

1. Copy the registration to a new folder with the next version. Append the highest particle of the candidate to `highest_particles_m` of the case.
   This number only selects heights.
2. Run `original_resolved_heights.py --registration <folder> heights`, enter both lists, and commit before the run.
3. Run `observe`, `report` and `check` with the same `--registration`. The stored folders do not change.

If that height is above the mixing height, the registration has to say it first. There the original moves a particle with `interpol_wind` and does not read
this density pair (`advance_mod.f90:adv_above_pbl`). Other stored heights than those of the original are not covered; the density rule refuses them.

## The vertical rule

**Decided on 2026-12-30 (#760).** The density pair may differ by the rounding of the operations of the original. The
[rule](../input-field-evidence.md#density-pair-in-the-vertical-check-760) follows from the operation counts of #625, not from
the numbers below. They are the state before the decision.

The gate compared density and density gradient of both programs bit for bit. This may not hold, even if both programs
use the same formulas.

- **Registered observation of the original alone.** The stored fields are uniform, but the interpolation weights are
  rounded. Density at one height therefore depends on position and time: other bits at 14 of 23, 20 of 45 and 32 of 51
  heights, and up to 3.2e-7 relative. The gradient differs by up to 3.2e-7. Compared were 5 positions at 3 times.
- **Unregistered diagnosis, not evidence.** The #625 formulas were replayed for every 20th local step of the #151 traces
  (22,019, 6,572 and 9,998 samples). About 15 % of the pairs had equal bits. The largest relative differences were
  3.8e-7, 3.0e-7 and 4.1e-7 for density, and 5.3e-5, 5.5e-5 and 3.1e-5 for the gradient.

## What the candidate resolves

`tests/corpus_pbl_inputs_151.rs` runs the production PBL diagnostics on a device with the surface fields of the cases
and reads the results back. Recorded on Microsoft Basic Render Driver (WARP, dx12, software WGSL) at commit `80c33936`.
The diagnosis kernel and its host path for these fields are unchanged since then:

| Case | u* [m/s] | 1/L [1/m] | Mixing height [m] | w* [m/s] | w* of the original [m/s] |
| --- | --- | --- | --- | --- | --- |
| `PBL-STABLE-004-R2` | 0.25327408 | 0.013723579 | 484.1166 | 0 | 0 |
| `PBL-NEUTRAL-005-R2` | 0.40563303 | 0.00010001 | 1476.4421 | 0 | 0 |
| `PBL-UNSTABLE-006-R2` | 0.31767586 | -0.052296452 | 2054.8499 | 2.0429733 | 2.1639946 |

u*, 1/L and mixing height have the bits of the original and select the intended regime. w* of the unstable case is
5.6 % lower (#667). CI does not run this test.

**These equal bits prove no derivation.** The kernel takes u*, 1/L and mixing height as inputs, and the test gives it the values of the case, which are those of the
original. It copies them. Only w\* is derived.

The canonical route with [regional weather of the same source](regional-weather-520.md) has the stored heights of the original and
a w\* of 2.1639938 m/s. It derives all four. There the mixing height, 1/L and w\* differ in their last digits, as do U and V on the MX150.

## Open fields of the #52 gate

All other 16 fields are equivalent, before and after. Since #673 the gate accepts bound evidence for a field, and
`meteorology.oracle_transformation` is demonstrated with it. [What each field needs and what is
missing](../input-field-evidence.md).

| Field | Candidate | Original | Evidence for the revised cases | Still open |
| --- | --- | --- | --- | --- |
| `meteorology.oracle_transformation` | declared case values | GRIB on 37 sigma levels, then `calcpar` | decoded weather, `calcpar` values and values at the particles equal the case | nothing: demonstrated with an evidence record (#673) |
| `meteorology.candidate_transformation` | uniform fields; provided u*, 1/L and mixing height | the same values, derived | device readback equals them bit for bit, but as copied inputs | the [canonical route](regional-weather-520.md) in the corpus runner. Its surface fields and wind differ by rounding, for which [rules](../input-field-evidence.md#surface-values-and-wind-of-the-candidate-151) exist now |
| `domain_grid` | 32 x 32 cells of 0.1 degrees | global 32 x 32 grid | original side exported: grid, uniform fields, all particle positions | export of the grid and fields, which [regional weather](regional-weather-520.md) supplies, and the particle positions of the candidate |
| `vertical_coordinate` | 8 fixed heights | 37 sigma levels | original side exported: wind and density pair at [all required heights](#further-sample-heights) | the same samples of the candidate. Its [stored heights](regional-weather-520.md#comparison) equal those of the original, and the [rule for the wind](../input-field-evidence.md#surface-values-and-wind-of-the-candidate-151) exists |
| `representation_differences` | see the case file | see the case file | limitations are named with their owners | each named limitation |

The original adds the density quotient to its vertical drift. The candidate has a producer for it (#625), but the
corpus runner still uses the legacy diagnostic step with a constant of zero. The runner moves to the canonical
driver in #520; the canonical turbulence inputs belong to #113.

Two further differences are no input of the weather. The original draws a turbulent velocity at release and the
candidate now does so, too (#650). Local and outer time steps are compared in #630.

## What has to happen before the gate can pass

1. **Evidence for the four open fields.** The intake exists (#673), and the original exports its
   [resolved inputs](../input-field-evidence.md#what-a-sufficient-record-contains). The candidate has to export its own
   after #113, #667 and #625, because an earlier export would be stale.
2. **Density quotient** in the corpus runner: #520 and #113, with the fields of #625.
3. **w\*** as in the original for the unstable case: #667.
4. **Initial turbulent state**: #650.
5. **Vertical rule**: decided, see above. It also holds for the
   [pair at the release height](../input-field-evidence.md#density-pair-at-the-release-height-760) in
   `meteorology.candidate_transformation`. The values of the candidate are missing.

An ensemble of originals (#57) also needs a seed admission for the revised cases. The current
[admission list](../corpus-stochastic-admissions-11.2-v1.json) covers the earlier ones only.

## Reproduce

```bash
scripts/run-corpus.sh oracle PBL-STABLE-004-R2          # also -005-R2 and -006-R2; prints the run directory
python scripts/corpus/pbl_case_inputs.py observe --data-root <data root> --output <new directory> \
    --archives <stable run> <neutral run> <unstable run>
python scripts/corpus/pbl_case_inputs.py report <new directory>
python scripts/corpus/pbl_case_inputs.py check           # offline
python scripts/corpus/test_pbl_case_inputs.py            # offline, also runs the #52 gate
cargo test --test corpus_pbl_inputs_151 -- --nocapture   # device required

python scripts/corpus/original_resolved_inputs.py observe --data-root <data root> --output <new directory>
python scripts/corpus/original_resolved_inputs.py report <new directory>
python scripts/corpus/original_resolved_inputs.py check   # offline
python scripts/corpus/test_original_resolved_inputs.py    # offline

python scripts/corpus/original_resolved_heights.py observe --data-root <data root> --output <new directory>  # clean checkout only
python scripts/corpus/original_resolved_heights.py report <new directory>
python scripts/corpus/original_resolved_heights.py check  # offline
python scripts/corpus/test_original_resolved_heights.py   # offline
```
