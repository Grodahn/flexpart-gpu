#!/usr/bin/env bash
# Link oracle.f90 to the verified FLEXPART 11.2 objects and run it. Runs inside the locked image through
# oracle_routine_probe.py; the current directory has input/ (copied analyses, cells) and receives output/.
set -euo pipefail
shopt -s extglob
R=/workspace/flexpart-gpu/docs/research/era5-input-domain-614
objects=("${ORACLE_SRC:?}"/!(FLEXPART|getfields_mod).o)
test "${#objects[@]}" -gt 20
# calcpar is private. Only its symbol binding changes in the copy; every section keeps its bytes.
objcopy --globalize-symbol=__getfields_mod_MOD_calcpar "${ORACLE_SRC}/getfields_mod.o" getfields_mod.o
cmp <(objdump -s "${ORACLE_SRC}/getfields_mod.o" | tail -n +4) <(objdump -s getfields_mod.o | tail -n +4)
gfortran -O0 -fopenmp -mcmodel=large -I"${ORACLE_SRC}" "${R}/oracle.f90" getfields_mod.o "${objects[@]}" \
  -L/usr/lib/x86_64-linux-gnu -Wl,-rpath=/usr/lib/x86_64-linux-gnu -leccodes -leccodes_f90 -lm -lnetcdff -o humidity-oracle
nm humidity-oracle > humidity-oracle.nm
for routine in windfields_mod_MOD_readwind_ecmwf getfields_mod_MOD_calcpar verttransform_mod_MOD_verttransform_ecmwf; do
  test "$(grep -c " T __${routine}\$" humidity-oracle.nm)" = 1
done
sha256sum humidity-oracle > executable.sha256
gfortran --version | sed -n 1p > compiler.txt
ulimit -s unlimited
mkdir output
run() { # name, arguments: a non-zero end of an invalid control is a result, not a failure of the script
  local name=$1; shift; local code=0
  timeout 300 ./humidity-oracle "$@" > "output/${name}.txt" 2> "output/${name}.err" || code=$?
  echo "${code}" > "output/${name}.exit"
}
throttle() { while [ "$(jobs -rp | wc -l)" -ge 4 ]; do wait -n || true; done; }
for file in input/reader-*.grib; do
  name=$(basename "${file}" .grib); throttle
  run "${name}" reader input/ "$(basename "${file}")" "input/${name#reader-}.cells" &
done
for case in zero observed-negative positive-magnitude small-positive boundary-layer-negative \
    invalid-minus-0.01 invalid-minus-2 invalid-nan invalid-9999; do
  throttle; run "chain-2018123006-${case}" chain input/ 2018123006.grib input/2018123006.cells "${case}" &
done
for day in 2019010403 2019010409; do
  throttle; run "chain-${day}-observed-negative" chain input/ "${day}.grib" "input/${day}.cells" observed-negative &
done
throttle; run chain-base-observed-negative chain input/ base.grib input/2018123006.cells observed-negative &
wait
