# Cohort scheduler hardware acceptance (#577)

All 13 processes completed successfully. Every partition matched the V3 final particle checkpoint
and the complete merged ledger on the NVIDIA MX150/Vulkan.

## Workload and build

| Item | Recorded value |
| --- | --- |
| Workload | `M1-SCALE-B-SPREAD-574-v1`, #466 Stage B, V3 `DOMAIN-BOX` spread release, seed 3 |
| Horizon | 1994-10-23 18:00 to 1994-10-24 18:00 UTC, 96 transport intervals of 900 s, 1,000,000 logical particles |
| Weather | Retained `Target/issue-466/prepared-b`, 121 × 81 columns, nine analyses per pass, 137 model levels and ground |
| Workload SHA-256 | `a65f7a76dc5aa51f786989137310867774a4da811e3f2f300fcdfa7d11407908` |
| Weather preparation manifest SHA-256 | `15b28b721481b7c8f445587d80005af94a4eb1c395af22827f850b8073e8d694` |
| Candidate | `86d4691b834de4c17f535fbfbb6acd0fd9cb0f44`, wgpu 24.0.5, includes C1–C4 and #598 |
| Staged executable SHA-256 | `c621d641390ae5ddd29c617d67cfb194d85f637724e93aa977d13592f834d613` |
| Build | `cargo build --offline --release --locked --bin m1-scale-run`, default features, optimization level 3, thin LTO |
| Toolchain | Rust 1.98.1 (`48a229ceaefd4985c50990b14116b6d856af0985`), Cargo 1.98.1 (`797e8a9bc`), LLVM 22.1.8, `x86_64-pc-windows-msvc` |
| Host | Windows build 26300, Intel Core i7-9850H, 34,131,050,496 bytes reported physical RAM, mains power |
| Device | NVIDIA GeForce MX150, PCI `10de:1c90`, 2,048 MiB dedicated VRAM, driver 582.42, Vulkan, hardware GPU |

The campaign used the checked-in [spread workload](../../fixtures/scale/m1-scale-b-spread-v1.json), the
[V3 final checkpoint reference](../../fixtures/benchmarks/integrated-transport-v3/v3.json), and
the existing [campaign runner](../../scripts/scale/m1_scale_cohorts.py). Staging verified the retained
weather member hashes. The campaign held `Target/gpu-measurement.lock` for all 13 processes. It used
one warm-up of A, three timed processes per arm with alternating arm order, and one separate memory
process per arm. The runner selected Vulkan with profiling, software fallback, CPU PBL, validation
mode and compaction disabled. All processes ran the production deterministic forward driver. The
campaign was staged on 2026-12-26 at 07:05 UTC. The device reported a maximum buffer size of
`u64::MAX`, a 2,147,483,647-byte maximum storage binding and 65,535 workgroups per dimension.

## Correctness

| Arm | Logical particles by resident batch | Analyses prepared by batch | Brackets adopted by batch |
| --- | --- | --- | --- |
| A | `[1000000]` | 9 | 8 |
| B | `[400000, 400000, 200000]` | 9 | 8 |
| C | `[400000]`, `[400000]`, `[200000]` | 9 + 9 + 9 | 8 + 8 + 8 |

Each process checks that the final readback contains the complete logical index range in order and that
every member, including retired particles, retains its admitted source ordinal and exact mass bits.
The checkpoint hashes the final logical-index-ordered grid x/y, height and mass. It represents retired
members with NaN coordinates and zero checkpoint mass. The expected V3 checkpoint SHA-256 is
`d29ff2eac946c15b8f95125a40749049faa21b61ae06384b6a546774132292c3`.

All 13 ledgers passed the audit and had SHA-256
`8a01c69f13ca2c109743ac11204debec7d52cb120e69fed5a981107716dba299` over the serialized ledger
including all 97 boundaries. The scheduler requires the exact admitted mass before releasing a result.
The release requested 100,000 kg. Its
represented source mass was 100,000.00149011612 kg, with 38,731.800577148795 kg airborne in 387,318
active particles and 61,268.200912967324 kg recorded as horizontal exit at the terminal boundary.

