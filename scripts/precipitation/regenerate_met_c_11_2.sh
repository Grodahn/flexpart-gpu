#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# Regenerate the #334 (321-C) precipitation reader, member and time original
# evidence on FLEXPART 11.2.
#
# Reuses the unchanged producers and launchers of #202, #211 and #119:
#   * flex_extract_member_trace.py and grib2_cp_units_trace.py run the
#     unmodified pinned flex_extract 7.1.2 in the locked flex_extract image
#     (ecCodes 2.24.2) and rebuild the original #202/#211 controlled inputs;
#   * grib2_cp_eccodes_variant.py repeats the GRIB2 conversion under the
#     #211 ecCodes 2.50.0 variant (the only stage that needs the network, for
#     the pinned PyPI wheels of the #211 recipe);
#   * temporal_oracle.py prepare writes the #119 darain inputs;
#   * direct_oracle.sh (#71 driver) runs interpol_rain on the #202 and #119
#     inputs, and grib2_cp_reader_oracle.f90 runs gridcheck_ecmwf +
#     readwind_ecmwf on the #211 prepared files;
#   * the unchanged #202/#211/#119 decoders decode the raw outputs.
# Every FLEXPART routine is linked from the unmodified 11.2 objects of the
# #318 build receipt through scripts/oracle_routine_probe.py and executed in
# the receipt's locked image. Results go to a new run directory; fixtures/ is
# never written here (freeze_met_c_11_2.py does that).
#
# Usage (repository root, Git Bash or Linux, Docker available):
#   bash scripts/precipitation/regenerate_met_c_11_2.sh <build-status.json> \
#     <new-run-dir> <flex_extract git checkout>
#
# ORACLE_ENVIRONMENT=resolute-eccodes-2.34.1 selects the modern images (#415).
# The producer then converts with ecCodes 2.34.1, the reader also gets the
# committed 2.24.2 files of #334, and the 2.50.0 variant, which belongs to the
# Jammy reader decision, is not run. That path needs no network.
# ---------------------------------------------------------------------------
set -euo pipefail

