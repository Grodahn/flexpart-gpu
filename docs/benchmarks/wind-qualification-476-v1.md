# Check of prepared winds once per bracket (#476)

Canonical GPU transport checked status and values of all prepared wind columns in every step. It now checks them once per bracket on the device, and every step reads that verdict there. Results stay bit-identical. This is no parity claim and changes nothing in the accepted M1 evidence.

## Result

Workload [`M1-SCALE-B-466-v1`](../../fixtures/scale/m1-scale-b-v1.json): 121 x 81 nodes, 138 levels, real ERA5 analyses, steps of 900 s, Vulkan on an NVIDIA MX150. One particle, so the fixed cost of a step is visible. A bracket has 12 steps. Medians, with minimum and maximum of 3 processes.

| Quantity | Before | After |
| --- | ---: | ---: |
| Scan dispatches per step after the first of a bracket | 6 | 0 |
| Scan dispatches per bracket | 72 | 2 |
| Device time of the scans in one of these steps | 1.05 ms (1.04 to 1.06) | 0 |
| The same with command encoding on the host | 1.15 ms (1.13 to 1.15) | 0 |
| Device time of the scans in the first step | 1.06 ms (1.05 to 1.07) | 0.83 ms (0.80 to 0.83) |
| Device time of the scans per bracket, calculated | 12.7 ms | 0.8 ms |

"Before" is `main` at `bb7a049`, "after" is `63a7281` on top of it. The later commits of this change edit only a test, documents and receipts.

### Total time of a step

The four series ran in the order before, after, after, before, each with 3 processes. No other build or GPU program ran during them. One attempt was discarded because another build overlapped it.

| Series | Warm step, normal build | Warm step with device timestamps |
| --- | ---: | ---: |
| Before, 1st | 11.80 ms (11.32 to 11.91) | 15.16 ms (15.12 to 15.46) |
| After, 1st | 11.08 ms (10.90 to 11.23) | 10.50 ms (10.44 to 10.62) |
| After, 2nd | 11.07 ms (10.81 to 11.30) | 10.64 ms (10.55 to 10.82) |
| Before, 2nd | 11.74 ms (11.31 to 12.07) | 15.22 ms (15.02 to 15.87) |

The normal build is about 0.7 ms faster per step, or 6 %. The ranges of single processes touch or overlap slightly, but both pairs agree.

The instrumented build shows a larger difference, about 4.6 ms. Most of it, about 3 ms, is in host sections that this change does not touch. The cause is not known, and the normal build does not show it. This report therefore claims only the scan itself and the 0.7 ms.

## Was it worth it?

#476 asked for a change only above 5 % of a step. Before the change the scans took 10.3 % of a warm step on `b58d900` (1.23 of 11.9 ms, with timestamps) and 7.6 % on `bb7a049` (1.15 of 15.1 ms). The saving does not depend on the particle count, so the share is small for large runs: #471 measured 36 ms per step at 100,000 particles and 107 ms at 1,000,000. There it is about 3 % and 1 %, calculated and not measured. When #475 removes the repeated scans on the host, the share of this check would have grown.

## How it works

FLEXPART 11.2 prepares a wind field once and then only reads it (`getfields_mod.f90:159-165`). Its time loop does not check it again.

- Each adopted bracket owns one new device word, the number of proven columns. A column counts if the target, its U/V and its W preparation have completed and all its values are finite.
- The first step scans both analyses ([kernel](../../src/shaders/shared_height_wind_qualification.wgsl)). Every step compares the count with the complete number before it accepts a sample ([kernel](../../src/shaders/shared_height_wind_sample.wgsl)).
- A verdict that was never written is zero. An incomplete scan and a failed column give a count that is too small. No value means "not checked yet".
- The host only decides whether a scan is encoded again. It never states that a source is valid, and there is no additional wait or readback.

**Can the data change after the check?** The library writes these buffers only in the preparation. The public accessors `u()`, `v()`, `w()`, `status()` and `heights()` returned raw buffer handles, though, and a caller could bind them for writing in a shader. The type system of `wgpu` cannot prevent that. A bracket whose handles were lent is therefore scanned in every step again, as before. New read-only functions (`read_winds`, `read_wind`, `read_status`, `read_heights`) serve the runners that only inspect values.

**What still runs in every step:** grid cell and fractions, domain and height limits, finite sampled values, the status of both Petterssen stages, the guard before publication, and the mass ledger.

**One rejection is stricter.** If a bracket is used before its preparation is submitted, all its steps are rejected, also after a late submission. Before, a later step could succeed. A new adoption gives a new verdict.

## Checks

| Requirement | Check | Result |
| --- | --- | --- |
| Invalid U, V, W, failed or missing preparation, missing or incomplete verdict | [`shared_wind_tests.rs`](../../src/gpu/meteorology/shared_wind_tests.rs), kernels on a device | rejected, also in later steps |
| No verdict passes from one bracket to the next, in both directions | [`wind_qualification_tests.rs`](../../src/gpu/meteorology/wind_qualification_tests.rs), forward driver over two brackets with a shared analysis | rejected or accepted on their own scan, 2 dispatches per bracket |
| Lost steps publish nothing | same test, also with validation and with compaction | particles unchanged, run rejected |
| 24 science cases of #466, 2,304 particle-steps, two passes | [`repeat.json`](../../fixtures/scale/wind-qualification-476-v1/repeat.json) | positions, fates, winds and mass ledgers bit-identical |
| Five M1 cases against the accepted run of #446 | [`m1-regression.json`](../../fixtures/scale/wind-qualification-476-v1/m1-regression.json) | 81,848 values, 0 differ. This is no registered result |

## M1 registration

The registration of #292 binds source files that this change edits. The registration and the evidence of #446 stay untouched. A new *registered* run stays blocked until a maintainer accepts a new binding, as after #471 and #473. [`test_m1_registration.py`](../../scripts/corpus/test_m1_registration.py) records each changed file with its reason.

## What remains

- The largest fixed cost is the repeated value scan on the host for the time resolution, about 9 to 13 ms per step in these runs. #475 owns it.
- About 0.2 ms of device time per step remains at one particle: sampling, transport, ledger and copies.
- Only one machine was measured, and only with one particle.

## Reproduction

The instrumented build and the stage come from [#472](m1-step-cost-472-v1.md#reproduction). Receipts: [`fixtures/scale/wind-qualification-476-v1`](../../fixtures/scale/wind-qualification-476-v1/).

```text
cargo test --lib shared_wind -- --nocapture --test-threads=1
cargo test --lib wind_qualification_tests -- --nocapture --test-threads=1
python scripts/scale/m1_step_cost.py run <run of #466> <plain> <instrumented> <new directory> --revision <commit> --particles 1
python scripts/scale/m1_step_cost.py report <new directory> <report>
python scripts/scale/m1_scale.py repeat <run> <run of #466>
python scripts/corpus/m1_regression.py <accepted #446 run> <new directory>
```
