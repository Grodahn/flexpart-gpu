#!/usr/bin/env bash
set -euo pipefail
# ===========================================================================
# Corpus runner (Issue #6, point 2).
#
# Reuses the existing Docker oracle, comparison and ETEX workflows; no second
# reference path is introduced.
#
# Usage:
#   scripts/run-corpus.sh candidate [CASE] [--seeds N]
#       Run the WGSL candidate for one case (default: all implemented synthetic
#       cases) with N Philox seeds (default 10). Writes raw per-seed outputs
#       under target/corpus/candidate/<CASE>/seed_*.json.
#   scripts/run-corpus.sh oracle [CASE] [--environment ID]
#       Fetch, build and run the active reference (FLEXPART 11.2 in the
#       environment resolute-eccodes-2.34.1) in Docker for one case (default:
#       ADV-ANA-001). Every run writes a new evidence directory below
#       target/corpus/oracle-releases/. ID jammy-eccodes-2.24.2 repeats the
#       frozen #318 toolchain. See docs/reference-environment.md.
#   scripts/run-corpus.sh oracle [CASE] --reference historical --version 11.1
#       Replay FLEXPART 11.1 from the pinned checkout at ../flexpart into
#       target/corpus/oracle/<CASE>/.
#   The subcommands below, except a plain `all`, use that 11.1 layout. They
#   exit 2 unless the call ends with --reference historical --version 11.1.
#   scripts/run-corpus.sh oracle-repeatability [CASE] [REPS]
#       Issue #49 frozen single-thread repeatability: build the oracle once,
#       then run ADV-ANA-001 and WIND-UNI-002 REPS times each (default 5) with
#       isolated run/output directories under
#       target/corpus/oracle_repeatability/<CASE>/rep_XX/ and write
#       target/corpus/oracle_repeatability_report.json. Only the cases run by
#       the invocation are evaluated (a single CASE yields a valid single-case
#       report; canonical evidence uses the default: both cases). FLEXPART_DIR
#       may point to the pinned checkout when this repository is an isolated
#       worktree.
#   scripts/run-corpus.sh oracle-seed-identities [CASE]
#       Issue #50 stochastic identity evidence: clone the pinned pristine
#       checkout, apply exactly reference/flexpart-11.1-seedable.patch
#       (RNG initialization only), build the distinctly identified
#       seedable-validation-oracle once, prove invalid seeds fail instead of
#       falling back, then run WIND-UNI-002 for the default mode plus the ten
#       prescribed identities (extra repetitions for identity 3) under the
#       frozen #49 single-thread profile. Preserves per-identity repetitions
#       under target/corpus/oracle_seedable/<IDENTITY>/rep_XX/ and writes
#       target/corpus/oracle_seed_identity_report.json. Requires the pristine
#       #49 baseline (scripts/run-corpus.sh oracle-repeatability WIND-UNI-002 5 --reference historical --version 11.1)
#       for the default-equivalence comparison. The pristine checkout is never
#       modified; only the git-ignored target/flexpart-seedable copy is patched.
#   scripts/run-corpus.sh compare
#       Compute machine-readable metrics (mass, COM, covariance/eigenvalues,
#       vertical quantiles, overlap, field correlation, process budgets) into
#       target/corpus/comparison_report.json. Oracle pairing is diagnostic.
#   scripts/run-corpus.sh manifest
#       Write target/corpus/run_manifest.json (hashes, revisions, Fortran
#       build, adapter, seeds). Fails closed on missing artifacts or a
#       modified/unpinned oracle checkout.
#   scripts/run-corpus.sh all
#       Paired ADV-ANA-001 comparison with the retained 11.2 original
#       (scripts/agent_validation.py --check comparison).
#   scripts/run-corpus.sh all [--seeds N] --reference historical --version 11.1
#       candidate + oracle + compare + manifest. Every step is required:
#       any failure aborts the workflow (fail-closed). For a candidate-only
#       run without the oracle, use the explicit `candidate` subcommand.
#   scripts/run-corpus.sh audit
#       Verify fixtures, pinned oracle commit and input hashes without running
#       simulations.
#
# Prerequisites:
#   - Rust toolchain (candidate), Python 3 without extra packages
#     (compare/manifest/decoder use the standard library only)
#   - Docker + docker-compose (oracle only)
#   - FLEXPART_GPU_SOFTWARE=1 on machines without a hardware GPU
#   - ETEX mini real-weather case stays under scripts/run-etex.sh mini
#
# Runtime (software WGSL adapter, Microsoft Basic Render Driver):
#   - CI deterministic subset (cargo test corpus_*): < 5 s
#   - candidate PBL-NEUTRAL-005, 10 seeds, 500 particles x 12 steps: ~1-2 min
#   - full synthetic candidate (8 cases x 10 seeds): ~10-20 min locally
#   - oracle per case in Docker: a few minutes plus FLEXPART build once
# ===========================================================================

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
# FLEXPART_DIR may be exported to reuse one pinned oracle checkout from an
# isolated worktree; default preserves the historical sibling layout.
ORACLE_CHECKOUT_OVERRIDE="${FLEXPART_DIR:-}"
FLEXPART_DIR="${FLEXPART_DIR:-${PROJECT_ROOT}/../flexpart}"
FORTRAN_COMPOSE_FILE="${PROJECT_ROOT}/docker/docker-compose.fortran.yml"
HOST_PYTHON="${CORPUS_PYTHON:-python3}"
if [ "${OS:-}" = "Windows_NT" ]; then
  HOST_PYTHON="${CORPUS_PYTHON:-python}"
fi
CANDIDATE_DIR="${PROJECT_ROOT}/target/corpus/candidate"
ORACLE_DIR="${PROJECT_ROOT}/target/corpus/oracle"
REPORT="${PROJECT_ROOT}/target/corpus/comparison_report.json"
MANIFEST="${PROJECT_ROOT}/target/corpus/run_manifest.json"
CORPUS_INDEX="${PROJECT_ROOT}/fixtures/corpus/corpus.json"

SYNTHETIC_CASES="ADV-ANA-001 WIND-UNI-002 WIND-SHEAR-003 PBL-STABLE-004 PBL-NEUTRAL-005 PBL-UNSTABLE-006 DRY-007 WET-008 REPEAT-009"
# Issue #49: frozen single-thread oracle repeatability. Retained repetitions live
# outside the single-result oracle layout so #53 can own the global artifact
# redesign later. Build provenance is recorded once; every repetition reuses the
# same executable and shared meteorology.
REPEAT_CASES="ADV-ANA-001 WIND-UNI-002"
REPEAT_MINIMUM=5
REPEAT_DIR="${PROJECT_ROOT}/target/corpus/oracle_repeatability"
REPEAT_RUN_ROOT="${PROJECT_ROOT}/target/corpus/fortran_run_repeatability"
REPEAT_REPORT="${PROJECT_ROOT}/target/corpus/oracle_repeatability_report.json"
# Issue #50: seedable validation oracle. The patched copy lives under target/
# (git-ignored); the pristine sibling checkout is never modified.
SEEDABLE_CASE="WIND-UNI-002"
SEEDABLE_IDENTITIES="1 2 3 4 5 6 7 8 9 10"
SEEDABLE_REPEAT_IDENTITY="3"
SEEDABLE_REPEAT_REPS="5"
SEEDABLE_DIR="${PROJECT_ROOT}/target/flexpart-seedable"
SEEDABLE_RUN_ROOT="${PROJECT_ROOT}/target/corpus/fortran_run_seedable"
SEEDABLE_OUT_DIR="${PROJECT_ROOT}/target/corpus/oracle_seedable"
SEEDABLE_REPORT="${PROJECT_ROOT}/target/corpus/oracle_seed_identity_report.json"
SEEDABLE_PATCH="${PROJECT_ROOT}/reference/flexpart-11.1-seedable.patch"
SEEDABLE_CONTRACT="${PROJECT_ROOT}/reference/oracle-stochastic-identity.json"
ORACLE_CACHE_DIR="${PROJECT_ROOT}/target/oracle-cache"
ORACLE_CACHE_METADATA="${ORACLE_CACHE_DIR}/build.json"
ORACLE_BUILD_LOG="${ORACLE_CACHE_DIR}/build.log"
ORACLE_CACHE_STATUS_FILE="${PROJECT_ROOT}/target/corpus/oracle-build-status.json"
ORACLE_REBUILD="${ORACLE_REBUILD:-0}"
ORACLE_VERBOSE="${ORACLE_VERBOSE:-0}"

