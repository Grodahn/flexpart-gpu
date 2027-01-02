# FLEXPART 11.2 oracle ensembles (#57)

[`scripts/corpus/oracle_ensemble.py`](../scripts/corpus/oracle_ensemble.py) runs every original
realization that a case manifest requests and writes one index of the runs. It proves which
originals ran, with which identity and build. It holds no statistic, no tolerance and no
verdict on independence or parity.

## Commands

The run needs Docker, the [qualified environment](reference-environment.md) and
`FLEXPART_DATA_ROOT`. It uses no GPU.

```bash
# Seed and repetitions of the case manifest
python scripts/corpus/oracle_ensemble.py run --case WIND-UNI-002-FP112
# Each of the ten identities that the seed contract prescribes, once
python scripts/corpus/oracle_ensemble.py run --case WIND-UNI-002-FP112 --members prescribed
# The pristine repetitions that the seed contract requires
python scripts/corpus/oracle_ensemble.py run --case ADV-ANA-001-FP112 --members pristine-repeats
# Check a complete ensemble again, without Docker
python scripts/corpus/oracle_ensemble.py verify INDEX
# Compare the native output of the members, and pass each member alone through #54 and #55
python scripts/corpus/oracle_ensemble.py characterize INDEX
```

`run` and `verify` exit 0 only for a complete ensemble.

## Source of the members

