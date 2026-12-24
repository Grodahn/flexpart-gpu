# FLEXPART reference environment

The project has one reference: **FLEXPART 11.2** in the toolchain environment
**`resolute-eccodes-2.34.1`**, with **flex_extract 7.1.2** as the only
preprocessor. No other release or toolchain can be selected. The upstream
repository is read-only for this project: it is never modified, and no issues
or pull requests are filed there from this work.

Evidence for the former FLEXPART 11.1 reference and the former Ubuntu 22.04
toolchain is available only in Git, last at revision
[`9634d1b0`](https://github.com/Grodahn/flexpart-gpu/tree/9634d1b08de0d4544953db4d21bc9520ac7339a1).

## Reference selection

| File | Content |
| --- | --- |
| [selection](../reference/flexpart-selection.json) | the one active version and environment |
| [release pin](../reference/flexpart-11.2.json) | commit, license, build arguments, OpenMP profile, qualified case |
| [environment manifest](../reference/environments/resolute-eccodes-2.34.1.json) | toolchain, definitions, execution profile |
| [image lock](../docker/oracle-ci-images.resolute-eccodes-2.34.1.json) | digests of both GHCR images |
| [flex_extract pin](../reference/flex-extract.json) | commit and `calc_etadot` profile |

```bash
python scripts/oracle_reference.py
python scripts/oracle_reference.py --check-run-manifest path/to/run_manifest.json
cargo run --bin reference-check -- show
```

[`oracle_reference.py`](../scripts/oracle_reference.py) provides
`resolve_reference()` for entry points, `require_identity()` and
`require_run_reference()`. The last one checks the oracle identity of a #53
manifest in addition to the #53 integrity checks. The former selection
arguments no longer exist, and their environment variables are rejected when set.
`release_pin()` verifies retained 11.2 receipts that predate the environment;
nothing builds or executes that profile.

[`reference_inventory.py`](../scripts/reference_inventory.py) checks three files:

- the [inventory](reference-inventory.json) assigns each reference file to one
  family and locks its bytes;
- the [open findings](open-findings.json) list every known `FAIL` and `BLOCKED`
  result with its open owner issue;
- the [qualification](reference-qualification.json) records the decision on the
  environment, its restrictions and the admitted GRIB input classes. The check
  requires its nine receipts at their canonical paths and derives the identities
  and the accepted and rejected classes from them.

After an intended change of a reference file, run it with `--write` and review
the changed family hash.

## Build and execution

```bash
export FLEXPART_DATA_ROOT=/absolute/path/to/shared/flexpart-data
python scripts/oracle_release_build.py fetch-release
status=target/oracle-11.2/build-status.json
python scripts/oracle_ci_images.py fortran --status-output "$status"
bash scripts/run-corpus.sh oracle ADV-ANA-001
```

`fetch-release` clones the release tag and verifies tag, commit, license bytes
and a clean checkout. With an existing checkout, pass `--oracle-checkout PATH`
(`--checkout PATH` to `oracle_ci_images.py`) or set `FLEXPART_DIR` for the runner. `oracle_ci_images.py` pulls the locked image by digest (the
private GHCR package needs `read:packages`), checks its identity and compiles the
original from a read-only mount. Without `FLEXPART_DATA_ROOT`, everything stays
below this checkout's `target/`.

| Shared data | Location in the data root |
| --- | --- |
| Release source | `Target/oracle-cache/sources/flexpart-11.2` |
| Objects, modules, executable | `Target/oracle-cache/flexpart-11.2/<cache key>/artifacts` |
| Generated weather | `Target/oracle-cache/meteo-resolute-eccodes-2.34.1` |
| Complete runs | `Target/corpus/oracle-releases/11.2-resolute-eccodes-2.34.1/` |

A run writes a #53 `run_manifest.json` with an `execution_receipt`. Its
attribution is `PARTIAL`, because it contains only the original. The receipts of
the qualified build and run are in
[`flexpart-11.2-resolute-eccodes-2.34.1-v1`](../fixtures/corpus/proofs/flexpart-11.2-resolute-eccodes-2.34.1-v1/run_manifest.json):

```bash
python scripts/oracle_environment.py qualify
python scripts/oracle_environment.py verify \
  --evidence fixtures/corpus/proofs/flexpart-11.2-resolute-eccodes-2.34.1-v1
```

The build uses `eta=no`, `ncf=yes`, `arch=x86-64`, `serial=no` and `O_LEV=3`. The
container enforces the eight OpenMP settings of the manifest, including one
thread. A missing, changed or additional OpenMP setting is rejected before the
original starts. Repeated originals of the qualified cases are logically equal;
they are not independent stochastic realizations. The
[seed instrument](oracle-stochastic-identity-11.2.md) (#323) is a separately
identified executable and never the normative original.

### Build cache

The cache key covers the source revision, build arguments, toolchain image and
the build script. Each use revalidates every object, module and the executable
against the build receipt. Publication is atomic and locked per key.

`--expect REBUILT` and `--expect REUSED` turn the state of the build into an
assertion. `--clean` recompiles and compares every byte with the retained build.
The [validation gate](ci-gates.md) uses both states in each run: a new runner must
compile, the gate must then reuse that build, and `gate_oracle.py environment`
compares all 87 objects and modules, the executable and the linked libraries with
the committed receipt. This replaces the manual cold/warm audit of #176, which
read an image by a local tag that a runner does not have.

### Routine probes

[`oracle_routine_probe.py`](../scripts/oracle_routine_probe.py) links drivers to
the verified objects. `view` clones the pin and copies the objects into it, `run`
executes a launcher in the locked image under the 11.2 profile, and `verify`
checks a committed probe family offline.

```bash
python scripts/oracle_routine_probe.py view --build-status "$status" --output target/oracle-11.2/<new-run>/view
python scripts/oracle_routine_probe.py verify fixtures/interpolation/contract-v2
python scripts/check_original_fixtures.py
python scripts/gate_oracle.py originals
```

[`check_original_fixtures.py`](../scripts/check_original_fixtures.py) derives the
goldens and reports again from the committed raw outputs.
[`gate_oracle.py originals`](../scripts/gate_oracle.py) runs the direct-routine
originals and requires the committed bytes.

### Fail-closed boundaries

- A receipt of another environment is rejected, also after its manifest hash or
  profile id is relabelled.
- A second or changed ecCodes library, a foreign definitions path, a changed
  object, a wrong image label and a changed recipe are rejected.
- Successful execution of a case is not scientific acceptance and not candidate
  parity.

## Source citations

Line numbers are source pointers only: every fixture and comparison uses the 11.2 pin. Which
release they refer to, if the text does not name one, depends on the file:

- Source files that are not bound by the M1 registration refer to v11.2.
- [Bound source files](agent/reference-semantics-inventory.md#source-bindings), documents and
  fixtures refer to v11.1 (`c70586c2`), the revision the routines were ported from. The bound
  files move to v11.2 with their next approved binding (#499).

A few legacy files still name FLEXPART 10.x files, which neither release contains (#117, #132). The re-trace of the cited physics and
meteorology blocks to 11.2 is recorded at revision `9634d1b0`
([physics](https://github.com/Grodahn/flexpart-gpu/blob/9634d1b08de0d4544953db4d21bc9520ac7339a1/docs/research/flexpart-11.2-physics-322.md),
[meteorology](https://github.com/Grodahn/flexpart-gpu/blob/9634d1b08de0d4544953db4d21bc9520ac7339a1/docs/research/flexpart-11.2-meteorology-321.md)).

## flex_extract 7.1.2 producer

The unchanged release `e0005c99ac81d12faa45a8ff799debbd592b0dc0` builds and
runs in this environment (#359). The producer image
[`Dockerfile.flex-extract-resolute`](../docker/Dockerfile.flex-extract-resolute)
extends the Fortran image with Genshi 0.7.10 and the EMOSLIB 4.5.9-12 archive.
EMOSLIB is extracted, not installed, so ecCodes 2.34.1 stays the only ecCodes.

| Route | Result in the reference environment |
| --- | --- |
| `calc_etadot`, installation example | Native `fort.15` byte-identical to the former toolchain |
| `calc_etadot`, #70 L137 columns (one real, two synthetic) | Inputs and `fort.15` byte-identical; within the #70 tolerances |
| `calc_etadot`, six archived #264 analyses | Inputs and `fort.15` byte-identical |
| `deacc_fluxes`, #202/#207 series, `RRINT 0` with `darain`, and `RRINT 1` | Prepared files byte-identical; genuine and direct `darain` calls identical |
| `deacc_fluxes`, #266 ERA5 rain | Prepared files identical |
| `prepare_flexpart.py`, `CLASS EA`, `FORMAT GRIB2`, `CWC 1`, `RRINT 1` and `0` | Completes; structure, units and real fields checked, see limits |

The list with checks, limits and the blocked and not executed routes is
[`routes.json`](../fixtures/corpus/proofs/flex-extract-7.1.2-resolute-eccodes-2.34.1-v1/routes.json).

**Link option.** `ld` 2.46 stops at the SFrame v2 section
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
before conversion ([probes](../fixtures/corpus/proofs/environment-probes-360-v1.json), `ea_reader`).

[`flex_extract_environment.py`](../scripts/flex_extract_environment.py) checks the
retained receipts offline. The gate executes the precipitation stage and
`calc_etadot` on every run. This is producer evidence, not parity of the whole
preprocessor.

## flex_extract calc_etadot oracle (#70)

The preprocessing of the ECMWF eta-coordinate vertical velocity (deta/dt,
GRIB parameter 77) into the pressure vertical velocity consumed by FLEXPART
as omega is validated against **flex_extract v7.1.2** at the commit pinned in
`reference/flex-extract.json` (`calc_etadot`, regular-grid META=1,
METADIFF=0, MOMEGA=0, MDPDETA=1). The manifest
documents it as `flex-extract-7.1.2-calc-etadot`. It is separate from the
FLEXPART oracle.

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
([producer](#flex_extract-712-producer)) and its qualified make arguments:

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

Only the `positive_eta_increasing` raw eta-dot sign convention is accepted by
the validated native contract. The opposite sign convention remains
fail-closed until separately demonstrated against an independent oracle.

## Use of the original

- Synthetic uniform-wind comparison (`scripts/compare-fortran.sh validate`,
  `src/bin/fortran-validation.rs`, `scripts/compare_concentrations.py`). It reads
  the last output file, whose window covers the run end.
- ETEX-1 runs (`scripts/run-etex.sh all`, or `mini` with the checked-in inputs):
  both models get inputs from the same ERA5 arrays, and complete three-hour windows
  are compared with DATEM observations. The admitted original is
  [ETEX-MINI-013-FP112](corpus-reference-11.2.md#etex-mini-013-fp112-363) (#363). The
  candidate inputs need #32, so the pair is incomplete and its metrics are diagnostic. See
  [the mini fixture](../fixtures/etex/mini/README.md).

The ETEX workflow needs the Python packages `eccodes`, `numpy`, `xarray`, `gcsfs`
and `zarr`, Docker Compose and Cargo. `compare` fails when a model output is absent
or the windows do not match.

## Software-adapter note

Oracle comparisons must run on a hardware GPU or document the adapter. Runs
on a software fallback adapter (`FLEXPART_GPU_SOFTWARE=1`) are valid for
plumbing but their timings must never be reported as GPU performance values.
