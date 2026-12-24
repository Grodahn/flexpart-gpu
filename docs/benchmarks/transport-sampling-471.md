# Transport wind sampling on two levels (#471)

The canonical GPU transport now reads only the two levels around each particle, as the original does. Before, it interpolated every level of the column and kept the result in buffers.

This is an implementation change, not a new scientific result. It claims no parity beyond the accepted M1 evidence and changes nothing in it.

## Verdicts

| Claim | Verdict |
| --- | --- |
| Results of the 24 science cases of #466 | **Bit-identical** |
| Results of the five M1 cases | **Bit-identical** to the accepted run. This is a regression check and not a registered result |
| Sampling scratch per particle | **32 bytes**, the same at 13 and at 138 levels. Before, 73,248 bytes at 138 levels |
| 24 h with 100,000 particles | **Completed**, 6 of 6 runs. Transport takes 3.0 s instead of 944 s |
| 24 h with 1,000,000 particles | **Completed**, 6 of 6 runs. Before, memory blocked this size |
| New registered M1 execution | **BLOCKED** until a maintainer accepts a new binding, see [below](#m1-evidence) |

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

No tolerance is used anywhere. Every comparison is on bits. All runs used the committed source of `3df1db3`.

| Evidence | Level | Result |
| --- | --- | --- |
| New sampler against the scalar route, 4, 13 and 138 levels, on the MX150 and on the software adapter WARP | kernel | 66,645 winds equal, also at endpoint times, at the ground and at the top |
| 24 science cases of #466 on real ERA5, 2,304 particle-steps, two passes | production path | positions, fates, winds and mass ledgers [equal](../../fixtures/scale/m1-scale-b-471-v1/repeat.json) |
| Five registered M1 cases against the accepted run of #446 | production path, not registered | 81,848 values [equal](../../fixtures/scale/m1-scale-b-471-v1/m1-regression.json): winds, predictor and corrector positions, fates, ledgers |
| Replays of #270, #281, #286 and #288 against their results on 11.2 | production path | winds and positions equal; only hashes, process identities and run times differ |
| Forward and backward driver tests, also with validation and with compaction | production path | pass, including rejected steps and conserved mass |

The M1 comparison leaves out the fields that already differ between the accepted run and its own repetition, such as process identities and times.

## Memory and time

Same machine, data and workload as #466: NVIDIA MX150 (2 GiB, Vulkan, driver 582.42), 121 x 81 nodes, 138 levels, steps of 900 s. Every run is a new process.

### First simulated hour

Three runs per size and revision. The time is the median of the warm steps with the ledger readback, in brackets the range. Memory values are the sampled peaks in MiB over the three runs.

| Particles | Step before | Step now | GPU memory before, dedicated / shared | GPU memory now | Host memory before | Host memory now |
| ---: | ---: | ---: | --- | --- | ---: | ---: |
| 1,000 | 267 ms (220 to 399) | 16 ms (15 to 16) | 278-337 / 158-206 | 206 / 141-150 | 630-959 | 448-512 |
| 10,000 | 433 ms (421 to 448) | 19 ms (16 to 22) | 1367-1381 / 214-236 | 206-270 / 141-142 | 797-1070 | 475-538 |
| 30,000 | 2,729 ms (2,294 to 3,273) | 24 ms (21 to 27) | 1938 / 844 | 222-286 / 142 | 1690-1753 | 477-515 |
| 100,000 | 11.0 s (#466) | 36 ms (29 to 37) | 1965 / 7370 (#466) | 270-335 / 142-150 | 8.2 GiB (#466, 24 h) | 483-523 |
| 1,000,000 | stopped by the memory guard (#466) | 107 ms (98 to 110) | stopped | 611 / 397 | stopped | 865-949 |

The sizes of 100,000 and more were not repeated with the old code, because they can reset the driver of this card. Their values come from #466 on the same machine.

### Complete 24 h

Median of three runs, 96 steps:

| Particles | Output | Transport before | Transport now | Particle-steps per second now | Model time before | Model time now |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 100,000 | ledger only | 944 s | 3.0 s (3.0 to 3.2) | 3.2 million, before 10,200 | 988 s | 43.5 s |
| 100,000 | every 30 min | 945 s (1 run only) | 4.8 s (4.7 to 5.0) | 2.0 million | 988 s | 46.0 s |
| 1,000,000 | ledger only | blocked | 10.2 s (10.2 to 10.2) | 9.4 million | blocked | 50.8 s |
| 1,000,000 | every 30 min | blocked | 25.6 s (25.2 to 25.8) | 3.7 million | blocked | 72.8 s |

No run lost the device. With the old code, two of the seven runs with 100,000 particles did.

For orientation, #466 measured the original on the same workload. Its time loop without field reading and output took 8.2 s with one thread and 2.6 s with six for 100,000 particles, and 47.7 s and 16.2 s for 1,000,000. Those runs were not repeated here, and its timer covers more than transport. This is not a paired result; #199 owns that.

Receipts: [before](../../fixtures/scale/m1-scale-b-471-v1/capacity-before.json), [after](../../fixtures/scale/m1-scale-b-471-v1/capacity-after.json), [24 h](../../fixtures/scale/m1-scale-b-471-v1/performance.json), [stage](../../fixtures/scale/m1-scale-b-471-v1/stage.json).

## What limits the path now

1. **Meteorology on the host** is now 40 s of the 43.5 s at 100,000 particles: 25.4 s for adopting the brackets (#473), 8.1 s for upload and preparation, 5.4 s for the geometry and 1.1 s for reading. It does not depend on the particle count. For the complete run it keeps the GPU path slower than the original at 100,000 particles.
2. **Fixed cost of a step**, about 13 ms on the host for any size. Most of it is probably the time resolution: every call reads all values of a wind field in both snapshots again, about 1.6 ms per call as measured in [#472](m1-step-cost-472-v1.md). A step makes 6 of these calls now, before it was 10: 4 for the times of the step and one per stage in the sampler. #475 owns them. The product of 6 and 1.6 ms is calculated and not measured.
3. **Device work** at 1,000,000 particles is about 83 ms per step. The complete field checks are part of it, 6 per step instead of 36. #476 owns a check once per bracket.
4. **Particle output.** With checkpoints the runner reads all particles back after every step, although it writes only every second one. That is most of the difference between the two scopes at 1,000,000 particles. It is a setting of `m1-scale-run` and not of the sampling.
5. **Memory** no longer limits these sizes. The rest that grows with the particles is the 96-byte particle, its copies and 100 bytes of step state. Cohorts are #163.

Not attempted: stage C of #466 (48 h, larger domain). Its data were not retrieved.

## M1 evidence

The accepted registration, reports and results are unchanged. The registration of #292 binds 55 source files. This change edits six of them, so a new *registered* run stays blocked until the registration is bound again and a maintainer accepts it. The offline checks of the archived evidence do not depend on these files and still pass. [`test_m1_registration.py`](../../scripts/corpus/test_m1_registration.py) records each changed file with its reason and requires that a registered run stays blocked.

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
