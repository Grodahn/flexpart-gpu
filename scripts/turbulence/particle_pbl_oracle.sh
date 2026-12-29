#!/usr/bin/env bash
# Link the #113 P6 driver to the verified FLEXPART 11.2 objects and run every committed case. Runs
# inside the locked image through oracle_routine_probe.py; the current directory receives output/.
set -euo pipefail
shopt -s extglob
R=/workspace/flexpart-gpu
objects=("${ORACLE_SRC:?}"/!(FLEXPART).o)
test "${#objects[@]}" -gt 20
gfortran -O0 -fopenmp -mcmodel=large -I"${ORACLE_SRC}" "${R}/scripts/turbulence/particle_pbl_oracle.f90" \
  "${objects[@]}" -L/usr/lib/x86_64-linux-gnu -Wl,-rpath=/usr/lib/x86_64-linux-gnu \
  -leccodes -leccodes_f90 -lm -lnetcdff -o particle-pbl-oracle
nm particle-pbl-oracle > particle-pbl-oracle.nm
for routine in interpol_mod_MOD_init_interpol interpol_mod_MOD_interpol_pbl interpol_mod_MOD_interpol_htropo_hmix; do
  test "$(grep -c " T __${routine}\$" particle-pbl-oracle.nm)" = 1
done
gfortran --version | sed -n 1p > compiler.txt
mkdir output
for input in "${R}"/fixtures/turbulence/particle-pbl-113-v1/input/*.txt; do
  ./particle-pbl-oracle "${input}" "output/$(basename "${input}")"
done
