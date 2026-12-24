# M1-SCALE stage B: paired transport and timing on real ERA5 (#466)

> **Successor:** the [integrated transport benchmark](integrated-transport-v1.md) repeats the timing after #471 to #476,
> now also with 1,000,000 particles. This report stays the record of the campaign before these changes.

Stage B compares the GPU forward driver with the original FLEXPART 11.2 on a Central European ERA5 domain over 24 h. This is evidence after M1. It changes nothing in the accepted M1 evidence, closes no part of #116 and claims no parity.

## Verdicts

| Part | Verdict |
| --- | --- |
| Scientific comparison B, 24 releases, 24 h | **EXPLORATORY**. No budget was registered before the runs, so there is no PASS. All 24 fates agree. The horizontal difference after 24 h has a median of 0.36 m and a maximum of 13.8 m. |
| Timing B, 100,000 particles, no particle output | **Measured**, 3 runs per engine. The GPU path is about 71 times slower than the original with one thread. |
| Timing B, 100,000 particles, particle output every 30 min | **Incomplete for the GPU path**: 1 of 3 runs. Two runs lost the device and one was cut off by a reboot. The original has its 3 runs. |
| Timing B, 1,000,000 particles | **BLOCKED for the GPU path** by memory. The original completed 3 runs per thread count. |
| Stage C, 1,000,000 particles, 48 h | **BLOCKED, not attempted**. The blocking memory use does not depend on the domain. C data were not retrieved. The frozen workload stays available. |

## Workload

- Workload: [`M1-SCALE-B-466-v1`](../../fixtures/scale/m1-scale-b-v1.json), frozen before the paired runs. 10°W to 20°E, 40°N to 60°N, 0.25°, 121 x 81 nodes, 137 levels, 138 interfaces.
- Time: 1994-10-23 18 UTC to 1994-10-24 18 UTC, step 900 s, analyses every 3 h without extrapolation.
- Science: 6 sites at 100, 1000, 3000 and 8000 m, one particle each. Timing: co-located particles at the ETEX site at 100 m. These are no independent spatial samples.
- Physics: advection only. Turbulence, convection, deposition and decay are off in both programs.
- Output interval: 1800 s, not 900 s. The original rejects an averaging time below two synchronisation intervals.
- Original: revision `d511c8cf8877a7fd1e57c48308706d0930687a62` in `resolute-eccodes-2.34.1`, `eta=no`. One thread for the science runs.
- Candidate: revision `418ebc2ce9dc0279d174d32b02508bab271c2f4e`, `ForwardTimeLoopDriver` with `StageLocalLatitude` on Vulkan. Every result here uses this one executable. It predates the merge of #462, so the merged release path was not measured.
- Host: Intel i7-9850H, 32 GB RAM, NVIDIA MX150 with 2 GiB (driver 582.42), Windows 11. The original runs in Docker Desktop with 12 CPUs and 15.5 GiB.

## Input agreement

The decoder of this repository and the original reader give bit-identical fields for all members, except orography. There, 5,213 cells differ by rounding, at most 0.000244 m. Shared heights are identical. Prepared winds differ by at most 5.0e-5 (U), 4.1e-5 (V) and 1.3e-5 m/s (W). See [`fields.json`](../../fixtures/scale/m1-scale-b-466-v1/fields.json).

## Scientific result (exploratory)

Differences of internal positions, candidate minus original, for particles inside the domain:

| Time | n | Horizontal median | Horizontal max | Vertical max |
| --- | ---: | ---: | ---: | ---: |
| 1 h | 24 | 0.162 m | 0.199 m | 0.0013 m |
| 3 h | 24 | 0.160 m | 0.265 m | 0.0043 m |
| 6 h | 23 | 0.156 m | 0.522 m | 0.0069 m |
| 12 h | 17 | 0.206 m | 1.73 m | 0.032 m |
| 24 h | 15 | 0.360 m | 13.8 m | 0.144 m |

- The mean signed difference at 24 h is +0.51 m east, +0.69 m north and +0.009 m up. Per-axis distributions and every case are in [`comparison.json`](../../fixtures/scale/m1-scale-b-466-v1/comparison.json).
- The largest difference belongs to `ALPS-1000`, after a path of 330 km. Next is `ALPS-100` with 1.41 m. All other cases stay at or below 0.87 m.
- 9 particles leave the domain in each program, the same ones in the same step. Positions after an exit are not compared. No original particle touched the ground or the model top, so these paths are not covered.
- All mass ledgers close.
- Repeats are bit-identical within each program. A further GPU run after a reboot gave the same positions, fates, ledgers and prepared winds.
- The original was observed with a debugger. The untouched executable agrees with that trace within the binary32 rounding of its output file (median 0.109 m, maximum 0.321 m). This output rounding is not part of the table above.

## Timing

Model time for 24 h, median of 3 fresh runs, with minimum and maximum:

| Particles | Output | GPU path | Original, 1 thread | Original, 6 threads |
| ---: | --- | ---: | ---: | ---: |
| 100,000 | none | 988.0 s (982.1 to 995.9) | 13.8 s (13.4 to 14.2) | 6.2 s (5.9 to 6.3) |
| 100,000 | every 30 min | 987.9 s (1 run only) | 13.6 s (13.4 to 13.6) | 5.9 s (5.9 to 6.2) |
| 1,000,000 | none | BLOCKED | 52.9 s (52.7 to 53.3) | 19.8 s (19.1 to 20.5) |

For 100,000 particles without output, the medians of the parts are:

