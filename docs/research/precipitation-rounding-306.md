# Precipitation rounding on the NVIDIA MX150 (#306)

**Result: the difference comes from the f32 division of the adapter. The kernel is correct and stays unchanged.**
On the MX150, `x / y` gives the same bits as `x` times a device reciprocal of `y`. For the divisor of
the control case, 1200 s, that reciprocal is one f32 step too small. Five of ten control rates therefore end one step below
the original. WGSL allows this, and it is far inside the comparison policy that #119 prescribes.

The failing test demanded equal bits, which no contract does. #370 had already replaced that comparison with the
policy of #119. This note adds the missing reproduction and the measured cause.

Evidence level: isolated kernel on real devices, plus the existing production-path tests. No parity claim.

## 1. Reproduction with wgpu 31.0.1

The test itself passes since #370, three of three times on both adapters. The bits behind it still differ as reported in
#295, #298, #299, #300 and #304. The control is the original case `arithmetic-control` of
[the pinned 11.2 fixture](../../fixtures/interpolation/precipitation-temporal-v2.json): position (1.25, 0.5), bracket 3600 s.

| Index | Rate | dt1 [s] | Numerator | Original | MX150 | Difference [mm/h] | ULP |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 0 | LSP | 0 | 11700 | 9.75 `411c0000` | `411c0000` | 0 | 0 |
| 1 | CP | 0 | 1800 | 1.5 `3fc00000` | `3fbfffff` | -1.19e-7 | -1 |
| 2 | LSP | 900 | 101700 | 84.75 `42a98000` | `42a97fff` | -7.63e-6 | -1 |
| 3 | CP | 900 | 2700 | 2.25 `40100000` | `40100000` | 0 | 0 |
| 4 | LSP | 1800 | 191700 | 159.75 `431fc000` | `431fc000` | 0 | 0 |
| 5 | CP | 1800 | 3600 | 3.0 `40400000` | `403fffff` | -2.38e-7 | -1 |
| 6 | LSP | 2700 | 281700 | 234.75 `436ac000` | `436abfff` | -1.53e-5 | -1 |
| 7 | CP | 2700 | 4500 | 3.75 `40700000` | `406fffff` | -2.38e-7 | -1 |
| 8 | LSP | 3600 | 371700 | 309.75 `439ae000` | `439ae000` | 0 | 0 |
| 9 | CP | 3600 | 5400 | 4.5 `40900000` | `40900000` | 0 | 0 |

| Adapter | Driver | Control lanes that differ | Repeats | Record |
| --- | --- | --- | --- | --- |
| GeForce MX150, Vulkan | 582.42 | 5 of 10, each -1 ULP | 3 processes with 3 runs each, same bits | [json](precipitation-rounding-306/hardware_gpu-vulkan-10de.json) |
| GeForce MX150, DX12 (FXC) | 32.0.15.8242 | the same 5 | 1 process with 3 runs, same bits | [json](precipitation-rounding-306/hardware_gpu-dx12-10de.json) |
| Microsoft Basic Render Driver (WARP), DX12, selected with `FLEXPART_GPU_SOFTWARE=1` | 10.0.26100.10248 | none | 3 processes with 3 runs each, same bits | [json](precipitation-rounding-306/software_wgsl-dx12-1414.json) |

The old builds with `wgpu` 24 were not run again. The mechanism is in the adapter, and the present state shows it.

## 2. First operation that differs

