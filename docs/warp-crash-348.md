# WARP crash of the forward ledger audit (#348)

> #505 replaced the reduction described here with [exact sums](mass-ledger.md#exact-mass-sums). The
> rule still holds: every lane reaches every barrier, and no lane returns early before one.

Result: one dispatch crashes the Windows software adapter (WARP):
`forward mass audit`, the shader
[`forward_mass_ledger.wgsl`](../src/shaders/forward_mass_ledger.wgsl). WARP
wrongly executes an early `return` that stands before a later workgroup barrier.
The shader no longer returns there. The deposition test then passes on WARP in
all three driver modes.

A second problem showed after that fix: WARP needed about 30 s of one CPU core to
compile this shader, and the test failed on a busy host. That is
[fixed too](#the-slow-compile), so the test no longer needs an idle host. One
test thread is still required on WARP ([#307](integration-crash-307.md)).

Evidence level: device and test execution on one Windows host. It is not parity
evidence. Data: [`evidence.json`](warp-crash-348/evidence.json).

## Which dispatch

The test submits dispatches 7 to 144 of its first accepted forward step in one
command buffer ([trace](warp-crash-348/dispatch-trace.txt)). A diagnostic copy of
`wgpu` ([patch](warp-crash-348/wgpu-dispatch-probe.patch)) numbered them and left
some out. Each row is two runs of the unchanged shaders.

| Dispatches that ran | Crashed |
| --- | --- |
| 0 to 142 | 0 of 2 |
| 0 to 143 | 2 of 2 |
| All except 143, `forward mass audit` | 0 of 2 |
| All except 142, `langevin_fused_pipeline` | 2 of 2 |
| All except 144, `forward particle publication` | 2 of 2 |
| Only 143 | 1 of 2 |

Runs without a crash stop at a test assertion, because results are missing.
Every crash has the fault address of the issue, `d3d10warp.dll+0x3aba7d`
([stack](warp-crash-348/warp-audit-stack.txt)). `test_forward_mass_ledger_production`
crashed at the same address, so every production forward step on WARP was exposed.

## Which shader construct

[`minimal.wgsl`](warp-crash-348/minimal.wgsl) has no project code. Lane 0 sets a
flag, all lanes load it with `workgroupUniformLoad`, and all return if it is 0.
Otherwise they write workgroup memory, pass one more barrier, and lane 0 stores
the result. [`minimal-gated.wgsl`](warp-crash-348/minimal-gated.wgsl) differs only
in that it tests the flag after the last barrier.

| Adapter | Early return | Test after the barrier |
| --- | --- | --- |
| WARP, DX12 | 54 crashed, 5 wrong, 1 correct of 60 | 60 of 60 correct |
| NVIDIA MX150, DX12 | 16 of 16 correct | 16 of 16 correct |
| NVIDIA MX150, Vulkan | 10 of 10 correct | 10 of 10 correct |

- **WARP does not only crash.** With flag 0, some runs ended normally but had
  executed the code behind the `return` in all 300 dispatches. For the ledger that
  would mean that a rejected run goes on to change its inventory.
- **Whose defect.** The DX12 runs use the same Microsoft compiler (FXC) for both
  adapters. Its bytecode holds the `ret` in the right place, and the NVIDIA driver
  executes it correctly. The defect is in WARP 10.0.26100.10248, not in the WGSL.
- `forward_mass_ledger.wgsl` was the only shader with this pattern.
  `compaction.wgsl`, the only other one with workgroup barriers, has no early
  return before them.

## The fix

All lanes now reach every barrier. A rejected ledger scans no particle and
returns after the reduction, before anything is written, as before. No equation,
tolerance, check or stored value changed.

| Check | Result |
| --- | --- |
| Deposition test on WARP, unchanged shader | 1 of 11 clean, 10 crashed |
| Deposition test on WARP, fixed shader, production mode | 4 of 4 clean |
| Same, separated validation (`FLEXPART_GPU_VALIDATION=1`) | 2 of 2 clean |
| Same, compaction (`FLEXPART_GPU_COMPACTION=1`) | 2 of 2 clean |
| `test_forward_mass_ledger_production` on WARP, fixed shader | 1 of 1 clean, before the fix 0 of 1 |
| Deterministic forward tests on WARP, with a rejected ledger step | 5 of 5 tests passed, 1 run |
| Deposition test on NVIDIA Vulkan, all three modes | 3 of 3 clean |
| Ledger records of old and new shader on NVIDIA Vulkan | Identical in all 9 cases |

These runs still used the slow compile below.

## The slow compile

- **Cause.** `wgpu` adds code that sets workgroup memory to zero before a shader
  starts. For this shader that is 396 of 825 instructions. With it the whole test
  took 39 s on WARP, without it 8 s. The original shader was as slow (25 s in a
  clean run), and it crashed with or without the zeroing.
- **Effect.** With several WARP processes or other heavy load, one submission took
  more than 60 s. `wgpu` 24.0.5 then treats it as complete, the ledger status reads
  as not committed, and the run ends with `MassLedgerUnavailable`. 13 of 16 runs
  under load failed like this. It was no deadlock: with only that limit raised,
  three parallel runs all passed.
- **Fix.** The audit pipeline no longer asks for the zeroing. The shader does not
  need it, because it writes all workgroup memory before any lane reads it. A later
  change to the shader must keep this. All other pipelines still zero.

| Check with both fixes | Result |
| --- | --- |
| Deposition test on WARP, three processes at once, three driver modes | 9 of 9 clean, 6 to 9 s each |
| Same, next to a full build that loaded the host up to 100 % | 9 of 9 clean, 7 to 14 s each |
| `test_forward_mass_ledger_production` on WARP | 1 of 1 clean, 43 s instead of 509 s |
| Deterministic forward tests on WARP, with a rejected ledger step | 5 of 5 tests passed, 41 s instead of 422 s |
| Ledger records against the original shader on NVIDIA Vulkan | Identical in all 9 cases |

### Why the shader does not need the zeroing

The workgroup size is fixed at 64, and each audit dispatches exactly one workgroup.
No override or runtime setting changes either. The shader has three workgroup
variables. "Phase" is the code between two barriers:

| Phase | `proceed` | `subtotals[64]`, `first_fault[64]` |
| --- | --- | --- |
| 1. Decision | Lane 0 writes it on every path | Not used |
| 2. `workgroupUniformLoad` | All lanes read it; the call has a barrier before and after | Not used |
| 3. Scan | Not used | Each lane writes its own element, also after a rejection or with no particle |
| 4. Six reduction steps, stride 32 to 1 | Not used | Lane `i < stride` reads `i` and `i + stride`, and writes `i`. No lane writes `i + stride` in that step |
| 5. Decision of lane 0 | Not used | Lane 0 reads element 0 |

So every element is written before its first read, with a barrier between them, and
no element is written by one lane while another lane uses it. A rejected ledger
takes the same phases. The largest index is 63.

The device confirms it: a test shader first filled all three variables with NaN and
wrong values. Its nine ledger records are identical to those of the normal shader,
on NVIDIA Vulkan and on WARP. `wgpu` applies the option to one pipeline only, and
the audit pipeline is the only one that sets it.

### Repeat after merging `main`

Another local `cargo test` loaded the host during most of these runs, so the times
show the effect but are not performance values.

| Check | Crash fix only | Both fixes |
| --- | --- | --- |
| Deposition test on WARP, one process, three modes | 6 of 6 clean, 30 to 73 s | 6 of 6 clean, 9 to 13 s |
| Same, three processes at once | 0 of 3 clean, all timed out | 9 of 9 clean, 9 to 18 s |
| `test_forward_mass_ledger_production` on WARP | 1 of 2 clean, 356 s; one timed out | 1 of 1 clean, 73 s |
| Deterministic forward tests on WARP | 1 of 2 clean, 319 s; one failed | 1 of 1 clean, 51 s |
| Deposition test on NVIDIA Vulkan, three modes | 3 of 3 clean | 3 of 3 clean |

The unchanged shader crashed in 2 of 2 WARP runs.

**Remaining limit.** The 60 s limit of `wgpu` still exists.
The one failed deterministic run shows its effect: no error came up, but the
particle readback held zeros, and only a test assertion noticed. The ledger status
failed visibly in this case; a plain buffer download did not. Since then a download
whose wait reaches this limit returns `ReadbackTimedOut`
([test](../tests/readback_timeout.rs)). A wait without a
readback returns `DeviceWaitTimedOut` ([test](../tests/device_wait_timeout.rs)).

## Repeat the experiment

Build [`reproduce.rs`](warp-crash-348/reproduce.rs) as its own crate, then:

```bash
reproduce docs/warp-crash-348/minimal.wgsl 300 0        # crash, or [0, 1, 300]
reproduce docs/warp-crash-348/minimal-gated.wgsl 300 0  # [0, 0, 0]
```

The test itself:

```bash
WGPU_BACKEND=dx12 FLEXPART_GPU_SOFTWARE=1 cargo test --lib deposition_production_tests -- --nocapture --test-threads=1
```
