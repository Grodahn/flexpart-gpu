# Conversion of the turbulent horizontal displacement (#743)

[#743](https://github.com/Grodahn/flexpart-gpu/issues/743): at which latitude and stage FLEXPART 11.2 converts the turbulent horizontal
displacement to grid units, whether the kernels do the same, and the admission of the stage-local X scale in the standard forward driver
with its [device test](#device-test). No parity verdict for a run with turbulence.

**Answer.** The original converts mean and turbulent displacement together, once for each synchronization interval, at the latitude of the
start of the interval. The later correction uses the latitude at the end of this first stage and has no turbulent part. The stage-local mode
of the kernels follows the same rule. No other particle state is needed.

- **Reference.** FLEXPART 11.2, commit `d511c8cf8877a7fd1e57c48308706d0930687a62`, environment `resolute-eccodes-2.34.1`, `eta=no`.
- **Registration.** [`registration.json`](../../fixtures/turbulence/turbulent-x-743-v1/registration.json), committed in `1319d238` before the
  first original run. One [amendment](#amendment) after the run, before any device value.
- **Evidence.** [234 rows](../../fixtures/turbulence/turbulent-x-743-v1/input.txt) of the unmodified `advance`, two byte-equal runs:
  [values](../../fixtures/turbulence/turbulent-x-743-v1/output.txt), [receipt](../../fixtures/turbulence/turbulent-x-743-v1/oracle.json),
  [report](../../fixtures/turbulence/turbulent-x-743-v1/report.json). `update_xy` is private. The
  [driver](../../scripts/turbulence/turbulent_x_oracle.f90) calls `advance` and stops it after the first or the second `update_xy` through
  the prescribed `mintime`. "Source" below means read, not run.

## Crosswalk

Kernels: P = `advection_predictor_query.wgsl`, C = `advection_corrector.wgsl` (both with stage-local X), L = `langevin_update.wgsl` and
`langevin_fused.wgsl`. Lines without a file are of `advance_mod.f90`.

| Step | Original | Evidence | Kernels | Same? |
| --- | --- | --- | --- | --- |
| Conversion of the first stage | `update_xy:792-794` at 279: `dxconst / cos` of the latitude **before** the displacement, for `u dt` and the turbulent part together; Y with `dyconst` | here | P: `((vel_u + turb_u) dt) * scale` at the start Y | **yes** |
| Correction | `petterssen_corr:751-768`: half the difference of the grid-scale wind, at the latitude after the first stage. This latitude contains the turbulent Y displacement | here | C: raw `u1 - u0` at the Y of the placed predictor. In Y the turbulent part cancels | **yes** |
| Domain edge | `update_xy:863-867`: stop for x < 0, x >= nx-1, y < 0, y > ny-1, after the first stage; `advance:280` returns before the correction | here | P, C: `horizontal_stop`, same edges | **yes** |
| Frame of the pair | `windalign` at 273: (along, across) is turned into the direction of the accumulated displacement of the mean wind | here | The gate turns the pair before P and C (#757) | **yes** with canonical weather, [#757](turbulence-wind-frame-757.md) |
| No mean wind | `turbulence_mod.f90:644-655`: the direction is (0, 0), so the turbulent displacement is **zero** | here | The gate gives (0, 0) (#757) | **yes** with canonical weather |
| Velocity that moves | The pair **after** the Langevin update of the same local step (552, 611-612) | here | P uses the stored pair of the step before; L updates it after the advection | **no**, #630 |
| Several local steps | The displacements are summed and converted once (609-612) | here | One step | **no**, #630 |
| When the correction runs | Only if the next proposal equals LSYNCTIME (299). In the layer CTL usually gives less | here | C always runs | **no**, #630 |
| Height of the second wind | After the turbulent displacement of this interval (706) | here | P asks for the height with the mean vertical wind only | **no**, #630 |
| Above the layer | `ux`, `vy` of `adv_above_pbl:431-432` are added in the grid frame | [#643](above-pbl-references-643.md) | The gate gives `ux`, `vy` without a turn, P adds them to the wind | **yes**, [#643](above-layer-transport-643.md) |
| Near a pole | Only on a grid that contains the pole (`nglobal`, `sglobal`) and beyond `switchnorthg`, `switchsouthg`: polar stereographic step (796-824), then a reflection over the pole (842-856). A regional grid always uses `1/cos` | source; 75 degrees on a regional grid here | The stage-local mode refuses polar and periodic grids | not needed here |

#7 owns the horizontal turbulence. #630 owns the [composition of the step](pbl-vertical-boundaries-62.md#model-top-adopted-644). The consequences
for the horizontal displacement are noted on both issues. None of these differences concerns the conversion.

## Results

| Section | Rows | Original against the rule | Wrong rules, smallest rejection |
| --- | ---: | --- | --- |
| Main: 7 latitudes (40.15 to 59.85, -34.85, 75.15), 3 winds, 9 pairs | 189 | at most 0.07 of the bound | fixed scale at 50 degrees, end latitude for both parts or for the turbulent part, start latitude for the correction, turbulent part in the correction: 189 times the bound |
| Frame: 9 winds, 3 pairs | 27 | 0.06 | pair taken as (x, y): up to 0.11 grid intervals |
| Four local steps of 128 s | 6 | 0.08 | conversion for each local step: 260 times; correction: 142,000 times |
| Height: wind shear, w/sigw 40 and -30 | 4 | 0.02 | wind at the old height: 66,000 times |
| Edge: 4 stops, 4 near misses | 8 | 0.02, all stops equal | - |

Without a mean wind the original gives **no horizontal turbulence at all** (3 rows, position unchanged in all bits). This is a finite behavior of the
original and is not corrected; [#749](https://github.com/Grodahn/flexpart-gpu/issues/749) reevaluates it. Real wind is almost never exactly zero, but synthetic calm cases are affected.

## Bound for the device test

In grid intervals, with `s = dxconst / cos` and all magnitudes added, because mean and turbulent part can cancel:

```text
X:  2^-24 (2 + K M),  K = 20 + 2 tan|lat| (|y dy| + 2 |lat|) pi/180,  M = (|u0| + |ut|) dt s(y0) + |u1 - u0|/2 dt s(y1)
Y:  2^-24 (2 + 12 M), M = (|v0| + |vt| + |v1 - v0|/2) dt dyconst
```

- `2`: two additions to a cell fraction. `20`: sums and products (3 for each program and stage), cosine (2 and 4), division (1 and 5).
- The tangent term: three roundings of the latitude in each program times the slope of `1/cos`. It is the largest part at 75 degrees.
- The device test adds a term for the sampled wind: `2^-24 * 8` of its mean magnitude, times `dt s`.
- The largest value is 2.7e-6. No row may exceed 3e-6, the bound of #286.

### Amendment

The first registration asked for equal bits of the sampled winds. The original itself reads a uniform field with a deviation of up to 4 units of
2^-24, because its bilinear weights do not add up to exactly 1. The device test therefore has a limit and the term above. Rule, rows,
audit bound and wrong rules did not change.

## Change of the candidate

`ForwardTimeLoopDriver` admits `StageLocalLatitude` also in the standard mode with canonical sources. The default is still the fixed scale.
No shader, buffer or particle word changed. The legacy diagnostic route has one X scale: a driver with legacy sources refuses the mode, and
a canonical driver with this mode refuses a legacy diagnostic step.

## Device test

[`turbulent_x_scaling_tests.rs`](../../src/gpu/meteorology/turbulent_x_scaling_tests.rs), in the production driver in standard mode with
canonical winds and host surface fields. Each run has a release step, the step under test and the terminal boundary. The tests pass with the fused and the separated kernels and with compaction.

**Test hook.** No release gives a prescribed turbulent velocity. `test_prescribe_particles` (test builds only) therefore writes position and
velocity pair between two steps. The step itself is unchanged production code. Input, original values and bounds are in
[`device-rows.json`](../../fixtures/turbulence/turbulent-x-743-v1/device-rows.json), written by `turbulent_x.py device` before the first device value.

| Proof | Condition | Software WGSL (WARP, DX12) | MX150 (Vulkan, driver 582.42) |
| --- | --- | --- | --- |
| Rows main and edge, 197 | Winds within their limit, X and Y of both stages within the bound, equal stops | Pass: 193 rows at most 0.23 of the bound, 4 stops | Pass: 0.23, 4 stops |
| Control: fixed scale at 50 degrees | Every row fails in X | 63 of 63 fail, largest 163,000 times the bound | The same |
| Control: correction at the start latitude | More than 10 times the bound | 138 times; the first stage passes | The same |
| Zero forcing against the deterministic run | Equal bits of X and Y after every step, of Z after every transport | Pass: 96 particles, 4 steps | Pass |
| Refusals | Error before a dispatch | Pass | Pass |
| Existing runs, `cf0656fd` against `71d2b9ef` | Equal buffers, bytes, pipelines, operators and particle digests in every step | Pass: deterministic with both scales, standard with the fixed scale | Pass |

Hardware run of 2026-12-30 on revision `71d2b9ef`, clean worktree.

- **Stopped rows.** The device places no position beyond the edge: the particle keeps its start position, the original the one outside. For
  these 4 rows only the stop is compared.
- **Zero forcing** means: `turb_u` and `turb_v` are zero at the start of every step, and the height is the one of the deterministic run. The
  hook sets both. The kernels cannot do this themselves, because every sigma has a floor of 0.01 m/s; they still run in every step after the
  transport. Queries, sampled winds, the operands of both stages and all words after the transport, with Z, have equal bits.
- **What differs.** After the complete step Z, the velocity triple and the reflection sign differ from the deterministic run, by up to 350 m in Z
  and 1.4 m/s. This is the turbulence itself, not the scaling
  ([wording of the issue](https://github.com/Grodahn/flexpart-gpu/issues/743#issuecomment-8209416793)). With the pair left in place X and Y differ
  from the second step on.
- **Which layer refuses a grid.** All refusals come before the first dispatch of a step.

  | Grid | Refused by |
  | --- | --- |
  | Node on a pole or beyond | Grid contract of the canonical weather (`meteorology/grid.rs`) |
  | Full circle of longitude, or a cell edge on a pole | Preparation of the weather (`SharedHeightSource::upload`), for every run |
  | Particle coordinates of another grid | `run_timestep` |

  `run_timestep` also checks the grid of the X scale (`RegionalXGeometry::from_grid`: full circle, node on a pole). No such weather can reach it
  today. This second barrier is therefore tested on the grid alone, not in a step.

## Limits

- Rows: prescribed uniform fields on a synthetic regional grid of 0.5 degrees, one thread, forward only, `CBLFLAG=0`, no settling, no nests, no mesoscale turbulence.
- The test uses CTL = 0 only to choose the local step. Velocities up to 12 m/s are prescribed, not produced by the turbulence.
- Not tested: a grid with a pole, a periodic grid, the change between nests.

## Repeat

Offline: `python scripts/turbulence/test_turbulent_x.py`. Device: `cargo test --lib turbulent_x_scaling_tests -- --nocapture --test-threads=1`. The oracle gate runs the original again
([`gate_oracle.py`](../../scripts/gate_oracle.py), group `turbulent-x`). New record, with the [verified build](../reference-environment.md#build-and-execution):

```bash
python scripts/oracle_routine_probe.py view --build-status target/oracle-11.2/build-status.json --output target/turbulent-x/view
python scripts/oracle_routine_probe.py run --view target/turbulent-x/view --output target/turbulent-x/run-1 -- bash /workspace/flexpart-gpu/scripts/turbulence/turbulent_x_oracle.sh
python scripts/oracle_routine_probe.py run --view target/turbulent-x/view --output target/turbulent-x/run-2 -- bash /workspace/flexpart-gpu/scripts/turbulence/turbulent_x_oracle.sh
python scripts/turbulence/turbulent_x.py record --view target/turbulent-x/view target/turbulent-x/run-1 target/turbulent-x/run-2
python scripts/turbulence/turbulent_x.py report
python scripts/turbulence/turbulent_x.py device
```
