#!/usr/bin/env bash
# #322 regeneration of the #180 and #213 top-boundary observations on one
# qualified FLEXPART 11.2 build. Runs inside the locked oracle image through
# scripts/oracle_release_probe.py: $ORACLE_BUILD holds the read-only original
# objects of the #318 cache entry (or of its independent fresh rebuild).
# The drivers, observers and link recipes are the unchanged #180/#213 ones.
# Only a scratch copy of advance_mod.o changes the ELF visibility of the
# private pushpartdown symbol; its .text bytes are compared before and after.
set -euo pipefail
ROOT="${REPOSITORY:?}"
OUT=/probe
cp "$ROOT/fixtures/interpolation/shared-height-v1/input.txt" "$OUT/input.txt"
prepare_build() {
  local build="$1"
  mkdir -p "$build/upstream"
  cp "$ORACLE_BUILD"/*.o "$ORACLE_BUILD"/*.mod "$build/upstream/"
  export ORACLE_SRC="$build/upstream"
  cp "$ORACLE_SRC/advance_mod.o" "$build/advance_mod.original.o"
  objcopy --dump-section .text="$build/advance-original.text" "$ORACLE_SRC/advance_mod.o"
  objcopy --globalize-symbol=__advance_mod_MOD_pushpartdown "$ORACLE_SRC/advance_mod.o"
  objcopy --dump-section .text="$build/advance-exported.text" "$ORACLE_SRC/advance_mod.o"
  cmp "$build/advance-original.text" "$build/advance-exported.text"
}
record_build() {
  local build="$1"
  objdump -dr "$build/advance_mod.original.o" > "$build/advance-original.disassembly"
  objdump -dr "$ORACLE_SRC/advance_mod.o" > "$build/advance-exported.disassembly"
  objdump -d "$build/w-production-oracle" > "$build/executable.disassembly"
  readelf -a "$build/advance_mod.original.o" > "$build/advance-original.elf"
  readelf -a "$ORACLE_SRC/advance_mod.o" > "$build/advance-exported.elf"
}

mkdir -p "$OUT/direct-180"
prepare_build "$OUT/direct-180/build"
DRIVER="$ROOT/scripts/transport/top_boundary_oracle.f90" \
  bash "$ROOT/scripts/interpolation/w_production_oracle.sh" "$OUT/direct-180/build" \
  "$OUT/input.txt" "$OUT/direct-180/output.txt" > "$OUT/direct-180/driver-build-run.log" 2>&1
record_build "$OUT/direct-180/build"

mkdir -p "$OUT/flagged-213"
prepare_build "$OUT/flagged-213/build"
export DRIVER="$ROOT/scripts/transport/flagged_top_boundary_oracle.f90"
bash "$ROOT/scripts/transport/flagged_top_link.sh" "$OUT/flagged-213/build" \
  "$OUT/input.txt" "$OUT/flagged-213/output.txt" > "$OUT/flagged-213/driver-build-run.log" 2>&1
record_build "$OUT/flagged-213/build"
