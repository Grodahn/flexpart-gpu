# Transport wind sampling on two levels (#471)

The canonical GPU transport now reads only the two levels around each particle, as the original does. Before, it interpolated every level of the column and kept the result in buffers.

This is an implementation change, not a new scientific result. It claims no parity beyond the accepted M1 evidence and changes nothing in it.

## Verdicts

@@VERDICTS@@

## What FLEXPART 11.2 does

Revision `d511c8cf8877a7fd1e57c48308706d0930687a62`, `eta=no`, regional mother grid.

1. `find_grid_indices` and `find_grid_distances` (`interpol_mod.f90:128-185`) give the cell and the four weights `p1..p4` once per position.
2. `find_z_level_meters` (`:220-247`) searches the first height strictly above the particle. At or below the lowest height it takes levels 1 and 2, at or above the highest `nz-1` and `nz`, each with a bounds flag.
3. `interpol_wind_meter` (`:1656-1708`) computes the vertical weights once. For both analyses it interpolates U, V and W horizontally on these two levels, then vertically (`:544-552`). The interpolation in time is last (`:536-542`).
4. All intermediate values are local variables of the routine. Nothing is stored per level.

Inside the boundary layer the original uses another order: `interpol_pbl` (`:658`) interpolates each needed level horizontally and in time, then vertically. That route belongs to the turbulent calculation. The M1 cases and this workload use the order of step 3.

**First and second sample.** The first (`interpol_wind`, `:959`) uses the start position and time. The second (`interpol_wind_short`, `:1036`, called at `advance_mod.f90:706`) repeats the same calculation at the predicted position and `t + dt`. It is a new search with new weights. The original skips it when the particle has left the grid or stopped, when the step is not the synchronisation step, or when the end of the step lies after the second analysis.

## What the GPU path did

Counted from the code at `aff6740` for 138 levels:

| Per step | Before | Now |
| --- | ---: | ---: |
| Sampling scratch per particle | 73,248 B | 32 B |
| Horizontal interpolations per particle | 1,656 | 24 |
| Compute dispatches, without the two of the ledger | 1,742 | 12 |
| Buffer copies | 4,981 | 1 |
| Complete checks of a prepared field | 36 | 6 |
| Pipeline sets built | 2 | 0 |

The 72,864 B in #466 are the level-dependent part: 3 components x 2 stages x 2 analyses x 138 levels x 44 B (a 32 B query, a sample, and a height and a value of the column). Queries, status, temporal inputs and outputs of the six batches add 384 B.

The cause was the structure and not the calculation. Each scalar field was a chain of generic stages: one horizontal kernel per level, a copy into a column, one vertical kernel, one temporal kernel. The level was chosen only in the vertical kernel, so all levels had to be ready before. Each component repeated the search, the weights and the query checks of the others.

The remaining sampling scratch is the query lane. Values, status, stop words and predictor state of the step (100 B per particle) and the particle buffers are as before.

## Decision

One kernel, [`shared_height_wind_sample.wgsl`](../../src/shaders/shared_height_wind_sample.wgsl), samples the complete vector of one stage directly from the six prepared fields. The [host part](../../src/gpu/meteorology/shared_wind.rs) owns the query lanes and the checks.

- **Taken from the original:** one level search and one set of weights for U, V and W, only two levels, the order horizontal, vertical, time, and local intermediate values.
- **Different on purpose:** a bisection replaces the linear search. The heights are strictly increasing, which the device checks before, so both find the same level. It needs at most 8 reads for 138 levels.
- **Kept from the GPU path:** the expressions of #87, #88 and #89, endpoint times without the blend, query checks and their order, lane reasons, one fatal word per component and stage, and the rejection of the whole step.
- **Not fused:** the predictor, the corrector and the guard. The predictor needs the first sample of its own lane, but the guard must see all lanes. A fusion of sample and predictor would save one dispatch and mix two contracts.
- **Prepared-field check:** it reads all levels, so it stays a separate pass. The fields do not change within a step, so it runs once per step instead of once per component and stage.
- **No second production path:** the drivers have no other sampler. The scalar route in `resident.rs` stays for other consumers and as the bitwise reference.

No contract had to change. #76 owns the composition of fields, and the new kernel is part of it.

The kernel binds 11 storage buffers. An adapter with fewer rejects canonical transport explicitly. The device checks and errors are otherwise the same, with one exception: a nonfinite value on a level that a particle does not need no longer marks that lane with reason 8. The prepared-field check still rejects the step.

## Equality with the previous path

@@EQUALITY@@

## Memory and time

@@PERFORMANCE@@

## What limits the path now

@@LIMITS@@

## M1 evidence

The accepted registration, reports and results are unchanged. The registration of #292 binds 55 source files. This change edits six of them, so a new *registered* run stays blocked until the registration is bound again and a maintainer accepts it. The offline checks of the archived evidence do not depend on these files and still pass.

The five M1 cases were run on the changed code with [`m1_regression.py`](../../scripts/corpus/m1_regression.py). It uses a separate test that needs no permit. Its report has another schema, which the registered score rejects. It proves only that the device repeats the accepted observation.

## Transfer to other consumers

The same idea fits every scalar field on shared heights: search the level pair first, then read eight nodes per analysis. The generic scalar route still samples all levels. Today it has no production transport consumer, so its cost affects tests, probes and future users only. A migration of other field classes is not part of this change.

## Reproduction

```text
cargo test --lib shared_wind -- --nocapture --test-threads=1
cargo build --release --locked --bin m1-scale-run
python scripts/scale/m1_scale.py stage fixtures/scale/m1-scale-b-v1.json <prepared> <executable> <run>
python scripts/scale/m1_scale.py candidate <run>
python scripts/scale/m1_scale.py repeat <run> <run of #466>
python scripts/corpus/m1_regression.py <accepted #446 run> <new directory>
python scripts/scale/m1_scale_capacity.py <run> <new directory> --particles 1000 10000 30000 100000 1000000
python scripts/scale/m1_scale_performance.py <run> <new directory> --particles 100000 --scopes ledger --engines candidate
```
