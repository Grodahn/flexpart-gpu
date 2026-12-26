# Europe, 48 hours, 50 million particles: protocol (#613)

**Status: prepared, not run.** There is no measurement in this file. The run needs the dataset of
[#611](https://github.com/Grodahn/flexpart-gpu/issues/611) and the runner of
[#612](https://github.com/Grodahn/flexpart-gpu/issues/612). All choices below were fixed before the first run.

This is a deterministic engineering run on one laptop. The ledger proves the mass balance, not single
trajectories. It is no parity claim and no acceptance of #116, #154 or #163.

## Workload

[`europe-48h-50m-613-v1.json`](../../fixtures/scale/europe-48h-50m-613-v1.json) owns all values. SHA-256
`f1cfa4cf21d21c67877dfa472e2b9b1e02a7dc20b4b3dee613e47cadd056adfc`.

| Item | Value | Reason |
| --- | --- | --- |
| Period | 2018-12-20 00:00 to 2018-12-22 00:00 UTC, 192 steps of 900 s | first 48 h of the 21 days of #611 |
| Weather | 281 x 169 columns, 137 levels, 17 analyses for one pass, native GRIB | complete Europe domain |
| Particles | 50,000,000, all released at the start | target of the issue |
| Mass | 5,000,000 kg, 0.1 kg for each particle | same particle mass as the spread run of [V3](integrated-transport-v3.md) |
| Release | box 20° W to 25° E, 35° to 65° N, 50 to 9,000 m above ground, seed 3 | see below |
| Physics and output | resolved winds only, ledger of every step, no particle output | as stage B |

**Why this box:**

- A point release hides the cost of the wind sampling: in V3 the spread population needed 32 times as much for each living particle.
- Heights and seed are those of V3, so the cost for each particle can be compared.
- The box ends 20° before the eastern edge, because the mean wind in this season blows to the east. The other margins are 5° to 7°.
- The shortest way out is 235 km. A particle needs 261 m/s to leave in the first step.
- Nobody has looked at the winds of this period. How many particles leave is a result.

## Limits

| Limit | Value | Evidence |
| --- | --- | --- |
| Device memory | 2 GiB, 20 % of it reserve | The MX150 has 2,048 MiB. In [#572](weather-cache-572.md) the allocator reserved up to 142 MB and the process used up to 168 MB more than the plan. The reserve is 429 MB. |
| Host memory | 12 GB, 1.2 GB of it reserve; 14 GB must be free at the start | One analysis needs about 288 MB on the host (59.5 MB in stage B, times the columns). The complete cache needs 4.9 GB. |
| Time of a process | 4 h | More than three times the estimate below |
| Time without a new bracket | 10 min | A bracket of the estimate takes less than 10 s |

The runner itself stops when it exceeds a memory budget. A process that is stopped or fails gives no result.

## Estimate before the run

**Calculated, not measured.** From the memory model of [#575](../cohort-planning.md), 1.05 s for a native analysis of stage B
times the columns (5.1 s), 1.5 ms for a step without particles and 100 to 170 ns for a dispatched particle-step.
The plan in the receipt replaces these numbers.

| Analyses in the cache | Particles in a batch | Batches | Preparations | Weather | Model time |
| ---: | ---: | ---: | ---: | ---: | ---: |
| **0** | 1.76 million | 29 | 493 | 42 min | 58 to 69 min |
| 4 | 1.24 million | 41 | 537 | 46 min | 62 to 73 min |
| 8 | 0.73 million | 69 | 629 | 53 min | 70 to 81 min |
| **17** | 0.08 million | 591 | 17 | 1.4 min | 21 to 32 min |

- **A partial cache should lose:** at the same device budget it takes memory from the particles. The additional batches prepare
  more analyses than the cache saves. So only the arms `uncached` and `cached` (17 of 17) run.
- The cached arm is close to the limit. The rounding of allocator blocks can exceed the budget. Then the arm has no
  result, and its budget is not raised.

## Procedure

1. Check that #611 and #612 are complete, and that driver, build, ecCodes 2.34.1, power supply and free memory are as planned.
2. Take `Target/gpu-measurement.lock`. No build, download or preparation runs beside the campaign.
3. Run the runner's plan mode for both arms and keep the plans.
4. Run `uncached` once. This is the baseline. No smaller run replaces it.
5. Run `cached` once. If the first process of an arm took less than 90 min, repeat both arms once in the opposite order.
6. Sample the device memory of the process from outside. The receipt has only the allocator.
7. Measure the device time of the wind sampling with the pass probe of [#472](m1-step-cost-472-v1.md) in a separate diagnostic
   process. The receipt does not contain it. Its time is no campaign time.

If the plan mode or the first brackets show that the reserve is too small, a larger reserve is allowed as a new version of the
campaign file. The population, release, period and budgets stay. A failed run is kept with its first cause.

```text
python scripts/scale/europe_scale.py check
python scripts/scale/europe_scale.py workload uncached <workload.json> --dataset-sha256 <identity of #611>
python scripts/scale/europe_scale.py report <report.json> <run folder>... --dataset-sha256 <identity of #611>
```

The command of the runner itself belongs to #612.

## Acceptance of a process

`report` fails unless all of this is true:

- the receipt is confirmed and has exactly this simulation, dataset identity and one of the two resource sets;
- the cohorts cover each of the 50,000,000 particles once, and every planned batch has 193 steps;
- the ledger has all 193 boundaries and the SHA-256 of the receipt, and all masses are finite whole numbers of particles;
- all particles are released at the start, and living and exited particles add up to 50,000,000 at every boundary, without a tolerance;
- no other sink has mass, and receipt and ledger give the same active particle-steps;
- all processes have the same ledger, program and adapter.

## Interpretation, fixed in advance

| Statement | Condition |
| --- | --- |
| The load was sustained | At least 50 % of the dispatched particle-steps are active. Otherwise #614 needs a separate stress case. |
| A part is a bottleneck | At least 20 % of the model time of the faster arm |
| The cache changes the time | Two processes for each arm, separate ranges, at least 10 % difference |
| #573 (asynchronous preparation) is useful before #614 | Weather preparation is a bottleneck in the faster arm |
| #167 (persistent cache) is useful before #614 | The same, and most of it is repeated reading and decoding of the same analyses |

Reference for the cost of a particle: 10.0 s transport of the sequential stage B run in #572 with 96.0 million dispatched and 65.8 million
active particle-steps. That is 105 and 153 ns.
