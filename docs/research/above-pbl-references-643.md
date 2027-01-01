# Original transport above the boundary layer (#643)

Reference work for [#643](https://github.com/Grodahn/flexpart-gpu/issues/643): what the pinned original does above
the mixing height, and which state a particle carries out of the boundary layer and back. The candidate has its own
[report](above-layer-transport-643.md). This document gives no device result and no parity verdict.

- **Reference.** FLEXPART 11.2, commit `d511c8cf8877a7fd1e57c48308706d0930687a62`, environment
  `resolute-eccodes-2.34.1`, `eta=no`, unmodified routines.
- **Registration.** [`registration.json`](../../fixtures/turbulence/above-pbl-643-v1/registration.json), committed
  in `5ab58d75` before the first original run. It holds the cases, the expectations and the rules for the later
  candidate. The [driver](../../scripts/turbulence/above_pbl_oracle.f90) needed two technical corrections before its first
  complete run (`8b228a65`). The registration did not change.
- **Evidence.** [Original rows](../../fixtures/turbulence/above-pbl-643-v1/output.txt) from two byte-equal runs,
  [receipt](../../fixtures/turbulence/above-pbl-643-v1/oracle.json),
  [report](../../fixtures/turbulence/above-pbl-643-v1/report.json).

## Rule of the original

`turbulence_mod.f90:187-227`, called from `advance_mod.f90:351-447`. `dt` is the remaining time of the synchronization
interval, `r1` to `r3` are the next normal numbers, `d_trop = 50`, `d_strat = 0.1` (m2/s).

| Branch | Condition | `ux`, `vy` | `wp` | Numbers |
| --- | --- | --- | --- | --- |
| Troposphere | `z < tropopause` | `r1`, `r2` times `sqrt(2 d_trop/dt)` | 0 | 2 |
| Transition | `z < tropopause + 1000 m` | `r1`, `r2` times `sqrt(2 d_trop/dt (1-weight))` | `r3 sqrt(2 d_strat/dt weight) + d_strat/1000` | 3 |
| Stratosphere | otherwise | 0 | `r1 sqrt(2 d_strat/dt)` | 1 |

`weight = (z - tropopause)/1000`. Both edges belong to the upper branch. The mixture is one of variances, not of
velocities. The drift `d_strat/1000 = 1e-4 m/s` exists only in the transition band.

## Results

| Section | Rows | Result |
| --- | --- | --- |
| `turbulence_above_pbl` alone | 576 | A binary32 replay of the rule gives all 1728 velocities with equal bits. |
| Tropopause value that `advance` reads | 40 | All rows: grid point `int(x), int(y)` of the first memory field. |
| `advance` over exits and re-entries | 1116 intervals | Every registered expectation is met. 46 exits happen inside an interval. |

All ten registered wrong rules, for example no drift or a mixture of velocities, are rejected by the candidate rules.

Findings that the implementation needs:

1. **The state survives.** `turb_u`, `turb_v`, `w/sigw` and the sign state have the same bits before and after each
   step above the layer. Both signs were carried through all three branches. The first local step after the
   re-entry uses the carried sign: two lanes that differ only in it separate there.
2. **The tropopause is not interpolated**, in space or in time (`interpol_mod.f90:146-147,1148`). Nearest point, bilinear
   weights, the second memory field and time interpolation are all rejected. The rule for the mixing height differs.
   This is the sampling input for [#651](https://github.com/Grodahn/flexpart-gpu/issues/651), which owns the producer.
3. **The step above the layer writes the local step proposal.** `idt` becomes the remaining time of the interval. The
   next local step in the layer starts with it. In all adaptive cases here the first step after a re-entry is
   therefore 300 s long. This couples #643 to the step rule of [#630](https://github.com/Grodahn/flexpart-gpu/issues/630).
4. **Below the ground** the step ends at `min(h - 1e-9, -z)` (`advance_mod.f90:447`). A particle that would be reflected above the
   mixing height is placed at it. The rows end at 400, 700 and 800 m with `h = 800 m`.
5. **Backward in time** the direction factor also mirrors the constant drift of the transition band.

## Rules for the candidate

They stand in `candidate_rules` of the registration. Most are the #62 rules. Three are registered separately:

- The vertical velocity has the absolute tolerance 1e-6 m/s. The #62 value of 1e-4 m/s equals the drift and would hide it.
- One binary32 step below the upper edge, the horizontal velocity is compared as a variance.
- Heights are compared as the displacement of the step, not as the height.

A missing tropopause fails closed. The turbulent state has no tolerance.

## Limits and open work

- Synthetic constant fields, one thread, no nests, no settling, no mesoscale turbulence, `CBLFLAG=0`. The low tropopause of two
  cases is synthetic. No real tropopause field was read.
- The random numbers are prescribed. The random address of the candidate is in the [report of the implementation](above-layer-transport-643.md#random-numbers).
- The adaptive rows can be compared only after #630. Rows with a fixed local step can be compared before.
- #643 stays open: the kernel, the driver composition and the device evidence need #642 and #651.

## Repeat

Offline, no Docker: `python scripts/turbulence/test_above_pbl.py`. The oracle gate runs the original again
([`gate_oracle.py`](../../scripts/gate_oracle.py), group `above-pbl`). New record, with the
[verified build](../reference-environment.md#build-and-execution):

```bash
python scripts/oracle_routine_probe.py view --build-status target/oracle-11.2/build-status.json --output target/above-pbl/view
python scripts/oracle_routine_probe.py run --view target/above-pbl/view --output target/above-pbl/run-1 -- bash /workspace/flexpart-gpu/scripts/turbulence/above_pbl_oracle.sh
python scripts/oracle_routine_probe.py run --view target/above-pbl/view --output target/above-pbl/run-2 -- bash /workspace/flexpart-gpu/scripts/turbulence/above_pbl_oracle.sh
python scripts/turbulence/above_pbl.py record --view target/above-pbl/view target/above-pbl/run-1 target/above-pbl/run-2
python scripts/turbulence/above_pbl.py report
```
