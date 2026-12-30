# Europe, 48 hours, 50 million particles (#613)

**Status: complete.** The run without a weather cache finished twice and both processes were accepted. The run with the
cache does not fit on this graphics card and has no result.

This is a deterministic engineering run on one laptop. The ledger proves the mass balance, not single
trajectories. It is no parity claim and no acceptance of #116, #154 or #163.

## Result

| 50,000,000 particles, 48 h, no cache | Process 1 | Process 2 |
| --- | ---: | ---: |
| **Complete process** | **2,474.4 s (41.2 min)** | **2,475.3 s** |
| Model time | 2,473.7 s | 2,474.0 s |
| Transport with ledger readback | 1,298.9 s (53 %) | 1,296.1 s (52 %) |
| Weather preparation, 493 analyses | 1,140.4 s (46 %) | 1,145.6 s (46 %) |
| Adoption, allocation, confirmation, other | 34.4 s (1 %) | 32.3 s (1 %) |

- **The ledgers of both processes are equal byte for byte** (`adc4cc70...`). All 193 boundaries close for every particle, without a tolerance.
- 29 batches of at most 1,756,555 particles, one after the other. The first estimate was 58 to 69 min. It used 5.1 s for an
  analysis, measured are 2.3 s.
- Download (#611) and flex_extract (5,050 s for all 171 analyses) are not part of these times.

### Particles

| Hours | 0 | 6 | 12 | 18 | 24 | 30 | 36 | 42 | 48 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Living, million | 50.0 | 50.0 | 49.9 | 48.7 | 46.5 | 43.5 | 40.1 | 37.0 | 34.1 |

- 34,114,836 particles stay, 15,885,164 leave over the sides. The first ones leave in the step that starts after 8.25 h.
- Active particle-steps: 8.60 of 9.60 billion (90 %). **The load was sustained** (limit 50 %).

### Throughput against stage B

| | Stage B, 1 million, 24 h ([#572](weather-cache-572.md), [#589](wind-sampling-589.md)) | Europe, 50 million, 48 h |
| --- | ---: | ---: |
| Transport for each dispatched particle-step | 105 ns | 135 ns |
| Transport for each active particle-step | 153 ns | 151 ns |
| Wind sampling for each active particle-step, device | 115 ns | 131 ns (one batch) |
| One weather preparation | about 1.0 s | 2.3 s, for 4.8 times the columns |
| Dispatched particle-steps for each transport second | 9.6 million | 7.4 million |

The dispatched value of stage B is lower because more of its slots were empty (69 % active). For a living particle the cost is about the same.

### Where the time goes

| Weather preparation, process 1 | Seconds | Share |
| --- | ---: | ---: |
| Read, verify, decode GRIB | 560.2 | 49 % |
| Upload, encode, submit | 211.9 | 19 % |
| Identity | 176.2 | 15 % |
| Geometry | 152.1 | 13 % |
| Wait for the device | 39.3 | 3 % |

476 of the 493 preparations repeat an analysis that an earlier batch has already prepared.

Device time of the first batch size (1,756,555 particles, 48 h) in one separate process with the timestamp probe. It is no campaign time:

| Pass | ms | Share |
| --- | ---: | ---: |
| **Wind sampling, both stages** | **39,546** | **86 %** |
| Predictor | 2,253 | 5 % |
| Particle query | 1,697 | 4 % |
| Corrector | 1,575 | 3 % |
| Mass audit, three passes | 731 | 2 % |
| Other passes and copies | 332 | 1 % |
| **Device time** | **46,134** | |

- **Synchronisation and readback are no bottleneck.** The transport stage is 0.5 s (1 %) longer than the device time. A batch reads 193
  ledger records of 1,568 bytes; the campaign made 5,597 ledger readbacks. The probe counted 423 host waits and 6.8 MB of readbacks for its one batch, with the weather.
- The graphics card was busy in about half of the samples. While the host prepares an analysis, the device has almost no work.

### Memory

| | Bytes, largest value | Kind |
| --- | ---: | --- |
| Plan, device | 1,717,986,784 | requested, calculated |
| Allocator, in use / reserved | 620,949,456 / 1,023,410,176 | 464 samples, one for each bracket |
| Process, dedicated / shared | 1,407,598,592 / 189,050,880 | sampled every 15 s from outside |
| Plan, host | 2,146,891,062 | calculated |
| Process, working set | 1,638,055,936 | exact peak |

Short peaks can be missed. The plan adds up the buffers of the release (509 MB for a full batch) and those of a weather preparation (393 MB).
Whether both exist at the same time was not examined.

### The arm with the cache

**Failed: out of device memory** in the first batch, after 12 of 9,456 brackets and 36 s. The process had 1.78 GB of dedicated memory, and the
allocator takes blocks of up to 256 MiB. The next block no longer fits on the 2 GiB card. A diagnosis with 169,434 particles in two batches
fails after the same bracket. As fixed before the run, the budget was not raised.

Smaller caches fit into the plan, but they take the memory from the particles. The batches come from the runner's plan mode, the
preparations are calculated:

| Analyses in the cache | 0 | 1 | 4 | 8 | 12 | 17 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Batches | 29 | 31 | 41 | 69 | 235 | 591 |
| Preparations | **493** | 497 | 537 | 629 | 1,187 | 17 |

So on this card no partial cache saves a preparation. The comparison of the ledgers with and without cache exists only
for stage B ([#612](../dataset-simulations.md#evidence)).

The program panicked and left no `failure.json`. The driver script saw the exit code. The runner should report such a failure itself.

## Bottlenecks and recommendation

The recommendations below record the #613 handoff. The current [#614 start conditions](europe-21d-50m-614.md#start-after-the-qualification) include the integrated Phase F gate.

The first two are about equally large:

1. **Weather preparation**, 46 % of the model time, almost only repeated work. Transport and preparation alternate.
2. **Wind sampling**, about 45 % of the model time (86 % of the transport, transferred from the one-batch probe).
   [#618](https://github.com/Grodahn/flexpart-gpu/issues/618) sorts the particles by cell. In stage B this saved 17 % of the
   transport and took 256 MiB more reserved memory. The effect on Europe is not known.
3. **Nothing else** reaches 20 % of the model time.

| Question | Answer |
| --- | --- |
| [#573](https://github.com/Grodahn/flexpart-gpu/issues/573), asynchronous preparation, before #614? | **Yes.** A bracket has 2.3 s of preparation and 2.8 s of transport. Both could overlap, and the plan already contains the memory of one loading analysis. The upper limit of the gain is the 19 min of preparation (46 %). It will be less, because the upload uses the device too. |
| [#167](https://github.com/Grodahn/flexpart-gpu/issues/167), persistent cache, before #614? | **No.** Reading and decoding is 49 % of the preparation. The condition fixed before the run (most of it) is just not met, and upload and device work would stay. Decide again after #573. |
| Cache of #572 for #614? | **No**, not on a card with 2 GiB. |
| Can #614 run now? | **Yes, but it is long:** about 4 to 6.5 h, see below. The recommended order is #573, then #614. |

**Estimate for 21 days, calculated, not measured:** 169 analyses in 29 batches are 4,901 preparations, or 3.1 h. The transport takes 0.9 to
3.1 h: the lower value if no particle were left after 48 h, the upper value if no further particle left. Only the weather part is
nearly certain. The time limit of 4 h for a process must therefore change in the declaration of #614.

**Load in #614:** a third of the particles has left after 48 h, and nothing replaces them. The 21 days will probably have a small active share. The issue
keeps the release of this campaign, so it tests duration, weather and stability. A sustained load needs a separate stress case.

**Worth a check before #614:** if release and weather buffers never coincide, the plan could use larger batches. Each batch less saves
17 preparations (39 s) here.

## Limits of this result

- One laptop, one period, one release, two processes. Two processes give a range, no statistics.
- Pass times, transfers and the memory error come from single diagnostic processes.
- It is not known whether the operating system had the weather files in memory.
- No turbulence, deposition or concentration output.

## Evidence

[`fixtures/scale/europe-48h-50m-613-v1`](../../fixtures/scale/europe-48h-50m-613-v1/):

| File | Content |
| --- | --- |
| `runs.zip` | Complete receipts and ledgers of both processes: plan, batches, step times, adapter, weather identities |
| `report.json` | Evaluation of these files by `europe_scale.py`. A test repeats it. |
| `diagnosis.json` | Dataset, program and machine identity, samples from outside, failed cache arm, cache plans, pass times |

Dataset `europe-21d`, SHA-256 `2fb54718feba3f3d7728735492228e866929f6a20ec695b3bef8a067ff5e5e0b`. All 171 files were verified before the start.
Program `5c02ceb8...`, built from `b3d106ea` for #612; its runner and library sources equal the merge `e60531d3`.
The lock was held during all runs, on mains power, and no sample saw a compiler. The analyses, planning and probe ran outside of the timed processes.

# Protocol

All choices below were fixed before the first run.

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

The runner is `m1-scale-run plan` and `simulate` with `WGPU_BACKEND=vulkan` ([commands](../dataset-simulations.md#commands)).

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
