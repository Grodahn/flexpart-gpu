#!/usr/bin/env bash
set -euo pipefail

# ---------------------------------------------------------------------------
# Small deterministic technical CI gate (RISK-03.3G-01, Issue #6 point 4).
#
# Technical gate only. A TECHNICAL_PASS does not establish scientific parity
# and does not close Issue #6. Scientific thresholds are versioned separately
# and are only applied when inputs and metrics are demonstrably suitable
# (owned by the scientific-metrics track, not by this gate).
#
# What this gate does (fail-closed):
#   1. Verify the pinned, clean checkout of the active reference
#      (scripts/oracle_reference.py; FLEXPART 11.2 in resolute-eccodes-2.34.1).
#   2. Build the unmodified original once in the locked image, reproduce the
#      committed fixtures with its routines and run ADV-ANA-001 by default.
#   3. Prove a real software-WGPU adapter via gpu-preflight (no skip allowed).
#   4. Run the analytical SW-WGPU-ADVECTION-001 case on the software adapter.
#   5. Run the small synthetic candidate smoke (fortran-validation, 1000
#      particles by default) on the software adapter.
#   6. Check inputs, outputs and provenance; write a machine-readable
#      ci-gate-report.json plus run_manifest.json and uploadable logs.
#
# Any missing adapter, skipped GPU test, missing oracle artifact, or failed
# comparison fails the job (non-zero exit). Unwired corpus cases are reported
# as NOT_WIRED, never as PASS.
#
# Local reproduction (Linux/Docker, full gate):
#   scripts/ci-gate.sh
#
# Local candidate-only smoke without Docker (oracle build skipped, gate then
# reports INCOMPLETE and exits non-zero by design):
#   scripts/ci-gate.sh --skip-oracle-build
#
# Larger corpus (local only, not part of this per-PR gate):
#   scripts/compare-fortran.sh compose validate
#   scripts/run-etex.sh mini
# See docs/ci-gates.md for prerequisites, runtime and artifact sizes.
#
# Coordination note: the extended test corpus (scripts/run-corpus.sh,
# docs/corpus-matrix.md) and the scientific metric format
# (scripts/evaluate/evaluate_case.py, docs/evaluation.md) are owned by two
# parallel tracks. This script only defines the stable extension point
# (allow-list + NOT_WIRED reporting) and does not implement their cases or
# thresholds.
# ---------------------------------------------------------------------------

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

OUTPUT_DIR="${PROJECT_ROOT}/target/ci-gate"
PARTICLES="1000"
# Fetched by scripts/oracle_release_build.py fetch-release.
ORACLE_CHECKOUT="${PROJECT_ROOT}/target/oracle-cache/sources/flexpart-11.2"
FLEXEXTRACT_CHECKOUT="${PROJECT_ROOT}/../flex_extract"
SKIP_ORACLE_BUILD="0"
CLEAN_ORACLE="0"
REQUIRE_FLEXEXTRACT_ORACLE="0"
CI_CASE_ALLOWLIST="SW-WGPU-ADVECTION-001 SYNTHETIC-UNIFORM-WIND-SMOKE"

HOST_PYTHON="python3"
if [ "${OS:-}" = "Windows_NT" ]; then
  HOST_PYTHON="python"
fi
CANDIDATE_BINARY="${PROJECT_ROOT}/target/release/fortran-validation"
if [ "${OS:-}" = "Windows_NT" ]; then
  CANDIDATE_BINARY="${CANDIDATE_BINARY}.exe"
fi

RED='\033[0;31m'; GREEN='\033[0;32m'; YELLOW='\033[1;33m'; NC='\033[0m'
log_info()  { echo -e "${GREEN}[CI-GATE]${NC}  $*"; }
log_warn()  { echo -e "${YELLOW}[CI-GATE]${NC}  $*"; }
log_error() { echo -e "${RED}[CI-GATE]${NC} $*"; }

usage() {
  cat <<'EOF'
Usage:
  scripts/ci-gate.sh [--output-dir <dir>] [--particles <n>]
                     [--oracle-checkout <dir>] [--flex-extract-checkout <dir>]
                     [--require-flex-extract-oracle] [--skip-oracle-build] [--clean]

Options:
  --output-dir <dir>       Output directory (default: target/ci-gate).
  --particles <n>          Candidate smoke particle count (default: 1000).
  --oracle-checkout <dir>  Pinned checkout of the active reference (default:
                           target/oracle-cache/sources/flexpart-11.2).
  --flex-extract-checkout <dir>
                           Pinned flex_extract checkout for the calc_etadot
                           oracle tier (default: ../flex_extract; Step 2c runs
                           only when the checkout exists).
  --require-flex-extract-oracle
                           Fail the gate when the flex_extract checkout is absent instead of reporting NOT_WIRED.
  --clean                 Recompile the original and compare it with the retained build.
  --skip-oracle-build      Skip Docker oracle build (local iteration only;
                           the gate then reports INCOMPLETE and fails).
  -h, --help               Show this help.
EOF
}

