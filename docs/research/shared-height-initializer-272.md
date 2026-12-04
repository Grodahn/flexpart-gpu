# Real ERA5 shared-height initializer (#272)

## Original behavior

The regional ECMWF meter-height path in FLEXPART 11.1
`c70586c2b7f5258850705325881c61f557ea9bd8` calls
`verttransform_init(n)` once from `verttransform_ecmwf`
(`verttransform_mod.f90:94–129`). The initializer loops over
`jy=0..nymin1` with `ix=0..nxmin1` inside it (`:296–338`).
It exits both loops at the first default `REAL` pressure strictly greater
than 100,000 Pa. The search compares binary32 Pa directly. There is no
integer rounding, pressure maximization or averaging. The regional reader
stores the southwest corner at index `(0,0)`. For these analyses, pressure
is the binary32 decoding of prepared parameter 134 from the same
`fort.15` as the validated #264 W. The #253 regular-grid lnsp has a separate
lineage.

The [driver](../../scripts/interpolation/shared_height_initializer_oracle.f90)
populates the original module arrays, forms `akz`/`bkz` using the pinned
reader's adjacent half-level coefficient averages
(`windfields_mod.f90:824–848`), and invokes the unchanged original
initializer. The selected coordinates are private to the upstream routine.
The driver recovers them by requiring the complete result to match exactly
one of the 2,665 column profiles produced by the unchanged upstream
`verttransform_ecmwf_heights`. It never performs its own pressure search.
The first target is exactly zero metres, at Fortran `height(1)`. The other
137 levels increase from the lowest native center to the highest.

| Input | Upstream zero-based x/y | One-based x/y | Selected pressure (Pa) |
| --- | --- | --- | ---: |
| 1994-10-23 21:00 UTC, unchanged | (44, 0) | (45, 1) | 100344.890625 |
| Strict threshold, same-row ties and larger next-row pressure | (2, 0) | (3, 1) | 100001 |
| First-cell control | (0, 0) | (1, 1) | 100001 |
| No qualifying pressure | (0, 40), upstream fallback | (1, 41) | 98439.890625 |

The original horizontal Fortran subscripts are zero-based, as are the Rust
coordinates. The one-based column ordinals in the table are for reporting.
The real selected column is 3°E, 43°N. The no-match case remains unsupported
in the GPU initializer. Restart, nesting, global/polar and native ETA routes
are outside this proof.

## GPU evidence and lifecycle

One invocation in the existing initializer walks its already-uploaded pressure
lanes and copies the selected #30 profile. Only that invocation publishes
the selected index and successful status. Later passes use the same
run-owned height and status buffers. The status word consumed by existing
stages retains its values and position. The second word exposes the selected
flat index at the final validation boundary. The canonical #76 column
workspace receives its heights by the existing device copy.

The [hardware report](../../fixtures/interpolation/shared-height-initializer-v1/hardware-report.json)
records every signed height difference, exact pressure/input/geometry/target
hashes, the original linked executable and source hashes, and the adapter
and shader identities. The unchanged #30 elementwise policy accepts a
finite pair when its absolute error is at most 0.02 m or its relative error
is at most 1e-5. On the NVIDIA GeForce MX150 (Vulkan, driver 582.42), all
138 real-data levels pass. The signed differences range from -0.0009765625 m
to +0.00244140625 m. The largest difference is at Fortran level 40.
Ground retains exact positive zero. The first-cell and ordering controls
also pass all 138 levels. A missing match emits blocked status
`[3, 4294967295]`.

The same target supplied U/V/W preparation on all 2,665 columns from each of
the 21, 00 and 03 UTC analyses. Two canonical #76 midpoint queries per
component use adjacent brackets in one encoder and one submission. The middle
source is reused with exact geometry/time/source/target identity. The
first-cell #118, #188 W and #190 #76/#171 numerical regression suites retain
their existing oracle checks. The real canonical queries demonstrate
handoff and completion on the shared target. Their wind values are outside
the initializer's paired numerical claim.

## Replay

Set [`FLEXPART_DATA_ROOT`](../meteorological-data-storage.md) to the shared
read-only provider archives. Use the existing [#266 reader recipe](era5-reader-envelope-266.md#replay)
and [#264 handoff recipe](era5-eta-w-handoff-264.md#replay). The binaries, prepared
files and handoff may live in their existing replay directories. The scripts
verify the recorded #264 snapshot, motion, pressure and reader hashes and
use the #266 checked decode for the U/V fields. The device test also compares
each enriched snapshot against its hash-bound #264 original before upload. A
changed pressure in the second analysis is rejected even when its staged hash
has been updated. The scripts stage derived validation inputs under the current
checkout's `target/`.

With `HANDOFF`, `VERTICAL_REPLAY`, `READER_BUILD`, `READER_REPLAY` and
`RAIN_REPLAY` pointing to those existing absolute directories, run from
the repository root. Set `IMAGE` to the immutable ID of the same
`flexpart-fortran` image used for the verified #266 build. The local run
used the image ID recorded alongside the reference evidence.

```bash
python scripts/interpolation/stage_shared_height_initializer.py \
  "$HANDOFF/1994102321/snapshot.json" target/issue-272/reference
PYTHONPATH=scripts/etex python scripts/interpolation/stage_shared_height_members.py \
  "$HANDOFF" "$VERTICAL_REPLAY" "$READER_REPLAY" "$RAIN_REPLAY" target/issue-272/members
docker run --rm -v "$PWD:/repo" -v "$READER_BUILD:/reader:ro" "$IMAGE" \
  bash /repo/scripts/interpolation/run_shared_height_initializer.sh \
  /reader /repo/target/issue-272/reference
FLEXPART_272_ORACLE=target/issue-272/reference FLEXPART_272_HANDOFF="$HANDOFF" \
  FLEXPART_272_MEMBERS=target/issue-272/members FLEXPART_272_REPORT=target/issue-272/hardware-report.json \
  cargo test --test shared_height_era5_gpu -- --ignored --nocapture --test-threads=1
```

The Fortran link checks both #266 build receipts and the underlying original
source and object bytes. It retains driver relocations, linked symbols,
compiler identity, executable/input/output hashes and all four raw output
streams. The [output lock](../../fixtures/interpolation/shared-height-initializer-v1/oracle-output.sha256.txt)
checks exact replay output before the device comparison. The hardware test
requires a fresh report path and fails on missing inputs, wrong hashes, absent
hardware, incomplete device status or tolerance violations.

Contains modified Copernicus Climate Change Service information 2026.
Data source ERA5 Complete, DOI `10.24381/cds.143582cf`.