RED='\033[0;31m'; GREEN='\033[0;32m'; BLUE='\033[0;34m'; NC='\033[0m'
log_info() { echo -e "${GREEN}[INFO]${NC}  $*"; }
log_error() { echo -e "${RED}[ERROR]${NC}  $*" >&2; }
log_step() { echo -e "\n${BLUE}=== Step: $* ===${NC}"; }

require_synthetic_case() {
  local requested="$1"
  local known
  for known in ${SYNTHETIC_CASES}; do
    if [ "${requested}" = "${known}" ]; then
      return
    fi
  done
  log_error "Unknown synthetic corpus case: ${requested}"
  return 1
}

oracle_git() {
  local checkout
  if ! checkout="$(cd "${FLEXPART_DIR}" 2>/dev/null && pwd -P)"; then
    return 1
  fi
  git -c "safe.directory=${checkout}" -C "${checkout}" "$@"
}

require_pinned_fortran() {
  local manifest="${PROJECT_ROOT}/reference/flexpart-11.1.json"
  local pinned actual oracle_status
  pinned="$(sed -n 's/^[[:space:]]*"pinned_commit": *"\([0-9a-f]*\)".*/\1/p' "${manifest}" | head -1)"
  if ! printf '%s' "${pinned}" | grep -qE '^[0-9a-f]{40}$'; then
    log_error "Could not read pinned_commit from ${manifest}"
    return 1
  fi
  if ! actual="$(oracle_git rev-parse HEAD 2>/dev/null)"; then
    log_error "${FLEXPART_DIR} is not a git checkout (see docs/reference-environment.md)"
    return 1
  fi
  if [ "${actual}" != "${pinned}" ]; then
    log_error "Fortran checkout is at ${actual}, expected pinned ${pinned}"
    return 1
  fi
  if ! oracle_status="$(oracle_git status --porcelain 2>/dev/null)"; then
    log_error "Could not verify that the Fortran checkout is clean"
    return 1
  fi
  if [ -n "${oracle_status}" ]; then
    log_error "Fortran checkout has uncommitted changes; the oracle must stay unmodified"
    return 1
  fi
  log_info "Fortran oracle pinned at ${pinned} (clean)"
}

# Share #92's validated build preparation with the technical gate. Scientific
# case execution below always runs again, independently of this disposition.
oracle_prepare_cached() {
  require_pinned_fortran
  local -a clean_args=()
  if [ "${ORACLE_REBUILD}" = "1" ]; then clean_args+=(--clean); fi
  if ! "${HOST_PYTHON}" "${PROJECT_ROOT}/scripts/oracle_build_cache.py" prepare \
    --project-root "${PROJECT_ROOT}" --oracle-checkout "${FLEXPART_DIR}" \
    --status-output "${ORACLE_CACHE_STATUS_FILE}" "${clean_args[@]}"; then
    tail -40 "${ORACLE_BUILD_LOG}" >&2 || true
    return 1
  fi
  # Scientific executions use the same immutable image as cached compilation.
  export FLEXPART_ORACLE_IMAGE_ID="$("${HOST_PYTHON}" -c 'import json,sys; print(json.load(open(sys.argv[1]))["docker_image_id"])' "${ORACLE_CACHE_STATUS_FILE}")"
  if [ "${ORACLE_VERBOSE}" = "1" ]; then cat "${ORACLE_BUILD_LOG}"; fi
}

# Issue #49: the v11.1 makefile stamps its git version into tracked
# src/FLEXPART.f90 plus untracked gitversion.txt. Restore both after every
# build so the normative checkout stays pristine; the git-ignored binary
# itself remains for the retained repetitions.
restore_oracle_checkout() {
  local oracle_status
  oracle_git checkout -- src/FLEXPART.f90 2>/dev/null || true
  rm -f "${FLEXPART_DIR}/src/gitversion.txt"
  if ! oracle_status="$(oracle_git status --porcelain 2>/dev/null)"; then
    log_error "Could not verify the oracle checkout after build/run"
    return 1
  fi
  if [ -n "${oracle_status}" ]; then
    log_error "Oracle checkout is dirty after build/run; refusing to continue"
    printf '%s\n' "${oracle_status}" | head -20 >&2
    return 1
  fi
}

# Build and identify the frozen oracle executable once. Repetitions must reuse
# this binary; rebuilding per repetition would mix build reproducibility with
# run repeatability.
oracle_build_once() {
  require_pinned_fortran
  log_info "Building oracle image and compiling pinned FLEXPART once..."
  docker compose -f "${FORTRAN_COMPOSE_FILE}" build flexpart-fortran
  docker compose -f "${FORTRAN_COMPOSE_FILE}" run --rm flexpart-fortran bash -c "
    set -euo pipefail
    cd /workspace/flexpart/src
    make -f makefile_gfortran clean >/dev/null 2>&1 || true
    FC=gfortran make -f makefile_gfortran eta=no arch=x86-64 -j4 2>&1 | tail -5
    test -x FLEXPART
    rm -f gitversion.txt
  "
  # The makefile stamps tracked src/FLEXPART.f90; only the host git restores it
  # (the container user cannot own the Windows bind mount for git).
  restore_oracle_checkout
  # Host check is existence only: Windows checkouts via MSYS2 lack the exec
  # bit; executability is proven inside the Linux container (test -x).
  if [ ! -f "${FLEXPART_DIR}/src/FLEXPART" ]; then
    log_error "Oracle executable missing after build: ${FLEXPART_DIR}/src/FLEXPART"
    return 1
  fi
  ORACLE_EXE_SHA="$("${HOST_PYTHON}" -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "${FLEXPART_DIR}/src/FLEXPART")"
  if [ "${#ORACLE_EXE_SHA}" != 64 ]; then
    log_error "Could not hash oracle executable"
    return 1
  fi
  # Build identity for this experiment: every retained repetition is tied to
  # these values via per-case experiment.json and per-rep records.
  ORACLE_IMAGE_ID="$(docker image inspect flexpart-fortran:latest --format '{{.Id}}')"
  ORACLE_COMPILER="$(docker run --rm flexpart-fortran:latest gfortran --version | head -1)"
  ORACLE_MAKEFILE_SHA="$("${HOST_PYTHON}" -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "${FLEXPART_DIR}/src/makefile_gfortran")"
  if [ -z "${ORACLE_IMAGE_ID}" ] || [ -z "${ORACLE_COMPILER}" ] || [ "${#ORACLE_MAKEFILE_SHA}" != 64 ]; then
    log_error "Could not record oracle build provenance"
    return 1
  fi
  log_info "Oracle executable SHA-256: ${ORACLE_EXE_SHA}"
  log_info "Oracle image: ${ORACLE_IMAGE_ID} (${ORACLE_COMPILER})"
}

# Record the experiment a case's retained repetitions belong to. The case
# directory is recreated fresh so repetitions from an older experiment can
# never enter the new report silently.
oracle_write_case_experiment() {
  local case="$1"
  local reps="$2"
  local experiment_id="$3"
  local case_dir="${REPEAT_DIR}/${case}"
  rm -rf "${case_dir}"
  mkdir -p "${case_dir}"
  "${HOST_PYTHON}" - "${PROJECT_ROOT}/reference/flexpart-11.1.json" "${case}" "${reps}" \
    "${experiment_id}" "${ORACLE_EXE_SHA}" "${ORACLE_IMAGE_ID}" "${ORACLE_COMPILER}" "${ORACLE_MAKEFILE_SHA}" \
    "${case_dir}/experiment.json" <<'PYEOF'
import datetime
import json
import sys
(manifest_path, case_id, reps, experiment_id, exe_sha, image_id, compiler, makefile_sha, output) = sys.argv[1:10]
reference = json.load(open(manifest_path, encoding="utf-8"))
profile = reference["execution_profile"]
experiment = {
    "execution_profile": {"id": profile["id"], "version": profile["version"]},
    "experiment_id": experiment_id,
    "case": case_id,
    "classification": profile["repeatability_cases"][case_id],
    "repetitions_requested": int(reps),
    "experiment_started_utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "oracle_pinned_commit": reference["pinned_commit"],
    "oracle_executable_sha256": exe_sha,
    "docker_image": profile["docker"]["image"],
    "docker_image_id": image_id,
    "compiler": compiler,
    "make_arguments": profile["build"]["make_arguments"],
    "makefile_sha256": makefile_sha,
    "external_seed_control": profile["external_seed_control"],
}
open(output, "w", encoding="utf-8").write(json.dumps(experiment, indent=2) + "\n")
print(f"Experiment record: {output}")
PYEOF
}

