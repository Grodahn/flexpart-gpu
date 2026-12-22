# Numerical attribution of the W slope correction (#313)

## Diagnostic matrix

Support: the frozen `M1-ERA5-DET-320` wind support, 12 wind columns with 136
strict interior slots each, plus both endpoints. The inputs are the archived
11.2 observations of [#325](m1-rebaseline-11.2-325.md): shared target, native
center heights of the 12 stencil cells, prepared U/V and remapped W of both
sides. The prepared U/V are frozen diagnostic operands; #312 owns their origin.

An exploratory offline replay of these archives preceded this matrix. It
already pointed at the native heights. The matrix fixes what the original
routine and the device must show before that reading counts as evidence.

| Step | Original FLEXPART 11.2 | Production WGSL |
| --- | --- | --- |
| Baseline | full, zero, X-only and Y-only W | same four controls, plus the ordinary #294 harness twice |
| Direct term | same routine with zero native motion, so W starts at 0 | same shader with initial W = 0 |
| Neighbor heights (N) | one-factor and combined with C, T | all 32 combinations of N, C, T, U/V and remapped W |
| Current-column heights (C) | as above | as above |
| Shared target (T) | as above | as above |
| Prepared U/V | equal native winds at both bracket ends; a slot counts only if the routine returns the requested bits | direct input |
| Metric | routine returns its own `1/cos` for unit slope, wind and spacing | stored intermediates |
| Origin of the heights | original integration with candidate T, q, surface values, and all three | host replay of the candidate integration, bit-checked per column |

Rules: the #186/#188 policy 1e-6 m/s + 1e-5 * max(|GPU|, |original|) is
unchanged. The device runs the unmodified shader. An instrumented copy only
adds stores and must return identical W bits. A missing operand, adapter or
output blocks the affected step.
