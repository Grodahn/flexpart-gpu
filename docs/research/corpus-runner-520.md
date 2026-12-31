# Canonical corpus observation for the three revised PBL cases (#520)

This slice adds an opt-in observer of the canonical forward turbulence step and
an explicit corpus admission failure for unresolved production evidence. The
three R2 case files, the default diagnostic runner, and the original evidence
keep their existing identities.

## Runner inventory

| Entry or consumer | Current dependency |
| --- | --- |
| [corpus-run](../../src/bin/corpus-run.rs), via `--all`, `--case` or `--seed-index` | `run_driver_case` calls `run_legacy_diagnostic_timestep` for the three R2 cases, WIND-UNI-002, WIND-SHEAR-003, DRY-007, WET-008, REPEAT-009 and registered successors of driver cases. ADV-ANA-001 and its admitted successor use the isolated advection kernel. |
| Candidate fixtures and adapters | The [active index](../../fixtures/corpus/corpus.json) selects the R2 cases. Their domain and fixed AGL heights drive `build_wind`, and `build_surface` and `forcing_for_case` materialize host surface and particle forcing fields. The diagnostic bracket has two copies of one synthetic wind and surface field, and the turbulent drift uses a zero density quotient. The [v1 physics profile](../../reference/candidate-physics/candidate-forward-timeloop-v1.json) owns its stepping and override choices. |
| [Corpus integration tests](../../tests/integration/corpus.rs) | The neutral smoke and repeatability tests construct a diagnostic driver directly. The three-case executable regression requires the legacy execution label, and the shared-context regression exercises both diagnostic execution routes. The isolated advection and deposition controls use their respective kernels. |
| [run-corpus.sh](../../scripts/run-corpus.sh), [agent_validation.py](../../scripts/agent_validation.py), [candidate_ensemble.py](../../scripts/corpus/candidate_ensemble.py) | Launch the existing candidate executable. The ensemble launcher attributes one process per seed and classifies legacy outputs as diagnostic. The compact paired command uses retained deterministic producers and cannot qualify the stochastic R2 cases. |
| Candidate outputs and evidence consumers | Per-seed files hold execution label, end-state particle records, metrics and deposition budgets. [compare_corpus.py](../../scripts/corpus/compare_corpus.py), the [evaluator](../../scripts/evaluate/evaluate_case.py) and the existing [provenance path](../run-provenance.md) consume or bind these outputs. The files have no actual sampling-height trace or release-time turbulent state. The original fixture generator and reference observations are independent. |

ETEX, Fortran validation, benchmark and non-corpus timestep callers remain
outside this slice. No simulation caller switches execution route here.

## Canonical route and admission

The supported composition to reuse is [standard-run](../../src/bin/standard-run/run.rs):
`PreparedDatasetSource` → `WeatherStream::with_pbl_surface` and
`with_air_density` → resident `CanonicalMeteorologyResources` →
`ForwardTimeLoopDriver::run_timestep`.
P6/P7 already derive PBL grids per analysis and sample them at the start
position and time of the step. The prepared common-height U/V/W data are read
by resident Petterssen transport. Since #625 D (#822) the step also samples
the density and its gradient with the #647 sampler, on the same query
positions and pass time, and it is refused without `with_air_density`.
The observer does not export this pair yet. A later slice reads the two
sampled values, not their quotient.

The [R2 GRIB generator](../../scripts/generate_pbl_grib.py) produces the
original's global synthetic GRIB1 inputs. The native standard-mode particle
PBL sampler rejects periodic grids. [Regional datasets](regional-weather-520.md)
now hold the same source values on the declared domain of each case. The
unchanged loader, stream and driver adopt them, and the device target has
the words of the original's stored heights, which the #760 density bound
requires. The surface fields and the wind differ from the original by
rounding, and #52 accepts equal values only. `corpus-run` does not read the
datasets yet; its old local fixed-height column stays diagnostic.

`corpus-run --case <R2-case> --observe-resolved-inputs` returns exit 2
before opening an adapter or creating output. The refusal names what is
missing: the regional weather in this command, equality rules for surface
fields and wind, the export of the sampled wind and density pair, and the
release state. #630 owns local step ordering,
pass count and substep identities after its registered comparison. A
qualified observation of the current single pass can feed #151 before
#630 finishes. It cannot certify adaptive or multi-pass coverage. If a
run needs above-PBL transport, its domain of validity also depends on
#642/#643. The initial turbulent velocity remains
subject to #650. The wind frame of the horizontal turbulence is implemented (#757).

## Observation and evidence