oracle_assert_same_executable() {
  local current
  current="$("${HOST_PYTHON}" -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "${FLEXPART_DIR}/src/FLEXPART")"
  if [ "${current}" != "${ORACLE_EXE_SHA}" ]; then
    log_error "Oracle executable changed during repeatability experiment (expected ${ORACLE_EXE_SHA}, found ${current})"
    return 1
  fi
}

# Generate shared synthetic meteorology once per case so all repetitions of
# that case consume bit-identical inputs.
oracle_generate_meteo_once() {
  local case="$1"
  local fixture="${PROJECT_ROOT}/fixtures/corpus/fortran/${case}"
  local meteodir="${PROJECT_ROOT}/target/corpus/meteo/${case}"
  mkdir -p "${meteodir}"
  log_info "Meteo args for ${case}: $(cat "${fixture}/METEO_ARGS.txt")"
  # shellcheck disable=SC2086
  docker compose -f "${FORTRAN_COMPOSE_FILE}" run --rm flexpart-fortran \
    python3 //workspace/flexpart-gpu/scripts/generate_synthetic_grib.py \
    --output-dir "//workspace/target/corpus/meteo/${case}" \
    $(cat "${fixture}/METEO_ARGS.txt")
  test -f "${meteodir}/AVAILABLE"
}

# Prepare one isolated run directory from versioned fixtures. The flat
# <case>_rep_NN layout keeps ../../meteo/<case> resolving to the shared
# target/corpus/meteo/<case> exactly like the single-result oracle path.
oracle_prepare_rep_rundir() {
  local case="$1"
  local rundir="$2"
  local fixture="${PROJECT_ROOT}/fixtures/corpus/fortran/${case}"
  rm -rf "${rundir}"
  mkdir -p "${rundir}/options/SPECIES" "${rundir}/output"
  cp "${fixture}/COMMAND" "${rundir}/options/COMMAND"
  cp "${fixture}/RELEASES" "${rundir}/options/RELEASES"
  cp "${fixture}/OUTGRID" "${rundir}/options/OUTGRID"
  cp "${fixture}/AGECLASSES" "${rundir}/options/AGECLASSES"
  cp "${fixture}/RECEPTORS" "${rundir}/options/RECEPTORS"
  cp "${fixture}"/SPECIES/SPECIES_* "${rundir}/options/SPECIES/"
  cp "${FLEXPART_DIR}/options/IGBP_int1.dat" "${rundir}/options/" 2>/dev/null || true
  cp "${FLEXPART_DIR}/options/sfcdata.t" "${rundir}/options/" 2>/dev/null || true
  cp "${FLEXPART_DIR}/options/sfcdepo.t" "${rundir}/options/" 2>/dev/null || true
  cp "${FLEXPART_DIR}/options/PARTOPTIONS" "${rundir}/options/" 2>/dev/null || true
  cat > "${rundir}/pathnames" <<PATHEOF
./options/
./output/
../../meteo/${case}/
../../meteo/${case}/AVAILABLE
============================================
PATHEOF
}

# Run FLEXPART once with the frozen runtime guard and preserve raw plus decoded
# artifacts in an isolated repetition directory. Reuses the single-result
# decode path; no second oracle implementation.
oracle_run_one_repetition() {
  local case="$1"
  local rundir="$2"
  local repdir="$3"
  # Container rundir uses a double leading slash so MSYS2/Git Bash on Windows
  # leaves it untouched (POSIX collapses // to / inside Linux).
  local container_rundir="//workspace/target/corpus/fortran_run_repeatability/$(basename "${rundir}")"
  rm -rf "${repdir}"
  mkdir -p "${repdir}/raw"
  # Tie this repetition to the experiment executable and prove which inputs
  # the invocation consumes. Both records are written BEFORE FLEXPART runs:
  # post-run fixture copies alone cannot prove what was consumed.
  printf '%s' "${ORACLE_EXE_SHA}" > "${repdir}/oracle_executable.sha256"
  "${HOST_PYTHON}" - "${rundir}" "${PROJECT_ROOT}/target/corpus/meteo/${case}" "${repdir}/consumed_inputs.json" <<'PYEOF'
import hashlib
import json
import sys
from pathlib import Path
rundir, meteodir, output = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()
options = rundir / "options"
consumed = {"options": {}, "meteo": {}}
for path in sorted(p for p in options.rglob("*") if p.is_file()):
    consumed["options"][str(path.relative_to(rundir)).replace("\\", "/")] = digest(path)
for required in ("options/COMMAND", "options/RELEASES", "options/OUTGRID"):
    if required not in consumed["options"]:
        raise SystemExit(f"prepared run directory lacks {required}")
consumed["pathnames_sha256"] = digest(rundir / "pathnames")
consumed["pathnames_text"] = (rundir / "pathnames").read_text(encoding="utf-8")
if not (meteodir / "AVAILABLE").is_file():
    raise SystemExit(f"shared meteorology lacks AVAILABLE: {meteodir}")
for path in sorted(p for p in meteodir.rglob("*") if p.is_file()):
    consumed["meteo"][str(path.relative_to(meteodir)).replace("\\", "/")] = digest(path)
Path(output).write_text(json.dumps(consumed, indent=2) + "\n", encoding="utf-8")
print(f"Consumed inputs: {output}")
PYEOF
  docker compose -f "${FORTRAN_COMPOSE_FILE}" run --rm flexpart-fortran bash -c "
    set -euo pipefail
    python3 /workspace/flexpart-gpu/scripts/write_oracle_run_manifest.py check-runtime-profile \
      --oracle-manifest /workspace/flexpart-gpu/reference/flexpart-11.1.json \
      > /workspace/target/corpus/oracle_repeatability/${case}/$(basename "${repdir}")/runtime_profile.json
    cd ${container_rundir} && /workspace/flexpart/src/FLEXPART
  " 2>&1 | tee "${repdir}/fortran.log"
  if ! grep -q "CONGRATULATIONS" "${repdir}/fortran.log"; then
    log_error "Oracle repetition failed for ${case} $(basename "${repdir}"); see ${repdir}/fortran.log"
    return 1
  fi
  cp "${rundir}/output/header" "${rundir}/output/dates" "${repdir}/raw/"
  cp "${rundir}"/output/grid_conc_* "${repdir}/raw/"
  for partposit in "${rundir}"/output/partposit_*; do
    [ -e "${partposit}" ] || continue
    cp "${partposit}" "${repdir}/raw/"
  done
  cp "${PROJECT_ROOT}/fixtures/corpus/fortran/${case}/COMMAND" "${PROJECT_ROOT}/fixtures/corpus/fortran/${case}/RELEASES" "${PROJECT_ROOT}/fixtures/corpus/fortran/${case}/OUTGRID" "${repdir}/"
  "${HOST_PYTHON}" "${PROJECT_ROOT}/scripts/corpus/decode_oracle_output.py" \
    --raw-dir "${repdir}/raw" \
    --releases "${repdir}/RELEASES" \
    --output "${repdir}/oracle_summary.json"
}

