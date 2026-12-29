#!/usr/bin/env bash
# Link the #651 driver to the verified FLEXPART 11.2 objects and run it. Runs inside the locked image
# through oracle_routine_probe.py; the current directory receives output.txt.
set -euo pipefail
shopt -s extglob
R=/workspace/flexpart-gpu
F="${R}/fixtures/meteorology/tropopause-651-v1"
objects=("${ORACLE_SRC:?}"/!(FLEXPART|getfields_mod).o)
test "${#objects[@]}" -gt 20
# calcpar is private. Only its symbol binding changes in the copy; every section keeps its bytes.
objcopy --globalize-symbol=__getfields_mod_MOD_calcpar "${ORACLE_SRC}/getfields_mod.o" getfields_mod.o
cmp <(objdump -s "${ORACLE_SRC}/getfields_mod.o" | tail -n +4) <(objdump -s getfields_mod.o | tail -n +4)
gfortran -O0 -fopenmp -mcmodel=large -I"${ORACLE_SRC}" "${R}/scripts/meteorology/tropopause_oracle.f90" \
  getfields_mod.o "${objects[@]}" -L/usr/lib/x86_64-linux-gnu -Wl,-rpath=/usr/lib/x86_64-linux-gnu \
  -leccodes -leccodes_f90 -lm -lnetcdff -o tropopause-oracle
nm tropopause-oracle > tropopause-oracle.nm
for routine in getfields_mod_MOD_calcpar verttransform_mod_MOD_verttransform_ecmwf_heights; do
  test "$(grep -c " T __${routine}\$" tropopause-oracle.nm)" = 1
done
sha256sum tropopause-oracle > executable.sha256
gfortran --version | sed -n 1p > compiler.txt
./tropopause-oracle output.txt "${F}/real-columns.txt" "${F}/synthetic-columns.txt" > tropopause-oracle.log
