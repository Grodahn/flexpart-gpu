# Stage-local regional Petterssen X scaling (#286)

The frozen regional X-increment comparison is **PASS**. All eight
increments of the four frozen #284 steps lie within the preregistered
absolute bound of 3e-6 grid intervals. The production WGSL ran on an
NVIDIA GeForce MX150 with Vulkan and NVIDIA driver 582.42. See the
[versioned hardware result][hardware].

This PASS covers only the isolated, frozen regional X increments. It is not
evidence of full trajectory parity, mass balance, input equivalence or the
M1 acceptance owned by #263 and #277.

| Step start UTC | Stage | Original ΔX | Device ΔX | Absolute error | Verdict |
| --- | --- | ---: | ---: | ---: | --- |
| 23:30 | Predictor | 0.208824172616 | 0.208824172616 | 0 | PASS |
| 23:30 | Corrector | −0.001132149482 | −0.001132145524 | 3.958e-9 | PASS |
| 23:45 | Predictor | 0.206589773297 | 0.206589758396 | 1.490e-8 | PASS |
| 23:45 | Corrector | −0.000958508637 | −0.000958502293 | 6.345e-9 | PASS |
| 00:00 | Predictor | 0.204690575600 | 0.204690575600 | 0 | PASS |
| 00:00 | Corrector | −0.004026028793 | −0.004026055336 | 2.654e-8 | PASS |
| 00:15 | Predictor | 0.196605458856 | 0.196605443954 | 1.490e-8 | PASS |
| 00:15 | Corrector | −0.004054090474 | −0.004054069519 | 2.096e-8 | PASS |

All quantities are grid intervals. The maximum predictor error is
1.4901e-8 and the maximum corrector error is 2.6543e-8. With the same
inputs, the fixed-scale control still reproduces the #284 values bit for
bit: 3.2261014e-5 predictor and 9.7462907e-7 corrector maximum error, with
three predictor failures.

## Implemented selection

`ForwardTimeLoopConfig::x_displacement_scaling` selects the X conversion.
Its default `FixedRunScale` keeps the existing run-owned
`velocity_to_grid_scale.x_grid_per_meter` for both Petterssen stages.
`StageLocalLatitude` adopts the pinned `update_xy` regional metric.

| Original operation | Pinned source | Device implementation |
| --- | --- | --- |
| `dxconst = 180./(dx*r_earth*pi)` | `windfields_mod.f90:630`, `par_mod.f90:61-62` | Host binary32, original order, from canonical `dx_deg` |
| `pi180 = pi/180.` | `par_mod.f90:62` | Host binary32 from `3.14159265` |
| `(real(ylat)*dy+ylat0)*pi180` | `advance_mod.f90:792` | WGSL binary32 from `f32(cell_y) + fraction_y`, canonical `dy_deg` and `ylat0_deg` |
| `cosfact = dxconst/cos(...)` | `advance_mod.f90:792` | WGSL division of the uniform `dxconst` by a binary32 cosine kernel |
| Predictor `xchange = u*dt` | `advance_mod.f90:279,609` | `(u * dt) * scale` at the current particle Y |
| Corrector `xchange = ((u-uold)*0.5)*idt` | `advance_mod.f90:751,768` | `(((u1 - u0) * 0.5) * dt) * scale` at the placed-predictor Y of the same lane |
| `xlon = xlon + xchange*cosfact*ldirect` | `advance_mod.f90:793` | Existing split-cell placement, first from the start X, then from the placed-predictor X |

The predictor writes its placed split X/Y, the owning lane, and its stage
operands into a step-private resident predictor state. The corrector reads
that state from the same device buffer within the same command encoder. No
host transfer occurs between the stages. The buffer belongs to the
`ResidentAdvectionStep` of one timestep. Its lane-major layout is
documented at `PREDICTOR_STATE_REGIONS` in
[`advection_resident.rs`](../../src/gpu/advection_resident.rs). Y and Z
keep their existing mean-wind formulation from the starting state. The
regional and polar exits, upper and lower boundaries, guard, commit and
ledger are unchanged. The corrector checks the regional horizontal exit at
its own final X, as `update_xy:853-867` does.

The selection is admitted only for the deterministic forward driver. The
canonical schema-v1 grid must be a cell-centred, non-periodic lon/lat grid
with a finite positive spacing and a latitude extent strictly inside the
poles. The binary32 latitude operands of the first and last grid rows must
lie below the binary32 value under π/2. A standard, legacy or backward
selection fails at driver construction. Backward drivers have no
selection and keep the fixed scale. Incompatible geometry fails in the
timestep preflight before any operator is encoded. The resident step
repeats the geometry and forward-only checks before allocation.

On the device, a non-finite operand, a non-positive or non-finite scale, or a
non-finite displacement makes the predictor publish the existing invalid
query. The sampler then raises its fatal status. The corrector raises the
existing arithmetic fatal word for any of these cases:

- an owner tag that does not match the lane;
- a placed cell or fraction outside the grid;
- an invalid scale;
- a non-finite correction.

The guard then deactivates the private particles. The commit does not
publish them, and the ledger rejects the step.

### Binary32 cosine

