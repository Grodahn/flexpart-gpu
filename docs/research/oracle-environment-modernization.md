# Modern reference-environment version matrix (#355, ORACLE-ENV A)

Evidence level: upstream-source and package research, plus small probes with
prebuilt ecCodes tools. **No environment was built. FLEXPART and flex_extract
were not executed. This is not a scientific acceptance, and no default changes.**

Machine-readable matrix:
[`oracle-environment-modernization-v1.json`](oracle-environment-modernization-v1.json).
It holds every hash, package pin, probe result and handoff field. Resolved on
2026-12-22.

## Decision

Use **one ecCodes identity, 2.34.1**, in both proposed environments. Build it
from the official ECMWF tarball, including its Fortran interface, tools and
definitions.

| | Isolated variant (#356) | Modern stack (#358, #359) |
| --- | --- | --- |
| Profile id | `jammy-eccodes-2.34.1` | `resolute-eccodes-2.34.1` |
| Base | Ubuntu 22.04, `sha256:829f6df2…afbf7` (unchanged) | Ubuntu 26.04, `sha256:a8417def…10edd` |
| APT snapshot | `20260910T000000Z` (unchanged) | `20261215T000000Z` |
| gfortran | 11.4.0 (unchanged) | 15.2.0-16ubuntu1 |
| NetCDF C / Fortran | 4.8.1 / 4.5.4 (unchanged) | 4.9.3 / 4.6.2 |
| OpenJPEG / libaec | 2.4.0 / 1.0.6 (unchanged) | 2.5.4 / 1.1.5 |
| EMOSLIB | 4.5.9-7 (unchanged) | 4.5.9-12 |
| Python / NumPy | 3.10 / 1.21.5 (unchanged) | 3.14.3 / 2.3.5 |
| **ecCodes** | **2.24.2 → 2.34.1** | **2.34.1** |
| ecCodes Python bindings | 1.4.0 → 1.7.1 | 1.7.1 |
| FLEXPART | 11.2 `d511c8cf…`, unmodified | same |
| flex_extract | 7.1.2 `e0005c99…`, unmodified | same |

Ubuntu 26.04 LTS is feasible as the preferred base, but **not with its own
ecCodes package** (blocker B1). Newer ecCodes versions are not a free upgrade
for unmodified flex_extract 7.1.2 (blocker B2).

## Why 2.34.1

flex_extract 7.1.2 converts its whole GRIB1 output with
`grib_set -s edition=2,productDefinitionTemplateNumber=8`
(`EcFlexpart.py`, `process_output`). FLEXPART 11.2 identifies precipitation,
snow depth, cloud cover and some other fields by `paramId`
(`windfields_mod.f90:4302-4401`). The result therefore depends on the ecCodes
definitions of both the producer and the reader.

The probe converted the committed 32-message fixture and applied the text of
the 11.2 mapping rule. Producer and reader had the same version:

| ecCodes | class `od` | class `ea` | `paramId=201031` on GRIB2 `ea` |
| --- | --- | --- | --- |
| 2.24.2, 2.30.2 | CP × 1000 | CP × 1000 | passes (2.24.2) |
| **2.31.0 – 2.34.1** | **all 32 match** | **all 32 match** | **passes** (2.31.0, 2.34.1) |
| 2.35.0 | TCC and SD lost | TCC and SD lost | passes |
| 2.36.0, 2.38.3 | TCC and SD lost | conversion aborts | aborts |
| 2.40.0, 2.45.0, 2.50.0 | TCC and SD lost | all 32 match | aborts |

2.32.1, 2.33.0 and 2.41.0 were tested for the first two result columns only.
Patch releases between the tested versions were not run.

Causes in the definitions (`definitions/grib2/localConcepts/ecmf/paramId.def`):

- **CP.** Up to 2.30, CP is `0/1/10` with `unitsFactor=1000`. From 2.31.0 it is
  the local code `0/1/195` without a factor
  (ECC-1575 in the ecCodes history of changes). LSP moved to `0/1/196`
  by 2.30.0.
- **TCC and SD.** 2.35.0 added the time-mean concepts `228006` and `235141`.
  They match `typeOfStatisticalProcessing=0`, which instantaneous fields get
  when flex_extract forces template 8. The codes are then no longer 164 and
  141. This depends on the **reader**: a 2.34.1 reader decodes files from a
  2.45.0 producer correctly, but not the other way round for `od`. FLEXPART
  11.2 prints a warning, skips such a field and continues.
- **Cloud water.** `EcFlexpart.py:1655` sets `paramId=201031`. The reanalysis
  classes use a separate concept set from 2.36.0, which has no such entry.
  `CONTROL_EA5` combines `CLASS EA`, `FORMAT GRIB2` and `CWC 1`, so this
  route is affected directly.

2.34.1 is the newest version in the working window with an ECMWF release
tarball; 2.34.2 and 2.34.3 exist only as git tags. It is also the version in
Ubuntu 24.04 LTS. The tools from that independent build produced a
byte-identical converted file.

The cost is age: 2.34.1 dates from February 2024 and lacks later definitions.
It suits this pinned preprocessor. It is not a statement about newer native
ECMWF GRIB2 products, which this research did not examine.

## Demonstrated and assumed

| Statement | Evidence |
| --- | --- |
| Pinned commits equal the release tags `v11.2` and `v7.1.2` | upstream source |
| ECMWF tarball embeds commit `2fd0579a…`; sources equal the Ubuntu 24.04 orig tarball | package content |
| 26.04 `libeccodes-dev` has the Fortran modules but no `libeccodes_f90` | package content |
| Version table above; Ubuntu and conda-forge 2.34.1 agree | package-level probe |
| Bindings 1.7.1 work with library 2.34.1, Python 3.14 and NumPy 2.3.5 for the read, set and `201031` calls | package-level probe |
| `calc_etadot` needs only `SET99`, `JSPPOLE` and `FFT99`; their objects in `libemosR64.a` have no ecCodes symbols, on both bases | upstream source and package content |
| CP × 1000 with 2.24.2, and a reader stop with a 2.50.0 producer and 2.24.2 reader | executed earlier in [#334](grib2-cp-units-11.2-334.md) |
| ecCodes 2.34.1 builds on Jammy: stated requirements are met (CMake 3.22.1, GCC 11, libaec 1.0.6) | **assumed** until #356 |
| ecCodes 2.34.1 builds with GCC 15, gfortran 15 and CMake 4.2 | **assumed** until #358 |
| Unmodified FLEXPART 11.2 builds and runs with gfortran 15 and NetCDF 4.9.3 | **assumed** until #358 |
| Unmodified flex_extract 7.1.2 runs on Python 3.14 and Genshi 0.7.10; `calc_etadot` builds with gfortran 15 | **assumed** until #359 |
| The actual 11.2 reader stores the converted 2.34.1 fields correctly | **assumed** until #357 |

## Blockers

- **B1 — 26.04 archive ecCodes cannot link the reference.**
  `libeccodes-dev 2.45.0-1` omits `libeccodes_f90.so` and its static archive.
  FLEXPART (`src/makefile`, `LIBS`) and `calc_etadot` both link it. Debian fixed
  this in 2.45.4-1 (Debian bug 1127495). No 26.04 pocket had the fix at the
  pinned snapshot. *Resolution:* the source build above.
- **B2 — ecCodes 2.35 and later break unmodified flex_extract GRIB2 output.**
  See the table. *Resolution:* 2.34.1. Upstream itself reacted only in
  development commits: templates pinned to 2.35.0 (`c08ec607`, `fa0281af`),
  then the GRIB2 conversion disabled (`6bfd53bb`). None is adopted here.
- **B3 — the upstream GRIB2 regression needs a second ecCodes for its input.**
  `tests/grib2_precip.filter` aborts under `grib_filter` 2.31.0 and 2.34.1 and
  works under 2.35.0 and later. See the #357 handoff.
- **B4 — EMOSLIB is at the end of its supply.** ECMWF retired it and Ubuntu
  26.10 removed it. *Resolution:* pin the snapshot, package hash and source
  hash, all in the matrix.
- **B5 — the 26.04 build of ecCodes 2.34.1 is unproven.** GCC 15 defaults to
  C23, and the Fortran interface contains C sources. Fallbacks follow.

## Alternatives

| Option | When | Maintainer decision |
| --- | --- | --- |
| Compile ecCodes C/C++ with GCC 13 from 26.04, keep gfortran 15 | B5 occurs | no, record it |
| Ubuntu 24.04 LTS base; its archive has ecCodes 2.34.1 *with* `libeccodes_f90`, and EMOSLIB | 26.04 cannot be qualified | yes |
| ecCodes 2.45.0 from source | only GRIB1 output, or reanalysis without cloud water, is needed | yes |
| ecCodes 2.35.0, the later upstream template pin | not recommended, loses TCC and SD | yes |
| A flex_extract development commit | only if #357 or #359 proves the release unusable | yes |

No maintainer decision is needed to start #356 or #358.

## Handoff

### Build recipe for #356 and #358

These commands are proposals and have not been run. Do not install the packages
in `forbidden_packages`; they bring a second ecCodes into the image.

```bash
curl -fsSL -o eccodes.tar.gz 'https://confluence.ecmwf.int/download/attachments/45757960/eccodes-2.34.1-Source.tar.gz?api=v2'
echo 'f9b8680122e3ccec26e6ed24a81f1bc50ed9f2232b431e05e573678aac4d9734  eccodes.tar.gz' | sha256sum -c -
tar xzf eccodes.tar.gz
cmake -S eccodes-2.34.1-Source -B build \
  -DCMAKE_BUILD_TYPE=Release -DCMAKE_INSTALL_PREFIX=/opt/eccodes/2.34.1 \
  -DINSTALL_LIB_DIR=lib -DBUILD_SHARED_LIBS=ON -DENABLE_FORTRAN=ON \
  -DENABLE_AEC=ON -DENABLE_PNG=ON -DENABLE_JPG=ON \
  -DENABLE_JPG_LIBOPENJPEG=ON -DENABLE_JPG_LIBJASPER=OFF \
  -DENABLE_NETCDF=OFF -DENABLE_MEMFS=OFF -DENABLE_EXAMPLES=OFF
cmake --build build -j4
cmake --install build
```

The tarball bundles ecbuild 3.8.2, so the configure step needs no network
download of it. Then set:

```bash
export PATH=/opt/eccodes/2.34.1/bin:$PATH
export CPATH=/opt/eccodes/2.34.1/include:/usr/include:/usr/include/x86_64-linux-gnu
export LIBRARY_PATH=/opt/eccodes/2.34.1/lib:/usr/lib/x86_64-linux-gnu
export ECCODES_DIR=/opt/eccodes/2.34.1
```

Remove the hard-coded `gfortran-mod-15` entry of the current image. gfortran 15
writes module version 16, and the ecCodes modules now live in the prefix.
FLEXPART keeps `FC=gfortran eta=no arch=x86-64 ncf=yes serial=no debug=no
shared=no O_LEV=3 V=1`.

Install the Python bindings with `pip install --no-deps` from the pinned 1.7.1
wheel. On Ubuntu 26.04 use a virtual environment with `--system-site-packages`,
since the system Python is externally managed. `findlibs` comes from APT on
26.04 and from the pinned PyPI archive on 22.04. Never install `eccodeslib`: it
carries its own ecCodes library.

Required checks in the built image:

| Check | Expected |
| --- | --- |
| `codes_info -v` and `codes_info -d` | `2.34.1`, `/opt/eccodes/2.34.1/share/eccodes/definitions` |
| SHA-256 of `grib2/localConcepts/ecmf/paramId.def` there | `7b5980cb…87f` (matrix) |
| `ldd` of `FLEXPART`, `grib_set` and the bindings' library | exactly one `libeccodes`, from the prefix |
| `dpkg -l 'libeccodes*' python3-eccodes libemos0d` | not installed |
| Python `codes_get_api_version()` | `2.34.1` |

- **#356** changes only the ecCodes identity. CMake and g++ belong in a build
  stage. The matrix lists the side changes that cannot be avoided.
- **#358** keeps the two-step certificate bootstrap of
  `docker/Dockerfile.fortran`: first `ca-certificates=20260223` from the signed
  26.04 release pocket, then every package from the snapshot. 26.04 uses a
  deb822 source file, so the existing `sed` line for `sources.list` does not
  apply; use its `Snapshot:` field.
- **#358** then starts with the build of ecCodes, which decides B5. If it fails, keep
  the log, try the GCC 13 fallback, and stop before changing the base.

### #357: producer/reader matrix

Run the cells in `compatibility`. The minimum set is GRIB1 control, 2.24.2 and
2.34.1 as producers, each with both readers. Expected results:

| Producer | Reader 2.24.2 | Reader 2.34.1 |
| --- | --- | --- |
| GRIB1 | correct | correct |
| 2.24.2 GRIB2 | CP × 1000 | CP × 1000: the factor is in the file |
| 2.34.1 GRIB2 | CP and LSP unrecognised, stop | correct |

Check TCC (164) and SD (141) as well as precipitation. A lost TCC or SD causes
no error exit. The fixture has zero SD, so add a nonzero SD control.

The official regression is `tests/run_grib2_precip_test.sh` in 11.2. It
re-encodes SD, LSP and CP directly and **does not test flex_extract's
conversion**. It also needs an `eta=yes` executable, `ncdump` and the upstream
`EC2009*` weather files, which were not downloaded here. Re-encode its input
with the 26.04 archive tools 2.45.0 under their own identity (B3) and read it
with 2.34.1. If that input cannot be used, record the regression as not run.

### #359: flex_extract

Use a Fortran image from #358 and the unmodified release. Extract `libemos-dev`
with `dpkg-deb -x` into `/opt/emoslib` instead of installing it: its dependency
`libemos0d` brings the archive ecCodes. Build with `makefile_fast` and these
overrides, which replace the Debian-only `*_static` names:

```bash
make -f makefile_fast \
  ECCODES_INCLUDE_DIR=/opt/eccodes/2.34.1/include \
  LIB='-L/opt/eccodes/2.34.1/lib -Wl,-rpath,/opt/eccodes/2.34.1/lib -leccodes_f90 -leccodes /opt/emoslib/usr/lib/x86_64-linux-gnu/libemosR64.a -lm'
```

Correction from #359: this link line fails with the binutils 2.46 of the base,
because `ld` cannot merge the SFrame v2 section of `libemosR64.a`. Add
`-Wl,--discard-sframe`. See the
[#359 result](../reference-environment.md#flex_extract-712-producer-359).

Besides the routes named in #359, run one GRIB2 case of class `ea` with
`CWC 1`. If a route fails on the pinned release, keep the reproduction and ask
the maintainer. Do not switch to a development commit.

## Sources

- FLEXPART 11.2: [`windfields_mod.f90`](https://gitlab.phaidra.org/flexpart/flexpart/-/blob/d511c8cf8877a7fd1e57c48308706d0930687a62/src/windfields_mod.f90#L4302-4401),
  [`makefile`](https://gitlab.phaidra.org/flexpart/flexpart/-/blob/d511c8cf8877a7fd1e57c48308706d0930687a62/src/makefile),
  [regression script](https://gitlab.phaidra.org/flexpart/flexpart/-/blob/d511c8cf8877a7fd1e57c48308706d0930687a62/tests/run_grib2_precip_test.sh),
  [filter](https://gitlab.phaidra.org/flexpart/flexpart/-/blob/d511c8cf8877a7fd1e57c48308706d0930687a62/tests/grib2_precip.filter),
  [issue 117](https://gitlab.phaidra.org/flexpart/flexpart/-/issues/117).
- flex_extract 7.1.2: [`EcFlexpart.py`](https://gitlab.phaidra.org/flexpart/flex_extract/-/blob/e0005c99ac81d12faa45a8ff799debbd592b0dc0/Source/Python/Classes/EcFlexpart.py#L1640-1902),
  [`makefile_fast`](https://gitlab.phaidra.org/flexpart/flex_extract/-/blob/e0005c99ac81d12faa45a8ff799debbd592b0dc0/Source/Fortran/makefile_fast),
  [`CONTROL_EA5`](https://gitlab.phaidra.org/flexpart/flex_extract/-/blob/e0005c99ac81d12faa45a8ff799debbd592b0dc0/Run/Control/CONTROL_EA5),
  issues [5](https://gitlab.phaidra.org/flexpart/flex_extract/-/issues/5),
  [6](https://gitlab.phaidra.org/flexpart/flex_extract/-/issues/6),
  [13](https://gitlab.phaidra.org/flexpart/flex_extract/-/issues/13) and
  [26](https://gitlab.phaidra.org/flexpart/flex_extract/-/issues/26).
- ecCodes: [releases](https://confluence.ecmwf.int/display/ECC/Releases),
  [history of changes](https://confluence.ecmwf.int/display/ECC/History+of+Changes),
  [2.34.1 source](https://github.com/ecmwf/eccodes/tree/2fd0579a84859c5adc36ea6fce41346e9b7a6b83),
  [2.34.1 `paramId.def`](https://github.com/ecmwf/eccodes/blob/2fd0579a84859c5adc36ea6fce41346e9b7a6b83/definitions/grib2/localConcepts/ecmf/paramId.def),
  [2.35.0 `paramId.def`](https://github.com/ecmwf/eccodes/blob/cca9be268b7b4e07ee15ac912b40641a1ef66549/definitions/grib2/localConcepts/ecmf/paramId.def).
- Ubuntu: [26.04 snapshot](https://snapshot.ubuntu.com/ubuntu/20261215T000000Z/dists/resolute/InRelease),
  [22.04 snapshot](https://snapshot.ubuntu.com/ubuntu/20260910T000000Z/dists/jammy/InRelease),
  [EMOSLIB publishing history](https://launchpad.net/ubuntu/+source/emoslib/+publishinghistory).
- PyPI: [eccodes 1.7.1](https://pypi.org/project/eccodes/1.7.1/).
