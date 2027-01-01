# Candidate ensembles (#56)

[`scripts/corpus/candidate_ensemble.py`](../scripts/corpus/candidate_ensemble.py) runs every
candidate realization that a case manifest declares and writes one index of the runs. It proves
which candidates ran, with which Philox identity, build and adapter. It holds no statistic, no
tolerance and no verdict on independence or parity.

The revised PBL cases run on the canonical production step, with one more part in the request: route, build and input
evidence. [canonical-corpus-route.md](canonical-corpus-route.md) owns it. Everything else on this page holds for them too.

## Commands

The checkout must be clean and at the revision to run. Weather data are in the repository. The revised PBL cases need
[ecCodes](windows-eccodes.md) for the build.

```bash
# Every realization of the case manifest, on a physical GPU
python scripts/corpus/candidate_ensemble.py run --case WIND-UNI-002-FP112 --adapter hardware
# The same on a software adapter
python scripts/corpus/candidate_ensemble.py run --case WIND-UNI-002-FP112 --adapter software --backend vulkan
# Only the first two realizations, for a quick check
python scripts/corpus/candidate_ensemble.py run --case WIND-UNI-002-FP112 --adapter software --leading 2
# Check a complete ensemble again
python scripts/corpus/candidate_ensemble.py verify INDEX
# Compare the members, and pass each member alone through #54 and #55
python scripts/corpus/candidate_ensemble.py characterize INDEX
# Compare two executions of the same request member by member
python scripts/corpus/candidate_ensemble.py compare INDEX REPEATED_INDEX
```

`run` and `verify` exit 0 only for a complete ensemble, `characterize` and `compare` only
without a deviation.

## Source of the members

The only source is `stochastic.candidate_philox` of the #51 case manifest. `corpus-run` derives
each Philox key and counter as before; the ensemble checks them with the derivation that the
evaluator already has. A case without random numbers has one member without identity.

Each member is one `corpus-run --seed-index I` process. The option selects a declared
realization and refuses an index outside the declared count. All members run one private copy of
the executable that `run` built from the clean checkout.

