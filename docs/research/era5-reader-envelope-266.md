# Original FLEXPART ERA5/ETEX reader envelope (#266)

This evidence covers the input envelope consumed by the pristine FLEXPART
11.1 reader. It uses the original pressure paired with prepared W in
`fort.15`. The #264 provider handoff and #263 GPU transport have separate
validation gates.

The retained run passed at **1994-10-23 21:00 UTC and 1994-10-24 00:00,
03:00 and 06:00 UTC**. The 1994-10-23 06:00 UTC forecast request for the
remaining 15:00 and 18:00 analyses was still pending when this run was prepared.
The [run manifest](../../fixtures/etex/reader-envelope-v1/run-manifest.json)
binds the delivered source archive, builds and evidence. See the
[reader comparison](../../fixtures/etex/reader-envelope-v1/comparison.json)
and [precipitation audit](../../fixtures/etex/reader-envelope-v1/precipitation-audit.json)
for the complete maxima, counts, metadata and checksums.

| Comparison across the verified analyses | Maximum absolute difference |
|---|---:|
| Loaded W versus decoded prepared W | 1.192093e-7 Pa/s, exact after binary32 rounding |
| Loaded bottom W versus prepared level 137; loaded top W versus zero | 0 Pa/s |
| Independent eta-dot recurrence versus prepared W, all interfaces | 6.672206e-5 Pa/s, zero values outside the declared packing-aware envelope |
| Independent recurrence versus prepared W, bottom interface | 6.701372e-8 Pa/s |
| Loaded surface pressure versus prepared surface pressure | 0 Pa |
| Loaded interface A and B versus GRIB PV | 0 |
| Loaded model A and B versus hybrid midpoints | 9.765625e-4 Pa and 2.980232e-8 |
| Loaded terrain versus independent geopotential/gravity | 1.398645e-4 m |
| Loaded LSP and CP versus prepared point members | 0 mm/h |

Across the four cases the reader loaded 1,471,080 W values on the 65×41
grid. The complete files exited 0. Removing their precipitation messages
reproduced the inventory error with exit 1. The repository retains readable
log excerpts. The comparison records the SHA-256 of each original log
and complete reader output stream.

## Reader and original preprocessing

