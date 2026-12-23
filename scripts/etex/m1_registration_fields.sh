#!/usr/bin/env bash
# Build and run the #292 original field probe inside the locked FLEXPART 11.2 image.
# Called by scripts/corpus/m1_registration.py through scripts/oracle_routine_probe.py:
#   m1_registration_fields.sh <directory below the output mount> [query file name]
# The directory holds the analyses in readers/<member>/complete.grib.
set -euo pipefail
shopt -s extglob

work=$PWD/${1:?work directory required}
queries=${2:+$work/$2}
driver=/workspace/flexpart-gpu/scripts/etex/m1_registration_fields_oracle.f90
objects=("$ORACLE_SRC"/!(FLEXPART).o)
mkdir "$work/build" "$work/output"
gfortran -O0 -I"$ORACLE_SRC" -fopenmp -mcmodel=large -c "$driver" -o "$work/build/driver.o"
gfortran -fopenmp -mcmodel=large "$work/build/driver.o" "${objects[@]}" \
    -leccodes -leccodes_f90 -lm -lnetcdff -o "$work/build/oracle"
# The driver must call the original routines and link them from the original objects.
objdump -dr "$work/build/driver.o" > "$work/build/call-sites.txt"
for symbol in windfields_mod_MOD_readwind_ecmwf verttransform_mod_MOD_verttransform_ecmwf \
    interpol_mod_MOD_interpol_wind interpol_mod_MOD_interpol_wind_short interpol_mod_MOD_interpol_pbl \
    interpol_mod_MOD_interpol_pbl_short; do
    grep -Eq "R_X86_64_.*__${symbol}([+-]|$)" "$work/build/call-sites.txt"
    nm "$work/build/oracle" | grep -E " T __${symbol}$"
done > "$work/build/linked-routines.txt"
rm "$work/build/call-sites.txt"
"$work/build/oracle" "$work/readers" "$work/output" "$queries" > "$work/output/run.log"
(cd "$work" && sha256sum build/* output/*) > "$work/receipt.sha256"
