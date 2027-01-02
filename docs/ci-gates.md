# CI gates and reproducible automation (RISK-03.3G-01, Issue #6 point 4)

Technical gates only. A green build or smoke test does not establish
scientific parity and does not close Issue #6.

The software workflow now runs independent `gpu-meteorology` and
`gpu-transport-physics` jobs, each with Lavapipe and H2D/WGSL/D2H preflight.
The required final check remains **`software-wgpu`**, runs even after upstream
failure/cancellation/skip, and verifies downloaded current-run scientific evidence,
positive test execution, step outcomes, adapter and content/source identities.
See [the CI contract](#7-ci-contract-and-software-wgsl-evidence).

## 1. What runs in CI today versus locally

### In CI on every pull request

| Job | Workflow | What it proves |
|-----|----------|----------------|
| `software-wgpu` | `.github/workflows/software-wgpu.yml` | Versioned H2D/WGSL/D2H preflight evidence plus real WGSL advection (`SW-WGPU-ADVECTION-001`, 4096 particles, +10 m/s, 3600 s, 36.0 ± 0.2 km) on Mesa Lavapipe. Fails on a missing software adapter, skipped execution, missing/invalid JSON evidence, or a missing result; uploads evidence and logs. |
| `technical-gate` | `.github/workflows/validation-gate.yml` | Small deterministic technical gate via `scripts/ci-gate.sh`: pinned clean FLEXPART 11.2 checkout, one original build in the locked modern image, byte-identical reproduction of the committed fixtures, `ADV-ANA-001` through the default route, `gpu-preflight --software`, the analytical `SW-WGPU-ADVECTION-001` case, and a 1000-particle synthetic candidate smoke on the software adapter, with input/output/provenance checks and machine-readable reports. Fails on any missing adapter, skipped GPU test, missing oracle artifact, or failed comparison; uploads `target/ci-gate/` as an artifact. |
| `offline-decoder` | `.github/workflows/era5-etex-decoder.yml` | Native GRIB decoders with ecCodes on Linux against independent decodes. |
| `windows-eccodes-decoder` | `.github/workflows/era5-etex-decoder.yml` | Native Windows x64 build of `m1-scale-run` with the vendored binding and the pinned ecCodes 2.34.1 package, binding tests, the genuine and synthetic #540 fixtures and the #579 dataset tests. Fails on another DLL, a missing fixture or a test that did not run; uploads `target/windows-eccodes/`. No GPU ([contract](windows-eccodes.md)). |

### Started only by changes of the turbulence kernels

`Normal numbers 739` ([workflow](../.github/workflows/normal-distribution-739.yml)) judges the normal numbers of both kernels on Lavapipe with the
[registered rule](../fixtures/turbulence/normal-limit-739-v1/registration.json), and compares the substeps with the original (#500). It must be green.
It is no required check of the branch protection. Until #739 it measured the former numbers without a limit and was red.

### Local only (reproducible, not per-PR)

| Command | Prerequisites | What it does |
|---------|---------------|--------------|
| `cargo run --bin reference-check -- verify --checkout ../flexpart` | Git, no Fortran needed | Fail-closed pin and cleanliness check of the oracle checkout. |
| `cargo run --bin gpu-preflight -- --software --json-output target/gpu-preflight.json` | Rust, Vulkan software rasterizer (Lavapipe on Linux, WARP on Windows) | Proves explicit H2D, WGSL arithmetic, D2H, result verification, and adapter provenance in the versioned `flexpart-gpu.gpu-preflight` schema. |
| `FLEXPART_GPU_SOFTWARE=1 cargo test --test integration software_advection` | Same as above | Analytical displacement check, no oracle needed. |
| `scripts/compare-fortran.sh compose validate` | Docker + Compose, Cargo, Python 3 + NumPy | Full synthetic comparison of the FLEXPART 11.2 original with the candidate (10 000 particles, 6 h, 32×32 grid): prepares the verified original build, generates synthetic GRIB, runs both models, compares averaged concentration windows, writes `target/validation/comparison_report.json` and `run_manifest.json`. |
| `scripts/run-etex.sh mini` | Docker + Compose, Cargo, Python 3 + NumPy, checked-in `fixtures/etex/native-mini/` | Paired ETEX-1 mini run from six native ERA5 snapshots (12 h, 48 GPU steps, four three-hour windows, 108 observation matches). No ERA5 download needed. Repeatable without manual file editing. |
| `ETEX_PROFILE=mini scripts/run-etex.sh audit` | Same as above, after `prepare`/`fortran` | Repeats the input-equivalence audit without rerunning the simulations. |
| `scripts/run-etex.sh all` | Above plus ARCO-ERA5 network access (`numpy`, `xarray`, `gcsfs`, `zarr`, `eccodes`) | Full ERA5 download and paired real-data run. Manual only. |

`scripts/compare-fortran.sh local` is intentionally unimplemented; Docker mode
is required for Fortran comparisons.

### Oracle toolchains on GitHub Actions

The technical job pulls the locked Linux/amd64 images of the active environment
([lock](../docker/oracle-ci-images.resolute-eccodes-2.34.1.json)). Each entry
binds a registry manifest digest and its config digest to the Dockerfile hash.
Missing images, mismatched identities and stale Dockerfile hashes fail the gate.

One build of the unmodified FLEXPART 11.2 serves the whole job. The toolchain step
must compile it (`--expect REBUILT`), and the gate must then reuse it
(`--expect REUSED`). It must equal the committed receipt in every object, module and
linked library, so each run is also an independent reproduction of that build. The
#119, #197 and #227 replays link against the same verified view.

The step `Audit the committed reference evidence` checks the inventory, the open
findings, the qualification, the M1 receipts, the transport-top fixtures, the
settling-stop contract and the placement decision against the pinned source.
`check_corpus_reference_11_2.py` and `check_corpus_stochastic_11_2.py` need the raw
native outputs of the shared data root and the [pinned historical v1 checkout](corpus-pbl-retirement.md).
[`run_offline_tests.py`](../scripts/run_offline_tests.py) runs every offline Python
suite; its table names the few suites that need device evidence or `numpy` and
ecCodes. The [#313 replay](w-slope-attribution-313/test_attribute.py) needs `numpy` and
therefore runs in `era5-etex-decoder.yml`.

## 2. Small deterministic CI gate

Entry point: `scripts/ci-gate.sh` (also executed by `validation-gate.yml`).

```
# Full gate (Linux/Docker, matches CI):
scripts/ci-gate.sh

# With explicit options:
scripts/ci-gate.sh --particles 1000 --oracle-checkout /path/to/flexpart-11.2

# Candidate-only iteration without Docker (reports INCOMPLETE and fails by design):
scripts/ci-gate.sh --skip-oracle-build
```

Fail-closed steps:

1. Resolve the active reference without a selection and verify that the checkout
   of its `pinned_commit` is clean (`reference-check -- verify`).
2. Compile FLEXPART 11.2 with `scripts/oracle_ci_images.py fortran` in the locked
   image, or reuse a verified build; record its receipt, log and executable hash.
3. Run `gpu-preflight --software --json-output ...`; require overall `passed`,
   adapter class `software_wgsl`, smoke status `passed`, and equal expected/actual
   values in the JSON record. Text markers remain diagnostic only.
4. Run `SW-WGPU-ADVECTION-001` with `--exact`; require `test result: ok`,
   `1 passed`, and the analytical marker (a filtered-out or skipped test fails).
5. Run `fortran-validation` with `PARTICLES=1000`, `SYNC_READBACK=1`,
   `RUST_LOG=info` on the software adapter; require a non-empty JSON output
   with the expected averaging window (`1800/900 s`, 3 samples,
   `endpoint_weight 0.5`, 24 steps), exactly one `wgpu adapter` record
   mentioning the software fallback, and active particles.
6. Write `run-manifest.json` via `scripts/write_oracle_run_manifest.py`
   (oracle revision, candidate revision, image ID, packages, compiler,
   executable/input/output hashes, adapter, seed note) and
   `ci-gate-report.json` (schema v1, see §5); require both to exist.

Fail-closed step 2b (fresh originals, [`gate_oracle.py`](../scripts/gate_oracle.py)):

- `originals` runs the direct-routine recipes of the 11.2 fixtures against that
  build: MET-A (#30, #71, #80), MET-B (#118, #120, #186), MET-C (#119, #202,
  #211), settling (#35), transport top (#180, #213), the vertical turbulence
  substep (#500), the air density gradient (#625, reduced columns) and its term in the
  Gaussian drift (#625). Every committed output
  must be reproduced byte for byte. The #80 report may differ only in toolchain
  provenance.
- `vertical` compares the candidate columns (synthetic and real ERA5/ETEX) with
  the fresh #30 routine and conformance outputs under the tolerances of
  `docs/vertical-transform.md`.
- `corpus` runs `scripts/run-corpus.sh oracle ADV-ANA-001` without any version or
  environment and requires the qualified native output.

Fail-closed step 2c (#70, calc_etadot preprocessing oracle):

- Runs when the pinned flex_extract 7.1.2 checkout exists at
  `../flex_extract` (or `--flex-extract-checkout <dir>`); otherwise the tier
  is reported `NOT_WIRED` and never `PASS`. Passing
  `--require-flex-extract-oracle` makes that state fail the overall gate; the
  GitHub validation workflow always enables this requirement. The driver
  (`scripts/vertical/flex_extract_etadot_oracle.sh`) verifies the checkout
  against `reference/flex-extract.json`, builds `calc_etadot` in a scratch
  dir in the locked `flex_extract` image of the active environment, runs the pinned
  `Testing/Installation/Calc_etadot` example (must print `CONGRATULATIONS`),
  extracts canonical snapshot/motion/oracle JSONs, runs the
  `eta-dot-column-report` candidate, and compares every grid point x level
  against the oracle field (f32-vs-f64 tolerances, worst attributable
  relative tolerance 3e-5 with a 1e-7 Pa/s absolute floor). The same pinned
  executable runs a checked-in ETEX/ERA5 case built from one complete native-model-level
  column at 48.0 N, 2.0 W. Its raw eta-dot, T/U/V/Q and hybrid A/B coordinate
  cover all 137 model levels. Its surface pressure comes from the separate
  ARCO-ERA5 derivative. The original ECMWF source join remains open under
  #253. The selected source column is replicated onto the
  pinned 6x6 installation-test work grid; those 36 copies are plumbing, not
  independent ERA5 columns. Because `calc_etadot` requires spectral ln(ps),
  the selected real surface pressure is encoded as a spatially constant
  spherical-harmonic field and the comparator verifies the reconstructed
  pressure against the source value. The proof therefore covers the complete
  real 137-level eta-dot recurrence without zero-filled levels. The real-data
  report must pass all 137 x 6 x 6 = 4932 replicated oracle/candidate
  comparisons and records the single selected source column explicitly. The
  admitted sign is `positive_eta_increasing`, as supplied by parameter 77.
  Two controlled L137 replays prescribe 72000 and 101325 Pa and use a
  sign-changing, nonuniform synthetic eta-dot profile. The synthetic spectral
  inputs store T0 in IEEE64 so both the oracle and the candidate receive the
  prescribed pressure. The candidate receives that pressure directly after
  verification against the `fort.12` coefficient. The gate also checks
  `fort.15` pressure packing to one binary32 ULP. Both IEEE32 logarithm
  packing and using the repacked `fort.15` pressure as candidate input
  exceeded the absolute floor at two near-zero interfaces at 101325 Pa.
  Each final replay compares
  all 4932 values and checks the canonical model-top boundary for exact zero.
  The tier records run provenance for all executions with the concrete image ID, compiler, executable hash,
  consumed fort.* hashes, source manifests and fort.15 output hash. The
  checkout must stay pristine after the run.

  Run the focused tier in a fresh output directory and regenerate the compact
  offline fixture with these commands.

  ```sh
  bash scripts/vertical/flex_extract_etadot_oracle.sh --flex-extract-checkout ../flex_extract --output-dir target/eta-dot-replay
  python scripts/vertical/freeze_calc_etadot_columns.py target/eta-dot-replay fixtures/vertical/calc-etadot-l137-v1.json
  cargo test --lib meteorology::vertical::eta_dot::tests
  ```

Fail-closed steps 2d (#71) and 2e (#80):

- Step 2b reproduced `contract-v2.json` and `w-production-oracle-v2.json`. These
  steps run the candidate contract tests on them (`interpolation_contract`,
  `w_production_oracle`).
- The `horizontal-geographic-interior` case calls the real `point_mod::coordtrafo`
  before the grid interpolation. This is an **oracle exercise path**, not a
  pristine production call chain: runtime particle sampling enters the
  interpolation layer in grid coordinates.
- The frozen #80 conclusion is `not_equivalent`. The checked-in canonical
  ERA5/ETEX fixture has no vertical-motion field, so the step records that
  limitation instead of adding provider decoding or #70 eta-dot preprocessing.

Fail-closed step 2f (#73, canonical vertical sampling):

- Run the model-level and interface-W unit/integration tests through the public
  `sample_vertical` entry point on #30 `VerticalRuntimeView` geometry.
- Require `vertical-model-level-regression.json` and
  `vertical-interface-w-production-oracle.json`. The interface report must cover
  all five frozen #80 boundary/interior queries, retain the `not_equivalent`
  direct-interface conclusion, identify the checked f64-oracle to f32-runtime
  rounding boundary, and match the pristine two-stage values under the unchanged
  `1e-6 m/s + 1e-5 relative` tolerance.
- The report retains #80's real-data limitation: the checked-in ERA5/ETEX fixture
  has no vertical-motion field, so no provider or real-W claim is added.

Any missing adapter, skipped GPU test, missing oracle artifact, or failed
comparison exits non-zero. Unwired corpus cases are listed as `NOT_WIRED`,
never as `PASS`; no placeholder reports success.

Approximate runtime (cold cache):

| Step | Linux CI (Lavapipe) | Windows local (WARP) |
|------|---------------------|----------------------|
| Oracle image build + Fortran compile | 4–8 min | Docker only; skipped locally with `--skip-oracle-build` |
| `gpu-preflight --software` | <30 s | <10 s |
| `SW-WGPU-ADVECTION-001` (debug test) | 1–3 min | ~35 s (debug), faster in release |
| `fortran-validation` 1000 particles (release) | 1–3 min plus one-time ~1 min compile | ~20 s plus compile |
| Total small gate | ~10–15 min | ~2 min candidate-only |

The gate defaults to `WGPU_BACKEND=vulkan`. For WARP on Windows set
`WGPU_BACKEND=dx12`; the gate does not fall back from Vulkan to WARP.

## 3. Larger corpus (local reproduction, manual CI)

The larger corpus stays local; the full ETEX mini run never executes on
every pull request.

```bash
# Synthetic oracle-versus-candidate (10k particles, 6 h):
scripts/compare-fortran.sh compose validate

# ETEX-1 mini (native ERA5, 12 h, no download, no manual editing):
scripts/run-etex.sh mini

# Repeat only the input audit:
ETEX_PROFILE=mini scripts/run-etex.sh audit

# Pipeline status at any time:
scripts/run-etex.sh status
```

`extended-validation.yml` (`workflow_dispatch` only) provides the same
profiles manually (`synthetic-validate`, `etex-mini-audit`, `etex-mini`)
with a 120-minute timeout and 30-day artifacts. Its profile
`etex-seed-qualification` repeats the original-only
[#444 campaign](corpus-stochastic-11.2.md#etex-release-admitted-with-version-2-444). Enable a schedule only
once runtime, data access, and artifact size are proven justifiable; the
checked-in mini fixtures are ~32 MB (four model-level GRIB files plus one
surface archive), while full ERA5 downloads are larger and network-bound.

## 4. Reports, logs, and run manifests as CI artifacts

Every gate run uploads machine-readable reports plus raw logs; all are
traceable to one concrete run via `GITHUB_RUN_ID`/`GITHUB_SHA` (or
`local` plus the candidate revision).

`target/ci-gate/` contains:

- `ci-gate-report.json` (schema v1: gate status, oracle/candidate revisions,
  build environment, adapter, allow-listed cases, `NOT_WIRED` corpus entries,
  input/output hashes, fixed Philox key/counter with a multi-seed disclaimer,
  `scientific_verdict: NOT_EVALUATED`).
- `run-manifest.json` (`PROVENANCE_ONLY_NO_PARITY_VERDICT`: image ID,
  packages, compiler, executable/input/output hashes, adapter line).
- `build-env.txt` (`rustc`, `cargo`, `docker`, Python, OS, revisions).
- `oracle-verify.log`, `oracle-build.log`, `oracle-executable.sha256`.
- `flex-extract-etadot.log`, `flex-extract-oracle/` when step 2c ran
  (`verify.log`, `oracle-build-run.log`, `run-provenance.json`,
  `oracle-json/{snapshot,motion,oracle}.json`, `candidate.json`,
  `comparison-report.json`).
- `originals/`: raw outputs, build logs and receipts of the direct-routine
  originals of step 2b.
- `gpu-preflight.json`, `gpu-preflight.log`, `sw-wgpu-advection.log`.
- `candidate-run.log`, `candidate-output.json`,
  `candidate-output-check.log`, `candidate-executable.sha256` (when built).
- `ci-gate.log` (full console transcript).

`software-wgpu.yml` uploads isolated `software-wgpu-meteorology-<run_id>-<attempt>`
and `software-wgpu-transport-physics-<run_id>-<attempt>` bundles plus the aggregate
report. Every original report/log path is retained inside its owning bundle.
`validation-gate.yml` uploads the whole
`target/ci-gate/` directory as `ci-technical-gate-<run_id>`.

## 5. Report schema (stable contract for parallel tracks)

`scripts/ci-gate-report.py` writes schema `1.0`:

```json
{
  "schema_version": "1.0",
  "gate_id": "ci-technical-gate",
  "status": "TECHNICAL_PASS",
  "scientific_verdict": "NOT_EVALUATED",
  "oracle": {"pinned_commit": "…", "actual_commit": "…"},
  "etadot_oracle": {
    "manifest": "reference/flex-extract.json",
    "pinned_commit": "…",
    "actual_commit": "…",
    "worktree_clean": true,
    "status": "PASS|FAIL|NOT_WIRED"
  },
  "candidate": {"revision": "…"},
  "adapter": {"name": "llvmpipe", "is_software": true},
  "cases": [{"case_id": "SW-WGPU-ADVECTION-001", "status": "PASS"}],
  "pending_corpus_cases": [{"case_id": "…", "status": "NOT_WIRED"}],
  "input_sha256": {},
  "output_sha256": {},
  "seeds": {"note": "fixed smoke key only; ≥10 seeds required for science"}
}
```

Coordination with the parallel tracks (early contract, no implementation
taken over here):

- The test-corpus track owns `scripts/run-corpus.sh` (`candidate [CASE]
  [--seeds N]`, `oracle [CASE]`, `compare`, `manifest`, `audit`, `all`),
  `src/bin/corpus-run.rs` (`--case`, `--all`, `--seeds`, `--out-dir`),
  `cargo test --test integration corpus_*` (deterministic single-seed CI
  subset, <5 s), and `fixtures/corpus/` (`corpus.json`, `cases/*.json`,
  `fortran/<CASE>/`, `thresholds.json` with `oracle_parity_gates: null`).
  Cases include `ADV-ANA-001`, `WIND-UNI-002`, `WIND-SHEAR-003`,
  `PBL-STABLE-004-R2`, `PBL-NEUTRAL-005-R2`, `PBL-UNSTABLE-006-R2`, `DRY-007`, `WET-008`, `REPEAT-009` (plus blocked
  `RESTART-010`, `DECAY-011`, `CONV-012` and `ETEX-MINI-013` via
  `scripts/run-etex.sh mini`; its original is `ETEX-MINI-013-FP112`). Raw outputs live under
  `target/corpus/candidate/<CASE>/seed_*.json` and
  `target/corpus/oracle/<CASE>/`; the comparison writes
  `target/corpus/comparison_report.json` (mass, COM, covariance/eigenvalues,
  vertical quantiles, overlap, correlation, process budgets, oracle
  diagnostic only) and `target/corpus/run_manifest.json` (hashes, revisions,
  compiler, adapter, seeds). See `docs/corpus-matrix.md` (parallel track).
  This gate only records `corpus_runner: PRESENT_NOT_WIRED_IN_THIS_GATE` or
  `NOT_FOUND_EXPECTED_FROM_PARALLEL_TRACK` and never runs unlisted cases.
- The scientific-metrics track owns `scripts/evaluate/evaluate_case.py`
  (`--case synthetic-uniform-wind|etex-mini|aggregate-seeds` with
  `--fortran-output`, `--gpu-output`, `--output`, `--summary`, plus
  `--candidate-log`, `--seed`, provenance flags) and
  `scripts/evaluate/metrics.py` as the single metric definition site
  (Pearson `None` on zero variance, normalized RMSE, Chang–Hanna FB/NMSE,
  FAC2, equirectangular moments, sign-run sparse decoding). Reports use
  schema `1.0.0` with `overall_status` (`INTEGRITY_ERROR`, `DIAGNOSTIC`,
  `PASS`, `FAIL`), `thresholds` (versioned verdicts), and `missing_metrics`.
  See `docs/evaluation.md` (parallel track). This gate records diagnostics
  only and applies no scientific thresholds.
- Further small cases (for example `ADV-ANA-001` or `PBL-NEUTRAL-005-R2`) are
  bound into `CI_CASE_ALLOWLIST` in `scripts/ci-gate.sh` only once their
  runner and metric format are stable. Corpus tests that skip on a missing
  adapter must be wrapped with an explicit no-skip check (fail on
  `no WGSL adapter — skipping`); no placeholder may report `PASS`.

## 6. Technical gates versus scientific parity

To compare a complete recompilation with the retained build, add `--clean` to
`scripts/ci-gate.sh`. Cargo archives contain only compilation dependencies and
checksum metadata; tests, scientific outputs and provenance are always produced
again ([build cache](reference-environment.md#build-cache)).

- `TECHNICAL_PASS` means plumbing works: the oracle is pinned and builds,
  the software adapter executes real WGSL, the analytical displacement is
  within 36.0 ± 0.2 km, and the small candidate smoke produces checked
  outputs with recorded provenance.
- It does not mean the candidate matches FLEXPART 11.2 scientifically.
  `compare_concentrations.py` and `compare_oracle_observations.py` already
  report `NOT_EVALUATED` / `METRICS_COMPUTED_NO_PARITY_VERDICT`; this gate
  preserves that separation.
- Versioned scientific thresholds are applied only when inputs and metrics
  are demonstrably suitable. The existing
  `fixtures/etex/mini/input-equivalence-thresholds.json` is explicitly
  limited to technical decoding tolerances, not parity. No new scientific
  thresholds are introduced here.

## 7. CI contract and software WGSL evidence

[`ci-contract.json`](ci-contract.json) is the one reviewed contract of all
workflows. It has two parts:

- Hashes of every trigger block, job header and step, and of `scripts/ci-gate.sh`.
  An unreviewed CI edit fails. After an intended edit, run
  `python scripts/ci_contract.py --write` and review the changed hashes.
- Obligations, which no tool rewrites: test commands per workflow, driver and
  library tests, active check commands and retained artifacts per domain.
  [`check_ci_test_coverage.py`](../scripts/check_ci_test_coverage.py) checks them
  against the workflows before the hashes are compared.

Every forward driver test runs in all four configurations; only the source-order
test, which reads no device, runs once per compaction-0 command. A driver test that
is added later is required automatically.

| Compaction | Validation | Selection | Log in `target/ci-gate/` |
| --- | --- | --- | --- |
| 0 | 0 (fused Hanna and Langevin) | forward and backward | `timeloop-production.log` |
| 0 | 1 (separated) | forward | `timeloop-validation.log` |
| 1 | 0 | forward without source order | `hanna-forward-1-0.log` |
| 1 | 1 | forward without source order | `hanna-forward-1-1.log` |

`software-wgpu.yml` runs the independent jobs `gpu-meteorology` and
`gpu-transport-physics` on Lavapipe.
[`software_wgpu_evidence.py`](../scripts/software_wgpu_evidence.py) seals each job
into `manifest.json`. The manifest binds the candidate and checked-out source, run and
attempt, the contract hash, the outcome of every step with an `id`, executed-test
counts, adapter, and the hash of each retained file. The required check `software-wgpu`
runs with `if: always()`. It downloads the bundles of its own run, verifies the
hashes, repeats the inline scientific assertions and report validators against the
current checkout, and rejects failed, cancelled, skipped or stale jobs.

If a seal fails, its message names the missing stage, report or condition. If the
aggregate fails, inspect `software-wgpu-aggregate.json` and the domain manifests
before you rerun tests. This is functional software-WGSL evidence, not a hardware
performance or parity claim.

The module `gpu::meteorology::advection_production_tests` takes most of the test time. Each of
its three configurations runs once: the normal one in `gpu-meteorology`, `VALIDATION=1` and
`COMPACTION=1` in `gpu-transport-physics`. The library suite of `validation-gate.yml` skips the
module. The contract check fails if a skipped module does not run completely, in the normal
configuration, in `software-wgpu.yml`.

`gpu-transport-physics` runs each of its two configurations in three test programs at the same
time: `transport_top_tests`, `deterministic_forward_tests` with `pbl_surface_tests`, and the rest
of the module. Each program keeps one test thread, because the loader race of
[#307](linux-llvmpipe-crash-307.md) is between devices of one process. The contract check
fails if the rest does not skip exactly the named parts. After the run,
`check_ci_test_coverage.py --listing ... --test-parts ...` fails if a listed test did not run
exactly once. A new push cancels the outdated run of its pull request; runs on
`main` always finish.

## 8. Regular and exhaustive test scope

`test_production_forward_backward_resident_petterssen_atomicity` can run the complete product
of direction, wind, 1/3/130 active particles and no or one of three failures: 48 scenarios.
The regular scope runs 18 of them. It keeps

- each success per direction and particle count,
- each failure per direction with 130 particles, so across workgroups and with valid peers,
- each pair of values of any two dimensions.

With `VALIDATION=1` or `COMPACTION=1` the regular scope runs the nine forward scenarios. The
backward driver reads neither setting, and an offline test keeps that true.

`test_cohort_run_equals_the_ordinary_driver_in_every_partition` compares four releases in five
partitions. The regular scope runs the timed box, which releases in several steps and loses
particles, in all five and the other releases in one or two different ones: 9 of 20.

All assertions are the same in both scopes.
[`check_resident_advection_evidence.py`](../scripts/check_resident_advection_evidence.py) holds
the expected scenarios itself. The caller states scope and configuration, and any other
report fails, also a complete one of the other scope.

```bash
# Regular scope (CI and local default)
cargo test --lib gpu::meteorology::advection_production_tests -- --nocapture --test-threads=1
python3 scripts/check_resident_advection_evidence.py

# Exhaustive scope
FLEXPART_GPU_EXHAUSTIVE_TESTS=1 cargo test --lib gpu::meteorology::advection_production_tests -- --nocapture --test-threads=1
python3 scripts/check_resident_advection_evidence.py --exhaustive
```

For the other two configurations set `FLEXPART_GPU_VALIDATION=1` or `FLEXPART_GPU_COMPACTION=1`
and pass `--validation 1` or `--compaction 1` to the check.
