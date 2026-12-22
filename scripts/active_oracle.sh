#!/usr/bin/env bash
# Sourced by compare-fortran.sh and run-etex.sh: prepare the original they run.
#
# prepare_active_oracle PROJECT_ROOT PYTHON sets
#   ORACLE_MANIFEST            pinned reference manifest of the run
#   FLEXPART_DIR               pristine source checkout
#   FLEXPART_ORACLE_IMAGE_ID   immutable toolchain image (compose reads it)
#   ORACLE_EXECUTABLE_DIR      directory that holds the verified FLEXPART binary
# The calling script mounts ORACLE_EXECUTABLE_DIR at /oracle-build.

prepare_active_oracle() {
  local project="$1" python="$2" status build
  local -a checkout=()
  ORACLE_MANIFEST="$("${python}" "${project}/scripts/oracle_reference.py" --format manifest-path)" || return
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
  FLEXPART_ORACLE_IMAGE_ID="$("${python}" -c 'import json,sys; print(json.load(open(sys.argv[1]))["docker_image_id"])' "${status}")" || return
  test -f "${ORACLE_EXECUTABLE_DIR}/FLEXPART" || return
  export FLEXPART_DIR FLEXPART_ORACLE_IMAGE_ID
}
