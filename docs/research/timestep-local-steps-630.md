# Local steps of the fixed arms on canonical weather (#630)

The registered comparison of [#630](turbulence-timestep-630-registration.md) has nine fixed arms. An arm is a **local step
inside the unchanged interval of 300 s**. Until now an arm could run only with constant profiles
([diagnostic route](timestep-route-630.md)), and production makes one local step for each interval with at most four vertical
substeps. This document owns the rules of FLEXPART 11.2 for several local steps, and the diagnostic run that follows them on the
GPU with the weather of the three R2 cases.

- **Reference.** FLEXPART 11.2, commit `d511c8cf8877a7fd1e57c48308706d0930687a62`, environment `resolute-eccodes-2.34.1`, `eta=no`.
- **Registration.** [`registration.json`](../../fixtures/turbulence/timestep-local-steps-630-v1/registration.json), committed with the
  rules and the design below before the first value of the candidate and before the run of the original.
- **Not here.** No comparison of arms, no ensemble, no verdict and no change of production. The export files and the binding to the
  evidence of #151 and #520 follow in the next package.

## What 11.2 does in one interval

All lines are of `advance_mod.f90` unless a file is named. Forward run, mother grid, no settling, no mesoscale term, `turbswitch` true.

| Quantity | Time and horizontal place | Refreshed in a local step | Lines |
| --- | --- | --- | --- |
| Mixing height `h` | Start of the interval: maximum of the 4 corners and 2 analyses | No, one value for the interval | 198; `interpol_mod.f90:1124-1163` |
| Tropopause | Start: cell `int(x), int(y)`, first analysis | No | 198; `interpol_mod.f90:1150` |
| `u*`, `w*`, `1/L` | Start: bilinear, linear in time | No, interpolated in the first local step only | 520; `interpol_mod.f90:658-834` |
| `u`, `v`, `w`, density, density gradient | Start: each level is interpolated in x, y and time and kept | **Yes, in height only**: both levels around the new height (missing ones with the same place and time), then linear in height | 527-546; `interpol_mod.f90:836-924` |
| Hanna profile | From the values above | Yes, at the height at the start of the local step | 552; `turbulence_mod.f90:24-185` |

So neither place nor time of a sample changes inside an interval. Only the height does.

One local step in the layer (`adv_in_pbl`, 499-656):

1. Length `min(proposal, time that is left)`. A fixed arm has the proposal `max(int(bound * 0), mintime) = mintime`.
2. Samples at the height at the start of the step.
3. `turbulence_pbl`: new pair (along, across), then the vertical substeps. They move the particle by turbulence and mirror it at the ground
   and at `h`.
4. Sums: `u dt` and `v dt`, and the **new** pair times `dt` (609-612). x and y of the particle stay as they are.
5. `z = z + w dt` with the mean vertical wind of step 2 (620), then the limit at the model top (871-898).
6. `z > h`: the layer is left (630-636). If time is left, the step above the layer follows.
7. `z < 0`: `z = min(h - eps, -z)` (645).

After the loop:

- **Above the layer** (`adv_above_pbl`, 338-447): one step for the whole rest of the interval, or for the interval if the particle started above `h`.
  Wind at the new height, but at the place and time of the interval start. `turbulence_above_pbl` with the time that is left. Its `ux`, `vy` belong to the
  axes of the grid and go directly into the sums. The same mirror at the ground. There is **no return to the layer** in this interval and no second step
  above it, and the state of the layer is kept.
- **Direction and place.** `windalign` turns the sum of the pair into the direction of the **summed** mean displacement (273). Then one `update_xy` with the
  cosine of the start latitude (279, 776-869).
- **Petterssen correction** (299, 664-774) only if the last local step has the length of the interval. That holds for an arm of 300 s that stays in the layer or leaves it in
  its only step, and for a particle that started above `h`. The second wind belongs to the end time and the reached place and height. The correction is half of
  the difference from the wind of the last local step, in x, y (cosine of the new latitude) and z, with the mirror at the ground.
- **Carried:** place, `turbvel`, `icbt` and the proposal `idt`. A step above the layer leaves its own length there. So an original arm with `mintime` = step starts the next
  interval in the layer with `min(rest of the interval before, ...)`. The registered arm is a **fixed** step, so each interval starts with the step of the arm (declared; the
  driver of the original sets `idt` to it before each interval).

## Design

**The run.** A diagnostic mode of the forward driver, chosen by an explicit call with one of the nine arms. It exists only in tests and with the Cargo feature
`timestep-diagnostic-630`, which no default, release or workflow build has. Without it a program holds neither the code nor an option for it. Its results
carry the name of the route and of the arm. Owner of the removal is #685, when #630 is decided.

**One interval.** All dispatches stand in the command encoder of the production step:

1. For each local step `k`: the unchanged production sampling (`TurbulenceSampling::encode`: layer samples, density, wind, gate) at the present height, a second unchanged wind
   sample, a pass for lanes above `h`, the turbulence kernel, and a pass that advances the sums and the height.
2. The production transport. Its predictor gets the summed displacement as a mean velocity over 300 s, and the turned sum of the pair as the turbulent
   one. Its corrector gets either the second wind (corrected intervals) or the first one again.
3. A closing pass checks the accounts of each lane and restores the state. Then the production operators follow as always.

Repeated sampling gives the values of 11.2, because x, y and time are those of the interval start. The step above the layer is the one of the production gate with the time that is left as its
length. In a fixed arm this time is equal for all lanes of a local step.

**One owner for each formula.** The turbulence kernel, Hanna profiles, samplers, gate, tropopause column, step above the layer, direction, mirror, scales and second wind are the production texts. The
kernel gets named replacements in its text for more than four substeps and the address of the numbers, as in the earlier route; another text of production stops the build of the pipeline. New is only the bookkeeping of
11.2: the sums, the order of turbulence and mean wind, the exit and the condition of the correction.

**Accounts.** Each lane has a record with its time in the layer and above it, local steps, substeps and a progress value. A pass takes a lane only with the progress value of the pass before. Anything else, a value
that is not finite, a refused sample and an interval that does not end at 300 s put the fatal word of the run status, and the production step fails.

**Bounded work.** A local step is a dispatch of its own, so the longest loop of a shader is 20 substeps. At most 30 local steps fill an interval. That stays far from the limit of Lavapipe (65,535 rounds), from the
watchdog of Windows and from the 11 storage buffers of a stage. Nothing has to be split further.

| Alternative | Why not |
| --- | --- |
| One kernel with all local steps and the weather fields in it | Needs more than the 11 storage buffers, the registers of DX12 and a second copy of four samplers |
| Change the time step of the corpus run | Forbidden by the registration: it changes release, output and exchange times |
| Own samplers for the local steps | A second owner for the same values. The production samplers give the same at each height |
| An independent driver | Repeats release, ledger, status and weather stream |
| Put the arms into the production kernel | Changes bytes and pipelines of production, and #630 forbids an adaptive production scheduler |
| A parameter in the public call of the transport | Every caller of production would carry it |

**Random numbers.** Process `4 * 2^64` of the [logical address](../logical-particle-identity.md), with arm, interval, local step and logical identity; the formula is in the registration. The term of the arm is necessary because the corpus
gives all arms of a case the same key, and the comparison treats them as independent. Slot, cohort and partition have no influence.

## Which pair moves the particle

This order is an open obligation of #630 for production: in the registered comparison of [#650](https://github.com/Grodahn/flexpart-gpu/pull/855) the horizontal displacement of production met the original in 0 of 144 steps in the layer.

| | 11.2 | Loop of the arms | Production |
| --- | --- | --- | --- |
| New pair | `turbulence_pbl` in step 3, before the sums (`advance_mod.f90:552-612`) | Production kernel, a pass before the sums (`encode_turbulence`, then stage Advance of `diagnostic_local_steps.wgsl`) | Production kernel, **after** the transport |
| Displacement of a local step | New pair times `dt`, added along and across | The same, from the state that the kernel has just written | Pair at the start of the step times 300 s, in the predictor |
| Turn into the grid | Once, with the summed mean displacement (273) | The same | With the mean wind of the start |
| First step after a release | The released pair is only the memory of the first new pair | The same | The released pair moves the particle |

So the loop follows 11.2. The test `test_local_steps_move_with_the_new_pair` counts it with the registered bound of the displacement in all intervals that start in the layer, once with this order and once with the
pair before each local step. The rule was written before its first run: the first has to meet the bound in all intervals, the second has to miss it in every arm.

| Order, intervals that start in the layer | Baseline | A | B | C | D | H300 | H60 | H20 | M60 | All |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| New pair (loop of the arms), met | 76 | 76 | 77 | 77 | 77 | 76 | 77 | 76 | 73 | **685 of 685** |
| Pair before the step (order of production), met | 0 | 0 | 0 | 0 | 1 | 0 | 0 | 0 | 0 | **1 of 685** |

WARP and the MX150 give the same counts. The second proof uses unchanged production: if the arm Baseline has the other three rules of production but the new pair, it differs from production in the horizontal displacement only (up to 8,263
times the bound). Height, pair and `w/sigw` stay within 0.01 of their bounds.

- **This proves** that the loop has the order of 11.2, and that this order with the unchanged production kernels gives the horizontal displacement of the original within the registered bound, in every arm.
- **This does not prove** anything about the production route. It still moves a particle with the pair from before the step, in every turbulent run, and the obligation of #630 stays open for it. It does not show the effect on an ensemble either.
- A repair of production needs more than the pair: without the second wind at the reached height (`second_wind` below) the displacement still misses by up to 6,621 times the bound, if the mean wind changes with height or time.

## Differences between production and 11.2

They are known rules of production and **not changed** here. The arm `Baseline` (300 s, four substeps) follows 11.2 and therefore does not equal production.

| Rule | 11.2 | Production | Exchanged in the proof |
| --- | --- | --- | --- |
| Pair | Moves with the new pair | Moves with the pair from before the step | `pair` |
| Mean vertical wind | After the turbulence; the exit is decided then | Before the turbulence, with its correction; decides the exit and the height of the profile | `vertical_wind` |
| Second wind | At the height after turbulence and wind | At the height that the mean wind alone reaches | `second_wind` |
| Ground | Mirror below `h` | A particle of the layer ends at zero | `ground` |

Without influence in a 300 s arm that stays in the layer, and therefore only recorded:

- 11.2 makes a step above the layer in the rest of an interval. Production has one local step, so no rest exists.
- Production interpolates in another order (height before time). That changes the rounding only.
- The direction of the pair belongs to the wind of the start in production and to the sum in 11.2. Both agree for one local step.

## Results

Evidence level: unmodified original `advance` with prescribed fields and numbers against the forward driver on two adapters, and complete runs of the candidate alone. **No** ensemble, no comparison of
arms and no parity claim. Files: [`device/`](../../fixtures/turbulence/timestep-local-steps-630-v1/device/); `python scripts/turbulence/timestep_local.py check` repeats every verdict below without a GPU.

**Original.** 864 intervals with 5,249 local steps: six cases, nine arms, eight particles, two intervals ([`report.json`](../../fixtures/turbulence/timestep-local-steps-630-v1/report.json)).

**Candidate against the original.** All rows are inside the registered bounds, and no exact rule is broken. Largest deviation as a part of its bound:

| Quantity | Rows | WARP | MX150 |
| --- | ---: | ---: | ---: |
| Displacement east, interval | 864 | 0.541 | 0.541 |
| Displacement north, interval | 864 | 0.110 | 0.111 |
| Height, interval | 864 | 0.011 | 0.007 |
| Height, earlier local steps | 4,564 | 0.011 | 0.007 |
| Pair along, intervals and local steps | 6,113 | 0.006 | 0.024 |
| Pair across, intervals and local steps | 6,113 | 0.005 | 0.004 |
| `w/sigw`, intervals and local steps | 5,760 | 0.006 | 0.007 |

The horizontal displacement is the difference of two stored places, divided by 300 s. The resolution of a binary32 place is most of its deviation.

**Wrong rules.** Each of the eleven misses a bound by more than the registered factor 10 (table: multiple of the bound). For `start_density` the test uses three arms instead of one since its first run, where it missed by
10.5 in arm C: an addition to the negative control, not to a bound.

| Rule | WARP | MX150 |
| --- | ---: | ---: |
| `always_corrected` | 771 | 771 |
| `complete_interval_above` | 4,007 | 4,007 |
| `last_wind_direction` | 16 | 16 |
| `never_corrected` | 1,040 | 1,040 |
| `no_ground_mirror` | 13,215 | 13,215 |
| `no_remaining_time` | 8,408 | 8,408 |
| `pair_before_update` | 7,142 | 7,142 |
| `return_to_layer` | 2,992 | 2,992 |
| `start_density` | 29 | 29 |
| `start_profile` | 2,762 | 2,762 |
| `start_wind` | 2,825 | 2,825 |

**Baseline and production.** With production's own random numbers, the exchange of the four rules `pair`, `vertical_wind`, `second_wind` and `ground` makes the arm equal to the unmodified production step in all 96 intervals of the
six cases (largest deviation 0.015 on WARP and 0.010 on the MX150). So these four are the whole difference in these cases. The equality is one within rounding, not of bits: production interpolates in another order, and the arm moves the particle with a mean velocity. Without any one of them the two differ by
more than 6,000 times a bound. The first rule is the one that the horizontal comparison of #650 found.

**Random numbers.** In every arm the device draws what the host calculates at the registered address. Numbers of another arm fail, and another order of the slots gives equal bytes.

**Fail closed.** 19 faults end the step: each skipped pass, skipped samplers, values that are not finite, a missing tropopause, and a result that nobody took. Another interval, a fixed X scale, deposition and an arm that is
not registered are refused before the first step.

**Complete runs.** Each of the three R2 cases ran 3,600 s with each of the nine arms on both adapters, with one realization of 1,000, 500 and 1,000 particles. All time accounts are closed, the ledger accepts every step, and a second series has equal bytes.

- **No particle left the layer in these runs.** The weather of the cases is uniform, and the kernel mirrors at `h`. So they say nothing about the step above the layer. Only the rows above do.
- The runs are of commit `0e9115d6` (MX150) and `9fd929fc` (WARP), whose programs have the same sources of the run. After the merge of main with #854 one more series on the MX150 gave the same bytes, apart from the identity of the program.
- Time of one run on the MX150, without the weather (0.6 s) and with the readbacks of each interval, over 54 runs: 77 to 94 ms for one local step in an interval, 90 to 118 ms for H300, 110 to 130 ms for C, 135 to 155 ms for H60 and M60, 159 to 175 ms for D, 252 to 280 ms
  for H20. The first run of the series took 259 ms. This is no throughput: the dispatches are almost empty.

**Production unchanged.** The canonical `corpus-run` of `d9bc6113` and of this branch (`9fd929fc`, without the feature) gave the same values for all three cases on WARP and the MX150: particles, ledger, plan and receipt. Only the revision and the hashes of
program and sources differ.

## Limits

- The steps above the layer have the production address, which has no arm. Two arms of a case therefore use equal numbers for their steps above the layer. The comparison has to count that or give each arm a key of its own.
- No sorting, compaction, separated validation kernels, deposition, deterministic or backward run with an arm. The call refuses the first ones, and the backward driver has no such call. Production refuses settling velocities.
- The adaptive proposal of 11.2 (555-572) is not here. It needs a length for each lane in the production gate and up to 300 rounds for an interval.
- The device comparison is for the texts that `production_sha256` in each report names. After a change `check` prints a note, and the device tests have to be repeated before the arms are used.
- Lavapipe did not run these tests. No CI job runs them; CI checks the stored reports.

## Repeat

```sh
FLEXPART_GPU_LOCAL_STEPS_REPORT=<folder> cargo test --release --locked --lib local_step -- --include-ignored --nocapture --test-threads=1
python scripts/turbulence/timestep_local.py device mx150 <folder>          # or warp
cargo build --release --locked --features eccodes,timestep-diagnostic-630 --bin corpus-run
target/release/corpus-run --case PBL-STABLE-004-R2 --seed-index 0 --out-dir <folder> --timestep-diagnostic-630 H60
python scripts/turbulence/timestep_local.py runs mx150 <first folder> <second folder>
```

Each run writes `<folder>/<case>/<arm>/seed_NNN.json` (schema `flexpart-gpu.timestep-local-run.v1`) with program, adapter, dataset, key, and for the times 300 to 3,600 s the height, mass, mixing height, elapsed
time, time above the layer, local steps and substeps of each particle in the order of the logical identity.