while [ $# -gt 0 ]; do
  case "$1" in
    --output-dir) OUTPUT_DIR="$2"; shift 2 ;;
    --particles) PARTICLES="$2"; shift 2 ;;
    --oracle-checkout) ORACLE_CHECKOUT="$2"; shift 2 ;;
    --flex-extract-checkout) FLEXEXTRACT_CHECKOUT="$2"; shift 2 ;;
    --require-flex-extract-oracle) REQUIRE_FLEXEXTRACT_ORACLE="1"; shift ;;
    --skip-oracle-build) SKIP_ORACLE_BUILD="1"; shift ;;
    --clean) CLEAN_ORACLE="1"; shift ;;
    -h|--help) usage; exit 0 ;;
    *) log_error "Unknown argument: $1"; usage; exit 2 ;;
  esac
done

mkdir -p "${OUTPUT_DIR}"
# A build-cache hit may retain compilation artifacts, never a prior run's
# result. Remove the gate-owned verdicts before even checking prerequisites.
rm -f "${OUTPUT_DIR}/ci-gate-report.json" "${OUTPUT_DIR}/run-manifest.json" \
  "${OUTPUT_DIR}/gpu-preflight.json" "${OUTPUT_DIR}/candidate-output.json" \
  "${OUTPUT_DIR}/oracle-build-status.json" "${OUTPUT_DIR}/oracle-build.json"
FLEXEXTRACT_STATUS_FILE="${OUTPUT_DIR}/flex-extract-oracle-status.txt"
rm -rf "${OUTPUT_DIR}/flex-extract-oracle"
rm -f "${OUTPUT_DIR}/flex-extract-etadot.log" "${FLEXEXTRACT_STATUS_FILE}"
printf '%s\n' "NOT_RUN" > "${FLEXEXTRACT_STATUS_FILE}"
GATE_LOG="${OUTPUT_DIR}/ci-gate.log"
exec > >(tee "${GATE_LOG}") 2>&1

log_info "Technical CI gate (no scientific parity verdict)."
log_info "Project root: ${PROJECT_ROOT}"
log_info "Output dir: ${OUTPUT_DIR}"
log_info "Particles: ${PARTICLES}"
log_info "Oracle checkout: ${ORACLE_CHECKOUT}"
log_info "flex_extract checkout: ${FLEXEXTRACT_CHECKOUT}"
log_info "Allow-listed CI cases: ${CI_CASE_ALLOWLIST}"

fail() {
  log_error "$*"
  "${HOST_PYTHON}" "${SCRIPT_DIR}/ci-gate-report.py" \
    --output "${OUTPUT_DIR}/ci-gate-report.json" \
    --project-root "${PROJECT_ROOT}" \
    --output-dir "${OUTPUT_DIR}" \
    --oracle-checkout "${ORACLE_CHECKOUT}" \
    --flex-extract-checkout "${FLEXEXTRACT_CHECKOUT}" \
    --status "TECHNICAL_FAIL" \
    --failure "$*" || true
  log_error "CI gate: TECHNICAL_FAIL"
  exit 1
}

# ---------------------------------------------------------------------------
# 0. Build environment and revisions (provenance, always recorded).
# ---------------------------------------------------------------------------
log_info "Recording build environment..."
CANDIDATE_REVISION="$(git -C "${PROJECT_ROOT}" rev-parse HEAD 2>/dev/null || echo "unknown")"
CANDIDATE_DIRTY="0"
if [ -n "$(git -C "${PROJECT_ROOT}" status --porcelain 2>/dev/null || true)" ]; then
  CANDIDATE_DIRTY="1"
fi
# The gate has no selection of its own: it checks what the project uses by default.
ORACLE_SELECTION="$("${HOST_PYTHON}" "${SCRIPT_DIR}/oracle_reference.py" --format json)" \
  || fail "Could not resolve the active reference"
selection_field() {
  "${HOST_PYTHON}" -c 'import json,sys; print(json.loads(sys.argv[1])[sys.argv[2]])' "${ORACLE_SELECTION}" "$1"
}
ORACLE_VERSION="$(selection_field version)"
ORACLE_ENVIRONMENT="$(selection_field environment)"
PINNED_COMMIT="$(selection_field pinned_commit)"
ORACLE_MANIFEST="$("${HOST_PYTHON}" "${SCRIPT_DIR}/oracle_reference.py" --format manifest-path)"
if ! printf '%s' "${PINNED_COMMIT}" | grep -qE '^[0-9a-f]{40}$'; then
  fail "Could not read pinned_commit of the active reference"
