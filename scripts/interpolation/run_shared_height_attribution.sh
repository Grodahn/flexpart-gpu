#!/usr/bin/env bash
# Observe the README-pinned reader and trace a baseline-checked copy of the routine.
set -euo pipefail

root=$(cd "$(dirname "$0")/../.." && pwd)
build=$(cd "${1:?missing verified #266 reader build}" && pwd)
reader=$(cd "${2:?missing verified #266 reader replay}" && pwd)
out=$(cd "${3:?missing empty output directory}" && pwd)
test -z "$(ls -A "$out")"
echo "e77663b63b6e0a6a421ae0d47f05db1c6d0dd82d4f4e02a81a921506dedb4bfd  $reader/1994102321/complete.grib" |
  sha256sum --quiet -c -
driver="$root/scripts/interpolation/shared_height_attribution_oracle.f90"
bash "$root/scripts/etex/build_eta_w_geometry_oracle.sh" "$build" "$out/oracle" "$driver"
export OMP_NUM_THREADS=1 OMP_THREAD_LIMIT=1
"$out/oracle" "$reader" "$out/original.f32" >"$out/original.log"

# Mirror the original #266 compile flags for the traced routine. The only replaced
# object is verttransform_mod.o. Keep the receipt and verify the full output bytes.
cd "$build/upstream"
mapfile -t objects < <(awk '$2 ~ /[.]o$/ && $2 != "verttransform_mod.o" {print $2}' "$build/build.sha256")
mkdir "$out/instrumented"
python3 - "$out/instrumented/verttransform_mod.f90" <<'PY'
from pathlib import Path
import sys

source = Path("verttransform_mod.f90").read_text()
start = source.index("subroutine verttransform_ecmwf_heights(")
end = source.index("end subroutine verttransform_ecmwf_heights", start)
routine = source[start:end]

def insert_after(source, anchor, addition):
    if source.count(anchor) != 1:
        raise SystemExit(f"ambiguous trace anchor: {anchor}")
    return source.replace(anchor, anchor + "\n" + addition)

routine = insert_after(routine, "      prsh_tmp(ix,jy,1)=ps_tmp(ix,jy)",
    """      if (nxlim==64 .and. ix==44 .and. jy==0) then
        write(*,'(a,i4,1x,z8.8)') 'TRACE311 ',1,transfer(tvold,0)
      endif""")
# Trace before the state update so pressure and virtual-temperature operands
# come from the original routine's live values. Re-evaluate the rounded
# expressions for reporting without using them to compute the original height.
anchor = "        tvold=tv\n        pold=pint"
if routine.count(anchor) != 1:
    raise SystemExit("ambiguous integration trace anchor")
routine = routine.replace(anchor, """        if (nxlim==64 .and. ix==44 .and. jy==0) then
          write(*,'(a,i4,9(1x,z8.8))') 'TRACE311 ',kz, &
            transfer(pold,0),transfer(pint,0),transfer(tvold,0),transfer(tv,0), &
            transfer(pold/pint,0),transfer(log(pold/pint),0),transfer(tv-tvold,0), &
            transfer(tv/tvold,0),transfer(log(tv/tvold),0)
        endif
""" + anchor)
Path(sys.argv[1]).write_text(source[:start] + routine + source[end:])
PY
gfortran -O3 -m64 -cpp -mcmodel=large -DUSE_NCF -UETA -g -fopenmp -march=x86-64 -Duseomp \
  -I . -J "$out/instrumented" -c "$out/instrumented/verttransform_mod.f90" \
  -o "$out/instrumented/verttransform_mod.o"
gfortran -O0 -I . -fopenmp -mcmodel=large "$driver" "$out/instrumented/verttransform_mod.o" \
  "${objects[@]}" -leccodes -leccodes_f90 -lm -lnetcdff -o "$out/instrumented/oracle"
"$out/instrumented/oracle" "$reader" "$out/instrumented/original.f32" >"$out/instrumented/run.log"
cmp "$out/original.f32" "$out/instrumented/original.f32"
grep '^TRACE311 ' "$out/instrumented/run.log" >"$out/trace.txt"
test "$(wc -l <"$out/trace.txt")" -eq 138
gfortran --version >"$out/compiler.txt"
objdump -dr "$out/instrumented/verttransform_mod.o" >"$out/instrumented/disassembly.txt"
cd "$out"
sha256sum oracle original.f32 trace.txt compiler.txt instrumented/oracle instrumented/verttransform_mod.o \
  instrumented/verttransform_mod.f90 >run.sha256
