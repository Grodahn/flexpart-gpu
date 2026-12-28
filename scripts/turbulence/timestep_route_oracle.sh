#!/usr/bin/env bash
# Link the #630 timestep driver to the verified FLEXPART 11.2 objects and run it. Runs inside the locked
# image through oracle_routine_probe.py; the current directory receives output.txt.
set -euo pipefail
shopt -s extglob
R=/workspace/flexpart-gpu
objects=("${ORACLE_SRC:?}"/!(FLEXPART).o)
test "${#objects[@]}" -gt 20
gfortran -O0 -fopenmp -mcmodel=large -I"${ORACLE_SRC}" "${R}/scripts/turbulence/timestep_route_oracle.f90" \
  "${objects[@]}" -L/usr/lib/x86_64-linux-gnu -Wl,-rpath=/usr/lib/x86_64-linux-gnu \
  -leccodes -leccodes_f90 -lm -lnetcdff -o timestep-route-oracle
nm timestep-route-oracle > timestep-route-oracle.nm
for routine in advance_mod_MOD_advance turbulence_mod_MOD_turbulence_pbl turbulence_mod_MOD_hanna \
    random_mod_MOD_ran3 random_mod_MOD_gasdev1; do
  test "$(grep -c " T __${routine}\$" timestep-route-oracle.nm)" = 1
done
sha256sum timestep-route-oracle > executable.sha256
gfortran --version | sed -n 1p > compiler.txt
./timestep-route-oracle "${R}/fixtures/turbulence/timestep-route-630-v1/input.txt" output.txt
