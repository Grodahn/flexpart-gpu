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

## Observed results

The paired preparation verdict is **INPUT_MISMATCH**. The [comparison][comparison]
covers 16,512 scalar pairs. Each of the 1,632 strict interior target/member/cell
combinations has both its native-center and W-interface bracket on each side.
Both independent probe runs reproduced all six raw wind streams byte for byte.
The candidate used an NVIDIA GeForce MX150 with Vulkan and driver 582.42.
The two runs retained stable source uploads, target bytes, WGSL hashes and
final column status. Device-context handles vary between processes.

| Quantity | Pairs | Maximum absolute error (m/s) | Outside policy |
| --- | ---: | ---: | ---: |
| 10 m and native U/V | 3,312 | 0 | 0 |
| Geometric W before remap | 1,656 | 8.196e−8 | 0 |
| Remapped U | 1,656 | 1.259e−4 | 10 |
| Remapped V | 1,656 | 4.768e−5 | 115 |
| Remapped W with slope | 1,656 | 1.945e−5 | 641 |
| Remapped W with zero slope | 1,656 | 4.508e−7 | 0 |
| X slope contribution | 1,632 | 2.188e−5 | 624 |
| Y slope contribution | 1,632 | 5.465e−6 | 261 |

All 1,656 prepared omega values also matched exactly in Pa/s. The #30
geometric-W rule was max(2e−5 m/s, 1e−5 × |original|). The #184/#188
prepared-wind and directional rules used 1e−6 m/s + 1e−5 × max(|GPU|, |original|).
The #272 height policy accepts the independently derived AGL targets, whose
maximum difference is 0.00244140625 m. At wind-profile gradients, that height
agreement is compatible with a wind error outside the existing velocity bound.

The first exceedance is V at 21 UTC, cell (24,20), shared slot 4 (Fortran 5).
Original and GPU report 0.471052319 and 0.471041769 m/s, respectively. Their
signed difference is −1.0550e−5 m/s against an allowed 5.7105e−6 m/s. Both use
the same native V operands, 0.477138996 and 0.337736130 m/s. The original
interpolates to 79.450210571 m, from native heights 78.263984680 and
105.432037354 m AGL. The GPU interpolates to 79.452224731 m, with the same
lower height and upper height 105.431045532 m AGL. Substituting these heights
into the linear blend accounts for the observed sign and magnitude.

The W comparison passes before the slope correction. The X-only and Y-only
outputs each exceed their directional limits after subtracting their own
zero-slope result. The largest full W difference is at 03 UTC, cell (25,20),
slot 123, with −1.9446e−5 m/s signed error. The controls locate that class
of discrepancy in the corrected term. They do not assign every residual
to a specific arithmetic operation.

The eight #281 same-point queries still pass all 24 output component
comparisons. The paired stage stencils use slots 0–2 across the window.
There are four out-of-policy U values at 03 UTC, slot 2, which participates
in the latter frozen stage queries. At the first such corner, (24,20),
the native U operands and heights match exactly. The shared target is
31.119209290 m in the original and 31.120216370 m on the GPU. The resulting
U error is +4.2915e−5 m/s against a 4.0910e−5 m/s bound. The query mixes
corners, levels and times, so a passing final sampled value can coexist
with an out-of-policy prepared input used by the query.

The [new canonical audit][audit] records both transformation fields as
`mismatch` on this support. Each disposition concerns the **paired** result
and does not assign fault to a single transformation chain.
`representation_differences` remains `not_demonstrated`. The PBL wind
branch is accounted for at the frozen queries, while the paired forcing
has a measured contradiction and separate placement questions remain
with #204/#289. The #280 conditional ground-action difference is outside
this proof. The new audit returns `INPUT_MISMATCH` and leaves the historical
#291/#293 verdicts and the #288 trajectory decision intact.

## Reproduction

