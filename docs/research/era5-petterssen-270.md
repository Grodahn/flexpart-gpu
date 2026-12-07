# ERA5/ETEX production Petterssen replay (#270)

This bounded release uses the original 65 × 41 ERA5 Complete grid
(8°W–8°E, 43°N–53°N, 0.25° increments), 137 model levels and 138
interfaces. The source window consists of 23 October 1994 21 UTC and
24 October 00, 03 and 06 UTC. The first member initializes the common
AGL levels. The other three supply two successive three-hour brackets,
with the 03 UTC member reused. One stable passive-gas particle carrying
1 kg is released at 1.875°W, 48.125°N, 100 m AGL at 02:59 UTC. The ordinary
forward driver advances it at 02:59 and 03:00 UTC in 60 s steps.
The start is inside the available weather window. The terminal checkpoint
is at 03:01 UTC.

## Source and production path

1. [#264](era5-eta-w-handoff-264.md) locks the typed geometry snapshots and
   interface-pressure motion to the [#266 original-reader envelope](era5-reader-envelope-266.md).
   Each member uses parameter 134 from the same prepared `fort.15` as
   parameter 77. The regular-grid #253 lnsp and the native full-level
   parameter 135 belong to separate representations. The
   [staging command](../../scripts/interpolation/stage_shared_height_members.py)
   checks the existing receipts and ecCodes decode, and adds model U/V
   (131/132) and 10 m U/V (165/166) to the same #29 snapshots. The original
   reader confirms all 2,942,160 binary32 wind values, including the 10 m
   slot. The retained #264 geometry and motion files are checked against the
   frozen receipt before any GPU work.
2. [#30](../../src/meteorology/vertical.rs)
   `reconstruct_vertical_geometry_with_motion` supplies the source heights,
   pressures and upward-positive interface W. `SharedHeightSource::upload`
   and [#184/#272](../../src/gpu/shared_height.rs) initialize one AGL target
   at zero-based column (44,0), then prepare U/V across all four grids.
   [#188](../../src/gpu/shared_height_w.rs) prepares W from normalized
   interfaces and applies the existing interior slope correction.
   [#190](../../src/gpu/meteorology/shared_w.rs) admits the prepared vector.
3. [#173](../../src/simulation/timeloop/meteorology.rs)
   `CanonicalMeteorologyBracket::from_shared_height_vector` binds source
   pairs to the shared target. `ForwardTimeLoopDriver::prepare_canonical_meteorology`
   adopts the owners. The [ordinary driver](../../src/simulation/timeloop/forward/timestep.rs)
   resolves both current and predicted times and runs in
   `ForwardTimeLoopMode::DeterministicAdvectionOnly`. The
   [resident Petterssen operator](../../src/gpu/advection_resident.rs) uses
   [#76/#171](../../src/gpu/meteorology/resident.rs) to sample the matching
   U/V/W values and publishes the corrected state with the production ledger.
   PBL, turbulence, settling, wet/dry deposition, convection and radioactive
   decay are outside this run. The GPU owns the preparation, sampling and
   transport intermediates. Observations read back completed device results.

The earlier admission audit identified the lower-left pressure rejection.
[Its stage report](era5-petterssen-270-admission.json) records the first
qualifying column and pressure on all four members. The original
[`verttransform_init` check in #272](shared-height-initializer-272.md)
and its merged GPU implementation resolved that prerequisite. The
deterministic operator selection was verified separately in #273.

## Independent comparison

The [Fortran probe](../../scripts/interpolation/era5_petterssen_oracle.f90)
links the verified #266 build of FLEXPART 11.1 at
`c70586c2b7f5258850705325881c61f557ea9bd8`. It calls the unchanged
`gridcheck_ecmwf`, `readwind_ecmwf`, `verttransform_ecmwf`,
`interpol_wind` and `interpol_wind_short` on all four original-reader
GRIB envelopes. The reader fills the first native U/V slot with U10/V10
and reverses both the latitude scan and model-level order before the
vertical transform. The probe's unused potential-vorticity argument
does not participate in the wind or height comparisons.

The probe uses the original current and predicted wind interpolants and
the predictor/half-difference order of `advance_mod.f90::petterssen_corr`
to calculate an independent reference for the two interior positions.
FLEXPART recomputes horizontal scaling at the predictor latitude
(`advance_mod.f90:776–805`). The GPU run uses its existing run-owned
conversion evaluated at 48.125°N for this short displacement.
The position envelope is 3e-6 grid intervals in each horizontal axis
(roughly 6–8 cm on this grid), and 0.0002 m AGL. These bounds cover
binary32 split-position rounding, the fixed-latitude scale over this
short interval and propagation of the wind comparison allowance.
The wind samples use the existing #190 absolute-plus-relative limit
of 1e-6 m/s + 1e-5 × max(|GPU|, |oracle|). The 138 target heights use
the existing #30 acceptance rule of 0.02 m absolute or 1e-5 relative.
The west-edge ground spot check at 04:30 UTC uses the same prepared
fields through #76 and compares U/V/W against the original interpolant.
The test records the actual query lanes used during Petterssen, their
source IDs, times, weights, sample values and device status.

## Hardware result

The [machine-readable hardware report](../../fixtures/etex/petterssen-v1/hardware-report.json)
records both production submissions and the terminal ledger checkpoint on an
NVIDIA GeForce MX150 (Vulkan, NVIDIA 582.42). The 138 target heights agree
with the original transform within the existing policy, with a maximum
absolute error of 0.00244140625 m. All U/V/W and particle comparisons pass.
The largest interior W difference was 1.24e-7 m/s. The final AGL height
differed from the original-routine reference by 0.0000168 m.

| UTC after step | Longitude | Latitude | Height (m AGL) |
| --- | ---: | ---: | ---: |
| 03:00 | −1.86995092° | 48.12623382° | 99.9953079 |
| 03:01 | −1.86491251° | 48.12747455° | 99.9906540 |

Over 120 seconds the particle moved about 748.73 m east and 275.16 m
north in the local grid metric and descended 9.35 mm AGL. The terminal
ledger retained 1 kg airborne from the 1 kg release, with zero exits and
zero losses in this case. The receipt identifies the tested code commit.
The follow-up commit only records the evidence and results.

## Replay

First use the [#266](era5-reader-envelope-266.md#replay) and
[#264](era5-eta-w-handoff-264.md#replay) recipes from the shared, read-only
[`FLEXPART_DATA_ROOT`](../meteorological-data-storage.md).
Set `HANDOFF`, `VERTICAL_REPLAY`, `READER_BUILD`, `READER_REPLAY`
and `RAIN_REPLAY` to those verified absolute directories. The build
and replay hashes bind to the same pristine-source and build receipts as
the #272 initializer proof. The Oracle image ID recorded for this run
is `sha256:f1641e22dcaa33020aaf15e8a0e3a3a0b051650307ac40d0933278a07ad95b17`.

Choose an unused `RUN` directory under the checkout. The command below
uses the Linux container with the original build and GRIB directories
mounted read-only, then runs the Rust test directly on the hardware host.

```bash
set -euo pipefail
RUN=target/issue-270/replay
IMAGE=sha256:f1641e22dcaa33020aaf15e8a0e3a3a0b051650307ac40d0933278a07ad95b17
mkdir -p "$RUN/oracle"
PYTHONPATH=scripts/etex python scripts/interpolation/stage_shared_height_members.py \
  "$HANDOFF" "$VERTICAL_REPLAY" "$READER_REPLAY" "$RAIN_REPLAY" "$RUN/members" \
  --all-reader-confirmed > "$RUN/stage.log" 2>&1
docker run --rm -v "$PWD:/repo" -v "$READER_BUILD:/reader:ro" \
  -v "$READER_REPLAY:/met:ro" "$IMAGE" bash /repo/scripts/interpolation/run_era5_petterssen_oracle.sh \
  /reader /met "/repo/$RUN/oracle" > "$RUN/oracle.log" 2>&1
WGPU_BACKEND=vulkan FLEXPART_GPU_SOFTWARE=0 FLEXPART_GPU_VALIDATION=0 FLEXPART_GPU_COMPACTION=0 \
  FLEXPART_270_HANDOFF="$HANDOFF" FLEXPART_270_MEMBERS="$RUN/members" \
  FLEXPART_270_ORACLE="$RUN/oracle" FLEXPART_270_REPORT="$RUN/hardware.json" \
  cargo test --features era5-petterssen-replay --lib test_era5_petterssen_forward_production -- --nocapture --test-threads=1 \
  > "$RUN/hardware.log" 2>&1
```

The [oracle output lock](../../fixtures/etex/petterssen-v1/oracle-outputs.sha256.txt)
covers the executable, original reader U/V binary streams and the original-routine
reference rows. The runner also records the executed build inputs, full GRIB
hashes, linked routine names, driver relocations and compiler identity. The
hardware test checks the lock and rejects missing or changed source files,
mismatched geometry and motion, missing near-surface wind, unsupported active
forcing or a predicted request beyond the bracket. Nonzero process exit or
missing required execution evidence fails the replay.

## M1 boundary

This proof covers the #270 real-data production handoff and bounded transport
observations. [#263](https://github.com/Grodahn/flexpart-gpu/issues/263)
owns source-equivalent release identity, a paired run of the complete original
FLEXPART executable, trajectory and termination comparisons, complete scope
ledger closure, and the aggregate reproducible scientific verdict.
[#277](https://github.com/Grodahn/flexpart-gpu/issues/277) owns original-only
reference preflight for that comparison.

Contains modified Copernicus Climate Change Service information 2026.
Data source ERA5 Complete, DOI `10.24381/cds.143582cf`.