#!/usr/bin/env bash
# Link the #199 weather probe against the verified original objects and run it.
# Mounts: /repo (read-only), /oracle-build (read-only), /weather (read-only), /out (writable).
set -euo pipefail
shopt -s extglob

objects=(/oracle-build/!(FLEXPART).o)
gfortran -O0 -I/oracle-build -fopenmp -mcmodel=large \
    -c /repo/scripts/benchmarks/paired_weather_oracle.f90 -o /tmp/driver.o
gfortran -fopenmp -mcmodel=large /tmp/driver.o "${objects[@]}" \
    -leccodes -leccodes_f90 -lm -lnetcdff -o /tmp/oracle
nm /tmp/driver.o > /tmp/driver.symbols
nm /tmp/oracle > /tmp/oracle.symbols
for symbol in windfields_mod_MOD_gridcheck_ecmwf windfields_mod_MOD_readwind_ecmwf \
    verttransform_mod_MOD_verttransform_ecmwf; do
    grep -Eq " U __${symbol}$" /tmp/driver.symbols
    grep -Eq " T __${symbol}$" /tmp/oracle.symbols
done
/tmp/oracle /weather /out/original-fields.bin "$@" > /out/original-fields.log
