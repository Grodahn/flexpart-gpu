#!/usr/bin/env bash
# Build the direct #266 reader driver in the pinned Fortran oracle container.
set -euo pipefail

root=$(cd "$(dirname "$0")/../.." && pwd)
checkout=$(cd "${1:?missing FLEXPART checkout}" && pwd)
output=${2:?missing new output directory}
mkdir "$output"
output=$(cd "$output" && pwd)
pin=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["pinned_commit"])' \
  "$root/reference/flexpart-11.1.json")
export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0="$checkout"

verify_checkout() {
  test "$(git -C "$checkout" rev-parse HEAD)" = "$pin"
  test -z "$(git -C "$checkout" status --porcelain --untracked-files=all)"
  git -C "$checkout" rev-parse HEAD
}

verify_checkout > "$output/checkout-before.txt"
mkdir "$output/upstream"
git -C "$checkout" archive HEAD:src | tar -x -C "$output/upstream"
cd "$output/upstream"
find . -type f -print0 | sort -z | xargs -0 sha256sum > "$output/pristine-src.sha256"
gfortran --version > "$output/compiler-version.txt"
dpkg-query -W libeccodes0 libeccodes-dev libnetcdff-dev > "$output/libraries.txt"
make -f makefile_gfortran FC=gfortran eta=no arch=x86-64 -j4 > "$output/build.log" 2>&1
sha256sum --quiet -c "$output/pristine-src.sha256"
shopt -s extglob
objects=(!(FLEXPART).o)
gfortran -O0 -I. -fopenmp -mcmodel=large "$root/scripts/etex/era5_reader_oracle.f90" \
  "${objects[@]}" -leccodes -leccodes_f90 -lm -lnetcdff -o "$output/era5-reader-oracle"
nm "$output/era5-reader-oracle" > "$output/reader.nm"
grep -q '__windfields_mod_MOD_gridcheck_ecmwf' "$output/reader.nm"
grep -q '__windfields_mod_MOD_readwind_ecmwf' "$output/reader.nm"
sha256sum "${objects[@]}" "$root/scripts/etex/era5_reader_oracle.f90" \
  "$output/era5-reader-oracle" > "$output/build.sha256"
verify_checkout > "$output/checkout-after.txt"
