#!/usr/bin/env bash
# Sourced by compare-fortran.sh and run-etex.sh (#327): prepare the original
# they run. The default is the active reference from oracle_reference.py.
# ORACLE_REFERENCE=historical replays FLEXPART 11.1 and must be set explicitly.
#
# prepare_active_oracle PROJECT_ROOT PYTHON sets
#   ORACLE_MANIFEST            pinned reference manifest of the run
#   FLEXPART_DIR               pristine source checkout
#   FLEXPART_ORACLE_IMAGE_ID   immutable toolchain image (compose reads it)
#   ORACLE_EXECUTABLE_DIR      directory that holds the verified FLEXPART binary
# The calling script mounts ORACLE_EXECUTABLE_DIR at /oracle-build.

select_active_oracle() {
  local project="$1" python="$2"
  local -a selection=()
  case "${ORACLE_REFERENCE:-active}" in
    active) ;;
    historical) selection=(historical --version 11.1) ;;
    *) echo "ORACLE_REFERENCE must be active or historical, not '${ORACLE_REFERENCE}'" >&2; return 2 ;;
  esac
  if ! ORACLE_MANIFEST="$("${python}" "${project}/scripts/oracle_reference.py" \
      "${selection[@]}" --format manifest-path)"; then
    return 1
  fi
}

prepare_active_oracle() {
  local project="$1" python="$2" status build
  select_active_oracle "${project}" "${python}" || return
  if [ "${ORACLE_REFERENCE:-active}" = "historical" ]; then
    FLEXPART_DIR="${FLEXPART_DIR:-${project}/../flexpart}"
    status="${project}/target/corpus/oracle-build-status.json"
    "${python}" "${project}/scripts/oracle_build_cache.py" prepare --project-root "${project}" \
      --oracle-checkout "${FLEXPART_DIR}" --status-output "${status}" || return
    ORACLE_EXECUTABLE_DIR="$(cd "${FLEXPART_DIR}/src" && pwd)" || return
  else
    local -a checkout=()
    status="${project}/target/active-oracle-build-status.json"
    if [ -n "${FLEXPART_DIR:-}" ]; then checkout=(--checkout "${FLEXPART_DIR}"); fi
    "${python}" "${project}/scripts/oracle_ci_images.py" fortran "${checkout[@]}" \
      --status-output "${status}" || return
    build="$("${python}" -c 'import json,sys; from pathlib import Path; print(Path(json.load(open(sys.argv[1]))["metadata"]).parent.as_posix())' "${status}")" || return
    ORACLE_EXECUTABLE_DIR="${build}/artifacts"
    if [ -z "${FLEXPART_DIR:-}" ]; then
      FLEXPART_DIR="$("${python}" "${project}/scripts/oracle_release_build.py" verify-release \
        | "${python}" -c 'import json,sys; print(json.load(sys.stdin)["checkout"])')" || return
    fi
  fi
  FLEXPART_ORACLE_IMAGE_ID="$("${python}" -c 'import json,sys; print(json.load(open(sys.argv[1]))["docker_image_id"])' "${status}")" || return
  test -f "${ORACLE_EXECUTABLE_DIR}/FLEXPART" || return
  export FLEXPART_DIR FLEXPART_ORACLE_IMAGE_ID
}
