#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# Reader stage of the GRIB2 compatibility matrix (#357), inside one locked
# oracle image started by scripts/oracle_routine_probe.py run.
#
# Links the unchanged #211 harness and the #357 field driver with the
# unmodified FLEXPART 11.2 objects of the selected environment and runs both on
# every prepared file. The dispatch driver runs grib2_to_grib1_param on the
# keys that *both* ecCodes versions decode, so a difference in the decoded keys
# is separated from a difference in the compiled reader.
# ---------------------------------------------------------------------------
set -euo pipefail

INSTALLED_DEFINITIONS="${1:?usage: run_grib2_matrix_reader_357.sh <installed ecCodes definitions>}"
R=/workspace/flexpart-gpu
O=/workspace/target/probe
CHECKOUT=/workspace/flexpart
PIN=$(python3 -c 'import json; print(json.load(open("/workspace/flexpart-gpu/reference/flexpart-11.2.json"))["pinned_commit"])')
check_checkout() {
  test "$(git -C "${CHECKOUT}" rev-parse HEAD)" = "${PIN}"
  test -z "$(git -C "${CHECKOUT}" status --porcelain)"
  { git -C "${CHECKOUT}" rev-parse HEAD; git -C "${CHECKOUT}" status --porcelain; } > "$1"
}

mkdir -p "${O}/build" "${O}/runs"
check_checkout "${O}/checkout-before.txt"
objects=$(find "${CHECKOUT}/src" -maxdepth 1 -type f -name '*.o' ! -name 'FLEXPART.o' -print | sort)
printf '%s\n' ${objects} | sed "s#^${CHECKOUT}/src/##" > "${O}/build/linked-objects.txt"

# The ecCodes modules of the modern image live in its prefix. CPATH covers C only.
link_driver() {
  # shellcheck disable=SC2086
  gfortran -O0 -I"${CHECKOUT}/src" ${ECCODES_DIR:+-I"${ECCODES_DIR}/include"} -J"${O}/build" \
    -fopenmp -mcmodel=large "$1" ${objects} \
    -L/usr/lib/x86_64-linux-gnu -Wl,-rpath=/usr/lib/x86_64-linux-gnu \
    -leccodes -leccodes_f90 -lm -lnetcdff -o "$2"
}
link_driver "${R}/scripts/precipitation/grib2_cp_reader_oracle.f90" "${O}/build/grib2-cp-reader-oracle"
link_driver "${R}/scripts/precipitation/grib2_field_reader_oracle.f90" "${O}/build/grib2-field-reader-oracle"
link_driver "${R}/scripts/meteorology/grib2_param_dispatch_oracle.f90" "${O}/build/grib2-param-dispatch-oracle"
for driver in grib2-cp-reader-oracle grib2-field-reader-oracle; do
  symbols=$(nm "${O}/build/${driver}")
  for routine in readwind_ecmwf gridcheck_ecmwf grib2_to_grib1_param; do
    grep -q "__windfields_mod_MOD_${routine}" <<< "${symbols}"
  done
done
ldd "${O}/build/grib2-cp-reader-oracle" | awk '$3 ~ /^\// {print $3}' | xargs -n1 realpath | sort -u \
  | xargs sha256sum > "${O}/build/linked-libraries.sha256"
(cd "${O}/build" && sha256sum grib2-*-oracle) > "${O}/build/executables.sha256"
gfortran --version | sed -n '1p' > "${O}/compiler-version.txt"

"${O}/build/grib2-param-dispatch-oracle" "${O}/inputs/dispatch-input.txt" "${O}/dispatch-output.txt" \
  > "${O}/dispatch.log" 2>&1

# A reader stop is evidence, not a script failure: its exit status is kept per run.
# Backtrace frames of a stop carry randomised addresses and are dropped.
run_reader() {
  local driver="$1" directory="$2" name="$3" target="$4" status=0
  "${O}/build/${driver}" "${directory}" "${name}" "${target}-output.txt" > "${target}.raw" 2>&1 || status=$?
  sed -E '/^#[0-9]+ +0x[0-9a-f]+ in /d' "${target}.raw" > "${target}-reader.log"
  rm "${target}.raw"
  echo "${status}" > "${target}-exit.txt"
}
for directory in "${O}"/inputs/prepared/*/*/; do
  relative=${directory#"${O}/inputs/prepared/"}
  mkdir -p "${O}/runs/${relative}"
  for input in "${directory}"EN*; do
    name=$(basename "${input}")
    run_reader grib2-cp-reader-oracle "${directory}" "${name}" "${O}/runs/${relative}${name}-cp"
    run_reader grib2-field-reader-oracle "${directory}" "${name}" "${O}/runs/${relative}${name}-field"
  done
done

# Definition swap: the same executable, library and definitions, except for the
# ECMWF paramId.def of the other ecCodes version. Diagnostic only; such a mix is
# never an admitted class.
test -f "${INSTALLED_DEFINITIONS}/grib2/localConcepts/ecmf/paramId.def"
install -D "${O}/inputs/foreign-paramId.def" /tmp/overlay/grib2/localConcepts/ecmf/paramId.def
for directory in "${O}"/inputs/prepared/*/*/; do
  relative=${directory#"${O}/inputs/prepared/"}
  mkdir -p "${O}/definition-swap/${relative}"
  for input in "${directory}"EN*; do
    name=$(basename "${input}")
    ECCODES_DEFINITION_PATH="/tmp/overlay:${INSTALLED_DEFINITIONS}" \
      run_reader grib2-field-reader-oracle "${directory}" "${name}" "${O}/definition-swap/${relative}${name}-field"
  done
done
check_checkout "${O}/checkout-after.txt"
