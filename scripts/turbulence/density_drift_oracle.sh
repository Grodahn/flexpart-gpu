#!/usr/bin/env bash
# Link the #625 D driver to the verified FLEXPART 11.2 objects and run it once for each density case.
# Runs inside the locked image through oracle_routine_probe.py; the current directory receives output/.
set -euo pipefail
shopt -s extglob
R=/workspace/flexpart-gpu
objects=("${ORACLE_SRC:?}"/!(FLEXPART).o)
test "${#objects[@]}" -gt 20
gfortran -O0 -fopenmp -mcmodel=large -I"${ORACLE_SRC}" "${R}/scripts/turbulence/density_drift_oracle.f90" \
  "${objects[@]}" -L/usr/lib/x86_64-linux-gnu -Wl,-rpath=/usr/lib/x86_64-linux-gnu \
  -leccodes -leccodes_f90 -lm -lnetcdff -o density-drift-oracle
nm density-drift-oracle > density-drift-oracle.nm
for routine in advance_mod_MOD_advance interpol_mod_MOD_interpol_pbl turbulence_mod_MOD_turbulence_pbl; do
  test "$(grep -c " T __${routine}\$" density-drift-oracle.nm)" = 1
done
gfortran --version | sed -n 1p > compiler.txt
mkdir output
for input in "${R}"/fixtures/turbulence/density-drift-625-v1/input/*.txt; do
  ./density-drift-oracle "${input}" "output/$(basename "${input}")"
done
