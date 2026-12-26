#!/usr/bin/env bash
# Link the #625 driver to the verified FLEXPART 11.2 objects and run every committed case. Runs
# inside the locked image through oracle_routine_probe.py; the current directory receives output/.
# If the directory analyses/ exists, the complete prepared grid is read first and writes grid/.
set -euo pipefail
shopt -s extglob
R=/workspace/flexpart-gpu
F="${R}/fixtures/turbulence/density-gradient-625-v1"
objects=("${ORACLE_SRC:?}"/!(FLEXPART).o)
test "${#objects[@]}" -gt 20
gfortran -O0 -fopenmp -mcmodel=large -I"${ORACLE_SRC}" "${R}/scripts/turbulence/density_gradient_oracle.f90" \
  "${objects[@]}" -L/usr/lib/x86_64-linux-gnu -Wl,-rpath=/usr/lib/x86_64-linux-gnu \
  -leccodes -leccodes_f90 -lm -lnetcdff -o density-gradient-oracle
nm density-gradient-oracle > density-gradient-oracle.nm
for routine in verttransform_mod_MOD_verttransform_ecmwf verttransform_mod_MOD_verttransform_ecmwf_heights \
    interpol_mod_MOD_interpol_pbl interpol_mod_MOD_interpol_pbl_misslev \
    interpol_mod_MOD_interpol_pbl_short turbulence_mod_MOD_turbulence_pbl; do
  test "$(grep -c " T __${routine}\$" density-gradient-oracle.nm)" = 1
done
gfortran --version | sed -n 1p > compiler.txt
if [ -d analyses ]; then
  mkdir grid
  ./density-gradient-oracle grid "$PWD/analyses" "${F}/real-queries.txt" grid > grid/run.log
fi
mkdir output
for input in "${F}"/input/*.txt; do
  # One process per case: verttransform_ecmwf defines the common heights once per process.
  ./density-gradient-oracle columns "${input}" "output/$(basename "${input}")"
done