fi
log_info "Candidate revision: ${CANDIDATE_REVISION} (dirty=${CANDIDATE_DIRTY})"
log_info "Active reference: FLEXPART ${ORACLE_VERSION} in ${ORACLE_ENVIRONMENT} (${PINNED_COMMIT})"
{
  echo "candidate_revision=${CANDIDATE_REVISION}"
  echo "candidate_dirty=${CANDIDATE_DIRTY}"
  echo "oracle_version=${ORACLE_VERSION}"
  echo "oracle_environment=${ORACLE_ENVIRONMENT}"
  echo "pinned_commit=${PINNED_COMMIT}"
  echo "github_run_id=${GITHUB_RUN_ID:-local}"
  echo "github_sha=${GITHUB_SHA:-${CANDIDATE_REVISION}}"
  rustc --version 2>/dev/null || echo "rustc=unknown"
  cargo --version 2>/dev/null || echo "cargo=unknown"
  docker --version 2>/dev/null || echo "docker=missing"
  "${HOST_PYTHON}" --version 2>&1 || echo "python=unknown"
  uname -a 2>/dev/null || echo "uname=unknown"
} | tee "${OUTPUT_DIR}/build-env.txt"

# ---------------------------------------------------------------------------
# 1. Verify the pinned, clean oracle checkout (fail-closed).
# ---------------------------------------------------------------------------
log_info "Step 1/6: verify pinned clean oracle checkout..."
if [ ! -d "${ORACLE_CHECKOUT}" ]; then
  fail "Oracle checkout not found at ${ORACLE_CHECKOUT}; run python3 scripts/oracle_release_build.py fetch-release"
fi
if ! cargo run --bin reference-check -- verify --checkout "${ORACLE_CHECKOUT}" 2>&1 | tee "${OUTPUT_DIR}/oracle-verify.log"; then
  fail "Oracle checkout verification failed (must be pinned ${PINNED_COMMIT} and clean)"
fi
if ! grep -q "reference checkout: OK" "${OUTPUT_DIR}/oracle-verify.log"; then
  fail "Oracle verification log lacks OK marker"
fi
ORACLE_ACTUAL="$(git -C "${ORACLE_CHECKOUT}" rev-parse HEAD 2>/dev/null || echo "unknown")"
if [ "${ORACLE_ACTUAL}" != "${PINNED_COMMIT}" ]; then
  fail "Oracle checkout is at ${ORACLE_ACTUAL}, expected pinned ${PINNED_COMMIT}"
fi
if [ -n "$(git -C "${ORACLE_CHECKOUT}" status --porcelain 2>/dev/null || true)" ]; then
  fail "Oracle checkout has uncommitted changes; the oracle must stay unmodified"
fi

log_info "Oracle pinned at ${ORACLE_ACTUAL} (clean)."

# ---------------------------------------------------------------------------
# 2. Build the oracle Docker image and Fortran executable (fail-closed).
# ---------------------------------------------------------------------------
ORACLE_BUILD_STATUS="PASS"
ORACLE_EXECUTABLE=""
if [ "${SKIP_ORACLE_BUILD}" = "1" ]; then
  ORACLE_BUILD_STATUS="NOT_RUN"
  log_warn "--skip-oracle-build was given; oracle build is NOT_RUN and the gate will report INCOMPLETE."
  echo "NOT_RUN (skipped by --skip-oracle-build)" > "${OUTPUT_DIR}/oracle-build.log"
else
  log_info "Step 2/6: verify/rebuild the qualified original build..."
  CLEAN_ARGS=()
  if [ "${CLEAN_ORACLE}" = "1" ]; then CLEAN_ARGS+=(--clean); fi
  # CI compiled this build in the toolchain step; a second build is a cache defect.
  if [ -n "${GITHUB_ACTIONS:-}" ]; then CLEAN_ARGS+=(--expect REUSED); fi
  if ! "${HOST_PYTHON}" "${SCRIPT_DIR}/oracle_ci_images.py" fortran \
    --checkout "${ORACLE_CHECKOUT}" "${CLEAN_ARGS[@]}"; then
    fail "Preparing the original build failed; full logs: target/oracle-cache/"
  fi
  cp "${PROJECT_ROOT}/target/oracle-${ORACLE_VERSION}/build-status-${ORACLE_ENVIRONMENT}.json" \
    "${OUTPUT_DIR}/oracle-build-status.json"
  status_field() {
    "${HOST_PYTHON}" -c 'import json,sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' \
      "${OUTPUT_DIR}/oracle-build-status.json" "$1"
  }
  cp "$(status_field log)" "${OUTPUT_DIR}/oracle-build.log"
  cp "$(status_field metadata)" "${OUTPUT_DIR}/oracle-build.json"
  ORACLE_EXECUTABLE="$(dirname "$(status_field metadata)")/artifacts/FLEXPART"
  FLEXPART_ORACLE_IMAGE_ID="$(status_field docker_image_id)"
  "${HOST_PYTHON}" -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' \
    "${ORACLE_EXECUTABLE}" > "${OUTPUT_DIR}/oracle-executable.sha256"
  test -s "${OUTPUT_DIR}/oracle-executable.sha256" || fail "Could not hash oracle executable"
  log_info "Oracle executable: ${ORACLE_EXECUTABLE} (sha256 recorded)."
fi