step_oracle_repeatability() {
  local cases="${1:-${REPEAT_CASES}}"
  local reps="${2:-${REPEAT_MINIMUM}}"
  if [ "${cases}" = "all" ]; then
    cases="${REPEAT_CASES}"
  fi
  case " ${cases} " in
    *"REPEAT-009"*) log_error "REPEAT-009 is candidate-side only and is not the oracle test case for #49"; return 1 ;;
  esac
  mkdir -p "${REPEAT_DIR}" "${REPEAT_RUN_ROOT}"
  oracle_build_once
  # One unique experiment ID per invocation, shared by every case it runs. A
  # random UUID is used deliberately: neither the executable hash (identical
  # across rebuilds) nor a timestamp (collidable, clock-dependent) can
  # distinguish two separate invocations.
  EXPERIMENT_ID="$("${HOST_PYTHON}" -c 'import uuid; print(uuid.uuid4())')"
  case "${EXPERIMENT_ID}" in
    ????????-????-????-????-????????????) ;;
    *) log_error "Could not generate an experiment ID"; return 1 ;;
  esac
  log_info "Repeatability experiment ID: ${EXPERIMENT_ID}"
  ran_cases=""
  for case in ${cases}; do
    case " ${REPEAT_CASES} " in
      *" ${case} "*) ;;
      *) log_error "Case ${case} is not in the frozen #49 repeatability set (${REPEAT_CASES})"; return 1 ;;
    esac
    log_step "Oracle repeatability ${case} x${reps} (experiment ${EXPERIMENT_ID})"
    # Fresh case directory: repetitions from an older experiment can never
    # enter the new report silently. Only cases run below are evaluated.
    oracle_write_case_experiment "${case}" "${reps}" "${EXPERIMENT_ID}"
    oracle_generate_meteo_once "${case}"
    for i in $(seq 1 "${reps}"); do
      rep="$(printf 'rep_%02d' "${i}")"
      oracle_assert_same_executable
      oracle_prepare_rep_rundir "${case}" "${REPEAT_RUN_ROOT}/${case}_rep_${rep}"
      oracle_run_one_repetition "${case}" "${REPEAT_RUN_ROOT}/${case}_rep_${rep}" "${REPEAT_DIR}/${case}/${rep}"
    done
    require_pinned_fortran
    ran_cases="${ran_cases} ${case}"
  done
  restore_oracle_checkout
  log_step "Oracle repeatability comparison (cases:${ran_cases})"
  "${HOST_PYTHON}" "${PROJECT_ROOT}/scripts/corpus/compare_oracle_repeatability.py" \
    --repeat-dir "${REPEAT_DIR}" \
    --output "${REPEAT_REPORT}" \
    --oracle-manifest "${PROJECT_ROOT}/reference/flexpart-11.1.json" \
    --oracle-checkout "${FLEXPART_DIR}" \
    --oracle-exe "${FLEXPART_DIR}/src/FLEXPART" \
    --meteo-dir "${PROJECT_ROOT}/target/corpus/meteo" \
    --fixtures-dir "${PROJECT_ROOT}/fixtures/corpus/fortran" \
    --cases "${ran_cases}"
  log_info "Repeatability evidence under ${REPEAT_DIR}/ and ${REPEAT_REPORT}"
}

# Issue #50: clone the pinned pristine checkout, apply exactly the versioned
# validation-only patch, and build the seedable-validation-oracle once. The
# pristine checkout is only read; only target/flexpart-seedable is patched.
oracle_seedable_setup() {
  require_pinned_fortran
  if [ ! -f "${SEEDABLE_PATCH}" ]; then
    log_error "Missing validation patch artifact: ${SEEDABLE_PATCH}"
    return 1
  fi
  log_info "Cloning pristine oracle and applying the validation-only patch (host-side)..."
  # Do the clone and patch on the host where git ownership is fine
  PINNED="$("${HOST_PYTHON}" -c "import json, os; print(json.load(open(os.path.join(os.environ.get('PROJECT_ROOT', ''), 'reference/flexpart-11.1.json')))['pinned_commit'])")"
  case "${PINNED}" in
    ????????????????????????????????????????) ;;
    *) log_error "Could not read pinned_commit from reference manifest"; return 1 ;;
  esac
  rm -rf "${SEEDABLE_DIR}"
  git clone -q "${FLEXPART_DIR}" "${SEEDABLE_DIR}"
  git -C "${SEEDABLE_DIR}" checkout -q "${PINNED}"
  git -C "${SEEDABLE_DIR}" apply --check "${SEEDABLE_PATCH}"
  git -C "${SEEDABLE_DIR}" apply "${SEEDABLE_PATCH}"
  test "$(git -C "${SEEDABLE_DIR}" diff --name-only | sort | tr '\n' ' ')" = "src/FLEXPART.f90 src/random_mod.f90 "
  # Now build inside Docker
  log_info "Building seedable oracle in Docker..."
  docker compose -f "${FORTRAN_COMPOSE_FILE}" run --rm flexpart-fortran bash -c "
    set -euo pipefail
    cd /workspace/flexpart-gpu/target/flexpart-seedable/src
    FC=gfortran make -f makefile_gfortran eta=no arch=x86-64 -j4 2>&1 | tail -3
    test -x FLEXPART
    rm -f gitversion.txt
  "
  if [ ! -f "${SEEDABLE_DIR}/src/FLEXPART" ]; then
    log_error "Seedable oracle executable missing after build: ${SEEDABLE_DIR}/src/FLEXPART"
    return 1
  fi
  # The pristine checkout must be untouched by the seedable build; the hook
  # must exist only in the seedable copy.
  if grep -q "validation_seed_offset" "${FLEXPART_DIR}/src/random_mod.f90" \
    || grep -q "validation_seed_offset" "${FLEXPART_DIR}/src/FLEXPART.f90"; then
    log_error "Pristine oracle sources carry validation seed handling; refusing to continue"
    return 1
  fi
  grep -q "validation_seed_offset" "${SEEDABLE_DIR}/src/random_mod.f90" || {
    log_error "Seedable copy lacks the validation seed handling"; return 1; }
  grep -q "validation_seed_offset" "${SEEDABLE_DIR}/src/FLEXPART.f90" || {
    log_error "Seedable copy lacks the validation seed handling"; return 1; }
  if [ "$(git -C "${SEEDABLE_DIR}" diff --name-only | sort | tr '\n' ' ')" != \
    "src/FLEXPART.f90 src/random_mod.f90 " ]; then
    log_error "Seedable copy differs from pristine by more than the versioned patch"
    return 1
  fi
  restore_oracle_checkout
  PRISTINE_EXE_SHA="$("${HOST_PYTHON}" -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "${FLEXPART_DIR}/src/FLEXPART")"
  SEEDABLE_EXE_SHA="$("${HOST_PYTHON}" -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "${SEEDABLE_DIR}/src/FLEXPART")"
  SEEDABLE_PATCH_SHA="$("${HOST_PYTHON}" -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "${SEEDABLE_PATCH}")"
  SEEDABLE_IMAGE_ID="$(docker image inspect flexpart-fortran:latest --format '{{.Id}}')"
  SEEDABLE_COMPILER="$(docker run --rm flexpart-fortran:latest gfortran --version | head -1)"
  SEEDABLE_MAKEFILE_SHA="$("${HOST_PYTHON}" -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "${FLEXPART_DIR}/src/makefile_gfortran")"
  if [ "${#PRISTINE_EXE_SHA}" != 64 ] || [ "${#SEEDABLE_EXE_SHA}" != 64 ] \
    || [ "${#SEEDABLE_PATCH_SHA}" != 64 ] || [ -z "${SEEDABLE_IMAGE_ID}" ] \
    || [ -z "${SEEDABLE_COMPILER}" ] || [ "${#SEEDABLE_MAKEFILE_SHA}" != 64 ]; then
    log_error "Could not record seedable build provenance"
    return 1
  fi
  if [ "${SEEDABLE_EXE_SHA}" = "${PRISTINE_EXE_SHA}" ]; then
    log_error "Seedable executable is identical to the pristine executable"
    return 1
  fi
  log_info "Pristine executable SHA-256: ${PRISTINE_EXE_SHA}"
  log_info "Seedable executable SHA-256: ${SEEDABLE_EXE_SHA}"
  log_info "Validation patch SHA-256: ${SEEDABLE_PATCH_SHA}"
}

# Issue #50: prove invalid seeds fail instead of silently falling back. Each
# attempt must exit non-zero with the actionable Fortran error fragment.
oracle_seedable_smoke_one() {
  local rundir="$1"
  local seed="$2"
  local fragment="$3"
  local log="$4"
  local rc=0
  set +e
  docker compose -f "${FORTRAN_COMPOSE_FILE}" run --rm \
    -e "FLEXPART_VALIDATION_SEED=${seed}" \
    flexpart-fortran bash -c "
    set -euo pipefail
    cd //workspace/target/corpus/fortran_run_seedable/$(basename "${rundir}") && /workspace/flexpart-gpu/target/flexpart-seedable/src/FLEXPART
  " > "${log}" 2>&1
  rc=$?
  set -e
  if [ "${rc}" -eq 0 ]; then
    log_error "Invalid seed '${seed}' was accepted (exit 0); silent fallback suspected"
    return 1
  fi
  if ! grep -q "FLEXPART_VALIDATION_SEED" "${log}" || ! grep -q "${fragment}" "${log}"; then
    log_error "Invalid seed '${seed}' failed without the actionable error fragment; see ${log}"
    return 1
  fi
  log_info "Invalid seed '${seed}' rejected (exit ${rc}): ${fragment}"
}

