#!/usr/bin/env bash
# Original FLEXPART 11.2 consumers of the prepared RRINT 1 and RRINT 0 files (#212).
#
#   rrint1_timing_consumer.sh build   compile the numpf=3 variant of the pinned source
#   rrint1_timing_consumer.sh run     read and sample all cases, then run the complete model
#
# Runs in the locked Fortran image through oracle_routine_probe.py. The numpf=3 variant is an
# INSTRUMENTED ORIGINAL: one parameter line of par_mod.f90 differs. The numpf=1 control links
# the unmodified objects of the qualified build.
set -euo pipefail

PROBE=/workspace/target/probe
SCRIPTS=/workspace/flexpart-gpu/scripts/precipitation
VARIANT="${PROBE}/numpf3"
FIXTURE=/workspace/flexpart-gpu/fixtures/corpus/fortran/WET-008
ECCODES_LIB="$(pkg-config --variable=libdir eccodes)"
LIBRARIES=("-L${ECCODES_LIB}" "-Wl,-rpath=${ECCODES_LIB}" -leccodes -leccodes_f90 -lm -lnetcdff)

build() {
  mkdir "${VARIANT}" /tmp/flexpart-build
  cd /tmp/flexpart-build
  git -C /workspace/flexpart archive HEAD src | tar -xf -
  find src -type f -print0 | sort -z | xargs -0 sha256sum > "${VARIANT}/source-before.sha256"
  cp src/par_mod.f90 /tmp/par_mod.f90
  sed -i 's/^  integer,parameter :: numpf=1 /  integer,parameter :: numpf=3 /' src/par_mod.f90
  find src -type f -print0 | sort -z | xargs -0 sha256sum > "${VARIANT}/source-after.sha256"
  diff /tmp/par_mod.f90 src/par_mod.f90 > "${VARIANT}/par_mod.diff" || test $? -eq 1
  cd src
  "$@"
  mkdir "${VARIANT}/artifacts"
  cp FLEXPART ./*.o ./*.mod "${VARIANT}/artifacts/"
}

link_driver() {  # <object directory> <executable>
  local objects
  objects=$(find "$1" -maxdepth 1 -name '*.o' ! -name FLEXPART.o | sort)
  # shellcheck disable=SC2086
  gfortran -O0 "-I$1" -fopenmp -mcmodel=large "${SCRIPTS}/rrint1_timing_oracle.f90" ${objects} \
    "${LIBRARIES[@]}" -o "$2"
}

sample() {  # <case> <direction> <driver>; the model writes heightlevels.bin to its directory
  mkdir -p "/tmp/$1-$2"
  cd "/tmp/$1-$2"
  "$3" "${PROBE}/producer/$1/" "${PROBE}/${1%%-*}.AVAILABLE" "${PROBE}/${1%%-*}.$2" \
    "${PROBE}/runs/$1-$2.txt" > "${PROBE}/logs/$1-$2.log" 2>&1
}

model() {  # <direction> <LDIRECT>
  local directory="/tmp/model-$1" name
  mkdir -p "${directory}/options/SPECIES" "${directory}/output"
  cd "${directory}"
  cp "${FIXTURE}/AGECLASSES" "${FIXTURE}/RECEPTORS" options/
  cp "${FIXTURE}/SPECIES/SPECIES_040" options/SPECIES/
  for name in IGBP_int1.dat sfcdata.t sfcdepo.t; do cp "/workspace/flexpart/options/${name}" options/; done
  sed -e "s/LDIRECT=.*/LDIRECT=$2,/" -e 's/IBDATE=.*/IBDATE=20181201,/' -e 's/IEDATE=.*/IEDATE=20181201,/' \
    -e 's/IETIME=.*/IETIME=210000,/' -e 's/LSYNCTIME=.*/LSYNCTIME=900,/' -e 's/LOUTSTEP=.*/LOUTSTEP=10800,/' \
    -e 's/LOUTAVER=.*/LOUTAVER=10800,/' -e 's/LOUTSAMPLE=.*/LOUTSAMPLE=900,/' -e 's/IPOUT=.*/IPOUT=0,/' \
    -e 's/LTURBULENCE=.*/LTURBULENCE=0,/' "${FIXTURE}/COMMAND" > options/COMMAND
  sed -e 's/20240101/20181201/' -e 's/ITIME2 .*/ITIME2=210000,/' -e 's/\(LON[12]\|LAT[12]\) .*/\1=2.5,/' \
    -e 's/PARTS .*/PARTS=300,/' "${FIXTURE}/RELEASES" > options/RELEASES
  sed -e 's/OUTLON0=.*/OUTLON0=0.5,/' -e 's/OUTLAT0=.*/OUTLAT0=0.5,/' "${FIXTURE}/OUTGRID" > options/OUTGRID
  printf '%s\n' ./options/ ./output/ "${PROBE}/producer/od-3h-grib1-rrint1/" "${PROBE}/od.AVAILABLE" \
    ============================================ > pathnames
  /tmp/model > "${PROBE}/logs/model-$1.log" 2>&1
  grep -q 'SUCCESSFULLY COMPLETED A FLEXPART MODEL RUN' "${PROBE}/logs/model-$1.log"
  cp interpol-rain.txt "${PROBE}/runs/model-$1.txt"
}

run() {
  local jobs=() job name direction
  mkdir "${PROBE}/runs" "${PROBE}/logs"
  link_driver "${ORACLE_SRC}" /tmp/numpf1 & jobs+=($!)
  link_driver "${VARIANT}/artifacts" /tmp/numpf3 & jobs+=($!)
  # The complete variant with its own main program; --wrap only observes interpol_rain.
  # shellcheck disable=SC2046
  gfortran -O0 "-I${VARIANT}/artifacts" -fopenmp -mcmodel=large "${SCRIPTS}/rrint1_timing_observer.f90" \
    $(find "${VARIANT}/artifacts" -name '*.o' | sort) -Wl,--wrap=__interpol_mod_MOD_interpol_rain \
    "${LIBRARIES[@]}" -o /tmp/model & jobs+=($!)
  for job in "${jobs[@]}"; do wait "${job}"; done
  jobs=()
  for direction in forward backward; do
    for name in od-3h-grib1-rrint1 ea-1h-grib1-rrint1 ea-1h-grib2-rrint1; do
      sample "${name}" "${direction}" /tmp/numpf3 & jobs+=($!)
    done
    sample od-3h-grib1-rrint0 "${direction}" /tmp/numpf1 & jobs+=($!)
  done
  model forward 1 & jobs+=($!)
  model backward -1 & jobs+=($!)
  for job in "${jobs[@]}"; do wait "${job}"; done
  (cd /tmp && sha256sum numpf1 numpf3 model) > "${PROBE}/executables.sha256"
  # The unmodified reader must still refuse the same RRINT 1 files.
  mkdir /tmp/refusal
  cd /tmp/refusal
  if /tmp/numpf1 "${PROBE}/producer/od-3h-grib1-rrint1/" "${PROBE}/od.AVAILABLE" "${PROBE}/od.forward" \
      /tmp/refusal/out.txt > "${PROBE}/logs/numpf1-refusal.log" 2>&1; then
    echo "numpf=1 accepted RRINT 1 input" >&2
    exit 1
  fi
  grep -o 'ERROR STOP.*' "${PROBE}/logs/numpf1-refusal.log" > "${PROBE}/runs/numpf1-refusal.txt"
}

"$@"