| | GPU path | Original, 1 thread | Original, 6 threads |
| --- | ---: | ---: | ---: |
| Transport | 944.3 s | 8.2 s | 2.6 s |
| Meteorology | 43.1 s | 4.8 s | 2.9 s |
| Active particle-steps per transport second | 10,200 | 1,166,000 | 3,679,000 |
| Simulated seconds per model second | 87 | 6,250 | 14,000 |
| Peak memory of the process | 8.8 GB working set | 0.62 GB | 0.62 GB |

Limits of this comparison:

- Physics, inputs, particle count, step and output interval agree. The timing boundary agrees only roughly: GPU model time excludes process start, original model time is the whole executable without container start.
- The original reads and writes in container memory, the GPU path on the data drive. Its meteorology and output together take less than 5 % of its time, so this cannot explain the factor.
- The original has no transport timer. Its value is the time loop without field reading and particle files.
- The original with 6 threads is a separate baseline.
- Warm-up runs with 1,000 particles are not counted. A cold run after a restart was not measured. The first GPU step took 5.4 to 8.0 s without output, later steps 9.7 s.
- In the interrupted campaign the sensor log stopped after about 75 s of each GPU run. Utilisation and clock values of those records describe only the start. Timings are not affected, and the runner is fixed.
- Transferred bytes were not measured.

## Memory limit of the GPU path

Probe of the first simulated hour ([`capacity.json`](../../fixtures/scale/m1-scale-b-466-v1/capacity.json)). Memory values are sampled peaks:

| Particles | Time per step | GPU memory, dedicated / shared | Result |
| ---: | ---: | --- | --- |
| 1 | 0.25 s | 208 / 170 MiB | completed |
| 1,000 | 0.24 s | 345 / 224 MiB | completed |
| 10,000 | 0.40 s | 407 / 186 MiB | completed |
| 30,000 | 2.2 s | 1938 / 876 MiB | completed |
| 100,000 | 11.0 s | 1965 / 7370 MiB | completed |
| 200,000 | | 1966 / 11652 MiB | stopped by the guard |
| 1,000,000 | | 1958 / 9323 MiB | stopped by the guard |

The guard of the probe script stops a run when less than 5 GiB of host memory is free. No driver error was seen in these stopped runs.

**First limit.** The resident sampling allocates buffers for every particle on all 138 levels, in every step. The code gives a lower bound of 72,864 bytes per particle: 6.8 GiB for 100,000 and 67.9 GiB for 1,000,000 particles. These two totals are calculated, the table is measured. Between 10,000 and 30,000 particles the 2 GiB of the card are exhausted and the rest moves to host memory. The reported buffer and binding limits of the device were not reached. Only two analyses are resident at a time.

**Device loss.** Seven 24 h runs were started with 100,000 particles. Four completed, two lost the device (Windows event `nvlddmkm` 153) and one was cut off by a reboot. The second loss came 38 s after the start, on a freshly booted machine. The sensor log shows [100 % utilisation for about 4 s with 1934 MiB in use](../../fixtures/scale/m1-scale-b-466-v1/device-lost-adapter.csv) until the loss. The Windows limit for unresponsive GPUs and memory pressure are both possible causes; neither is proven. The binary ended with an error both times and wrote no report. So 100,000 particles are the largest completed count, not a reliable one.

## Follow-up issues

- [#471](https://github.com/Grodahn/flexpart-gpu/issues/471): scratch per particle over all levels. This blocks 1,000,000 particles and stage C. [Solved later](transport-sampling-471.md): the scratch is 32 bytes and 1,000,000 particles complete. The numbers of this report belong to the old code.
- [#472](https://github.com/Grodahn/flexpart-gpu/issues/472): fixed cost of about 0.24 s per step. The [step cost report](m1-step-cost-472-v1.md) attributes it.
- [#473](https://github.com/Grodahn/flexpart-gpu/issues/473): about 26.5 s per run for adopting 8 meteorology brackets.

Related owners: #309 (nonlinear scaling), #163 (cohorts), #156 (buffer reuse), #167 (preprocessing cache), #116 (Europe workload).

## Receipts and reproduction

Receipts are in [`fixtures/scale/m1-scale-b-466-v1/`](../../fixtures/scale/m1-scale-b-466-v1/): preparation with raw file hashes, stage identity, field and trajectory comparison, capacity, device limits and the four timing campaigns. `performance-100k-interrupted.json` holds the first campaign with its failed runs. Raw ERA5 data are under `FLEXPART_DATA_ROOT` in `ERA5/ETEX-1994/complete-m1-scale-b`, each file with its request. Run data are in `Target/issue-466`.

Run from the repository root, with new output directories:

```text
python scripts/scale/retrieve_m1_scale.py b
python scripts/scale/prepare_m1_scale.py b <raw> <calc_etadot> <flex_extract> <prepared>
cargo build --release --locked --bin m1-scale-run
python scripts/scale/m1_scale.py stage fixtures/scale/m1-scale-b-v1.json <prepared> <executable> <run>
python scripts/scale/m1_scale.py fields <run>
python scripts/scale/m1_scale.py original <run>
python scripts/scale/m1_scale.py candidate <run>
python scripts/scale/m1_scale.py compare <run>
python scripts/scale/m1_scale_capacity.py <run> <new directory> --particles 1 1000 10000 30000 100000
python scripts/scale/m1_scale_performance.py <run> <new directory> --particles 100000
```

The last two commands can exhaust the graphics memory. On this card, 100,000 particles made the driver reset.