## Timing and memory

Time and throughput are medians with the minimum and maximum of the three timed processes in brackets.

| Arm | Model [s] | Process [s] | Weather [s] | Adoption [s] | Transport with ledger [s] | Million particle-steps/s |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| A | 13.087 [13.065–13.125] | 13.629 [13.608–13.666] | 2.769 [2.739–2.815] | 0.067 [0.065–0.067] | 9.954 [9.936–9.960] | 9.648 [9.642–9.665] |
| B | 13.570 [13.551–13.584] | 14.107 [14.106–14.138] | 2.748 [2.708–2.765] | 0.064 [0.063–0.067] | 10.418 [10.414–10.434] | 9.222 [9.208–9.226] |
| C | 19.202 [19.104–19.294] | 19.735 [19.649–19.841] | 8.235 [8.119–8.346] | 0.200 [0.191–0.202] | 10.309 [10.287–10.322] | 9.318 [9.305–9.337] |

The model clock covers admission through merged confirmation. The process clock uses Windows process
creation and exit timestamps and includes startup and checkpoint serialization. Weather time covers
the weather stream's bracket preparation. Adoption is the separate time to share brackets with the
resident cohorts. Transport includes the per-boundary ledger readback and the closing boundary.
Throughput uses 96 million logical particle-steps divided by the recorded transport time excluding each
batch's closing boundary. It counts the declared slots over the horizon, including retired slots.

| Arm | Samples | Host working set peak [MiB] | Dedicated VRAM peak [MiB] | Shared GPU peak [MiB] | Dedicated + shared peak [MiB] | Planned host peak [bytes] | Planned device peak [bytes] |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| A | 12 | 701 | 348 | 278 | 626 | 561,549,088 | 729,975,388 |
| B | 13 | 693 | 478 | 278 | 756 | 562,646,800 | 733,137,816 |
| C | 19 | 457 | 279 | 150 | 429 | 263,949,088 | 361,297,704 |

The memory processes used the Windows sampler for dedicated and shared GPU process memory and the
process working set. Samples are rounded to whole MiB. Dedicated plus shared is the largest sum at
one sample time. Sampling can miss transient peaks. The [planner](../cohort-planning.md) estimates
requested device and host bytes. The runner used the reported raw host estimate with zero declared
fixed bytes. The final result can hold another 96,000,000 host bytes, and weather provider snapshots
and geometry also need an allowance. Allocator blocks, staging heaps and phase overlap affect the
relationship between the plan and the sampled process peaks.

The sequential arm lowered the sampled combined GPU peak by 197 MiB and the host working set by
244 MiB relative to A. Its median model time was 6.115 s higher, with 5.467 s more median weather
preparation time as each sequential batch replayed the same nine analyses. The resident arm kept nine
preparations and had the highest sampled GPU peak. The plans use zero GPU reserve, and B and C both
sampled above their planned device bytes. A measured reserve for general admission remains part of
#163.

## Local receipts and W2

The evidence directory is `Target/issue-577/wgpu24-86d4691b` under `FLEXPART_DATA_ROOT`. It holds the
staged `m1-scale-run.exe`, `stage/stage.json`, `campaign/campaign.json`, all 13 `result/report.json`
files and process times, three raw Windows memory sample series, `report.json`, `audit.json`, and
the supplemental collection and audit scripts. The W2 comparison (#600) can reuse this cohort
baseline when its migration candidate is matched to the recorded implementation and workload. W2
owns the other workloads and checks needed for its migration verdict.

| Local receipt | SHA-256 |
| --- | --- |
| `stage/stage.json` | `4dfc4667a2541b4ce12245bef10bb0fe66ce35eafdff4c0be9525f165748f41b` |
| `campaign/campaign.json` | `58d84f371e2b1cc4c5735f002b16d14a1f5c821c134371627b758fdb54a2d79d` |
| `report.json` | `68acc988d54a3ae2afb3e788c5faea9d13f021de5772eb85ab648b89d382e30e` |
| `audit.json` | `114c93af8fa897a3636568833bc5de78b02e10c883c1785cf0d0a5b0ebb4032e` |
