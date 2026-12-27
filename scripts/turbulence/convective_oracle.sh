#!/usr/bin/env bash
# Link the #63 driver to the verified FLEXPART 11.2 objects and run it. Runs inside the locked image
# through oracle_routine_probe.py; the current directory receives output.txt and failure.txt.
set -euo pipefail
shopt -s extglob
R=/workspace/flexpart-gpu
F="${R}/fixtures/turbulence/convective-pbl-63-v1"
objects=("${ORACLE_SRC:?}"/!(FLEXPART|getfields_mod).o)
test "${#objects[@]}" -gt 20
# calcpar is private. Only its symbol binding changes in the copy; every section keeps its bytes.
objcopy --globalize-symbol=__getfields_mod_MOD_calcpar "${ORACLE_SRC}/getfields_mod.o" getfields_mod.o
cmp <(objdump -s "${ORACLE_SRC}/getfields_mod.o" | tail -n +4) <(objdump -s getfields_mod.o | tail -n +4)
gfortran -O0 -fopenmp -mcmodel=large -I"${ORACLE_SRC}" "${R}/scripts/turbulence/convective_oracle.f90" \
  getfields_mod.o "${objects[@]}" -L/usr/lib/x86_64-linux-gnu -Wl,-rpath=/usr/lib/x86_64-linux-gnu \
  -leccodes -leccodes_f90 -lm -lnetcdff -o convective-oracle
nm convective-oracle > convective-oracle.nm
for routine in getfields_mod_MOD_calcpar pbl_profile_mod_MOD_pbl_profile cbl_mod_MOD_cbl \
  cbl_mod_MOD_reinit_particle cbl_mod_MOD_init_cbl_vel turbulence_mod_MOD_turbulence_pbl \
  turbulence_mod_MOD_hanna advance_mod_MOD_advance readoptions_mod_MOD_readcommand; do
  test "$(grep -c " T __${routine}\$" convective-oracle.nm)" = 1
done
gfortran --version | sed -n 1p > compiler.txt
./convective-oracle "${F}/input.txt" output.txt > convective-oracle.log
# A column without a stable layer must stop the original.
if ./convective-oracle "${F}/failure-input.txt" failure-output.txt failure > failure.log 2>&1; then
  echo "the original accepted a column without a stable layer" >&2; exit 1
fi
grep -hoE "richardson not working, no stable layer|calcpar: richardson computation failed" failure.log | sort -u > failure.txt
test "$(wc -l < failure.txt)" = 2
