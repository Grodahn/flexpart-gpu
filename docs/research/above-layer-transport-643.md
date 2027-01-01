# Turbulent step above the boundary layer (#643)

A particle that starts a step above the mixing height `h` now gets the turbulence of FLEXPART 11.2 for that place. Before, it had
only its mean displacement (#642). The original and its rows are in [the reference report](above-pbl-references-643.md).

- **Reference.** FLEXPART 11.2, commit `d511c8cf8877a7fd1e57c48308706d0930687a62`, environment `resolute-eccodes-2.34.1`.
- **Registration.** [`registration.json`](../../fixtures/turbulence/above-layer-candidate-643-v1/registration.json), committed in
  `052d203e` before the first candidate value. Bounds and the ten wrong rules are those of the reference fixture.
- **Level of the evidence.** Kernel and both production drivers on synthetic columns against rows of the original. The native run
  below shows the composition only. No ensemble, no parity claim.

## Rule and owners

| Part | 11.2 | Owner here |
| --- | --- | --- |
| Velocities of the three branches | `turbulence_mod.f90:187-227` | [`above_layer_turbulence.wgsl`](../../src/shaders/above_layer_turbulence.wgsl) |
| Column of the tropopause | `interpol_mod.f90:142-147, 1150` | the same file |
| Sum with the mean wind, mirror at the ground, correction | `advance_mod.f90:338-447, 751-768` | [`above_layer_height.wgsl`](../../src/shaders/above_layer_height.wgsl), called by both Petterssen stages |
| Decision, state of the layer | `advance_mod.f90:197-234` | [`pbl_sample_gate.wgsl`](../../src/shaders/pbl_sample_gate.wgsl), [`turbulence_lane_inputs.wgsl`](../../src/shaders/turbulence_lane_inputs.wgsl) |

- **Axes.** `ux` and `vy` are velocities along x and y of the grid. The original adds them to `u` and `v` (389-390, 431-432) and turns only
  the sum of the steps in the layer (273). So the gate does not turn them. The X scale of the latitude applies to the sum (#743).
- **Direction of time.** The noise is made with a positive step length. The displacement has the sign of the run, so noise and drift are
  mirrored backward, as in the original.
- **Ground.** `min(h - 1e-9, -z)`, in the step and again in the correction. The largest binary32 number below `h` stands for `h - 1e-9`, at most
  0.5 mm lower. The first version used `h` itself. Then the registered comparison of complete excursions failed in two of eight lanes: the correction of a
  uniform wind of 8 m/s is not zero but has a rounding error of some 1e-5 m, so the particle stood one binary32 step above `h` and stayed out of the layer. The
  original places it below `h` on purpose. The comparison and its bounds did not change. The model top applies as before.
- **State.** Along and across velocity, `w/sigw` and the sign keep their bits. The next step that starts in the layer goes on with them.
- **Second wind.** The correction samples at the place that the turbulence has reached, as the original does after a step above the layer.
  In the layer it still samples at the place of the mean vertical wind only (#630).

## Random numbers

The fourth process of `logical_population_v1` ([addresses](../logical-particle-identity.md)):
base counter + `3 * 2^64 + s * N + logical index`, one block for each step and member.

| Process | Offsets from the base counter |
| --- | --- |
| Turbulence of the layer | `[0, 2^64)` |
| Release position | `2^64 + index` |
| Release velocity (#650) | `2 * 2^64 + index` |
| Above the layer | `3 * 2^64 + [0, 2^63)` |

- The original takes the next numbers of its table in both regimes. Here a particle that changes the regime reuses no number, because
  the processes have no common counter. The map is injective modulo 2^128 for every base counter.
- The address does not depend on the number of substeps, the slot, the cohort or on other particles.
- The numbers have the limit of `gasdev1` at 3 standard deviations (#739), from the same function as the turbulence of the layer.
- **#630:** the original makes at most one step above the layer in an interval (`advance_mod.f90:226-234`). So several local steps in the layer
  need no second block here. If a later rule needs one, it takes `4 * 2^64` as a process of its own.

## Tropopause

- The column is `int` of the binary32 sum of cell and fraction, limited to the grid. This is the rounding of the original (`real(xlon)`), and it
  answers the open question of [#651](tropopause-height-651.md): a place less than half a unit in the last place west of a grid point reads that point.
- The analysis is the one at or before the step in the direction of time: the earlier one forward, the later one backward. All 40 original rows
  show it. In 8 of them, backward in time, and in 16 forward ones the other analysis is nearer.
- The gate reads status and height only for a particle that starts above `h`. Without a tropopause, with another status than 2 or with a height
  that is not finite, the step is refused and the run ends. The original goes on with an old or undefined value (#737).
- `WeatherStream::with_pbl_surface` and the cohort plan include the tropopause, because any particle can get above `h`.

## Design

- **No further dispatch.** The gate runs in every step with turbulence and already knows the height and `h`. It calculates the velocities and puts them
  into the particle for the transport. The state of the layer waits in the lanes of the start wind, whose values the step does not read again. The vertical
  wind of a lane is replaced only above `h`, so the [input observer](candidate-export-520.md) still compares it in every other lane.
  So the run needs no further memory for each particle. New are two tropopause buffers for each analysis, a uniform of 64 bytes for each step, and
  the variants of the two Petterssen pipelines with one more binding. The gate has 10 storage buffers, the transport sampler already has 11.
- **Deterministic runs** keep pipelines, bindings, dispatches and memory. The height of both stages is now a function in a prepended file,
  [`mean_wind_height.wgsl`](../../src/shaders/mean_wind_height.wgsl), with the same arithmetic.
- **Rejected:** a pass of its own (one more dispatch and lanes for the state), a branch in the turbulence kernels (the original adds both velocities
  before it moves the particle and before it samples the second wind), and one pipeline for all runs (a deterministic run would bind a buffer that it
  does not have).

## Results

@@RESULTS@@

## Deterministic runs

@@DETERMINISTIC@@

## Limits and open work

| Limit | Owner |
| --- | --- |
| A particle that leaves the layer inside an interval gets no step above it in the rest of the interval. The fixed step is the whole interval, so no time is left. Exit time, remaining time and the local step proposal (`idt`) that such a step leaves are missing | [#630](https://github.com/Grodahn/flexpart-gpu/issues/630) |
| The rows of the arms with 75 s and with adaptive steps give their steps above the layer only. Their way through the layer is no evidence here | #630 |
| In the layer a particle moves with the wind before its turbulence, so a complete excursion can differ from the original in an interval that starts in the layer with a vertical wind | #630 |
| A release above `h` is refused. Its initial velocity has a rule of its own (`initialise_mod.f90:826-851`) | #643, next part |
| No tropopause in a column where the original has an old or undefined value | [#737](https://github.com/Grodahn/flexpart-gpu/issues/737) |
| Runs with host winds have no tropopause. There the stored pair still acts above `h` | #117 |
| Backward runs with turbulence are refused in production (#113). The backward rows use the driver with prescribed starts | #113 |
| Mesoscale turbulence, off by default in 11.2 | #763 |

## Repeat

```powershell
cargo test --lib above_layer -- --nocapture --test-threads=1
```

A device is required. `FLEXPART_GPU_VALIDATION=1` selects the separated kernels and `FLEXPART_GPU_COMPACTION=1` the compaction.
[Gate](../../src/gpu/above_layer_gate_tests.rs), [drivers](../../src/gpu/meteorology/above_layer_tests.rs).