The WGSL `cos` builtin only guarantees an absolute error of 2^-11 in
[−π, π]. At the #284 increments, that bound permits about 1.5e-4 grid
intervals, which exceeds the budget. Both kernels therefore evaluate the
Cephes binary32 `cosf` polynomials for |x| < π/2. The second branch uses
an exact Sterbenz subtraction from a three-part π/2 split. The measured
device scales differ from the original `cosfact` by at most 1.35e-7
relative, or two binary32 ulps. The latitude operands are bit-identical for
all eight calls. The device `dxconst` is bit-identical to the original's.
WGSL division accuracy and possible multiply-add contraction remain
implementation-defined. This deviation is recorded in the
[scientific changelog](../scientific-changelog.md).

## Proof obligations

| Requirement | Executable check | Result |
| --- | --- | --- |
| Predictor uses start Y, corrector uses the placed-predictor Y of the same lane | `test_deterministic_forward_regional_x_stage_latitudes_per_lane` reads back the device stage operands for three active lanes on two latitude rows | Bit-equal to each lane's own start and placed-predictor split Y. Predictor and corrector latitudes and scales differ |
| A substituted start latitude is rejected although its displacement passes | Same test with a validation-only `SubstituteStartLatitude` fault before the corrector | Final X moves by ≤3e-6, and the operand check rejects the corrector latitude |
| Exchanged latitudes and lane ownership | `SwapLatitudes` and `SwapLanes` faults | The operand check rejects the swapped latitudes. The owner mismatch raises the device fatal word |
| Non-finite predictor state is not published | `NonFiniteLatitude` and `NonFiniteX` faults | Fatal word set. Particles keep their pre-step bytes. Finalization returns `MassLedgerRejected` and no balance is published |
| Fixed default unchanged | Same test with `FixedRunScale`; the existing #273 test; the hardware fixed control | No stage-local operands are written. Existing expectations pass. The #284 rows are reproduced bit for bit |
| Incompatible selection fails before dispatch | `…_incompatible_selection_rejected` and `…_geometry_admission` | Standard and legacy constructors reject the selection. Periodic, polar, degenerate and non-finite geometry is rejected |
| Eight original increments | `test_m1_frozen_petterssen_x_displacement` (hardware) | PASS; `GpuCalculationEvidence::require_paired_pass` succeeds |

## Evidence record

The [hardware report][hardware] has schema `flexpart-gpu.m1-petterssen-x`
version 2. It retains these items:

- the candidate revision, executable and replay-test hashes;
- the hashes of the frozen trace, case and oracle manifest;
- the observation provenance and raw `update-xy.txt` rows;
- the #284 report used by the control;
- the SHA-256 of each executed transport shader;
- the adapter identity;
- each step's frozen and consumed wind bits, queries, status words and dispatch counts;
- the complete resident predictor state words.

Each regional row records these values next to the original operand,
`cosfact` and `dxconst`:

- the device grid Y;
- the latitude operand and X scale of its stage;
- the host mirror operand.

The `fixed_scale_control` block holds the eight fixed-scale rows and their
verdict. It also reports their bitwise agreement with the #284 report.
The embedded `gpu_execution_evidence` record passes
`require_paired_pass` against pinned FLEXPART 11.1
`c70586c2b7f5258850705325881c61f557ea9bd8`, `advance_mod::update_xy`. The
oracle executable hash and the observation hash are those of the
[#284 receipt][observation].

## Replay

Regenerate the original observations with the
[#284 recipe](m1-petterssen-x-284.md#reproduce-the-original). On a
hardware Vulkan adapter, run the following commands with an unused report
path.

```bash
export FLEXPART_GPU_BACKEND=vulkan FLEXPART_GPU_SOFTWARE=0
export FLEXPART_GPU_VALIDATION=0 FLEXPART_GPU_COMPACTION=0
mkdir -p target/issue-286
export FLEXPART_286_REPORT=target/issue-286/hardware.json
cargo test --lib test_m1_x_frozen_input_controls -- --nocapture
cargo test --features era5-petterssen-replay --lib test_m1_frozen_petterssen_x_displacement -- \
  --nocapture --test-threads=1
cargo test --lib deterministic_forward -- --nocapture --test-threads=1
```

The replay exits nonzero for any of these conditions:

- an increment exceeds the budget;
- a stage operand comes from the wrong Y;
- the resident predictor state differs from the placed predictor query;
- the fixed control stops failing;
- evidence is missing or invalid.

## Remaining differences and handoff

The device keeps binary32 split coordinates and the existing mean-wind Y
and Z correction. FLEXPART accumulates binary64 positions and applies the Y
half-difference from the predictor. These differences stay well inside the
budget here. #204 owns accumulated trajectory precision. #263 and #277 own
the following:

- full input equivalence;
- paired multi-step trajectories;
- regional exits;
- vertical boundaries;
- mass accounting.

The next M1 step is a paired multi-step trajectory comparison of the
deterministic forward driver against the #280 trace with
`StageLocalLatitude` selected. It should use the original-reader ERA5
inputs and the existing #263 metrics.

[hardware]: ../../fixtures/etex/m1-petterssen-x-v2/hardware-report.json
[observation]: ../../fixtures/etex/m1-petterssen-x-v1/observation-provenance.json