# ---------------------------------------------------------------------------
# 2b. Qualified toolchains, and direct routines that reproduce every fixture.
# ---------------------------------------------------------------------------
# One build serves #30, #71, #80, #118, #186, #120, #119, #202, #213 and the
# settling vectors. The later candidate checks read the committed fixtures, so
# no consumer needs an original of its own. Steps 2d and 2e keep their numbers.
VERTICAL_DIR="${OUTPUT_DIR}/vertical-column"
ENVIRONMENT_DIR="${OUTPUT_DIR}/reference-environment"
ORIGINALS_DIR="${OUTPUT_DIR}/originals"
# Holds the linkable view; the matched #119/#197/#227 replays reuse it.
ORIGINALS_WORK="${PROJECT_ROOT}/target/oracle-gate"
if [ "${SKIP_ORACLE_BUILD}" != "1" ]; then
  if [ ! -d "${FLEXEXTRACT_CHECKOUT}" ]; then
    fail "The precipitation originals need the pinned flex_extract checkout at ${FLEXEXTRACT_CHECKOUT}"
  fi
  rm -rf "${ENVIRONMENT_DIR}" "${ORIGINALS_DIR}" "${ORIGINALS_WORK}" "${VERTICAL_DIR}" "${OUTPUT_DIR}/default-corpus"
  log_info "Step 2b/6: compare both locked toolchains with their qualification receipts..."
  if ! "${HOST_PYTHON}" "${SCRIPT_DIR}/gate_oracle.py" environment --retained "${ENVIRONMENT_DIR}" 2>&1 \
    | tee "${OUTPUT_DIR}/reference-environment.log"; then
    fail "A locked toolchain differs from its qualification receipt"
  fi
  log_info "Step 2b/6: reproduce the committed ${ORACLE_VERSION} fixtures with fresh original routines..."
  if ! "${HOST_PYTHON}" "${SCRIPT_DIR}/gate_oracle.py" originals --work "${ORIGINALS_WORK}" \
    --flex-extract-checkout "${FLEXEXTRACT_CHECKOUT}" --retained "${ORIGINALS_DIR}" 2>&1 \
    | tee "${OUTPUT_DIR}/originals.log"; then
    fail "Fresh original routines do not reproduce the committed fixtures"
  fi
  if ! "${HOST_PYTHON}" "${SCRIPT_DIR}/gate_oracle.py" vertical --retained "${ORIGINALS_DIR}" \
    --oracle-checkout "${ORACLE_CHECKOUT}" --output "${VERTICAL_DIR}" 2>&1 \
    | tee "${OUTPUT_DIR}/vertical-column.log"; then
    fail "Candidate #30 vertical columns differ from the fresh original routines"
  fi
  log_info "Step 2b/6: run ADV-ANA-001 through the default corpus route..."
  if ! "${HOST_PYTHON}" "${SCRIPT_DIR}/gate_oracle.py" corpus \
    --environment-receipt "${ENVIRONMENT_DIR}/environment.json" --retained "${OUTPUT_DIR}/default-corpus" 2>&1 | tee "${OUTPUT_DIR}/default-corpus.log"; then
    fail "The default corpus route does not reproduce the qualified original"
  fi
fi

# ---------------------------------------------------------------------------
# 2c. calc_etadot preprocessing oracle (#70).
# ---------------------------------------------------------------------------
# Runs only when the pinned flex_extract checkout exists (default
# ../flex_extract); otherwise the tier is reported as NOT_WIRED below. It
# builds/runs in scratch dirs and leaves the checkout pristine.
FLEXEXTRACT_ORACLE_STATUS="NOT_WIRED"
printf '%s\n' "${FLEXEXTRACT_ORACLE_STATUS}" > "${FLEXEXTRACT_STATUS_FILE}"
if [ "${SKIP_ORACLE_BUILD}" != "1" ]; then
  if [ -d "${FLEXEXTRACT_CHECKOUT}" ]; then
    log_info "Step 2c/6: pinned flex_extract calc_etadot oracle comparison..."
    FLEXEXTRACT_ORACLE_STATUS="RUNNING"
    printf '%s\n' "${FLEXEXTRACT_ORACLE_STATUS}" > "${FLEXEXTRACT_STATUS_FILE}"
    if ! "${PROJECT_ROOT}/scripts/vertical/flex_extract_etadot_oracle.sh" \
      --flex-extract-checkout "${FLEXEXTRACT_CHECKOUT}" \
      --output-dir "${OUTPUT_DIR}/flex-extract-oracle" 2>&1 \
      | tee "${OUTPUT_DIR}/flex-extract-etadot.log"; then
      FLEXEXTRACT_ORACLE_STATUS="FAIL"
      printf '%s\n' "${FLEXEXTRACT_ORACLE_STATUS}" > "${FLEXEXTRACT_STATUS_FILE}"
      fail "calc_etadot oracle tier failed (#70)"
    fi
    FLEXEXTRACT_ORACLE_STATUS="PASS"
    printf '%s\n' "${FLEXEXTRACT_ORACLE_STATUS}" > "${FLEXEXTRACT_STATUS_FILE}"
  else
    log_warn "flex_extract checkout not found at ${FLEXEXTRACT_CHECKOUT}; calc_etadot oracle tier is NOT_WIRED"
    if [ "${REQUIRE_FLEXEXTRACT_ORACLE}" = "1" ]; then
      fail "calc_etadot oracle tier is required but the pinned flex_extract checkout is absent (#70)"
    fi
  fi
