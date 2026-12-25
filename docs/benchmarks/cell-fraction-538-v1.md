# A cell fraction that rounds to one (#538)

A forward run with a spread population no longer ends because one particle crossed a cell edge by a tiny
distance. With 1,000,000 particles over 24 h, **all ten predeclared seeds finish. Before, one of them did.**
The correction costs no measurable step time.

"Before" is revision `9fe38b0`, "now" is `27b10a1`. The forms of the carry were timed on `622f444`, which has
the same kernels except for the form. The run with 100,000 particles was compared on `622f444` only. All numbers
are from one NVIDIA MX150 with Vulkan.

## Cause and change

A position is a cell number and a fraction in `[0, 1)`. A step back over a west or south edge by at most 2^-25
of a cell leaves a fraction of at least 1 - 2^-25. Binary32 rounds this to 1.0. The wind sampler refuses that
fraction, so the next step failed with code 1 and ended the run.

`split_local` in [`advection_predictor_query.wgsl`](../../src/shaders/advection_predictor_query.wgsl) and
[`advection_corrector.wgsl`](../../src/shaders/advection_corrector.wgsl) now stores such a place as fraction 0
of the next cell, which is the edge itself.

- **Exits do not change.** The kernels decide about them before they split the position.
- **The carry cannot leave the grid.** It only follows a step over the edge of the cell where the particle
  was, so the next cell is that cell again. On a periodic grid the cell wraps as before.
- The sampler still refuses a fraction of 1.0. Invalid winds, cells and predictor states are refused as before.
- Holding the fraction at the largest value below 1.0 was not used. It would name another place and
  sample the wrong cell.

FLEXPART 11.2 keeps one binary64 position and derives the cell from it, so it has no such split value.

## Evidence

| Check | Result |
| --- | --- |
| Seeds 1 to 10, 1,000,000 particles, 24 h | Now all 10 finish. Mass balance exact, and the ledger equals the counted population in every step. Before, only seed 3 finished; the others ended at step 7 to 64 with code 1 |
| Seed 3, which both revisions finish | All particles bit-identical in each of the 96 steps |
| 24 science cases of #466 | bit-identical: 10,808 compared values and all prepared winds |
| M1 device observation, five cases of #446 | 81,796 compared values, 0 differ. This is no registered result |
| Final particles of stage B of #466, 100,000 and 1,000,000 | bit-identical, SHA-256 `95c151e8…d926` and `77cd286b…35fb`. The second is the value of the [integrated benchmark V2](integrated-transport-v2.md) |
| [Both kernels](../../src/gpu/meteorology/cell_fraction_tests.rs) on displacements around every kind of edge | Equal to the former arithmetic except for the carry, and within one rounding of a binary64 reference |
| Four production steps after such a crossing, without a readback | No failure. With the former kernels, the same test fails |

The kernel test covers both axes and directions, the tie at 2^-25 with both neighbours, steps over several
cells, exact edges, the exclusive east and inclusive north edge, the stage-local X scale and the periodic wrap.
The production driver admits no periodic grid, so that route has kernel-level evidence only.

## Cost

Two forms of the carry were compared: an `if`, and `select` without a branch. Their results are bit-identical.
**`select` is used.** It is as short as the other form and was never measurably slower.

Three processes per form in rotated order on an otherwise idle machine, median and range:

