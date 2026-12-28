#!/usr/bin/env bash
# Link the #635 driver to the verified FLEXPART 11.2 objects and run it. Runs inside the locked
# image through oracle_routine_probe.py; the current directory receives output.txt.
set -euo pipefail
shopt -s extglob
R=/workspace/flexpart-gpu
objects=("${ORACLE_SRC:?}"/!(FLEXPART).o)
test "${#objects[@]}" -gt 20
gfortran -O0 -fopenmp -mcmodel=large -I"${ORACLE_SRC}" "${R}/scripts/turbulence/release_state_oracle.f90" \
  "${objects[@]}" -L/usr/lib/x86_64-linux-gnu -Wl,-rpath=/usr/lib/x86_64-linux-gnu \
  -leccodes -leccodes_f90 -lm -lnetcdff -o release-state-oracle
nm release-state-oracle > release-state-oracle.nm
for routine in initialise_mod_MOD_init_particle advance_mod_MOD_advance turbulence_mod_MOD_hanna \
    turbulence_mod_MOD_windalign random_mod_MOD_gasdev1; do
  test "$(grep -c " T __${routine}\$" release-state-oracle.nm)" = 1
done
sha256sum release-state-oracle > executable.sha256
gfortran --version | sed -n 1p > compiler.txt
./release-state-oracle "${R}/fixtures/turbulence/release-state-635-v1/input.txt" output.txt
