#!/usr/bin/env bash
set -euo pipefail
# ===========================================================================
# Corpus runner.
#
# Usage:
#   scripts/run-corpus.sh candidate [CASE] [--seeds N]
#       Run the WGSL candidate for one case (default: all implemented synthetic
#       cases) with N Philox seeds (default 10). Writes raw per-seed outputs
#       under target/corpus/candidate/<CASE>/seed_*.json.
#       Every case runs in its own corpus-run process (#409).
#   scripts/run-corpus.sh oracle [CASE] [--seedable-mode default|identity N|reject N]
#       Fetch, build and run the pinned FLEXPART reference in its locked image
#       for one case (default: ADV-ANA-001). Every run writes a new evidence
#       directory below target/corpus/oracle-releases/. The seedable modes use
#       the qualified validation instrument (docs/oracle-stochastic-identity-11.2.md).
#   scripts/run-corpus.sh oracle ETEX-MINI-013-FP112 [--jobs N]
#       Generate the original-only ETEX reference (scripts/run-etex.sh oracle).
#       Its runs and identities are fixed by the seed contract (#363).
#   scripts/run-corpus.sh all
#       Paired ADV-ANA-001 comparison with the retained original
#       (scripts/agent_validation.py --check comparison).
#
# FLEXPART_DIR may name a pristine pinned checkout; ORACLE_REBUILD=1 recompiles
# the original and compares it with the retained build. Set FLEXPART_GPU_SOFTWARE=1
# on machines without a hardware GPU. See docs/reference-environment.md.
# ===========================================================================

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
HOST_PYTHON="${CORPUS_PYTHON:-python3}"
if [ "${OS:-}" = "Windows_NT" ]; then
  HOST_PYTHON="${CORPUS_PYTHON:-python}"
fi
CANDIDATE_DIR="${PROJECT_ROOT}/target/corpus/candidate"
# Originals without deposition and decay write native particle masses (#564). Runs without the
# -FP112 suffix keep the pinned options: ci-gate.sh reproduces the qualified ADV-ANA-001 with them.
PARTICLE_MASS_CASES="ADV-ANA-001-FP112 WIND-UNI-002-FP112 WIND-SHEAR-003-FP112 PBL-STABLE-004-FP112 PBL-NEUTRAL-005-FP112 PBL-UNSTABLE-006-FP112 PBL-STABLE-004-R2 PBL-NEUTRAL-005-R2 PBL-UNSTABLE-006-R2"
SYNTHETIC_CASES="ADV-ANA-001 WIND-UNI-002 WIND-SHEAR-003 PBL-STABLE-004 PBL-NEUTRAL-005 PBL-UNSTABLE-006 DRY-007 WET-008 REPEAT-009"
# Corrected PBL inputs (#151): not part of "candidate all".
REVISED_PBL_CASES="PBL-STABLE-004-R2 PBL-NEUTRAL-005-R2 PBL-UNSTABLE-006-R2"

log_info() { echo "[INFO]  $*"; }
log_error() { echo "[ERROR] $*" >&2; }
json_field() { "${HOST_PYTHON}" -c 'import json,sys; print(json.loads(sys.argv[1])[sys.argv[2]])' "$1" "$2"; }

usage_error() {
  log_error "$*"
  echo "Usage: $0 candidate [CASE] [--seeds N] | oracle [CASE] [--seedable-mode default|identity N|reject N] | all" >&2
  exit 2
}

require_synthetic_case() {
  case " ${SYNTHETIC_CASES} ${REVISED_PBL_CASES} " in
    *" $1 "*) ;;
    *) usage_error "Unknown synthetic corpus case: $1" ;;
  esac
}

run_candidate() {
  local case="$1" seeds="$2"
  log_info "Candidate corpus run (case=${case}, seeds=${seeds})"
  if [ "${case}" = "all" ]; then
    rm -rf "${CANDIDATE_DIR}"
    mkdir -p "${CANDIDATE_DIR}"
    # One process per case limits a failure to that case (#409,
    # docs/corpus-run-context-409.md). errexit stops at the first failure.
    local member
    for member in ${SYNTHETIC_CASES}; do
      run_candidate "${member}" "${seeds}"
    done
    return
  fi
  # The analytical case has one deterministic solution; #9 repeats one seed pair.
  if [ "${case}" = "ADV-ANA-001" ]; then seeds=1; fi
  if [ "${case}" = "REPEAT-009" ]; then seeds=2; fi
  rm -rf "${CANDIDATE_DIR:?}/${case}"
  mkdir -p "${CANDIDATE_DIR}"
  cargo run --release --bin corpus-run -- --case "${case}" --seeds "${seeds}" --out-dir "${CANDIDATE_DIR}"
}

# Switch the one MASS field of a PARTOPTIONS copy on; everything else keeps its bytes.
enable_particle_mass() {
  local options="$1"
  sed -i -E 's/^([[:space:]]*MASS[[:space:]]*=[[:space:]]*)\.false\./\1.true./' "${options}"
  if [ "$(grep -cE '^[[:space:]]*MASS[[:space:]]*=' "${options}")" != "1" ] ||
      ! grep -qE '^[[:space:]]*MASS[[:space:]]*=[[:space:]]*\.true\.' "${options}"; then
    log_error "PARTOPTIONS has no unique MASS field: ${options}"
    exit 1
  fi
}

