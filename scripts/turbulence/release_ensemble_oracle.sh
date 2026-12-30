#!/usr/bin/env bash
# Link the #650 driver to the verified FLEXPART 11.2 objects and run it. Runs inside the locked
# image through oracle_routine_probe.py; the current directory receives output.txt.
set -euo pipefail
shopt -s extglob
R=/workspace/flexpart-gpu
objects=("${ORACLE_SRC:?}"/!(FLEXPART).o)
test "${#objects[@]}" -gt 20
gfortran -O0 -fopenmp -mcmodel=large -I"${ORACLE_SRC}" "${R}/scripts/turbulence/release_ensemble_oracle.f90" \
  "${objects[@]}" -L/usr/lib/x86_64-linux-gnu -Wl,-rpath=/usr/lib/x86_64-linux-gnu \
  -leccodes -leccodes_f90 -lm -lnetcdff -o release-ensemble-oracle
nm release-ensemble-oracle > release-ensemble-oracle.nm
for routine in initialise_mod_MOD_init_particle turbulence_mod_MOD_hanna interpol_mod_MOD_interpol_pbl \
    random_mod_MOD_gasdev1 random_mod_MOD_ran3; do
  test "$(grep -c " T __${routine}\$" release-ensemble-oracle.nm)" = 1
done
sha256sum release-ensemble-oracle > executable.sha256
gfortran --version | sed -n 1p > compiler.txt
./release-ensemble-oracle "${R}/fixtures/turbulence/release-ensemble-650-v1/input.txt" output.txt
