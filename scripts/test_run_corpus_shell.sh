#!/usr/bin/env bash
set -euo pipefail

# Exercise the build helper in isolation so a failed image build can never be
# hidden by a later command that happens to use an older tagged image.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
FUNCTION_SOURCE="$(sed -n '/^oracle_prepare_cached()/,/^}/p' "${SCRIPT_DIR}/run-corpus.sh")"
eval "${FUNCTION_SOURCE}"
RESTORE_SOURCE="$(sed -n '/^restore_oracle_checkout()/,/^}/p' "${SCRIPT_DIR}/run-corpus.sh")"
eval "${RESTORE_SOURCE}"
ORACLE_GIT_SOURCE="$(sed -n '/^oracle_git()/,/^}/p' "${SCRIPT_DIR}/run-corpus.sh")"
eval "${ORACLE_GIT_SOURCE}"

# The current cached-preparation helper delegates building to Python.
PROJECT_ROOT="$(mktemp -d)"
trap 'rm -rf "${PROJECT_ROOT}"' EXIT
FLEXPART_DIR="${PROJECT_ROOT}/checkout"
ORACLE_REBUILD=0
ORACLE_VERBOSE=0
ORACLE_CACHE_STATUS_FILE="${PROJECT_ROOT}/status.json"
ORACLE_BUILD_LOG="${PROJECT_ROOT}/build.log"
HOST_PYTHON=failed_build
require_pinned_fortran() { :; }
failed_build() {
  if [ "$2" = "prepare" ]; then
    return 42
  fi
  touch "${PROJECT_ROOT}/unexpected-cache-read"
  return 0
}
if oracle_prepare_cached >/dev/null 2>&1; then
  echo "oracle_prepare_cached accepted a failed build" >&2
  exit 1
fi
test ! -e "${PROJECT_ROOT}/unexpected-cache-read"

# A failed Git status command must not be interpreted as a clean checkout.
mkdir -p "${FLEXPART_DIR}/src"
log_error() {
  return 0
}
oracle_git() {
  return 17
}
if restore_oracle_checkout >/dev/null 2>&1; then
  echo "restore_oracle_checkout accepted a failed Git status" >&2
  exit 1
fi

eval "${ORACLE_GIT_SOURCE}"
FLEXPART_DIR="${FLEXPART_DIR}/missing"
if oracle_git rev-parse HEAD >/dev/null 2>&1; then
  echo "oracle_git fell back to the current repository for a missing checkout" >&2
  exit 1
fi

# Environment selection must preserve explicit seed mode and even empty spellings.
eval "$(sed -n '/^step_oracle_selected()/,/^}/p' "${SCRIPT_DIR}/run-corpus.sh")"
ORACLE_CHECKOUT_OVERRIDE=""
ORACLE_REBUILD=0
unset FLEXPART_DATA_ROOT
HOST_PYTHON=fake_python
fake_python() {
  case "$1" in
    */oracle_reference.py) printf '{"version":"11.2"}\n' ;;
    */oracle_release_build.py) printf '{"checkout":"unused"}\n' ;;
    */oracle_ci_images.py) test "$6" = "resolute-eccodes-2.34.1" ;;
    -c) case "$2" in *version*) echo 11.2 ;; *) echo unused ;; esac ;;
    *) return 1 ;;
  esac
}
log_info() { :; }
require_synthetic_case() { test "$1" = "WIND-UNI-002"; }
step_oracle_case() {
  test "$1" = "WIND-UNI-002-FP112"
  [[ "${2}" == "${PROJECT_ROOT}"/target/corpus/oracle-releases/11.2-seedable-resolute-eccodes-2.34.1/run.* ]]
  shift 3
  test "$#" -eq 5
  test "$1" = "--seedable-mode"
  test "$2" = "reject"
  test "$3" = "--seed="
  test "$4" = "--environment"
  test "$5" = "resolute-eccodes-2.34.1"
}
step_oracle_selected WIND-UNI-002-FP112 --reference target --environment resolute-eccodes-2.34.1 --seedable-mode reject ""
if step_oracle_selected WIND-UNI-002-FP112 --reference target --environment; then
  echo "accepted a missing environment ID" >&2
  exit 1
fi
