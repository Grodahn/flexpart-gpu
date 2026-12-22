# FLEXPART reference environment

The default reference of the project is **FLEXPART 11.2** in the toolchain
environment **`resolute-eccodes-2.34.1`** (#327,
[cutover record](reference-cutover-327/README.md)). This document describes its
selection and execution, the frozen #318 toolchain and the historical 11.1
replay. The upstream repository is read-only for this project: it is never
modified, and no issues or pull requests are filed there from this work.

## Reference selection

The [selection registry](../reference/flexpart-selection.json) names the active
version and environment. The source identity is stored in
[the 11.2 pin](../reference/flexpart-11.2.json), the toolchain in
[the environment manifest](../reference/environments/resolute-eccodes-2.34.1.json).
Selection does not certify a build, a runtime profile or a scientific result.

| Wanted | Selection | Where |
| --- | --- | --- |
| 11.2 in `resolute-eccodes-2.34.1` | none | every selector, runner, consumer and gate |
| Frozen #318 toolchain (Jammy, ecCodes 2.24.2) of the same 11.2 pin | `--reference target --environment jammy-eccodes-2.24.2` | `run-corpus.sh oracle`, `oracle_ci_images.py` |
| Historical FLEXPART 11.1 | `--reference historical --version 11.1` | `run-corpus.sh`, `oracle_ci_images.py`; `--reference historical` for `agent_validation.py` |
| 11.1 fixtures in Rust tests | `FLEXPART_GPU_<FAMILY>_REFERENCE=11.1` | `MET_A`, `MET_B`, `MET_C`, `SETTLING`, `TRANSPORT_TOP`; M1 uses `FLEXPART_270_REFERENCE` |

```bash
python scripts/oracle_reference.py
python scripts/oracle_reference.py historical --version 11.1
python scripts/test_oracle_reference.py
```

The standard-library selector validates all registered pins and the active
environment for every request. It rejects duplicate identities, unknown
versions, the Jammy name under any other selection and conflicting requests. It
never resolves a floating tag or falls back to another reference. The JSON
result names version, environment, pinned commit, manifest path and SHA-256. Its
status is `REFERENCE_IDENTITY_ONLY`, not PASS.

In the selector itself, `target` without an environment names the frozen #318
release manifest, because receipts are bound to it. Execution entry points
resolve `target` without an environment to the active reference.

Manifest-aware consumers take the resolved path directly, for example the
pristine-checkout verifier:

```bash
manifest="$(python scripts/oracle_reference.py --format manifest-path)" || exit 1
cargo run --bin reference-check -- verify --checkout ../flexpart-11.2 --manifest "$manifest"
```

The Python API in [oracle_reference.py](../scripts/oracle_reference.py)
provides `resolve_execution()` for entry points, `resolve_reference(mode, version=...)`, the immutable
`ReferenceSelection`, `require_identity(selection, version=..., pinned_commit=...)`
and `require_run_reference(selection, document)`. The last function checks
the expected #53 oracle summary commit and oracle-bound execution revisions;
it does not replace the existing #53 integrity, artifact-byte and coverage
verification. Use it in addition to those checks before scoring.

```bash
python scripts/oracle_reference.py --check-run-manifest path/to/run_manifest.json
```

This identity-only check rejects a 11.1 manifest selected as 11.2, including
a changed summary with stale execution revisions. A correct reference identity
is necessary but not sufficient for artifact attribution. The selected pin
SHA-256 and commit enter the #51/#53 bindings together with the oracle
executable and qualified profile. The versioned cache separately binds the
manifest, source revision, build options and toolchain image.

## FLEXPART 11.2 qualification and handoff (#318)