else
  FLEXEXTRACT_ORACLE_STATUS="NOT_RUN"
  printf '%s\n' "${FLEXEXTRACT_ORACLE_STATUS}" > "${FLEXEXTRACT_STATUS_FILE}"
fi
# ---------------------------------------------------------------------------
# 2d./2e. Candidate against the reproduced #71 and #80 fixtures.
# ---------------------------------------------------------------------------
mkdir -p "${OUTPUT_DIR}/interpolation" "${OUTPUT_DIR}/w-production-oracle"
if ! cargo test --test interpolation_contract 2>&1 | tee "${OUTPUT_DIR}/interpolation/fixture-validation.log"; then
  fail "Rust #71 interpolation contract validation tests failed"
fi
if ! grep -q "test result: ok" "${OUTPUT_DIR}/interpolation/fixture-validation.log"; then
  fail "Interpolation contract validation log lacks 'test result: ok'"
fi
if ! cargo test --test w_production_oracle 2>&1 | tee "${OUTPUT_DIR}/w-production-oracle/fixture-validation.log"; then
  fail "Rust #80 W production oracle validation tests failed"
fi

# ---------------------------------------------------------------------------
# 2f. Canonical vertical sampling and retained #73 reports.
# Interface pressure velocity follows the two-stage path frozen by #80.
# ---------------------------------------------------------------------------
VERTICAL_SAMPLING_DIR="${OUTPUT_DIR}/vertical-sampling"
mkdir -p "${VERTICAL_SAMPLING_DIR}"
rm -f "${VERTICAL_SAMPLING_DIR}/vertical-model-level-regression.json" \
  "${VERTICAL_SAMPLING_DIR}/vertical-interface-w-production-oracle.json"
if ! cargo test --lib meteorology::vertical_sampling::tests 2>&1 | tee "${VERTICAL_SAMPLING_DIR}/unit-tests.log"; then
  fail "Rust #73 vertical-sampling unit tests failed"
fi
if ! cargo test --test integration vertical_sampling 2>&1 | tee "${VERTICAL_SAMPLING_DIR}/integration-tests.log"; then
  fail "Rust #73 vertical-sampling integration tests failed"
fi
VERTICAL_SAMPLING_REPORT="${VERTICAL_SAMPLING_DIR}/vertical-model-level-regression.json"
INTERFACE_W_REPORT="${VERTICAL_SAMPLING_DIR}/vertical-interface-w-production-oracle.json"
test -s "${VERTICAL_SAMPLING_REPORT}" || fail "Vertical-sampling comparison report is missing or empty"
test -s "${INTERFACE_W_REPORT}" || fail "Interface-W production comparison report is missing or empty"
if ! "${HOST_PYTHON}" -c '
import json, sys
report = json.load(open(sys.argv[1], encoding="utf-8"))
assert report["interface_vertical_motion"] == "ISSUE_80_PRESSURE_OMEGA_TWO_STAGE_SUPPORTED"
rows = report["rows"]
assert rows, "comparison report has no rows"
required = {
    "field_identity", "vertical_reference", "staggering", "ordering",
    "source_level_indices_canonical_0based", "source_heights_agl_m",
    "requested_height_agl_m", "verdict",
}
for row in rows:
    assert required <= row.keys(), f"missing report fields: {sorted(required - row.keys())}"
    assert row["verdict"] == "PASS", "non-passing vertical comparison row"
interface = json.load(open(sys.argv[2], encoding="utf-8"))
assert interface["issue"] == 73
assert interface["oracle_issue"] == 80
assert interface["direct_interface_interpolation"] == "REJECTED_NOT_EQUIVALENT"
assert interface["real_data_limitation"]["status"] == "not_available_in_checked_in_canonical_fixture"
assert interface["verdict"] == "PASS"
interface_rows = interface["rows"]
assert len(interface_rows) == 5, "all #80 boundary/interior queries are required"
for row in interface_rows:
    assert row["verdict"] == "PASS", "non-passing interface-W comparison row"
    assert row["f64_to_f32_rounding"] == "finite_range_checked_then_round_to_nearest_runtime_f32"
print("vertical-sampling comparison reports: PASS")
' "${VERTICAL_SAMPLING_REPORT}" "${INTERFACE_W_REPORT}" 2>&1 | tee "${VERTICAL_SAMPLING_DIR}/report-validation.log"; then
  fail "Vertical-sampling comparison report validation failed"
fi