# Prepare the run directory from the versioned fixture and hand execution,
# input binding and the receipt to write_oracle_run_manifest.py.
run_oracle() {
  local case="$1"
  shift
  local -a seed_arguments=("$@") clean=() checkout=()
  local fixture_case="${case%-FP112}"
  local fixture="${PROJECT_ROOT}/fixtures/corpus/fortran/${fixture_case}"
  local selection label source sources corpus_root run_root rundir evidence name
  selection="$("${HOST_PYTHON}" "${SCRIPT_DIR}/oracle_reference.py" --format json)"
  label="$(json_field "${selection}" version)"
  if [ "${#seed_arguments[@]}" -gt 0 ]; then label="${label}-seedable"; fi
  label="${label}-$(json_field "${selection}" environment)"
  if [ -n "${FLEXPART_DIR:-}" ]; then checkout=(--oracle-checkout "${FLEXPART_DIR}"); fi
  if [ "${ORACLE_REBUILD:-0}" = "1" ]; then clean=(--clean); fi
  source="$("${HOST_PYTHON}" "${SCRIPT_DIR}/oracle_release_build.py" fetch-release "${checkout[@]}")"
  sources="$(json_field "${source}" checkout)"
  sources="${sources//\\//}"
  corpus_root="${PROJECT_ROOT}/target/corpus"
  if [ -n "${FLEXPART_DATA_ROOT:-}" ]; then
    corpus_root="${FLEXPART_DATA_ROOT//\\//}/Target/corpus"
  fi
  mkdir -p "${corpus_root}/oracle-releases/${label}"
  run_root="$(mktemp -d "${corpus_root}/oracle-releases/${label}/run.XXXXXXXX")"
  log_info "Oracle execution evidence: ${run_root}"
  "${HOST_PYTHON}" "${SCRIPT_DIR}/oracle_ci_images.py" fortran --checkout "${sources}" \
    --status-output "${run_root}/build-status.json" "${clean[@]}"

  rundir="${run_root}/fortran_run/${case}"
  evidence="${run_root}/oracle/${case}"
  mkdir -p "${rundir}/options/SPECIES" "${rundir}/output" "${evidence}/raw"
  for name in COMMAND RELEASES OUTGRID AGECLASSES RECEPTORS; do
    cp "${fixture}/${name}" "${rundir}/options/${name}"
  done
  cp "${fixture}"/SPECIES/SPECIES_* "${rundir}/options/SPECIES/"
  for name in IGBP_int1.dat sfcdata.t sfcdepo.t PARTOPTIONS; do
    cp "${sources}/options/${name}" "${rundir}/options/"
  done
  case " ${PARTICLE_MASS_CASES} " in
    *" ${case} "*) enable_particle_mass "${rundir}/options/PARTOPTIONS" ;;
  esac
  printf '%s\n' ./options/ ./output/ /oracle-meteo/ /oracle-meteo/AVAILABLE \
    "============================================" > "${rundir}/pathnames"
  "${HOST_PYTHON}" "${SCRIPT_DIR}/write_oracle_run_manifest.py" qualified-corpus \
    --case "${case}" --fixture-case "${fixture_case}" --run-directory "${rundir}" --evidence "${evidence}" \
    --build-status "${run_root}/build-status.json" --oracle-checkout "${sources}" "${seed_arguments[@]}"
}

COMMAND="${1:-all}"
if [ "$#" -gt 0 ]; then shift; fi
case "${COMMAND}" in
  candidate)
    CASE="all"; SEEDS="10"
    if [ "$#" -gt 0 ] && [[ "$1" != --* ]]; then CASE="$1"; shift; fi
    if [ "$#" -eq 2 ] && [ "$1" = "--seeds" ]; then SEEDS="$2"; shift 2; fi
    if [ "$#" -gt 0 ]; then usage_error "Unknown candidate option: $1"; fi
    if [ "${CASE}" != "all" ]; then require_synthetic_case "${CASE}"; fi
    run_candidate "${CASE}" "${SEEDS}"
    ;;
  oracle)
    CASE="ADV-ANA-001"
    if [ "$#" -gt 0 ] && [[ "$1" != --* ]]; then CASE="$1"; shift; fi
    if [ "${CASE}" = "ETEX-MINI-013-FP112" ]; then
      ETEX_PROFILE=mini ETEX_PYTHON="${HOST_PYTHON}" exec bash "${SCRIPT_DIR}/run-etex.sh" oracle "$@"
    fi
    require_synthetic_case "${CASE%-FP112}"
    if [ "${CASE}" = "REPEAT-009" ]; then usage_error "REPEAT-009 has no pinned oracle counterpart"; fi
    # The identity keeps its exact spelling, including an empty one: the
    # instrument must reject invalid spellings itself.
    case "$#:${1:-}:${2:-}" in
      0::) run_oracle "${CASE}" ;;
      2:--seedable-mode:default) run_oracle "${CASE}" --seedable-mode default ;;
      3:--seedable-mode:identity|3:--seedable-mode:reject)
        run_oracle "${CASE}" --seedable-mode "$2" "--seed=$3" ;;
      *) usage_error "Unknown oracle options: $*" ;;
    esac
    ;;
  all)
    if [ "$#" -gt 0 ]; then usage_error "'all' takes no options"; fi
    exec "${HOST_PYTHON}" "${SCRIPT_DIR}/agent_validation.py" --check comparison
    ;;
  *) usage_error "Unknown command: ${COMMAND}" ;;
esac
