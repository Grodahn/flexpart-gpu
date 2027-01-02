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
