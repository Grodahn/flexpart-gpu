# Ensemble statistics (#58)

[`scripts/evaluate/ensemble_statistics.py`](../scripts/evaluate/ensemble_statistics.py) combines
one [candidate ensemble](candidate-ensembles.md) and one [oracle ensemble](oracle-ensembles.md)
into one summary: descriptive statistics with uncertainty for each scalar of the
[distributional metrics](evaluation.md#distributional-metric-contract-issue-55), and the
difference candidate minus oracle. It holds no margin and no scientific verdict.

## Command

```bash
python scripts/evaluate/ensemble_statistics.py \
    --candidate-index CANDIDATE/ensemble-index.json \
    --oracle-index ORACLE/ensemble-index.json \
    --input-equivalence BINDINGS.json \
    --output SUMMARY.json
```

One index is enough for descriptive statistics; the summary is then `BLOCKED`. An existing
output with other content is never replaced. Equal input gives an equal file.

| Exit code | `state` | Meaning |
| --- | --- | --- |
| 0 | `ELIGIBLE` | Every prerequisite holds; the evidence may be scored. This is no parity statement. |
| 1 | `FAIL` | A deterministic invariant is violated in at least one member. |
| 2 | `INTEGRITY_ERROR` | Evidence is changed, contradictory or refused. No statistic is computed. |
| 3 | `BLOCKED` | Evidence is missing, incomplete or not demonstrated. |

`state_reasons` lists every reason, not only the worst one.

## What is checked before a member is used

1. **Completeness and provenance:** `load_complete_ensemble` of #56 and #57 verifies the index,
   every #53 run manifest and every file. A failed or missing member stays in the summary with
   its reason, and the ensemble is not used. A leading subset is not the declared ensemble.
2. **Input equivalence:** `BINDINGS.json` is a list of bound #52 reports with their verification
   context: `report`, `run_manifest`, `expected_run_id`, `selection`, `oracle_input_dir` and
   `search_roots`, with paths relative to the file. Each report is verified again. Every member
   of both ensembles must occur in a verified `INPUT_EQUIVALENT` report. The execution pair of
   a report says which inputs were compared; it is no statistical pair.
3. **Invariants:** each member passes the #54 gate alone. The summary lists every violation by
   member. One failed member makes the summary `FAIL`, whatever the means are.

Without two verified ensembles, demonstrated input equivalence and a #54 aggregate of `PASS`,
the comparison is `BLOCKED` and empty. The statistics of one ensemble are still reported,
because they say nothing about the other one.

## Sample

- One value per **RNG identity**. Repetitions of one identity must give equal values and count
  once; different values are an integrity error.
- Candidate Philox identities and original seeds are separate number spaces. The comparison is
  always `UNPAIRED`; equal numbers or positions are never a pair.
- `paired_difference` accepts only samples with the same identities of one generator, for
  example two candidate builds. Pair metrics (`paired.grid.*`) belong to one execution pair and
  are listed, not aggregated.
- Distinct identities are **assumed** independent. #56 and #57 show only that they differ.

## Formulas

The versioned contract
[`ensemble-statistics-v1.json`](../evaluation/ensembles/ensemble-statistics-v1.json) holds the
level, quantiles, rules and reason codes. The formulas are in
[`metrics.py`](../scripts/evaluate/metrics.py).

| Statistic | Definition |
| --- | --- |
| Mean | correctly rounded sum divided by `n` |
| Sample standard deviation `s` | divisor `n - 1` |
| Standard error | `s / sqrt(n)` |
| Median, quantiles 0.1, 0.25, 0.5, 0.75, 0.9 | linear interpolation at position `q (n - 1)` |
| 95% interval of the mean | `mean ± t(0.975, n - 1) · s / sqrt(n)` |
| Difference of the means | standard error `sqrt(s_c²/n_c + s_o²/n_o)`, t interval with Welch-Satterthwaite degrees of freedom |

The intervals assume approximately normal values. For ten realizations this is not testable
in a useful way, so the summary keeps all single values. The older `multiseed` block of
`evaluate_case.py` uses 1.96 instead of the t quantile and is too narrow for small samples; it
stays for old reports only.

## Status of a statistic

| Status | Reason codes | Interval |
| --- | --- | --- |
| `COMPUTED` | | yes |
| `DETERMINISTIC` | `NO_SAMPLING_VARIATION` | no; the case has no random numbers |
| `INCONCLUSIVE` | `SINGLE_REALIZATION`, `ZERO_VARIANCE`, `UNDEFINED_IN_MEMBERS` | no |
| `INCONCLUSIVE` | `BELOW_MINIMUM_REALIZATIONS` | yes, but it supports no conclusion |
| `BLOCKED` | `MEMBER_VALUE_UNAVAILABLE`, `SIDE_UNAVAILABLE` | no |
| `UNSUPPORTED` | `AXIAL_DIRECTION`, `LONGITUDE_WRAP` | no |
| `INTEGRITY_ERROR` | `MEMBER_INTEGRITY_ERROR`, `REPETITIONS_DIFFER` | no |

The minimum of ten realizations is read from `multiseed_policy` of the
[thresholds file](../evaluation/thresholds/README.md). If one member has no value for a metric,
the metric is not aggregated over the others.

Two scalars are the same quantity only if metric, version, weighting, species, vertical
reference, parameters, time window and output domain agree. Units and identity stay in every
entry.

## Interface for consumers

```python
from ensemble_statistics import aggregate_ensembles, validate_summary
```

`validate_summary` checks the [schema](../schemas/ensemble-summary-v1.schema.json) and the
content identity `summary_id`. The [verdict engine](scientific-verdicts.md) is the consumer. For a rule with another level, `metrics.welch_difference` takes
the two `statistics` objects of a scalar. Read `ensembles.candidate.execution` (`qualification`,
`evidence`) before any statement on the production model.

## Current limits

No real candidate/original pair is `ELIGIBLE` today:

- Input equivalence of the stochastic cases is not demonstrated ([open findings](open-findings.json)).
- #54 is `BLOCKED` for originals with deposition, for original runs from before #564 (no native
  particle masses), for `ADV-ANA-001-FP112` (no versioned analytic bound) and for candidate output on a
  grid.
- #54 is also `BLOCKED` for every candidate of the revised PBL cases: `corpus-run` writes particles but no output grid and
  no output windows (`INV-OUTPUT-GRID`, `INV-OUTPUT-CHRONOLOGY`). Ten members with complete input evidence do not change this.
  Owners: [#41](https://github.com/Grodahn/flexpart-gpu/issues/41) (gridding and averages over a period) and
  [#42](https://github.com/Grodahn/flexpart-gpu/issues/42) (output files). #60 needs both before it can compare grids.
- Candidates have particle metrics and originals have grid metrics, so no scalar is in both.
- `declared` original ensembles repeat one identity. A sample needs `--members prescribed`.
- An original ensemble with `--leading` members is `NOT_THE_DECLARED_ENSEMBLE`, as a leading subset of the candidate is.
