#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# Run the official FLEXPART 11.2 GRIB2 precipitation regression (#357).
#
# Executes the unmodified tests/run_grib2_precip_test.sh of the pinned release
# with an unmodified FLEXPART_ETA, built with the arguments of the upstream CI
# (make eta=yes arch=x86-64), in one of the two locked oracle toolchains.
# The upstream test re-encodes SD, LSP and CP itself with grib_filter. It does
# not execute flex_extract, so it is no evidence for a flex_extract class.
#
# Re-encoders:
#   native    grib_filter of the image's own ecCodes
#   2.45.0    separately identified Ubuntu 26.04 grib_filter (resolute only)
# FLEXPART_ETA always links the ecCodes library of the image. A failed test is
# evidence, not a script failure: its exit status is recorded.
#
# The upstream weather data is not redistributable. Only hashes, message keys
# and logs leave the container.
#
# Usage (repository root, Git Bash or Linux, Docker available):
#   bash scripts/precipitation/run_grib2_regression_357.sh <jammy|resolute> \
#     <pinned 11.2 checkout> <EC2009 test data directory> <new output directory>
# ---------------------------------------------------------------------------
set -euo pipefail

if [ "${1:-}" = "--in-container" ]; then
  toolchain="$2"
  pin="$3"
  out=/output
  export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0='*'
  scratch=/scratch/flexpart
  git -c core.autocrlf=false -c advice.detachedHead=false clone --quiet --no-hardlinks --no-checkout /upstream "${scratch}"
  git -C "${scratch}" checkout --quiet --detach "${pin}"
  test "$(git -C "${scratch}" rev-parse HEAD)" = "${pin}"
  (cd /testdata && sha256sum EC2009010100 EC2009010106) > "${out}/testdata.sha256"
  export FC=gfortran
  make -j4 -C "${scratch}/src" -f makefile eta=yes arch=x86-64 > "${out}/build.log" 2>&1
  test -z "$(git -C "${scratch}" status --porcelain --untracked-files=no)"
  ldd "${scratch}/src/FLEXPART_ETA" | awk '$3 ~ /^\// {print $3}' | sort | xargs sha256sum > "${out}/linked-libraries.sha256"
  (cd "${scratch}" && sha256sum src/FLEXPART_ETA tests/run_grib2_precip_test.sh tests/grib2_precip.filter) > "${out}/executable.sha256"
  gfortran --version | sed -n 1p > "${out}/compiler-version.txt"

  run_test() {
    local label="$1" path="$2" status=0
    local target="${out}/${label}"
    mkdir -p "${target}"
    (
      export PATH="${path}"
      { command -v grib_filter; grib_filter -V | tr -s '\n'; command -v grib_get; grib_get -V | tr -s '\n'; } > "${target}/tools.txt"
      cd "${scratch}/tests"
      rm -rf testdata testdata_grib2 output_precip_grib1 output_precip_grib2
      mkdir testdata
      cp /testdata/EC2009010100 /testdata/EC2009010106 testdata/
      # The test deletes its converted files. Repeat its conversion to record them.
      mkdir -p "/scratch/${label}"
      for name in EC2009010100 EC2009010106; do
        code=0
        grib_filter -o "/scratch/${label}/${name}" grib2_precip.filter "testdata/${name}" \
          > "${target}/${name}-filter.log" 2>&1 || code=$?
        echo "${name} ${code}" >> "${target}/filter-exit.txt"
        if [ "${code}" = 0 ]; then
          (cd "/scratch/${label}" && sha256sum "${name}") >> "${target}/converted.sha256"
          for edition in 1 2; do
            [ "${edition}" = 1 ] && file="testdata/${name}" || file="/scratch/${label}/${name}"
            # One row per SD/LSP/CP message: the GRIB1 code, or every GRIB2 moisture
            # message except humidity and every ECMWF local copy of a table 128 code.
            if [ "${edition}" = 1 ]; then
              grib_get -w edition=1,indicatorOfParameter=141/142/143 \
                -p edition,class,paramId,units,stepRange,packingType,min:d,max:d "${file}"
            else
              grib_get -w edition=2 -p edition,class,paramId,units,stepRange,packingType,min:d,max:d,discipline,parameterCategory,parameterNumber,productDefinitionTemplateNumber "${file}" \
                | awk '($(NF-3) == 0 && $(NF-2) == 1 && $(NF-1) > 1) || ($(NF-3) == 192 && $(NF-2) == 128)'
            fi | sed "s/^/${name} /" >> "${target}/messages.txt"
          done
        fi
      done
      ulimit -s unlimited
      code=0
      bash ./run_grib2_precip_test.sh > "${target}/test.raw" 2>&1 || code=$?
      echo "${code}" > "${target}/exit.txt"
      # Strip the terminal colours of the upstream report.
      sed 's/\x1b\[[0-9;]*m//g' "${target}/test.raw" > "${target}/test.log"
      rm "${target}/test.raw"
      for edition in grib1 grib2; do
        [ -d "output_precip_${edition}" ] || continue
        cp "output_precip_${edition}/run.log" "${target}/run-${edition}.log"
        for file in "output_precip_${edition}"/grid_conc_*.nc; do
          [ -f "${file}" ] || continue
          python3 - "${edition}" "${file}" >> "${target}/fields.txt" <<'PY'
import hashlib, re, subprocess, sys
edition, path = sys.argv[1:]
for name in ("WD_spec001", "DD_spec001", "spec001_mr"):
    text = subprocess.run(["ncdump", "-p", "9,17", "-v", name, path], check=True, capture_output=True, text=True).stdout
    data = text[text.index("\ndata:"):].split("=", 1)[1].rsplit(";", 1)[0]
    values = [0.0 if v == "_" else float(v) for v in re.split(r"[,\s{}]+", data.strip()) if v]
    print(edition, name, "count", len(values), "sum", repr(sum(values)), "max", repr(max(values)),
          "sha256", hashlib.sha256(data.encode()).hexdigest())
PY
        done
      done
    )
  }
  run_test "${toolchain}-native" "${PATH}"
  if [ -x /opt/reencoder/bin/grib_filter ]; then
    cp /opt/reencoder/packages.sha256 "${out}/reencoder-packages.sha256"
    run_test "${toolchain}-reencoder-2.45.0" "/opt/reencoder/bin:${PATH}"
  fi
  exit 0
