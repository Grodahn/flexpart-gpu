# Native vertical geometry for the frozen ERA5 pair (#293)

The three admitted ERA5 analyses pass the native-geometry comparison on the
declared support for M1-ERA5-DET-277. All 30,599 scalar pairs satisfy their
owning policies. The new [canonical #52 audit][audit] marks
`vertical_coordinate` as `equivalent`. Its overall verdict remains
`INPUT_EQUIVALENCE_NOT_DEMONSTRATED` while the two transformation fields
and the representation-difference field await the prepared wind evidence.

## Support fixed before comparison

The [support inventory][support] derives from the #53-bound #288 device
observations and #280 original trace. Its preregistration is commit
`3c4b7cf`. Both sides contribute all 128 current and endpoint queries
(four steps, 16 particles, two queries per step). Original lookup uses the
binary32 horizontal arguments seen by the interpolation routines. The GPU
contributes the observed split-coordinate cells. The trajectories differ
slightly, but the union of their containing cells is the same at all three
analyses. The inventory includes both members of each observed bracket even
where one weight is zero. At midnight the endpoint still uses 21/00 and the
next current query uses 00/03.

Each analysis requires four bilinear columns, the Cartesian product of
`x = {24,25}` and `y = {20,21}`. The W slope uses the immediately adjacent
east, west, north and south columns at the current column's selected native
center indices. This adds eight distinct geometry-only columns per analysis.
There is no recursive horizontal expansion. A slope neighbor supplies a
native height, which depends only on its own column. The resulting 12
columns per analysis use zero-based southwest-origin coordinates on the
65 × 41 grid. The original north-to-south GRIB row is mapped to `40-j`.

Every selected column includes all 137 native centers and 138 W interfaces
with their local surface pressure, geopotential-derived terrain, 2 m
temperature/dew point, hybrid interface A/B, and native T/Q dependencies.
The height calculation integrates upward from ground, using the previous
pressure and virtual temperature at each step. The W heights use adjacent
centers with a separate extrapolated top. Geometric W conversion also
uses a centered or one-sided vertical derivative. Both shared-height remaps
search native profiles, and the W slope gathers the chosen center pair in the
four neighboring profiles. Retaining full columns and all target slots gives
#294 a closed stencil through the top without assuming that the 10 m AGL
queries identify a complete native support. The original PBL current query
uses the same four horizontal interpolation columns. This handoff concerns
the prepared wind path used by those queries. Its pending branch-order proof
belongs to #294.

The 21 UTC support also includes the #272 initializer column `(44,0)` as
a native geometry observation. #272 separately proves the pressure scan
through `(44,0)` and the run-lifetime 138-slot shared AGL target, including
its artificial-ground slot. The #291 target comparison retains its
0.00244140625 m maximum and its own evidence scope.

## Observations and comparison policy

The original probe links the verified #266 reader build at
`c70586c2b7f5258850705325881c61f557ea9bd8`. It calls the unchanged
`readwind_ecmwf` for each verified envelope, then
`verttransform_ecmwf_heights` on the actual full-domain reader arrays,
as in `verttransform_mod.f90:127–131`. The probe retains raw binary32
pressure, terrain, parameter 77 slots, native center pressure and height,
and W-interface pressure and height. It reports interface pressure using the
reader's A/B and surface pressure, following the existing #30 oracle.
Original ASL is the binary32 sum of the actual AGL height and local reader
terrain, as in the #30 oracle wrapper.

The candidate observation calls the same member admission and #30 runtime
view as #288, then runs the existing shared-height preparation on the
NVIDIA GeForce MX150 (Vulkan, 582.42). The snapshot, geometry, U/V source
upload, W interface upload, and normalized-motion identities agree with
those recorded for the ordinary resident production run. The independent
observation retains the same target-height hash and successful device
statuses. The process-local U/V owner handle varies between runs. The
comparison uses the stable upload hashes and physical preparation metadata.
The checked surface pressure is from parameter 134 of the same
checksum-verified `fort.15` as the interface pressure motion from parameter
77, in Pa/s and positive toward increasing pressure. The original reader
surface and all W slots match the #266 raw streams before the geometry
comparison. This check is independent of the prepared geometric W
comparison owned by #294.

The [comparison report][comparison] records the owning policies, evidence
identities, and signed range, mean absolute error, maximum and exceedance
count by quantity, member, horizontal position and vertical index. The
[compressed point table][points] retains the binary32 observations in Pa or
metres, source values where used, normalized indices, original Fortran
slot, signed candidate-minus-original error, absolute error, relative error
where meaningful, and the policy result for every pair. The report describes
the layout of the original and candidate raw streams and binds their
hashes. The retained original full-grid streams reproduced byte for byte
in a second invocation.

| Quantity | Values | Maximum absolute error | Outside policy |
| --- | ---: | ---: | ---: |
| Surface pressure | 37 | 0 Pa | 0 |
| Terrain ASL | 37 | 0.0000076294 m | 0 |
| Native center pressure | 5,069 | 0.015625 Pa | 0 |
| W-interface pressure | 5,106 | 0 Pa | 0 |
| Native center AGL | 5,069 | 0.015625 m | 0 |
| Native center ASL | 5,069 | 0.015625 m | 0 |
| W-interface AGL | 5,106 | 0.0234375 m | 0 |
| W-interface ASL | 5,106 | 0.0234375 m | 0 |

All surface and interface pressures agree exactly. The largest center
pressure difference is −0.015625 Pa at 21 UTC, `(24,21)`, top-down
center 125 (Fortran 13). Substituting the actual reader coefficients
and binary32 surface pressure reproduces both observed values:
averaging the A/B coefficients before computing pressure gives
94,731.546875 Pa, whereas computing the two interface pressures first
gives 94,731.53125 Pa. The difference is two binary32 ULPs at that
pressure. The largest terrain difference is one binary32 ULP. The
independent geopotential/9.81 comparison gives errors of at most
7.062 µm for the reader and 3.119 µm for the candidate. Both match their
source representation under the #266 policy.

The largest center height errors are −0.015625 m at 03 UTC, `(25,22)`,
top-down center 0. The largest interface errors are −0.0234375 m at 21 UTC,
`(26,21)`, top-down interface 0. The latter is three binary32 ULPs at
the original 78,913.6015625 m AGL and falls within the existing #30
height envelope of max(0.02 m, 1e-5 × |original|). The bottom three
centers and bottom four interfaces have a maximum AGL difference of
0.0010071 m and 0.0015107 m respectively. The maxima occur after the
full upward integration and top extrapolation. The measured pressure
rounding and cumulative height calculation explain why agreement in
surface and interface pressures can coexist with height residuals.
The probes did not isolate the contribution of every floating-point
operation to the height maxima. The paired results establish agreement
under the existing #30/#264 field-specific policies across the declared
support.

## Handoff and reproduction

Consume [handoff.json][handoff] and verify all three artifact hashes. Use
`support.json` for member epochs, normalized grid indices, source lineage
and slot inventories. Use `bilinear_cells` for prepared wind values and
`slope_neighbors_only` for additional native height inputs. Use the
`comparison.json` member identities when binding the original and device
observations. The initializer column is relevant to the #272 target, and
has no wind-query stencil of its own. The remaining scientific work is the
paired U/V/W and slope comparison and the branch-order proof in #294.

Set `HANDOFF`, `RUN_270` and `RUN_280` to the verified retained
#264/#270/#280 directories as in the [#291 replay][resolved]. Use the
existing shared `FLEXPART_DATA_ROOT`; the workflow reads the archives in
place. The original probe build uses the same local `flexpart-fortran`
image as #266, image ID
`sha256:f1641e22dcaa33020aaf15e8a0e3a0b051650307ac40d0933278a07ad95b17`.
Run the following from the repository root with an empty output directory.

```bash
OUT="$PWD/target/issue-293"
SHARED="$FLEXPART_DATA_ROOT/Target/issue-266"
mkdir -p "$OUT"
docker run --rm --network none \
  -v "$PWD:/repo:ro" -v "$OUT:/out" -v "$SHARED:/era5:ro" flexpart-fortran \
  bash -ec 'bash /repo/scripts/etex/build_eta_w_geometry_oracle.sh /era5/reader-build \
    /out/m1-geometry-oracle /repo/scripts/etex/m1_geometry_oracle.f90; \
    OMP_NUM_THREADS=1 OMP_THREAD_LIMIT=1 /out/m1-geometry-oracle /era5/reader-review-4 /out'

FLEXPART_270_HANDOFF="$HANDOFF" FLEXPART_270_MEMBERS="$RUN_270/members" \
FLEXPART_270_ORACLE="$RUN_270/oracle" FLEXPART_281_READER="$SHARED/reader-review-4" \
FLEXPART_293_SUPPORT="$PWD/fixtures/etex/m1-native-geometry-v1/support.json" \
FLEXPART_293_CANDIDATE="$OUT/candidate.json" \
FLEXPART_GPU_BACKEND=vulkan WGPU_BACKEND=vulkan FLEXPART_GPU_SOFTWARE=0 \
  cargo test --locked --features era5-petterssen-replay --lib \
    test_m1_native_geometry_observation -- --ignored --nocapture --test-threads=1

python scripts/corpus/compare_m1_native_geometry.py \
  --handoff "$HANDOFF" --members "$RUN_270/members" --reader-probe "$RUN_270/oracle" \
  --original-run "$RUN_280" --oracle-dir "$OUT" --candidate "$OUT/candidate.json" \
  --output "$OUT/comparison-replay"

python scripts/corpus/input_equivalence.py --case M1-ERA5-DET-277 \
  --m1-paired-dir fixtures/etex/m1-paired-production-v1 --m1-native-geometry \
  --handoff "$HANDOFF" --members "$RUN_270/members" --reader-probe "$RUN_270/oracle" \
  --original-run "$RUN_280" --output "$OUT/input-equivalence.json"

python scripts/corpus/test_m1_native_geometry.py
```

The comparison replays the sealed original output and stable candidate
identities. The canonical audit exits 2 for the overall unresolved input
verdict. The new negative controls cover corrupted source files and
hashes, pressure/interface motion mismatch, swapped datums, reversed
native order, incomplete columns/interfaces, and role or execution
identity substitution.

Contains modified Copernicus Climate Change Service information 2026.
Data source ERA5 Complete, DOI `10.24381/cds.143582cf`.

[audit]: ../../fixtures/etex/m1-native-geometry-v1/input-equivalence.json
[support]: ../../fixtures/etex/m1-native-geometry-v1/support.json
[comparison]: ../../fixtures/etex/m1-native-geometry-v1/comparison.json
[points]: ../../fixtures/etex/m1-native-geometry-v1/points.csv.gz
[handoff]: ../../fixtures/etex/m1-native-geometry-v1/handoff.json
[resolved]: m1-resolved-input-equivalence-291.md#offline-reproduction
