#!/usr/bin/env bash
# Link the #649 driver to the verified FLEXPART 11.2 objects and read every committed case. Runs
# inside the locked image through oracle_routine_probe.py; the current directory receives output/.
# If the directory analyses/ with members.txt exists, those prepared analyses go to genuine/.
set -euo pipefail
shopt -s extglob
R=/workspace/flexpart-gpu
F="${R}/fixtures/turbulence/zero-surface-stress-649-v1"
objects=("${ORACLE_SRC:?}"/!(FLEXPART).o)
test "${#objects[@]}" -gt 20
# The ecCodes module directory of the image, as the makefile of the original takes it.
IFS=: read -r -a includes <<< "${CPATH:?}"
gfortran -O0 -fopenmp -mcmodel=large -I"${ORACLE_SRC}" "${includes[@]/#/-I}" \
  "${R}/scripts/turbulence/zero_stress_oracle.f90" \
  "${objects[@]}" -L/usr/lib/x86_64-linux-gnu -Wl,-rpath=/usr/lib/x86_64-linux-gnu \
  -leccodes -leccodes_f90 -lm -lnetcdff -o zero-stress-oracle
nm zero-stress-oracle > zero-stress-oracle.nm
for routine in windfields_mod_MOD_gridcheck_ecmwf windfields_mod_MOD_readwind_ecmwf; do
  test "$(grep -c " T __${routine}\$" zero-stress-oracle.nm)" = 1
done
ldd zero-stress-oracle > libraries.txt
gfortran --version | sed -n 1p > compiler.txt
if [ -d analyses ]; then
  mkdir genuine
  ./zero-stress-oracle genuine "$PWD/analyses" analyses/members.txt genuine > genuine.log
  test "$(grep -c 'No flux data contained' genuine.log || true)" = 0
fi
mkdir output work
for input in "${F}"/input/*.txt; do
  name=$(basename "${input}" .txt)
  mkdir "work/${name}"
  ./zero-stress-oracle case "${R}/fixtures/meteorology/prepared-flex-extract-v1/synthetic.grib" \
    "${input}" "work/${name}" "output/${name}.txt" > "work/${name}/run.log"
  # The original reports the profile method only on standard output.
  echo "NO_FLUX_DATA $(grep -c 'No flux data contained' "work/${name}/run.log" || true)" >> "output/${name}.txt"
done
