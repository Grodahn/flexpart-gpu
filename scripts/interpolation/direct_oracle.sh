#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# Build (once) and run the direct FLEXPART interpolation driver (#71).
#
# Runs inside the locked oracle image. The driver is linked against the object
# files of the verified original build. Only FLEXPART.o is excluded because it
# defines the model main program. <build-dir> must be new per recipe: later
# cases of the same recipe reuse the binary linked by the first one.
#
# Usage:
#   direct_oracle.sh <build-dir> <input-file> <output-file>
# ---------------------------------------------------------------------------
set -euo pipefail

BUILD="${1:?usage: direct_oracle.sh <build-dir> <input-file> <output-file>}"
INPUT="${2:?missing oracle input file}"
OUTPUT="${3:?missing oracle output file}"
ORACLE_SRC="${ORACLE_SRC:-/workspace/flexpart/src}"
DRIVER="${DRIVER:-/workspace/flexpart-gpu/scripts/interpolation/direct_interpolation_oracle.f90}"

mkdir -p "${BUILD}"

objects=$(find "${ORACLE_SRC}" -maxdepth 1 -type f -name '*.o' ! -name 'FLEXPART.o' -print | sort)
if [ -z "${objects}" ]; then
  echo "no FLEXPART objects found in ${ORACLE_SRC}; build the oracle first" >&2
  exit 1
fi

COMPILER_VERSION="$(gfortran --version | sed -n '1p')"
if [ ! -e "${BUILD}/interpolation-oracle" ]; then
  # shellcheck disable=SC2086
  gfortran -O0 -I"${ORACLE_SRC}" -fopenmp -mcmodel=large "${DRIVER}" ${objects} \
    -L/usr/lib/x86_64-linux-gnu -Wl,-rpath=/usr/lib/x86_64-linux-gnu \
    -leccodes -leccodes_f90 -lm -lnetcdff -o "${BUILD}/interpolation-oracle.tmp"
  mv "${BUILD}/interpolation-oracle.tmp" "${BUILD}/interpolation-oracle"
fi

COMPILER_VERSION_OUTPUT="${BUILD}/interpolation-oracle.compiler-version.txt"
LINKED_OBJECTS_OUTPUT="${BUILD}/interpolation-oracle.linked-objects.txt"
printf '%s\n' "${COMPILER_VERSION}" > "${COMPILER_VERSION_OUTPUT}"
printf '%s\n' ${objects} | sed "s#^${ORACLE_SRC}/##" > "${LINKED_OBJECTS_OUTPUT}"

NM_OUTPUT="${BUILD}/interpolation-oracle.nm"
nm "${BUILD}/interpolation-oracle" > "${NM_OUTPUT}"
grep -q '__interpol_mod_MOD_interpol_rain' "${NM_OUTPUT}"
grep -q '__interpol_mod_MOD_find_vert_vars' "${NM_OUTPUT}"
grep -q '__point_mod_MOD_coordtrafo' "${NM_OUTPUT}"

"${BUILD}/interpolation-oracle" "${INPUT}" "${OUTPUT}"