oracle_seedable_smoke() {
  local case="$1"
  local smoke_rundir="${SEEDABLE_RUN_ROOT}/smoke_invalid_seed"
  oracle_prepare_rep_rundir "${case}" "${smoke_rundir}"
  mkdir -p "${SEEDABLE_OUT_DIR}/smoke"
  oracle_seedable_smoke_one "${smoke_rundir}" "0" "out of supported range" \
    "${SEEDABLE_OUT_DIR}/smoke/attempt_0.log"
  oracle_seedable_smoke_one "${smoke_rundir}" "1000000001" "out of supported range" \
    "${SEEDABLE_OUT_DIR}/smoke/attempt_out_of_range.log"
  oracle_seedable_smoke_one "${smoke_rundir}" "abc" "canonical decimal identity" \
    "${SEEDABLE_OUT_DIR}/smoke/attempt_noncanonical.log"
  # P2: test non-canonical spellings that must be rejected by Fortran parser
  oracle_seedable_smoke_one "${smoke_rundir}" "01" "must not have leading zeros" \
    "${SEEDABLE_OUT_DIR}/smoke/attempt_leading_zero.log"
  oracle_seedable_smoke_one "${smoke_rundir}" " 1" "canonical decimal identity" \
    "${SEEDABLE_OUT_DIR}/smoke/attempt_leading_space.log"
  oracle_seedable_smoke_one "${smoke_rundir}" "1 " "canonical decimal identity" \
    "${SEEDABLE_OUT_DIR}/smoke/attempt_trailing_space.log"
  "${HOST_PYTHON}" - "${SEEDABLE_OUT_DIR}/smoke" <<'PYEOF'
import json
import sys
from pathlib import Path
smoke = Path(sys.argv[1])
attempts = []
for name, env_value, fragment in (
        ("attempt_0.log", "0", "out of supported range"),
        ("attempt_out_of_range.log", "1000000001", "out of supported range"),
        ("attempt_noncanonical.log", "abc", "canonical decimal identity"),
        ("attempt_leading_zero.log", "01", "must not have leading zeros"),
        ("attempt_leading_space.log", " 1", "canonical decimal identity"),
        ("attempt_trailing_space.log", "1 ", "canonical decimal identity")):
    log = (smoke / name).read_text(encoding="utf-8", errors="replace")
    if "FLEXPART_VALIDATION_SEED" not in log or fragment not in log:
        raise SystemExit(f"smoke log {name} lacks the actionable error fragment")
    attempts.append({"env_value": env_value, "rejected": True,
                     "error_fragment": fragment,
                     "log_excerpt": log.strip().splitlines()[-1][:300]})
(smoke / "smoke.json").write_text(
    json.dumps({"all_rejected": True, "attempts": attempts}, indent=2) + "\n",
    encoding="utf-8")
print(f"Seed enforcement smoke: {smoke / 'smoke.json'}")
PYEOF
}

# Issue #50: run one seedable repetition. Mirrors oracle_run_one_repetition
# (#49 pattern) for the distinct seedable instrument: same frozen runtime
# guard, same pre-invocation input proof, plus the canonical identity record.
# Arguments: case, label (identity or "default"), rep (rep_XX), seed (empty = default mode).
oracle_seedable_run_one() {
  local case="$1"
  local label="$2"
  local rep="$3"
  local seed="$4"
  local rundir="${SEEDABLE_RUN_ROOT}/${label}_${rep}"
  local repdir="${SEEDABLE_OUT_DIR}/${label}/${rep}"
  local container_rundir="//workspace/target/corpus/fortran_run_seedable/$(basename "${rundir}")"
  local seedable_exe_container="/workspace/flexpart-gpu/target/flexpart-seedable/src/FLEXPART"
  rm -rf "${repdir}"
  mkdir -p "${repdir}/raw"
  printf '%s' "${SEEDABLE_EXE_SHA}" > "${repdir}/oracle_executable.sha256"
  "${HOST_PYTHON}" - "${rundir}" "${PROJECT_ROOT}/target/corpus/meteo/${case}" "${repdir}/consumed_inputs.json" <<'PYEOF'
import hashlib
import json
import sys
from pathlib import Path
rundir, meteodir, output = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()
options = rundir / "options"
consumed = {"options": {}, "meteo": {}}
for path in sorted(p for p in options.rglob("*") if p.is_file()):
    consumed["options"][str(path.relative_to(rundir)).replace("\\", "/")] = digest(path)
for required in ("options/COMMAND", "options/RELEASES", "options/OUTGRID"):
    if required not in consumed["options"]:
        raise SystemExit(f"prepared run directory lacks {required}")
consumed["pathnames_sha256"] = digest(rundir / "pathnames")
consumed["pathnames_text"] = (rundir / "pathnames").read_text(encoding="utf-8")
if not (meteodir / "AVAILABLE").is_file():
    raise SystemExit(f"shared meteorology lacks AVAILABLE: {meteodir}")
for path in sorted(p for p in meteodir.rglob("*") if p.is_file()):
    consumed["meteo"][str(path.relative_to(meteodir)).replace("\\", "/")] = digest(path)
Path(output).write_text(json.dumps(consumed, indent=2) + "\n", encoding="utf-8")
print(f"Consumed inputs: {output}")
PYEOF
  # The identity record doubles as host-side seed validation: an invalid seed
  # aborts here, before any container run.
  SEEDABLE_RECORD_SEED="${seed}" "${HOST_PYTHON}" - "${PROJECT_ROOT}" "${case}" \
    "${SEEDABLE_EXE_SHA}" "${SEEDABLE_PATCH_SHA}" "${repdir}/stochastic_identity.json" <<'PYEOF'
import json
import os
import sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1]) / "scripts" / "corpus"))
from oracle_stochastic_identity import SEEDABLE_ORACLE, build_identity_record
project, case, exe_sha, patch_sha, output = sys.argv[1:6]
seed = os.environ.get("SEEDABLE_RECORD_SEED") or None
record = build_identity_record(
    requested_env_value=seed, oracle_kind=SEEDABLE_ORACLE,
    executable_sha256=exe_sha, patch_sha256=patch_sha, case=case,
    execution_profile={"id": "flexpart-11.1-single-thread", "version": 1})
Path(output).write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
print(f"Stochastic identity: {output}")
PYEOF
  local seed_prefix=""
  if [ -n "${seed}" ]; then
    seed_prefix="FLEXPART_VALIDATION_SEED=${seed} "
  fi
  docker compose -f "${FORTRAN_COMPOSE_FILE}" run --rm flexpart-fortran bash -c "
    set -euo pipefail
    python3 /workspace/flexpart-gpu/scripts/write_oracle_run_manifest.py check-runtime-profile \
      --oracle-manifest /workspace/flexpart-gpu/reference/flexpart-11.1.json \
      > /workspace/target/corpus/oracle_seedable/${label}/${rep}/runtime_profile.json
    cd ${container_rundir} && ${seed_prefix}${seedable_exe_container}
  " 2>&1 | tee "${repdir}/fortran.log"
  if ! grep -q "CONGRATULATIONS" "${repdir}/fortran.log"; then
    log_error "Seedable repetition failed for ${label} ${rep}; see ${repdir}/fortran.log"
    return 1
  fi
  cp "${rundir}/output/header" "${rundir}/output/dates" "${repdir}/raw/"
  cp "${rundir}"/output/grid_conc_* "${repdir}/raw/"
  for partposit in "${rundir}"/output/partposit_*; do
    [ -e "${partposit}" ] || continue
    cp "${partposit}" "${repdir}/raw/"
  done
  cp "${PROJECT_ROOT}/fixtures/corpus/fortran/${case}/COMMAND" "${PROJECT_ROOT}/fixtures/corpus/fortran/${case}/RELEASES" "${PROJECT_ROOT}/fixtures/corpus/fortran/${case}/OUTGRID" "${repdir}/"
  "${HOST_PYTHON}" "${PROJECT_ROOT}/scripts/corpus/decode_oracle_output.py" \
    --raw-dir "${repdir}/raw" \
    --releases "${repdir}/RELEASES" \
    --output "${repdir}/oracle_summary.json"
}

