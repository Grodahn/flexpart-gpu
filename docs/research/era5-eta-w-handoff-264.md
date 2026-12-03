# ERA5 Complete eta-dot and FLEXPART W handoff (#264)

**Bounded offline evidence.** Six analyses passed original preprocessing. Four
also passed the pristine FLEXPART reader and the full-grid typed #30 handoff.
The prepared fields remain offline inputs. GPU transport integration belongs
to #32-D.

## Original inputs and pressure

The analyses are 1994-10-23 at 15, 18 and 21 UTC and 1994-10-24 at 00, 03
and 06 UTC. The CDS ERA5 Complete product uses ECMWF class `ea`, experiment
`1`, stream `oper`, analysis type `an` and zero forecast step. The native
model fields 130/131/132/133, parameter 77 in s⁻¹, and the surface fields
129/165/166/167/168 use the regular 65 × 41 grid at 0.25 degrees from 53°N
to 43°N and 8°W to 8°E. The original north-to-south scan is reversed for
the canonical south-to-north array. Vertical labels 1–137 increase towards
the surface and carry the original 138 pairs of hybrid A/B coefficients.

The original T639 spectral lnsp (152 at hybrid level 1) has its own CDS
request without a target grid. Pristine flex_extract 7.1.2
`e0005c99ac81d12faa45a8ff799debbd592b0dc0` transforms this spectral field and
exponentiates it to obtain surface pressure, then uses that pressure for
the `META=1, METADIFF=0, MOMEGA=0, MDPDETA=1` preparation. The replay checks
the original archive hashes and matches the staged GRIB messages byte for
byte. It checks all relevant prepared records, including time, class,
grid, units, 137 level labels, and shared PV. See the [original CDS
requests and staged hashes](../../fixtures/etex/reader-envelope-v1/vertical-inputs.json),
[native receipts](../../fixtures/etex/native-mini/README.md), and
[executable/run manifest](../../fixtures/etex/reader-envelope-v1/run-manifest.json).

Use parameter 134 (Pa) from the **same fort.15** as prepared 77 for #30.
Original and prepared 77 share the GRIB parameter identity and unit
label. The pinned writer and its checksums establish the prepared Pa/s
semantics. Level k contains interface k below model level k in the
top-down array. Index 0 is the reader's exact top zero and interface 137
is the computed bottom value. The #253 regular-grid lnsp is a separate
pressure representation. At 43.25°N, 0.25°W on 24 October at 06 UTC,
it gives 96,601.698 Pa while fort.15 gives 98,250.352 Pa. The maximum
difference is 1,648.654 Pa. Substituting it leads to 628,458 out-of-envelope
W values with a maximum absolute error of 0.04463414 Pa/s.

## Comparisons

- **Original W:** 2,206,620 values, including all 138 interfaces at all
  six times. The independent binary64 recurrence had zero exceedances,
  with maximum error 6.818202e-5 Pa/s. The #70 envelope stays at
  max(1e-7 Pa/s, 3e-5 × |prepared W|) plus the half packing step of W and
  the half packing step of prepared pressure propagated through the
  affine recurrence. Pressure packs in steps of 0.5 Pa. The maximum W
  half-step is 6.103515625e-5 Pa/s. The alternate affine evaluation
  confirms operation-order insensitivity at the checked precision.
- **Rust Eta-dot:** The independent recurrence using the Rust CLI's
  actual parsed binary32 operands reproduced every diagnostic result
  bit for bit. All 11 legacy failures are at interfaces 136–137, with
  errors from 1.76e-7 to 1.46e-6 Pa/s. Pressure and A/B are exactly
  representable in binary32. The report separates for each failure the
  intrinsic rounding of raw GRIB-decode values to binary32, the effect
  of parsing their decimal JSON at a midpoint, and the remaining packing
  residual. Explicit rounding to nearest binary32 changes the affected
  cells and still produces 13 exceedances. Cancellation in the alternating
  recurrence makes the lower interfaces sensitive to raw eta-dot rounding.
  This establishes the diagnostic's precision limit under the existing
  envelope. The handoff consumes the independently matched original
  prepared W. Raw eta-dot retains its fail-closed production behavior.
