# ECMWF full-level pressure and prepared-wind replay (#314)

The canonical #30 geometry now averages adjacent A and B coefficients separately
in binary32, multiplies the rounded B mean by local surface pressure, and then
adds the rounded A mean. The source is FLEXPART 11.1
`c70586c2b7f5258850705325881c61f557ea9bd8`,
`windfields_mod.f90:824–848` and `verttransform_mod.f90:2006–2008`.
The exact regression distinguishes the expected word `0x474bbd20` from the
old interface mean `0x474bbd22` and contracted evaluation `0x474bbd21`.
Both storage orders and two surface pressures are covered. Interface pressure,
surface anchoring, integration, and the host-geometry to device preparation
boundary retain their existing implementations. ERA5 is the existing producer
of canonical hybrid-sigma snapshots. ICON-EU uses the terrain-following height
contract. The legacy wind-grid helper consumes already supplied full-level
coefficients.

## Shared initializer and native geometry

The fresh #272 run selected southwest-origin column (44,0) at 100344.890625 Pa.
All 137 full-level pressure words agree with the unchanged original probe.
All 138 interface pressure words agree with the archived candidate. The
initializer copied all 138 uploaded native AGL height words exactly, starting
with positive zero. The NVIDIA GeForce MX150 (Vulkan, 582.42) returned status
[2,44], all three U/V and W member preparations completed 2665 columns each,
and the six #76 queries completed with status [0,2]. The same target was
reused across the adjacent brackets.

| #272 measurement | Previous | Fresh |
| --- | ---: | ---: |
| Shared slot 2 signed error (m) | 0.001007080078125 | 0 |
| Shared slot 4 signed error (m) | 0.00201416015625 | 0 |
| Fortran level 40 signed error (m) | 0.00244140625 | 0 |
| Maximum absolute AGL error (m) | 0.00244140625 | 0.0001220703125 |
| Height words differing from original | 58 | 9 |

All 138 heights pass the existing #272 rule. The nine remaining residuals are
consistent with #311's logarithm diagnostic. The [initializer record][initializer]
retains the pressure words, all height pairs, and the adapter, shader, source,
executable and output identities.

All 30,599 #293 pairs across the same three analyses and 37 columns pass
the existing policies. Native center pressure now agrees across all 5,069
pairs, including the 4,932 pairs outside the initial column.

| #293 quantity | Previous max absolute error | Fresh max absolute error | Exceedances, previous → fresh |
| --- | ---: | ---: | ---: |
| Surface pressure (Pa) | 0 | 0 | 0 → 0 |
| Terrain ASL (m) | 0.00000762939453125 | 0.00000762939453125 | 0 → 0 |
| Full-level pressure (Pa) | 0.015625 | 0 | 0 → 0 |
| Interface pressure (Pa) | 0 | 0 | 0 → 0 |
| Native center AGL (m) | 0.015625 | 0.00390625 | 0 → 0 |
| Native center ASL (m) | 0.015625 | 0.00390625 | 0 → 0 |
| Native interface AGL (m) | 0.0234375 | 0.0078125 | 0 → 0 |
| Native interface ASL (m) | 0.0234375 | 0.0078125 | 0 → 0 |

The [geometry handoff][geometry] binds the frozen support and both original
and candidate observations. The original executable and all three original
streams match the #293 hashes. The candidate U/V and W geometry uploads
match the fresh wind observations.

## Prepared winds and #52

The full #294 comparison includes 16,512 pairs and valid center/interface
brackets on both sides for all 1,632 interior target/member/cell combinations.
Original and candidate each reproduced their three raw streams byte for byte.
Both derived their target and native geometry from their own normal input
and preparation paths. The original uses the linked `verttransform_ecmwf`
and `verttransform_ecmwf_windfields`. The candidate executes the existing
ordinary U/V and W preparation plus the zero/X/Y controls on the MX150,
using the corrected #30 geometry.

