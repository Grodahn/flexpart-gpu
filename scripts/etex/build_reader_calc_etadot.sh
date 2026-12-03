#!/usr/bin/env bash
# Build the #70 calc_etadot binary from the original flex_extract checkout.
set -euo pipefail

root=$(cd "$(dirname "$0")/../.." && pwd)
checkout=$(cd "${1:?missing flex_extract checkout}" && pwd)
output=${2:?missing new output directory}
mkdir "$output"
output=$(cd "$output" && pwd)
pin=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["pinned_commit"])' \
  "$root/reference/flex-extract.json")
export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0="$checkout"

verify_checkout() {
  test "$(git -C "$checkout" rev-parse HEAD)" = "$pin"
  test -z "$(git -C "$checkout" status --porcelain --untracked-files=all)"
  git -C "$checkout" rev-parse HEAD
}

verify_checkout > "$output/checkout-before.txt"
mkdir "$output/upstream"
cd "$output/upstream"
git -C "$checkout" archive HEAD:Source/Fortran | tar -x
find . -type f -print0 | sort -z | xargs -0 sha256sum > "$output/pristine-src.sha256"
gfortran --version > "$output/compiler-version.txt"
dpkg-query -W libeccodes0 libeccodes-dev libemos-dev > "$output/libraries.txt"
make -f makefile_fast \
  LIB='-Bstatic -leccodes_f90_static -leccodes_static -Bdynamic -lemosR64 -lm -lpng -laec -lopenjp2' \
  INC='-I. -I/usr/lib/x86_64-linux-gnu/fortran/gfortran-mod-15' \
  calc_etadot_fast.out > "$output/build.log" 2>&1
sha256sum --quiet -c "$output/pristine-src.sha256"
sha256sum calc_etadot_fast.out > "$output/build.sha256"
verify_checkout > "$output/checkout-after.txt"
