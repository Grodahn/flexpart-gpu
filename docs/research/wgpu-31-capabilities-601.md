# Optional capabilities of wgpu 31 (#601)

**Decision: production keeps requesting no optional feature.** Nothing measured here justifies a second
production path. Most of the features that we considered already existed in `wgpu` 24. What `wgpu` 31 really adds
for us is in the runtime: limited waits, submissions during a wait, a real buffer limit and an allocator report.

This is an audit with isolated probes. It changes no production code, no particle layout, no ledger and no
memory policy. It is no parity or end-to-end performance claim.

| Capability | Verdict | Why | Issue |
| --- | --- | --- | --- |
| Submit from one thread while another waits | **GO** as the basis of later overlap work | Worked in every run; `wgpu` 24 blocked for the whole wait | #573, #163 |
| Allocator report for memory diagnostics | **GO**, diagnostics only | Shows reserved and used bytes on every tested backend | #163, #577 |
| Exact 64-bit sums from two 32-bit atomics | **GO** where a wider sum is needed | Portable, exact, at most 1.3 times the cost of one atomic | #159, #41 |
| Counting sort with 32-bit atomics | **GO** as the prototype of #589 | Portable; needs no subgroups | #589 |
| Immediates instead of small parameter buffers | **LATER** | Saves the same as one reused buffer, which needs no feature | #156 |
| `map_buffer_on_submit` | **LATER**, with other readback work | One call less, same meaning | #550, #160 |
| Subgroups | **LATER**, optional accelerator only | Scan 1.6 times as fast, but not on production DX12, and one driver defect found | #589, #166 |
| 16-bit integers in storage | **LATER** | Works on the MX150 with Vulkan only; packing in `u32` does the same | #162 |
| 64-bit integers (`u64`, `i64`) | **LATER** | Work, but not on production DX12; no consumer needs them today | #159 |
| 64-bit atomics | **NO-GO** in production | Not on the Intel GPU or production DX12, and up to 6.6 times slower | #159, #170 |
| Subgroups or `u64` in the mass audit | **NO-GO** | The exact sum has 312 bits; the whole audit is about 10 % of the device time of a point run | #170 |
| `f64` coordinates or `f64` geometry | **NO-GO** | Vulkan only, no `exp`, `log` or `pow`, and split coordinates are already exact enough | #405, #571 |
| Budget threshold of the instance | **NO-GO** as a cohort policy | Also blocks device creation; the budget itself is not readable | #163, #577 |

Evidence: [record](wgpu-31-capabilities-601/record.json) with all inventories, check results, timings and hashes.
Probe: [`wgpu-capability-probe`](../../src/bin/wgpu-capability-probe.rs).

## 1. Availability

"24" means that `wgpu` 24.0.5 already had it. The columns to the right are what the adapter offered to `wgpu` 31.0.1
**and** what the probe ran with exact results. "-" means not offered.

| Capability | 24 | MX150 Vulkan | MX150 DX12, FXC (production) | MX150 DX12, DXC | UHD 630 Vulkan | WARP DX12, DXC | Lavapipe |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `SHADER_F64` | yes | passed | - | - | passed | - | passed, except one conversion (section 2) |
| `SHADER_INT64` | yes | passed | - | passed | passed | passed | passed |
| 64-bit atomics, min/max and all operations | yes | passed | - | passed | - | passed | passed |
| `SUBGROUP` | yes | passed | - | passed | **wrong result for one size** | passed | passed |
| `SUBGROUP_BARRIER` | yes | passed | - | - | passed | - | passed |
| Subgroup size, lanes | | 32 | | 32 | 8 to 32 | 4 | 8 |
| `SHADER_I16` | no: flag only | passed | - | - | passed | passed | passed |
| `SHADER_F16`, not run | no: flag only | - | - | - | offered | offered | offered |
| Immediates, largest size | yes, as push constants | 256 B | 128 B | 128 B | 256 B | 128 B | 256 B |
| `map_buffer_on_submit` | no | passed | passed | passed | passed | passed | passed |
| Allocator report | DX12 only | passed | passed | passed | passed | passed | passed |
| Budget threshold | no | passed | passed | passed | passed | passed | passed |
| Limited wait for one submission | no | used by every check | | | | | |

- **Improved, not new:** `wgpu` 24 on DX12 with FXC offered 64-bit atomics without 64-bit integers, which cannot
  work. `wgpu` 31 no longer does. DX12 also reports the real subgroup size now, instead of 4 to 128 everywhere.
- **Not available on any adapter here:** fixed subgroup sizes (`COMPUTE_PIPELINE_SUBGROUP_SIZE` is Metal only).
- **Production** requests `FLOAT32_FILTERABLE` and the core limits, on Vulkan and on DX12. The largest storage
  binding stays 2,147,483,644 bytes. The largest buffer on the MX150 with Vulkan is now 4,292,870,144 bytes.
  `wgpu` 24 reported no limit there. DX12 stays at 2,147,483,647.