if [ "${1:-}" = "--in-container" ]; then
  ENVIRONMENT="${2:-}"
  R=/workspace/flexpart-gpu
  O=/workspace/target/probe
  CHECKOUT=/workspace/flexpart
  PIN=$(python3 -c 'import json; print(json.load(open("/workspace/flexpart-gpu/reference/flexpart-11.2.json"))["pinned_commit"])')
  INPUTS="${O}/inputs"
  check_checkout() {
    test "$(git -C "${CHECKOUT}" rev-parse HEAD)" = "${PIN}"
    test -z "$(git -C "${CHECKOUT}" status --porcelain)"
    { git -C "${CHECKOUT}" rev-parse HEAD; git -C "${CHECKOUT}" status --porcelain; } > "$1"
  }
  export OMP_NUM_THREADS=1 OMP_THREAD_LIMIT=1 OMP_DYNAMIC=FALSE OMP_NESTED=FALSE \
    OMP_MAX_ACTIVE_LEVELS=1 OMP_SCHEDULE=static OMP_PROC_BIND=FALSE OMP_WAIT_POLICY=PASSIVE

  # #119 darain inputs from the pinned #207 oracle, written by the unchanged packer.
  python3 "${R}/scripts/precipitation/temporal_oracle.py" prepare "${INPUTS}/temporal"

  # #202 member mapping and #119 time sampling: unchanged #71 rain-mode driver,
  # one build directory per family as in the 11.1 #202/#119 runs.
  run_rain() {
    local family="$1" inputs="$2"
    mkdir -p "${O}/${family}/runs"
    check_checkout "${O}/${family}/checkout-before.txt"
    for input in "${inputs}"/rain-*.txt; do
      name=$(basename "${input}" .txt)
      bash "${R}/scripts/interpolation/direct_oracle.sh" "${O}/${family}/build" "${input}" \
        "${O}/${family}/runs/${name}-output.txt" > "${O}/${family}/runs/${name}-driver.log" 2>&1
    done
    check_checkout "${O}/${family}/checkout-after.txt"
    gfortran --version | sed -n '1p' > "${O}/${family}/compiler-version.txt"
  }
  run_rain member-mapping "${INPUTS}/issue-202/rain-inputs"
  run_rain temporal "${INPUTS}/temporal/rain-inputs"
  (cd "${O}/member-mapping" && sha256sum build/interpolation-oracle runs/*-output.txt \
    "${CHECKOUT}/src/interpol_mod.f90" "${CHECKOUT}/src/windfields_mod.f90" \
    "${CHECKOUT}/src/getfields_mod.f90" "${CHECKOUT}/src/par_mod.f90" \
    "${R}/scripts/interpolation/direct_interpolation_oracle.f90" > hashes.txt)
  sha256sum "${INPUTS}"/issue-202/rain-inputs/rain-*.txt >> "${O}/member-mapping/hashes.txt"

  # #211 CP reader: unchanged harness linked with the 11.2 objects.
  cp_dir="${O}/cp-reader"
  mkdir -p "${cp_dir}/build" "${cp_dir}/runs"
  check_checkout "${cp_dir}/checkout-before.txt"
  objects=$(find "${CHECKOUT}/src" -maxdepth 1 -type f -name '*.o' ! -name 'FLEXPART.o' -print | sort)
  binary="${cp_dir}/build/grib2-cp-reader-oracle"
  # shellcheck disable=SC2086
  gfortran -O0 -I"${CHECKOUT}/src" ${ECCODES_DIR:+-I"${ECCODES_DIR}/include"} -J"${cp_dir}/build" -fopenmp -mcmodel=large \
    "${R}/scripts/precipitation/grib2_cp_reader_oracle.f90" ${objects} \
    -L/usr/lib/x86_64-linux-gnu -Wl,-rpath=/usr/lib/x86_64-linux-gnu \
    -leccodes -leccodes_f90 -lm -lnetcdff -o "${binary}"
  printf '%s\n' ${objects} | sed "s#^${CHECKOUT}/src/##" > "${cp_dir}/build/linked-objects.txt"
  nm "${binary}" > "${cp_dir}/build/grib2-cp-reader-oracle.nm"
  grep -q '__windfields_mod_MOD_readwind_ecmwf' "${cp_dir}/build/grib2-cp-reader-oracle.nm"
  grep -q '__windfields_mod_MOD_gridcheck_ecmwf' "${cp_dir}/build/grib2-cp-reader-oracle.nm"
  grep -q '__windfields_mod_MOD_grib2_to_grib1_param' "${cp_dir}/build/grib2-cp-reader-oracle.nm"
  # A reader stop is evidence, not a script failure: its exit status is kept per run.
  for prepared in "${INPUTS}"/issue-211/prepared-*/; do
    edition=$(basename "${prepared}")
    edition=${edition#prepared-}
    for input in "${prepared}"EN*; do
      name=$(basename "${input}")
      status=0
      "${binary}" "${prepared}" "${name}" "${cp_dir}/runs/${edition}-${name}-output.txt" \
        > "${cp_dir}/runs/${edition}-${name}-reader.log" 2>&1 || status=$?
      echo "${status}" > "${cp_dir}/runs/${edition}-${name}-exit.txt"
    done
  done
  check_checkout "${cp_dir}/checkout-after.txt"
  gfortran --version | sed -n '1p' > "${cp_dir}/compiler-version.txt"
  if [ -n "${ENVIRONMENT}" ]; then
    python3 "${R}/scripts/oracle_eccodes_identity.py" --environment "${ENVIRONMENT}" \
      --output "${cp_dir}/eccodes-identity.json" "${binary}" "${O}/member-mapping/build/interpolation-oracle" \
      "${O}/temporal/build/interpolation-oracle"
    echo "ecCodes $(codes_info -v)" > "${cp_dir}/eccodes-version.txt"
  else
    dpkg-query -W -f='${Package} ${Version}\n' libeccodes0 libeccodes-dev > "${cp_dir}/eccodes-version.txt"
  fi
  (cd "${cp_dir}" && sha256sum build/grib2-cp-reader-oracle runs/* \
    "${CHECKOUT}/src/windfields_mod.f90" "${CHECKOUT}/src/com_mod.f90" "${CHECKOUT}/src/par_mod.f90" \
    "${R}/scripts/precipitation/grib2_cp_reader_oracle.f90" > hashes.txt)
  sha256sum "${INPUTS}"/issue-211/prepared-*/EN* >> "${cp_dir}/hashes.txt"

  # Decode with the unchanged #202/#211/#119 decoders on the LF repository
  # snapshot, so every recorded source hash is a committed blob's bytes.
  D="${O}/decoded"
  variant=(--variant prepared-grib2-eccodes-2.50.0)
  [ -z "${ENVIRONMENT}" ] || variant=()
  mkdir -p "${D}"
  python3 -I "${R}/scripts/precipitation/decode_member_mapping_evidence.py" \
    --trace "${INPUTS}/issue-202/flex-extract-trace.json" --oracle "${O}/member-mapping" \
    --out "${D}/precipitation-member-mapping-evidence-v2.json"
  python3 -I "${R}/scripts/precipitation/decode_grib2_cp_units_evidence.py" \
    --trace "${INPUTS}/issue-211" --oracle "${cp_dir}" "${variant[@]}" \
    --out "${D}/grib2-cp-units-evidence-v2.json"
  python3 -I "${R}/scripts/precipitation/temporal_oracle.py" decode "${INPUTS}/temporal" \
    --oracle-directory "${O}/temporal" --output "${D}/precipitation-temporal-v2.json" \
    --reference-manifest reference/flexpart-11.2.json --source-directory "${CHECKOUT}/src"
  exit 0
fi

STATUS="${1:?usage: regenerate_met_c_11_2.sh <build-status.json> <new-run-dir> <flex_extract checkout>}"
RUN="${2:?missing new run directory}"
FLEX_EXTRACT="${3:?missing flex_extract git checkout}"
PY="${HOST_PYTHON:-python}"
ENVIRONMENT="${ORACLE_ENVIRONMENT:-}"
SELECTION=(${ENVIRONMENT:+--environment "${ENVIRONMENT}"})
# The #211 ecCodes 2.50.0 variant recipe (docs/research/grib2-cp-units-211.md#reproduction).
VARIANT_IMAGE="${VARIANT_IMAGE:-python:3.11-slim}"
VARIANT_PACKAGES="eccodes==2.50.0 eccodeslib==2.50.0.33 eckitlib==2.5.0.33 numpy==1.26.4"
VARIANT_LABEL=prepared-grib2-eccodes-2.50.0
# Container paths must reach Docker unchanged.
export MSYS_NO_PATHCONV=1
ROOT="$(cd "$(dirname "$0")/../.." && { pwd -W 2>/dev/null || pwd; })"
test ! -e "${RUN}" || { echo "run directory already exists: ${RUN}" >&2; exit 1; }
host_path() { (cd "$1" && { pwd -W 2>/dev/null || pwd; }); }
FLEX_EXTRACT_HOST="$(host_path "${FLEX_EXTRACT}")"
FLEX_EXTRACT_IMAGE=$("${PY}" -c 'import json,sys; print(json.load(open(sys.argv[1]))["images"]["flex_extract"]["reference"])' \
  "${ROOT}/docker/oracle-ci-images${ENVIRONMENT:+.${ENVIRONMENT}}.json")

"${PY}" "${ROOT}/scripts/oracle_routine_probe.py" view "${SELECTION[@]}" --build-status "${STATUS}" --output "${RUN}/view"
mkdir -p "${RUN}/probe/inputs" "${RUN}/logs"
REPOSITORY="$(host_path "${RUN}/view/repository")"
PROBE="$(host_path "${RUN}/probe")"

# Producers: the unmodified pinned flex_extract in the locked image, offline.
# The #211 tracer reads the definitions below /usr/share/eccodes. The modern image
# has none there, so the path is linked to the only installed ecCodes.
docker run --rm --network none --env ORACLE_ENVIRONMENT="${ENVIRONMENT}" \
  --mount "type=bind,source=${REPOSITORY},target=/workspace/flexpart-gpu,readonly" \
  --mount "type=bind,source=${FLEX_EXTRACT_HOST},target=/workspace/flex_extract,readonly" \
  --mount "type=bind,source=${PROBE},target=/workspace/target/probe" \
  --entrypoint bash "${FLEX_EXTRACT_IMAGE}" -euc '
    [ -z "${ORACLE_ENVIRONMENT}" ] || ln -s "${ECCODES_DIR}/share/eccodes" /usr/share/eccodes
    python3 -I /workspace/flexpart-gpu/scripts/precipitation/flex_extract_member_trace.py \
      --flex-extract-git /workspace/flex_extract --out /workspace/target/probe/inputs/issue-202
    python3 -I /workspace/flexpart-gpu/scripts/precipitation/grib2_cp_units_trace.py \
      --flex-extract-git /workspace/flex_extract --out /workspace/target/probe/inputs/issue-211
    if [ -n "${ORACLE_ENVIRONMENT}" ]; then
      python3 /workspace/flexpart-gpu/scripts/oracle_eccodes_identity.py --environment "${ORACLE_ENVIRONMENT}" \
        --output /workspace/target/probe/inputs/producer-eccodes.json "$(command -v grib_set)"
    else
      dpkg-query -W -f="\${Package} \${Version}\n" libeccodes0 > /workspace/target/probe/inputs/producer-eccodes.txt
    fi
  ' > "${RUN}/logs/producer.log" 2>&1
docker image inspect "${FLEX_EXTRACT_IMAGE}" --format '{{.Id}}' > "${RUN}/probe/inputs/producer-image.txt"

if [ -n "${ENVIRONMENT}" ]; then
  # The matrix of #357 also decides the committed 2.24.2 files for this reader.
  committed="${PROBE}/inputs/issue-211/prepared-grib2-eccodes-2.24.2"
  mkdir "${committed}"
  for input in "${ROOT}"/fixtures/accumulation/grib2-cp-units-v2/prepared/prepared-grib2/EN*.grib; do
    cp "${input}" "${committed}/$(basename "${input}" .grib)"
  done
else
# #211 ecCodes 2.50.0 conversion variant of the same pre-conversion files.
docker run --rm \
  --mount "type=bind,source=${REPOSITORY},target=/workspace/flexpart-gpu,readonly" \
  --mount "type=bind,source=${PROBE},target=/workspace/target/probe" \
  "${VARIANT_IMAGE}" bash -euc "
    pip install -q --disable-pip-version-check ${VARIANT_PACKAGES}
    SP=\$(python -c 'import eccodeslib,os;print(os.path.dirname(eccodeslib.__file__))')
    PATH=\$SP/bin:\$PATH python -I /workspace/flexpart-gpu/scripts/precipitation/grib2_cp_eccodes_variant.py \
      --trace /workspace/target/probe/inputs/issue-211 --label ${VARIANT_LABEL}
    pip freeze > /workspace/target/probe/inputs/variant-pip-freeze.txt
  " > "${RUN}/logs/variant.log" 2>&1
docker image inspect "${VARIANT_IMAGE}" --format '{{.Id}}' > "${RUN}/probe/inputs/variant-image.txt"
fi

"${PY}" "${ROOT}/scripts/oracle_routine_probe.py" run "${SELECTION[@]}" --view "${RUN}/view" --output "${RUN}/probe" -- \
  bash /workspace/flexpart-gpu/scripts/precipitation/regenerate_met_c_11_2.sh --in-container "${ENVIRONMENT}" \
  > "${RUN}/logs/probe.log" 2>&1
"${PY}" "${ROOT}/scripts/oracle_routine_probe.py" verify-view "${SELECTION[@]}" --view "${RUN}/view"
echo "321-C 11.2 run complete: ${RUN}"