# ---------------------------------------------------------------------------
# 3. Prove a real software-WGPU adapter (fail-closed, no skip allowed).
# ---------------------------------------------------------------------------
log_info "Step 3/6: gpu-preflight on the software adapter..."
export FLEXPART_GPU_SOFTWARE="1"
export WGPU_BACKEND="${WGPU_BACKEND:-vulkan}"
export LIBGL_ALWAYS_SOFTWARE="${LIBGL_ALWAYS_SOFTWARE:-1}"
if ! cargo run --bin gpu-preflight -- --software \
  --json-output "${OUTPUT_DIR}/gpu-preflight.json" 2>&1 | tee "${OUTPUT_DIR}/gpu-preflight.log"; then
  fail "gpu-preflight on the software adapter failed (missing adapter or smoke failure)"
fi
if ! "${HOST_PYTHON}" - "${OUTPUT_DIR}/gpu-preflight.json" <<'PY'
import json
import sys

record = json.load(open(sys.argv[1], encoding="utf-8"))
assert record["schema"] == {
    "id": "flexpart-gpu.gpu-preflight",
    "version": 1,
}
assert record["status"] == "passed"
report = record["report"]
assert report is not None
assert report["adapter"]["adapter_class"] == "software_wgsl"
assert report["smoke_test"]["status"] == "passed"
assert report["smoke_test"]["actual_value"] == report["smoke_test"]["expected_value"]
assert record["failure"] is None
assert record["skip_reason"] is None
PY
then
  fail "Machine-readable GPU preflight evidence is missing or invalid"
fi
if ! grep -q "software adapter: true" "${OUTPUT_DIR}/gpu-preflight.log"; then
  fail "Preflight did not select a software adapter (expected 'software adapter: true')"
fi
if ! grep -q "smoke test: PASS" "${OUTPUT_DIR}/gpu-preflight.log"; then
  fail "Preflight smoke test did not PASS (skipped smoke tests fail this gate)"
fi
ADAPTER_LINE="$(grep -E "adapter:" "${OUTPUT_DIR}/gpu-preflight.log" | head -1 || true)"
if [ -z "${ADAPTER_LINE}" ]; then
  fail "Preflight log lacks an adapter record"
fi
log_info "Software adapter proven: ${ADAPTER_LINE}"

# ---------------------------------------------------------------------------
# 4. Analytical case SW-WGPU-ADVECTION-001 (fail-closed, no skip allowed).
# ---------------------------------------------------------------------------
log_info "Step 4/6: analytical case SW-WGPU-ADVECTION-001..."
if ! cargo test --test integration \
  software_advection::test_sw_wgpu_advection_001_constant_wind_displacement \
  -- --exact --nocapture 2>&1 | tee "${OUTPUT_DIR}/sw-wgpu-advection.log"; then
  fail "SW-WGPU-ADVECTION-001 failed"
fi
if ! grep -q "test result: ok" "${OUTPUT_DIR}/sw-wgpu-advection.log"; then
  fail "SW-WGPU log lacks 'test result: ok' (skipped or failed tests fail this gate)"
fi
if ! grep -qE "1 passed" "${OUTPUT_DIR}/sw-wgpu-advection.log"; then
  fail "SW-WGPU log does not show exactly 1 passed test (missing test fails this gate)"
fi
if grep -qE "0 passed|FAILED|failed" "${OUTPUT_DIR}/sw-wgpu-advection.log" | grep -qv "0 failed" ; then
  # Defensive: any FAILED marker fails, but "0 failed" is expected.
  if grep -q "FAILED" "${OUTPUT_DIR}/sw-wgpu-advection.log"; then
    fail "SW-WGPU log contains FAILED"
  fi
fi
if ! grep -q "SW-WGPU-ADVECTION-001" "${OUTPUT_DIR}/sw-wgpu-advection.log"; then
  fail "SW-WGPU log lacks the analytical case marker"
fi
log_info "SW-WGPU-ADVECTION-001 passed on the software adapter."

# ---------------------------------------------------------------------------
# 5. Small synthetic candidate smoke on the software adapter (fail-closed).
# ---------------------------------------------------------------------------
log_info "Step 5/6: synthetic candidate smoke (fortran-validation, ${PARTICLES} particles)..."
CANDIDATE_OUTPUT="${OUTPUT_DIR}/candidate-output.json"
CANDIDATE_LOG="${OUTPUT_DIR}/candidate-run.log"
rm -f "${CANDIDATE_OUTPUT}"
if ! OUTPUT_PATH="${CANDIDATE_OUTPUT}" \
  PARTICLES="${PARTICLES}" \
  SYNC_READBACK=1 \
  RUST_LOG=info \
  FLEXPART_GPU_SOFTWARE=1 \
  cargo run --release --bin fortran-validation 2>&1 | tee "${CANDIDATE_LOG}"; then
  fail "Candidate smoke run (fortran-validation) failed"
fi
if [ ! -s "${CANDIDATE_OUTPUT}" ]; then
  fail "Candidate output missing or empty: ${CANDIDATE_OUTPUT}"
fi
ADAPTER_COUNT="$(grep -c "wgpu adapter" "${CANDIDATE_LOG}" || true)"
if [ "${ADAPTER_COUNT}" != "1" ]; then
  fail "Candidate log must contain exactly one wgpu adapter record (found ${ADAPTER_COUNT})"
