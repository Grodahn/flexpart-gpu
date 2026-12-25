# Integrated transport benchmark after #471 to #476

> **Successor:** the [second benchmark](integrated-transport-v2.md) repeats both workloads after #505, #510, #486, #509 and #511, and is the current baseline. The numbers here stay as they were measured.

Joint baseline of 2026-12-24 for the paired synthetic workload of #199 and for stage B of #466 on real ERA5. Every new GPU result comes from one `main` commit, `bbc9366b121f93e4bbef943ba88e453abe89ddb7`, which contains #471, #472, #473, #475 and #476. Earlier receipts are unchanged.

This is deterministic advection on one laptop. It is no parity claim, no operational guarantee and no new scientific acceptance.

## Result

Model time in seconds, median of 3 runs with minimum and maximum. The factor is original divided by GPU, so above 1 the GPU is faster.

| Workload | Particles | GPU | Original, 1 thread | Original, 6 threads |
| --- | ---: | ---: | ---: | ---: |
| A, synthetic, 1 h, 12 steps | 100,000 | 0.293 (0.288 to 0.294) | 0.882 (0.860 to 0.883), **3.0** | 0.420 (0.412 to 0.429), **1.4** |
| A | 1,000,000 | 1.71 (1.70 to 1.76) | 6.99 (6.82 to 7.03), **4.1** | 2.29 (2.27 to 2.34), **1.3** |
| B, ERA5, 24 h, 96 steps, no particle output | 100,000 | 22.9 (21.5 to 23.3) | 13.0 (12.9 to 13.1), **0.57** | 5.7 (5.6 to 6.7), **0.25** |
| B | 1,000,000 | 30.0 (28.9 to 30.3) | 54.0 (53.2 to 54.0), **1.8** | 19.3 (19.0 to 20.0), **0.64** |

- **1,000,000 particles now run reliably here.** All 24 processes with this size and the current code completed, and Windows logged no driver reset.
- **On real data the GPU path is limited by host meteorology.** It takes about 21 s of every 24 h run, for any particle count.
- **The start of the GPU is not in these times.** Opening the device takes another 0.37 s in A and about 0.4 s in B, while the time of the original includes its process start. With it, A at 100,000 particles takes 0.66 s, which is slower than the original with 6 threads. At 1,000,000 particles it takes 2.09 s and stays slightly faster.

## Which numbers may be compared

| Series | Use |
| --- | --- |
| `early-11.2-diagnostics-v1` | Not comparable. The grids, start states and outputs of both programs differ. No ratio is taken from it. |
| `early-11.2-paired-v1` | Same workload A. Its GPU arm was measured again here, in alternation with the current code. |
| `m1-scale-466-v1` | Same workload B, runner and machine, other campaign. State before #471. The repeated original differs from it by at most 8 % in the median. |
| `transport-sampling-471` | Same workload B, runner and machine, other campaign. State directly after #471. |
| `m1-step-cost-472-v1` | Same step probe and data. Diagnosis only. |

## Speedup of the GPU path