- **Lavapipe** binds at most 128 MiB as storage. Large tests in CI have to respect that.
- **Not measured:** Metal, AMD, a discrete GPU newer than Pascal, native Linux with a hardware GPU.
- **UHD 630 with DX12 and DXC:** the device was lost in the 64-bit integer check of a trial run. This GPU drives
  the display, so the run was not repeated. The cause is unknown.

## 2. Double precision

- **Language:** `enable wgpu_f64;` is now required. `+ - * /`, `sqrt`, `inverseSqrt`, `fma`, `floor`, `round`,
  `min`, `max`, `clamp` and `mix` work. `exp`, `log`, `pow` and all angle functions are rejected. `wgpu` 24 accepted
  them and produced invalid SPIR-V.
- **Exactness:** all eight tested operations equal the host bit for bit on the MX150. The UHD 630 differs by one
  unit in the last place in the division, Lavapipe in `fma`. Lavapipe also removes the round trip
  `f64(f32(x))`, so a cast is no reliable rounding step there.
- **Cost on the MX150, 1,000,000 particles:**

| Kernel | Time | Relative |
| --- | ---: | ---: |
| Position update, one `f32` | 0.285 ms | 1.00 |
| Position update, `i32` cell and `f32` offset (production format of X and Y) | 0.474 ms | 1.66 |
| The same with `f64` arithmetic inside | 0.522 ms | 1.83 |
| Position update, one `f64` | 0.469 ms | 1.65 |
| 64 multiply-adds, `f32` | 0.298 ms | 1.00 |
| 64 multiply-adds, `f64` | 3.258 ms | 10.9 |

A position update costs memory traffic, not arithmetic, so `f64` costs the same as the split format. It also gives no
useful gain: after several hundred updates the split position was at most 0.000014 cells away from `f64`, the single
`f32` 0.0008 cells. The split format runs on every backend.

The last row matters for the vertical geometry. The `f32` row there is limited by memory, so the arithmetic itself
differs by more than the shown factor. The geometry needs `log` and `exp`, which would have to be written and
validated by hand. Moving it to `f64` on the GPU is therefore not useful. #405 stands: if height needs more precision,
use the metre index with an offset.

## 3. 64-bit integers and atomics

- `u64` and `i64` wrap modulo 2^64 on every adapter that offers them. 64-bit atomics wrap **silently** too.
- The min/max feature works on storage buffers only and returns no value. Addition needs the larger feature. Vulkan
  and DX12 offer both or neither, Metal only min/max.

| 1,000,000 additions | 9,801 cells, scattered | One cell |
| --- | ---: | ---: |
| `atomic<u32>` as today, can overflow | 0.199 ms | 0.092 ms |
| Two `atomic<u32>` with carry | 0.200 ms | 0.120 ms |
| `atomic<u64>` | 0.199 ms | 0.605 ms |

