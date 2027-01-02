# Diagnostic route for the timestep comparison (#630)

Means for the [registered comparison](turbulence-timestep-630-registration.md) of adaptive and fixed
steps. FLEXPART 11.2 `d511c8cf8877a7fd1e57c48308706d0930687a62`, `eta=no`,
[resolute-eccodes-2.34.1](../reference-environment.md), CBLFLAG 0.

**Result.** One dispatch runs one outer interval of 300 s with its own local steps and substeps. All
1,350 local steps of the nine fixed arms follow the unmodified original with the same random numbers.
Time, substeps and random numbers are counted on the device.

**Not a result.** No ensemble ran and no arm was compared with another one. The timestep decision of
#630 is still **BLOCKED**, see [Open before the comparison](#open-before-the-comparison).

The profiles here are constant. [Local steps on canonical weather](timestep-local-steps-630.md) runs the same arms with the fields of the three R2
cases, a mean vertical wind, a density gradient and the step above the layer.

Evidence level: unmodified original `advance` with prescribed constant profiles, and the production
turbulence kernel text with a diagnostic loop, on a software adapter.

## The route

[`timestep_route.rs`](../../tests/support/timestep_route.rs) takes the text of the production kernel and
changes only the lines that it names. If the production text is different, it stops.
[`timestep_route.wgsl`](../../tests/support/timestep_route.wgsl) holds the added part.

| Prerequisite of #630 | How the route provides it |
| --- | --- |
| Outer and local interval | The outer interval is one dispatch. The kernel then takes steps of min(local step, remaining time) and evaluates the complete Hanna profile at the start of each one. |
| Inner Langevin substep | The unchanged production loop, with the duration local step / substeps |
| Common start state | The nine [#635](common-release-state-635.md) particles; the readback before the first dispatch must equal the declared records |
| Traceable random numbers | Philox counter `[(ID - 1) * blocks + block, local step, outer interval, 1]`. The trace holds the counter and both raw words of each number. |
| New numbers beyond four substeps | `ceil((2 + substeps) / 4)` blocks for each local step. The production kernel has only four vertical numbers and keeps this limit. |
| Common observation times | State and ledger after every outer interval, at 300, 600, ..., 3600 s in every arm |
| Time accounting | A ledger of each particle and interval: elapsed time, local steps, substeps, vertical numbers, status. An unfinished ledger is an error. |

The address depends only on the logical ID and the time position, not on the slot or cohort. Word 3 of
the counter keeps these numbers apart from production turbulence and release sampling. This is an address for the
diagnostic comparison, not a proposal for production.

## Evidence

The rules were committed before the first run:
[`registration.json`](../../fixtures/turbulence/timestep-route-630-v1/registration.json).

**Original.** A [driver](../../scripts/turbulence/timestep_route_oracle.f90) runs two intervals of all ten
arms. It needs no change of the original:

- With `ctl = 0` and `mintime` = local step, the original proposal `max(INT(bound*ctl), mintime)`
  (`advance_mod.f90:555-572`) is the fixed local step.
- The driver repeats `advance` from the same interval start with LSYNCTIME = the end of each used step. This
  shows every local step, also the adaptive ones.

Two independent links and runs gave equal files ([receipt](../../fixtures/turbulence/timestep-route-630-v1/oracle.json)).
Every interval adds up to 300 s. The adaptive arm takes 210 steps of 2 to 78 s in 18 intervals. It
carries its proposal over the end of the interval, also when the last step was shortened.

**Candidate.** [Device test](../../tests/turbulence_timestep_630.rs),
[report](../../fixtures/turbulence/timestep-route-630-v1/device-software-wgsl.json), Microsoft Basic Render
Driver, D3D12, `software_wgsl`.

| Check | Result |
| --- | --- |
| Each local step from the original state before it, same random numbers | 1,350 of 1,350 inside the registered #62 tolerance; largest share of it 0.35; equal signs |
| One dispatch for the interval against one dispatch for each local step | Equal bits, nine arms |
| Seven arms with at most four substeps against the unchanged production kernel, same counters, 12 intervals | Equal bits |
| Complete interval against the original | At most 2.2 mm and 3.2e-5 m/s; reported without a rule |
| Ledger and event trace, 12 intervals | No gap or overlap; one new number for each substep |
| Random words against the CPU Philox reference | Equal; no address and no word pair twice |
| Reversed slots, and two cohorts | Equal bits for each logical ID |
| Local step of 70 s | 70, 70, 70, 70 and 20 s |

Controls that must fail do fail: with the fourth number reused for all later substeps, all steps of the arms A and B leave the
tolerance. The audit rejects a missing step, a changed duration, and a repeated or wrong random
number.

## Open before the comparison

1. **Input equivalence ([#151](https://github.com/Grodahn/flexpart-gpu/issues/151)).** The three PBL cases still give
   `INPUT_EQUIVALENCE_NOT_DEMONSTRATED`. The registration stops formal scoring for this.
2. **Start state of the corpus releases.** #635 covers nine declared profiles and heights, not these releases.
   The forward production release within the boundary layer has the start velocity of 11.2 since
   [#650](release-initialization-650-handoff.md).
3. **Boundaries.** The margin for the fraction above the boundary layer needs
   [#62](https://github.com/Grodahn/flexpart-gpu/issues/62). The convective closure stays with
   [#63](https://github.com/Grodahn/flexpart-gpu/issues/63).

The route has constant profiles, no mean vertical wind and uniform density. The local refresh is
therefore the Hanna profile at the new height only. A comparison with real cases must also give the route
the level samples that the original refreshes in each local step
([chronology](turbulence-timestep-630.md#three-time-levels)). Few control steps contain a reflection;
[#62](pbl-vertical-boundaries-62.md) owns that evidence.

## Reproduce

```sh
python scripts/turbulence/timestep_route.py check      # stored evidence, no GPU
python scripts/turbulence/test_timestep_route.py
python scripts/gate_oracle.py --help                   # group timestep-route: fresh original
FLEXPART_GPU_SOFTWARE=1 cargo test --test turbulence_timestep_630 -- --nocapture
```

The device test writes `target/ci-gate/timestep-route-630/device.json`. It runs locally. The offline suite in
CI checks the stored report, and the technical gate repeats the original. After a change of the turbulence
kernels, `check` prints that the device test must be repeated.
