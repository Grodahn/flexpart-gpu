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
- **Ground.** `min(h - 1e-9, -z)`, in the step and again in the correction. `h (1 - 2^-20)` stands for `h - 1e-9`, 0.8 mm lower at 800 m. The original places
  the particle below `h` on purpose, so that its next step is in the layer. The correction of a uniform wind is zero there, but here it has a rounding error
  of up to some 1e-4 m in the registered case of 8 m/s. Two earlier versions failed the registered comparison of complete excursions in two of eight lanes, because the
  particle stood above `h` after the correction: `h` itself on the MX150, and the next smaller binary32 number on WARP. The comparison and its bounds did not
  change. The model top applies as before.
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

NVIDIA GeForce MX150 (Vulkan, driver 582.42) and WARP (DX12, a software adapter), debug build, revision `24a4c794`. Fourteen tests passed on each, the four of #642 among them. All counts are equal on both
unless a row names them. The bounds are registered. After the review one driver serves all arms of a case, which halves the time of the driver tests. Cases, bounds and counts
are the same, and the shaders did not change.

| Comparison | Accepted | Wrong rules, each rejected |
| --- | --- | --- |
| R: velocities in the gate, 576 rows | all. `ux`, `vy` and `wp` have the bits of the original in 460, 462 and 504 rows, on WARP in all | eleven variants of the ten registered rules, 36 to 288 rows each |
| S: tropopause in both drivers, 40 rows | all | nearest column 30 rows, the other analysis 40 rows |
| E: one interval in both drivers, 589 intervals in 15 runs, since the review in 10 | all, 489 with the fused and 100 with the separated kernels | state overwritten 72 of 72; no ground rule 24 of 24, without `h` in it 12 of 24; noise turned 72 of 72; noise not mirrored backward 18 and 22 of 28; no vertical noise 20 of 28 |
| Complete excursions, 10 cases with 8 lanes | 252 steps above, 24 exits, 80 returns. Compared with the original: 164 steps above and 88 in the layer, 56 of them after a return. Mass closed | |
| Correction at the ground, in both drivers, 8 rows each, calculated by hand from `advance_mod.f90:447, 754-765` with a wind that changes in time. Added after the review | all | no mirror in the correction: 7 of 8, the eighth stays above the ground |
| Numbers, 65,536 particles | all equal to an own host calculation of the registered address | number of the turbulence of the layer used again: 185 standard errors |
| Their distribution, 15 statistics | 0.09 to 2.31 standard errors, bound 5 | |
| Address in both drivers, 16 lanes, 3 steps | 48 of 48 steps in each direction | the block of the step before: 0 of 48 |
| No tropopause, status 0 or 3, height NaN | the run ends, forward and backward | status not read: the step goes on |
| Cohorts and slots, 65,536 particles | equal bits in order, shuffled, and split into partitions of 30,011 and 7,001 | |

The wiring of the drivers was changed for a trial, one rule at a time. With the other analysis all 40 rows of S fail. With the number of the next step, or
with the two words of the key exchanged, no step has the registered numbers.

The excursions with a mean vertical wind through `h` are not compared in the layer: there the first step of the candidate differs (#630).

**Correction of 2027-01-02.** The paired records of the device tests of #643 and #642 named a wrong program as the source of the original rows: `904211d6...`, the complete FLEXPART
program of the same build. The rows come from drivers that link the original routines. For the rows of #643 this is `d30c2ad6...`, field `driver_executable_sha256` of the
[receipt](../../fixtures/turbulence/above-pbl-643-v1/oracle.json). The digest of the rows themselves, the values and the results were right. The tests now read the digest of the driver and compare the rows
with the receipt. Logs from before this date keep the wrong name.

The [receipt of #62](../../fixtures/turbulence/vertical-boundaries-62-v1/oracle.json) has no digest of its driver, and that program is not retained. Two new links on 2027-01-02 of the same sources and objects with the same compiler
give `0858bc0b...` and write the stored rows ([record](../../fixtures/turbulence/pbl-exit-642-v1/layer-driver-rebuild.json)). The same way gives the recorded digest for the driver of #643. So this is very probably the first driver of #62, but
nobody recorded it then. The records of the #62 rows name this digest.

**Native weather.** The [standard run on ERA5](../standard-runs.md#run-with-the-density-drift) with 10,000 particles passed twice with equal bytes. 3204 particles differ from the same
run of `5833305b`, the ledger is equal. This proves the composition and no agreement with 11.2.

## Deterministic runs

Base `5833305b`, candidate `24a4c794`, two release programs, MX150. The four frozen workloads of stage B with 250,000 particles each (`point`, `spread`, `spread-batches`,
`spread-device-budget`) have equal plans, equal `particles.bin` and equal `ledger.json`. Plans and receipts differ only in times, free and used host memory
and the digest of the program. The [#273 check](../../src/gpu/meteorology/deterministic_forward_tests.rs) gives the same trace of passes,
queries, status words and particles on both revisions. Only the digests of the changed shader files and the identities of a run differ.

Six files of the M1 binding changed for the variants with turbulence. Their reasons stand in the
[registration record](m1-trajectory-registration-292.md).

## Limits and open work

| Limit | Owner |
| --- | --- |
| A particle that leaves the layer inside an interval gets no step above it in the rest of the interval. The fixed step is the whole interval, so no time is left. Exit time, remaining time and the local step proposal (`idt`) that such a step leaves are missing | [#630](https://github.com/Grodahn/flexpart-gpu/issues/630) |
| The rows of the arms with 75 s and with adaptive steps give their steps above the layer only. Their way through the layer is no evidence here | #630 |
| In the layer a particle moves with the wind before its turbulence, so a complete excursion can differ from the original in an interval that starts in the layer with a vertical wind | #630 |
| No tropopause in a column where the original has an old or undefined value | [#737](https://github.com/Grodahn/flexpart-gpu/issues/737) |
| A particle mirrored to `h` can stay above it if its displacement in one step is very large, because the rounding error of the correction grows with the wind. With 64 particles in a uniform wind none did up to 22 `h`. At 28 `h` (`h` 100 m, -3.1 m/s, 900 s) 3 did on the MX150 and 2 on WARP. They make one more step above the layer | #630, whose local steps make such displacements rare |
| Runs with host winds have no tropopause. There the stored pair still acts above `h` | #117 |
| Backward runs with turbulence are refused in production (#113). The backward rows use the driver with prescribed starts | #113 |
| Mesoscale turbulence, off by default in 11.2 | #763 |

## Repeat

```powershell
cargo test --lib above_layer -- --nocapture --test-threads=1
```

A device is required. `FLEXPART_GPU_VALIDATION=1` selects the separated kernels and `FLEXPART_GPU_COMPACTION=1` the compaction.
[Gate](../../src/gpu/above_layer_gate_tests.rs), [drivers](../../src/gpu/meteorology/above_layer_tests.rs).
