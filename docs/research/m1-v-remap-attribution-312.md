# Attribution of the two prepared V exceedances (#312)

Case M1-ERA5-DET-320 against FLEXPART 11.2, environment
`resolute-eccodes-2.34.1`. Research only: production code, WGSL and the #184
rule are unchanged, and the input state stays `INPUT_MISMATCH`.

## Result

**The V remap is not the cause.** Both exceedances come from the native heights
it receives. Those differ because the JSON admission rounds some
specific-humidity (q) samples to the other neighbouring binary32 value than
the original reader does. With q rounded through binary64, the unchanged
production shader has no U or V exceedance on the full support.

| Question | Finding |
| --- | --- |
| Baseline | 3,312 pairs; 0 U and 2 V exceedances; candidate bytes equal to #325 |
| First divergence behind both rows | Decimal JSON to binary32 rounding of q, on the host before the GPU |
| First differing WGSL operation on identical operands | The division, by at most 1 ULP on the MX150; it causes no exceedance |
| Shared target heights | No effect on either row; both targets are bit-identical there |
| Interpolation intervals | Identical in every interpolated slot |
| Correction | One rounding step in the JSON admission ([#422](https://github.com/Grodahn/flexpart-gpu/issues/422)) |

## The two rows

Both are V at member 1994102321, cell (25,20). Slots are zero-based from the
artificial ground; the Fortran index is one higher.

| | Slot 76 | Slot 91 |
| --- | ---: | ---: |
| Shared target (m AGL) | 15560.793 | 20906.307 |
| V below / above (m/s) | −0.51149 / 0.72833 | −0.29053 / 0.42229 |
| Original V (m/s) | −0.02799205 | −0.11748511 |
| Candidate V (m/s) | −0.02800306 | −0.11748841 |
| Signed error (m/s) | −1.1008e-5 | −3.3081e-6 |
| #184 limit (m/s) | 1.2800e-6 | 2.1749e-6 |
| Height error of both bracket levels (mm) | 2.93 | 1.95 |
| Height error that uses up the limit (mm) | 0.34 | 1.29 |

V changes sign inside both layers. The result is therefore small, the relative
part of the limit almost vanishes, and a height shift of a few millimetres is
enough to exceed it.

## Factor matrix

"Original" and "candidate" name the origin of the operand. The original
routine is the pinned `verttransform_ecmwf_windfields`; the WGSL is the
unchanged `shared_height_uv.wgsl` on the MX150. Errors are against the frozen
original values.

| Executed on | Target | Native heights | U / V exceedances | Error slot 76 (m/s) | Error slot 91 (m/s) |
| --- | --- | --- | ---: | ---: | ---: |
| Original routine | original | original | 0 / 0 | 0 | 0 |
| Original routine | candidate | original | 0 / 0 | 0 | 0 |
| Original routine | original | candidate | 0 / 2 | −1.1008e-5 | −3.3006e-6 |
| Original routine | candidate | candidate | 0 / 2 | −1.1008e-5 | −3.3006e-6 |
| WGSL | original | original | 0 / 0 | +9.3e-9 | 0 |
| WGSL | candidate | original | 0 / 0 | +9.3e-9 | 0 |
| WGSL | original | candidate | 0 / 2 | −1.1008e-5 | −3.3081e-6 |
| WGSL | candidate | candidate | 0 / 2 | −1.1008e-5 | −3.3081e-6 |
| WGSL | q via binary64 | q via binary64 | 0 / 0 | +9.3e-9 | 0 |

The original routine fails the same two rows once it receives the candidate
heights, so GPU arithmetic is not needed for the failure. The effects are not
additive: the measured interaction is −9.3e-9 m/s at slot 76 and −7.5e-9 m/s
at slot 91.

The shared targets differ at nine slots (19–27) by at most 0.12 mm. Alone they
change V by at most 9.5e-7 m/s and U by at most 1.9e-6 m/s.

## Arithmetic on identical operands

A diagnostic WGSL runs each operation in its own dispatch, so the driver cannot
merge neighbours. Its words are compared with the live operands of the traced
original routine over 1,632 interpolated slots per component.

| Operation | U words differing | V words differing |
| --- | ---: | ---: |
| Interval, `dz1`, `dz2`, `dz1+dz2` | 0 | 0 |
| Both products and their sum | 0 | 0 |
| Division | 450 | 420 |

All division differences are 1 ULP. The production shader keeps the operations
together. Its output equals the variant with a fused numerator,
`fma(lower, dz2, upper*dz1) / (dz1+dz2)`, in 1,629 U and 1,627 V slots, against
1,352 and 1,305 for separate operations. This strongly suggests that the driver
fuses the numerator. The remaining 3 U and 5 V slots are unexplained.

On the software adapter WARP, the production shader matches the original in
all 3,312 values when given original operands. It fails the same two rows with
candidate heights. The arithmetic effect on the MX150 reaches at most 2.3 % of
the limit.

## Origin of the height difference

The staged members store q as binary64 decimals. In a sample of 9,868 q values
of the first member, all 850 that differ are exact binary64 ties between two
binary32 values. FLEXPART and the native ERA5 decoder round such a tie to even.
`serde_json` reads the decimal text directly into `f32`; the shortest text lies
slightly off the tie, so it can select the other neighbour. Example:
`4.0726597489992855e-06` becomes `0x3688a7e1` instead of `0x3688a7e2`.

| Member | q samples differing (of 365,105) | Largest difference |
| --- | ---: | ---: |
| 1994102321 | 32,019 | 1 ULP |
| 1994102400 | 27,513 | 1 ULP |
| 1994102403 | 31,582 | 1 ULP |

No other field differs. In the failing column, the effect enters the height
integral at slot 14, with identical pressure operands:

| Quantity at slot 14 | Original q | JSON q |
| --- | ---: | ---: |
| Virtual temperature (K) | 282.18274 | 282.18271 |
| Tv difference to the level below (K) | −0.46871948 | −0.46875000 |
| Logarithm of the Tv ratio | −0.00165969692 | −0.00165975664 |
| Height (m) | 493.86740 | 493.86914 |

The mean layer temperature is `(tv - tvold) / log(tv / tvold)`. For nearly equal
temperatures, both terms lose leading digits, so one ULP in Tv becomes 1.74 mm
of thickness. The error is then carried upward.

Of the 12 columns, only this one changes height through q. The remaining small
height differences come from 1-ULP differences between the host and glibc
logarithms. They reach 3.9 mm near the model top and cause no exceedance: the
largest error with corrected q is 0.70 of its limit.

## Recommendation

Round each JSON field sample to binary64 first and then to binary32. This is
[#422](https://github.com/Grodahn/flexpart-gpu/issues/422). Serialized bytes and
input hashes stay the same. The dependent M1 comparisons need a new versioned
evidence set, because heights and other q-dependent values change.

A change to the WGSL, the height formula or the tolerance is not supported by
this evidence.

## Limits

- The results hold for the three members, four columns and one hardware GPU
  observed here. They are not general error bounds.
- The staged WGSL shows the isolated operations. Fusion inside the production
  pipeline is inferred from its outputs, not read from driver code.
- The native GRIB decoder already rounds through binary64. The defect applies
  to snapshots admitted from JSON, which includes the M1 members.
- The trajectory queries of #281 use slots 0–2, not slots 76 and 91. This does
  not waive the two failures.

## Handoff

- **#313 (W slope):** the W-slope path uses the same native heights. Test its
  exceedances with narrowed q before attributing them to the slope arithmetic.
- **#292 (trajectory precision):** the member rounding is a known input
  difference. Resolve or declare it before registering a new case.

## Evidence and reproduction

[`fixtures/etex/m1-v-remap-312-v1`](../../fixtures/etex/m1-v-remap-312-v1/report.json)
holds the report, the run identities (`run.json`) and the raw binary32
observations. The verifier recomputes the report from the observations and the
#325 fixture. Its tests reject substituted sources, roles, levels and targets.

```powershell
python scripts/etex/v_remap_312/attribute.py verify
python scripts/etex/v_remap_312/test_attribute.py
```

A new run needs the hashed #325 members, the qualified 11.2 build and a Vulkan
GPU. It has four steps:

1. Run the unchanged #294 harness `test_m1_prepared_wind_observation` twice for
   the baseline, as described in the
   [#325 report](m1-rebaseline-11.2-325.md).
2. Stage the operands with
   [`stage.py`](../../scripts/etex/v_remap_312/stage.py).
3. Run [`run_original.sh`](../../scripts/etex/v_remap_312/run_original.sh) in
   the qualified image. Its header lists the mounts. It requires identical
   output from the pristine and the traced routine.
4. Run the ignored test in
   [`m1_v_remap_attribution_312.rs`](../../tests/m1_v_remap_attribution_312.rs)
   with `FLEXPART_312_OPERANDS`, `FLEXPART_312_MEMBERS` and
   `FLEXPART_312_OUTPUT`, twice on hardware and once on WARP.

`attribute.py publish --run <directory>` then checks and freezes the run.
