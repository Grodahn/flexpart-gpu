# Scientific verdicts (#59)

[`scripts/evaluate/scientific_verdict.py`](../scripts/evaluate/scientific_verdict.py) applies one
registered set of acceptance rules to one [ensemble summary](ensemble-statistics.md). It reads
the rules and never writes them. It has no margin of its own: without registered rules there is
no `PASS`.

## Command

```bash
python scripts/evaluate/scientific_verdict.py \
    --summary SUMMARY.json --rules RULES-ID@VERSION --output VERDICT.json
```

An existing output with other content is never replaced. Equal input gives an equal file.

| Exit code | `verdict` | Meaning |
| --- | --- | --- |
| 0 | `PASS` | Every gate and every criterion of the rules holds. |
| 1 | `FAIL` | An invariant or a gate is violated, or a difference is outside of its margins. |
| 2 | `INTEGRITY_ERROR` | The summary or the rules are changed, contradictory or do not fit each other. |
| 3 | `BLOCKED_MISSING_EVIDENCE` | An ensemble, invariant evidence, a scalar or the rules are missing. |
| 3 | `INPUT_EQUIVALENCE_NOT_DEMONSTRATED` | Both ensembles are complete, but #52 does not show equal inputs. |
| 4 | `INCONCLUSIVE` | The uncertainty is too large, or the sample too small, for `PASS` or `FAIL`. |
| 5 | `DIAGNOSTIC` | The rules were applied, but the result is no scientific verdict. |

The worst state decides, in the order `INTEGRITY_ERROR`, `FAIL`,
`INPUT_EQUIVALENCE_NOT_DEMONSTRATED`, `BLOCKED_MISSING_EVIDENCE`, `INCONCLUSIVE`, `PASS`.
`reasons` lists every cause outside of the single rules. The rules are applied only to an
`ELIGIBLE` summary.

`DIAGNOSTIC` replaces the result of the rules if

- the candidate has a `qualification` or `evidence` class that the rules do not accept,
- the owner declared the rules as `diagnostic`, or
- the candidate was built from a revision that does not hold the rules yet.

`criteria_outcome` keeps the result of the rules, also a `FAIL`. It is no verdict if `reasons` is
not empty.

A verdict covers only the case, the rules and the execution in `scope`. It is no statement on
another case, on the whole model or on operational use.

## Rules

A rules file follows [`acceptance-rules-v1.schema.json`](../schemas/acceptance-rules-v1.schema.json).
The physics issue of the process or #43 owns every number in it (`owner_issue`, `rationale`).

- **`case`** and **`contracts`** name the case manifest and the statistics, metrics and invariant
  definitions by hash. The numbers were chosen for these definitions only.
