#!/usr/bin/env bash
# Link the #270 reference probe against the same audited objects as the #266 reader.
set -euo pipefail

root=$(cd "$(dirname "$0")/../.." && pwd)
reader_build=$(cd "${1:?missing #266 reader build}" && pwd)
reader_replay=$(cd "${2:?missing #266 reader replay}" && pwd)
output=$(cd "${3:?missing empty output directory}" && pwd)
pin=c70586c2b7f5258850705325881c61f557ea9bd8
test "$(cat "$reader_build/checkout-before.txt")" = "$pin"
cmp "$reader_build/checkout-before.txt" "$reader_build/checkout-after.txt"
test -z "$(ls -A "$output")"
echo "a6957befbbb480b8f082d67e89de6b9392a48c57d06abfde3498b85e6c6078c9  $reader_build/build.sha256" | sha256sum --quiet -c -
echo "d51fdce69de1f54aac137a534633def59f0bf113da0e41df9f12a32cc19dde19  $reader_build/pristine-src.sha256" | sha256sum --quiet -c -
cd "$reader_build/upstream"
sha256sum --quiet -c "$reader_build/pristine-src.sha256"
mapfile -t objects < <(awk '$2 ~ /[.]o$/ {print $2}' "$reader_build/build.sha256")
test "${#objects[@]}" -gt 0
grep -E '  [^ ]+[.]o$' "$reader_build/build.sha256" | sha256sum --quiet -c -
binary="$output/era5-petterssen-oracle"
driver="$root/scripts/interpolation/era5_petterssen_oracle.f90"
gfortran -O0 -I. -fopenmp -mcmodel=large -c "$driver" -o "$output/driver.o"
gfortran -fopenmp -mcmodel=large "$output/driver.o" "${objects[@]}" -leccodes -leccodes_f90 -lm -lnetcdff -o "$binary"
objdump -dr "$output/driver.o" > "$output/call-sites.txt"
for symbol in windfields_mod_MOD_readwind_ecmwf verttransform_mod_MOD_verttransform_ecmwf \
  interpol_mod_MOD_interpol_wind interpol_mod_MOD_interpol_wind_short; do
  grep -Eq "R_X86_64_.*__${symbol}([+-]|$)" "$output/call-sites.txt"
  nm "$binary" | grep -E " T __${symbol}$" >> "$output/linked-routines.txt"
done
gfortran --version | sed -n '1p' > "$output/compiler.txt"
OMP_NUM_THREADS=1 OMP_THREAD_LIMIT=1 "$binary" "$reader_replay" "$output"
cd "$output"
sha256sum era5-petterssen-oracle oracle.txt ./*.uv.f32 > outputs.sha256
sha256sum --quiet -c "$root/fixtures/etex/petterssen-v1/oracle-outputs.sha256.txt"
sha256sum "$driver" "$reader_build/build.sha256" "$reader_build/pristine-src.sha256" \
  "$reader_replay"/*/complete.grib driver.o compiler.txt call-sites.txt linked-routines.txt > inputs.sha256