| Quantity | Previous max error | Fresh max error | Previous exceedances | Fresh exceedances |
| --- | ---: | ---: | ---: | ---: |
| Native U/V, including 10 m (m/s) | 0 | 0 | 0 | 0 |
| Native omega (Pa/s) | 0 | 0 | 0 | 0 |
| Geometric W (m/s) | 8.19563866e-8 | 8.19563866e-8 | 0 | 0 |
| Remapped U (m/s) | 1.25885010e-4 | 2.28881836e-5 | 10 | 0 |
| Remapped V (m/s) | 4.76837158e-5 | 2.62260437e-5 | 115 | 2 |
| Remapped W with slope (m/s) | 1.94460154e-5 | 7.26431608e-6 | 641 | 100 |
| Remapped W with zero slope (m/s) | 4.50760126e-7 | 3.72529030e-7 | 0 | 0 |
| X slope contribution (m/s) | 2.18823552e-5 | 7.26431608e-6 | 624 | 90 |
| Y slope contribution (m/s) | 5.46500087e-6 | 1.81631185e-6 | 261 | 54 |

All five #311 points now pass in ordinary preparation.

| UTC member | Quantity | Column | Shared slot | Previous signed error (m/s) | Fresh signed error (m/s) |
| --- | --- | --- | ---: | ---: | ---: |
| 1994-10-23 21:00 | V | (24,20) | 4 | −1.05500221e-5 | 0 |
| 1994-10-24 03:00 | U | (24,20) | 2 | +4.29153442e-5 | 0 |
| 1994-10-24 03:00 | U | (24,21) | 2 | +4.79221344e-5 | −2.38418579e-7 |
| 1994-10-24 03:00 | U | (25,20) | 2 | +4.45842743e-5 | 0 |
| 1994-10-24 03:00 | U | (25,21) | 2 | +4.52995300e-5 | 0 |

