# Original R2 adaptive timestep ensemble (#630)

The [preregistration](turbulence-timestep-630-original-r2-registration.md)
and [input lock](turbulence-timestep-630-original-r2-inputs.json) preceded
the first run. The [initial refusal](turbulence-timestep-630-original-r2.md)
is preserved. The [R2 qualification](https://github.com/Grodahn/flexpart-gpu/pull/849)
made the canonical #57 prescribed route available without changing the
registered cases, Fortran fixtures, weather or v1 identity mapping.

## Observation and controls

For each registered identity, the canonical #57 run supplied the unobserved
seeded reference and its #53 receipt. The observer relinks the qualified
seed-instrument objects with logging-only additions to `advance_mod`,
`initialise_mod`, `turbulence_mod` and `timemanager_mod` at the pinned
FLEXPART revision. Native restart files are written every 300 s with the
same diagnostic COMMAND in the observed and unobserved state controls,
following #151. Their concentrations are checked against the canonical
unobserved run with the registered COMMAND.

The observer records the initial release state and the position, AGL
height and native species mass at every outer boundary. Fortran restart
words are decoded and checked against the snapshots. Local clock, used
step, carried proposal, limiting operands, realized Hanna branch and
Gaussians' cursor progression follow the previous #630 observer. The Q
rows preserve each actual Langevin substep with its before/after height and
the local h, u*, 1/L and w*. The G rows capture `ngrid, ix, jy` from the
original horizontal interpolation setup before local turbulence. They use
the original zero-based, clamped lower indices and the original global
right-neighbor wrap in `interpol_mod.f90:128–166`. The PBL steps join to
the first S and T events. The D record gives grid dimensions, origin and
spacing. The derived CSVs hold the step limits, particles and cell keys
outside Git.

The reducer uses the existing #55 extraction code. Particle metrics use
the native species mass and the AGL output layer tops. Concentration
metrics integrate each cell using native output grid geometry. The spread
is computed across the ten realizations at each time. The fraction above
mixing height at instantaneous output positions remains unavailable under
#55 because the observer records mixing height at the local integration
samples.

## Results

All 30 identities completed. The reducer verified 325,000 particle
snapshots, 300,000 grid-cell rows and 90,000,000 particle-seconds. Each
case produced ten distinct final particle fingerprints. Every active
particle retained its exact native mass. There was no above-PBL remainder
in these runs.

| R2 case | Realized Hanna regime | Local steps | Local step min / median / P95 / max (s) | Median substeps per particle per 300 s | Final particle mean height across identities, mean ± sample SD (m AGL) |
| --- | --- | ---: | --- | ---: | ---: |
| Stable | Stable | 4,414,165 | 1 / 6 / 17 / 147 | 176 | 134.71 ± 4.37 |
| Neutral | Neutral | 1,325,249 | 1 / 9 / 37 / 86 | 64 | 366.52 ± 12.49 |
| Unstable | Unstable | 1,984,700 | 1 / 13 / 42 / 73 | 44 | 928.02 ± 21.27 |

Time scale selected most local steps. The synchronization remainder
limited 70,679 stable, 54,226 neutral and 114,016 unstable steps. The
gradient limited 454 stable and 36,085 unstable steps, and the
height/velocity limit selected 181 unstable steps. The reducer checked
30,896,456 individual Langevin substeps.

The [machine-readable results](turbulence-timestep-630-original-r2-summary.json)
include seed-level particle and concentration metrics by time, spread
across seeds, local/substep distributions, resolved profile ranges,
limiting conditions and analytical padded work. Case, options, weather,
build and member receipts bind the observations to the registered inputs.

All concentration grids and restart files matched their unobserved
controls byte for byte. The first runs had different wall-clock and host
values in the auxiliary `totals.nc` history attribute. The logical NetCDF
audit matched every other decoded attribute, dimension and value. The
same identities and all registered controls were then replayed as
independent single-thread processes inside one container per identity,
so the original output writer used a common hostname and launch minute.
No output bytes were rewritten. All 36 [full-file comparisons](turbulence-timestep-630-original-r2-native-bytes.json)
matched every native output byte. The replay matched the original
observer traces, and identity 3 reproduced the trace and the native files
for each case. With cell logging disabled, the trace matched after
stripping G rows. Both stages and their receipts are retained under
`FLEXPART_DATA_ROOT/Target/issue-630-original-r2`.

## Reproduce

Use the [verified canonical indexes](https://github.com/Grodahn/flexpart-gpu/blob/0579d32855cc2af367d5f126839a7c867926d009/fixtures/corpus/proofs/pbl-r2-seed-848-v1/ensembles.json)
or regenerate them from the infrastructure checkout. Pass that checkout to
the observer when the infrastructure change is outside the research branch.
The shared read-only build, options and weather must match the registration.
Set temporary storage to a directory on D: before running.

```bash
logs=/d/Dev/FLEXPART-GPU/Target/m3-qualification/logs
data=/d/Dev/FLEXPART-GPU/Target/issue-630-original-r2
heavy=/d/Dev/FLEXPART-GPU/Target/m3-qualification/heavy.sh
bash "$heavy" 630-r2-observe "$logs/630-r2-observe-replay.log" \
  python -B scripts/turbulence/observe_original_r2_630.py \
  --ensemble-project "$qualified_checkout" --ensemble-name "$ensemble_name" \
  --output "$data/observations-replay"
bash "$heavy" 630-r2-reduce "$logs/630-r2-reduce-replay.log" \
  python -B scripts/turbulence/summarize_original_r2_630.py \
  "$data/observations-replay" "$data/summary-replay"
```

The same native file comparisons can be repeated in a common container
using `verify_original_r2_full_bytes.py`. This preserves the complete
native files, uses the same identities and seeds and holds the original
writer's hostname and launch minute in common. Both sets of controls
remain attributable.

## Handoff to the comparison

The retained indexes use the original-only [#57 version 1 contract](../oracle-ensembles.md).
The [#853 evidence-binding route](../oracle-ensembles.md) uses version 2 when
candidate evidence is requested. The historical indexes are verified under
version 1, with their original execution and input hashes. The linked indexes
and raw receipts are the inputs to that verification.

The [#850 scorer](timestep-comparison-score-630.md#export-and-admission) requires
registered arm exports and execution-bound admission before scoring a
comparison. This report contains only the original-arm observations. At
the particle output boundaries, exact per-particle mixing heights are
unavailable. [#630](https://github.com/Grodahn/flexpart-gpu/issues/630) tracks
the missing capture. Its resolution needs mixing heights sampled at the
same output times and locations in particle order, with the original input
identity and an observer passivity check. The scorer also requires its
boundary and equivalent-mixing-height proofs for the above-BLH rule.