| Selection | Identities and repetitions |
| --- | --- |
| `declared` | `stochastic.oracle_seed` of the #51 case manifest |
| `prescribed` | `prescribed_identities` of the [#323 contract](../reference/oracle-stochastic-identity-11.2-v1.json) that the manifest names |
| `pristine-repeats` | `pristine_repeatability` of the same contract, for its cases only |

A deterministic case declares no oracle seed; `declared` is then one pristine run. The oracle
kind always comes from the manifest. An identity is passed only as
`run-corpus.sh oracle CASE --seedable-mode identity N`. The OpenMP settings stay fixed.

The runner accepts registered FLEXPART 11.2 successor cases with instrument version 1. The
ETEX case has [its own runner](../scripts/etex/original_reference.py).

## Members for scored pairs

#52 accepts a scored pair only if the original had the [input evidence](input-field-evidence.md) of the candidate
member among its inputs. For the revised PBL cases, run the candidate ensemble with evidence first, and name it:

```bash
# Ten candidate members and ten identities; repeat --candidate for each ensemble that is compared with this one
python scripts/corpus/oracle_ensemble.py run --case PBL-STABLE-004-R2 --members prescribed --candidate NAME
# The #53 manifest, the key selection and the #52 report of every pair, and the list for #58
python scripts/corpus/paired_inputs.py --candidate CANDIDATE_INDEX --original INDEX --output FOLDER
python scripts/evaluate/ensemble_statistics.py --candidate-index CANDIDATE_INDEX --oracle-index INDEX \
  --input-equivalence FOLDER/bindings.json --output SUMMARY
```

- The member at a position gets the record of the candidate member at the same position. This pairs no random numbers.
  FLEXPART does not read these files.
- The index has [version 2](../schemas/oracle-ensemble-index-v2.schema.json). It names the candidate ensembles and the
  hash of each record. Without `--candidate` the index stays version 1.
- `--leading N` runs the first N identities only, for a candidate ensemble with as few members. #58 does not score it.
- [`ensemble_evidence.py`](../scripts/corpus/ensemble_evidence.py) owns the names of these files in the manifests of both
  programs. They do not count as shared inputs of the members.
- `paired_inputs.py` copies the files that the original read from the repository or a cache into `FOLDER/consumed`. Run it in
  the checkout that ran the original. The index and the documents need the candidate ensemble at its place. The list holds absolute
  paths to this checkout and to the runs, so write the pairs of a result in a checkout that stays.
- #58 compares one candidate ensemble and refuses a list with reports of another one. Call `paired_inputs.py` once for each
  candidate. One list over several candidates is for the time step arms of [#630](research/timestep-comparison-score-630.md), which share one original.
- Exit codes of `paired_inputs.py`: 1 if the ensembles are refused, otherwise that of `input_equivalence.py` for the worst pair (0, 2, 3 or 4).
- Ensembles from before this option cannot be bound later. Their runs do not have the evidence among their inputs.

**Shown on real runs** (2027-01-02, offline gates on Docker runs of the instrument): identities 1 and 2 of each revised PBL case
with the two candidate members of [#520](canonical-corpus-route.md), on WARP and on the MX150. In all 12 pairs every document is
bound, and 20 of 21 fields are equivalent. The open one is `representation_differences`, only because the
[#744 record](input-field-evidence.md#initial-turbulent-velocities-744) is missing. The concentration files of the 12
runs are those of the [#848 qualification](research/pbl-r2-oracle-seed-admission-848.md), byte for byte. Two members are no
complete ensemble, so nothing was scored. A member takes about 9 s.

With the records of [#744](research/release-records-744.md) all 21 fields are equivalent in 12 new pairs on the same two adapters.

## Artifacts

All paths are below `$FLEXPART_DATA_ROOT/Target/corpus`.

| Path | Content |
| --- | --- |
| `oracle-releases/11.2[-seedable]-ENVIRONMENT/run.*/` | One directory per member, written by the existing runner: consumed options, native output, #53 run manifest |
| `oracle-ensembles/KIND/CASE/NAME/request.json` | The request, written before the first run |
| `oracle-ensembles/KIND/CASE/NAME/logs/MEMBER.log` | Output of the runner |
| `oracle-ensembles/KIND/CASE/NAME/ensemble-index.json` | [Index version 1](../schemas/oracle-ensemble-index-v1.schema.json), or 2 [with input evidence](#members-for-scored-pairs) |
| `oracle-ensembles/KIND/CASE/NAME/characterization.json` | Result of `characterize` |

`KIND` is `pristine-oracle` or `seedable-validation-oracle`, so the two never share a
directory. A directory is always new; an existing `--name` is refused.

The index holds the request, the state of each member (`COMPLETED`, `FAILED`, `MISSING`) and,
for a completed member, the run directory, the hash of its #53 run manifest, its `run_id` and
its `execution_id`. The run manifest stays the only owner of the full provenance. The
repetition number exists only in the index, because the #53 manifest records the identity.

## Complete or incomplete

An index is `COMPLETE` only if every requested member completed and all members agree in
oracle kind, revision, executable, builds, profile, image, reference and consumed inputs. Only
the applied seed state may differ. No execution and no run directory may occur twice. A failed
member is neither repeated nor replaced.

## Interface for consumers

```python
from corpus.oracle_ensemble import load_complete_ensemble

index, members = load_complete_ensemble(index_path)
```

The call checks the request against the current manifest, and rehashes the logs, run manifests,
outputs, consumed inputs and build receipts. It raises `EnsembleError` for any gap or change.
Each member has `member_id`, `requested_identity`, `repetition`, `execution_id`, `run_id`,
`run_manifest`, `raw`, `search_root` and the verified `run`.

- **#54 / #55:** one member is enough. Pass `raw`, `run_manifest` and `search_root` as for a
  single original run; `evaluate_member` shows the call.
- **#56:** [candidate ensembles](candidate-ensembles.md) use the same index and completeness rules
  ([`ensemble_contract.py`](../scripts/corpus/ensemble_contract.py)) with their own identities.
- **#58** ([ensemble statistics](ensemble-statistics.md)): compute observables from `raw` of each member and name the member by `execution_id`.
  Group by `requested_identity`. Repetitions of one identity are the same realization
  and do not increase the sample size. Independence of different identities is not shown here.
- **#59:** an incomplete ensemble is not a result. The [verdict engine](scientific-verdicts.md) applies registered rules.
- **#60:** run or load the original ensemble here. `paired_inputs.py` writes the documents of the pairs; the
  choice of the runs belongs to that issue. Candidate and original seeds are separate number spaces.

## Evidence

The [retained executions](../fixtures/corpus/proofs/oracle-ensemble-57-v1/README.md) contain a
repeated identity, ten distinct identities, five pristine repeats and one real failure.

## Limits

- The case manifest holds one identity. More than the ten prescribed identities need a new
  version of the #51 or #323 contract. The qualified domain is 1 to 80.
- Members run one after another.
- After a change of the case manifest, the seed contract or the reference, an older index is no
  longer accepted for that case.
- The native output is not in the repository.

The ensemble execution depends on `scripts/run-corpus.sh`,
`scripts/write_oracle_run_manifest.py`, `scripts/oracle_seedable_release.py`,
`scripts/audit_oracle_stochastic_11_2.py`, `scripts/check_corpus_reference_11_2.py`,
`scripts/provenance/run_provenance.py` and the version 1 seed contract, patch and admissions.
None of them is a legacy component.