The [probe](https://github.com/Grodahn/flexpart-gpu/blob/8920b237a1ff536f71885eb578311b6651803b28/src/gpu/precipitation_temporal/rounding_probe.rs) runs every step of
`(r0*dt2 + r1*dt1) / (dt/3)` alone, on operands that the host rounded according to IEEE 754.

**In the five failing lanes only the last division differs:**

| Step | Result on the MX150 |
| --- | --- |
| #87 samples (weights 0.375, 0.125, 0.375, 0.125) | exact: 3.25, 103.25, 0.5, 1.5 |
| `dt / 3` | exact: 1200 |
| Numerator | exact in all ten lanes |
| `1 / 1200` | `3a5a740d` instead of `3a5a740e`: one step too small |
| `numerator / 1200` alone | already the bits of the production result |

Production pass, whole expression in one probe pass, and the division alone give the same bits. The probe
therefore does not change the effect.

**16,384 generated operand sets** show the general behavior (rates up to 100 mm/h, brackets of 1 to 12 hours, so 12
different divisors). The numbers count results with equal bits.

| Compared formula | MX150 Vulkan | MX150 DX12 | WARP |
| --- | --- | --- | --- |
| Products, sum and `dt / 3`, each alone, equal IEEE 754 | all | all | all |
| Quotient equals the IEEE 754 quotient | 11,298 | 11,298 | all |
| Quotient equals numerator times **device** reciprocal | **all** | **all** | 12,756 |
| Quotient equals numerator times IEEE 754 reciprocal | 11,739 | 11,739 | 12,756 |
| Numerator equals separate products and sum | 13,654 | 13,702 | all |
| Numerator equals a fused `r0*dt2 + (r1*dt1)` | **all** | 12,794 | 13,654 |
| Numerator equals a fused `r1*dt1 + (r0*dt2)` | 12,794 | **all** | 13,702 |

What this shows, and what it does not:

- **Division:** proven as the cause of the reported failure. "Numerator times reciprocal" is an observed equality of
  bits. The machine code of the driver was not inspected.
- **Fused multiply-add:** happens on the MX150, although the WGSL source has separate operations. The two backends fuse
  a different product. It changes about one numerator in six by one step, but **not** in the control lanes,
  because their products and sums are exact. It did not cause the reported failure.
- **Order of operations:** the same as in the original. No reordering was needed to explain any result.
- **Largest total difference** to the IEEE 754 result: 3 ULP on the MX150, 0 on WARP.
- **Horizontal sampling:** exact in the control lanes. Its rounding for other weights was not measured here; #87 owns it.

## 3. Which comparison applies

Original: FLEXPART 11.2 `d511c8cf`, `interpol_mod.f90:1307-1321,1554-1555`. The
[kernel](https://github.com/Grodahn/flexpart-gpu/blob/8920b237a1ff536f71885eb578311b6651803b28/src/shaders/precipitation_temporal.wgsl) has the same operations in the same order.

| Quantity | Rule | Source |
| --- | --- | --- |
| Rates in mm/h against the original | abs(c-o) <= 1e-6 + 1e-5 abs(o) | #71, prescribed by #119 and #207 |
| Order of operations, division by `dt/3` | as in the original | [#119](../precipitation-time-sampling.md#original-arithmetic-and-source-crosswalk) |
| Equal bits across adapters | **not** required unless the owning issue says so | [GPU contract](../GPU_CONTRACT.md#evaluation-order) |
| Resident lanes (#227) against the batch interface (#119) on one adapter | equal bits | [#227](../precipitation-resident-sampling.md) |
| Member times, memory pair, window limits | exact integers | #207, #119 |
| Status words; rejected rates stay NaN | exact | #119, #227 |
| Three admitted packing decreases | exactly `+0.0` | #216, #219 |

- The old test was **stricter than the contract**. The current test uses the #71 rule and keeps status and NaN checks exact.
- The candidate does **not** violate the arithmetic. WGSL section 15.7.4 allows 2.5 ULP for `x / y`, and section 15.7.5
  allows fusion.
- The rule has enough room: rates are not negative, so nothing cancels. Two divisions with 2.5 ULP each and the
  rounding of products and sum stay below 1e-6 relative, a tenth of the relative part of the rule.

## 4. Decision

No production change. A corrected division would add operations to remove a difference that the contract allows, and
#119 forbids replacing the expression with another one. No tolerance was added or widened.

#696 archived the operation trace and its adapter-specific attribution. The software workflow still
runs `test_precipitation_temporal_original_arithmetic_and_fatal_status`, which exercises the same
ten control rates through #87 and the production #119 shader under the #71 policy. It also checks
the fatal status word and rejected NaN lanes. The genuine FLEXPART 11.2 #119 same-encoder replay,
fresh matched-original audit, and #207 member reconstruction/device replay remain the active gates.
The isolated operation and generated-operand checks retain their historical readbacks.

## 5. Historical source and readback verification

The source revision is [`8920b237a1ff536f71885eb578311b6651803b28`](https://github.com/Grodahn/flexpart-gpu/tree/8920b237a1ff536f71885eb578311b6651803b28) with wgpu 31.0.1.
At that revision, `Probe::new` passed the raw `rounding_probe.wgsl` string through
`GpuContext::load_shader` to wgpu. Each traced operation used an entry point in that module.
The control used four separate #87 horizontal dispatches followed by the #119 temporal dispatch in
the same encoder. The horizontal and temporal modules each loaded their own `include_str!` bytes.
The trace shader was compiled separately from both production modules.

| Source | Byte representation | SHA-256 |
| --- | --- | --- |
| `src/gpu/precipitation_temporal/rounding_probe.wgsl` | LF Git blob and registered probe input | `b5d820f19098a1c678784665db40e7ace5842e8b730e1b9238afcf3db3d4aca4` |
| `src/shaders/precipitation_temporal.wgsl` | LF Git blob | `a39355e52e04321821eb6ad40183de3cda23a128d8ea12b6bf2a32140445a688` |
| `src/shaders/precipitation_temporal.wgsl` | CRLF checkout bytes recorded by all three readbacks | `b25bb0a572099a462b55cf5cb155afbe3f95e201368777744df8415d4431da68` |
| `src/shaders/horizontal_interpolation.wgsl` | LF Git blob for the #87 stage | `c6daee5c81c64c07e7ac100a30c929841d4c8025846a9c22e6f32b8ab15b3164` |

The three retained JSON readbacks have the following SHA-256 values over their Git blob bytes.
Compare the two shader fields in each file with the registered LF probe and CRLF temporal entries above.

| Readback | SHA-256 |
| --- | --- |
| `hardware_gpu-dx12-10de.json` | `8721fc1b448e12d50a1c38dce15800972e8de92b417fa3617fcc602c8ca8dd33` |
| `hardware_gpu-vulkan-10de.json` | `0d9e7284482178ab73a2ce1b451923847f1e4fff09b921558b7a182400485c81` |
| `software_wgsl-dx12-1414.json` | `e07db17e77df9e1ca6e3c6361a3297482cb3d4c16919fdef0d0ba351f518bfcf` |

### Reproduce the archived trace

Use a detached worktree and preserve the mixed line endings before compiling. This PowerShell
recipe selects the same DX12 software adapter class as the WARP record. The test writes a separate
readback under the historical checkout's `target/ci-gate/precipitation-rounding/`.

```powershell
$revision = '8920b237a1ff536f71885eb578311b6651803b28'
git -c core.autocrlf=true worktree add --detach ../precipitation-rounding-306 $revision
Set-Location ../precipitation-rounding-306
$probe = 'src/gpu/precipitation_temporal/rounding_probe.wgsl'
$production = 'src/shaders/precipitation_temporal.wgsl'
python -c "from pathlib import Path; p = Path('$probe'); p.write_bytes(p.read_bytes().replace(bytes([13, 10]), bytes([10])))"
if ((Get-FileHash $probe).Hash -ne 'b5d820f19098a1c678784665db40e7ace5842e8b730e1b9238afcf3db3d4aca4' -or
    (Get-FileHash $production).Hash -ne 'b25bb0a572099a462b55cf5cb155afbe3f95e201368777744df8415d4431da68') {
    throw 'Archived shader bytes do not match the recorded readbacks'
}
$env:WGPU_BACKEND = 'dx12'
$env:FLEXPART_GPU_SOFTWARE = '1'
cargo test --locked --lib gpu::precipitation_temporal::rounding_probe::test_precipitation_temporal_rounding_is_attributed_per_operation -- --exact --nocapture --test-threads=1
```

The two MX150 records used the explicit Vulkan and DX12 backends on the hardware and drivers listed
in section 1. The original hardware runs held `Target/gpu-measurement.lock`. Adapter-specific bit
patterns depend on the driver and backend.