- **`accepted_candidate_evidence`** lists the classes of [#56](candidate-ensembles.md) that may
  get a scientific verdict.
- **`scalar`** is the complete identity of one scalar of the summary: metric, version, output,
  unit, weighting, time window and the other fields of the schema.

### Deterministic gates

| `kind` | Check |
| --- | --- |
| `every_realization` | Each single value of one ensemble is within the limits. One outlier is a `FAIL`; there is no averaging. |
| `deterministic_difference` | Candidate minus oracle is within the limits. Only for a case without random numbers. |

A limit may be `null` on one side. The #54 invariants are always checked and need no rule.

### Equivalence criteria

| `estimand` | Quantity |
| --- | --- |
| `difference_of_means` | mean of the candidate minus mean of the oracle |
| `ratio_of_means` | mean of the candidate divided by the mean of the oracle |

A criterion declares both `margins`, the two-sided `confidence_level` and the
`minimum_realizations` of each ensemble. The interval decides:

| Interval | Result |
| --- | --- |
| inside the margins | `PASS` |
| completely outside of one margin | `FAIL` |
| across a margin | `INCONCLUSIVE` |

A significant difference inside the margins passes. A difference that is not significant does
not pass if its interval crosses a margin. A level of 0.90 is the usual pair of one-sided tests
at 5%.

The interval is the unpaired Welch interval of #58, computed again at the level of the rule from
the spread and the size of both ensembles. For a ratio the engine tests the contrast
`candidate - margin * oracle` for each margin (Hauschke et al. 1999), so the uncertain oracle
mean is never a divisor. The interval of the oracle mean must be above zero; otherwise the
result is `INCONCLUSIVE`.

All criteria must pass, so several criteria do not make a wrong `PASS` more likely. They do make
a wrong `FAIL` more likely; the owner considers that when choosing the level.

## Registration

[`evaluation/acceptance/registry.json`](../evaluation/acceptance/registry.json) lists `id`,
`version`, `path`, `sha256` (of the canonical JSON) and `owner_issue`. **It is empty today.**

1. The owner adds the rules file and its entry, before the candidate is built. The
   [reference inventory](reference-inventory.json) hashes `evaluation/`, so its `COMPARISON-POLICIES`
   entry changes in the same commit.
2. A registered version never changes. Other numbers need a new version.
3. The candidate is built from a revision that holds the registration.

The engine compares the registration with the one in the candidate revision:

| `predeclaration` | Effect |
| --- | --- |
| `PREDECLARED` | equal registration; a scientific verdict is possible |
| `NOT_PREDECLARED` | `DIAGNOSTIC`; rules that are newer than the candidate could depend on its results |
| `REWRITTEN` | `INTEGRITY_ERROR`; another content under the same version |
| `REVISION_UNAVAILABLE` | `BLOCKED_MISSING_EVIDENCE`; fetch the candidate revision |

The verdict keeps the registration with its hash, and the hash of the summary. The engine cannot
see whether an owner chose numbers with knowledge of earlier runs, or which older version a
caller prefers. The review of the registration covers this; the verdict names the version.

The [thresholds file](../evaluation/thresholds/README.md) of the per-report evaluator is separate
and unchanged.

## Interface for #60

```python
from scientific_verdict import apply_rules, validate_verdict
```

`apply_rules(summary, rules_id, version)` returns the
[verdict document](../schemas/scientific-verdict-v1.schema.json) for every state. It verifies the
content of the summary, not the raw files; `aggregate_ensembles` of #58 does that, so #60 has to
call both in one run. `validate_verdict` checks a stored document.

## Open prerequisites of #60

The orchestration can call the stages, but no real case can reach `PASS` or `FAIL` on
equivalence today:

| Missing | Owner |
| --- | --- |
| Acceptance rules; the registry is empty | #7, #64, #34, #37 and #43 |
| Demonstrated input equivalence of the stochastic cases, with one bound #52 report per member | #7 (WIND), #151 (PBL), #34 and #37 (deposition) |
| Candidate output on a grid. Without it #54 stays `BLOCKED`, and no scalar is in both ensembles: candidates have particle metrics, originals have grid metrics | #41, #42 with the [output schema](scientific-output.md) of #40 |
| Mass ledger of originals with deposition (`DRY-007`, `WET-008`). The six cases without deposition have [native particle masses](evaluation.md#native-particle-masses-of-the-original-564) in new runs; ensembles from before #564 must be run again | #37 and #34 |
| Analytic bound for `ADV-ANA-001-FP112`; the versioned one names only `ADV-ANA-001` | no open owner; #60 has to name one |
| Candidate runs on the production path. The revised PBL cases [have them](canonical-corpus-route.md); the other cases use the legacy diagnostic timestep | #7, #34, #37, #64 |
| Candidate runs on a hardware adapter, if the rules require this evidence class | run with a GPU |

#60 itself has to provide:

- the paired #53 run manifest and the #52 reports for every member, written as the bindings list
  of #58 (nothing in the repository writes this list yet);
- `--members prescribed` for original ensembles. `declared` members repeat one identity and are
  one realization;
- one top-level record that indexes the ensembles, the summary, the verdict and their hashes;
- a synthetic deterministic and a synthetic stochastic case through the whole path. Their
  rules must be recognizable as synthetic and stay out of the registry of real rules.
