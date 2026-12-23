# WARP crash of the forward ledger audit (#348)

Result: one dispatch crashes the Windows software adapter (WARP):
`forward mass audit`, the shader
[`forward_mass_ledger.wgsl`](../src/shaders/forward_mass_ledger.wgsl). WARP
wrongly executes an early `return` that stands before a later workgroup barrier.
The shader no longer returns there. The deposition test then passes on WARP in
all three driver modes.

One limit remains: WARP needs about 30 s of one CPU core to compile this shader.
On a busy host that exceeds a fixed 60 s wait in `wgpu`, and the test fails.
See [supported configuration](#supported-configuration).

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

## Supported configuration

Run a WARP test alone, on a host with a free CPU core.

- The generated zeroing of the shader's workgroup memory causes the long compile.
  Without it the whole test took 8 s instead of 39 s. The unchanged shader is as
  slow (25 s in a clean run), and it crashes with or without the zeroing.
- With several WARP processes or other heavy load, the submission exceeds 60 s.
  `wgpu` 24.0.5 then treats it as complete, the ledger status reads as not
  committed, and the run ends with `MassLedgerUnavailable`. This fails visibly.
  13 of 16 runs under such load ended like this; the other 3 passed.
- It is not a deadlock. With only that limit raised, three parallel runs all
  passed, after 80 to 87 s.

This is the remaining open result of #348 in
[`open-findings.json`](open-findings.json).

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