oracle_seedable_write_experiment() {
  local experiment_id="$1"
  "${HOST_PYTHON}" - "${PROJECT_ROOT}/reference/flexpart-11.1.json" "${experiment_id}" \
    "${SEEDABLE_EXE_SHA}" "${PRISTINE_EXE_SHA}" "${SEEDABLE_PATCH_SHA}" \
    "${SEEDABLE_IMAGE_ID}" "${SEEDABLE_COMPILER}" "${SEEDABLE_MAKEFILE_SHA}" \
    "${SEEDABLE_OUT_DIR}/experiment.json" "${SEEDABLE_OUT_DIR}/smoke/smoke.json" <<'PYEOF'
import datetime
import json
import sys
(manifest_path, experiment_id, seedable_sha, pristine_sha, patch_sha,
 image_id, compiler, makefile_sha, output, smoke_path) = sys.argv[1:11]
reference = json.load(open(manifest_path, encoding="utf-8"))
profile = reference["execution_profile"]
smoke = json.load(open(smoke_path, encoding="utf-8"))
repetitions = {"default": 1}
for identity in (1, 2, 3, 4, 5, 6, 7, 8, 9, 10):
    repetitions[str(identity)] = 5 if identity == 3 else 1
experiment = {
    "execution_profile": {"id": profile["id"], "version": profile["version"]},
    "experiment_id": experiment_id,
    "case": "WIND-UNI-002",
    "oracle_kind": "seedable-validation-oracle",
    "patch_sha256": patch_sha,
    "oracle_pinned_commit": reference["pinned_commit"],
    "oracle_executable_sha256": seedable_sha,
    "pristine_executable_sha256": pristine_sha,
    "experiment_started_utc": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "docker_image": profile["docker"]["image"],
    "docker_image_id": image_id,
    "compiler": compiler,
    "make_arguments": profile["build"]["make_arguments"],
    "makefile_sha256": makefile_sha,
    "seed_enforcement_smoke": smoke,
    "repetitions": repetitions,
}
open(output, "w", encoding="utf-8").write(json.dumps(experiment, indent=2) + "\n")
print(f"Experiment record: {output}")
PYEOF
}

step_oracle_seed_identities() {
  local case="${1:-${SEEDABLE_CASE}}"
  if [ "${case}" != "${SEEDABLE_CASE}" ]; then
    log_error "Issue #50 evidence is prescribed for ${SEEDABLE_CASE}; got ${case}"
    return 1
  fi
  if [ ! -f "${REPEAT_DIR}/${case}/experiment.json" ]; then
    log_error "Missing pristine #49 baseline for ${case}; run first:"
    log_error "  scripts/run-corpus.sh oracle-repeatability ${case} 5 --reference historical --version 11.1"
    return 1
  fi
  mkdir -p "${SEEDABLE_OUT_DIR}" "${SEEDABLE_RUN_ROOT}"
  oracle_seedable_setup
  EXPERIMENT_ID="$("${HOST_PYTHON}" -c 'import uuid; print(uuid.uuid4())')"
  case "${EXPERIMENT_ID}" in
    ????????-????-????-????-????????????) ;;
    *) log_error "Could not generate an experiment ID"; return 1 ;;
  esac
  log_info "Seedable experiment ID: ${EXPERIMENT_ID}"
  rm -rf "${SEEDABLE_OUT_DIR}"
  mkdir -p "${SEEDABLE_OUT_DIR}"
  oracle_generate_meteo_once "${case}"
  log_step "Seed enforcement smoke (invalid seeds must fail, never fall back)"
  oracle_seedable_smoke "${case}"
  oracle_seedable_write_experiment "${EXPERIMENT_ID}"
  log_step "Seedable default mode (no requested seed)"
  oracle_prepare_rep_rundir "${case}" "${SEEDABLE_RUN_ROOT}/default_rep_01"
  oracle_seedable_run_one "${case}" "default" "rep_01" ""
  log_step "Seedable requested identities ${SEEDABLE_IDENTITIES}"
  for identity in ${SEEDABLE_IDENTITIES}; do
    oracle_prepare_rep_rundir "${case}" "${SEEDABLE_RUN_ROOT}/${identity}_rep_01"
    oracle_seedable_run_one "${case}" "${identity}" "rep_01" "${identity}"
  done
  log_step "Seedable same-seed repeatability (identity ${SEEDABLE_REPEAT_IDENTITY} x${SEEDABLE_REPEAT_REPS})"
  for i in $(seq 2 "${SEEDABLE_REPEAT_REPS}"); do
    rep="$(printf 'rep_%02d' "${i}")"
    oracle_prepare_rep_rundir "${case}" "${SEEDABLE_RUN_ROOT}/${SEEDABLE_REPEAT_IDENTITY}_${rep}"
    oracle_seedable_run_one "${case}" "${SEEDABLE_REPEAT_IDENTITY}" "${rep}" "${SEEDABLE_REPEAT_IDENTITY}"
  done
  require_pinned_fortran
  restore_oracle_checkout
  log_step "Seedable stochastic identity comparison"
  "${HOST_PYTHON}" "${PROJECT_ROOT}/scripts/corpus/compare_oracle_seed_identities.py" \
    --seedable-dir "${SEEDABLE_OUT_DIR}" \
    --pristine-repeat-dir "${REPEAT_DIR}" \
    --output "${SEEDABLE_REPORT}" \
    --oracle-manifest "${PROJECT_ROOT}/reference/flexpart-11.1.json" \
    --identity-contract "${SEEDABLE_CONTRACT}" \
    --pristine-checkout "${FLEXPART_DIR}" \
    --pristine-exe "${FLEXPART_DIR}/src/FLEXPART" \
    --seedable-checkout "${SEEDABLE_DIR}" \
    --seedable-exe "${SEEDABLE_DIR}/src/FLEXPART" \
    --meteo-dir "${PROJECT_ROOT}/target/corpus/meteo" \
    --fixtures-dir "${PROJECT_ROOT}/fixtures/corpus/fortran" \
    --repo-root "${PROJECT_ROOT}"
  log_info "Seedable evidence under ${SEEDABLE_OUT_DIR}/ and ${SEEDABLE_REPORT}"
}

step_candidate() {
  local case="${1:-all}"
  local seeds="${2:-10}"
  log_step "Candidate corpus run (case=${case}, seeds=${seeds})"
  if [ "${case}" = "all" ]; then
    rm -rf "${CANDIDATE_DIR}"
    mkdir -p "${CANDIDATE_DIR}"
    cargo run --release --bin corpus-run -- --all --seeds "${seeds}" --out-dir "${CANDIDATE_DIR}"
  else
    require_synthetic_case "${case}"
    rm -rf "${CANDIDATE_DIR:?}/${case}"
    mkdir -p "${CANDIDATE_DIR}"
    if [ "${case}" = "ADV-ANA-001" ]; then
      cargo run --release --bin corpus-run -- --case "${case}" --seeds 1 --out-dir "${CANDIDATE_DIR}"
    elif [ "${case}" = "REPEAT-009" ]; then
      cargo run --release --bin corpus-run -- --case "${case}" --seeds 2 --out-dir "${CANDIDATE_DIR}"
    else
      cargo run --release --bin corpus-run -- --case "${case}" --seeds "${seeds}" --out-dir "${CANDIDATE_DIR}"
    fi
  fi
}

