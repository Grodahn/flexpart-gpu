# Numerical attribution of the W slope correction (#313)

Verdict: the 100 full-W, 90 X-slope and 54 Y-slope exceedances come from the
**native heights of the neighbor columns**. The slope formula, bracket search,
U/V, shared target, metric and WGSL arithmetic each stay far inside the limit.
The production comparison remains `INPUT_MISMATCH`; nothing here corrects it.

Evidence level: direct pinned-routine and WGSL attribution on frozen diagnostic
operands. It is neither physics nor trajectory parity. Reference: FLEXPART 11.2
`d511c8cf…` in `resolute-eccodes-2.34.1`, case `M1-ERA5-DET-320`. Device: NVIDIA
GeForce MX150, Vulkan, driver 582.42.

- [report.json](report.json): all statistics, identities and hashes
- [observations.zip](observations.zip): raw binary32 words and `rows.csv`, the
  signed error table per member, column, slot and direction
- [attribute.py](attribute.py), [controls](test_attribute.py),
  [original probe](original_probe.f90), [runner](run_original.sh),
  [device and host probes](../../tests/m1_w_slope_attribution.rs)

## Baseline

Two fresh runs of the ordinary #294 harness reproduce the archived #325 device
streams byte for byte. The original probe, built in the modern environment,
returns the archived U, V and four W controls bit for bit.

| Quantity | Rows | Outside policy | Signed error range (m/s) |
| --- | ---: | ---: | --- |
| Full W | 1,656 | **100** | −4.42e-6 … +7.26e-6 |
| X-slope (X-only minus zero) | 1,632 | **90** | −4.42e-6 … +7.26e-6 |
| Y-slope (Y-only minus zero) | 1,632 | **54** | −1.82e-6 … +1.67e-6 |
| Zero-slope W | 1,656 | **0** | −2.12e-7 … +3.73e-7 |

Target endpoints carry no correction on either side, and every device column
status is complete.

## Slope error or subtraction rounding?

With zero native motion, both the original routine and the unmodified shader
return the slope term itself. No subtraction is involved.

| | X | Y |
| --- | ---: | ---: |
| Largest rounding from subtracting two W values, original | 7.5e-9 | 7.5e-9 |
| Largest rounding from subtracting two W values, device | 7.5e-9 | 7.5e-9 |
| Exceedances from the differences | 90 | 54 |
| Exceedances from the direct terms | 89 | 54 |

The exceedances are genuine errors of the term. Subtraction only decides one
borderline X row.

## Contribution of each factor

Largest effect of replacing one original operand by the candidate operand, on
the device. The last column restores that operand to the original in the full
candidate run and counts what remains.

| Factor | X (m/s) | Y (m/s) | Exceedances alone, X / Y / full | Remaining when restored, X / Y / full |
| --- | ---: | ---: | --- | --- |
| **Neighbor heights** | **7.27e-6** | **1.82e-6** | **90 / 54 / 100** | **0 / 0 / 0** |
| Prepared U/V | 3.7e-8 | 1.8e-8 | 0 / 0 / 0 | 90 / 54 / 100 |
| Current-column heights (weights) | 2.6e-8 | 5.6e-9 | 0 / 0 / 0 | 90 / 54 / 100 |
| Shared target (weights) | 2.3e-10 | 2.3e-10 | 0 / 0 / 0 | 90 / 54 / 100 |
| WGSL arithmetic, all operands original | 1.5e-8 | 7.5e-9 | 0 / 0 / 0 | not applicable |
| of which inverse cosine | 1.5e-8 | 0 | 0 / 0 | not applicable |
| Interaction of all factors | 1.5e-8 | 7.5e-9 | 0 / 0 | not applicable |

- On the failing rows the neighbor heights supply 99.3 % to 100.6 % of the error.
- The original routine gives the same picture with the same substitutions.
  Its U/V control covers 1,333 X and 1,317 Y rows, because only there can the
  routine be made to return the requested U/V bits. The device covers all rows.
- No substitution changes a selected bracket. Remapped W contributes at most
  3.7e-7 m/s to full W.

## First differing operation

**Inside the slope calculation, with identical operands.** Bracket indices,
`dz1`, `dz2`, the four central differences and `dxconst`/`dyconst` agree bit for
bit in all 1,632 rows. The first difference is the sum `dz1 + dz2` in 5 rows,
then the division by `dz` in 662 X and 602 Y rows. The device inverse cosine is
one ULP low at both latitudes (1.49447656 against 1.49447668 at 48.00°N). All of
this together stays below 1.5e-8 m/s.

**In the operands that cause the exceedances.** The heights are already
different when they reach the shader. Pressure, temperature and the surface
values agree bit for bit in all 36 columns. Two operations differ:

1. **Conversion of specific humidity to binary32.** #312 found the same defect independently. The staged ERA5 snapshot
   stores humidity as binary64 decimal text. Some values lie exactly between two
   binary32 numbers. The candidate rounds the text directly; the original rounds
   the binary64 value. This explains all 439 differing humidity words of 4,932.
   Only one changes a virtual temperature: 21 UTC, column (25, 20), slot 14.
   The layer thickness contains `ΔTv / ln(Tv₂/Tv₁)`, which amplifies that single
   ULP to 1.74 mm. The offset is carried to every level above.
2. **The binary32 logarithm in the hypsometric integration.** For equal
   arguments, the candidate (`f32::ln`, Windows `ucrtbase` `logf`) and the
   original (glibc `logf`) differ by one ULP in 300 pressure and 200 temperature
   logarithms of 4,932 each. In 37 layers this is the first cause of a changed
   height step.

