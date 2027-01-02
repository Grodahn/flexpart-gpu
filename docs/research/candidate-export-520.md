# Export of the inputs that the candidate used (#520, #151)

**Since then:** the canonical route is the default of the three cases, a run can hold several realizations, and its receipt has version 2, which names build and
integration. [canonical-corpus-route.md](../canonical-corpus-route.md) owns this. This page describes the export and its first runs, whose receipts have version 1.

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
| Release state | [#650](https://github.com/Grodahn/flexpart-gpu/issues/650), implemented after this slice | no |

So this slice adds an explicit route for one case and one realization. The default route and all its outputs keep their bytes.

The [registration](../../fixtures/corpus/candidate-export-520-v1/registration.json) was committed before the code. It names
quantities, heights, times, the wind sample that is read, the controls and what makes the export fail.

## How to run

```text
corpus-run --case PBL-STABLE-004-R2 --seed-index 0 --observe-resolved-inputs --out-dir <folder>
python scripts/corpus/candidate_export.py <folder>/PBL-STABLE-004-R2 --without-observer <folder of the same runs without the switch>
```

`corpus-run` needs `cargo build --release --locked --features eccodes --bin corpus-run` with [ecCodes](../windows-eccodes.md) and an adapter: `WGPU_BACKEND=vulkan
FLEXPART_GPU_SOFTWARE=0` for a card, `WGPU_BACKEND=dx12 FLEXPART_GPU_SOFTWARE=1` for WARP. All inputs are in the repository.

The case folder holds `seed_000.json` (the usual form, with the route `canonical-forward-timestep`), one document of
[resolved-inputs-v1](../../schemas/resolved-inputs-v1.schema.json) for each step, and `run.json`. The receipt is written last. It has what the
schema has no place for: route, dataset, memory plan, observed steps, hash of every file, digests of the final particles and of the ledger, the
counters of the random stream, and the entries of the physics profile that this route does not use. Without `--observe-resolved-inputs` the run
is the same, without documents.

A run needs a checkout without changed tracked files, whose revision it records together with the hash of the executable. It is refused if the program was
[built from other sources](../canonical-corpus-route.md#build). The stored runs are older: their program compared seven of its source files only.

**More heights.** The higher one of the two highest particles needs a sample of its own, and its height is known after the run only. [A second run](trajectory-heights-151.md) gets such heights with
`--height-request` and names them in its receipt apart from the registered ones. The tool below refuses such a folder. Since then the receipt also has a digest of
all positions of each step. The stored runs are older and have none.

The Python tool refuses a folder that is not one complete run bound to the registration. Then it gives each step to
[`field_evidence.py`](../input-field-evidence.md) with all registered rules. It has no rule of its own.

## What is read

[`ForwardInputObserver`](../../src/simulation/timeloop/forward/input_observer.rs) works after the ledger has accepted the step.

| Quantity | Source |
| --- | --- |
| u\*, 1/L, w\*, mixing height | The two derived PBL grids of the bracket, which the sampler of the turbulence binds. Smallest and largest value of all cells |
| U, V, W, density, gradient on the stored heights | The prepared fields of the bracket, which transport and turbulence bind. The same reduction |
| The same five at the registered heights | A **fourth** wind pass and a second density pass with the production samplers, on the same buffers and at the same time as the step |
| Positions | The query lanes of every step, and the final particles |

**Which wind sample.** Since #757 a step samples the wind three times: once for the frame of the turbulence and once for each stage of the
transport. None of them can serve. They have only the heights of the particles, the gate of the turbulence replaces U and V of the first one (since #643 also W of a particle above the mixing height), and the other two
belong to a file that M1 binds. The fourth pass uses the owner, shader and inputs of the first one.

**One path for all heights.** The release height is one lane of the same pass, as [the rule for the density pair](../input-field-evidence.md#density-pair-at-the-release-height-760) needs it.

**One bracket.** The observation reads the weather once. A case that needs a second bracket is refused.

## Why these are device values

The gate cannot tell a measured value from a copy of the original. The evidence is here:

| Claim | Proof |
| --- | --- |
| No value comes from the case or from the original | The observer has two inputs: the resources of the step and heights. The program takes only the heights from the registration |
| The pass reads what the step read | The pass also covers every particle lane, copied on the device. There the density pair must have the words that the turbulence bound, and W the words of the start wind. This is checked **in every step of every export**, and a difference ends the run. [Since #643](#after-643) W is not compared for a particle that starts the step above the mixing height |
| The same for U and V | The words of the first transport stage in every particle lane, with wind that changes in space, height and time. A library test, because the run has no access to them |
| The ranges are those of the used fields | One changed cell far from all particles changes the range of its field and no other. The values that the turbulence bound lie inside the ranges |
| A changed source changes the export | The complete second analysis, another time, exchanged U and V. The three datasets give three different exports |
| A missing or foreign readback fails | Wind pass not dispatched, density pass not dispatched, time of another step, weather of another bracket |

The tests are `test_input_observer_*` in [standard_native_tests.rs](../../src/gpu/meteorology/standard_native_tests.rs) and
[corpus_candidate_export_520.rs](../../tests/corpus_candidate_export_520.rs).

**Limit:** U and V have no such check in the real run. There, W and the density pair are the witnesses for time, lanes and buffers. W comes from the same pass and the same
bindings as U and V, but it is zero everywhere in these cases, so there it only shows that the pass ran.

## Result

One realization (seed index 0) of each case, with and without observation, on a GeForce MX150 (Vulkan, driver 582.42) and on WARP (DX12), with one release
executable of revision `f8ca7728`. [Stored](../../fixtures/corpus/candidate-export-520-v1/evidence.zip) are all files of the observed runs and the receipts of the runs without observation;
`python scripts/corpus/test_candidate_export.py` gives the two reports ([MX150](../../fixtures/corpus/candidate-export-520-v1/report-mx150.json),
[WARP](../../fixtures/corpus/candidate-export-520-v1/report-warp.json)) again from them.

State of each field with all registered rules, the same on both adapters and in all 12 steps:

| Field | Stable | Neutral | Unstable |
| --- | --- | --- | --- |
| `meteorology.oracle_transformation` | equivalent | equivalent | equivalent |
| `meteorology.candidate_transformation` | equivalent by rounding | equivalent by rounding | equivalent by rounding |
| `domain_grid` | equivalent | equivalent | equivalent |
| `vertical_coordinate` | **not demonstrated** | equivalent by rounding | equivalent by rounding |
| `representation_differences` | **not demonstrated** | **not demonstrated** | **not demonstrated** |

**No case is `INPUT_EQUIVALENT`.** "By rounding" means that the values differ from the original in the last digits, inside the bounds that were registered before.
No registered rule refused a value.

- **Stable, vertical:** particles of the candidate rise to 483.90 m, those of the original to 468.12 m. The original has no sample at 483.90 m and midway between it and the next lower knot. This is a missing
  observation, not a difference. It needed a new registered run of the original ([v3](r2-vertical-sampling-151.md)) and [samples of the candidate](trajectory-heights-151.md) at the same heights. The mixing height is 484.12 m, so other realizations of the stable
  and of the unstable case can also pass the highest height of the original, which lies below the mixing height in all three cases. Only realization 0 was judged.
- **Representation:** the cases name open limitations. `INITIAL_TURBULENT_STATE` is real in these exports: their candidate started at rest. Since [#650](release-initialization-650-handoff.md) a new export starts with turbulent velocities. `DENSITY_GRADIENT_DRIFT` and
  `CONVECTIVE_VELOCITY_SCALE` describe the default route of `corpus-run`. The canonical route has both since #625 and #667, but the case files
  say it for the case. A change there needs new hashes of the cases and belongs to the package that makes the canonical route the default.

| Value at all cells | Original | MX150 | WARP |
| --- | --- | --- | --- |
| u\* stable, neutral, unstable \[m/s\] | 0.25327408, 0.40563303, 0.31767586 | equal words | equal, 0.40563306, equal |
| w\* unstable \[m/s\] | 2.1639946 | 2.1639938 | 2.1639938 |
| Mixing height \[m\] | 484.11661, 1476.44214, 2054.84985 | 484.11694, 1476.43921, 2054.84839 | 484.11688, 1476.43921, 2054.84814 |

**Repeated.** The first runs came from revision `6de62de5`. A run without observation left an empty folder there, which a test found. After the correction all runs were
repeated: the 72 documents and the final particles have equal values on each adapter.

**Passive.** In all six pairs the seed files have equal bytes. Final particles, ledger, random counters and the plan without the rows of the observer are equal.

**Memory.** The observer has 36,672 to 70,944 bytes on the device (68 for each lane and 20), equal to its rows in the plan. The planned peak rises by 0.21 to 0.26 MB, with the readback.

## What this does not show

- U, V and W are the same constants in the three cases, at all heights and times. The export cannot show a wrong case, height, time or cell of the wind. The library tests do that with
  synthetic weather.
- The ledger is the same in all cases, because each releases 1 kg and loses nothing.
- These documents are evidence for the export, not for a score. The gate accepts receipts of version 2 only, [bound to the scored run](../canonical-corpus-route.md#what-is-bound).
- `physics_profile_sha256` is version 1, which the cases name. The receipt lists what the canonical route does instead. #682 has to close this.
- Local steps (#630), release state (#650), statistics and transport are not covered. This is no parity claim.

## After #642

[#642](https://github.com/Grodahn/flexpart-gpu/issues/642) (PR #835) reached `main` after the stored runs and was then merged here. It changes the turbulence of particles
above the mixing height. All twelve runs were repeated from revision `65016df9` on the same two adapters. The final particles, the ledger, the random counters and the 72 documents
have the stored values, and the gate gives the same states. So the stored evidence stays. The new runs differ from it only in the revision and the executable,
and in the file hashes that contain them. They were not stored.

This is expected: no particle was above the mixing height at the start of a step, and W is zero. The runs therefore say nothing about the rule of #642. The gate of #642 marks a
particle above the layer with a negative mixing height. The observer removes this sign, which `test_input_observer_reports_the_mixing_height_above_the_layer` checks.

## After #643

Since [#643](above-layer-transport-643.md) the turbulence above the mixing height needs the wind lanes of the step. The gate then replaces W there too, so the step has no copy of it.
**The vertical wind at a particle that starts a step above the mixing height is not compared with what the step used.** The density pair still is, in every lane, and it comes from
another pass over the same time and lanes. If all particles of a step are above the mixing height, nothing in this step compares the wind pass.

The exported record claims no comparison, and it does not say which lanes were compared: its schema has no field for it. A reader can only exclude the case. If the largest particle
height of a run is not above the smallest mixing height, W was compared in every lane. The samples at the registered heights were never compared one by one.
In the stored runs no particle was above the mixing height at the start of a step, so nothing changes for them.

## Removal

The observer exists for the input evidence of #151. If no qualified case uses the export when #520 closes, remove observer, plan rows, switch and tool together.
`--canonical-weather` is now only the place of the registered dataset, for tests with another one.
