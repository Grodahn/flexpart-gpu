# M2 Phase F integrated qualification, version 1

**Original qualification verdict on 2026-12-30: M2-INTEGRATION FAIL. EUROPE-614 NOT READY.** On that date all four canonical Stage B workloads confirmed the registered results on the MX150. The point and three-batch workloads exceeded the frozen 5% median process-time regression limit. The performance failure gated the [#614 execution](europe-21d-50m-614.md) at the time of the measurements. This campaign establishes deterministic engineering evidence for these Stage B workloads.

## Frozen candidate and procedure

- Current `origin/main` at the start, `3c4e8e45d5f6ecbc8759c30fcefd20550fe3bc18`. Clean isolated checkout at build and measurement admission. Windows x64 MSVC, Rust 1.98.1, locked release build with ecCodes 2.34.1. The ecCodes DLLs on PATH matched the hashes in the [Windows package pin](../../scripts/windows/eccodes-win-64.json). Actual weather receipts recorded ecCodes API version 23401.
- `m1-scale-run.exe` SHA-256 `6264393baceae7d899bc05830981f6da230434a9cbb87071bbe88414a35fa6e0`. Built with `cargo build --offline --locked --release --features eccodes --bin m1-scale-run --bin gpu-preflight`. All processes used a read-only copy of that runner.
- Every plan and run recorded `NVIDIA GeForce MX150`, Vulkan, discrete `hardware_gpu`, vendor `0x10de`, device `0x1c90`, NVIDIA driver `582.42`, software fallback request false. The independent NVIDIA query reported the same card and driver with 2,048 MiB total VRAM.
- Verified existing Stage B dataset `m1-scale-b`, identity `6a4cdf9747a76dfbc00333ccd53c26a6c2b1300ca25a4878f5dcdafa2c81a2f1`, under `Target/issue-579/windows-acceptance-cde1a048/prepared-b` in the data root. No weather preparation job or build ran during measurement.
- Before execution, the frozen protocol bound prior receipt paths and digests, exact plans, adapter, expected results and counters, one 120 s process limit and the existing 100 ms outside-memory sampling limit. Four plans came first, then three rounds of point, spread, batches and device budget in that order. Allocator-by-phase runs followed for passing timed series only. Mains power, disturbance checks and the shared `gpu-measurement.lock` covered the hardware window.
- The [#728 receipt](../../fixtures/scale/weather-host-plan-v1/receipt.json) supplies the point identities and host policy. The [#729 receipt](../../fixtures/scale/canonical-device-plan-663-v1/receipt.json) supplies the device-budget reference. The [#730 receipt](../../fixtures/scale/cell-index-order-618-v1/receipt.json) supplies the canonical spread and three-batch reference and the direct point comparison. Full local receipts backing those records supplied the exact resource and counter expectations.

## Canonical plans and confirmation

| Workload under `fixtures/scale/` | Cohorts / batches | Cohort capacity | Effective order | Host cache entries / hits | Device / host preparations | Requested device / host peak, bytes |
| --- | ---: | ---: | --- | ---: | ---: | ---: |
| [Point](../../fixtures/scale/deterministic-stage-b-point-v1.json) | 1 / 1 | 1,000,000 | Direct | 0 / 0 | 9 / 9 | 681,284,020 / 1,071,980,798 |
| [Spread](../../fixtures/scale/deterministic-stage-b-spread-v1.json) | 1 / 1 | 1,000,000 | Cell index | 0 / 0 | 9 / 9 | 685,324,280 / 1,071,980,798 |
| [Spread, batches](../../fixtures/scale/deterministic-stage-b-spread-batches-v1.json) | 3 / 3 | 400,000 | Direct | 9 / 18 | 27 / 9 | 312,606,336 / 1,309,985,846 |
| [Spread, device budget](../../fixtures/scale/deterministic-stage-b-spread-device-budget-v1.json) | 1 / 1 | 1,000,000 | Direct | 0 / 0 | 9 / 9 | 681,284,020 / 1,071,980,798 |

Each run admitted one 59,511,672-byte lookahead slot and started and consumed seven analyses, with zero cancellations or over-budget events. The three-batch host cache held 535,605,048 bytes with nine misses, eighteen hits and zero evictions. The full #572 cache had zero entries. Every prepared snapshot and motion digest and decoder provenance record also matched its historical reference. Device budget and reserve were 2,000,000,000 and 600,000,000 bytes except for the device-budget workload, which kept its 1,282,000,000-byte budget and the same reserve. Host budget and reserve were 4,000,000,000 and 1,000,000,000 bytes throughout. Per-buffer limits and margins matched the historical plans.

All 12 timed and both instrumented runs reported `COMPLETE` and ledger `PASS` over 97 merged boundaries. Raw output files matched the registered hashes. There were 97 ledger readbacks per batch and eight bracket adoptions per batch.

| Workload | Particles SHA-256 | Ledger SHA-256 |
| --- | --- | --- |
| Point | `77cd286b7340eecc028b37c88218163d719d0862654597a575d4b65e473335fb` | `448febf35759fc4cd65dba556aa311838aa5e9165512b657eca3f8bc0be2f277` |
| All spread variants | `d29ff2eac946c15b8f95125a40749049faa21b61ae06384b6a546774132292c3` | `8a01c69f13ca2c109743ac11204debec7d52cb120e69fed5a981107716dba299` |

The runner declares the batch-loop lifetimes to the planner and attempts to admit lookahead with the direct partition. The host cache uses the remaining budget and the final batch count. Cell index is considered for the qualified release and one cohort. The device-budget workload retained direct order because the three index buffers would require a second cohort. `plan.json` and each receipt agreed on `plan`, `host_weather_plan` and the effective transport order and reason. Receipts also carry the observed counters.

The workload parser rejects `weather_lookahead`, `weather_host_cache`, `preparation_between_steps` and `transport_order` as unknown resource keys. The Europe input-binding tool independently rejects them. The internal conservative lifetime description is still available for callers that cannot prove disjoint phases. Historical workloads using the former keys remain tied to their reproduction revisions.

Source inspection found that the lookahead performs the existing host weather preparation, the device preparation and transport remain on the same GPU context, and cell-index passes use the existing timestep encoder. The path retains its existing device completion and ledger readback sites. This check combines source inspection and matching ledger-readback and bracket counters. It did not use an independent queue trace.

## Process time and resource observations

| Workload | Candidate process times, ms | Median, ms | Matched reference, ms | Change | Time gate |
| --- | --- | ---: | ---: | ---: | --- |
| Point | 11,199 / 11,276 / 11,960 | 11,276 | 10,152, #730 direct decision series | +11.08% | **FAIL** |
| Spread | 12,052 / 12,015 / 12,136 | 12,052 | 11,760, #730 canonical series | +2.48% | PASS |
| Spread, batches | 20,020 / 19,120 / 19,740 | 19,740 | 18,331, #730 canonical series | +7.69% | **FAIL** |
| Spread, device budget | 13,730 / 13,801 / 13,960 | 13,801 | 13,551, #729 canonical series | +1.84% | PASS |

These references match the workload bytes, weather identity, adapter and driver, complete plan and effective execution. The reference executables are earlier releases at `23b95756`, `3d21779b` and `e5628967`, respectively for point, canonical spread cases and device budget. The prior series alternated reference and candidate arms. This campaign repeated the same four-workload order under the lock. Candidate runs recorded 1,683 MHz median GPU clock and maxima of 69 to 72 degrees C. Reference runs recorded 1,695 to 1,708 MHz and maxima of 62 to 68 degrees C. CPU clock and OS file-cache state were unavailable. The thresholds measure repeatability against the matching historical conditions of record. These samples cannot isolate a source-level slowdown.

The point's median reported weather stage rose from 6,654 to 7,851 ms and its lookahead wait from 3,797 to 4,804 ms. For three batches the weather stage rose from 7,150 to 8,652 ms and lookahead wait from 2,504 to 3,471 ms. The transport medians moved from 2,487 to 2,532 ms and 10,070 to 10,084 ms, respectively. Within the weather records, the largest measured increase was in the source read/decode time. The underlying reason for slower preparation is unresolved. The failed series stopped after the median verdict, before a fresh allocator-by-phase run for either workload.

The 10,449 ms point median in #728 used the older conservative device plan, with a 746,284,252-byte requested peak. The 18,555 ms three-batch median in #728 also predates the canonical lifetime plan. The 18,633 ms three-batch result of #729 is a single comparison sample. They give consolidation context. The regression decisions use the matched three-run references above.

| Workload | Peak host resident, bytes | Outside dedicated peak, bytes | Allocator reserved peak, bytes |
| --- | ---: | ---: | ---: |
| Point | 672,530,432 | 860,958,720 | 503,316,480, timed bracket samples |
| Spread | 676,126,720 | 860,958,720 | 915,751,936, observed by phase |
| Spread, batches | 913,543,168 | 485,625,856 | 503,316,480 timed, 541,716,480 historical by phase |
| Spread, device budget | 672,989,184 | 860,958,720 | 915,751,936, observed by phase |

Largest outside-memory sample gap was 46.0 ms. Dedicated peaks match the corresponding prior observations. The new spread and device-budget allocator peaks match #730 and #729. Allocator reservations include block rounding. The timed allocator samples are lower bounds and the instrumented times are excluded from the time gate.

## Retention and reuse

Raw plans, receipts, output files, process logs and memory and GPU samples are in the isolated worktree under `target/phase-f/campaign`. The timing run used the existing Windows sampler from the historical campaign. Its local qualification driver and frozen protocol remain under `target/phase-f`.

| Local artifact | SHA-256 |
| --- | --- |
| `protocol.json` | `1f26066804d4fe17877a69a4ad55a86545fdc0201d1c753b10e64fa78c62f01d` |
| `campaign/summary.json` | `24c3d3b02cc17d62a92a552757f0b9bb1bae42c13f382fa19c8a1296babe94d8` |
| `release-build.log` | `eaa34c26d3d6020b953a031d1464935c9f5bf4497cec005c303a50b8f2f083d9` |

The 24 accepted #466 cases and five exact #446 cases are retained from the #730 gate on `3d21779b`. Production source, shader and relevant fixture identities, the Rust dependency lock and the ecCodes package lock were unchanged from that revision. Between the two revisions the only change in the targeted Rust tests is a documentation comment. The prior control results remain separate evidence at their recorded revision and executable identities. The retained #446 control labels its checkout dirty, so the 23 shader hashes and both observer source hashes in the actual observation were checked against this checkout and matched.

The offline checks passed for the Europe evaluator (21), guarded-start tool (12), historical M2 campaign (46), M1 registration (34), registered execution (29), M1 regression tool (7) and reference inventory (12 plus the 156-family audit). The historical registry check and the navigation/link audit passed.

The separate release-mode regression window held the same lock and began with a passing MX150 Vulkan smoke. It recorded 108 passing test results: host admission (10), cohort planning (32), device resource lifetimes (6), weather stream (13), dataset runner and failure publication (25), offline memory-class planning (4), cell index (10), sampling-order admission (2), logical particle identity (1), injected cohort OOM (1), device error handling (3) and absent-adapter refusal (1). The three ignored dataset-runner entries are the killed-process child helper and two full Stage B comparisons. The parent test exercised the child, and the integrated campaign exercised the full canonical workloads. See `target/phase-f/regressions.log` and `target/phase-f/regression-adapter.json`.

## Europe handoff

**Maintainer disposition: ACCEPTED WITH PERFORMANCE EXCEPTION for the #614 launch.** The original process-time verdict and 5% threshold stand. The maintainer approved preparation and launch on the frozen program after the other gates passed. [Decision](https://github.com/Grodahn/flexpart-gpu/issues/154#issuecomment-8213115828), [deferred investigation #810](https://github.com/Grodahn/flexpart-gpu/issues/810).

The [unchanged workload](../../fixtures/scale/europe-21d-50m-614-v1.json) and verified #611 manifest identity remain the basis of #614. The 50 million particles, 5 million kg, release and seed from #613, 2,016 intervals and 2,017 boundaries at 900 s, and `ledger_only` remain fixed.

The [offline #664 expectation](memory-class-plans-664.md#handoff-to-614) is 23 sequential batches, up to 2,269,112 particles per batch, 29 host-cache entries and automatic lookahead. Europe uses direct order. The expected budgets are 2 GiB with a 429,496,730-byte device reserve and 12,000,000,000 with a 1,200,000,000-byte host reserve. #613's complete-analysis cache arm ran out of device memory, and its partial-cache plans reduced the partition without saving preparations. That evidence supports leaving #572's complete-analysis cache off on this device. The host cache serves a separate budget.

The 3.4 to 6.9 h model-time estimate excludes cache and lookahead savings. The existing [Europe protocol](europe-21d-50m-614.md#limits) proposes a 36,000 s process cap, a 600 s bracket stall limit, 14 GB free host memory at start, a 2 GB host floor and 5 GB free disk at start. The Windows wrapper also checks mains power, adapter capacity and free device memory, and samples temperature and process memory. The later performance exception permits the launch under the [bound execution file, MX150 plan, successful preflight and maintainer command](europe-21d-50m-614.md#start-after-the-qualification). At the time of this report the 21-day simulation had not started, and #614 and the full #154 tracker were open.

**Later:** run 1 with this program [failed](../research/era5-input-domain-614.md) because of its input. Run 2 with a program from `d9c6e20a` was [accepted](europe-21d-50m-614-result.md). It did not repeat this campaign, so the failed time gate stands. See the [M2 verdict](m2-acceptance-verdict.md).