The first full-W exceedance (21 UTC, column (24, 20), slot 39) is the humidity
offset of its eastern neighbor. It gives +1.288e-6 of the +1.289e-6 m/s error.

| Cause corrected, device run | X | Y | Full W |
| --- | ---: | ---: | ---: |
| Humidity rounding only | 47 | 54 | 74 |
| Logarithm only | 59 | 0 | 48 |
| Both (original heights) | 0 | 0 | **0** |

A correctly rounded logarithm would not help. The original deviates from
correct rounding in 443 of 9,864 words, the candidate in 87. A correction has to
reproduce the original's logarithm. That is feasible on any platform: glibc's
`logf` algorithm in plain binary64 arithmetic returns all 9,864 original words
([test](test_attribute.py)).

## Observed values and limits for #292

One ULP of a neighbor height, carried through both bracket ends, already exceeds
the unchanged limit in 426 X rows (from slot 97) and 191 Y rows (from slot 111).
There the policy effectively requires bit-identical neighbor heights. These are
observations on this support, not a general error bound, and they do not justify
a changed tolerance. No exceedance lies on a slot the diagnostic trajectory
samples.

## Recommendation

Keep `interior_w_slope.wgsl` unchanged. Correct the two causes separately:

1. round the staged humidity through binary64, as the original reader does
   ([#422](https://github.com/Grodahn/flexpart-gpu/issues/422));
2. use one platform-independent binary32 logarithm that reproduces the
   original's results in the height integration ([#424](https://github.com/Grodahn/flexpart-gpu/issues/424)).

**Not established.** The candidate was not run on Linux. Rust documents
`f32::ln` as platform-dependent, so its heights may differ there. The support is
regional, with four columns and three analyses.

**File location.** The diagnostics sit in one directory outside the scan scope of
the shared [reference inventory](../reference-inventory-v1.json), because that
file is being changed by the parallel legacy cleanup. They are not registered
there and not wired into CI. `attribute.py` reads the committed
`fixtures/etex/m1-rebaseline-11.2-v1` archives without changing them.

## Diagnostic matrix

An exploratory offline replay of the #325 archives already pointed at the native
heights. The matrix was then committed before the probes ran.

| Step | Original FLEXPART 11.2 | Production WGSL |
| --- | --- | --- |
| Baseline | full, zero, X-only and Y-only W | same four controls, plus the ordinary #294 harness twice |
| Direct term | same routine with zero native motion | same shader with initial W = 0 |
| Neighbor heights, current-column heights, shared target | alone and combined | all 32 combinations with U/V and remapped W |
| Prepared U/V | equal native winds at both bracket ends | direct input |
| Metric | routine returns its own `1/cos` for unit slope, wind and spacing | stored intermediates |
| Origin of the heights | original integration with candidate T, q, surface values, and all three | host replay, bit-checked per column |

The prepared U/V are frozen diagnostic operands; #312 owns their origin. The
original routines and the shader are unmodified. An instrumented shader copy
only adds stores and returns identical W bits. A binary32 replay of the slope
code matches the original routine bit for bit in all nine scenarios. All
original and device runs were repeated with identical bytes.

## Reproduction

Offline, from the committed raw words:

```text
python docs/w-slope-attribution-313/attribute.py verify
python docs/w-slope-attribution-313/test_attribute.py
```

The controls reject a wrong neighbor, native index, height datum, metric, sign
or hash, and missing, foreign or changed words.

Full replay in Bash, with the #320 reader inputs and the #374 staged members in
`$FLEXPART_DATA_ROOT` and a fresh `$RUN` whose parent holds `build-status.json`:

```bash
D=docs/w-slope-attribution-313
python scripts/oracle_ci_images.py fortran --status-output "$RUN/../build-status.json"
# Set BUILD to the artifacts directory and IMAGE to the image ID from that status file.
python $D/attribute.py stage --output "$RUN/operands"

export FLEXPART_GPU_BACKEND=vulkan WGPU_BACKEND=vulkan FLEXPART_GPU_SOFTWARE=0
export FLEXPART_313_MEMBERS="$FLEXPART_DATA_ROOT/Target/issue-374/members" FLEXPART_313_THERMO="$RUN/operands"
probe() { mkdir -p "$RUN/$2"; FLEXPART_313_OPERANDS="$RUN/$1" FLEXPART_313_DEVICE="$RUN/$2" \
  cargo test --locked --test m1_w_slope_attribution test_w_slope_factor -- --ignored; }
cargo test --locked --test m1_w_slope_attribution test_w_slope_height -- --ignored

for run in original original-repeat; do
  mkdir -p "$RUN/$run"
  docker run --rm --network none -v "$BUILD:/build:ro" -v "$PWD:/repo:ro" \
    -v "$FLEXPART_DATA_ROOT/Target/issue-266/reader-review-4:/era5:ro" \
    -v "$RUN/operands:/operands:ro" -v "$RUN/$run:/out" "$IMAGE" bash /repo/$D/run_original.sh
done
probe operands device; probe operands device-repeat
for cause in humidity logarithm; do
  python $D/attribute.py counterfactual --run "$RUN" --cause $cause
  probe operands-$cause device-$cause
done
python $D/attribute.py analyze --run "$RUN" --members "$FLEXPART_313_MEMBERS" --output "$RUN/report"
```

Contains modified Copernicus Climate Change Service information 2026.
Data source ERA5 Complete, DOI `10.24381/cds.143582cf`.
