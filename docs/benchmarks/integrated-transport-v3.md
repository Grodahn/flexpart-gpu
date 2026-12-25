# Integrated transport benchmark V3: point release and spread population

Baseline of 2026-12-25 ([#574](https://github.com/Grodahn/flexpart-gpu/issues/574)) for the work on scaling,
cohorts and particle layout. It follows [V2](integrated-transport-v2.md) and the
[readback comparison of #549](readback-policies-549-v1.md). For the first time it also times a population that is
spread over the domain.

This is deterministic advection on one laptop. It is no parity claim, no registered result and no statement
about the full physics. The original was not run.

## Result

- **The same 1,000,000 particles take 7.9 s as a point release and 15.4 s spread over the domain**, for 24 h of
  real ERA5 weather. The complete processes take 8.7 and 16.2 s.
- **The wind sampling makes the difference.** It takes 0.37 s on the device for the point and 8.02 s for the spread
  population, 22 times as much. All other passes together take 1.83 and 1.72 s.
- **For each living particle the sampling is 32 times as expensive:** 122 instead of 3.8 ns per step. The
  spread run is this slow although 61 % of its particles leave the domain during the day.
- **The limit depends on the population.** For the point release it is the weather preparation on the host (69 % of the model
  time). For the spread population it is the wind sampling (52 %), before the weather (35 %).
- **The point release needs 58 % of the V2 time.** Against #549 it is unchanged within a few percent.
- All final particles and ledgers are bit-identical to the retained results.

## Workloads

Both use the prepared analyses of [#466](m1-scale-466-v1.md) stage B, 24 h, 96 steps of 900 s, 1,000,000 particles,
deterministic transport and the ledger of every step. No timed process reads particles back or writes them.

| | A, point | B, spread |
| --- | --- | --- |
| Manifest | [`m1-scale-b-v1.json`](../../fixtures/scale/m1-scale-b-v1.json), as in V2 and #549 | [`m1-scale-b-spread-v1.json`](../../fixtures/scale/m1-scale-b-spread-v1.json) |
| Release | one point, 100 m above ground | box of [#538](cell-fraction-538-v1.md): 9.5° W to 19.5° E, 40.5° to 59.5° N, 50 to 9,000 m |
| Seed | none | 3, fixed by the issue before any run |
| Mass of a particle | 1 kg | 0.1 kg |
| Output of `m1-scale-run performance` | `ledger` | `spread-ledger`, new |

The mode `exits` of #535 reads all particles after every step, so its time cannot be compared. The new output runs
the same release through the same `ForwardTimeLoopDriver` without these readbacks. The other outputs are unchanged.

## Time

Seconds, median and range of three plain processes for each workload in alternating order:

| Part | A, point | B, spread |
| --- | ---: | ---: |
| **Complete process** | **8.68** (8.59 to 8.92) | **16.16** (16.15 to 16.26) |
| Start of device, driver and preparation | 0.53 | 0.54 |
| **Model time** | **7.91** (7.84 to 8.17) | **15.42** (15.40 to 15.47) |
| Weather preparation | 5.46 (5.41 to 5.74) | 5.44 (5.44 to 5.53) |
| of it: reading, check and identity | 2.12 | 2.13 |
| of it: vertical geometry | 1.29 | 1.28 |
| of it: upload and encoding | 1.57 | 1.58 |
| of it: adoption of 8 brackets | 0.36 | 0.36 |
| of it: waiting for the preparation | 0.12 | 0.12 |
| **Transport** with ledger readback | **2.39** (2.39 to 2.40) | **9.92** (9.90 to 9.93) |
| Warm step, median of a run | 0.023 | 0.099 |

The spread step gets shorter during the run, from 143 ms after 2 h to 66 ms after 22 h, because particles leave. The
point step stays at 23 ms.

### Passes on the device

One process of each workload with the `wgpu` probe of #472. Milliseconds, sum of all 97 submissions:

| Pass | A, point | B, spread |
| --- | ---: | ---: |
| **Wind sampling, both stages** | **367** | **8,023** |
| Predictor | 622 | 560 |
| Particle query | 440 | 434 |
| Corrector | 447 | 403 |
| Mass audit, three passes | 228 | 226 |
| Eligibility | 44 | 47 |
| Release, check of the winds, copies and barriers | 49 | 50 |
| **Device time** | **2,197** | **9,743** |

The adapter stayed in its highest performance state in both probe processes. The steps of these processes took
2.38 and 9.93 s, so the probe did not change the time visibly.

### Waits and transfers

The two workloads do not differ here. Each run has 214 host waits and 117 readbacks with 0.86 MB in total: 97 ledger
records of 1,568 bytes and 20 small ones, 19 of them for the weather. The host waits 2.32 and 9.86 s, almost only for work of the device. Transport time
minus device time is 0.19 and 0.17 s for the whole run, from different processes.

## Throughput

Every step dispatches the full capacity. A particle that has left still occupies its slot. So there are two numbers:

| | A, point | B, spread |
| --- | ---: | ---: |
| Dispatched particle-steps | 96.0 million | 96.0 million |
| Active particle-steps | 96.0 million | 65.8 million (69 %) |
| **Dispatched per transport second** | 40.2 million | 9.7 million |
| **Active per transport second** | 40.2 million | 6.6 million |

- A step counts as active for each particle that lives at its start.
- **The exits make B faster, not slower.** The sampler stops early for a slot without a living particle. Its cost
  for each living particle is nearly constant: 129 ns early and 113 ns at the end of the day. If nobody left, the
  sampling would take about 11.7 instead of 8.0 s (calculated from the mean, not measured).
- **The other passes hardly profit.** They take 1.72 s with 69 % active particle-steps and 1.83 s with 100 %.

## Mass balance and exits

| | A, point | B, spread |
| --- | ---: | ---: |
| Released | 1,000,000 kg | 100,000.0015 kg |
| Airborne after 24 h | 1,000,000 kg | 38,731.8006 kg |
| Left over the side of the domain | 0 kg | 61,268.2009 kg |
| Living particles after 24 h | 1,000,000 | 387,318 |
| Particles that left | 0 | 612,682 |

The balance closes at every boundary, and the #38 audit is `PASS` in every process. 0.1 kg is not exact in binary32,
so the released mass is not a round number. All other sinks are zero.

## Memory

| MiB | A, point | B, spread |
| --- | ---: | ---: |
| GPU dedicated, sampled peak | 412 | 440 |
| GPU shared, sampled peak | 277 | 278 |
| Host working set, exact peak | 823 | 823 |
| Host commit, exact peak | 1,347 | 1,347 |

GPU memory comes from one separate process with 7 and 15 samples. A short peak can be missed, so the 28 MiB between the
workloads are no proven difference: both request the same buffers,
815 MB counted over the whole run. The host peaks are from the timed processes.

## Comparison with V2 and #549

Workload A only. The input, the output `ledger` and the machine are the same, but the campaigns ran at different hours.

| | V2, `dce13da` | #549, `c0207f4` | V3 | V3 against V2 |
| --- | ---: | ---: | ---: | ---: |
| Complete process [s] | 14.42 | 8.80 | 8.68 | -40 % |
| Model time [s] | 13.72 | 8.06 | 7.91 | -42 % |
| Weather preparation [s] | 10.03 | 5.59 | 5.46 | -46 % |
| Transport [s] | 3.56 | 2.41 | 2.39 | -33 % |
| Device time of a warm step [ms] | 22.4 | 22.4 | 22.3 | none |
| Host working set, peak [MiB] | 1,011 | | 823 | -19 % |
| GPU dedicated + shared, sampled [MiB] | 607 + 278 | | 412 + 277 | -195 + 0 |

- **The device arithmetic is as fast as in V2.** The transport gain comes from the reused buffers
  ([#548](transport-scratch-548-v1.md)), and the weather gain mostly from the binary identity
  ([#553](meteorology-identity-553-v1.md)).
- The step of V2 is from the first 3 h, the two others from the whole run.
- The 2 % between #549 and V3 are no finding. The ranges of the model time overlap.

For B, #538 gives comparable step times only for the first 3 h: 143 to 145 ms on the device, 125 ms of them for the sampling. V3 has
145 and 127 ms. Before #574 there was no run of the whole day without readbacks.

## Regression

Exact comparisons. No tolerance was used or changed.

| Check | Result |
| --- | --- |
| A, final particles against V2 and #549 | bit-identical, `77cd286b…35fb` |
| A, final balance against #549 | equal |
| B, final particles against #538, seed 3 | bit-identical, `d29ff2ea…92c3` |
| B, final balance against #538 | equal |
| B, ledger against the counted population in all 96 steps | equal |
| Ledgers of the timed, probed, sampled and read-back processes | equal in each workload |

**The particles come from separate processes that are not in any time above:** `checkpoints-when-due` for A, which took
23.2 s as a complete process, and `exits` for B. The timed processes prove the ledger only. The equal ledgers connect them
with these runs.

## What limits the scaling

1. **Wind sampling of a spread population.** 82 % of the device time of B. Each living particle does the same work in
   both workloads: 48 wind values from two analyses and one short level search. In A all particles read almost the same
   addresses. In B they read from fields of about 31 MiB in total, in an order that has nothing to do with the place. **Poor memory
   locality is therefore the likely cause, but no experiment here isolates it.** Two tests would: the same
   population in sorted order, or a cohort with neighbouring particles. This makes order the first question for
   the [layout](https://github.com/Grodahn/flexpart-gpu/issues/162) and cohort work. A
   layout that only makes the particle record smaller does not touch these reads.
2. **Weather preparation on the host.** 5.4 s in both workloads, independent of the particles.
   [#570](https://github.com/Grodahn/flexpart-gpu/issues/570) owns its analysis.
3. **Slots without a living particle.** The passes other than the sampling cost almost as much as with a full population. If their time
   followed the living particles, B would save about 0.5 s (calculated).
4. **Not a limit now:** host waits beyond the device time, readbacks and the mass audit, together below 0.5 s.

A benchmark with a point release alone cannot judge a change of layout or order. It has the best possible locality.

## Limits

- One adapter, one weather day, one release box, one seed and one number of particles.
- The box covers nearly the whole domain. A real plume lies between the two workloads.
- Pass times and GPU memory are single processes.
- Turbulence, deposition and concentration output are not contained.

## Method, receipts and reproduction

| | |
| --- | --- |
| Library | `main` at `b734c513`, **before** the clean-up of #518 |
| Runner | `8405f26d`: only the output `spread-ledger` and the manifest of B were added |
| Program | plain `e97a154a…541b`, with probe `677443a2…3860` |
| Adapter | NVIDIA GeForce MX150, 2 GiB, Vulkan, driver 582.42, 1,695 to 1,708 MHz in the timed runs, at most 69 °C |
| Machine | Intel i7-9850H, 32 GB RAM, Windows 11, balanced power plan, mains power checked at the start and after every timed process |

One campaign, no failed and no discarded run: one excluded warm-up and three timed processes for each workload, then the
probe, the memory sampler and the correctness runs. It held the shared directory `Target/gpu-measurement.lock`. Before every timed
process it checked that no compiler and no other known GPU program ran.

[`v3.json`](../../fixtures/benchmarks/integrated-transport-v3/v3.json) is the receipt with all numbers, the times of each step and the hashes.
Raw data for #570 are in `Target/issue-574/campaign-1` under `FLEXPART_DATA_ROOT`: `*/result/report.json` has the times of every analysis,
`probe-*/events.tsv` every `wgpu` call. The probe build is described in [#472](m1-step-cost-472-v1.md#reproduction).

```text
cargo test --bin m1-scale-run
python scripts/benchmarks/test_integrated_transport.py
python scripts/scale/m1_scale.py stage fixtures/scale/m1-scale-b-v1.json <prepared> <m1-scale-run> <point>
python scripts/scale/m1_scale.py stage fixtures/scale/m1-scale-b-spread-v1.json <prepared> <m1-scale-run> <spread>
python scripts/benchmarks/integrated_transport_v3.py run <point> <spread> <probe build> <campaign>
python scripts/benchmarks/integrated_transport_v3.py report <campaign> <new file> --main-revision <commit>
```
