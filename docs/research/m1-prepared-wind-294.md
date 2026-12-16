# Prepared ERA5 winds for M1-ERA5-DET-277 (#294)

## Preregistered support

Use the frozen case and the [#291 source and bracket mapping][resolved].
Before each use, verify all artifacts named in the [#293 handoff][geometry].
The comparison key is analysis member, zero-based southwest grid cell,
quantity and normalized level. Retain the reader's original slot as well.

| Quantity | Slots per wind column | Index and units |
| --- | ---: | --- |
| Reader and admitted U10/V10 | 1 each | Separate surface fields, original artificial ground slot 1, m/s |
| Reader and admitted native U/V | 137 each | Top down 0–136, original slots 138–2, m/s |
| Prepared input omega and pre-remap geometric W | 138 each | Top down 0–137, original slots 138–1, Pa/s increasing pressure and m/s upward respectively |
| Shared U, V, W and zero-slope W | 138 each | Bottom up 0–137, original slots 1–138, m/s |
| X and Y slope contributions | 136 each | Bottom up 1–136, original slots 2–137, m/s. Record correction skipped at slots 0 and 137. |

At each of the 21, 00 and 03 UTC analyses, wind values are required at
(24,20), (24,21), (25,20) and (25,21). Use the same target slot on both
sides, with the original and GPU independently deriving the #272 shared
AGL heights. Each slope contribution uses the current column's lower and
upper native-center indices and those same indices in the immediate east,
west, north and south profiles. A neighbor provides geometry and the GPU
requires its U/V preparation status. The eight distinct extra columns
per member have no additional paired wind rows. The 21 UTC initializer
(44,0) belongs to the target proof and has no wind rows. The resulting
support contains 12 wind columns and 25 additional geometry columns.
Retain both members of each time bracket, including zero-weight members
at midnight.

For slots 1–136, require a valid center bracket including the artificial
ground and a W-interface bracket on both sides. A target outside either
bracket is unsupported and blocks the required comparison. Slot 0
copies U10/V10 and native bottom W. Slot 137 copies the respective local
top values and skips the slope even when its shared target lies above
the local top center. Regional horizontal edges, nested and polar grids,
and ETA-mode remapping are outside the frozen support.

## Observation and decision

Use the existing #266 build receipts and original reader envelopes in
place. The oracle links the original routines at
`c70586c2b7f5258850705325881c61f557ea9bd8` and observes the full
non-ETA `verttransform_ecmwf` result. The genuine lower-level
`verttransform_ecmwf_windfields` can repeat the #186 zero/X/Y controls
on the same original operands. Preserve the normalized interface W
observed from the original reader arrays and original conversion factors.
The GPU side observes the existing #270/#288 preparation and uses
#188 device controls for zero/X/Y. Retain raw inputs and results as
binary32 values, executable and shader identities, adapter and device
status, signed candidate-minus-original errors and per-field counts.
Validate the independent source hashes and exact key inventory before
scoring. Mutate the W sign, source identity and required stencil to
check that the gate fails closed.

Use exact admitted binary32 values for native U/V and parameter 77,
including the top zero, under the #264/#266 reader checks. Use the #30
vertical-velocity comparison for pre-remap geometric W in m/s.
Use the #184 combined finite rule for remapped U/V and the #186/#188
combined finite rule for bracketed and endpoint W and the directional
differences from zero, all in m/s. The #272 height policy applies to
target heights. The #281 policy applies to the isolated same-point
sampler control. Report signed errors, maximum absolute errors,
exceedance counts and the first mismatch or unsupported key by quantity.
A missing applicable policy blocks the comparison before wind values
are judged.

## PBL and ordinary sampling

The original current calls `adv_in_pbl` at each of the four observed
steps. `interpol_pbl` performs horizontal interpolation and then the
temporal blend for each target level. `interpol_pbl_short` then blends
in height. The ordinary endpoint calls `interpol_wind_short` and uses
horizontal, vertical, then temporal interpolation. The original operands
in both branches are the same prepared `uu,vv,ww`. Current and endpoint
GPU queries use the resident prepared U/V/W and horizontal, vertical,
then temporal interpolation. The two last blends commute for the common
linear weights in exact arithmetic. Their binary32 rounding can differ.
The [#281 control][control] isolates this combined effect across the
eight distinct original queries, including both midnight brackets.
The release has 16 identical original lanes. The archived [#288 pair][pair]
establishes the ordinary production route and the inactive boundary actions.
The source mapping does not require the GPU to diagnose ECMWF mixing
height to reproduce the deterministic winds at these queries.

The two transformation audit fields can be resolved together by a valid
prepared wind comparison on this support. A contradiction must identify
the first failing component and its observed operands. For
`representation_differences`, the result addresses the prepared winds
and case-specific deterministic PBL sampling. It does not resolve
trajectory precision (#204/#289) or the conditional reflection/clamp
difference (#280). A downstream trajectory or exit tolerance is a
separate scoring decision. Preserve the canonical audit verdict unless
the required evidence establishes a different disposition.

[geometry]: ../../fixtures/etex/m1-native-geometry-v1/handoff.json
[resolved]: m1-resolved-input-equivalence-291.md
[control]: m1-frozen-gpu-wind-281.md
[pair]: m1-paired-production-288.md