- **Unmodified reader:** FLEXPART 11.1 at
  `c70586c2b7f5258850705325881c61f557ea9bd8` exited 0 on 23 October at
  21 UTC and 24 October at 00, 03 and 06 UTC. All 1,471,080 W slots match
  independent GRIB decoding after binary32 rounding. The largest
  binary64-decode difference is 1.192093e-7 Pa/s. Surface pressure, 10-m
  wind and 2-m thermodynamic fields match after rounding. Orography is
  independently reconstructed from surface geopotential using
  9.81 m/s². The four missing-rain controls exited 1 before output.
  The two earlier analyses lack the original rain envelope. See
  [#266 Reader evidence](era5-reader-envelope-266.md).
- **Typed #30 handoff:** All 65 × 41 cells on the four reader-confirmed
  analyses retain 137 model levels and 138 W interfaces. Each handoff
  contains a `Snapshot` and `NativeVerticalMotion` in Pa/s, positive
  towards increasing pressure, with a receipt binding their hashes to
  the fort.15 and reader slot hashes. Twelve original routine comparisons
  use the ETEX (48°N, 2°W) and Pyrenees (43.25°N, 0.25°W) columns. The
  full-grid results at these indices match the selected-column runs.
  Original `verttransform_ecmwf_heights` results differ by at most
  0.018125 Pa in pressure, 0.025625 m AGL, 0.025938 m ASL and
  4.778e-7 m/s in geometric W. A separate unit-pressure-motion probe
  measures `pinmconv` through the same routine at every interface,
  including the top. An offline handoff is emitted for the four Reader
  analyses. The two other analyses contribute direct-routine and
  preprocessing evidence.

The [comparison](../../fixtures/etex/eta-w-handoff-v1/comparison.json) lists
all 11 failed diagnostics by latitude, longitude and interface, all reader
slot maxima, and the per-column #30 metrics. The [oracle lock](../../fixtures/etex/eta-w-handoff-v1/geometry-output.sha256.txt)
records the actual and unit-probe input token hashes and text output hashes.
A [retained original output](../../fixtures/etex/eta-w-handoff-v1/pyrenees-1994102406-oracle.txt)
covers the 06 UTC Pyrenees column. The [candidate build receipt](../../fixtures/etex/eta-w-handoff-v1/candidate-build.json)
identifies the Rust binaries. The [handoff manifest](../../fixtures/etex/eta-w-handoff-v1/handoff-manifest.json)
records the four reproducible snapshot/motion pairs.

## Replay

Set `FLEXPART_DATA_ROOT` to the [shared data location](../meteorological-data-storage.md).
Follow the [#266 archive and build steps](era5-reader-envelope-266.md#replay).
Keep its pinned reader/precipitation, vertical replay and reader-build
directories. Use the four reader analysis selectors in both precipitation
preparation and reader verification. Original spectral and surface archives
can also be read from an existing archive with `--ancillary-dir`.
Keep the reader output's `comparison.json` with its per-case logs and arrays.
The replay checks fresh logs against that run's receipt since Fortran
backtrace addresses can change between runs. The reader binary and the
input and output data streams remain bound to the committed #266 checksums.

Run the #30 link step in the same `flexpart-fortran` image and mount the
repository at `/repo`. The output digest is bound to the committed #266
build receipts.

```sh
bash /repo/scripts/etex/build_eta_w_geometry_oracle.sh /out/reader-build /out/vertical-oracle
```

With NumPy, Python ecCodes and the two Rust diagnostic binaries available
on the same Linux host as the oracle, run:

```sh
cargo build --bin eta-dot-column-report --bin vertical-column-report
OMP_NUM_THREADS=1 python scripts/etex/audit_eta_w_handoff.py \
  --inputs /out/vertical --reader-output /out/reader --rain /out/rain \
  --eta-report target/debug/eta-dot-column-report \
  --vertical-report target/debug/vertical-column-report \
  --direct-oracle /out/vertical-oracle \
  --report /out/eta-w-comparison.json --handoff-dir /out/eta-w-handoff
```

On hosts that cannot execute the Fortran oracle, pass `--geometry-evidence`
with an existing directory of exact `run-DD-HH-COLUMN.actual` and
`run-DD-HH-COLUMN.output` oracle streams. The replay checks their digests
and regenerates the source-derived input tokens before comparison. The
`--report` requires a new file, and `--handoff-dir` requires a separate new
directory. The handoff manifest is written
after the four validated pairs, and consumers must verify all file hashes
before using a pair. Prepared GRIB and full-grid outputs belong in the
replay directory.

Contains modified Copernicus Climate Change Service information 2026.
Data source ERA5 Complete, DOI `10.24381/cds.143582cf`.