step_oracle_case() {
  local case="$1" run_root="${2:-}" build_status="${3:-}" fixture_case="$1"
  local -a seed_arguments=("${@:4}")
  if [[ "${case}" == *-FP112 ]]; then fixture_case="${case%-FP112}"; fi
  local fixture="${PROJECT_ROOT}/fixtures/corpus/fortran/${fixture_case}"
  local rundir="${PROJECT_ROOT}/target/corpus/fortran_run/${case}"
  local meteodir="${PROJECT_ROOT}/target/corpus/meteo/${case}"
  local oracledir="${ORACLE_DIR}/${case}"
  if [ -n "${run_root}" ]; then
    rundir="${run_root}/fortran_run/${case}"
    oracledir="${run_root}/oracle/${case}"
  fi
  log_step "Oracle run ${case}"
  if [ ! -d "${fixture}" ]; then
    log_error "Missing oracle fixture: ${fixture}"
    return 1
  fi
  if [ -z "${run_root}" ]; then
    rm -rf "${rundir}" "${meteodir}" "${oracledir}"
    mkdir -p "${meteodir}"
  fi
  mkdir -p "${rundir}/options/SPECIES" "${rundir}/output" "${oracledir}/raw"
  cp "${fixture}/COMMAND" "${rundir}/options/COMMAND"
  cp "${fixture}/RELEASES" "${rundir}/options/RELEASES"
  cp "${fixture}/OUTGRID" "${rundir}/options/OUTGRID"
  cp "${fixture}/AGECLASSES" "${rundir}/options/AGECLASSES"
  cp "${fixture}/RECEPTORS" "${rundir}/options/RECEPTORS"
  cp "${fixture}"/SPECIES/SPECIES_* "${rundir}/options/SPECIES/"
  local name
  for name in IGBP_int1.dat sfcdata.t sfcdepo.t PARTOPTIONS; do
    if [ -n "${run_root}" ]; then
      cp "${FLEXPART_DIR}/options/${name}" "${rundir}/options/"
    else
      cp "${FLEXPART_DIR}/options/${name}" "${rundir}/options/" 2>/dev/null || true
    fi
  done
  if [ -n "${run_root}" ]; then
    cat > "${rundir}/pathnames" <<'PATHEOF'
./options/
./output/
/oracle-meteo/
/oracle-meteo/AVAILABLE
============================================
PATHEOF
    "${HOST_PYTHON}" "${PROJECT_ROOT}/scripts/write_oracle_run_manifest.py" qualified-corpus \
      --case "${case}" --fixture-case "${fixture_case}" --run-directory "${rundir}" --evidence "${oracledir}" \
      --build-status "${build_status}" --oracle-checkout "${FLEXPART_DIR}" "${seed_arguments[@]}"
    return
  fi
  # Synthetic meteorology from the single generator path. Flags come from the
  # versioned METEO_ARGS.txt written by generate_fortran_fixtures.py (derived
  # from the case JSON), so no wind/surface value is duplicated in this script.
  # target/corpus is bind-mounted as /workspace/corpus (see
  # docker/docker-compose.fortran.yml); without that mount the GRIB files
  # would disappear with the container.
  log_info "Meteo args: $(cat "${fixture}/METEO_ARGS.txt")"
  # METEO_ARGS.txt is read from the host fixture path (command substitution
  # runs on the host). Bare container paths use a double leading slash so
  # MSYS2/Git Bash on Windows leaves them untouched (POSIX collapses // to /
  # inside the Linux container); single-slash absolute args would be
  # rewritten to a Windows MSYS root and break the container command.
  # shellcheck disable=SC2086
  docker compose -f "${FORTRAN_COMPOSE_FILE}" run --rm flexpart-fortran \
    python3 //workspace/flexpart-gpu/scripts/generate_synthetic_grib.py \
    --output-dir "//workspace/target/corpus/meteo/${case}" \
    $(cat "${fixture}/METEO_ARGS.txt")
  test -f "${meteodir}/AVAILABLE"
  # pathnames entries are relative to the run directory
  # target/corpus/fortran_run/<case>, so the per-case meteorology at
  # target/corpus/meteo/<case> is ../../meteo/<case>.
  cat > "${rundir}/pathnames" <<PATHEOF
./options/
./output/
../../meteo/${case}/
../../meteo/${case}/AVAILABLE
============================================
PATHEOF
  # The meteo bind-mount layout mirrors scripts/compare-fortran.sh validate.
  log_info "Running pinned oracle for ${case}..."
  docker compose -f "${FORTRAN_COMPOSE_FILE}" run --rm flexpart-fortran bash -c "
    set -euo pipefail
    python3 /workspace/flexpart-gpu/scripts/write_oracle_run_manifest.py check-runtime-profile \
      --oracle-manifest /workspace/flexpart-gpu/reference/flexpart-11.1.json \
      > /workspace/target/corpus/oracle/${case}/runtime_profile.json
    cd /workspace/target/corpus/fortran_run/${case} && /workspace/flexpart/src/FLEXPART
  " 2>&1 | tee "${oracledir}/fortran.log"
  if ! grep -q "CONGRATULATIONS" "${oracledir}/fortran.log"; then
    log_error "Oracle run failed for ${case}; see ${oracledir}/fortran.log"
    return 1
  fi
  # Preserve the raw oracle outputs inside the hashed oracle directory:
  # header, dates and every grid_conc_* slice, plus any partposit dumps.
  # FLEXPART 11.1 writes binary concentration output only; per-particle
  # partposit dumps are NetCDF-only in v11.1, so grid_conc_* is required
  # while partposit_* is optional.
  cp "${rundir}/output/header" "${rundir}/output/dates" "${oracledir}/raw/"
  cp "${rundir}"/output/grid_conc_* "${oracledir}/raw/"
  for partposit in "${rundir}"/output/partposit_*; do
    [ -e "${partposit}" ] || continue
    cp "${partposit}" "${oracledir}/raw/"
  done
  cp "${fixture}/COMMAND" "${fixture}/RELEASES" "${fixture}/OUTGRID" "${oracledir}/"
  # Decode the raw outputs into the machine-readable summary consumed by
  # compare_corpus.py. Fails when required artifacts are absent.
  "${HOST_PYTHON}" "${PROJECT_ROOT}/scripts/corpus/decode_oracle_output.py" \
    --raw-dir "${oracledir}/raw" \
    --releases "${oracledir}/RELEASES" \
    --output "${oracledir}/oracle_summary.json"
  log_info "Oracle output for ${case} under ${oracledir}/"
}

is_historical_selection() {
  [ "$#" -eq 4 ] && [ "$1" = "--reference" ] && [ "$2" = "historical" ] \
    && [ "$3" = "--version" ] && [ "$4" = "11.1" ]
}

# Subcommands of the frozen 11.1 layout under target/corpus/oracle never run by
# default: without the explicit selection they would report 11.1 as current.
require_historical_selection() {
  local command="$1"
  shift
  if ! is_historical_selection "$@"; then
    log_error "'${command}' belongs to the FLEXPART 11.1 replay; add --reference historical --version 11.1"
    log_error "For the active reference use: python scripts/agent_validation.py --check comparison"
    return 2
  fi
  "${HOST_PYTHON}" "${PROJECT_ROOT}/scripts/oracle_reference.py" historical --version 11.1 >/dev/null
  # Compose defaults to the active toolchain; the replay builds its own image.
  export FLEXPART_ORACLE_IMAGE_ID="flexpart-fortran:latest"
}

step_oracle_selected() {
  local case="$1"
  shift
  if [ "${1:-}" = "--reference" ] && [ "${2:-}" = "historical" ]; then
    require_historical_selection oracle "$@"
    step_oracle "${case}"
    return
  fi
  if [ "${1:-}" = "--reference" ]; then
    if [ "${2:-}" != "target" ] && [ "${2:-}" != "active" ]; then
      log_error "Usage: $0 oracle [CASE] [--reference target] [--environment ID] | --reference historical --version 11.1"
      return 2
    fi
    shift 2
  fi
  local environment=""
  if [ "${1:-}" = "--environment" ]; then
    if [ "$#" -lt 2 ] || [ -z "$2" ]; then
      log_error "--environment requires one ID"
      return 2
    fi
    environment="$2"
    shift 2
  fi
  local -a seed_arguments=()
  if [ "$#" -gt 0 ]; then
    if [ "$#" -eq 2 ] && [ "$1" = "--seedable-mode" ] && [ "$2" = "default" ]; then
      seed_arguments=("$@")
    elif [ "$#" -eq 3 ] && [ "$1" = "--seedable-mode" ] && { [ "$2" = "identity" ] || [ "$2" = "reject" ]; }; then
      seed_arguments=("$1" "$2" "--seed=$3")
    else
      log_error "Invalid explicit seedable mode/identity"
      return 2
    fi
  fi
  if [ "${case}" = "all" ]; then
    log_error "Name one case; the qualified runner executes each case in its own evidence directory"
    return 2
  fi
  require_synthetic_case "${case%-FP112}"
  if [ "${case}" = "REPEAT-009" ]; then
    log_error "REPEAT-009 has no pinned oracle counterpart"
    return 1
  fi
  local selection version source run_root corpus_root
  # No environment selects the active one; the resolved name labels all evidence.
  selection="$("${HOST_PYTHON}" "${PROJECT_ROOT}/scripts/oracle_reference.py" execution ${environment:+--environment "${environment}"})"
  version="$("${HOST_PYTHON}" -c 'import json,sys; print(json.loads(sys.argv[1])["version"])' "${selection}")"
  environment="$("${HOST_PYTHON}" -c 'import json,sys; print(json.loads(sys.argv[1]).get("environment", ""))' "${selection}")"
  local -a checkout=() clean=() environment_arguments=()
  if [ -n "${environment}" ]; then environment_arguments=(--environment "${environment}"); fi
  if [ -n "${ORACLE_CHECKOUT_OVERRIDE}" ]; then checkout=(--oracle-checkout "${ORACLE_CHECKOUT_OVERRIDE}"); fi
  if [ "${ORACLE_REBUILD}" = "1" ]; then clean=(--clean); fi
  source="$("${HOST_PYTHON}" "${PROJECT_ROOT}/scripts/oracle_release_build.py" fetch-release "${checkout[@]}")"
  FLEXPART_DIR="$("${HOST_PYTHON}" -c 'import json,sys; from pathlib import Path; print(Path(json.loads(sys.argv[1])["checkout"]).as_posix())' "${source}")"
  corpus_root="${PROJECT_ROOT}/target/corpus"
  if [ -n "${FLEXPART_DATA_ROOT:-}" ]; then
    corpus_root="$("${HOST_PYTHON}" -c 'from pathlib import Path; import sys; print((Path(sys.argv[1]) / "Target/corpus").as_posix())' "${FLEXPART_DATA_ROOT}")"
  fi
  if [ "${#seed_arguments[@]}" -gt 0 ]; then version="${version}-seedable"; fi
  if [ -n "${environment}" ]; then version="${version}-${environment}"; fi
  mkdir -p "${corpus_root}/oracle-releases/${version}"
  run_root="$(mktemp -d "${corpus_root}/oracle-releases/${version}/run.XXXXXXXX")"
  log_info "Oracle execution evidence: ${run_root}"
  local status="${run_root}/build-status.json"
  "${HOST_PYTHON}" "${PROJECT_ROOT}/scripts/oracle_ci_images.py" fortran --reference target \
    --environment "${environment:-jammy-eccodes-2.24.2}" --checkout "${FLEXPART_DIR}" \
    --status-output "${status}" "${clean[@]}"
  step_oracle_case "${case}" "${run_root}" "${status}" "${seed_arguments[@]}" "${environment_arguments[@]}"
}

