#!/usr/bin/env bash
# Link the #30 driver to the same pinned objects as the #266 original reader.
set -euo pipefail

root=$(cd "$(dirname "$0")/../.." && pwd)
reader_build=$(cd "${1:?missing verified #266 reader build directory}" && pwd)
output=${2:?missing output executable path}
driver=${3:-"$root/scripts/vertical/direct_oracle_driver.f90"}
pin=c70586c2b7f5258850705325881c61f557ea9bd8
test "$(cat "$reader_build/checkout-before.txt")" = "$pin"
cmp "$reader_build/checkout-before.txt" "$reader_build/checkout-after.txt"
echo "a6957befbbb480b8f082d67e89de6b9392a48c57d06abfde3498b85e6c6078c9  $reader_build/build.sha256" | sha256sum --quiet -c -
echo "d51fdce69de1f54aac137a534633def59f0bf113da0e41df9f12a32cc19dde19  $reader_build/pristine-src.sha256" | sha256sum --quiet -c -
cd "$reader_build/upstream"
sha256sum --quiet -c "$reader_build/pristine-src.sha256"
mapfile -t objects < <(awk '$2 ~ /[.]o$/ {print $2}' "$reader_build/build.sha256")
test "${#objects[@]}" -gt 0
grep -E '  [^ ]+[.]o$' "$reader_build/build.sha256" | sha256sum --quiet -c -
gfortran -O0 -I. -fopenmp -mcmodel=large "$driver" \
  "${objects[@]}" -leccodes -leccodes_f90 -lm -lnetcdff -o "$output"
nm "$output" > "$output.nm"
grep -q __verttransform_mod_MOD_verttransform_ecmwf_heights "$output.nm"
sha256sum "$output"