- **Concentration (#159, #41):** the pair with carry gives the exact 64-bit sum without any feature. The low word
  returns its old value; when the addition wraps, the high word gets one more. The point release is the "one cell"
  case, and there the pair is also much faster than `atomic<u64>`. The sum must be read after a barrier, because the
  two words are not updated together.
- **Mass audit and ledger (#170):** no change. The audit adds exactly in 13 digits of 24 bits, 312 bits in total.
  64 bits cannot hold that. Wider digits would only reduce part of about 10 % of the device time (point) or
  3 % (spread).
- **Particle identity:** a global `u64` identity would fit, but two `u32` words do the same on every backend. The
  RNG already uses words.

## 4. Subgroups and data formats

Reduction, exclusive scan, broadcast, shuffle and ballot were compared with the host for workgroups of 64, 256, 96
and 20 invocations.

- **The size is not known in advance.** `wgpu` creates Vulkan pipelines with varying subgroup sizes and does not
  request full subgroups. With 20 invocations the MX150 ran one subgroup of 20 active lanes, the UHD 630 one of 16
  and one of 4.
- **One driver gives wrong results.** On the UHD 630 with Vulkan, `subgroupShuffle` returned 0 for a workgroup of
  256, in every run. The other sizes passed. A production path with subgroups needs a self-test and a fallback.
- **Benefit:** prefix sums over blocks of 256 words take 0.29 ms per million words with subgroups and 0.46 ms with
  workgroup barriers.

For the sorting question of #589 this saves a fraction of a millisecond per pass. Wind sampling of the spread
population takes about 78 ms per step, the point release 4 ms
([#600](../benchmarks/wgpu-31-hardware-600.md#vulkan-shader-and-api-diagnostics)). So the memory order decides, not the scan. Recommended: one counting sort by column or
tile with 32-bit atomics, first on indices only. A histogram of 1,000,000 particles over 9,801 cells costs 0.199 ms.
Do not use sorts with chained scans (Onesweep): WGSL guarantees no progress between workgroups. The complete
advice is in [#589](https://github.com/Grodahn/flexpart-gpu/issues/589#issuecomment-8100833944).

**16-bit integers** have a stride of 2 bytes, and a record of two `u16` and one `f32` has 8 bytes. That works, but
the MX150 offers it with Vulkan only. For a hot record in #162, pack two values into one `u32`.

## 5. Runtime

| Today's code | What `wgpu` 31 allows | Benefit | Effort | Risk |
| --- | --- | --- | --- | --- |
| New uniform buffer and bind group per dispatch (#156) | One buffer with dynamic offsets, or immediates | 20 → 15 or 15 µs of host time per dispatch | small to medium | Buffer: a step in flight must not be overwritten. Immediates: a feature and 128 bytes on DX12 |
| Copy, submit, `map_async`, wait in `download_buffer_bytes` | `map_buffer_on_submit` | One call less; no saved wait | small | If the commands are never submitted, the callback is dropped. The caller must treat that as an error |
| One thread submits and waits | A second thread may submit during a wait | Basis for overlap | medium | Order of submissions must stay explicit |
| Limited wait of 59 s, device kept alive after a timeout | Still needed: a timeout ends the wait, not the work | none | - | Do not remove |
| `DeviceErrorScopes` | Scopes belong to a thread now | Tests can share a device without mixing their errors | small | Uncaptured errors and device loss are still shared |
| One submission and wait per ledger step (#550) | Needs no new feature: copy 1,568 bytes per step into one history buffer | Removes a readback per step | medium | Owned by #550 |

**Submit during a wait.** One thread waited for about 0.45 s of device work, a second one submitted an empty
command buffer. With `wgpu` 31 that took at most 0.16 ms, with `wgpu` 24 at least 298 ms. In `wgpu` 24 the wait
held the lock that `submit` needs. This shows that the CPU side can overlap; it does not make the GPU run two things
at once. For #573 the CPU lookahead stays the first step and does not need it.

**Parameters (#156).** Reusing one buffer is as fast as immediates and works everywhere. The transport run of
[#600](../benchmarks/wgpu-31-hardware-600.md) created 741 buffers for 96 steps, fewer than 8 per step. Even if all of
them went away, a step would save about 0.04 ms of host time. The full physics creates more and was not measured.

**Tests (#307).** Pipelines belong to a device. Reuse in tests therefore means sharing a device, which the
scopes per thread now make safer. The open crash with parallel WARP devices was not examined. `PIPELINE_CACHE`
exists on Vulkan only and already did in `wgpu` 24.

## 6. Memory

- **Allocator report:** works on every tested backend. An empty device on the MX150 with Vulkan reserves 151 MB and
  uses 0.5 MB. One particle buffer of 96 MB fits into the first block. The second one adds a block of 268 MB, so
  192.5 MB used are 419 MB reserved. DX12 reserves 470 MB at the same point.
- **Internal counters:** `buffers` is usable. `memory_allocations` stays 0 on Vulkan, because `wgpu` 31.0.1 never
  increments it. Use the report instead.
- **Budget:** `wgpu` has no public function to read the driver's budget. A threshold in percent only turns an
  allocation above it into an ordinary out-of-memory error. It also applies to the blocks of the device itself: on
  the MX150 no device opens below 8 % with Vulkan or 20 % with DX12.
- **Consequence for cohorts and weather cache:** plan with requested bytes and a reserve for whole blocks, as in
  [cohort planning](../cohort-planning.md#what-the-reserve-must-cover). Log the report next to the plan. A free-memory
  number from the driver is only a snapshot, because other programs and the desktop share the card. The limit of
  2,000,000,000 bytes stays. #600 has the full measurements.

## 7. Portability

Vulkan comes first, DX12 second, Metal later. Production DX12 uses FXC
([adapter selection](../../src/gpu/adapter.rs)), and FXC offers none of `f64`, `u64`, subgroups or `i16`. So every one of these
features would need a second shader path there, or a change to DXC with its own DLL and its own validation. Each optional
path would also need its own proof of equal results. The gains above do not pay for that. The portable WGSL path stays
the only production path.

## 8. Limits of this audit

- The kernels are small and isolated. Only the MX150 was timed, with three processes on Vulkan and one on DX12 with DXC, which agrees except for the
  host times. Tables show the median of the Vulkan processes. Relative times apply to this card.
- Checks compare every result word with the host. A capability that is not offered is reported as unsupported.
- The failed checks on the UHD 630 and Lavapipe are findings and stay in the record as failures.
- The sources are the published crates `wgpu`, `wgpu-core`, `wgpu-hal`, `wgpu-types` and `naga` of both versions.
  Metal statements come from these sources only.

## Reproduction

```text
cargo build --release --locked --bin wgpu-capability-probe
WGPU_BACKEND=vulkan PROBE_ADAPTER=MX150 wgpu-capability-probe inventory <new.json>
WGPU_BACKEND=vulkan PROBE_ADAPTER=MX150 wgpu-capability-probe checks <new.json>
WGPU_BACKEND=vulkan PROBE_ADAPTER=MX150 wgpu-capability-probe timing <new.json>
```

`WGPU_BACKEND=dx12` selects DX12 with FXC; `PROBE_DXC=<path of dxcompiler.dll>` selects DXC. Hold
`gpu-measurement.lock` for `timing`, and do not compile meanwhile. It takes about 25 s.