step_oracle() {
  local case="${1:-all}"
  if [ "${case}" != "all" ]; then
    require_synthetic_case "${case}"
    if [ "${case}" = "REPEAT-009" ]; then
      log_error "REPEAT-009 has no pinned oracle counterpart"
      return 1
    fi
  fi
  oracle_prepare_cached
  if [ "${case}" = "all" ]; then
    rm -rf "${ORACLE_DIR}"
  fi
  mkdir -p "${ORACLE_DIR}"
  if [ "${case}" = "all" ]; then
    for c in ${SYNTHETIC_CASES}; do
      if [ "${c}" = "REPEAT-009" ]; then
        log_info "Skipping oracle for REPEAT-009 (no oracle seed control; see docs/corpus-matrix.md)"
        continue
      fi
      step_oracle_case "${c}"
    done
  else
    step_oracle_case "${case}"
  fi
}

step_compare() {
  log_step "Corpus comparison"
  mkdir -p "$(dirname "${REPORT}")"
  # Input equality is asserted before any output is compared: unequal
  # release/grid inputs must fail here, never surface as model differences.
  "${HOST_PYTHON}" "${PROJECT_ROOT}/scripts/corpus/audit_corpus_inputs.py" \
    --fixtures "${PROJECT_ROOT}/fixtures/corpus" \
    --candidate-dir "${CANDIDATE_DIR}" \
    --oracle-dir "${ORACLE_DIR}"
  "${HOST_PYTHON}" "${PROJECT_ROOT}/scripts/corpus/compare_corpus.py" \
    --candidate-dir "${CANDIDATE_DIR}" \
    --oracle-dir "${ORACLE_DIR}" \
    --output "${REPORT}"
}

step_manifest() {
  log_step "Corpus provenance manifest"
  require_pinned_fortran
  local candidate_exe="${PROJECT_ROOT}/target/release/corpus-run"
  if [ "${OS:-}" = "Windows_NT" ]; then
    candidate_exe="${candidate_exe}.exe"
  fi
  "${HOST_PYTHON}" "${PROJECT_ROOT}/scripts/corpus/write_corpus_manifest.py" \
    --output "${MANIFEST}" \
    --corpus-index "${CORPUS_INDEX}" \
    --oracle-manifest "${PROJECT_ROOT}/reference/flexpart-11.1.json" \
    --oracle-checkout "${FLEXPART_DIR}" \
    --candidate-checkout "${PROJECT_ROOT}" \
    --candidate-dir "${CANDIDATE_DIR}" \
    --oracle-dir "${ORACLE_DIR}" \
    --report "${REPORT}" \
    --cases-dir "${PROJECT_ROOT}/fixtures/corpus/cases" \
    --fortran-fixtures "${PROJECT_ROOT}/fixtures/corpus/fortran" \
    --thresholds "${PROJECT_ROOT}/fixtures/corpus/thresholds.json" \
    --meteo-dir "${PROJECT_ROOT}/target/corpus/meteo" \
    --candidate-exe "${candidate_exe}" \
    --oracle-exe "${FLEXPART_DIR}/src/FLEXPART"
}

step_audit() {
  log_step "Corpus audit (no simulations)"
  require_pinned_fortran
  "${HOST_PYTHON}" "${PROJECT_ROOT}/scripts/corpus/generate_fortran_fixtures.py" --flexpart-dir "${FLEXPART_DIR}" >/dev/null
  if [ -n "$(git -C "${PROJECT_ROOT}" status --porcelain -- fixtures/corpus/fortran/)" ]; then
    log_error "Generated Fortran fixtures differ from checked-in version; run the generator and commit the result"
    return 1
  fi
  "${HOST_PYTHON}" "${PROJECT_ROOT}/scripts/corpus/audit_corpus_inputs.py" \
    --fixtures "${PROJECT_ROOT}/fixtures/corpus"
  "${HOST_PYTHON}" -c "import json; d=json.load(open('${CORPUS_INDEX}')); assert d['version']==1; print(f\"corpus v{d['version']}: {len(d['cases'])} cases indexed\")"
  log_info "INPUT_EQUIVALENCE_NOT_DEMONSTRATED remains in force for ETEX mini (see fixtures/etex/mini/README.md)"
  log_info "Audit OK"
}

CMD="${1:-all}"
if [ "$#" -gt 0 ]; then shift; fi

case "${CMD}" in
  candidate)
    # Allow: scripts/run-corpus.sh candidate WIND-UNI-002 --seeds 2
    CASE="${1:-all}"
    SEEDS="${2:-10}"
    if [ "${CASE}" = "--seeds" ]; then CASE="all"; elif [ "${SEEDS}" = "--seeds" ]; then SEEDS="${3:-10}"; fi
    step_candidate "${CASE}" "${SEEDS}"
    ;;
  oracle)
    CASE="ADV-ANA-001"
    if [ "$#" -gt 0 ] && [[ "$1" != --* ]]; then CASE="$1"; shift; fi
    step_oracle_selected "${CASE}" "$@"
    ;;
  oracle-repeatability)
    CASE="all"; REPS="${REPEAT_MINIMUM}"
    if [ "$#" -gt 0 ] && [[ "$1" != --* ]]; then CASE="$1"; shift; fi
    if [ "$#" -gt 0 ] && [[ "$1" != --* ]]; then REPS="$1"; shift; fi
    require_historical_selection "${CMD}" "$@"
    step_oracle_repeatability "${CASE}" "${REPS}"
    ;;
  oracle-seed-identities)
    CASE="${SEEDABLE_CASE}"
    if [ "$#" -gt 0 ] && [[ "$1" != --* ]]; then CASE="$1"; shift; fi
    require_historical_selection "${CMD}" "$@"
    step_oracle_seed_identities "${CASE}"
    ;;
  compare|manifest|audit)
    require_historical_selection "${CMD}" "$@"
    "step_${CMD}"
    ;;
  all)
    if [ "$#" -eq 0 ]; then
      exec "${HOST_PYTHON}" "${PROJECT_ROOT}/scripts/agent_validation.py" --check comparison
    fi
    SEEDS=10
    if [ "$1" = "--seeds" ]; then SEEDS="${2:?--seeds requires a number}"; shift 2; fi
    require_historical_selection "${CMD}" "$@"
    if ! command -v docker >/dev/null 2>&1; then
      log_error "Docker is required for the paired oracle workflow; use 'candidate' for a candidate-only run"
      exit 1
    fi
    if [ ! -d "${FLEXPART_DIR}/src" ]; then
      log_error "Fortran checkout not found at ${FLEXPART_DIR}; use 'candidate' for a candidate-only run"
      exit 1
    fi
    step_candidate "all" "${SEEDS}"
    step_oracle "all"
    step_compare
    step_manifest
    ;;
  *) echo "Usage: $0 [candidate|oracle|oracle-repeatability|oracle-seed-identities|compare|manifest|audit|all] [CASE] [--seeds N]"; exit 2 ;;
esac
