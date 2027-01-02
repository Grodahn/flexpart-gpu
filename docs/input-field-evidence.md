# Evidence for single fields of the input-equivalence gate (#673)

The #52 gate leaves five fields open for a synthetic case with turbulence. An evidence record can close a field.
The record names artifacts. [`field_evidence.py`](../scripts/corpus/field_evidence.py) reads the artifacts and
derives the status. A record that states a result is refused, because its
[schema](../schemas/field-evidence-v1.schema.json) has no place for one.

This is about inputs only. It says nothing about transport parity.

## Rules

- Each field needs its own positive evidence. The checker runs one check for each field that the record names.
- A broken binding gives `integrity_error`: other case or case version, other hash, other original revision or
  environment, other original run, other physics profile, other checker version. A refused record gives this
  status for all five fields.
- Missing or insufficient evidence stays `not_demonstrated`. A mismatch that the gate found stays a mismatch.
- Values are compared as binary32 words. The only tolerance is the registered #63 rule, and only for values of the
  original against the case, as registered in #151. A new tolerance needs its own registration first.
  The density pair may differ by registered rounding in the [vertical check](#density-pair-in-the-vertical-check-760) and
  at the [release height](#density-pair-at-the-release-height-760). The surface values and the wind of the candidate may
  differ from those of the original by [registered rounding](#surface-values-and-wind-of-the-candidate-151) too.
  Each of these rules counts only if the record names it, and a named rule is always verified by its hash.
  The initial turbulent velocities alone may be [equal in distribution](#initial-turbulent-velocities-744) instead.
- The evidence of the original always comes from the pristine program. The scored original is that program or its
  [seed instrument](#a-scored-original-with-a-seed-151).
- Without a record the report has the same bytes as before #673.
- Covered: forward synthetic cases with uniform wind and turbulence. Convection, deposition, decay and real
  weather have no evidence contract yet, so their fields stay open.

## What a sufficient record contains

| Field | Artifacts | The checker requires |
| --- | --- | --- |
| `meteorology.oracle_transformation` | observation, its registration, the #63 rule, manifest of the pristine original run | The run read the current case, options, weather flags and profile. Every decoded message holds the case value. `calcpar` gives one set of u\*, 1/L, w\* and mixing height in all cells, equal to the case. Values at the particles agree |
| `meteorology.candidate_transformation` | the above, resolved inputs of both programs | Readback from `corpus-run`: u\*, 1/L, w\* and mixing height equal the original, wind equals the case (equal bits, or the [rules of #151](#surface-values-and-wind-of-the-candidate-151)), density and its gradient at the release height equal the original (equal bits, or the [density rule](#density-pair-at-the-release-height-760)) |
| `domain_grid` | original run, resolved inputs of both programs | Both grids are the declared ones in geographic degrees. All positions of all particles of both programs lie inside **both** grids and outside the polar grid of the original. Every quantity of the enabled operators has one value in all cells. Uniform fields alone are refused |
| `vertical_coordinate` | original run, #63 rule, resolved inputs of both programs, optional [density rule](#density-pair-in-the-vertical-check-760) and [wind rule](#surface-values-and-wind-of-the-candidate-151) | Heights above ground. Wind, density and density gradient agree at the ground, the release, the highest particle, at every stored height of either program below it, and halfway between |
| `representation_differences` | all of the above | No open limitation in the case, or each one [resolved by the record](#limitations-of-the-diagnostic-route-520), **and** the four other fields follow from the same record, all fields are constant between analyses that cover the run, all particles start in the same turbulent state (equal bits, or [equal distribution](#initial-turbulent-velocities-744)), and every declared difference has a check |

The [form for resolved inputs](../schemas/resolved-inputs-v1.schema.json) is the same for both programs. The
original [writes it](research/pbl-input-equivalence-151.md#further-sample-heights) for the PBL cases, the
[candidate does](research/candidate-export-520.md) for one realization on the canonical route. The checker binds such a file and evaluates its values, but it cannot see whether the program measured
them correctly. That proof belongs to the package that adds the export. The export comes from an earlier run of
the same executable, because the scored run has it as an input.

## A scored original with a seed (#151)

Ten realizations of the original need the seed instrument, which is another executable than the one that gave the
evidence. [`seeded_original.py`](../scripts/corpus/seeded_original.py) relates the two by a
[registered rule](../fixtures/corpus/seeded-original-151-v1/registration.json):

- The two programs, the contract, the patch and the environment are those of the #360 admission.
- The case, its Fortran input, its options and its weather are those of the [#848 qualification](research/pbl-r2-oracle-seed-admission-848.md).
  There the instrument without a seed and the pristine program gave the same bytes in both concentration files and the same
  particle values at the start of the run.
- The scored run names the hashes of all three documents, one of the qualified identities and the initial state of that identity.

Everything is compared for equality, and any other value or a missing entry is an `integrity_error`. The rule
makes no field equivalent. A scored pristine run is judged as before.

## Density pair in the vertical check (#760)

The original interpolates density and its gradient in binary32. Its own density at one height is therefore not one bit
pattern. By the maintainer decision of 2026-12-30 the pair may differ by the rounding of the same operations. The rule counts
only if the record names the artifact `density_pair_rule`, which is always the
[registration](../fixtures/corpus/density-pair-760-v1/registration.json). Without it, equal bits are required.
[`density_pair.py`](../scripts/corpus/density_pair.py) checks, with epsilon = 2^-23:

| Compared | Largest difference |
| --- | --- |
| Stored heights of both programs | none, equal words |
| Density of each stored level, candidate against original | T = 2.86e-6 of the value (24 epsilon) |
| Gradient of each stored level, candidate against original | (T of the upper node + T of the lower node) / their distance, and 7.2e-7 of the value |
| Each sample against the exact interpolation of the stored levels of the **same** program | 18 epsilon (candidate), 10 epsilon (original) |

All numbers are sums of operation errors that #625 registered. The author knew the measured differences in the
[#151 report](research/pbl-input-equivalence-151.md#the-vertical-rule), and used none of them.

**What it separates.** Copies of the three original documents were changed into what a wrong rule would export. The table
has the largest difference in units of its bound. A value above 1 is refused.

| Export | Stable | Neutral | Unstable |
| --- | --- | --- | --- |
| Samples of the original itself | 0.16 | 0.12 | 0.14 |
| Dry density | 1297 | 1702 | 2214 |
| Quotient formed on the grid | 65 | 129 | 183 |
| Nearest level | 15561 | 14124 | 12807 |
| One-sided gradient | 191 | 313 | 378 |
| Gradient zero | 3113 | 6998 | 8284 |

`python scripts/corpus/test_density_pair.py shares` prints it. No value of the candidate exists yet.

**Not covered:** the check does not see how a turbulence kernel forms the quotient (#625 D).

## Density pair at the release height (#760)

`meteorology.candidate_transformation` applies the same rule and the same code to the release height alone: the stored
levels from the ground to the first one at or above it, and the one sample of each program. The first local step of the
original reads the pair with the same two routines as at every other height, so no new number is needed. A
[second registration](../fixtures/corpus/density-pair-release-760-v1/registration.json) derives this from the source. The
rule counts only if the record names it as `density_pair_release_rule` **and** the rule itself as `density_pair_rule`.
Otherwise equal bits are required. This rule does not cover u\*, 1/L, w\*, mixing height and wind.

**The original against itself.** The archived traces of #151 hold the pair at 50 m for 5 positions and 3 times in each case.
All [45 pairs](../fixtures/corpus/density-pair-release-760-v1/release-samples.json) pass. The largest spread is 2.0e-7
relative.

**Wrong rules at 50 m**, in units of the bound as above:

| Export | Stable | Neutral | Unstable |
| --- | --- | --- | --- |
| Export of the original at the release | 0.03 | 0.06 | 0.14 |
| Dry density | 1297 | 1702 | 2214 |
| Quotient formed on the grid | **0.08, not refused** | **1.03, not reliable** | 3.25 |
| Nearest level | 497 | 981 | 1992 |
| One-sided gradient | 2.9 | 6.5 | 6.7 |
| Gradient zero | 1263 | 1257 | 1256 |

**The quotient formed on the grid is separated in the unstable case only.** The table has the wrong rule in binary64,
rounded once. A candidate calculates in binary32, and then its own rounding counts too:

| Quotient formed on the grid, binary32 | Stable | Neutral | Unstable |
| --- | --- | --- | --- |
| At 50 m | 0.08, not refused | 0.998, not refused | 3.22 |
| `vertical_coordinate`, all heights | 65 | 129 | 183 |

- Stable: the quotient has almost the same value at the two levels around 50 m (-8.685e-5 and -8.686e-5 per metre). The wrong
  rule changes the gradient by 1 epsilon. The original itself changes by 1.7 epsilon between positions and times.
- Neutral: the wrong rule changes the gradient by 19 epsilon. The registered operations of a candidate allow 18, so its own
  rounding decides the result.

So `meteorology.candidate_transformation` alone does not exclude this rule. `vertical_coordinate` refuses it in all three
cases, and the gate needs all fields. **This holds only if the candidate reads the pair at the release by the same path as at
the other heights.** A candidate that is wrong in the sample at 50 m only passes both checks in the stable and the neutral
case, with an error inside the registered rounding. The export (#520) has to show that there is one path.

## Surface values and wind of the candidate (#151)

The candidate derives these values from the weather, so its arithmetic gives other last digits than the Fortran runtime. The
maintainer decided on 2026-12-31 to use the way that is closest to FLEXPART 11.2. Registrations apply this, one file
for the wind and two for the surface: the decision names the surface values, and the wind follows by the same principle.
[`surface_wind_rule.py`](../scripts/corpus/surface_wind_rule.py) checks them, with epsilon = 2^-23. Without the named
artifact, equal words are required as before.

| Artifact | Compared | Largest difference |
| --- | --- | --- |
| [`surface_rule`](../fixtures/corpus/surface-wind-rules-151-v1/surface-registration.json) | u\*, 1/L, w\* and mixing height of each program against the possible results of `calcpar` for this column | the bounds of [#667](research/convective-pbl-63.md#device-result-667). **Exactly one** result has to fit |
| | Level, sublevel, passes and regime of both programs | none |
| | Candidate against original | the same bounds: 0.09, 0.19 and 0.45 m for the height |
| [`surface_limit_rule`](../fixtures/corpus/surface-wind-rules-151-v1/surface-limit-registration.json), required by `surface_rule` | 1/L of each program, where L is certainly at its limit of 9999 m | the rounding of the quotient 1/9999: 2.5 epsilon (candidate), 0.5 epsilon (original) |
| [`wind_rule`](../fixtures/corpus/surface-wind-rules-151-v1/wind-registration.json) | Stored heights of both programs | none, equal words |
| | U and V of each stored level, candidate against original | 11 epsilon of the value; none at the lowest and highest level, which are copies |
| | U and V of each sample against the stored levels of the **same** program | 18 epsilon (candidate), 10 epsilon (original) |
| | W | zero as a number, in both programs |
| | Original against the case | unchanged: the #63 rule |

**The path is inferred.** Neither program exports its level and sublevel. The height shows them: `richardson` returns one of
20 fixed heights in each layer. In these columns the next one is 4.3, 9.7 or 10.3 m away, more than 20 times the bound. A
height that fits no result or two results is refused. In the stable case rounding also admits the next lower sublevel; a
candidate there is refused, because the original is not there. The number of passes follows from the sign of the heat flux only.

**1/L at the limit.** In the neutral case L is about 598,000 m, and `calcpar` limits it to 9999 m. The bound of #667 is there the
error of the *unlimited* L. Alone it would accept limits from 9994 to 10004 m, which are other rules and no rounding. So a second file
narrows 1/L where the error of L cannot change the limit. If the error reaches 9999 m, the bound of #667 stays alone.

**All values are checked as binary32 numbers**, and every sample in the files is judged, not only those at the required heights.

**The wind has the operations of the density.** In the original, one loop interpolates both with the same weights, and one
block remaps both to the stored levels. On the device, the two samplers have the same text for these steps. So the counts of #625 and #760 hold without a new number. A test
compares both samplers and binds the counted text of `shared_height_wind_sample.wgsl` and `shared_height_uv.wgsl` by hash.
A change there needs a new count. Since #757 three samples of the wind use this shader: both transport stages and the start wind.
The count is about its output, U and V in m/s. The start wind is no longer that output after `pbl_sample_gate.wgsl`, which replaces U and V.

**What was tested**, from stored values only (`python scripts/corpus/test_surface_wind_rule.py`), as largest part of the bound. The first row compares with the results of `calcpar` in binary64, the others with the original:

| Values | Surface | Wind levels | Wind samples |
| --- | --- | --- | --- |
| Original itself, wind at 5 positions and 3 times | 0.031 | - | 0.20 |
| MX150 readbacks of [#520](research/regional-weather-520.md) | 0.016 | 0.073 | 0.056 |
| WARP readbacks of #520 | 0.042 | 0 | 0.089 |

The readbacks were **known before the registration**, and the rule was proposed because of them. No number comes from them.
They have no samples at 1, 3 and 4 of the required heights. They come from a device test, not from the scored program.

Refused in every case: the next sublevels, the wrong flux sign, the regime or a single value of another case (except w\* = 0),
a limit of L of 9994, 9998, 9999.01, 10000 or 10004 m (neutral case), an error of 0.1 % in a surface value, the device readbacks with a wrong flux sign, a foreign column or one changed cell, exchanged U and
V, the wrong sign, a scale error of 3e-6 in the wind, W other than zero, a missing sample, NaN and infinity.

**What these rules and cases cannot show:**

- **A copy of the original passes.** No rule sees whether a value was measured or copied. The binding to executable, revision and adapter shows
  which program wrote the file, not where the values come from. The export (#520) has to show that its values are device readbacks.
- The wind has the same constant value in all three cases, at all heights and times. The wind of another case, height, time or cell passes.
- The weather does not change in time and space. Exchanged analyses or cells pass.
- The wrong rules `layer_may_be_unstable` and `wstar_from_limited_height` of #63 change nothing in these columns.
  `no_excess_temperature` and `wstar_with_density` change the unstable case only.
- A program that ends the search after two passes with the same result is not seen.

The export of the candidate has to deliver smallest and largest value over **all** cells and both analyses, unrounded, read
back from the weather that the run of the same executable adopted. It has to name which of the three wind samples it reads. The [export](research/candidate-export-520.md#what-is-read) reads none of them: it takes a fourth one with the same sampler and buffers.

## Initial turbulent velocities (#744)

Each program draws these velocities itself, so equal bits are impossible. By the
[decision of 2026-12-29](research/release-initialization-650.md#decision-equal-initial-states-for-151), two draws count
as equal if both meet the rule that #650 registered. The status is then `equivalent`, and its text says
"EQUAL IN DISTRIBUTION, not in bits". Without the artifacts below, only equal bits count. No other field can use them.

| Artifact | Content |
| --- | --- |
| `release_distribution` | [Record](../schemas/release-distribution-v1.schema.json): case, rule and limits; for each program its revision, executable, release state of the case, random stream, hash of the ensemble and results |
| `release_rule`, `original_release_receipt`, `original_release_ensemble` | Always the registered files in `fixtures/turbulence/release-ensemble-650-v1` |
| `candidate_release_ensemble` | Sums and class counts of the candidate with the registered key, in the format of the original `output.txt`, rows `G`, `E`, `EB` and `F` |

A scored pair also needs the three artifacts of [the next section](#random-states-of-the-scored-runs).

[`release_distribution.py`](../scripts/corpus/release_distribution.py) checks the record:

- **Recomputed for each side**: all 285 tests and the range rule, from the sums and class counts. All 15 cells need
  65,536 releases and the scales of the original. Recorded results only have to agree; they decide nothing.
- **Compared**: case, limits, revision, adapter and streams; the release states with the resolved inputs; the original
  executable with the original run.
- **Refused**: the same numbers on both sides, a program that starts at rest, a release above the mixing height,
  values that are not finite.
- **Verified by hash only**: the sums and counts, because the single numbers are not stored. Also the velocities of the
  case runs: the check sees that they are not zero and differ, but not their distribution.
- **Not verified by this check alone**: that the named candidate executable wrote the ensemble. For a scored pair the
  receipt of the next section shows it. A diagnostic report without the runs of a pair says nothing about it.

The rule is about normalized numbers at 0.05 to 0.95 h. The PBL cases release at 50 m, which is 0.10, 0.034 and 0.024 h,
so two of them lie below the lowest registered height. The numbers do not depend on the height, but sigma does. Its
arithmetic is a separate rule of #500 and #650.

### Random states of the scored runs

The check above reads the pristine seed of the original and one registered key. A scored run has another random state: each
identity of the seed instrument has its own number table, and each realization of the candidate its own Philox key. That one
state meets the rule says nothing certain about another one. By the
[registration](../fixtures/corpus/release-records-744-v1/registration.json) a scored pair therefore needs an ensemble from
the state of each of its two runs, and both have to meet the same unchanged rule.

| Artifact | Content |
| --- | --- |
| `candidate_release_receipt` | [Receipt](../schemas/release-ensembles-v1.schema.json) of `corpus-run --release-ensembles`: execution, build, adapter, case, realization, hash of the run receipt, release state, both random states, the hash of both ensembles and of the draws, and the resource check |
| `scored_candidate_release_ensemble` | Ensemble with the key of the realization |
| `scored_candidate_release_draws` | Velocities, as binary32 words, of the particles of the case and of the first cell of this ensemble |
| `seeded_original_release_ensembles` | Always the [committed document](../fixtures/corpus/release-records-744-v1/seeded-original.json) for the identities 1 to 10. A scored original without an identity has the ensemble of #650 |

[`scored_release.py`](../scripts/corpus/scored_release.py) asks for them as soon as the gate has the #53 records of a pair:

- **Program of the candidate**: every entry of the receipt has to equal the receipt of the run whose inputs the record
  holds, and that run has to be the [scored run](canonical-corpus-route.md#what-is-bound). So a record of another revision, executable, build, adapter,
  case or realization is `integrity_error`. So is a key that the case does not declare for this realization.
- **Same draw**: `corpus-run` releases the 15 cells with the production stage in the process of the observed run. The particles of the case
  have the first logical IDs of its second ensemble. If they are not the same numbers, it ends without a receipt.
  The gate repeats this from the draws: the velocities of the case have the hash that the resolved inputs of the run name, they are
  one draw with the first releases of the first cell, and this cell gives its rows of the ensemble bit for bit. So an ensemble
  of another realization with the label of this one is `integrity_error`. So are equal numbers in the registered and the
  scored ensemble, if they name two random states, and different ones, if they name the same.
  The other 14 cells follow by the hash of the file. That the registered ensemble has the registered key is stated by the receipt only,
  except for the realization 0, whose ensemble it is; the numpy check of the note calculates it again.
- **Original**: the applied initial state of the scored run has to be that of its ensemble. The gate knows the hash of the committed document.
- **Form**: a row of an ensemble that repeats is refused, and so are class counts that do not follow their cell.
- **`not_demonstrated`**: a missing artifact, an identity without an ensemble, an ensemble that does not meet the rule, and equal numbers on both sides.

The particles of a case cannot be the ensemble: a case releases 500 or 1000, the rule needs 65,536 in each cell. The detail of
the field names the smallest shift that it would find at that size. All sizes, the results and the commands are in the [note](research/release-records-744.md).

## Limitations of the diagnostic route (#520)

The revised PBL cases name limitations that the diagnostic route has and the canonical one has not. Their files keep their bytes. A record resolves a limitation if it names the artifact
`limitation_resolutions`, which is always the [registration](../fixtures/corpus/limitation-resolutions-520-v1/registration.json), and holds the evidence that this file demands.
Without the artifact every named limitation blocks the field, as before. All earlier records and reports keep their verdicts.

| Limitation | Evidence in the record | Also required |
| --- | --- | --- |
| `DENSITY_GRADIENT_DRIFT` | receipt of the canonical run; in every step a density gradient other than zero at every sampled height | `vertical_coordinate` from the same record compares it with the original |
| `CONVECTIVE_VELOCITY_SCALE` | receipt of the canonical run; in every step a positive value | `meteorology.candidate_transformation` from the same record compares it with the original |
| `INITIAL_TURBULENT_STATE` | receipt and all five artifacts of the [#744 record](#initial-turbulent-velocities-744) | the #744 check passes. Equal bits or velocities other than zero are not enough |

[`limitation_resolutions.py`](../scripts/corpus/limitation_resolutions.py) refuses another version of the case and a changed proof file. A limitation without an entry stays open.

**Not shown by the gate:** that the kernel adds the density term to the drift as the original does. The record shows the input, and the receipt the route. The term itself is shown by the
device tests that the registration names, for one pass in each step ([#625](research/density-drift-625.md#implementation)).

## Use

```bash
# Diagnostic report without a binding. It never authorizes scoring.
python scripts/corpus/input_equivalence.py --case PBL-STABLE-004-R2 \
    --field-evidence fixtures/corpus/field-evidence-673-v1/PBL-STABLE-004-R2/record.json
python scripts/corpus/test_field_evidence.py
python scripts/corpus/test_density_pair.py
python scripts/corpus/test_surface_wind_rule.py
python scripts/corpus/test_original_resolved_heights.py
python scripts/corpus/test_release_distribution.py
python scripts/corpus/test_scored_release.py
```

For a bound report, the selection of the [#53 binding](run-provenance.md#52-input-equivalence-reports) gets the entry
`field_evidence` with the path of the record. The record and its artifacts are then required inputs of both
executions, and the evidence must name the executables, revision and adapter of the scored pair.

A record for a scored run also names the artifact `candidate_receipt`, the receipt of the run that exported the inputs. The gate compares
[each of its entries](canonical-corpus-route.md#what-is-bound) with the scored run and checks the documents of all steps. A bound record with a
candidate document and without a receipt gives `integrity_error`. Without a binding the receipt is optional, so the stored records keep their result.

## State of the PBL cases

[Records](../fixtures/corpus/field-evidence-673-v1/) exist for `PBL-STABLE-004-R2`, `PBL-NEUTRAL-005-R2` and
`PBL-UNSTABLE-006-R2`. They use the #151 observation and the archived manifests of its original runs. The verdict stays
`INPUT_EQUIVALENCE_NOT_DEMONSTRATED`.

The table is about a scored run. The records name no document of the candidate. Since #520 a scored run can use the canonical route with
[its own evidence](canonical-corpus-route.md#ensemble-with-evidence), but the final runs wait for #643. The
[export of #520](research/candidate-export-520.md#result) gives such documents for one realization of each case. With them, `meteorology.candidate_transformation` and `domain_grid`
are equivalent in all three cases and `vertical_coordinate` in two. In the stable case the export has no sample at the height of its own highest particle.

| Field | State | Missing | Owner |
| --- | --- | --- | --- |
| `meteorology.oracle_transformation` | demonstrated | - | - |
| `meteorology.candidate_transformation` | open | Final runs on the canonical route. Its [export](research/candidate-export-520.md) exists | #151 |
| | | The [rules for rounding](#surface-values-and-wind-of-the-candidate-151) of u\*, 1/L, w\*, mixing height and wind exist. The export passes them | #520, #151 |
| `domain_grid` | open | Final runs on the canonical route | #151 |
| `vertical_coordinate` | open | Final runs on the canonical route | #151 |
| | | The [rule for the density pair](#density-pair-in-the-vertical-check-760) exists. The canonical route [stores the same heights](research/regional-weather-520.md#comparison) as the original, and the export passes the rule where the original has samples | #520 |
| | | Samples of both programs at the higher one of the two highest particles, and midway between it and the next lower knot (stored height, release height or ground). [A procedure](research/trajectory-heights-151.md) obtains them. It is qualified as a tool; the final runs wait for #650 and #643 | #151 |
| `representation_differences` | open | A record of the canonical route resolves [the limitations that the cases name](#limitations-of-the-diagnostic-route-520), except the initial turbulent state | #520, #650 |
| | | Initial turbulent state. The rule exists (#744) and the forward candidate has the [production initialization](research/release-initialization-650-handoff.md). `corpus-run` writes [its ensembles](#random-states-of-the-scored-runs) beside the input evidence. The final ones wait for #643 and #650 | #744, #650 |
