#!/usr/bin/env bash
# Link the #650 driver to the verified FLEXPART 11.2 objects and run it. Runs inside the locked image
# through oracle_routine_probe.py; the current directory receives output.txt.
set -euo pipefail
shopt -s extglob
R=/workspace/flexpart-gpu
objects=("${ORACLE_SRC:?}"/!(FLEXPART).o)
test "${#objects[@]}" -gt 20
gfortran -O0 -fopenmp -mcmodel=large -I"${ORACLE_SRC}" "${R}/scripts/turbulence/release_above_oracle.f90" \
  "${objects[@]}" -L/usr/lib/x86_64-linux-gnu -Wl,-rpath=/usr/lib/x86_64-linux-gnu \
  -leccodes -leccodes_f90 -lm -lnetcdff -o release-above-oracle
nm release-above-oracle > release-above-oracle.nm
for routine in advance_mod_MOD_advance initialise_mod_MOD_init_particle turbulence_mod_MOD_turbulence_above_pbl \
    turbulence_mod_MOD_turbulence_pbl turbulence_mod_MOD_hanna turbulence_mod_MOD_windalign random_mod_MOD_ran3; do
  test "$(grep -c " T __${routine}\$" release-above-oracle.nm)" = 1
done
sha256sum release-above-oracle > executable.sha256
gfortran --version | sed -n 1p > compiler.txt
./release-above-oracle "${R}/fixtures/turbulence/release-above-650-v1/input.txt" output.txt
