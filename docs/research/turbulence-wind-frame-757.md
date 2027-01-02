# Direction of the horizontal turbulent displacement (#757)

[#757](https://github.com/Grodahn/flexpart-gpu/issues/757): what FLEXPART 11.2 does, original rows with a comparison rule, a design (part 1) and the
[implementation](#implementation) (part 2).

**Status: both drivers turn the pair, with canonical weather and one pass in each step.** Their positions agree with 105 original rows within the registered
bounds. The section `passes` (12 rows) waits for #630. No ensemble was compared, and there is no parity verdict for a run.

Original: FLEXPART 11.2 `d511c8cf8877a7fd1e57c48308706d0930687a62`, `eta=no`, `resolute-eccodes-2.34.1`.

**Answer**

- The original turns the turbulent displacement once, at the end of the synchronisation step, into the direction of the **accumulated displacement of the
  mean wind** in metres. The X scaling and the sign of the run come afterwards.
- With one pass the sum has one term: the wind at the start position, height and time of the step. This is the candidate step today, so the frame
  was corrected **without a decision of #630**.
- `turb_u` and `turb_v` are velocities along and across the wind, from the release to the end of the run. The stored state is never turned.
- The change touches **no file bound to M1**. It costs one more wind sample in each step with turbulence.

## Crosswalk

| Question | Original | Lines | Candidate before part 2 |
| --- | --- | --- | --- |
| Pair at release | `r1 sigu`, `r2 sigv`: along and across, not turned. The wind has no part in it | `initialise_mod.f90:779-780`, above h `847-848` | The same meaning in the rule of [#650](release-initialization-650.md) and in the state that `release_distribution.py` compares |
| Pair between two steps | Each component is updated with its own sigma and time scale. Nothing turns the pair when the wind turns | `turbulence_mod.f90:67-76` | The same update |
| Sums | `dxsave`, `dysave`: mean wind times dt. `dawsave`, `dcwsave`: pair times dt, after the update of the pass | `advance_mod.f90:609-612` | One pass; the pair of the step before (#630) |
| Direction | From `dxsave`, `dysave` after all passes; `cos = dx/\|d\|`, `sin = dy/\|d\|` | `advance_mod.f90:273`; `turbulence_mod.f90:644-655` | None: the pair is added as (x, y) |
| X scaling | After it, for the sum of both displacements | `advance_mod.f90:274-279, 792-794` | After the addition |
| Correction | Only half the difference of the mean wind. The turbulent part and the direction do not change | `advance_mod.f90:751-768` | The pair cancels in the correction |
| Backward | `dt` is positive, so the direction is that of the wind and not of the movement. The sign of the run multiplies the whole sum | `advance_mod.f90:483-495, 793-794` | dt is negative. The direction has to come from the wind, not from wind times dt |
| No mean wind | Direction (0, 0): no horizontal turbulence | `turbulence_mod.f90:644` | The particle moves; #749 owns the question of a better rule |
| Above h | `dxsave` then contains the turbulent displacement above the layer too, so that part also gives the direction | `advance_mod.f90:431-432` | The velocities of a step above h have the directions of the grid and are not turned ([#643](above-layer-transport-643.md)). A step has no part in the layer and above it (#630) |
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

## Implementation

Built on `7dfb4638`. The [design](#design) below holds, with these changes:

| Part | As built |
| --- | --- |
| Start wind | [`start_wind.rs`](../../src/gpu/meteorology/start_wind.rs): the unchanged transport sampler with a status of its own and a [prelude](../../src/shaders/start_wind_completion.wgsl) that counts its workgroups there |
| Turn, refusal, kept pair | [`pbl_sample_gate.wgsl`](../../src/shaders/pbl_sample_gate.wgsl), 8 storage buffers |
| Pair for the update | `restore_pair` in [`turbulence_lane_inputs.wgsl`](../../src/shaders/turbulence_lane_inputs.wgsl). The fused kernel has 7 storage buffers, `hanna_params.wgsl` 8 |
| Separated path | `hanna_params.wgsl` puts the pair back into the particle. `langevin.wgsl` did not change, and the words `pad1`, `pad2` stay free |
| Memory | 24 C + 16 bytes as designed, two rows in the [plan](../cohort-planning.md#one-cohort-with-turbulence) |

**State.** After the update a particle holds the pair along and across the wind. Only between the gate and the update of the same step does it hold the turned pair,
because the transport reads it there. The registration names "equal bits of `turb_u` and `turb_v` after the transport". This check is therefore made on the lanes
that keep the pair, and on the update: equal particles have equal velocities after the step in every wind.

**Evidence.** The original values are in [`device-rows.json`](../../fixtures/turbulence/wind-frame-757-v1/device-rows.json), written by `wind_frame.py device` and
committed in `943e1274`, before the first device value. The [tests](../../src/gpu/meteorology/wind_frame_tests.rs) run the production drivers.

Results at `93a1b59e` on the NVIDIA GeForce MX150 (Vulkan, driver 582.42) and on WARP (DX12, software WGSL):

| Proof | Condition | Result |
| --- | --- | --- |
| `frame`, `oblique`, `turning`, `weak`: 66 rows, forward driver | X and Y of both stages within the registered bound | Pass, fused and separated kernels and with compaction. Largest share of the bound 0.109 (MX150), 0.099 (WARP) |
| `backward`: 39 rows, backward driver (separated kernels) | The same | Pass, 0.109 (MX150), 0.088 (WARP) |
| Same wind for direction and transport | Equal bits of both samples, both drivers, also in a wind that varies with place, height and time | Pass |
| Stored pair | Equal bits of the kept pair and of the input; equal update in every wind | Pass |
| Calm, 6 rows | Equal bits of the start position | Pass |
| 11 wrong rules, all of the registration for these sections | More than 10 times the bound | 38 667 to 465 372 times; without turbulence in weak wind the particles do not move at all |
| Wind sample left out or incomplete, wind below 2^-63 m/s | No particle moves, the run ends with an error, both drivers | Pass |
| Nonfinite wind in a prepared analysis, so no valid lane | The same | Pass ([test](../../src/gpu/meteorology/turbulence_density_tests.rs)) |
| Weakest accepted winds, 1.2e-19 m/s | Direction within rounding | Pass |
| Existing tests | Pass | MX150: 863 library tests; 129 driver tests each with separated kernels and with compaction; 12 integration programs |

**Deterministic runs against the base.** The same tests ran at `7dfb4638` and `93a1b59e` on the MX150 with a local copy of `wgpu` that logs each call: size, usage and
content of each buffer, shader text, layouts, pipelines, bindings, dispatches, copies and the content of each readback. Of the 136 tests in both, 82 have no turbulence pass:

- 79 have equal calls in the same order: 25,023 dispatches and 5,340 readbacks, among them all tests of the deterministic forward driver and of its cohorts.
- 3 tests of the cell index order differ in readbacks only. They differ in the same way between two runs of the base, because the order inside a cell is not fixed.
- **Not equal:** the forward driver also builds the pipeline of the turbulence in a deterministic run, as before. Its shader text and layout are the new ones. No
  deterministic run dispatches it.

**Limits**

- One pass. In a step with several passes the sum of the mean displacements gives the direction (`passes`, #630).
- **Subnormal winds** (below 1.2e-38 m/s). The sampler may flush them to zero, and the MX150 and WARP do. Such a step is then a calm one and is not refused, so the
  refusal covers 1.2e-38 to 1.08e-19 m/s. A first version of the refusal test expected a refusal here and failed on the MX150; a test of its own now fixes this behaviour.
- After an incomplete gate some particles can hold a turned pair. The run has ended with an error then. After a refused but complete gate each particle has its own pair again.
- In a standard run an invalid prepared wind is now refused by this gate, not by the first sample of the transport. The six fatal words of the transport status are
  still raised, but no lane has a reason, because the gate has already cleared the active flags.
- In the first step of a bracket the scan of the wind runs twice.
- Host winds keep the pair as (x, y) until #117 removes that route.
- Not here: a rule above h (#643), a better rule for calm wind (#749), the pair of the step before (#630), the release velocities (#650).

## Design

Part 1. The code is that of revision `1176ee50`; [above](#implementation) is what was built.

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

The implementation came after #668, #746 and #625 D and was compared with their merged state.

| Issue | Relation |
| --- | --- |
| #668 | Changes the gate conditions, `turbulence_lane_inputs.wgsl` and the Hanna and Langevin kernels |
| #746 | Changes the Hanna kernels |
| #625 D | [Its design](density-drift-625.md#design) adds a binding to the same gate and kernels. It comes first, so count the bindings again |
| #630 | Not needed for one pass. Its step with several passes has to carry the sum |
| #643 | Not needed. A step above h adds its displacement to the sum that gives the direction |
| #749 | Owns the question of a better rule for calm wind. Reproduce the original first |

## Reproduce

```sh
python scripts/turbulence/test_wind_frame.py      # stored evidence, no Docker, no GPU
python scripts/gate_oracle.py --help              # group wind-frame: fresh original
cargo test --lib wind_frame_tests -- --nocapture --test-threads=1   # both drivers, required adapter
```
