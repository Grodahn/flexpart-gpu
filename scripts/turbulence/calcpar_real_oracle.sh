#!/usr/bin/env bash
# Link the #63 driver to the verified FLEXPART 11.2 objects and run calcpar on the columns of #667.
# Runs inside the locked image through oracle_routine_probe.py. The current directory holds columns.txt
# of calcpar_real.py and receives output.txt.
set -euo pipefail
shopt -s extglob
R=/workspace/flexpart-gpu
objects=("${ORACLE_SRC:?}"/!(FLEXPART|getfields_mod).o)
test "${#objects[@]}" -gt 20
# calcpar is private. Only its symbol binding changes in the copy; every section keeps its bytes.
objcopy --globalize-symbol=__getfields_mod_MOD_calcpar "${ORACLE_SRC}/getfields_mod.o" getfields_mod.o
cmp <(objdump -s "${ORACLE_SRC}/getfields_mod.o" | tail -n +4) <(objdump -s getfields_mod.o | tail -n +4)
gfortran -O0 -fopenmp -mcmodel=large -I"${ORACLE_SRC}" "${R}/scripts/turbulence/convective_oracle.f90" \
  getfields_mod.o "${objects[@]}" -L/usr/lib/x86_64-linux-gnu -Wl,-rpath=/usr/lib/x86_64-linux-gnu \
  -leccodes -leccodes_f90 -lm -lnetcdff -o convective-oracle
nm convective-oracle > convective-oracle.nm
test "$(grep -c " T __getfields_mod_MOD_calcpar\$" convective-oracle.nm)" = 1
gfortran --version | sed -n 1p > compiler.txt
./convective-oracle columns.txt output.txt > convective-oracle.log