Supported are the revised PBL cases and the registered FLEXPART 11.2 cases (`*-FP112`) that `corpus-run` executes, without
ETEX. For candidate runs, `corpus-run` accepts a stochastic successor only if its physics and
Philox declaration equal those of its predecessor. The pairing with an original is not
decided here ([open findings](open-findings.json), #60). REPEAT-009 is bound to a retired
release; repeatability is shown with two executions of one request.

`--adapter` has no default. `software` or `hardware`, and optionally the backend, are the
declared policy. The adapter variables of the caller do not reach a member, and a member on an
adapter outside the policy fails.

## Artifacts

All paths are below `target/corpus/candidate-ensembles/CASE/NAME`, or below
`$FLEXPART_DATA_ROOT/Target/corpus/candidate-ensembles/CASE/NAME`.

| Path | Content |
| --- | --- |
| `request.json` | The request, written before the first run |
| `bin/corpus-run` | The executable of all members |
| `logs/MEMBER.log` | Output of the process |
| `members/MEMBER/CASE/seed_XXX.json` | Raw output |
| `members/MEMBER/run_manifest.json` | #53 run manifest |
| `members/MEMBER/CASE/run.json` | Receipt of the canonical route, revised PBL cases only |
| `evidence/MEMBER/` | Input evidence, if `--evidence` names it |
| `ensemble-index.json` | [Index version 1](../schemas/candidate-ensemble-index-v1.schema.json), or [version 2](../schemas/candidate-ensemble-index-v2.schema.json) for the revised PBL cases |
| `characterization.json`, `repetition-of.NAME.json` | Results of `characterize` and `compare` |

An ensemble directory is always new; an existing `--name` is refused.

The run manifest is the only owner of the full provenance; the index refers to it by hash,
`run_id` and `execution_id`. Its attribution is `PARTIAL` with exactly the gaps of an original
that was not run. The `execution_id` contains the output hash, but not the ensemble name: an
exact repetition has the same one.

## Complete or incomplete

An index is `COMPLETE` only if every requested member completed and all members agree in build,
adapter, adapter policy, consumed inputs, route, execution path and particle addressing. No execution
and no directory may occur twice. A failed member is neither repeated nor replaced, and a member
fails if the checkout or the executable changed during the run.

An ensemble of `--leading N` is complete with N members, but its index says `leading-subset` and
names the declared number. `load_complete_ensemble` refuses it without `allow_leading_subset`. An
ensemble that lost a member stays `declared` and `INCOMPLETE`.

The rules on index, completeness and directories are shared with the
[oracle ensembles](oracle-ensembles.md) in
[`ensemble_contract.py`](../scripts/corpus/ensemble_contract.py). Members, receipts and
identities are not shared: Philox keys and original seeds are separate number spaces, and equal
numbers or positions are no pair.

## What the runs qualify

The index names the execution path that the runner reports.

| `execution_path` | What runs | `qualification` |
| --- | --- | --- |
| `legacy-diagnostic-timestep` | `run_legacy_diagnostic_timestep` of the forward driver on WGSL: advection, PBL, Hanna/Langevin turbulence and, where the case asks for it, dry and wet deposition, with synthetic wind that is constant in time | `DIAGNOSTIC_NOT_PRODUCTION_FULL_PHYSICS` |
| `isolated-advection-kernel` | The advection kernel alone (ADV-ANA-001) | `ISOLATED_KERNEL_NOT_PRODUCTION_FULL_PHYSICS` |
| `canonical-forward-timestep` | The production step `run_timestep` with native weather, revised PBL cases only | `CANONICAL_PRODUCTION_ROUTE_INPUTS_NOT_JUDGED` |

The first two are not the production step. A revised PBL case is refused on them, and another case on the third one, until
it has registered weather (#682). #113 to #115 own deposition and decay, which the production step does not have yet. The
last word names the route only: it says nothing about equal inputs or agreement with the original.

`evidence` separates `SOFTWARE_WGSL_NOT_HARDWARE_EVIDENCE` from `HARDWARE_WGSL`.

## Interface for consumers

```python
from corpus.candidate_ensemble import load_complete_ensemble

index, members = load_complete_ensemble(index_path)
```

The call checks the request against the current manifest, and rehashes the executable, logs, run
manifests, outputs and consumed inputs. It raises `EnsembleError` for any gap or change. Each
member has `member_id`, `seed_index`, `philox_key`, `philox_counter`, `execution_id`, `run_id`,
`run_manifest`, `raw`, `search_root` and the verified `receipt`.

- **#54 / #55:** one member is enough; `evaluate_member` shows the call.
- **#58** ([ensemble statistics](ensemble-statistics.md)): compute observables from `raw` and name the member by `execution_id`. A second
  execution of one request holds the same realizations and does not increase the sample size.
  Different output does not show independence. Do not mix adapters or execution paths.
- **#59:** an incomplete ensemble is not a result. The [verdict engine](scientific-verdicts.md) applies registered rules; check
  `qualification` and `evidence` before any statement on the production model.
- **#60:** load the original ensemble with `corpus.oracle_ensemble` and this one here. The
  pairing, the #52 input verdict and the paired #53 manifest belong to that issue. The run
  manifest already names the #52 candidate inputs by repository path.
- **Another case on the canonical route:** add its weather to the [registration](../fixtures/corpus/canonical-route-520-v1/registration.json).
  Older ensembles of that case keep their label and are then refused, because their request has no route.

## Evidence

The [retained executions](../fixtures/corpus/proofs/candidate-ensemble-56-v1/README.md) contain
ten distinct identities, their exact repetition, a leading subset, a deterministic case and one
real refusal. All ran on a software adapter.

**Hardware: not run.** #56 does not require it, but no statement on a physical GPU is possible
before it. On a machine with a GPU, from a clean checkout:

```bash
python scripts/corpus/candidate_ensemble.py run --case WIND-UNI-002-FP112 --adapter hardware --name hardware-1
python scripts/corpus/candidate_ensemble.py run --case WIND-UNI-002-FP112 --adapter hardware --name hardware-2
python scripts/corpus/candidate_ensemble.py characterize target/corpus/candidate-ensembles/WIND-UNI-002-FP112/hardware-1/ensemble-index.json
python scripts/corpus/candidate_ensemble.py compare target/corpus/candidate-ensembles/WIND-UNI-002-FP112/hardware-1/ensemble-index.json target/corpus/candidate-ensembles/WIND-UNI-002-FP112/hardware-2/ensemble-index.json
```

With `FLEXPART_DATA_ROOT`, the indexes are below its `Target/corpus` instead.

## Limits

- The stochastic cases declare ten realizations. More need a new version of the #51 contract.
- The runs show repeatability on one adapter only. Equal output on two adapters is not claimed.
- Members run one after another. One ensemble needs one process per member, and a process of the canonical route reads the
  weather again. `corpus-run --seeds N` reads it once, but writes no attributable ensemble.
- The execution identity holds the executable hash, so another toolchain gives other identities.
- After a change of the case manifest or a consumed input, an older index is no longer accepted.
