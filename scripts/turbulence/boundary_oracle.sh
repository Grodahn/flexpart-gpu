#!/usr/bin/env bash
# Link the #62 boundary driver to the verified FLEXPART 11.2 objects and run it. Runs inside
# the locked image through oracle_routine_probe.py; the current directory receives output.txt.
set -euo pipefail
shopt -s extglob
R=/workspace/flexpart-gpu
objects=("${ORACLE_SRC:?}"/!(FLEXPART).o)
test "${#objects[@]}" -gt 20
gfortran -O0 -fopenmp -mcmodel=large -I"${ORACLE_SRC}" "${R}/scripts/turbulence/boundary_oracle.f90" \
  "${objects[@]}" -L/usr/lib/x86_64-linux-gnu -Wl,-rpath=/usr/lib/x86_64-linux-gnu \
  -leccodes -leccodes_f90 -lm -lnetcdff -o boundary-oracle
nm boundary-oracle > boundary-oracle.nm
# The boundary operations must come from the original objects, not from this driver.
for routine in turbulence_pbl hanna hanna_short; do
  test "$(grep -c " T __turbulence_mod_MOD_${routine}\$" boundary-oracle.nm)" = 1
done
# The verified objects inline adv_in_pbl, adv_above_pbl and petterssen_corr into advance, so only
# the entry point and the still separate pushpartdown carry a symbol of their own.
for routine in advance pushpartdown; do
  test "$(grep -c " [tT] __advance_mod_MOD_${routine}\$" boundary-oracle.nm)" = 1
done
for routine in adv_in_pbl adv_above_pbl petterssen_corr; do
  test "$(grep -c "__advance_mod_MOD_${routine}\$" boundary-oracle.nm)" = 0
done
gfortran --version | sed -n 1p > compiler.txt
./boundary-oracle \
  "${R}/fixtures/turbulence/vertical-boundaries-62-v1/turbulence-input.txt" \
  "${R}/fixtures/turbulence/vertical-boundaries-62-v1/chain-input.txt" \
  output.txt
