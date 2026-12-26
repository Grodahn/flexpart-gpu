#!/usr/bin/env bash
# Link the #500 driver to the verified FLEXPART 11.2 objects and run it. Runs inside the locked
# image through oracle_routine_probe.py; the current directory receives output.txt.
set -euo pipefail
shopt -s extglob
R=/workspace/flexpart-gpu
objects=("${ORACLE_SRC:?}"/!(FLEXPART).o)
test "${#objects[@]}" -gt 20
gfortran -O0 -fopenmp -mcmodel=large -I"${ORACLE_SRC}" "${R}/scripts/turbulence/substep_oracle.f90" \
  "${objects[@]}" -L/usr/lib/x86_64-linux-gnu -Wl,-rpath=/usr/lib/x86_64-linux-gnu \
  -leccodes -leccodes_f90 -lm -lnetcdff -o substep-oracle
nm substep-oracle > substep-oracle.nm
for routine in hanna hanna_short turbulence_pbl; do
  test "$(grep -c " T __turbulence_mod_MOD_${routine}\$" substep-oracle.nm)" = 1
done
gfortran --version | sed -n 1p > compiler.txt
./substep-oracle "${R}/fixtures/turbulence/substep-500-v1/input.txt" output.txt
