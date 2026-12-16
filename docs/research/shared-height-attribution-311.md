# Numerical attribution of the shared AGL target (#311)

## Diagnostic matrix

Use the first ERA5 analysis of M1-ERA5-DET-277, at 1994-10-23 21:00 UTC.
Compare the original and canonical candidate from the artificial ground
upward. Align shared slot k with Fortran k+1 and ERA5 model level 138−k
for k=1…137. Treat the ground as slot zero with no ERA5 model level.

Use the unchanged original and candidate runs to qualify the observations.
Compare native and target f32 bits before evaluating any substitutions.
A diagnostic observation that changes the corresponding baseline remains
unqualified. Run the following variants from the same frozen inputs:

| Variant | Factor changed relative to the ordinary candidate replay |
| --- | --- |
| Original pressure | Substitute the measured original full-level pressure at both ends of each layer |
| Coefficients first | Compute binary32 A/B means before evaluating full-level pressures |
| Original virtual temperature | Substitute measured original virtual temperatures, including ground |
| Original surface virtual temperature | Substitute the measured ground value alone |
| Original pressure and virtual temperature | Combine the measured operands to expose remaining integration differences |
| Original logarithms | Under the combined substitution, replace the replay logarithms with measured original logarithms |
| Integrated in f64 | Increase intermediate integration precision, with f32 storage at each height |
| Contracted pressure | Fuse B·ps+A at the interfaces before averaging the two pressures |
| Contracted accumulation | Fuse the final thickness operation and height addition where the layer equation admits it |

The ordered binary32 replay uses a round after each arithmetic operation.
Compare the original constants' and candidate constants' binary32 encodings
before defining a constants substitution. Measure saturation vapour pressure
and compare the resulting surface virtual temperature to determine whether
differences in the Goff–Gratch power and addition operations can enter the
integral. Compare real log outputs at matched operands. Diagnostic contraction
variants test sensitivity. The compiler flags and generated instructions govern
claims about contraction in the measured binaries.

For wind sensitivity, hold the #294 candidate native brackets and wind
operands fixed and substitute only the original shared height. Use the first
V exceedance and the four frozen stage-query U corners. Compute a signed
residual against the frozen original observed value and retain the original
candidate mismatch as the denominator.


## Execution and alignment

The direct #272 replay reproduced all four output streams byte for byte.
The ordinary device replay and the added observation both selected (44,0)
at 3°E, 43°N with surface pressure 100344.890625 Pa. On the NVIDIA GeForce
MX150 (Vulkan, 582.42), the signed range was −0.0009765625 to +0.00244140625 m.
All 138 heights pass #272's existing rule. There are 58 nonzero residuals;
the maximum absolute difference is at Fortran level 40, and the maximum
distance anywhere in the profile is 528 binary32 ULPs. Ground stays at
positive zero. The #293 replay returned EQUIVALENT for its native support
under its original policies. All six fresh #294 original and device raw
streams hashed to the frozen observations for the three wind analyses.

The original probe links the verified #266 build, executes
`gridcheck_ecmwf`, `readwind_ecmwf`, `verttransform_init`, and the direct
`verttransform_ecmwf_heights` call. Reader-order native T, q, coefficients,
original pressure, AGL and W heights come from the original module arrays
or direct routine outputs. The native AGL profile at (44,0), the genuine
reader's initializer target, and the separately locked #272 original target
agree in all 138 f32 words. The #272 column search establishes the selection
without presupposing which column the initializer chose.

The canonical #264 input provides T, q, surface thermodynamics, terrain,
hybrid coefficients and the admitted W-motion fields to the #30 runtime.
`SharedHeightSource::upload` uses that runtime's AGL centers. Its native
lanes hold [AGL, U, V, ps] after normalization to bottom-up order and ground
insertion. The test repacks the full volume with the same public column
normalizer, matches the recorded upload digest and compares the selected
lane's 138 height words with the device readback. The identical-profile
control uploads the independently verified original target in a dedicated
diagnostic buffer and executes the same WGSL. It selects the same column
and reproduces all 138 original height words. Ordinary initialization,
U/V/W preparation and #76 queries use their ordinary buffers. All three
ordinary prepared U/V members hold the exact target buffer handle. Both W
members of each bracket and the six midpoint queries complete using the
same run-owned target. The #76 encoder copies from that buffer into the
query workspace. Query completion and the copy source were verified;
the individual #76 workspace bytes were not independently mapped.

## Native geometry and attribution

