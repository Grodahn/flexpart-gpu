# Density term of the Gaussian Langevin drift: original evidence and design (#625 D)

Package D of [#625](air-density-gradient-625.md): each particle gets its own density and gradient in the
drift. This document has the original evidence, the comparison rule, the design and its
[implementation](#implementation). There is no parity verdict and no ensemble. CBLFLAG 1 is not covered.

Original: FLEXPART 11.2 `d511c8cf8877a7fd1e57c48308706d0930687a62`, `eta=no`, `resolute-eccodes-2.34.1`.

**Result**

- The original samples the pair once for each pass of the PBL loop, at the start height of that pass. It does
  **not** sample again in the `ifine` substeps.
- A candidate step is one pass today. One sample for each step, at the start position, is therefore the
  original rule. Sampling in every pass becomes necessary only with several passes (#630).
- A binary32 replay gives all 1152 original steps bit for bit.
- With a gradient of zero, as before the implementation, one step of 300 s in real columns ends 0.5 to 0.8 m higher in the
  median of neutral and unstable layers, and 5.3 m higher at most.

## 1. When the original reads density and gradient

| Question | Original | Lines |
| --- | --- | --- |
| Horizontal position | Start of the synchronisation step. Displacements are added only after the loop | `advance_mod.f90:195, 515-524, 609-612` |
| Time | `itime`, the start of the synchronisation step, also in later passes: they use the stored weights | `interpol_mod.f90:187-203, 861-907` |
| Height | Each pass finds the levels of its own start height and interpolates `rho` and `drhodz` separately | `advance_mod.f90:529, 534, 545`; `interpol_mod.f90:909-924` |
| Quotient | `rhograd/rhoa` once in each call of `turbulence_pbl`, before the substep loop | `turbulence_mod.f90:82` |
| Substeps | All use this quotient. Only `sigw`, `dsigwdz` and `tlw` are new, from `hanna_short` at the height before the last displacement | `turbulence_mod.f90:91, 176-180` |
| Ground | At 0 m the value of the lowest level. Between the first two levels it changes linearly from the one-sided to the centred gradient. There is no special rule and no minimum height | `interpol_mod.f90:227-231, 423-425` |
| Mixing height | A pass at exactly `h` runs. Above `h` the loop ends, and `adv_above_pbl` does not use the density | `advance_mod.f90:208, 630-637` |
| Model top | At and above `height(nz)` the value of the top level. The loop does not reach it, because `h` is at most 4500 m | `interpol_mod.f90:232-234`; `advance_mod.f90:871-898` |
| Backward | Same pair, same sign, positive step length | `turbulence_mod.f90:83, 136-146` |

## 2. How the term enters, and what the candidate did before the implementation

With CTL >= 0.1 and CBLFLAG 0, `D = dsigwdz + (rhograd/rhoa) * sigw` and `r = dtf/tlw`, fixed before the loop:

| Branch | Update of w/sigw, then times `icbt` | Lines |
| --- | --- | --- |
| r < 0.5 | `(1-r) w + eta sqrt(2r) + dtf D` | 136-138 |
| r >= 0.5 | `R w + eta sqrt(1-R²) + tlw (1-R) D`, with `R = exp(-r)` | 142-144 |

`dsigw2dz` is not part of either. It belongs to `w` in m/s for CTL < 0.1 (149-151). The candidate computes it and never uses it.

[`langevin_update.wgsl`](../../src/shaders/langevin_update.wgsl) has the same terms in the same order. Differences:

| Candidate today | Owner |
| --- | --- |
| One host value for all particles. Every runner except the benchmark sets zero | #625 D |
| One pass with a fixed step and four substeps | #630 |
| The Hanna profile uses the height after the transport. The pair has to use the start height, as `turbulence_inputs.rs` does for the PBL values | #630 |
| A particle above `h` had only its mean displacement (#642) | done with [#643](above-layer-transport-643.md) |
| u\* was limited to 1e-4 m/s in every regime; now in the neutral one only | #746 |
| A non-finite update becomes zero. The Gaussian branch of the original has no guard | #668, which removes the replacement and refuses the step |

#679 concerns only the drift with CBLFLAG 1.

## 3. Effect of a gradient of zero

**Original with and without the gradient**, one step of 300 s, equal random numbers, 36 lanes in each case. Median and
largest change of the height:

| Case | Neutral | Stable | Unstable |
| --- | --- | --- | --- |
| `real-lowland` | 0.23 / 0.85 m | 0.09 / 0.37 m | 1.6 / 3.5 m |
| `real-relief` | 0.37 / 1.4 m | 0.12 / 0.53 m | 2.2 / 3.8 m |
| `order`, `superadiabatic` (synthetic) | up to 12.3 m | up to 4.8 m | up to 18.9 m |

w/sigw changes by at most 0.023 in the real cells and 0.20 in the synthetic cases. Lanes with another reflection are left out.

**275 real ERA5 columns** of [#667](../../fixtures/turbulence/calcpar-real-667-v1/registration.json), 11 analyses, with the original u\*, w\*, 1/L
and h. Replay from rest, without random numbers, at five heights from 0.1 h to 0.9 h.
[Values](../../fixtures/turbulence/density-drift-625-v1/era5-effect.json):

| | Neutral (96) | Stable (47) | Unstable (132) |
| --- | --- | --- | --- |
| Quotient, median (5 to 95 %), 1e-4/m | -1.00 (-1.78 to -0.86) | -1.05 (-2.29 to -0.88) | -0.86 (-1.02 to -0.81) |
| Height with zero minus real, median (95 %) | +0.53 m (2.4) | +0.06 m (0.32) | +0.77 m (2.3) |
| w/sigw, median (95 %) | +0.0042 (0.012) | +0.0013 (0.0030) | +0.0062 (0.012) |
| Density at h over density at 0.1 h, median (smallest) | 0.967 (0.884) | 0.979 (0.920) | 0.946 (0.859) |

The error has the same sign in almost every sample, so it adds up. The drift without this term keeps a uniform number of particles
mixed, not a uniform mixing ratio (Stohl and Thomson 1999). The last row shows how far these two states are apart, 2 to 5 % over
the layer in the median and 14 % at most. This is a consequence of the theory; no ensemble ran (#64).

## Evidence and rule

[`registration.json`](../../fixtures/turbulence/density-drift-625-v1/registration.json), committed in `31f40f97` before the first original run and
before any candidate value. The [driver](../../scripts/turbulence/density_drift_oracle.f90) calls the unmodified `advance`.

- **Fields.** Original density and gradient of four cases of package A. A device test can prepare the same fields from the same inputs.
- **Lanes.** Neutral, stable and unstable; two places and times; six heights from the ground to `h`; both signs of `icbt`.
- **Groups.** `full` (300 s), `short` (20 s), `passes` (4 x 75 s in one call), `backward`, and `zero` for section 3.
- **Bounds.** The documented error of each operation, carried through the four substeps, starting with the quotient rule of package C. Each row has its
  [own bound](../../fixtures/turbulence/density-drift-625-v1/bounds/order.txt): at most 4.8e-5 for w/sigw and 7.1 mm. In every row each comparison is at least
  30 times farther from its limit than rounding can move it, so no row is left out.

| Check | Result |
| --- | --- |
| Two links and runs | equal bytes |
| Replay in binary32 | 1152 of 1152 steps with equal words of density, gradient, w/sigw and height |
| Backward against forward | 144 of 144 steps equal |
| Rows for each regime and each branch | 28 to 56 in every case |

| Wrong rule | Rejected, rows of the four cases | Largest difference in one pass, real cells |
| --- | --- | --- |
| Zero quotient, as before the implementation | 994 of 1008 | 3.8 m |
| Pair sampled again in each substep | 629 of 1008 | 3.3 m |
| Pair of the first pass kept for later passes | 320 of 432 | 1.0 m |
| Quotient formed on the grid | `order` 175 of 252, `real-lowland` 0 of 252 | 0.014 m |

The case `real-lowland` cannot separate the last rule, because its columns are nearly equal. This is why `order` is required.

After the original run one check of the script changed: it asked for the registered w\* word, but the original interpolation of a constant field rounds
it by one unit. Rows, rule and bounds did not change.

## Implementation

The [design](#design) below is implemented as option A: one sample for each step, because a step is one pass.
[`turbulence_inputs.rs`](../../src/gpu/turbulence_inputs.rs) owns the order and the refusals, for the forward and the backward driver and for the
fused and the separated kernels. The drift equation did not change.

| Part | As built |
| --- | --- |
| Fused kernel | the pair is binding 5 of [`turbulence_lane_inputs.wgsl`](../../src/shaders/turbulence_lane_inputs.wgsl): 6 storage buffers and 1 uniform |
| Separated kernels | `hanna_params.wgsl` forms the quotient and passes it in the former word `pad0`, now `density_quotient`; `langevin.wgsl` has no new binding |
| Gate | 6 storage buffers, one more than designed, for the addition below |
| Buffers | 8 bytes for each slot and 64 bytes with the parameters, in the [plan](../cohort-planning.md#one-cohort-with-turbulence) |
| Step | 1 dispatch and 2 `clear_buffer` more. Time not measured |
| Refused by name | canonical weather without air density; a prescribed value beside sampled pairs; fields of another device, grid, time or capacity; a plan without `with_air_density()` |

**One addition to the design.** The hidden sampler works in both directions: "valid" of the density sampler also hides a PBL sampler that did not run.
So each step clears the PBL samples too, and the gate also demands a mixing height > 0.

**Result.** NVIDIA GeForce MX150, Vulkan, driver 582.42. The device prepares the fields, samples and checks the pair, and runs the kernel in one
submission. Rows, bounds and criteria are those registered before. [Tests](../../src/gpu/density_drift_tests.rs).

| Check | Result |
| --- | --- |
| 1008 original passes, fused and separated kernels | 2016 of 2016 inside every rule; 432 with equal words |
| Largest used share of the bound | density 0.04, gradient and quotient 0.03, w/sigw 0.05, height 0.15 |
| Zero quotient | 994 of 1008 rejected |
| Pair of another particle | 837 of 1008 rejected |
| Pair of the first pass for later passes | 321 of 432 rejected |
| Quotient formed on the grid, `order` | 175 of 252 rejected |
| Other order of the slots | equal bits for each particle |
| Either sampler not run | permit refused, no particle moves, although the other sampler ran |

The last two rows use the unchanged production kernels, the others prescribe the random numbers. In the group `passes`, each pass is a step of its own from
the original state before it. This is **no** evidence for several passes in one step (#630).

[Production tests](../../src/gpu/meteorology/turbulence_density_tests.rs) run complete steps of both drivers on synthetic canonical weather. The kernels read
the pair at the start position and start time, not at the end. Missing fields are refused before anything changes. Damaged fields end the run and move nothing.

**Not covered:** several passes in one step (#630), CBLFLAG 1 (#669), the height of the Hanna profile (#630)
and ensembles (#64).

**Hardware runs**, same adapter, one worker with the measurement lock:

| Revision | Check | Result |
| --- | --- | --- |
| `2d507dd1` | `cargo test --lib gpu::meteorology` | 146 of 146 |
| `38c5d3da`, equal production code | the other library tests, the turbulence tests of #62, #500, #630, #635, #668 and #746, density, weather stream, plan, time loops, mass ledger, `standard-run` | all pass |
| `38c5d3da` against its base `ec451ed0` | nine corpus cases with the prescribed value, fused and separated kernels; two deterministic M2 workloads | equal bytes of all results; receipts differ only in times, memory samples and identities |
| `2d507dd1` | [stage B with the density drift](../standard-runs.md#run-with-the-density-drift), twice | complete, equal bytes |

## Design

**Rule.** One sample for each step at the start position, height and time, before the transport. The quotient is formed in the kernel.

| Part | Change |
| --- | --- |
| Input | `WeatherStream::with_air_density`, then `density_fields()`. `encode_turbulence_sampling` already receives the canonical resources and the step time |
| Sampler | [#647](../../src/gpu/meteorology/shared_density_sample.rs), unchanged, on the query batch that [`TurbulenceSampling`](../../src/gpu/turbulence_inputs.rs) owns |
| Fused kernel | One more read-only binding in `turbulence_lane_inputs.wgsl`: 6 storage buffers and 1 uniform. The sampler itself needs 11 already |
| Separated kernels, backward path | `hanna_params.wgsl` reads the lane and writes the quotient into the free word `pad0`; `langevin.wgsl` reads it there. No new binding in `langevin.wgsl` |
| Prescribed value | Legacy winds and the validation runners have no density field. Their lanes hold (1, 0) from the allocation, and the kernel uses `uniform + gradient/density`. This is the uniform exactly. With sampled lanes the host refuses a uniform that is not zero |
| Order | reset, lanes, PBL sampler, density sampler, gate, transport, turbulence |

**No second gate, but one more condition.** Both samplers write "valid" into the same lane word. If one of them did not run, the word of the other hides it.
So the encoder clears sampled density lanes in each step (prescribed lanes keep their value), and the present gate also demands `density > 0`. The producer accepts only positive densities, and a rejected
lane is zero. The gate gets one binding (5 storage buffers). Its permit then covers both samples, and the kernels need no other check. A failed column anywhere sets the shared
fatal word, as today.

**Refused by name:** turbulence on canonical weather without air density; both sources at once; fields of another device, grid, time or capacity.

**Cost of a step:** one dispatch, one `clear_buffer`, 32 bytes of parameters. The sampler reads 32 field words for each lane. Not measured.

| Row of the memory plan | Bytes | Life |
| --- | --- | --- |
| `turbulence_density_samples`, new | 8 C, so 60 C + 4 for all lanes instead of 52 C + 4 | run |
| `turbulence_control`, exists | 64 more with the upload of the parameters, 428 in all; the allowance of 1024 is enough | run |
| `prepared_winds`, `loading_winds`, `wind_column_status`, larger with `with_air_density()` | 10 859 508 for each analysis of stage B | as today |
| `native_density_upload` and `native_density_staging` | nothing new: `with_pbl_surface()` already has them, and turbulence needs it | as today |

Names and sizes are those of the merged plan of #113 (`824b1f1a`). The plan must then refuse turbulence without `with_air_density()`, as it does for the PBL grids. A deterministic run owns none of this.

**No bound source changes.** `forward/operators.rs` is bound to the M1 registration. The design needs no line of it. That is the reason for `pad0` and for
the prescribed value in the uniform.

### Several passes in one step (#630)

The adaptive original needs 11.7 passes for 300 s on average in the [stored runs](timestep-route-630.md#evidence).

| Option | Equal to the original? | Cost for n passes, calculated |
| --- | --- | --- |
| A. One pass, one sample | **yes, for one pass** | 1 density dispatch |
| B. Sampler between the passes | **yes** | n density, n Langevin and n - 1 height dispatches: 35 for n = 12. Memory as A |
| C. Eight nodes read inside the Langevin kernel | **yes** | 1 dispatch, 11 storage bindings, 32 field words for each lane and pass. No sample lanes |
| D. First pair kept for all passes | no | as A. Up to 1.0 m in one pass of 75 s in a real cell |
| E. New pair in each substep | no | n x 4 density samples, more than B |

D of #625 is option A. The choice between B and C belongs to #630, because the wind and the levels of each pass have the same question. In both,
the horizontal position and the time stay those of the start.

### Proof obligations of the implementation

| Claim | Check |
| --- | --- |
| Same step as the original | groups `full`, `short`, `passes`, `backward` with the bounds of each row; fused and separated kernels; fields prepared on the device; random numbers prescribed as in `turbulence_boundaries_62.rs` |
| Every particle has its own pair | two quotients in one dispatch; reversed slots give equal bits for each particle |
| Refusal | density sampler not run, column failed, foreign time, field absent, both sources: no particle moves |
| Prescribed value | equal bits with the present kernels in all present fixtures |
| Deterministic mode | equal bytes, pipelines, buffers and plan |
| Production path | forward and backward step on canonical weather: the device reads the lanes of the original position |

## What stays for E

Removal of `rho_grad_over_rho` from `ForwardStepForcing`, `LangevinStep`, both uniforms and the runners. Prescribed values then go into the lanes. Two obstacles:

- `forward/operators.rs` fills `LangevinStep::rho_grad_over_rho` and is bound to M1. E needs a successor binding, which is a maintainer decision.
- `candidate-forward-timeloop-v1.json` has the field, and stored M2 receipts name that file. It must stay as it is.

## Changed behavior

Turbulence on canonical weather without air density worked before D. It is refused now. The design describes the code before #668 and #746; the
implementation is on top of both, and the check of the first separated kernel (#668) includes the quotient.

## Reproduce

```sh
python scripts/turbulence/test_density_drift.py             # stored evidence, no Docker, no GPU
cargo test --lib density_drift_tests -- --nocapture --test-threads=1       # device, required adapter
cargo test --lib turbulence_density_tests -- --nocapture --test-threads=1  # both drivers, required adapter
python scripts/turbulence/density_drift_effect.py measure   # ERA5 columns; needs ecCodes and FLEXPART_DATA_ROOT
python scripts/gate_oracle.py --help                        # group density-drift: fresh original
```