**Workload A, direct comparison.** The program of the earlier campaign (`f0f9a7b`, before #471, rebuilt from source) and the current one ran in alternation, 3 measured runs each at 100,000 particles. The final particles are byte-identical.

| | Before #471 | Now | Factor |
| --- | ---: | ---: | ---: |
| Model time | 2.213 s (2.202 to 2.220) | 0.297 s (0.288 to 0.298) | **7.5** |
| 12 steps and the ledger | 2.080 s | 0.186 s | 11.2 |

The old program could not finish 1,000,000 particles, so there is no factor for that size.

**Workload B, across campaigns.** The old code was not run again at this size, because it had lost the device in two of seven runs.

| Without particle output | Before #471 (#466) | After #471 | Integrated |
| --- | ---: | ---: | ---: |
| 100,000 particles, model time | 988 s | 43.5 s | 22.9 s |
| 100,000 particles, transport | 944 s | 3.0 s | 1.2 s |
| 1,000,000 particles, model time | blocked by memory | 50.8 s | 30.0 s |
| 1,000,000 particles, transport | blocked by memory | 10.2 s | 9.0 s |

For 100,000 particles this is a factor of about 43 in model time.

## Where the time goes

Workload B, seconds, medians of 3 runs without particle output:

| Part | GPU, 100,000 | GPU, 1,000,000 | Original, 1 thread, 1,000,000 | Original, 6 threads, 1,000,000 |
| --- | ---: | ---: | ---: | ---: |
| Reading, decoding and identity of 9 analyses | 4.8 | 4.6 | | |
| Vertical geometry | 5.6 | 5.6 | | |
| Upload and encoding of U, V and W | 9.0 | 8.6 | | |
| Waiting for the preparation | 0.1 | 0.1 | | |
| Adoption of 8 brackets | 2.0 | 1.9 | | |
| **Meteorology** | **21.5** | **20.8** | 4.5 | 2.9 |
| **Transport**, with ledger readback and device wait | **1.2** | **9.0** | 48.9 | 16.0 |
| Active particle-steps per transport second | 7.9 million | 10.7 million | 2.0 million | 6.0 million |
| Active particle-steps per model second | 0.42 million | 3.2 million | 1.8 million | 5.0 million |
| Simulated seconds per model second | 3,780 | 2,880 | 1,600 | 4,470 |
| Complete process, original with container start | 23.7 | 30.8 | 58.1 | 23.3 |

The original has no transport timer. Its value is the time loop without field reading and particle files, so the comparison of this row is approximate.

Workload A at 1,000,000 particles: 12 steps 1.19 s, writing the particles 0.22 s, final readback 0.15 s, driver 0.08 s, preparation and adoption 0.05 s, reading 0.02 s. This is 10.1 million particle-steps per second of integration.

**With particle output every 30 min**, workload B, reported separately:

| Particles | GPU | Original, 1 thread | Original, 6 threads |
| ---: | ---: | ---: | ---: |
| 100,000 | 24.5 s (23.6 to 24.8) | 13.8 s | 6.0 s |
| 1,000,000 | 51.5 s (50.0 to 51.5) | 65.8 s | 25.7 s |

The runner reads all particles back after every step in this mode, although it writes only every second one. This explains most of the increase of the GPU time at 1,000,000 particles. It is a setting of `m1-scale-run`.

## Fixed cost and scaling of a step

Warm step of workload B with the ledger readback. "Step" is the unmodified program, the other columns come from the build with timestamps. Host wait and device time overlap and must not be added. Milliseconds, medians of 3 processes:

| Particles | Step | Device time | Host wait beyond the device time | Buffer allocation on the host |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 1.6 | 0.2 | 0.4 | 0.7 |
| 1,000 | 1.6 | 0.3 | 0.4 | 0.8 |
| 10,000 | 3.0 | 1.7 | 0.4 | 0.9 |
| 30,000 | 13.8 (9.9 to 13.8) | 3.2 | 5.8 | 1.9 |
| 100,000 | 17.6 (15.9 to 20.7) | 9.3 | 6.0 | 1.8 |
| 1,000,000 | 86.3 (85.4 to 87.4) | 72.3 | 9.9 | 4.7 |

- The cost that does not depend on the particles is **about 1.6 ms per step**. #472 measured about 200 ms.
- Between 10,000 and 30,000 particles the step gets slower by far more than its device work. The additional time is host wait after the device has finished. Its cause is not known. #309 owns it.
- The first step after a bracket change is slower: 17 to 40 ms instead of 1.8 ms in one 24 h warm-up run with 1,000 particles. Adoption itself costs 0.22 s per bracket.

**Device time by task**, one warm step:

| Task | 100,000 | 1,000,000 |
| --- | ---: | ---: |
| Two copies of the complete particle buffer, with barriers | 1.0 ms | 9.8 ms |
| Mass audit | 1.7 ms | 16.7 ms |
| Publication of the accepted particles | 3.9 ms | 21.6 ms |
| Sampling, predictor, corrector and guard | 2.6 ms | 24.1 ms |

So two thirds of the device time copy, check and publish the particle records, and one third moves the particles.

## Memory

Sampled peaks over 3 processes, first simulated hour of workload B, MiB:

| Particles | GPU dedicated | GPU shared | Host working set |
| ---: | ---: | ---: | ---: |
| 1 to 10,000 | 140 | 141 | 348 to 385 |
| 30,000 | 156 | 141 | 387 |
| 100,000 | 140 to 270 | 142 | 395 |
| 1,000,000 | 611 to 859 | 397 | 882 to 912 |
| 2,000,000, one run | 1,196 | 691 | 1,066 |

- The fixed part is about 280 MiB on the GPU and 0.4 GiB on the host. The six prepared wind fields are only 31 MiB of it (calculated). The rest was not separated.
- From 1,000,000 to 2,000,000 particles the GPU memory grows by 630 to 880 MiB. That is 660 to 920 bytes per particle, although a particle has only 96. The rest is staging copies, step state and allocator reserve, not separated here.
- Over complete 24 h the GPU peaks are 335 / 142 MiB at 100,000 and 859 / 397 MiB at 1,000,000 particles. The exact host peak is 535 and 1,010 MiB. The original needs 591 and 714 MiB.
- Workload A at 1,000,000 particles: 665 / 522 MiB, from only 3 samples, and 1,217 MiB on the host.

2,000,000 particles were probed for one hour only. A step took 165 to 183 ms, about twice the time of 1,000,000. This is no 24 h result.

## Scientific regression

| Check on the pinned commit, MX150 | Result |
| --- | --- |
| Input equivalence of workload A (#52) | `INPUT_EQUIVALENT` for this program |
| Final position, height and mass of A against the original, both sizes | all differences 0, original identical with 1 and 6 threads |
| 24 cases of #466, 2,304 particle-steps, two passes | bit-identical to the accepted run, so the [comparison with the original](m1-scale-466-v1.md#scientific-result-exploratory) still applies. It stays **EXPLORATORY** |
| Five M1 cases, 81,848 values | bit-identical to the accepted run of #446. This is an **unregistered regression** and no registered result |
| 15 device tests of #471, #473, #475, #476 and the forward driver | pass |

No tolerance, budget or physics was changed. A new registered M1 run stays blocked until a maintainer accepts a new binding.

## Answers

1. **Speedup against our earlier GPU path?** 7.5 in the direct comparison on A at 100,000 particles. About 43 on B at 100,000 particles, across campaigns.
2. **Against the original?** On A the GPU is 3.0 to 4.1 times faster than one thread and 1.3 to 1.4 times faster than six, without device start. On B it is slower at 100,000 particles. At 1,000,000 it is 1.8 times faster than one thread and still slower than six.
3. **Is 1,000,000 reliable?** Yes on this machine, for these workloads up to 24 h.
4. **Which fixed costs dominate?** Host meteorology with about 2.3 s per analysis. About half of it is avoidable: each snapshot is hashed three more times after its identity is known, about 10 s per run ([#486](https://github.com/Grodahn/flexpart-gpu/issues/486), calculated).
5. **How do memory and throughput scale?** Almost linearly from 100,000 particles on. Transport throughput rises only from 7.9 to 10.7 million particle-steps per second.
6. **Is #162 (particle layout) next?** Not yet. The layout affects most of the device time, but [#487](https://github.com/Grodahn/flexpart-gpu/issues/487) first has to decide how often a record is copied at all. #162 should then be measured on that result.
7. **#309, #163 and #167?**
   - **#309** stays relevant with a narrower question: the host wait of 6 to 10 ms from 30,000 particles on.
   - **#163** (cohorts) is not needed for 1,000,000 or 2,000,000 particles. For 10,000,000 it is required on this card: the measured growth gives about 6 to 9 GiB.
   - **#167** (cache) stays useful for repeated runs on the same weather. #486 comes first, because it helps every run.
8. **New issues?** Two: #486 and #487. Buffer reuse (#156) would save below 0.1 s per 24 h at small counts and at most 5 % of a step at 1,000,000 particles.

## Longer simulations, calculated only

Nothing longer than 24 h was measured. If the measured costs per analysis, bracket and step stay constant, 1,000,000 particles on the domain of B need about 28 s per simulated day: 6.5 min for 14 days and 10 min for 21 days. Not contained are particle or grid output, turbulence, deposition, a larger domain and thermal limits of the machine.

## Not measured

- 10,000,000 particles: 6 to 9 GiB expected on a card with 2 GiB, so no safe admission. The workload of #199 does not register this size either.
- Stage C of #466 (48 h, larger domain): its data are not on this machine and were not retrieved.
- Registered M1 runs, observations, other machines.

## Method and limits

- Machine: Intel i7-9850H, 32 GB RAM, NVIDIA MX150 with 2 GiB (Vulkan, driver 582.42), Windows 11. The original is the pristine 11.2 build (`d511c8cf`, `resolute-eccodes-2.34.1`) in Docker Desktop, started freshly for each run.
- Every arm has excluded warm-up runs, and the order of the arms changes with every repetition. In A the GPU warm-up uses its own driver in the same process.
- No build or other GPU program ran during the timings. Total processor load was 11 % in the median, including the measured programs. The laptop GPU changes its clock, which matters most for steps of a few milliseconds.
- In A the time covers the first input byte to the last particle byte. In B it is the integration of `m1-scale-run`. In both, the original is timed as its complete executable on the container's own file system.
- The step probe slows small steps and is used for shares only. Memory was sampled in separate runs without timing.
- Two auxiliary steps were repeated after errors of the driver script: a comparison against the wrong folder, and two memory runs with wrong arguments. No timing run was discarded.

## Receipts and reproduction

Everything is in [`fixtures/benchmarks/integrated-transport-v1/`](../../fixtures/benchmarks/integrated-transport-v1/): [`campaign.json`](../../fixtures/benchmarks/integrated-transport-v1/campaign.json) with programs, machine and load, `memory.json`, `paired/` for A with the #52 and #53 records, and `scale/` for B with regressions, timing, capacity and step cost. Raw data are in `Target/transport-baseline-1` under `FLEXPART_DATA_ROOT`.

The commands for A are in the [paired report](early-11.2-paired-v1.md#commands), without `--particles`. For B:

```text
python scripts/scale/m1_scale.py stage fixtures/scale/m1-scale-b-v1.json <prepared> <m1-scale-run> <run>
python scripts/scale/m1_scale.py candidate <run>
python scripts/scale/m1_scale.py repeat <run> <accepted run of #466>
python scripts/scale/m1_scale_performance.py <run> <new directory> --particles 100000 1000000 --scopes ledger
python scripts/scale/m1_scale_performance.py <run> <new directory> --particles 100000 1000000 --scopes checkpoints
python scripts/scale/m1_scale_capacity.py <run> <new directory> --particles 1 1000 10000 30000 100000 1000000
python scripts/scale/m1_step_cost.py run <run> <m1-scale-run> <probe build of #472> <campaign> --revision <commit> --particles 1 1000 100000 1000000
python scripts/benchmarks/pass_times.py <campaign> <new file>
python scripts/benchmarks/process_memory.py <new file> -- <program and arguments>
python scripts/benchmarks/before_after.py <new directory> --before <old bench-canonical> --before-revision <commit> --after <bench-canonical> --after-revision <commit>
python scripts/corpus/m1_regression.py <accepted run of #446> <new directory>
```
