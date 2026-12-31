# Export of the inputs that the candidate used (#520, #151)

## Decision before coding

**The present `corpus-run` cannot run the R2 cases on the canonical regional route.** All driver cases call
`run_legacy_diagnostic_timestep` with one synthetic wind column, copied surface values and a density quotient of zero.
Missing are:

| Part | State | Here |
| --- | --- | --- |
| Regional weather in the command: dataset, weather stream, canonical driver settings, time loop | All library parts exist. `standard-run` composes them | yes, as a second route that the caller selects |
| Build with ecCodes | Feature `eccodes` | yes. Without it the route is refused |
| Observation at fixed heights on this route | The observer of #821 reads particle lanes only | yes |
| Physics profile that describes the canonical route | The cases bind version 1. Version 2 is [#682](https://github.com/Grodahn/flexpart-gpu/issues/682) and has not started | no |
| Canonical route as default, and its consumers | `run-corpus.sh`, `candidate_ensemble.py`, `agent_validation.py`, the evaluator and integration tests start a build without ecCodes and know only the old route names | no. This is a package of its own |
| Release state | [#650](https://github.com/Grodahn/flexpart-gpu/issues/650) | no |

So this slice adds an explicit route for one case and one realization. The default route and all its outputs keep their bytes.

The [registration](../../fixtures/corpus/candidate-export-520-v1/registration.json) was committed before the code. It names
quantities, heights, times, the wind sample that is read, the controls and what makes the export fail.