fi

usage="usage: run_grib2_regression_357.sh <jammy|resolute> <checkout> <testdata> <new output directory>"
TOOLCHAIN="${1:?${usage}}"
CHECKOUT="${2:?${usage}}"
TESTDATA="${3:?${usage}}"
OUTPUT="${4:?${usage}}"
export MSYS_NO_PATHCONV=1
ROOT="$(cd "$(dirname "$0")/../.." && { pwd -W 2>/dev/null || pwd; })"
host_path() { (cd "$1" && { pwd -W 2>/dev/null || pwd; }); }
test ! -e "${OUTPUT}" || { echo "output directory already exists: ${OUTPUT}" >&2; exit 1; }
PIN=$("${HOST_PYTHON:-python}" "${ROOT}/scripts/oracle_reference.py" target --format commit | tr -d '\r')
TAG="flexpart-grib2-regression:${TOOLCHAIN}"
docker build --platform linux/amd64 --target "${TOOLCHAIN}" \
  -f "${ROOT}/docker/Dockerfile.grib2-regression" -t "${TAG}" "${ROOT}/docker"
mkdir -p "${OUTPUT}"
docker run --rm --network none --workdir /scratch \
  --mount "type=bind,source=$(host_path "${CHECKOUT}"),target=/upstream,readonly" \
  --mount "type=bind,source=$(host_path "${TESTDATA}"),target=/testdata,readonly" \
  --mount "type=bind,source=${ROOT}/scripts/precipitation,target=/driver,readonly" \
  --mount "type=bind,source=$(host_path "${OUTPUT}"),target=/output" \
  "${TAG}" bash /driver/run_grib2_regression_357.sh --in-container "${TOOLCHAIN}" "${PIN}"
docker image inspect "${TAG}" --format '{{.Id}}' > "${OUTPUT}/image.txt"
echo "GRIB2 regression run complete: ${OUTPUT}"