fi
if ! grep -q "software fallback requested" "${CANDIDATE_LOG}"; then
  fail "Candidate did not run on the requested software fallback adapter"
fi
# Structural output checks (technical only, no scientific thresholds here).
if ! "${HOST_PYTHON}" -c '
import json, sys
data = json.load(open(sys.argv[1]))
assert data["averaging_seconds"] == 1800, "averaging window"
assert data["sampling_seconds"] == 900, "sampling window"
assert data["samples"] == 3, "sample count"
assert data["endpoint_weight"] == 0.5, "endpoint weight"
assert data["total_particles_active"] > 0, "active particles"
assert data["total_steps"] == 24, "expected 24 steps for 6h at 900s"
assert len(data["concentration_mass_kg"]) == data["grid"]["nx"] * data["grid"]["ny"] * data["grid"]["nz"], "grid shape"
print("candidate output structure: OK")
' "${CANDIDATE_OUTPUT}" 2>&1 | tee "${OUTPUT_DIR}/candidate-output-check.log"; then
  fail "Candidate output failed structural checks (inputs/outputs/provenance check)"
fi
if [ -x "${CANDIDATE_BINARY}" ]; then
  "${HOST_PYTHON}" -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' \
    "${CANDIDATE_BINARY}" > "${OUTPUT_DIR}/candidate-executable.sha256" || true
fi
log_info "Candidate smoke produced ${CANDIDATE_OUTPUT}."

# ---------------------------------------------------------------------------
# 6. Provenance manifests and machine-readable gate report (fail-closed).
# ---------------------------------------------------------------------------
log_info "Step 6/6: provenance manifests and gate report..."
REPORT_STATUS="TECHNICAL_PASS"
if [ "${SKIP_ORACLE_BUILD}" = "1" ]; then
  REPORT_STATUS="TECHNICAL_FAIL"
fi
if [ "${ORACLE_BUILD_STATUS}" != "PASS" ] && [ "${SKIP_ORACLE_BUILD}" != "1" ]; then
  fail "Oracle build did not pass"
fi

# Best-effort oracle run manifest via the shared provenance writer.
# Requires the Docker image and both executables; missing artifacts fail.
if [ "${SKIP_ORACLE_BUILD}" != "1" ]; then
  if ! "${HOST_PYTHON}" "${SCRIPT_DIR}/write_oracle_run_manifest.py" \
    --output "${OUTPUT_DIR}/run-manifest.json" \
    --scenario synthetic-uniform-wind-smoke \
    --oracle-manifest "${ORACLE_MANIFEST}" \
    --image "${FLEXPART_ORACLE_IMAGE_ID}" \
    --oracle-checkout "${ORACLE_CHECKOUT}" \
    --oracle-executable "${ORACLE_EXECUTABLE}" \
    --candidate-checkout "${PROJECT_ROOT}" \
    --candidate-executable "${CANDIDATE_BINARY}" \
    --candidate-log "${CANDIDATE_LOG}" \
    --input "${ORACLE_MANIFEST}" \
    --input "${PROJECT_ROOT}/fixtures/vertical/synthetic-column-v1.json" \
    --input "${PROJECT_ROOT}/fixtures/vertical/synthetic-omega-interface-v1.json" \
    --input "${PROJECT_ROOT}/fixtures/meteorology/era5-etex-native-v1.json" \
    --input "${PROJECT_ROOT}/fixtures/etex/native-mini/era5-surface-19941023-24.npz" \
    --input "${PROJECT_ROOT}/src/bin/fortran-validation.rs" \
    --artifact "${CANDIDATE_OUTPUT}" \
    --artifact "${CANDIDATE_LOG}" \
    --artifact "${OUTPUT_DIR}/sw-wgpu-advection.log" \
    --artifact "${OUTPUT_DIR}/gpu-preflight.log" \
    --artifact "${OUTPUT_DIR}/gpu-preflight.json" \
    --artifact "${OUTPUT_DIR}/vertical-column/comparison-report.json" \
    --artifact "${OUTPUT_DIR}/vertical-column/conformance-comparison-report.json" \
    --artifact "${ORIGINALS_DIR}/met-a/vertical-column/routine-oracle-provenance.json" \
    --artifact "${OUTPUT_DIR}/vertical-column/real-comparison-report.json" \
    --artifact "${OUTPUT_DIR}/vertical-column/real-conformance-comparison-report.json" \
    --artifact "${ENVIRONMENT_DIR}/environment.json" \
    --artifact "${ENVIRONMENT_DIR}/images.json" \
    --artifact "${ORIGINALS_DIR}/summary.json" \
    --artifact "${ORIGINALS_DIR}/view.json" \
    --artifact "${ORIGINALS_DIR}/met-a/interpolation/contract-v2.json" \
    --artifact "${ORIGINALS_DIR}/met-a/interpolation/contract-v2.provenance.json" \
    --artifact "${ORIGINALS_DIR}/met-a/vertical-column/real-column-fixture-provenance.json" \
    --artifact "${ORIGINALS_DIR}/met-a/vertical-column/real-routine-oracle-output.txt" \
    --artifact "${ORIGINALS_DIR}/met-a/w-production-oracle/w-production-oracle-v2.json" \
    --artifact "${OUTPUT_DIR}/default-corpus/summary.json" \
    --artifact "${OUTPUT_DIR}/vertical-sampling/vertical-model-level-regression.json" \
    --artifact "${OUTPUT_DIR}/vertical-sampling/vertical-interface-w-production-oracle.json" \
    --artifact "${OUTPUT_DIR}/vertical-sampling/report-validation.log" \
    --input "${PROJECT_ROOT}/reference/flex-extract.json" \
    --artifact "${OUTPUT_DIR}/flex-extract-etadot.log" \
    --artifact "${OUTPUT_DIR}/flex-extract-oracle/run-provenance.json" \
    --artifact "${OUTPUT_DIR}/flex-extract-oracle/comparison-report.json" \
    --artifact "${OUTPUT_DIR}/flex-extract-oracle/real-era5-137/oracle-run/source-provenance.json" \
    --artifact "${OUTPUT_DIR}/flex-extract-oracle/real-era5-137/run-provenance.json" \
    --artifact "${OUTPUT_DIR}/flex-extract-oracle/real-era5-137/comparison-report.json" \
    --candidate-artifact "${CANDIDATE_OUTPUT}" \
    --candidate-artifact "${CANDIDATE_LOG}" \
    --oracle-artifact "${ENVIRONMENT_DIR}" \
    --oracle-artifact "${ORIGINALS_DIR}" \
    --oracle-artifact "${OUTPUT_DIR}/default-corpus" \
    --oracle-artifact "${OUTPUT_DIR}/flex-extract-oracle/real-era5-137/oracle-run" \
    --validation-artifact "${OUTPUT_DIR}" 2>&1 | tee "${OUTPUT_DIR}/run-manifest.log"; then
    fail "Provenance manifest generation failed (missing artifact or unpinned oracle)"
  fi
  test -s "${OUTPUT_DIR}/run-manifest.json" || fail "Provenance manifest missing: ${OUTPUT_DIR}/run-manifest.json"
  if ! "${HOST_PYTHON}" -c '