The [fresh wind comparison][wind] returns `INPUT_MISMATCH`. The separately
versioned [#52 verdict][audit] retains `vertical_coordinate=equivalent`,
marks both transformation fields `mismatch`, and leaves
`representation_differences=not_demonstrated`. Its overall result is
`INPUT_MISMATCH`. The refreshed candidate wind fields pass at all prepared
U/V/W shared slots (0–2) identified from the frozen stage queries. This is
prepared-forcing evidence for the frozen stencil and leaves trajectory and
exit scoring to #292.

## Handoff to #312 and #313

The [handoff manifest][handoff] binds exact previous/fresh maxima and counts,
the five point checks, the geometry and wind evidence, and the audit verdict.
The [remaining point table][remaining] lists every excess with member, column,
shared slot, Fortran level, original and candidate values, applicable limit,
and both associated AGL target heights. The complete point table and raw
wind streams are in [observations.zip][observations].

- **#312.** U has no remaining excess. A separate U correction has no
  demonstrated need on this support. V still exceeds twice at 21 UTC,
  column (25,20). Slot 76 at 15560.79296875 m AGL differs by
  −1.1008232831954956e-5 m/s (limit 1.2800306119024753e-6).
  Slot 91 at 20906.306640625 m AGL differs by −3.3080577850341797e-6 m/s
  (limit 2.1748841404914856e-6). Both sides have identical shared target words
  at those slots. Prioritize local native heights, brackets and weights,
  then binary32 interpolation with matched operands.
- **#313.** All zero-slope W and pre-remap geometric W rows pass. The largest
  full-W and X contribution errors are both +7.264316082000732e-6 m/s
  at 03 UTC, (24,20), slot 122, 44396.59375 m AGL. The largest Y error is
  −1.816311851143837e-6 m/s at 03 UTC, (25,21), slot 127,
  52627.5 m AGL. The remaining 100/90/54 failures still warrant paired
  attribution of local/neighbor geometry, weights, incoming winds,
  directional metric and arithmetic, and final accumulation.

## Reproduction

Use the verified #264 handoff, #266 reader build/envelopes, #270 staging
and original probe, and the #280 run whose pristine `build/FLEXPART` digest
matches the frozen #280 manifest. Set `FLEXPART_DATA_ROOT` to the shared
archives. In the following, `OUT` is a fresh absolute output root.
Run the original preparations in the [#272][old272], [#293][old293],
[#294][old294] and [#311][old311] recipes into
`$OUT/reference`, `$OUT/original-geometry`, `$OUT/original-wind`,
`$OUT/original-wind-repeat`, and `$OUT/original-attribution`.
The #272 replay also stages `$OUT/members-272`. The fresh geometry probe
used the locally verified #311 Fortran image and reproduced the exact locked
#293 executable and output hashes. Keep the #266 build and reader data mounted
read-only. Use the #294 image for both original wind runs.

```bash
export FLEXPART_GPU_BACKEND=vulkan WGPU_BACKEND=vulkan FLEXPART_GPU_SOFTWARE=0
export WGPU_ADAPTER_NAME="NVIDIA GeForce MX150"
export FLEXPART_GPU_VALIDATION=0 FLEXPART_GPU_COMPACTION=0
export FLEXPART_270_HANDOFF="$HANDOFF" FLEXPART_270_MEMBERS="$RUN_270/members"
export FLEXPART_270_ORACLE="$RUN_270/oracle" FLEXPART_281_READER="$FLEXPART_DATA_ROOT/Target/issue-266/reader-review-4"

FLEXPART_272_ORACLE="$OUT/reference" FLEXPART_272_HANDOFF="$HANDOFF" \
  FLEXPART_272_MEMBERS="$OUT/members-272" FLEXPART_272_REPORT="$OUT/hardware-272.json" \
  FLEXPART_311_CANDIDATE="$OUT/observation-272.json" \
  cargo test --locked --test shared_height_era5_gpu -- --ignored --nocapture --test-threads=1
FLEXPART_293_SUPPORT="$PWD/fixtures/etex/m1-native-geometry-v1/support.json" \
  FLEXPART_293_CANDIDATE="$OUT/candidate-geometry.json" \
  cargo test --locked --features era5-petterssen-replay --lib \
    test_m1_native_geometry_observation -- --ignored --nocapture --test-threads=1
for run in candidate-wind candidate-wind-repeat; do
  mkdir "$OUT/$run"
  FLEXPART_294_CANDIDATE="$OUT/$run" cargo test --locked --features era5-petterssen-replay --lib \
    test_m1_prepared_wind_observation -- --ignored --nocapture --test-threads=1
done

# EXE_272 and EXE_WIND are the exact executables printed by Cargo.
status=0
python scripts/corpus/compare_m1_pressure_correction.py \
  --handoff "$HANDOFF" --members "$RUN_270/members" --reader-probe "$RUN_270/oracle" \
  --original-run "$RUN_280" --oracle-dir "$OUT/original-geometry" \
  --geometry "$OUT/candidate-geometry.json" --hardware "$OUT/hardware-272.json" \
  --observed "$OUT/observation-272.json" --attribution-oracle "$OUT/original-attribution" \
  --initializer-executable "$EXE_272" --original "$OUT/original-wind" --original-repeat "$OUT/original-wind-repeat" \
  --candidate "$OUT/candidate-wind" --candidate-repeat "$OUT/candidate-wind-repeat" \
  --candidate-executable "$EXE_WIND" --output "$OUT/comparison" || status=$?
test "$status" -eq 3
```

Exit 3 records the full scientific mismatch. Exit 2 records blocked evidence.
Fresh local device handles and binaries can change provenance hashes. The
locked original streams and the measured comparison policies remain fixed.

Contains modified Copernicus Climate Change Service information 2026.
Data source ERA5 Complete, DOI `10.24381/cds.143582cf`.

[initializer]: ../../fixtures/etex/m1-full-level-pressure-v1/initializer.json
[geometry]: ../../fixtures/etex/m1-full-level-pressure-v1/native-geometry/handoff.json
[wind]: ../../fixtures/etex/m1-full-level-pressure-v1/prepared-wind/comparison.json
[audit]: ../../fixtures/etex/m1-full-level-pressure-v1/prepared-wind/input-equivalence.json
[handoff]: ../../fixtures/etex/m1-full-level-pressure-v1/handoff.json
[remaining]: ../../fixtures/etex/m1-full-level-pressure-v1/remaining-wind-exceedances.csv
[observations]: ../../fixtures/etex/m1-full-level-pressure-v1/prepared-wind/observations.zip
[old272]: shared-height-initializer-272.md#replay
[old293]: m1-native-geometry-293.md#handoff-and-reproduction
[old294]: m1-prepared-wind-294.md#reproduction
[old311]: shared-height-attribution-311.md#reproduction