This section describes the frozen Jammy toolchain in which 11.2 was first
qualified. Its commands select it explicitly. New work uses the
[active environment](#modern-toolchain-environment-358).

The target profile in [the 11.2 reference manifest](../reference/flexpart-11.2.json)
uses the pinned upstream release under GPL-3.0-or-later. The release
`LICENSE` contains GPL v3 and the original source headers and `CITATION.cff`
identify the or-later grant. The verifier checks the release tag, commit,
license bytes and clean checkout. The build reads the pinned Git tree on a
read-only mount and compiles in scratch storage. The upstream `src/makefile`
generates `FLEXPART_build.f90` with the full selected commit.

The shared Fortran image is the existing digest-locked Jammy toolchain
([image lock](../docker/oracle-ci-images.json)). The qualified profile uses
gfortran 11.4.0, NetCDF-Fortran 4.5.4 and ecCodes 2.24.2. The make invocation
sets `eta=no`, `ncf=yes`, `arch=x86-64`, `serial=no` and `O_LEV=3`
explicitly. This preserves the historical architecture and optimization
flags with the new makefile, whose defaults include eta coordinates and
`-O2`. The run container enforces the eight OpenMP settings in the manifest,
including one OpenMP thread, one active level and disabled dynamic teams.

From the repository root in Bash with Docker and Python available:

```bash
export FLEXPART_DATA_ROOT=/absolute/path/to/shared/flexpart-data
python scripts/oracle_reference.py target
python scripts/oracle_release_build.py fetch-release
python scripts/oracle_release_build.py verify-release

mkdir -p target/oracle-11.2
status=target/oracle-11.2/build-status.json
python scripts/oracle_release_build.py prepare --reference target --status-output "$status"
# Repeat this command to verify and reuse the published build.
python scripts/oracle_release_build.py prepare --reference target --status-output "$status"

bash scripts/run-corpus.sh oracle ADV-ANA-001 --reference target --environment jammy-eccodes-2.24.2
```

With a pre-existing clean v11.2 checkout, pass `--oracle-checkout PATH` to
the Python commands and set `FLEXPART_DIR=PATH` for the corpus runner.
Without `FLEXPART_DATA_ROOT`, the target uses this checkout's `target/`
directory. For CI-style preparation use
`python scripts/oracle_ci_images.py fortran --reference target --environment jammy-eccodes-2.24.2 --status-output "$status"`.
Both entry points select the same locked image and cache. The release
adapter uses the existing cache validation, artifact hashing and status
format. The historical cache owner retains the exact script bytes bound
by the frozen 11.1 Oracle receipts. The image is
pulled by digest only when absent locally. The first compile reports
`REBUILT` and an intact entry reports `REUSED`. `--clean` recompiles in
scratch and checks the regenerated products against the retained build.

For #320â€“#324, use the same `FLEXPART_DATA_ROOT`. The shared source is under
`Target/oracle-cache/sources/flexpart-11.2`, compiled artifacts under
`Target/oracle-cache/flexpart-11.2/<cache-key>/artifacts` and generated GRIB
under `Target/oracle-cache/meteo/<forcing-key>`. The status file resolves
the immutable image ID and the current build receipt. It is local to each
caller. The build receipt binds the release, pin SHA-256, qualified flags,
toolchain, image, libraries, executable and every Fortran object/module.
The cache validates those bytes and uses a per-key lock and atomic directory
publication across worktrees. Cache directories and the weather mount are
read-only inputs to execution and probes.

To link a probe in the same toolchain, first prepare a valid build as above.
The example links the original module/object set with a small observation
driver. Replace the driver with the issue-owned observation code and record
its own source, binary and outputs. The original model main program object
is excluded from the link.

```bash
cat > target/oracle-11.2/probe.f90 <<'EOF'
program probe
  use par_mod, only: r_earth
  implicit none
  print *, r_earth
end program probe
EOF
build_dir="$(python -c 'from pathlib import Path; import json,sys; print((Path(json.load(open(sys.argv[1]))["metadata"]).parent / "artifacts").as_posix())' "$status")"
image="$(python -c 'import json,sys; print(json.load(open(sys.argv[1]))["docker_image_id"])' "$status")"
probe_dir="$(python -c 'from pathlib import Path; print(Path("target/oracle-11.2").resolve().as_posix())')"
MSYS_NO_PATHCONV=1 docker run --rm --network none \
  --mount "type=bind,source=$build_dir,target=/build,readonly" \
  --mount "type=bind,source=$probe_dir,target=/probe" --workdir /probe \
  "$image" bash -O extglob -euc '
    gfortran -fopenmp -mcmodel=large -I/build probe.f90 /build/!(FLEXPART).o \
      -leccodes -leccodes_f90 -lnetcdff -o probe
    ./probe
  '
```

Existing routine-oracle launchers expect an oracle checkout whose `src/`
holds the compiled objects. [`scripts/oracle_routine_probe.py`](../scripts/oracle_routine_probe.py)
builds that view from the same cache without modifying it (#321). `view`
verifies the build status against the committed receipt and clones the pin.
It copies the verified objects and records an LF-normalised repository
snapshot. `run` executes a launcher in the receipt's image under the 11.2
OpenMP profile. `verify` re-checks a frozen family directory, including its
`recipe.json`, `view.json` and oracle-only #53 `run_manifest.json`, against the
committed receipt. [The #321 research note](research/flexpart-11.2-meteorology-321.md#321-a-results-332)
lists the regeneration commands per package.

```bash
python scripts/oracle_routine_probe.py view --environment jammy-eccodes-2.24.2 --build-status "$status" --output target/oracle-11.2/<new-run>/view
python scripts/oracle_routine_probe.py verify --environment jammy-eccodes-2.24.2 fixtures/interpolation/contract-v2
```

The qualification run retains the exact normalized `ADV-ANA-001` Fortran
fixtures, generated GRIB, consumed upstream ancillary options, native
output, decoder summary and process log. The historical case declaration
is hashed as the input fixture authority. The explicit target execution
binds its own 11.2 profile and executable separately. Successful runs
write the #53 `run_manifest.json` with an `execution_receipt` and native
process exit status under
`Target/corpus/oracle-releases/11.2/run.*/oracle/ADV-ANA-001/`.
The overall #53 attribution is `PARTIAL` because the run contains only
the oracle. The qualification applies to building and executing the
original model. Downstream issues can select their own existing synthetic
case using the same command. Successful execution of another case records
`ORACLE_EXECUTION_COMPLETED`. Issue #323 provides the separate [11.2 stochastic identity qualification](oracle-stochastic-identity-11.2.md) and validation-only instrument.

Historical replay uses the original 11.1 checkout and output layout.
Point `FLEXPART_DIR` at that checkout when it is outside the sibling path.

```bash
python scripts/oracle_reference.py historical --version 11.1
bash scripts/run-corpus.sh oracle ADV-ANA-001 --reference historical --version 11.1
```

The published [build receipt](../fixtures/corpus/proofs/flexpart-11.2-execution-v1/build.json)
and [execution receipt](../fixtures/corpus/proofs/flexpart-11.2-execution-v1/run_manifest.json)
record the checked-in qualification. The complete evidence directory is
`Target/corpus/oracle-releases/11.2/run.BFcRtue4/` in the shared data
root. This run produced two native concentration grids at 00:30 and 01:00
UTC on 2024-01-01.

## Modern toolchain environment (#358)

`resolute-eccodes-2.34.1` is the active environment (#327) for the same pristine
FLEXPART 11.2 pin. It uses the versions selected in
[#355](research/oracle-environment-modernization.md). The Jammy profile of #318
keeps its image, build cache key and receipts and is selected by name only.

| | `--reference target --environment jammy-eccodes-2.24.2` (#318) | default |
| --- | --- | --- |
| Manifest | [`flexpart-11.2.json`](../reference/flexpart-11.2.json) | [`resolute-eccodes-2.34.1.json`](../reference/environments/resolute-eccodes-2.34.1.json) |
| Image lock | [`oracle-ci-images.json`](../docker/oracle-ci-images.json) | [`oracle-ci-images.resolute-eccodes-2.34.1.json`](../docker/oracle-ci-images.resolute-eccodes-2.34.1.json) |
| Recipe | [`Dockerfile.fortran`](../docker/Dockerfile.fortran) | [`Dockerfile.fortran-resolute`](../docker/Dockerfile.fortran-resolute) |
| Base | Ubuntu 22.04 | Ubuntu 26.04 |
| gfortran | 11.4.0 | 15.2.0 |
| ecCodes | 2.24.2, archive package | 2.34.1, built from the ECMWF tarball |
| NetCDF C / Fortran | 4.8.1 / 4.5.4 | 4.9.3 / 4.6.2 |
| Execution profile id | `flexpart-11.2-single-thread` | `flexpart-11.2-single-thread.resolute-eccodes-2.34.1` |

The environment manifest inherits the source pin, make arguments, effective
compiler flags, OpenMP settings, inputs and qualified case. The selector
rejects a manifest that changes any of them. No flag was changed.

```bash
export FLEXPART_DATA_ROOT=/absolute/path/to/shared/flexpart-data
environment=resolute-eccodes-2.34.1
status=target/oracle-11.2/build-status-$environment.json
python scripts/oracle_release_build.py fetch-release
python scripts/oracle_reference.py
python scripts/oracle_environment.py qualify --environment $environment
python scripts/oracle_ci_images.py fortran --status-output "$status"
bash scripts/run-corpus.sh oracle ADV-ANA-001
```

The synthetic weather of this environment is cached in
`Target/oracle-cache/meteo-resolute-eccodes-2.34.1`. The #324 checker looks up
the retained #318 weather by content in `meteo` and rejects a second copy there.

Repeat the `oracle_ci_images.py` command to reuse the build. Add `--clean` to
recompile and compare every byte with the retained build. The image is in the
existing private GHCR package. Log in with a token that has `read:packages`,
or rebuild it with the command in the recipe header.

### Qualification result

Evidence level: original build and original-only execution. This is not
scientific acceptance, general output equivalence or candidate parity. The
receipts are in
[`flexpart-11.2-resolute-eccodes-2.34.1-v1`](../fixtures/corpus/proofs/flexpart-11.2-resolute-eccodes-2.34.1-v1/run_manifest.json).

| Check | Result |
| --- | --- |
| ecCodes 2.34.1 with GCC 15.2, gfortran 15.2 and CMake 4.2.3 | builds; blocker B5 of #355 did not occur and no fallback was used |
| Unmodified FLEXPART 11.2 with gfortran 15.2 | builds; checkout clean before and after |
| ecCodes in the image | one library pair, in `/opt/eccodes/2.34.1/lib`; `grib_set`, the Python bindings and `FLEXPART` all load it |
| Definitions | `/opt/eccodes/2.34.1/share/eccodes/definitions`; the `paramId.def` hash equals the #355 pin |
| Fresh, cached and `--clean` build | `REBUILT`, `REUSED`, and a byte-identical recompilation |
| Independent `--no-cache` image build | same ecCodes files, 87 FLEXPART objects and modules, and executable; only the image digest differs, because layer timestamps do |
| `ADV-ANA-001` | `ORACLE_EXECUTION_QUALIFIED`, two native concentration grids |

The base package `libgfortran5` and the other GCC runtime libraries come from
GCC 16 in this snapshot, as Ubuntu ships them. The compiler is 15.2.0.

**Diagnostic comparison with #318**
([record](../fixtures/corpus/proofs/flexpart-11.2-resolute-eccodes-2.34.1-v1/comparison-318.json)).
The generated GRIB input, the consumed options and all native binary output,
including both concentration grids, are byte-identical. Both NetCDF files
differ in bytes. A one-off read with `h5py` found equal values except for the
particle averages `lon_av` and `lat_av` in `partoutput_*_init.nc`, which differ
by one float32 step (9.5e-7° and 3.8e-6°). The other differences are the
library versions and creation time in the file attributes. This case is
deterministic advection without turbulence or deposition, so it says nothing
about other physics.

### Fail-closed boundaries

- A build or run receipt of one environment is rejected under the other. This
  holds in both directions, also after its manifest hash or profile id is
  relabelled.
- `qualify` rejects a foreign definitions path and the Jammy image.
- A second or changed ecCodes library, a changed object, a wrong image label
  and a changed recipe are rejected.
- The #323 seedable instrument is not qualified here. `--seedable-mode`
  cannot be combined with `--environment`.

```bash
python scripts/oracle_environment.py verify --environment resolute-eccodes-2.34.1 \
  --evidence fixtures/corpus/proofs/flexpart-11.2-resolute-eccodes-2.34.1-v1
python scripts/test_oracle_environment.py
```

### Handoff to #357 and #359

| Item | Value |
| --- | --- |
| Environment id | `resolute-eccodes-2.34.1` |
| Image | `ghcr.io/grodahn/flexpart-gpu-oracle-fortran@sha256:2fa7636a75341458c473959e299338b76942f3bc0cd7f0282f5d0de7f96963f2` |
| Build cache key | `f17b2930e3b98d00d6adcc7fd3e95d1c27e61fe62bc6fb06ae79005bcf76ac78` |
| Executable SHA-256 | `904211d6497d46e8e37a02691e35225f123ccb5206b3166cb238e003ad7303d1` |
| Run ID | `023cb8545897402ad0ec40e27261d3ba0f1b348d0ea65b9a99cb836f34bb64b0` |
| Compiled objects | `Target/oracle-cache/flexpart-11.2/<cache key>/artifacts` in the data root |
| Complete run | `Target/corpus/oracle-releases/11.2-resolute-eccodes-2.34.1/run.PmuboCSW/` in the data root |

Python callers use `resolve_reference("target", environment=ID)`,
`locked_image(root, "fortran", pull=False, environment=ID)` and
`require_environment_build(selection, build)`. A #53 manifest for the
environment needs the profile id above, and an `execution_receipt` with
`environment` and `reference_manifest_sha256`.

- **#357.** `grib_set`, `grib_get`, the Python bindings and the 11.2 objects in
  this image cover the 2.34.1 producer and reader. The
  [probe link recipe](#flexpart-112-qualification-and-handoff-318) works with
  the environment's status file. A probe that uses the ecCodes module also
  needs `-I$ECCODES_DIR/include`. `oracle_routine_probe.py` takes
  an `--environment`; without it the active environment is used, and a build, view or family of the other environment is rejected.
  `oracle_release_probe.py` still selects #318 only. The
  [#357 matrix](research/grib2-compatibility-matrix-357.md) is executed. Both
  readers store bit-identical fields from every file that both can read, so
  the compiler and NetCDF differences have no effect on this matrix and #356
  is not needed for it.
- **#359.** Done, see [below](#flex_extract-712-producer-359). Derive the
  producer image `FROM` the digest above and add a
  `flex_extract` entry with its `dockerfile` to the environment's image lock.
  Genshi, OpenJPEG headers and EMOSLIB are not in this image. Their pins and
  the `calc_etadot` link line are in the
  [#355 handoff](research/oracle-environment-modernization.md#359-flex_extract).
  Do not install the packages listed under `forbidden_packages`.

#356 is deferred. It can later add `jammy-eccodes-2.34.1` with its own manifest
and image lock through the same selector.

### Execution on GitHub Actions (#414)

[`modern-oracle.yml`](../.github/workflows/modern-oracle.yml) pulls both locked
images with the workflow token (`contents: read`, `packages: read`). It builds the
pristine 11.2 pin, executes the original `ADV-ANA-001` and runs the #207 `darain`
route. It runs on pull requests that touch the modern environment and on manual
dispatch. It qualifies the environment itself; the per-PR gate
[`gate_oracle.py`](../scripts/gate_oracle.py) runs the default route.
[`modern_oracle_ci.py`](../scripts/modern_oracle_ci.py) compares without a
tolerance and fails on any difference:

| Part | Compared with |
| --- | --- |
| Toolchain identity of both images | `environment.json` of #358 and #359 |
| 87 objects and modules, executable, linked libraries, clean source | #358 `build.json` |
| Generated weather, options, 12 native output files | #358 `run_manifest.json`, #360 `probes.json` |
| Receipts of the run | the unchanged #358 `verify` |
| `darain` calls, prepared files, `calc_etadot` executable | #207 oracle, #359 `run.json` |

Not compared, but recorded in `comparison.json`:

- The two NetCDF files, which contain their creation time.
- The trace hash of `RRINT 1`, which never calls `darain`. flex_extract fills its
  temporary `rr_grib_dummy.grb` from the first input in directory order
  (`UioFiles.py`, unsorted `os.walk`), so the hash depends on the file system.
  The prepared `RRINT 1` files are compared and equal.

`darain_member_oracle.py` as a command accepts only the Jammy trace, because the
trace records library versions. As in #359, `flex_extract_probe.py precipitation`
calls its functions instead.

A dispatch with a negative control falsifies the Fortran digest in the runner's
checkout and must end red: `unknown-digest` fails in the pull, `foreign-image`
(the Jammy image) in the identity check.

```bash
gh workflow run modern-oracle.yml -R Grodahn/flexpart-gpu
gh workflow run modern-oracle.yml -R Grodahn/flexpart-gpu -f negative_control=unknown-digest
```

The recorded runs are linked in
[PR 417](https://github.com/Grodahn/flexpart-gpu/pull/417). This is original
execution evidence, not candidate parity.

### Impact on the 11.2 references (#360)

No admitted 11.2 reference changes under this environment and no fixture needs
regeneration before the cutover. The [report](environment-impact-360/README.md)
gives the evidence, the #413 admission and the M1 and MET-C recipes that run
without a Jammy image (#415).

### Qualification for the cutover (#361)

`resolute-eccodes-2.34.1` is qualified with restrictions as the reference
environment for #327. The [record](environment-qualification-361/README.md) lists
the admitted input classes and the open obligations. #327 made it the default
([cutover record](reference-cutover-327/README.md)).

### flex_extract 7.1.2 producer (#359)

The unchanged release `e0005c99ac81d12faa45a8ff799debbd592b0dc0` builds and
runs on this environment. The producer image
[`Dockerfile.flex-extract-resolute`](../docker/Dockerfile.flex-extract-resolute)
extends the #358 image with Genshi 0.7.10 and the EMOSLIB 4.5.9-12 archive.
EMOSLIB is extracted, not installed, so ecCodes 2.34.1 stays the only ecCodes.
The image is locked as `flex_extract` in the environment's image lock. The #70
gate of [section 4](#4-flex_extract-calc_etadot-oracle-70) uses it since #327.

| Route | Result on the modern environment |
| --- | --- |
| `calc_etadot`, installation example | Native `fort.15` byte-identical to the Jammy run |
| `calc_etadot`, #70 L137 columns (one real, two synthetic) | Inputs and `fort.15` byte-identical; within the #70 tolerances |
| `calc_etadot`, six archived #264 analyses | Inputs and `fort.15` byte-identical |
| `deacc_fluxes`, #202/#207 series, `RRINT 0` with `darain`, and `RRINT 1` | Prepared files byte-identical; genuine and direct `darain` calls identical |
| `deacc_fluxes`, #266 ERA5 rain | Prepared files identical |
| `prepare_flexpart.py`, `CLASS EA`, `FORMAT GRIB2`, `CWC 1`, `RRINT 1` and `0` | Completes; structure, units and real fields checked, see limits |

The machine-readable list for #360, with checks, limits and the blocked and not
executed routes, is
[`routes.json`](../fixtures/corpus/proofs/flex-extract-7.1.2-resolute-eccodes-2.34.1-v1/routes.json).

**Link failure of the #355 recipe.** `ld` 2.46 stops at the SFrame v2 section
of `libemosR64.a` (`unexpected SFrame format version 2`). A program that only
calls `fft99` reproduces it. The build therefore adds `-Wl,--discard-sframe`,
which drops stack-trace metadata from the executable. The archive and the
release stay unchanged. `routes.json` lists the alternatives.

**Limits of the EA route.** The release contains prepared EA5 files but no
retrieved ones. The probe rebuilds the retrieval files from them. Wind,
temperature, humidity, surface and orography fields are real and unchanged. Raw
eta-dot, the split of total cloud water into `clwc` and `ciwc`, the hourly
accumulations and `ln(ps)` are controlled values. The case covers 6x6 points
and levels 130-137.

The release converts to GRIB2 with `productDefinitionTemplateNumber=8` for every
message. ecCodes 2.34.1 then reports the 2 m temperature as `paramId` 228004
(`mean2t`) instead of 167, and analysis fields as averages. Values and units do
not change. #359 ran no FLEXPART reader on these files, and the
[#357 matrix](research/grib2-compatibility-matrix-357.md) covers files of class
`od` only. The #360 probe closed this gap for `RRINT 0`: the pristine 11.2 reader
maps 228004 to 167 and stores the same 21 observed fields as from the GRIB1 files
before conversion ([result and limits](environment-impact-360/README.md#answers-to-the-specific-questions)).

```bash
environment=resolute-eccodes-2.34.1
run="$FLEXPART_DATA_ROOT/Target/issue-359/run-2"
python scripts/flex_extract_environment.py run --environment $environment \
  --checkout ../flex_extract --output "$run"
python scripts/flex_extract_environment.py publish --environment $environment \
  --output "$run" --evidence target/flex-extract-evidence
python scripts/flex_extract_environment.py verify --environment $environment \
  --evidence fixtures/corpus/proofs/flex-extract-7.1.2-$environment-v1
```

`run` needs both locked images and the archived inputs in
`Target/issue-264` and the ERA5 rain of #266 in the data root. It works offline
and takes about three minutes. The complete published run is
`Target/issue-359/run-1` in the data root. `verify` needs neither Docker nor the
data root. This is producer evidence, not parity of the whole preprocessor.

Sections 1 to 3 cover the **historical 11.1** replay and its evidence.

## 1. Fetch the unmodified oracle sources

```bash
git clone https://gitlab.phaidra.org/flexpart/flexpart.git ../flexpart
cd ../flexpart
git checkout c70586c2b7f5258850705325881c61f557ea9bd8
```

Always read the exact commit from `reference/flexpart-11.1.json` (field
`pinned_commit`) instead of copying it from chat logs or docs.

## 2. Verify the checkout (fail-closed)

```bash
# Rust verifier (works on any host with git; no Fortran needed)
cargo run --bin reference-check -- verify --checkout ../flexpart --manifest reference/flexpart-11.1.json

# Show the manifest of the active reference
cargo run --bin reference-check -- show
```

Verification requires all of the following, otherwise it exits non-zero:

1. `../flexpart` is a git work tree,
2. `git rev-parse HEAD` equals the pinned commit,
3. `git status --porcelain` is empty (unmodified sources).

The comparison entry points (`scripts/compare-fortran.sh`, `scripts/run-etex.sh`)
run this check before any Fortran build.

## 3. Build the oracle (Linux/Docker)

The Fortran worker needs gfortran, ecCodes, and NetCDF-Fortran. Build the
in-fork oracle image and compile the pinned sources:

```bash
export FLEXPART_ORACLE_IMAGE_ID=flexpart-fortran:latest
docker compose -f docker/docker-compose.fortran.yml build flexpart-fortran
ORACLE_REFERENCE=historical scripts/compare-fortran.sh compose setup
```

The setup compiles with the v11.1 build system (`make -f makefile_gfortran
eta=no arch=x86-64`; the legacy `make serial` recipe does not exist in v11.1)
and removes
the generated `gitversion.txt` stamp afterwards so the checkout stays clean
for re-verification. Native Windows builds are not supported: use the
manifest/checkout verification above plus Docker for the actual oracle runs.

The Dockerfile pins the Ubuntu 22.04 image digest and the Ubuntu package
snapshot dated 2026-09-10. The compiler uses the Fortran makefile's
`arch=x86-64` profile instead of host-specific `-march=native`. Each Docker
comparison writes `run_manifest.json` with the resolved image ID, package
versions, compiler version and flags, source revisions, adapter, and SHA-256
hashes of executable, inputs and outputs. Runners that do not expose a random
seed record it as unavailable; such a run cannot support a multi-seed parity
claim.

### Seedable validation oracle (issue #50)

For stochastic ensemble evidence, a separately identified
`seedable-validation-oracle` is built by applying exactly the versioned
validation-only patch `reference/flexpart-11.1-seedable.patch` to a fresh clone
of the pristine checkout, then building under the same frozen #49 profile.
The patched executable is **never** the normative oracle; its identity is
recorded in `target/corpus/oracle_seedable/experiment.json` and distinguished
from the pristine executable by SHA-256. The environment variable
`FLEXPART_VALIDATION_SEED` (canonical decimal in [1, 1000000000]) selects the
initial RNG state; unset/empty preserves the pristine default bit-exactly.
Invalid seeds are rejected with actionable error — no silent fallback.

Reproduce the seedable evidence (requires pristine #49 baseline first):

```bash
scripts/run-corpus.sh oracle-repeatability WIND-UNI-002 5 --reference historical --version 11.1
scripts/run-corpus.sh oracle-seed-identities WIND-UNI-002 --reference historical --version 11.1
```

The evidence report at `target/corpus/oracle_seed_identity_report.json`
characterizes default-equivalence, 10 distinct identities, and same-seed
repeatability.

The Dockerfile pins the Ubuntu 22.04 image digest and the Ubuntu package
snapshot dated 2026-09-10. The compiler uses the Fortran makefile's
`arch=x86-64` profile instead of host-specific `-march=native`. Each Docker
comparison writes `run_manifest.json` with the resolved image ID, package
versions, compiler version and flags, source revisions, adapter, and SHA-256
hashes of executable, inputs and outputs. Runners that do not expose a random
seed record it as unavailable; such a run cannot support a multi-seed parity
claim.

### Frozen single-thread oracle execution and determinism contract (#49)

`reference/flexpart-11.1.json` versions the canonical execution profile under
`execution_profile` (id `flexpart-11.1-single-thread`, version 1): pinned
commit, clean-checkout requirement, build (`eta=no arch=x86-64`, gfortran,
`-O3`, `-fopenmp`, `-march=x86-64`), Docker boundary (pinned Ubuntu digest and
snapshot), the eight explicit OpenMP runtime settings with
`OMP_NUM_THREADS=1`, required input files, `external_seed_control:
unavailable`, and the two repeatability cases (`ADV-ANA-001` deterministic,
`WIND-UNI-002` stochastic, minimum five repetitions each).

Enforcement reuses the #6 oracle path. Compose sets the runtime settings
literally so inherited host OpenMP values cannot override them. Every oracle
invocation (single-result and repeatability) runs
`scripts/write_oracle_run_manifest.py check-runtime-profile` in the actual
container process environment immediately before FLEXPART. Missing or changed
settings and uncontracted `OMP_`/`GOMP_`/`KMP_` overrides are rejected
non-zero; the resolved settings and reference-manifest hash are recorded per
run. The repeatability runner builds the oracle executable once, verifies the
same SHA-256 before every repetition, generates shared meteorology once per
case, and preserves each repetition separately under
`target/corpus/oracle_repeatability/<CASE>/rep_XX/` (raw `header`/`dates`/
`grid_conc_*`, decoded `oracle_summary.json`, `runtime_profile.json`,
`fortran.log`, post-run `COMMAND`/`RELEASES`/`OUTGRID` copies). The pinned
checkout is verified clean before the experiment and after build and runs
(the v11.1 makefile's `FLEXPART.f90` stamp is restored on the host); a dirty
or wrong-revision checkout fails non-zero.

Single-experiment tie-in: each invocation mints one random experiment UUID
(deliberately neither the executable hash nor a timestamp) and writes it to
every case's `experiment.json` (alongside profile id/version, executable SHA,
image, compiler, requested repetitions) before any repetition; case
directories are recreated fresh. Every repetition records
`oracle_executable.sha256` and `consumed_inputs.json` (SHA-256 of the
prepared run-directory options including `COMMAND`, `RELEASES`, `OUTGRID`,
plus the shared meteorology) BEFORE the FLEXPART invocation; post-run fixture
copies are traceability only, never input evidence. The comparator evaluates
only the cases the invocation ran (a single `CASE` yields a valid,
clearly scoped single-case report; canonical evidence uses the default: both
cases), requires the requested repetition count to match the directories
found, requires multi-case reports to share one experiment ID (mixed
experiments are rejected even when the executable hash is identical), ties
every repetition to the experiment executable (including the binary on disk),
and verifies all repetitions of a case consumed identical inputs. Stale
directories, foreign executables, changed inputs, or a missing experiment
record fail non-zero.

`scripts/corpus/compare_oracle_repeatability.py` hashes every raw and decoded
artifact, checks the frozen profile, and writes
`target/corpus/oracle_repeatability_report.json` with executable, image,
compiler, input, runtime, and seed identity plus per-repetition
byte-identical-to-baseline results. Non-identical artifacts name the differing
files and decoded fields with max absolute/relative differences. The report
status is `ORACLE_REPEATABILITY_CHARACTERIZED_NO_PARITY_VERDICT`: execution
repeatability only, never candidate-vs-oracle physics parity.

Reproduce with a pinned checkout (override `FLEXPART_DIR` when this repository
is an isolated worktree; on Windows use a space-free path such as the 8.3
short path):

```bash
scripts/run-corpus.sh oracle-repeatability all 5 --reference historical --version 11.1
# Single-case debugging yields a valid single-case report:
scripts/run-corpus.sh oracle-repeatability ADV-ANA-001 5 --reference historical --version 11.1
```

Observed result (2026-09-18, Docker Desktop, `flexpart-fortran:latest`
resolved to `sha256:2d10cfc9a51c91056beda6a9d55840a334dccc7212222306540004b667a6259b`,
`GNU Fortran 11.4.0`, executable
`a58c365b0e68c2136de335dccac8ebccd94ba44de9d7f44f1983bb878872e3da`):
both `ADV-ANA-001` and `WIND-UNI-002` were bitwise repeatable across all five
repetitions (raw SHA-256 and decoded summary identical to baseline). This
holds for the pristine default RNG initialization under one thread; the
repetitions are not independent stochastic realizations.

Limitations: single-thread profile only; the `latest` image tag is mutable so
only the resolved image ID is attributable; the executable is rebuilt per
experiment and its SHA must be recorded; FLEXPART logs a `RECEPTORS cannot be
opened` warning and continues without receptor output (run still succeeds);
disabling turbulence does not imply zero RNG consumption during startup;
controlled independent oracle seeds belong to #50 (see
`reference/oracle-stochastic-identity.json` and `docs/oracle-stochastic-identity.md`);
the global artifact layout redesign belongs to #53.

Regression evidence: `python scripts/test_oracle_run_manifest.py` (canonical
settings accepted, every missing/changed setting rejected, uncontracted
overrides rejected, CLI rejects `OMP_NUM_THREADS=2`) and
`python scripts/corpus/test_compare_oracle_repeatability.py` (numeric diffs
quantified; contract violations, missing repetitions, stale repetitions tied
to a foreign executable, changed consumed inputs, missing experiment records,
and unscoped partial evaluations fail closed; single-case scoping yields a
valid single-case report).

## 4. flex_extract calc_etadot oracle (#70)

The preprocessing of the ECMWF eta-coordinate vertical velocity (deta/dt,
GRIB parameter 77) into the pressure vertical velocity consumed by FLEXPART
as omega is validated against **flex_extract v7.1.2** at the commit pinned in
`reference/flex-extract.json` (`calc_etadot`, regular-grid META=1,
METADIFF=0, MOMEGA=0, MDPDETA=1). This oracle is documented as
`flex-extract-7.1.2-calc-etadot` (revision 1) in the manifest's
`execution_profile`. It is separate from the FLEXPART oracle.

### Fetch and verify

```bash
git clone https://gitlab.phaidra.org/flexpart/flex_extract.git ../flex_extract
cd ../flex_extract
git checkout e0005c99ac81d12faa45a8ff799debbd592b0dc0  # read pinned_commit instead
cd ..
cargo run --bin reference-check -- verify --checkout ../flex_extract \
  --manifest reference/flex-extract.json
```

Verification is fail-closed like the FLEXPART tier: the checkout must be at
the pinned commit with an empty `git status --porcelain`.

### Build and run (Docker)

The `calc_etadot` build needs gfortran, ecCodes, EMOSLIB (`-lemosR64`, which
resolves the spectral routines `set90`/`set99`/`jsspol`/`fft99`) and OpenJPEG
(`-lopenjp2`, a static-link dependency of ecCodes). The driver uses the locked
`flex_extract` image of the active environment
([#359](#flex_extract-712-producer-359)) and its qualified make arguments:

```bash
python scripts/oracle_ci_images.py all
scripts/vertical/flex_extract_etadot_oracle.sh --flex-extract-checkout ../flex_extract
```

The driver copies `Source/Fortran` and the `Testing/Installation/Calc_etadot`
example inputs into scratch dirs under `target/ci-gate/flex-extract-oracle/`
so the checkout stays byte-for-byte pristine, compiles `calc_etadot` with the
manifested LIB line, runs the example (must print
`CONGRATULATIONS`), extracts canonical snapshot/motion/oracle JSONs, runs the
`eta-dot-column-report` candidate, and compares the full 6x6 field x levels
88-91 (36 points x 4 levels) against the oracle reference with f32-vs-f64
tolerances (worst attributable relative error 3e-5, absolute 1e-7 Pa/s).
Build and run logs, the extracted JSONs, `run-provenance.json` and the
comparison report land in `target/ci-gate/flex-extract-oracle/`.
`run-provenance.json` binds the concrete container image ID, compiler
version, oracle executable hash, consumed fort.* hashes and fort.15 output
hash to the comparison. The extracted oracle metadata identifies the pinned
upstream Calc_etadot fixture as a native-model-level source and derives its
valid time from the GRIB metadata rather than injecting a synthetic timestamp.

The driver additionally runs the same pinned `calc_etadot` executable on one
complete checked-in ETEX/ERA5 native-model-level column at
1994-10-23 15:00 UTC. The source column is the 48.0 N, 2.0 W grid point in
`fixtures/etex/native-mini`: param 77, T/U/V/Q and the native A/B coordinate
cover all 137 model levels, and surface pressure comes from the matching
checked-in ERA5 surface snapshot. Source files are verified against their
request manifests before the column is constructed.

The selected real column is replicated horizontally onto the pinned
`calc_etadot` installation example's 6x6 work grid. This replication does
**not** represent 36 independent ERA5 columns; it lets the pristine regular-grid
oracle exercise one independently sourced real vertical profile without
changing the oracle implementation. Because `calc_etadot` reads `fort.12`
as spherical harmonics, the selected column's real ln(ps) is encoded as a
spatially constant spectral field (only the T0/X(0,0) coefficient is non-zero)
and paired with the real 138-interface A/B coefficients. The comparator
requires the reconstructed oracle surface pressure to match the selected ERA5
surface pressure and verifies that every prepared eta-dot level is the selected
source-column value.

This exercises the recursive `ETAR(K)-ETAR(K-1)` path through all 137 native
levels instead of zero-filling upper levels. The real-data acceptance report is
`real-era5-137/comparison-report.json`; it compares 137 x 6 x 6 = 4932
oracle/candidate values, all derived from the same single complete real ERA5
column. `source-provenance.json` records the original 65x41 source-grid
location, the full selected profile, real surface pressure and the source-file
hashes; `run-provenance.json` binds the generated fort.* inputs and output to
the concrete oracle executable and container.

Observed result (2026-09-21, Docker Desktop, `flex-extract:latest` built
from `flexpart-fortran:latest` `sha256:cafb19c…` with gfortran 11.4.0):
`STOP SUCCESSFULLY FINISHED calc_etadot: CONGRATULATIONS`, fort.15 = 21987
bytes, and the candidate matched the oracle field with worst relative error
1.03e-5 and worst absolute error 2.5e-8 Pa/s. The `calc_etadot.f90` blob at
the pinned commit hashes to sha256
`160F267F8741F23D13FDBA2F7A88F110BB131AA84AD7894FA43605258E55B0D9`; the source is
also pinned by git blob `741eba91eab049df23a560219d0f2656a6cc9881`, with the
hash computed from canonical Git bytes so host line-ending conversion cannot
change the fingerprint and is cross-checked by the comparison harness
together with the ETAR transform source-snippet contract and the fort.4
config.

Only the `positive_eta_increasing` raw eta-dot sign convention is accepted by
the validated native contract. The opposite sign convention remains
fail-closed until separately demonstrated against an independent oracle.

### CI wiring

`validation-gate.yml` clones the pinned flex_extract checkout (sibling
`../flex_extract`) and the gate runs step 2c automatically. When the
checkout is absent, the tier is reported `NOT_WIRED`, never `PASS`, and the
rest of the gate is unaffected (see `docs/ci-gates.md`).

## 5. What the oracle is used for

- Synthetic uniform-wind comparison (`scripts/compare-fortran.sh validate`,
  `src/bin/fortran-validation.rs`, `scripts/compare_concentrations.py`).
- ETEX-1 paired runs (`scripts/run-etex.sh all`): prepare both model inputs
  from the same independently downloaded ERA5 arrays, execute the pinned
  Fortran oracle and the WGSL candidate, and compare complete three-hour
  concentration windows with DATEM observations. The report contains model
  diagnostics and input checksums; it does not assert scientific parity.
- Checked-in ETEX-1 mini smoke run (`scripts/run-etex.sh mini`): verify six
  native ERA5 snapshots in `fixtures/etex/native-mini/`, derive Fortran and
  GPU inputs, audit their actual prepared fields and scenario settings, run
  both models over 12 hours, and pair their outputs with independent station
  observations. The audit is available separately with
  `ETEX_PROFILE=mini scripts/run-etex.sh audit`; its report is recorded in
  the run manifest. See `fixtures/etex/mini/README.md` for the remaining
  scientific differences. Metrics are diagnostic.
- Future parity gates in issues RISK-03.3G-03 and later.

Oracle outputs are produced at validation time and compared, never vendored
as fixtures. ETEX measurement/meteorology/source-term provenance is recorded
in `fixtures/etex/PROVENANCE.md`.

The ETEX workflow requires Python packages `eccodes`, `numpy`, `xarray`,
`gcsfs`, and `zarr`, Docker Compose, and Cargo. Run `scripts/run-etex.sh status`
to inspect local inputs and outputs. `compare` fails when either model output
is absent or the model windows do not match. A complete ETEX run also needs
the externally downloaded ERA5 arrays; a build or synthetic smoke test alone
does not validate ETEX.

In CI, the pinned oracle is cloned from the upstream repository at the
`pinned_commit` in `reference/flexpart-11.1.json` and verified with
`reference-check -- verify` before any build (see `docs/ci-gates.md`).
The small per-PR gate builds the oracle Docker image and compiles FLEXPART;
the larger synthetic and ETEX runs stay local/manual.

The standard synthetic validation setup (`scripts/compare-fortran.sh`
`validate`) uses an output cadence whose last window covers the run end, and
the comparison reads that last file - never a mid-run time average against an
instantaneous end state (see the RISK-03.3G-03 addendum in
`docs/validation-report.md`).

## 6. Software-adapter note

Oracle comparisons must run on a hardware GPU or document the adapter. Runs
on a software fallback adapter (`FLEXPART_GPU_SOFTWARE=1`) are valid for
plumbing but their timings must never be reported as GPU performance values.