Both policies start at the actual surface pressure and at positive-zero AGL.
On this column, the original and canonical half-level A/B words agree. In
the original reader, the coefficient means are rounded before evaluating
`A_full + B_full × ps`. The current #30 path rounds each
`A_half + B_half × ps` before averaging the two adjacent pressures. The
half-level pressure calculation is the same. In the replay, separate f32
multiply and add reproduce all observed original full-level pressures once
the coefficient means are taken first. The ordinary candidate replay
reproduces all 137 observed candidate full-level pressures. Twenty-seven
of those pressures differ by one or two ULPs.

Native T matches bitwise. Native q differs by one ULP at fourteen centers,
starting at slot 1. Its binary32 correction produces the same observed
virtual temperatures across this profile. T2m, Td2m, the binary32 constants
`R_air = 287.05` and `g = 9.81`, the evaluated
`R_air/g`, and the replayed Goff–Gratch vapour pressure and surface virtual
temperature agree. The observed one-ULP terrain difference affects ASL.
Both integrals accumulate directly in AGL and the device receives AGL,
so the terrain difference never enters these targets. The uppermost
center is the last ordinary hypsometric step. The separate W-interface
upper extrapolation does not feed the target grid.

The first pressure difference is at slot 2 (Fortran 3, ERA5 model level
136). The original full-level pressure word is `0x47c34491`; the
candidate word is `0x47c34490`. The resulting lower/upper pressure ratio
words differ by one ULP, making the slot-2 thickness 0.001007080078125 m
larger on the candidate. At slot 4 (Fortran 5) another 0.001007080078125 m
is added to the carried error. At Fortran level 40, 0.00146484375 m is
carried in. The local thickness contribution is 0.00091552734375 m and
the difference of the two accumulation roundings adds 0.00006103515625 m.
Other layers compensate or lose residuals when rounded. At the top center,
the observed residual is zero. The machine ledger records local differences,
incoming errors, roundings, all replay effects and remaining residuals.

The instrumented original keeps the height calculation in place and logs
live pressure and virtual-temperature operands. It re-evaluates the ratios
and logarithms on those operands. To qualify that evidence, the unmodified
and instrumented binaries must produce identical raw observations; all
words matched. The ordinary candidate arithmetic replay also reproduces
every observed target word. The traced original uses gfortran 11.4.0 with
the #266 flags including `-O3 -march=x86-64` and ordinary binary32
operations. The instrumented object disassembly contains no fused multiply-add
instructions. Fused pressure and near-isothermal accumulation were tested
as sensitivities. The matrix treats those as diagnostic variants.

| Replay | Maximum residual (m) | Slots with residual |
| --- | ---: | ---: |
| Candidate arithmetic | 0.00244140625 | 58 |
| Original pressure or coefficient-first pressure | 0.0001220703125 | 9 |
| Original native T/q, original Tv, or original surface Tv alone | 0.00244140625 | 58 |
| Original pressure plus original Tv | 0.0001220703125 | 9 |
| Original pressure, Tv and logged logarithms | 0 | 0 |
| Binary64 intermediate integration with f32 height storage | 0.0546875 | 137 |
| Fused interface-pressure evaluation | 0.00201416015625 | 49 |
| Fused final near-isothermal multiplication and height addition | 0.00244140625 | 58 |

**Demonstrated.** The binary32 full-level pressure evaluation order is the
first height-driving difference, and a one-factor pressure substitution
removes the highlighted slot-2, slot-4 and level-40 errors. The initializer
preserves the uploaded native AGL words. **Experimentally supported.** The
nine pressure-corrected replay residuals begin at slot 19, where the original
pressure log differs from the diagnostic replay by one ULP for an identical
ratio. Across matched operands, the original and diagnostic logs differ by
one ULP in eleven layer/operand pairs, including some temperature logs in
layers that do not use them. Using the original logged values with original
operands reproduces all 138 heights. **Unresolved.** This evidence does not
identify the math-library instructions behind each 1-ULP difference, or
establish an error bound across columns, times or builds. Candidate
intermediates in the ledger are replayed values, anchored to the observed
runtime and GPU results.

## Direct wind sensitivity

The counterfactual keeps candidate native heights, brackets and winds fixed.
It adds the local linear blend slope times the target shift to the observed
candidate wind. Both target heights lie strictly in the same bracket at all
five points. This estimates the isolated effect of replacing the target
height, with no production rerun or substitution of native or W fields.

