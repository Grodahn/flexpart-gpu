# Direction of the horizontal turbulent displacement (#757)

[#757](https://github.com/Grodahn/flexpart-gpu/issues/757), part 1: what FLEXPART 11.2 does, original rows with a comparison rule, and a design. No
production code changed, no device ran, and there is no parity verdict.

**Status: the implementation (part 2) is not started.** The candidate still adds the pair as (x, y). #757 stays open. The [design](#design) is for whoever
implements it later. The coordinator of the M3 workflow made its three [decisions](#decisions-for-the-design); the implementation can revise them.

Original: FLEXPART 11.2 `d511c8cf8877a7fd1e57c48308706d0930687a62`, `eta=no`, `resolute-eccodes-2.34.1`.

**Answer**

- The original turns the turbulent displacement once, at the end of the synchronisation step, into the direction of the **accumulated displacement of the
  mean wind** in metres. The X scaling and the sign of the run come afterwards.
- With one pass the sum has one term: the wind at the start position, height and time of the step. This is the candidate step today, so the frame can be
  corrected **without a decision of #630**.
- `turb_u` and `turb_v` are velocities along and across the wind, from the release to the end of the run. The stored state is never turned.
- The change is possible **without touching a file bound to M1**. It costs one more wind sample in each step with turbulence.

## Crosswalk

| Question | Original | Lines | Candidate today |
| --- | --- | --- | --- |
| Pair at release | `r1 sigu`, `r2 sigv`: along and across, not turned. The wind has no part in it | `initialise_mod.f90:779-780`, above h `847-848` | The same meaning in the rule of [#650](release-initialization-650.md) and in the state that `release_distribution.py` compares |
| Pair between two steps | Each component is updated with its own sigma and time scale. Nothing turns the pair when the wind turns | `turbulence_mod.f90:67-76` | The same update |
| Sums | `dxsave`, `dysave`: mean wind times dt. `dawsave`, `dcwsave`: pair times dt, after the update of the pass | `advance_mod.f90:609-612` | One pass; the pair of the step before (#630) |
| Direction | From `dxsave`, `dysave` after all passes; `cos = dx/\|d\|`, `sin = dy/\|d\|` | `advance_mod.f90:273`; `turbulence_mod.f90:644-655` | None: the pair is added as (x, y) |
| X scaling | After it, for the sum of both displacements | `advance_mod.f90:274-279, 792-794` | After the addition |
| Correction | Only half the difference of the mean wind. The turbulent part and the direction do not change | `advance_mod.f90:751-768` | The pair cancels in the correction |
| Backward | `dt` is positive, so the direction is that of the wind and not of the movement. The sign of the run multiplies the whole sum | `advance_mod.f90:483-495, 793-794` | dt is negative. The direction has to come from the wind, not from wind times dt |
| No mean wind | Direction (0, 0): no horizontal turbulence | `turbulence_mod.f90:644` | The particle moves; #749 owns the question of a better rule |
| Above h | `dxsave` then contains the turbulent displacement above the layer too, so that part also gives the direction | `advance_mod.f90:431-432` | No such step, #643 |
| `LTURBULENCE` 0 | `windalign` is not called | `advance_mod.f90:250, 273` | Deterministic mode has no pair |

## Evidence

[`registration.json`](../../fixtures/turbulence/wind-frame-757-v1/registration.json) was committed in `1f2b51a2`, before the first original run and before any
device value. The [driver](../../scripts/turbulence/wind_frame_oracle.f90) calls the unmodified `advance`. Two runs have equal bytes.

| Section | Rows | Error of the rule, share of the bound | Wrong rules, all rejected |
| --- | ---: | ---: | --- |
| `frame`: the 27 rows of #743, three of them without wind | 27 | 0.05 | pair as (x, y); across to the right |
| `oblique`: all quadrants, other angles | 20 | 0.05 | the same; direction after the X scaling |
| `turning`: wind changes with time, with correction | 9 | 0.03 | pair as (x, y); direction of the mean of both winds |
| `weak`: 1e-3 to 1e-18 m/s | 10 | 0.03 | pair as (x, y); no turbulence |
| `backward`: 13 winds, one of them calm | 39 | 0.05 | pair as (x, y); direction of wind times negative dt |
| `passes`: four passes, wind turns with height, both directions of the run | 12 | 0.03 | direction of the first or last pass; own direction in each pass |

- The smallest rejection is 12 783 times the bound. The largest bound is 9.2e-7 grid intervals, 1.04e-6 with the term for the sampled wind of a device.
- `frame` has the same words as the stored rows of #743. All 6 rows without wind keep the start position in all bits.
- **Bound:** the conversion of [#743](turbulent-x-scaling-743.md) and the operations of `windalign` in the original and in one candidate. The derivation is in the registration.
- **After the registration** the driver changed once. In the 12 rows with several passes the correction had overwritten the recorded wind of the first pass.
  Only these 12 records differ between the two outputs. Positions, input, rule and bounds are the same.

**Underflow in the original below 3e-23 m.** There the square of the displacement is zero in binary32, but the displacement is not. The limit `eps = 1e-30` then
gives a factor far above 1: with a wind of 1e-26 m/s the particle moves 282 000 grid intervals and is stopped (section `underflow`, 2 rows, not judged).
Real fields hardly reach this, but it is finite behavior of the original. It is recorded on #749.

## Design

The code is that of revision `1176ee50`.

**Files that may not change.** Bound to M1: `advection_predictor_query.wgsl` (`9e13aef1`), `advection_corrector.wgsl` (`ba562f44`), `advection_resident.rs`
(`d18d2754`), `forward/operators.rs`, `particles/mod.rs`. The deterministic run uses the first four. The wind that gives the direction exists only between two
passes inside `advection_resident.rs`. The turbulence therefore has to sample it itself.

**Rule.** The PBL gate runs in each step with turbulence, before the transport. It gets the wind of the start position and does three things for each active lane:
keep the pair in a lane buffer, write the turned pair into `turb_u` and `turb_v`, refuse the step if the wind is not valid. The transport adds the two words as (x, y),
as today. The Langevin kernels then read the pair from the lane buffer and store the updated pair (along, across) in the particle.

| Part | File (not bound) | Change |
| --- | --- | --- |
| Wind at the start | `shared_wind.rs` | One more pass with the unchanged `shared_height_wind_sample.wgsl` on the query lanes of the turbulence, with its own status |
| Call | `timeloop/turbulence.rs`, `turbulence_inputs.rs` | Fields, qualification and time are already arguments there. Both drivers call it |
| Turn | `pbl_sample_gate.wgsl` | `cos`, `sin` from `u * inverseSqrt(u*u + v*v)`; 6 storage buffers instead of 4 |
| Pair | `turbulence_lane_inputs.wgsl`, `langevin_fused.wgsl` | One more binding, 6 storage buffers |
| Separated path | `hanna_params.wgsl`, `langevin.wgsl` | The pair passes through the free words `pad1`, `pad2`, as `pad0` in the design of #625 |

- **Cost of a step:** one more wind sample, so three instead of two, and no other dispatch. Not measured.
- **Memory:** 24 C + 16 bytes, for 12 C of winds and 12 C + 16 of status. The gate replaces the sampled U and V by the pair, so no other buffer is needed. The plan gets two rows.
- **With #625:** the gate and the fused kernel then have 7 storage buffers, `hanna_params.wgsl` 8. This is the default limit.
- **Missing work:** the wind status is cleared in each step and the gate demands a valid lane. The kernels already check that the gate ran completely.
- **Deterministic run:** never calls this code. Its pipelines, buffers and dispatches stay the same.
- **Pitfalls.** The existing sampler counts its work in the status of the run, and the mass audit expects exact numbers. The new pass therefore needs a prelude of its own
  in place of `pass_completion.wgsl`. The scan of the wind (`encode_qualification`) has to precede the new sample; in the first step of a bracket it then runs twice.

**Alternative.** One optional pass inside `advection_resident.rs`, between the first sample and the predictor. It saves the third wind sample and 16 C bytes, but it needs a
successor binding of M1. When the maintainer approves one for another reason, this is the better place.

### Decisions for the design

Decided by the coordinator of the M3 workflow on 2026-12-30. They can be revised at the implementation.

1. **Place.** The gate, without a bound file. The alternative needs a decision of the maintainer about the M1 binding.
2. **Wind whose square is not a normal binary32 number** (below about 1e-19 m/s, but not zero). A device may treat such squares as zero, so it cannot follow the original there.
   The step is refused. Exact zero stays calm, as in the original.
3. **Legacy route with host winds.** It has no canonical wind to sample. It keeps the pair as (x, y), a documented difference, until #117 removes the route.

### Proof obligations

| Claim | Check |
| --- | --- |
| Same position as the original | `frame`, `oblique`, `turning`, `weak` in the forward driver, `backward` in the backward driver; fused and separated kernels; bounds of the registration |
| Same wind for direction and transport | equal bits of both samples |
| Stored state stays along and across | equal bits of the pair before the gate and at the input of the Langevin update |
| Calm | equal bits of the start position |
| Controls | pair as (x, y); backward direction of the signed displacement |
| Refusal | wind sample not run or incomplete, invalid lane, wind below the limit: no particle moves |
| Deterministic mode | equal buffers, bytes, pipelines, operators and digests against the base |

`passes` waits for #630. That step has to carry the sum of the mean displacement; the rule for the turn stays the same.

### Dependencies

The implementation comes after #668, #746 and #625 D. Compare this design with their merged state first.

| Issue | Relation |
| --- | --- |
| #668 | Changes the gate conditions, `turbulence_lane_inputs.wgsl` and the Hanna and Langevin kernels |
| #746 | Changes the Hanna kernels |
| #625 D | [Its design](density-drift-625.md#design) adds a binding to the same gate and kernels. It comes first, so count the bindings again |
| #630 | Not needed for one pass. Its step with several passes has to carry the sum |
| #643 | Not needed. A step above h adds its displacement to the sum that gives the direction |
| #749 | Owns the question of a better rule for calm wind. Reproduce the original first |

### Material for the implementation

- **Rows and bounds:** `wind_frame.py` has the rule, `bounds(..., device=True)` and the wrong rules. The file with the device rows does not exist yet; `device_rows` in
  `turbulent_x.py` is the model.
- **Forward test:** `turbulent_x_scaling_tests.rs` has the driver set-up for such rows. `test_prescribe_particles` writes position and pair between two steps.
- **Backward test:** the backward driver has no such hook. It needs one, in test builds only.
- **Kernel tests** use `PrescribedPblSamples`. It has to hold the pair as well.
- **Also to change:** rows and tests of the memory plan (`cohort_plan/inventory.rs`, [cohort planning](../cohort-planning.md)), the meaning of `turb_u` and `turb_v` in
  [#635](common-release-state-635.md) and [#650](release-initialization-650.md), the crosswalk of [#743](turbulent-x-scaling-743.md), `docs/scientific-changelog.md`.
  The comments in `particles/mod.rs` are bound and stay.

## Reproduce

```sh
python scripts/turbulence/test_wind_frame.py      # stored evidence, no Docker, no GPU
python scripts/gate_oracle.py --help              # group wind-frame: fresh original
```
