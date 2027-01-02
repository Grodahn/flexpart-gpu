#!/usr/bin/env bash
# The #650 ensemble of the original from the initial states of the seed instrument (#744). Runs inside the locked image
# through oracle_routine_probe.py, with a view that holds the objects of the instrument; the current directory gets the
# output for each identity. The driver is that of #650 with three other lines: the table seed gets the offset of the
# instrument, and the applied initial state is printed in the form of the instrument.
#
#   seeded_release_ensemble.sh <identity>...
set -euo pipefail
shopt -s extglob
R=/workspace/flexpart-gpu
source_file="${R}/scripts/turbulence/release_ensemble_oracle.f90"
sed -e 's/^  use random_mod, only: alloc_random,/  use random_mod, only: validation_seed_offset, iseed2, alloc_random,/' \
  -e "s/^    idummy=-320\$/    idummy=-320-validation_seed_offset()\n    write(*,'(A,3(1X,I0))') 'VALIDATION_RNG_INITIAL_STATE', iseed1(0), iseed2(0), idummy/" \
  "${source_file}" > driver.f90
# Two lines are replaced and one is added.
test "$(diff "${source_file}" driver.f90 | grep -c '^<')" = 2
test "$(diff "${source_file}" driver.f90 | grep -c '^>')" = 3
objects=("${ORACLE_SRC:?}"/!(FLEXPART).o)
test "${#objects[@]}" -gt 20
gfortran -O0 -fopenmp -mcmodel=large -I"${ORACLE_SRC}" driver.f90 "${objects[@]}" -L/usr/lib/x86_64-linux-gnu \
  -Wl,-rpath=/usr/lib/x86_64-linux-gnu -leccodes -leccodes_f90 -lm -lnetcdff -o driver
nm driver > driver.nm
for routine in initialise_mod_MOD_init_particle turbulence_mod_MOD_hanna interpol_mod_MOD_interpol_pbl \
    random_mod_MOD_gasdev1 random_mod_MOD_ran3 random_mod_MOD_validation_seed_offset; do
  test "$(grep -c " T __${routine}\$" driver.nm)" = 1
done
sha256sum driver > executable.sha256
sha256sum driver.f90 > driver.sha256
gfortran --version | sed -n 1p > compiler.txt
input="${R}/fixtures/turbulence/release-ensemble-650-v1/input.txt"
unset FLEXPART_VALIDATION_SEED
./driver "${input}" output-default.txt > state-default.txt
for identity in "$@"; do
  FLEXPART_VALIDATION_SEED="${identity}" ./driver "${input}" "output-${identity}.txt" > "state-${identity}.txt"
done
rm driver driver.nm
