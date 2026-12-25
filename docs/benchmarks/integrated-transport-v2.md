# Integrated transport benchmark V2, after #505, #510, #486, #509 and #511

Joint baseline of 2026-12-25 ([#535](https://github.com/Grodahn/flexpart-gpu/issues/535)). It repeats the [first benchmark](integrated-transport-v1.md) (V1) with the same two workloads, machine, driver and prepared data. The receipts of V1 are unchanged.

| Level | Commit | Use |
| --- | --- | --- |
| **V1** | `bbc9366` | Historical receipts, not measured again |
| **Before** | `b92e862` | Last `main` commit before the five changes, measured again in alternation |
| **Now** | `dce13da` | `main` with all five changes, #530 and the clean-up of #522 to #528 |

This is deterministic advection on one laptop. It is no parity claim, no operational guarantee and no registered result. Particle positions are written in one of the two output modes, concentrations in none.

## Result

- **Real ERA5 weather, 24 h, 1,000,000 particles: 13.7 s instead of 29.3 s.** With 100,000 particles it is 10.7 s instead of 21.6 s.
- **A step with 1,000,000 particles needs 22.4 ms on the GPU instead of 73.1 ms.** 69 % of the former device time is gone. The particles are bit-identical.
- **At 1,000,000 particles the GPU is now faster than the original with 6 threads** (1.4 times). At 100,000 particles it is still slower, about half as fast. With particle output it is slower than 6 threads at both sizes.
- **Host meteorology is the limit.** It takes 73 % of the model time at 1,000,000 particles and 94 % at 100,000.
- **One new fault was found, [#538](https://github.com/Grodahn/flexpart-gpu/issues/538).** A run whose particles are spread over the domain can end early. The fault is older than the five changes. It publishes no wrong result, but it blocks large, long runs.

Model time in seconds, median of 3 processes with minimum and maximum. A factor is original divided by GPU, so above 1 the GPU is faster.

| Workload | Particles | V1 | Before | Now | Original, 1 thread | Original, 6 threads |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| A, synthetic, 1 h, 12 steps | 100,000 | 0.293 | 0.289 | 0.216 (0.212 to 0.217) | 0.854, **3.9** | 0.425, **2.0** |
| A | 1,000,000 | 1.71 | 1.70 | 1.09 (1.08 to 1.10) | 6.68, **6.1** | 2.18, **2.0** |
| B, ERA5, 24 h, 96 steps, no particle output | 100,000 | 22.9 | 21.6 (21.3 to 21.6) | 10.7 (10.7 to 11.0) | 13.3 (13.3 to 13.6), **1.2** | 5.8 (5.6 to 6.3), **0.54** |
| B | 1,000,000 | 30.0 | 29.3 (29.1 to 30.2) | 13.7 (13.6 to 14.0) | 54.7 (54.4 to 58.4), **4.0** | 19.2 (18.7 to 20.1), **1.4** |
| B | 2,000,000 | | 36.0 (35.9 to 36.0) | 16.5 (16.4 to 16.6) | | |
| B, particle output every 30 min | 100,000 | 24.5 | 23.4 (23.3 to 23.6) | 13.4 (12.8 to 13.7) | 13.9 (13.7 to 13.9), **1.0** | 6.0 (6.0 to 6.1), **0.45** |
| B, particle output every 30 min | 1,000,000 | 51.5 | 49.6 (49.5 to 50.0) | 35.7 (35.1 to 37.8) | 65.5 (65.4 to 67.7), **1.8** | 25.0 (24.9 to 26.4), **0.70** |

- For A, "Before" comes from a second series that alternates only the two GPU programs. In it the current program needs 0.216 and 1.22 s, so the direct factor is **1.3 to 1.4**. The 1.09 s of the table were measured next to the original.
- **The start of the GPU is not in these times.** Opening the device takes 0.39 s on both commits when GPU programs follow each other, and 0.44 to 1.14 s after a pause. In B the complete process takes 11.4 s at 100,000 and 14.4 s at 1,000,000 particles. In A at 100,000 particles the start makes the GPU slower than 6 threads: 0.67 against 0.43 s. At 1,000,000 particles they are equal (2.19 and 2.18 s).
- The original includes its process start but not the start of its container.

## Where the time goes

Workload B without particle output, seconds, medians of 3 processes:

| Part | Before, 100,000 | Now, 100,000 | Before, 1,000,000 | Now, 1,000,000 | Now, 2,000,000 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Reading and decoding of 9 analyses | 1.1 | 1.1 | 1.1 | 1.1 | 1.1 |
| Identity hash of the snapshots | 3.4 | 3.4 | 3.4 | 3.3 | 3.2 |
| Vertical geometry | 5.4 | 2.1 | 5.4 | 2.1 | 2.0 |
| Upload and encoding of U, V and W | 8.3 | 1.6 | 8.3 | 1.6 | 1.5 |
| Waiting for the preparation | 0.1 | 0.1 | 0.1 | 0.1 | 0.1 |
| Adoption of 8 brackets | 1.9 | 1.8 | 1.9 | 1.8 | 1.7 |
| **Meteorology** | **20.2** | **10.0** | **20.1** | **10.0** | **9.7** |
| **Transport**, with ledger readback and device wait | **1.25** | **0.54** | **8.9** | **3.6** | **6.7** |
| Particle-steps per transport second | 7.7 million | 17.6 million | 10.7 million | 27.0 million | 28.8 million |
| Particle-steps per model second | 0.44 million | 0.89 million | 3.3 million | 7.0 million | 11.6 million |

For the original with 1,000,000 particles the meteorology takes 4.6 s with 1 and 2.8 s with 6 threads, and the remaining time loop 49.5 and 15.8 s. It has no transport timer, so this comparison is approximate.

**With particle output** at 1,000,000 particles the run needs 9.8 s for meteorology, 19.5 s for transport with readback and 6.2 s for writing. The runner reads all particles back after every step in this mode, although it writes only every second one. That is a setting of `m1-scale-run` and not of the model.

### One step

Warm step of workload B in the first simulated hour. "Step" is the unmodified program. The other rows come from the build with timestamps. Host wait and device time overlap. Milliseconds, medians of 3 processes:

| | Before, 100,000 | Now, 100,000 | Before, 1,000,000 | Now, 1,000,000 |
| --- | ---: | ---: | ---: | ---: |
| **Step** with ledger readback | 16.4 | 10.1 | 86.5 | 35.0 |
| Moving the particles: query, sampling, predictor, corrector, eligibility | 2.6 | 2.1 | 24.1 | 19.9 |
| Mass audit, all passes | 1.7 | 0.5 | 16.6 | 2.3 |
| Two copies of all particles, with barriers | 1.0 | 0 | 9.8 | 0 |
| Publication of the accepted particles | 3.8 | 0 | 22.5 | 0 |
| **Device time** | **9.2** | **2.8** | **73.1** | **22.4** |
| Host wait beyond the device time | 4.8 | 4.7 | 8.4 | 8.2 |
| Buffer allocation on the host | 1.8 | 1.0 | 4.2 | 4.3 |
| Dispatches (9 on the current commit up to 10,000 particles) | 8 | 10 | 8 | 10 |
| Bytes copied on the device | 19.2 million | 1,568 | 192 million | 1,568 |

- The two additional dispatches are the exact sums of the audit. Both programs run one dispatch per pass.
- Of the 50.7 ms that are gone, the publication had 22.5, the audit 14.3, the copies 9.8 and the corrector 4.6 ms. The corrector now changes one record in place.
- Small steps have not become faster on the device: at 1,000 particles they take 0.35 instead of 0.30 ms, because the audit has a fixed part of about 0.2 ms. The step itself stays near 1.5 ms.
- At 100,000 particles a step takes 10 ms here, but 4.3 ms in the median of the complete 24 h runs. The changing clock of the laptop GPU probably explains it; this was not separated.

**Shares of the model time** at 1,000,000 particles over 24 h, calculated from 96 warm steps: moving the particles on the device 14 %, host wait beyond the device time 6 %, buffer allocation 3 %, mass audit 1.6 %. Measured: meteorology 73 %, complete transport 26 %.

## Scaling

Workload B without particle output, 24 h, 3 processes per value:

| Particles | Before, model | Now, model | Before, transport | Now, transport |
| ---: | ---: | ---: | ---: | ---: |
| 1,000 | 21.8 s | 10.2 s | 0.23 s | 0.22 s |
| 10,000 | 20.0 s | 10.4 s | 0.30 s | 0.35 s (0.23 to 0.42) |
| 100,000 | 21.6 s | 10.7 s | 1.25 s | 0.54 s |
| 1,000,000 | 29.3 s | 13.7 s | 8.9 s | 3.6 s |
| 2,000,000 | 36.0 s | 16.5 s | 16.4 s | 6.7 s |

At 10,000 particles and below the transport is dominated by about 2 ms per step that do not depend on the particles, and the two commits do not differ beyond the spread. From 1,000,000 to 2,000,000 the transport grows almost linearly.

## Memory

Sampled GPU peaks and exact host peaks of one complete 24 h run per value, MiB:

| Particles | Before, GPU dedicated + shared | Now, GPU dedicated + shared | Before, host working set | Now, host working set |
| ---: | ---: | ---: | ---: | ---: |
| 1,000 | 270 + 150 | 276 + 142 | 519 | 520 |
| 100,000 | 335 + 142 | 308 + 142 | 535 | 530 |
| 1,000,000 | 859 + 397 | 607 + 278 | 883 | 883 |
| 2,000,000 | 1,196 + 691 | 1,126 + 333 | 1,182 | 1,183 |
| 4,000,000 | | 1,444 + 278 | | 2,223 |

The peaks contain allocator reserve and driver copies, and the sampler can miss a short maximum. The timed runs show a similar host peak at 100,000 (536 MiB) and a higher one at 1,000,000 particles (1,011 MiB on both commits).

**Per particle**, two different numbers:

| | Before | Now |
| --- | ---: | ---: |
| Buffers that the program asks for (calculated from the recorded allocations) | 632 bytes | 442 bytes |
| of them: created once | 500 | 338 |
| of them: created again in every step | 132 | 104 |
| Growth of the sampled peak from 100,000 to 2,000,000 particles | 780 bytes | 560 bytes |

A particle record itself has 96 bytes. The current 442 bytes contain 144 bytes for the release (templates and sampling geometry) and 68 bytes for deposition fields, which this workload does not use.

**How many particles fit on this card?**

- **2,000,000 are safe for 24 h.** Three timed runs and one memory run completed, with at most 1,459 MiB in total.
- **3,000,000 and 4,000,000 ran, but are not called safe.** Each completed three times over one hour, 4,000,000 also once over 24 h (23.2 s). One of the runs with 4,000,000 reached 1,931 MiB of the 2,048 MiB on the card. The estimate before the run was 1,543 MiB in total, and the measured total was 2,143 to 2,758 MiB. The peak depends on the allocator and leaves no reserve.
- **10,000,000 stay blocked.** The buffers alone need 4.1 GiB (calculated).

No device was lost, Windows logged no driver reset, and no process was stopped by the memory guard.

## Scientific regression

| Check on the current commit, MX150 | Result |
| --- | --- |
| Input equivalence of A (#52) | `INPUT_EQUIVALENT` for this program |
| Final position, height and mass of A against the original, both sizes | all differences 0, original identical with 1 and 6 threads |
| Final particles of A, before and now, both sizes | byte-identical |
| Last particle file of B at 1,000, 100,000 and 1,000,000 particles | byte-identical in V1, before and now |
| 24 cases of #466, 2,304 particle-steps, two passes | bit-identical to the accepted run, so the [comparison with the original](m1-scale-466-v1.md#scientific-result-exploratory) still applies. It stays **EXPLORATORY** |
| Five M1 cases, 81,796 values | bit-identical to the accepted run of #446. This is an **unregistered regression** |

No tolerance, budget or physics was changed. The registered M1 acceptance is unchanged. A new registered run stays blocked until a maintainer accepts a new source binding.

### Many exits in a large population

Neither workload loses a particle, so they cannot show the ledger fault that #487 found. This additional workload can. One release box covers nearly the whole domain of B, from 50 to 9,000 m, with 0.1 kg per particle, on the same weather and production driver. The new mode `exits` of `m1-scale-run` counts the living particles without the ledger.

| Particles | Before | Now |
| ---: | --- | --- |
| 1,000 | accepted, ledger differs from the count in the last digits | accepted, ledger exact in all 96 steps |
| 100,000 | accepted, ledger 0.023 kg too low at the end (3,897.677 kg) | accepted, ledger exact (3,897.70006 kg) |
| 1,000,000 | **refused in step 1, mass balance not closed**, no report written | **accepted, ledger exact**, repeat bit-identical |

- 612,682 of 1,000,000 particles leave, spread over 95 of 96 steps. None returns, and no mass, release or species changes.
- The first 1,000 particles have the same track in every population. All their steps are bit-identical to the commit before the changes, and 634 of them leave.
- **This difference of the ledger is expected and no scientific difference.** #505 sums the stored binary32 masses exactly, and #509 compares with booked transfers. The particles at 1,000 and 100,000 are byte-identical on both commits.
- The original with the same box and number of particles, but its own random positions, keeps nearly the same share. Over all steps the difference is at most 2.5 standard errors of two independent samples, and 1.8 at the end.

### New fault: a crossing of less than 2^-25 of a cell

When a particle crosses a west or south cell edge by a tiny distance, the predictor or corrector stores the cell fraction 1.0. The next sample refuses it and the run ends with `code 1`. Both commits do this. In the box workload with 1,000,000 particles, **9 of 10 seeds ended before 24 h**, between step 7 and 64, or about one refusal per 45 steps. The table above uses the one seed (3) that completes. The frozen workloads A and B start in one point and do not meet the fault. [#538](https://github.com/Grodahn/flexpart-gpu/issues/538) has the cause and the proof. It is not repaired here.

## Answers

1. **What improved against V1?** B needs 47 % of its time at 100,000 and 46 % at 1,000,000 particles. A needs 74 and 64 %. The step at 1,000,000 particles went from 86.3 to 35.0 ms. A failed step now ends the run, and the mass ledger is exact.
2. **How much of the former GPU time is gone?** 69 % per step, at 100,000 and at 1,000,000 particles.
3. **What does the pure transport take?** 19.9 ms per step for 1,000,000 particles on the device. That is 89 % of the device time and was 33 % before.
4. **Shares of the model time at 1,000,000 particles?** Meteorology 73 %, mass audit 1.6 %, host wait beyond the device time 6 %. At 100,000 particles the meteorology has 94 %.
5. **Memory per particle?** 442 bytes requested (before 632), about 560 bytes in the sampled peak (before 780).
6. **How many particles fit safely?** 2,000,000. 4,000,000 completed without reserve.
7. **Against FLEXPART 11.2?** A: 3.9 to 6.1 times faster than 1 thread and 2.0 times faster than 6, without device start. B without particle output: 1.2 and 0.54 times at 100,000, 4.0 and 1.4 times at 1,000,000 particles.
8. **What limits now?** Preparing the weather on the host, about 1.1 s per analysis. The largest single part is the identity hash of the snapshots (3.3 s of 10.0 s). With particle output it is the readback of all particles.

## Roadmap

| Issue | Assessment |
| --- | --- |
| [#538](https://github.com/Grodahn/flexpart-gpu/issues/538) stored fraction 1.0 (new) | **First.** Without it spread populations of 1,000,000 particles do not finish a day reliably |
| [#167](https://github.com/Grodahn/flexpart-gpu/issues/167) meteorology cache | **Largest lever for speed.** Geometry, preparation and hash cost 7.0 of 13.7 s and repeat on the same weather. A cache still needs an identity, so its key must be cheaper than today's hash |
| [#309](https://github.com/Grodahn/flexpart-gpu/issues/309) host wait | Still open: 4.7 and 8.2 ms per step, unchanged by the five changes. It is now half of a step at 100,000 and a quarter at 1,000,000 particles, but only 6 % of the model time |
| [#156](https://github.com/Grodahn/flexpart-gpu/issues/156) buffer reuse | More relevant than in V1. Every step creates 104 bytes per particle again; that takes 12 % of a step at 1,000,000 particles. It is also the first test for #309, because new buffers are cleared and mapped outside the measured passes. That link is an assumption |
| [#162](https://github.com/Grodahn/flexpart-gpu/issues/162) particle layout | Later. The passes that it can improve have 89 % of the device time, but only 14 % of the model time. For memory, the 212 bytes for release and deposition are the larger part |
| [#163](https://github.com/Grodahn/flexpart-gpu/issues/163) cohorts | Not needed up to 2,000,000 particles, required for 10,000,000 on this card |
| [#405](https://github.com/Grodahn/flexpart-gpu/issues/405) vertical precision | A question of accuracy. Nothing here speaks for or against it |

## Longer simulations, calculated only

Nothing longer than 24 h was measured. The estimate assumes the domain, grid and 3-hourly weather of B, constant cost per analysis and step, and no particle that leaves. For 1,000,000 particles:

| | Per simulated day | 14 days | 21 days |
| --- | ---: | ---: | ---: |
| GPU, no particle output | 13.7 s | 3.2 min | 4.8 min |
| GPU, particle output every 30 min | 35.7 s | 8.3 min | 12.5 min |
| Original, 6 threads, no particle output | 19.2 s | 4.5 min | 6.7 min |

**The estimate does not hold for a spread population** until #538 is repaired: at about one refusal per 45 steps, such a run would not reach day 14. Turbulence, deposition, concentration output, other weather grids and the thermal limits of the laptop are not contained, and the numbers must not be scaled to them.

## Not measured

- 10,000,000 particles and the Europe workload of #116: BLOCKED, no safe admission on 2 GiB.
- The original with 2,000,000 particles, registered M1 runs, observations, other machines.
- Concentration output, turbulence and deposition.

## Method and limits

- Machine: Intel i7-9850H, 32 GB RAM, NVIDIA MX150 with 2 GiB (Vulkan, driver 582.42), Windows 11, balanced power plan on mains power. The original is the pristine 11.2 build (`d511c8cf`, `resolute-eccodes-2.34.1`) in Docker Desktop, started freshly for each run.
- Every arm has excluded warm-up runs. The order of the arms is reversed with every repetition. Both GPU programs, the original with 1 and with 6 threads ran in one campaign. The step cost of the two commits was measured one after the other.
- No other GPU program ran. Total processor load was 8 to 12 % in the median, including the measured programs. A foreign `cargo` process without a compiler ran for about 20 s during one run of the original with 1 thread. It is the slowest of its group (58.4 s) and was kept; the median does not depend on it.
- In A the time covers the first input byte to the last particle byte. In B it is the integration of `m1-scale-run`. In both, the original is timed as its complete executable on the container's own file system.
- Measured: times, dispatches, copies, created buffers, host peaks. Sampled: GPU memory. Calculated: bytes per particle, shares from warm steps, everything beyond 24 h.
- No timing run was discarded. The abandoned attempts at the workload with exits are listed in `campaign.json`.

## Receipts and reproduction

Everything is in [`fixtures/benchmarks/integrated-transport-v2/`](../../fixtures/benchmarks/integrated-transport-v2/): [`campaign.json`](../../fixtures/benchmarks/integrated-transport-v2/campaign.json) with programs, machine and load, `memory.json`, `paired/` for A and `scale/` for B. `python scripts/benchmarks/test_integrated_transport.py` derives the main numbers of this report from them. Raw data are in `Target/transport-baseline-2` under `FLEXPART_DATA_ROOT`.

The commands for A are in the [paired report](early-11.2-paired-v1.md#commands). For B, with `<now>` and `<before>` as frozen stages of the two commits:

```text
python scripts/scale/m1_scale.py stage fixtures/scale/m1-scale-b-v1.json <prepared> <m1-scale-run> <now>
python scripts/scale/m1_scale.py candidate <now>
python scripts/scale/m1_scale.py repeat <now> <accepted run of #466>
python scripts/scale/m1_scale_performance.py <now> <new directory> --before <before> --engines candidate before original-1 original-6 --particles 100000 1000000 --scopes ledger
python scripts/scale/m1_scale_performance.py <now> <new directory> --before <before> --engines candidate before original-1 original-6 --particles 100000 1000000 --scopes checkpoints
python scripts/scale/m1_scale_performance.py <now> <new directory> --before <before> --engines candidate before --particles 1000 10000 2000000 --scopes ledger
python scripts/scale/m1_scale_capacity.py <stage> <new directory> --particles 1000 10000 100000 1000000 2000000
python scripts/scale/m1_step_cost.py run <stage> <m1-scale-run> <probe build of #472> <campaign> --revision <commit> --particles 1000 10000 100000 1000000
python scripts/scale/m1_step_cost.py report <campaign> <new file>
python scripts/benchmarks/pass_times.py <campaign> <new file>
python scripts/benchmarks/buffer_allocations.py <campaign> <new file>
python scripts/benchmarks/process_memory.py <new file> -- <program and arguments>
python scripts/benchmarks/before_after.py <new directory> --before <old bench-canonical> --before-revision <commit> --after <bench-canonical> --after-revision <commit> --particles 1000000
python scripts/scale/m1_scale_exits.py <now> <m1-scale-run with the mode exits> <the same on the earlier commit> <new directory>
python scripts/corpus/m1_regression.py <accepted run of #446> <new directory>
```
