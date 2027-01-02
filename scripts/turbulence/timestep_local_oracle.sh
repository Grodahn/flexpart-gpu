#!/usr/bin/env bash
# Link the #630 driver to the verified FLEXPART 11.2 objects and run it. Runs inside the locked image
# through oracle_routine_probe.py; the current directory receives output.txt.
set -euo pipefail
shopt -s extglob
R=/workspace/flexpart-gpu
objects=("${ORACLE_SRC:?}"/!(FLEXPART).o)
test "${#objects[@]}" -gt 20
gfortran -O0 -fopenmp -mcmodel=large -I"${ORACLE_SRC}" "${R}/scripts/turbulence/timestep_local_oracle.f90" \
  "${objects[@]}" -L/usr/lib/x86_64-linux-gnu -Wl,-rpath=/usr/lib/x86_64-linux-gnu \
  -leccodes -leccodes_f90 -lm -lnetcdff -o timestep-local-oracle
nm timestep-local-oracle > timestep-local-oracle.nm
for routine in advance_mod_MOD_advance turbulence_mod_MOD_turbulence_above_pbl turbulence_mod_MOD_turbulence_pbl \
    turbulence_mod_MOD_hanna random_mod_MOD_ran3; do
  test "$(grep -c " T __${routine}\$" timestep-local-oracle.nm)" = 1
done
sha256sum timestep-local-oracle > executable.sha256
gfortran --version | sed -n 1p > compiler.txt
./timestep-local-oracle "${R}/fixtures/turbulence/timestep-local-steps-630-v1/input.txt" output.txt
