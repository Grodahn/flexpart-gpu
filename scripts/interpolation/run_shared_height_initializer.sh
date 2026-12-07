#!/usr/bin/env bash
# Execute the pinned initializer using the verified #266 original-reader build.
set -euo pipefail

root=$(cd "$(dirname "$0")/../.." && pwd)
reader_build=$(cd "${1:?missing #266 reader build}" && pwd)
output=$(cd "${2:?missing staged initializer inputs}" && pwd)
pin=c70586c2b7f5258850705325881c61f557ea9bd8
test "$(cat "$reader_build/checkout-before.txt")" = "$pin"
cmp "$reader_build/checkout-before.txt" "$reader_build/checkout-after.txt"
for name in era5 ordering first no_match; do
  test -s "$output/$name.input"
  test ! -e "$output/$name.output"
done
test ! -e "$output/shared-height-initializer-oracle"
echo "a6957befbbb480b8f082d67e89de6b9392a48c57d06abfde3498b85e6c6078c9  $reader_build/build.sha256" | sha256sum --quiet -c -
echo "d51fdce69de1f54aac137a534633def59f0bf113da0e41df9f12a32cc19dde19  $reader_build/pristine-src.sha256" | sha256sum --quiet -c -
cd "$reader_build/upstream"
sha256sum --quiet -c "$reader_build/pristine-src.sha256"
mapfile -t objects < <(awk '$2 ~ /[.]o$/ {print $2}' "$reader_build/build.sha256")
test "${#objects[@]}" -gt 0
grep -E '  [^ ]+[.]o$' "$reader_build/build.sha256" | sha256sum --quiet -c -
binary="$output/shared-height-initializer-oracle"
driver="$root/scripts/interpolation/shared_height_initializer_oracle.f90"
gfortran -O0 -I. -fopenmp -mcmodel=large -c "$driver" -o "$output/driver.o"
gfortran -fopenmp -mcmodel=large "$output/driver.o" "${objects[@]}" -leccodes -leccodes_f90 -lm -lnetcdff -o "$binary"
gfortran --version | sed -n '1p' > "$output/compiler.txt"
objdump -dr --disassemble=MAIN__ "$output/driver.o" > "$output/call-sites.txt"
for routine in verttransform_init verttransform_ecmwf_heights; do
  grep -Eq "R_X86_64_.*__verttransform_mod_MOD_${routine}([+-]|$)" "$output/call-sites.txt"
  nm "$binary" | grep -E " T __verttransform_mod_MOD_${routine}$" >> "$output/linked-routines.txt"
done
for name in era5 ordering first no_match; do
  OMP_NUM_THREADS=1 "$binary" "$output/$name.input" "$output/$name.output"
done
cd "$output"
sha256sum --quiet -c "$root/fixtures/interpolation/shared-height-initializer-v1/oracle-output.sha256.txt"
sha256sum "$binary" "$driver" "$reader_build/upstream/verttransform_mod.f90" \
  driver.o compiler.txt call-sites.txt linked-routines.txt inputs.json ./*.input ./*.output > run.sha256