import json, sys
data = json.load(open(sys.argv[1]))
contract = data["meteorology_contract"]
assert contract["schema_id"] == "flexpart-gpu.canonical-meteorology"
assert contract["schema_version"] == 1
assert len(contract["identity_source_sha256"]) == 64
binding = data["meteorology_input"]
assert binding["status"] == "NOT_BOUND_TO_RUN"
assert binding["inputs"] == {}
print("meteorology contract provenance: OK (no canonical runtime input for this smoke)")
' "${OUTPUT_DIR}/run-manifest.json" 2>&1 | tee "${OUTPUT_DIR}/meteorology-provenance-check.log"; then
    fail "Run manifest lacks valid canonical meteorology schema provenance"
  fi
else
  echo "oracle build skipped; run-manifest not generated" > "${OUTPUT_DIR}/run-manifest.log"
fi

# Machine-readable gate report (stable schema v1, see docs/ci-gates.md).
if ! "${HOST_PYTHON}" "${SCRIPT_DIR}/ci-gate-report.py" \
  --output "${OUTPUT_DIR}/ci-gate-report.json" \
  --project-root "${PROJECT_ROOT}" \
  --output-dir "${OUTPUT_DIR}" \
  --oracle-checkout "${ORACLE_CHECKOUT}" \
  --flex-extract-checkout "${FLEXEXTRACT_CHECKOUT}" \
  --status "${REPORT_STATUS}" \
  --particles "${PARTICLES}" \
  --allowlist "${CI_CASE_ALLOWLIST}" 2>&1 | tee "${OUTPUT_DIR}/ci-gate-report.log"; then
  fail "Gate report generation failed"
fi
test -s "${OUTPUT_DIR}/ci-gate-report.json" || fail "Gate report missing"
if ! "${HOST_PYTHON}" -c 'import json,sys; d=json.load(open(sys.argv[1])); assert d["status"]=="TECHNICAL_PASS", d["status"]; assert d["scientific_verdict"]=="NOT_EVALUATED"' \
  "${OUTPUT_DIR}/ci-gate-report.json"; then
  if [ "${REPORT_STATUS}" = "TECHNICAL_PASS" ]; then
    fail "Gate report does not show TECHNICAL_PASS"
  fi
  # When --skip-oracle-build was requested, a TECHNICAL_FAIL report is the
  # expected fail-closed outcome for local iteration.
  log_warn "Gate report status is not TECHNICAL_PASS (expected with --skip-oracle-build)."
  log_error "CI gate: TECHNICAL_FAIL (see ${OUTPUT_DIR}/ci-gate-report.json)"
  exit 1
fi

log_info "CI gate: TECHNICAL_PASS (no scientific parity verdict; Issue #6 stays open)."
log_info "Artifacts in ${OUTPUT_DIR}: ci-gate-report.json, run-manifest.json, logs, candidate-output.json."
