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
- Without a record the report has the same bytes as before #673.
- Covered: forward synthetic cases with uniform wind and turbulence. Convection, deposition, decay and real
  weather have no evidence contract yet, so their fields stay open.

## What a sufficient record contains

| Field | Artifacts | The checker requires |
| --- | --- | --- |
| `meteorology.oracle_transformation` | observation, its registration, the #63 rule, manifest of the pristine original run | The run read the current case, options, weather flags and profile. Every decoded message holds the case value. `calcpar` gives one set of u\*, 1/L, w\* and mixing height in all cells, equal to the case. Values at the particles agree |
| `meteorology.candidate_transformation` | the above, resolved inputs of both programs | Readback from `corpus-run`: u\*, 1/L, w\* and mixing height equal the original, wind equals the case, density and its gradient at the release height equal the original |
| `domain_grid` | original run, resolved inputs of both programs | Both grids are the declared ones in geographic degrees. All positions of all particles of both programs lie inside **both** grids and outside the polar grid of the original. Every quantity of the enabled operators has one value in all cells. Uniform fields alone are refused |
| `vertical_coordinate` | original run, #63 rule, resolved inputs of both programs | Heights above ground. Wind, density and density gradient agree at the ground, the release, the highest particle, at every stored height of either program below it, and halfway between |
| `representation_differences` | all of the above | No open limitation in the case, **and** the four other fields follow from the same record, all fields are constant between analyses that cover the run, all particles start in the same turbulent state, and every declared difference has a check |

The [form for resolved inputs](../schemas/resolved-inputs-v1.schema.json) is the same for both programs. The
original [writes it](research/pbl-input-equivalence-151.md#resolved-inputs-of-the-original) for the PBL cases, the
candidate does not yet. The checker binds such a file and evaluates its values, but it cannot see whether the program measured
them correctly. That proof belongs to the package that adds the export. The export comes from an earlier run of
the same executable, because the scored run has it as an input.

## Use

```bash
# Diagnostic report without a binding. It never authorizes scoring.
python scripts/corpus/input_equivalence.py --case PBL-STABLE-004-R2 \
    --field-evidence fixtures/corpus/field-evidence-673-v1/PBL-STABLE-004-R2/record.json
python scripts/corpus/test_field_evidence.py
```

For a bound report, the selection of the [#53 binding](run-provenance.md#52-input-equivalence-reports) gets the entry
`field_evidence` with the path of the record. The record and its artifacts are then required inputs of both
executions, and the evidence must name the executables, revision and adapter of the scored pair.

## State of the PBL cases

[Records](../fixtures/corpus/field-evidence-673-v1/) exist for `PBL-STABLE-004-R2`, `PBL-NEUTRAL-005-R2` and
`PBL-UNSTABLE-006-R2`. They use the #151 observation and the archived manifests of its original runs. The verdict stays
`INPUT_EQUIVALENCE_NOT_DEMONSTRATED`.

| Field | State | Missing | Owner |
| --- | --- | --- | --- |
| `meteorology.oracle_transformation` | demonstrated | - | - |
| `meteorology.candidate_transformation` | open | Stored readback from `corpus-run`. The recorded values come from the isolated diagnosis kernel | #151 |
| | | w\* of the unstable case (5.6 % lower) | #667 |
| | | Density pair: the runner uses a constant quotient of zero | #520, #113, #625 |
| `domain_grid` | open | Particle positions and grid of the candidate. The original side exists | #151 |
| `vertical_coordinate` | open | Density pair in the runner | #520, #113, #625 |
| | | Samples of the candidate at the common heights. The original side exists | #151 |
| | | [Decision about the rule](research/pbl-input-equivalence-151.md#open-maintainer-decision-the-vertical-rule): the density pair may not agree bit for bit | maintainer |
| `representation_differences` | open | The limitations that the cases name | #667, #625, #520, #650 |
| | | Initial turbulent state. Two independent random draws can never be equal, so a common prescribed state or a registered rule is needed | #650, maintainer |