`run_timestep_observing_pbl` runs the canonical step once and reads
the existing query, sampler and common-height buffers after ledger
acceptance. It records grid, bracket hashes, source times, field and
geometry provenance, AGL wind target, slot and exact split-coordinate
query position, friction velocity, inverse Obukhov length, mixing height,
convective velocity scale, and outer step/time. The ledger-only boundary
returns no sample. Normal runs use the original entry point. The
observer has no shader, writes to no simulation resource and adds no
physics dispatches. A complete run must finalize before its observations
are used. **Removal:** the observer exists for the candidate export of #151. If #151 takes another
route, or no qualified case uses the observer when #520 closes, remove it together with the switch
`--observe-resolved-inputs`. The matched test compares raw particles, ledger, production
operator order and Philox counters on admitted synthetic canonical weather.

The partial readback is a diagnostic. To export the existing
[resolved-inputs-v1 schema](../../schemas/resolved-inputs-v1.schema.json),
bind the full export with #53 and [#673](../input-field-evidence.md).
Outstanding inputs include cell and analysis extrema, actual U/V/W values at
the required common-height queries, independently sampled density and
gradient, release state with the production sigma and frame conversion, and
all particle and local-step height coverage required by the gate.
Readback of transport wind values needs an approved read-only handoff.
The existing scratch owner is covered by the historical M1 source binding.
The record must include candidate executable, revision, adapter, case and
weather identities. A field in the schema is populated only when its
production source and coverage are proved. The #760 operation-count bound
applies to `vertical_coordinate` and to the
[release height](../input-field-evidence.md#density-pair-at-the-release-height-760)
in `meteorology.candidate_transformation`. Both need the exported pair.

| R2 case | Existing independent original coverage max AGL | [Registered sample heights](pbl-input-equivalence-151.md#further-sample-heights) | #52 status |
| --- | ---: | ---: | --- |
| PBL-STABLE-004-R2 | 468.12283 m | 24 | INPUT_EQUIVALENCE_NOT_DEMONSTRATED |
| PBL-NEUTRAL-005-R2 | 1470.78027 m | 48 | INPUT_EQUIVALENCE_NOT_DEMONSTRATED |
| PBL-UNSTABLE-006-R2 | 2054.83813 m | 55 | INPUT_EQUIVALENCE_NOT_DEMONSTRATED |

The [original registration](../../fixtures/corpus/original-resolved-151-v1/registration.json)
also bounds the sampled times, locations and fields. Candidate coverage
is pending. The original has samples at all heights that the gate needs for a
candidate with the stored heights of the original. If a candidate particle
rises above the maximum in the table, register the missing heights by the
[procedure](pbl-input-equivalence-151.md#further-sample-heights).
The original observer must measure those inputs independently. Keep the
registered originals and their receipts immutable. The older unstable w*
measurement predates #667's canonical producer, which gives 2.1639938 m/s on
the [native route](regional-weather-520.md#comparison), 3 steps from the original.

## Qualification

The matched canonical test passed at `c4ec5e39e3e7cbbc6f5e9e52b3faaa3ea1a354a4`,
which includes #625 D, on NVIDIA GeForce MX150, Vulkan driver
582.42, with the shared measurement lock held. Both runs processed three
analyses, eight transport steps and the terminal ledger boundary. Raw
particles, ledger boundaries, operator traces and reported Philox counters
matched. Both final raw particle buffers had SHA-256
`4bef219606be21d8d7bc8b698bbb8acc93ae7394add962c0a53a1a5cbf1b1214`.
Earlier runs of this slice, before the #625 D base, also passed the legacy
one-seed R2 regression, the host admission check and the offline #52/#673,
density, release-distribution and original-observer tests.
The local logs and three diagnostic reports are under `target/520-checks/`.

Run the focused observer test with the shared measurement lock on MX150
Vulkan, and in hosted Lavapipe CI. For the host refusal and evidence intake
checks:

```text
cargo test --locked --lib test_standard_native_pbl_observer_is_neutral -- --nocapture --test-threads=1
cargo test --locked --test integration corpus_run_refuses_unqualified_resolved_input_observation_before_output
python scripts/corpus/original_resolved_inputs.py check
python scripts/corpus/test_field_evidence.py
python scripts/corpus/test_density_pair.py
```

Once native R2 admission, the density export and the release handoff are qualified, run
matched canonical candidate executions on each of the three R2 fixtures,
with and without the observer. The future enabled invocation uses
`--case <R2-case> --seed-index 0 --observe-resolved-inputs --out-dir <new-dir>`.
Retain exact state, ledger and RNG comparisons, resolved inputs, and
the #53-bound #52 reports. The current diagnostic review is available as
`python scripts/corpus/input_equivalence.py --case <R2-case> --field-evidence fixtures/corpus/field-evidence-673-v1/<R2-case>/record.json`.
Final release distribution and local-step qualification remain with
#650/#739 and #630.