Use the existing #264 handoff, #266 reader-build and reader envelopes, #270
members and oracle, and #280 pristine original and instrumented trace
directories from the [#291 offline recipe][resolved]. Run the following on
a host with the #266 build prerequisites already available. Use a fresh
output directory for each run. Its mount at `/out` lets the pinned object
link build without modifying the source or meteorological archives.

```bash
set -euo pipefail
OUT="$PWD/target/issue-294"
SHARED="$FLEXPART_DATA_ROOT/Target/issue-266"
GEOMETRY="$PWD/fixtures/etex/m1-native-geometry-v1"
IMAGE=sha256:25c11f1644c6b90ac93ed403198f97da9c3be794e8f7f690e67ae1c06b461eff

for run in original original-repeat; do
  mkdir -p "$OUT/$run"
  python - "$GEOMETRY" "$SHARED/reader-review-4" <<'PY'
import hashlib
import json
from pathlib import Path
import sys

geometry, reader = map(Path, sys.argv[1:])
def read(path):
    return json.loads(path.read_bytes())

def check(path, expected):
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != expected:
            raise SystemExit(f"checksum mismatch: {path}")

for name, digest in read(geometry / "handoff.json")["artifacts"].items():
    check(geometry / name, digest)
for name, member in read(geometry / "support.json")["members"].items():
    check(reader / name / "complete.grib", member["source"]["sources_sha256"]["complete.grib"])
PY
  docker run --rm --network none \
    -v "$PWD:/repo:ro" -v "$OUT/$run:/out" -v "$SHARED:/era5:ro" "$IMAGE" \
    bash -ec 'sed "s/\r$//" /repo/scripts/etex/build_eta_w_geometry_oracle.sh >/out/build.sh
      bash /out/build.sh /era5/reader-build /out/m1-prepared-wind-oracle /repo/scripts/etex/m1_prepared_wind_oracle.f90
      OMP_NUM_THREADS=1 OMP_THREAD_LIMIT=1 /out/m1-prepared-wind-oracle /era5/reader-review-4 /out'
done

export FLEXPART_270_HANDOFF="$HANDOFF" FLEXPART_270_MEMBERS="$RUN_270/members"
export FLEXPART_270_ORACLE="$RUN_270/oracle" FLEXPART_281_READER="$SHARED/reader-review-4"
export FLEXPART_GPU_BACKEND=vulkan WGPU_BACKEND=vulkan FLEXPART_GPU_SOFTWARE=0
export FLEXPART_GPU_VALIDATION=0 FLEXPART_GPU_COMPACTION=0
for run in candidate candidate-repeat; do
  mkdir -p "$OUT/$run"
  FLEXPART_294_CANDIDATE="$OUT/$run" cargo test --locked --features era5-petterssen-replay --lib \
    test_m1_prepared_wind_observation -- --ignored --nocapture --test-threads=1
done

# Set CANDIDATE_EXE to the exact test executable named in Cargo's output.
status=0
python scripts/corpus/compare_m1_prepared_wind.py \
  --handoff "$HANDOFF" --members "$RUN_270/members" --reader-probe "$RUN_270/oracle" \
  --original-run "$RUN_280" --original "$OUT/original" --original-repeat "$OUT/original-repeat" \
  --candidate "$OUT/candidate" --candidate-repeat "$OUT/candidate-repeat" \
  --candidate-executable "$CANDIDATE_EXE" --output "$OUT/comparison" || status=$?
test "$status" -eq 3
python scripts/corpus/test_m1_prepared_wind.py
```

The comparator exits 3 for the reproduced mismatch and 2 for missing or
inconsistent evidence. The [observation archive][observations] contains the
decoded point table and six raw binary32 streams. Each original stream begins
with its shared target, then per-column native U/V/omega and prepared U/V/W,
then per-column geometric W and zero/X/Y controls. Each candidate stream
contains per-column prepared U/V/W, zero/X/Y controls and geometric W.
Every raw profile is bottom up. The point table normalizes native profiles
to top down and leaves prepared profiles bottom up. The directional
differences use horizontal slope in each direction times its remapped
wind component, measured with genuine variants of the same original
routine and the existing device controls.

Contains modified Copernicus Climate Change Service information 2026.
Data source ERA5 Complete, DOI `10.24381/cds.143582cf`.

[geometry]: ../../fixtures/etex/m1-native-geometry-v1/handoff.json
[resolved]: m1-resolved-input-equivalence-291.md
[control]: m1-frozen-gpu-wind-281.md
[pair]: m1-paired-production-288.md
[comparison]: ../../fixtures/etex/m1-prepared-wind-v1/comparison.json
[audit]: ../../fixtures/etex/m1-prepared-wind-v1/input-equivalence.json
[observations]: ../../fixtures/etex/m1-prepared-wind-v1/observations.zip