FLEXPART is pinned at `c70586c2b7f5258850705325881c61f557ea9bd8` and
built with `eta=no arch=x86-64` and the original `numpf=1`. Its
`windfields_mod.f90:425–426, 496–556, 757–764` reads each message's
`stepRange`, counts recognized precipitation records, and selects member
`stepRange+1`. GRIB1 table 128 parameters 142 (large-scale) and 143
(convective precipitation) are recognized directly. The GRIB2 predicates
are category 1/number 9 or ecCodes paramId 142 for large-scale precipitation,
and category 1/number 10 for convective precipitation. The latter is divided
by 1000 in `readwind_ecmwf`; see the verified producer-dependent
[#211 GRIB2 encoding audit](grib2-cp-units-211.md).

The original inventory check accepts a recognized precipitation record and
stops on the third recognized record with `numpf=1`. Its `lstep(0:2)` flags
enable three-member interpolation when all three steps are found. That path
corresponds to `numpf=3` and `RRINT=1` with three records per precipitation
parameter at `stepRange=0,1,2`. The #266 admission check requires exactly
one 142 and one 143, both at step zero. It checks the raw and prepared time,
step, parameter coding and grid explicitly before calling the reader.
The first-record admission condition in FLEXPART alone is weaker.

The source is [CDS ERA5 Complete](https://cds.climate.copernicus.eu/datasets/reanalysis-era5-complete?tab=overview)
(`class=ea, expver=1, stream=oper, type=fc, levtype=sfc`) on the same
65×41 regular latitude/longitude grid as the analyses, at 0.25 degrees
over 53°N–43°N and 8°W–8°E. ECMWF defines the ERA5 HRES forecast
accumulations as the one-hour amounts ending at forecast validity time.
[ECMWF ERA5 data documentation](https://confluence.ecmwf.int/spaces/CKB/pages/76414402/ERA5+data+documentation).

The pinned flex_extract 7.1.2 routine
`EcFlexpart.deacc_fluxes` at `e0005c99ac81d12faa45a8ff799debbd592b0dc0`
uses the `EA` class branch to convert each such hourly amount from m to an
interval-mean rate in mm/h. It applies the original `darain` routine with
`DTIME=1, RRINT=0, PUREFC=0` and no `BASETIME`. A member stamped at
analysis time T uses the four consecutive hourly intervals ending at
T−1 h, T, T+1 h and T+2 h. Its total support is [T−2 h, T+2 h]. The
FLEXPART slot receives the resulting reconstructed point value. On this
GRIB1 path the producer preserves the `m` label and `stepType=accum`,
while the payload is in mm/h and both reference and validity times are T.
The script independently evaluates the two terms in `darain` with the
decoded source amounts and compares to the original output using the
per-message ecCodes packing error and a binary64 arithmetic bound.

The [#202 mapping evidence](precipitation-interval-mapping-202.md)
identifies the same four-interval reconstruction for its OD fixture.
The ERA5 Complete replay proves this profile with the original `EA`
branch and its one-hour amounts. The ERA5 Complete forecast amounts
remain intact on disk and the producer writes the GRIB1 point members.

| Forecast reference (UTC) | Requested steps | Hourly intervals covered (UTC) |
|---|---|---|
| 1994-10-23 06:00 | 8–12 | Oct 23 13:00–18:00 |
| 1994-10-23 18:00 | 1–12 | Oct 23 18:00–Oct 24 06:00 |
| 1994-10-24 06:00 | 1–2 | Oct 24 06:00–08:00 |

These are the combined requests for all six ETEX analyses. A bounded replay
can select analyses whose complete precipitation support is already available.
The selected times and their SHA-256 comparisons belong to the run manifest.

## Assembly and independent comparison

The envelope is the original `calc_etadot` output `fort.15`, followed by
the original two precipitation messages and the original ancillary
165/166/167/168/129 messages. The T2m message precedes geopotential so
`gridcheck_ecmwf` allocates the orography array before writing to it.
This dry reader envelope permits the pinned reader's normal PBL-profile
branch when turbulent flux fields are absent. It includes the required
10-m winds and surface thermodynamics for that branch.

The direct driver links the unchanged `gridcheck_ecmwf` and
`readwind_ecmwf` objects. It retains the output slots in a little-endian
binary32 stream. The independent Python decoder checks the complete
analysis/grid/level inventory and all columns. It reverses the latitude
scan and the vertical indexing, then compares:

- all 138 W interfaces at every grid point, including an exact positive
  zero at the top and the prepared level 137 at the bottom;
- surface pressure, both hybrid A/B arrays in interface and model order,
  and pressure monotonicity at each column;
- original 10-m winds, T2m/Td2m and orography derived from original
  geopotential using the reference `g = 9.81 m/s²`;
- the two actual precipitation memory slots in mm/h.

Direct copies must equal the independently decoded values rounded to
binary32. Orography and model A/B allow two binary32 ULPs around their
binary64 counterparts, covering operand rounding and one arithmetic
rounding. The independent W recurrence uses the #70/#264 absolute floor
of 1e-7 Pa/s, relative term of 3e-5, and the half packing steps of prepared
W and surface pressure propagated through the recurrence. The binary32
reader values are compared to the decoded prepared data independently of
that recurrence.

The byte-identical missing-rain envelope must fail with a nonzero exit,
the precipitation diagnostic and no output slots. On the first selected
analysis the admission checker also rejects a nonzero time step, wrong
ECMWF parameter table, foreign MARS class and a missing rain member.
These controls mutate copies in the output directory.

## Replay

The Python acquisition script uses the official CDS client and reads
credentials from `CDS_API` or the normal CDS client configuration.
`FLEXPART_DATA_ROOT` is the shared absolute data directory. See
[meteorological data storage](../meteorological-data-storage.md).

```sh
python scripts/etex/retrieve_reader_precipitation.py
python scripts/etex/retrieve_reader_precipitation.py --ancillary
```

The second command is needed to retrieve the six #264 spectral and
ancillary archives when the original downloads are unavailable locally.
Their exact requests and hashes, the staged vertical input hashes and the
expected `fort.15` and missing-rain hashes are in
[`vertical-inputs.json`](../../fixtures/etex/reader-envelope-v1/vertical-inputs.json).
The checked-in original model-level and eta-dot data have their own
receipts under [`native-mini`](../../fixtures/etex/native-mini/README.md).

Inside the repository's `flexpart-fortran` image, mount the pinned FLEXPART
checkout read-only at `/upstream/flexpart`, the repository at `/repo` and
an output directory at `/out`. Run:

```sh
bash /repo/scripts/etex/build_era5_reader_oracle.sh /upstream/flexpart /out/reader-build
```

Inside `flex-extract`, reuse the output mount and mount the pinned
flex_extract checkout read-only at `/upstream/flex_extract` and the
shared data root at `/data`. The script can also replay already retained
#264 raw ancillary downloads via `replay_reader_w_inputs.py --ancillary-dir`.

```sh
export FLEXPART_DATA_ROOT=/data
bash /repo/scripts/etex/build_reader_calc_etadot.sh /upstream/flex_extract /out/calc-build
python3 /repo/scripts/etex/replay_reader_w_inputs.py /out/calc-build/upstream/calc_etadot_fast.out /out/vertical
python3 /repo/scripts/etex/prepare_reader_precipitation.py /upstream/flex_extract /out/rain > /out/rain.log 2>&1
python3 /repo/scripts/etex/check_reader_envelope.py /out/reader-build/era5-reader-oracle /out/vertical /out/rain /out/reader
```

Both Python commands that handle precipitation accept repeated
`--analysis YYYYMMDDHH` arguments for bounded replay. Use the same
selection for both. To replay the retained cases, repeat the option for
`1994102321`, `1994102400`, `1994102403` and `1994102406`.
The comparison command revalidates the shared CDS archives against the
recorded requests and the committed hashes where available. It checks
the prepared rain values against those archives again before passing them
to the reader. It also checks the executable against the build's checksum
and pinned checkout receipts. The build scripts keep clean-checkout receipts,
compiler and library versions, source/object/binary checksums and logs.
The comparison produces per-slot maxima and hashes in `comparison.json`
and retains the assembled files, exit logs and original reader arrays.

Contains modified Copernicus Climate Change Service information 2026.
Data source ERA5 Complete, DOI `10.24381/cds.143582cf`.