| Analysis and component | Column | Shared slot | Error removed | Residual (m/s) |
| --- | --- | ---: | ---: | ---: |
| 21 UTC V | (24,20) | 4 | 97.96% | −2.147e−7 |
| 03 UTC U | (24,20) | 2 | 99.83% | +7.485e−8 |
| 03 UTC U | (24,21) | 2 | 97.37% | +1.261e−6 |
| 03 UTC U | (25,20) | 2 | 97.18% | +1.257e−6 |
| 03 UTC U | (25,21) | 2 | 99.48% | +2.375e−7 |

All five counterfactual residuals fall inside the existing #184 rule.
The #294 INPUT_MISMATCH remains the verdict for the unchanged production
path. This experiment makes no new U/V-remapping or W-slope verdict.

## Recommendation

Adopt the original separate binary32 coefficient averages for full-level
pressure in the focused [#314 implementation](https://github.com/Grodahn/flexpart-gpu/issues/314).
Keep the existing interface-pressure evaluation, vertical integration and
target initializer. This targets the observed FLEXPART arithmetic. The
binary64 experiment increases the discrepancy in this case. #314 requires
fresh, separately versioned #272, #293 and #294 comparisons. Remaining U/V
and W work belongs to #312 and #313.

## Reproduction

Use the existing data and build paths from the [#272 replay](shared-height-initializer-272.md#replay),
[#293 replay](m1-native-geometry-293.md#handoff-and-reproduction), and
[#294 replay](m1-prepared-wind-294.md#reproduction). From the repository
root, complete those recipes on the unchanged candidate first. Use the same
verified #266 reader build and the 21 UTC reader envelope. Set `OUT` to an
absolute directory under `target/`, `SHARED` to
`$FLEXPART_DATA_ROOT/Target/issue-266`, and `DEBUG_IMAGE` to
`sha256:74e4a2abf131c8fc1c90cd43c6f16fd9bfaac9c8fc8e5ac7af4e59e37cffdcc1`
or supply the same gfortran toolchain and #266 libraries. The containers
use local cached builds and read the meteorological inputs in place.

```bash
mkdir -p "$OUT/original"
docker run --rm --network none \
  -v "$PWD:/repo:ro" -v "$SHARED:/era5:ro" -v "$OUT/original:/out" "$DEBUG_IMAGE" \
  bash /repo/scripts/interpolation/run_shared_height_attribution.sh \
  /era5/reader-build /era5/reader-review-4 /out

# Keep the three #272 staged inputs set as documented by its replay recipe.
FLEXPART_GPU_BACKEND=vulkan WGPU_BACKEND=vulkan FLEXPART_GPU_SOFTWARE=0 \
  WGPU_ADAPTER_NAME="NVIDIA GeForce MX150" \
  FLEXPART_272_REPORT="$OUT/observed-272.json" FLEXPART_311_CANDIDATE="$OUT/candidate.json" \
  cargo test --locked --test shared_height_era5_gpu -- --ignored --nocapture --test-threads=1

# ORIGINAL_WIND and CANDIDATE_WIND are the fresh #294 replay directories.
# GEOMETRY_COMPARISON and WIND_COMPARISON are the canonical #293/#294 JSON comparison paths.
# TARGET_EXE is the exact shared_height_era5_gpu test binary printed by Cargo.
rustc -vV > "$OUT/rustc.txt"
python scripts/interpolation/attribute_shared_height.py \
  --original "$OUT/original" --baseline "$OUT/observed-272.json" --candidate "$OUT/candidate.json" \
  --candidate-executable "$TARGET_EXE" --rustc-version "$OUT/rustc.txt" \
  --original-wind "$ORIGINAL_WIND" --candidate-wind "$CANDIDATE_WIND" \
  --geometry-comparison "$GEOMETRY_COMPARISON" --wind-comparison "$WIND_COMPARISON" \
  --output "$OUT/report.json"
python scripts/interpolation/test_attribute_shared_height.py
```

The [versioned attribution report](../../fixtures/interpolation/shared-height-attribution-v1/report.json)
retains original and candidate binary32 words as unsigned integers. It
binds the historic evidence and freshly reproduced streams by digest.
The report generator rejects missing or mismatched inputs and must write
to a fresh path. Run-path differences can change executable hashes without
changing the raw observation or trace hashes. The executable evidence is
recorded in `run.sha256`. The previously verified #266 source and objects
are consumed read-only. No diagnostic field is passed to the ordinary
candidate pipeline.

Contains modified Copernicus Climate Change Service information 2026.
Data source ERA5 Complete, DOI `10.24381/cds.143582cf`.