| Workload of #466 | Before | `if` | `select` (used) |
| --- | ---: | ---: | ---: |
| Predictor pass, point release, 1,000,000 [ms] | 6.531 (6.511 to 6.539) | 6.656 (6.648 to 6.915) | 6.528 (6.442 to 6.648) |
| Corrector pass, point release, 1,000,000 [ms] | 4.666 (4.663 to 4.667) | 4.668 (4.661 to 4.695) | 4.662 (4.654 to 4.664) |
| Predictor pass, spread release, 1,000,000 [ms] | 6.354 (6.341 to 6.405) | 6.399 (6.334 to 6.458) | 6.391 (6.319 to 6.391) |
| Corrector pass, spread release, 1,000,000 [ms] | 4.620 (4.618 to 4.626) | 4.621 (4.610 to 4.622) | 4.618 (4.616 to 4.625) |
| Predictor pass, point release, 100,000 [ms] | 0.718 (0.714 to 0.725) | 0.736 (0.730 to 0.739) | 0.729 (0.727 to 0.733) |
| Corrector pass, point release, 100,000 [ms] | 0.507 (0.506 to 0.507) | 0.505 (0.503 to 0.508) | 0.506 (0.505 to 0.506) |
| Warm step without probe, 1,000,000 [ms] | 34.8 (34.7 to 35.1) | 35.3 (34.9 to 35.4) | 35.1 (34.7 to 35.3) |
| Warm step without probe, 100,000 [ms] | 4.69 (4.19 to 4.94) | 4.25 (4.15 to 4.82) | 4.26 (4.26 to 4.81) |
| Transport of 24 h, 1,000,000 [s] | 3.51 (3.49 to 3.53) | 3.54 (3.51 to 3.54) | 3.52 (3.49 to 3.54) |

- **The differences are close to the resolution.** With `if`, the predictor took about 2 % longer in the point
  release, and the ranges do not overlap. With `select` this shows only at 100,000 particles, by 0.01 ms.
- The unchanged eligibility pass also ran up to 5 % faster in the `select` runs with 1,000,000 particles. So the
  runs did not all have the same device speed, and `select` is not faster than before.
- The spread release is the box of the seeds with seed 3. The earlier revision finishes it too. Its device step takes
  143 to 145 ms in all forms. 125 ms of it are the wind sampling, which takes 3.9 ms in the point release. This is
  not a cost of #538.

The coordinate update alone, 1,000,000 lanes and both axes, 200 rounds in one process, device time:

| Input | Before | `if` | `select` (used) |
| --- | ---: | ---: | ---: |
| No edge crossed | 0.9460 ms | 0.9474 ms | 0.9463 ms |
| Ordinary steps | 0.9439 ms | 0.9456 ms | 0.9442 ms |
| Half of the lanes need the carry | 0.9440 ms | 0.9457 ms | 0.9444 ms |
| All lanes need the carry | 0.9441 ms | 0.9457 ms | 0.9445 ms |

The range from the 5th to the 95th percentile is about 0.003 ms. The cost does not depend on the number of
carries. This isolated kernel mostly measures memory access and proves nothing about the production cost.

## Other writers of cell and fraction

- `release_init.wgsl` places particles from non-negative values and cannot produce 1.0.
- **`GridCoord::to_relative` on the host can.** It rounds a binary64 remainder to binary32. The device release
  refuses such a corner of a release box as invalid. The host release stores it, and the first sample would refuse
  it. This needs a separate change, because it concerns the release and not the transport.

## Limits

- One adapter, one weather period and one release box for the seeds.
- No comparison with an original FLEXPART run and no parity claim.
- **M1 needs a successor binding.** Both shaders and `gpu/advection_resident.rs` are bound sources of the
  [M1 registration](../research/m1-trajectory-registration-292.md#bound-sources-that-changed-after-the-execution).
  The registration is not edited. No registered M1 case can run until a new binding is accepted. This was
  already so before #538.

## Reproduce

```bash
cargo test --lib cell_fraction -- --test-threads=1
cargo build --release --bin m1-scale-run --bin cell-fraction-probe
target/release/cell-fraction-probe <report.json>
python scripts/scale/m1_scale_edge_stress.py <stage> <m1-scale-run> <m1-scale-run before> <new directory>
python scripts/corpus/m1_regression.py <accepted #446 run> <new directory>
```

`<stage>` is a frozen stage of [`m1_scale.py`](../../scripts/scale/m1_scale.py). Receipts:
[`fixtures/benchmarks/cell-fraction-538-v1/`](../../fixtures/benchmarks/cell-fraction-538-v1/).
