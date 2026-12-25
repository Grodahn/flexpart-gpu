# A cell fraction that rounds to one (#538)

A forward run with a spread population no longer ends because one particle crossed a cell edge by a tiny
distance. With 1,000,000 particles over 24 h, **all ten predeclared seeds finish. Before, one of them did.**
@@HEAD

"Before" is revision `@@BEFORE`, "now" is `@@AFTER`. All numbers are from one NVIDIA MX150 with Vulkan.

## Cause and change

A position is a cell number and a fraction in `[0, 1)`. A step back over a west or south edge by at most 2^-25
of a cell leaves a fraction of at least 1 - 2^-25. Binary32 rounds this to 1.0. The wind sampler refuses that
fraction, so the next step failed with code 1 and ended the run.

`split_local` in [`advection_predictor_query.wgsl`](../../src/shaders/advection_predictor_query.wgsl) and
[`advection_corrector.wgsl`](../../src/shaders/advection_corrector.wgsl) now stores such a place as fraction 0
of the next cell, which is the edge itself.

- **Exits do not change.** The kernels decide about them before the split, from the unrounded cell edges.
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
| 24 science cases of #466 | @@SCIENCE |
| M1 device observation, five cases of #446 | 81,796 compared values, 0 differ. This is no registered result |
| Final particles of stage B of #466, 100,000 and 1,000,000 | @@FINAL |
| [Both kernels](../../src/gpu/meteorology/cell_fraction_tests.rs) on displacements around every kind of edge | Equal to the former arithmetic except for the carry, and within one rounding of a binary64 reference |
| Four production steps after such a crossing, without a readback | No failure. With the former kernels, the same test fails |

The kernel test covers both axes and directions, the tie at 2^-25 with both neighbours, steps over several
cells, exact edges, the exclusive east and inclusive north edge, the stage-local X scale and the periodic wrap.
The production driver admits no periodic grid, so that route has kernel-level evidence only.

## Cost

Two forms of the carry were compared: an `if`, and `select` without a branch. Their results are bit-identical.

@@COST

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
