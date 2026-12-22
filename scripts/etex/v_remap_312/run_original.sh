#!/usr/bin/env bash
# #312 original-side matrix inside the locked `resolute-eccodes-2.34.1` Fortran image.
# Read-only mounts: /repo, /cache (verified 11.2 build entry), /source (pristine 11.2
# checkout), /reader (original reader envelopes), /operands. Writable: /out (new).
set -euo pipefail
shopt -s extglob
export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0=/source
export OMP_NUM_THREADS=1 OMP_THREAD_LIMIT=1 OMP_DYNAMIC=FALSE OMP_MAX_ACTIVE_LEVELS=1
tools=/repo/scripts/etex/v_remap_312
build=/cache/artifacts
pin=$(python3 -c 'import json; print(json.load(open("/repo/reference/flexpart-11.2.json"))["pinned_commit"])')
checkout() {
    test "$(git -C /source rev-parse HEAD)" = "$pin"
    test -z "$(git -C /source status --porcelain --untracked-files=all)"
}
checkout
python3 - "$pin" > /out/flags.txt <<'PY'
import hashlib, json, pathlib, sys
receipt = json.loads(pathlib.Path("/cache/build.json").read_bytes())
identity = receipt["identity"]
assert identity["reference_version"] == "11.2" and identity["oracle_commit"] == sys.argv[1]
expected = dict(receipt["artifacts_sha256"], FLEXPART=receipt["oracle_executable_sha256"])
root = pathlib.Path("/cache/artifacts")
assert sorted(p.name for p in root.iterdir()) == sorted(expected)
for name, digest in expected.items():
    assert hashlib.sha256((root / name).read_bytes()).hexdigest() == digest, name
print(identity["build_profile"]["effective_fortran_flags"])
PY
objects=("$build"/!(FLEXPART|verttransform_mod).o)
link() {
    gfortran -O0 -I"$build" -fopenmp -mcmodel=large "$tools/original_matrix.f90" "$1" "${objects[@]}" \
        -leccodes -leccodes_f90 -lm -lnetcdff -o "$2"
}
mkdir /out/pristine /out/traced
scratch=$(mktemp -d)
cp "$build"/*.mod "$scratch/"
git -C /source show HEAD:src/verttransform_mod.f90 > /out/traced/pristine.f90
python3 "$tools/instrument.py" /out/traced/pristine.f90 /out/traced/verttransform_mod.f90
# shellcheck disable=SC2046
gfortran $(cat /out/flags.txt) -I/usr/include -I/usr/include/x86_64-linux-gnu \
    -I/usr/lib/x86_64-linux-gnu/fortran/gfortran-mod-15 -I"$scratch" -J "$scratch" \
    -c /out/traced/verttransform_mod.f90 -o /out/traced/verttransform_mod.o
link "$build/verttransform_mod.o" /out/pristine/oracle &
link /out/traced/verttransform_mod.o /out/traced/oracle &
wait -n; wait -n
/out/pristine/oracle /reader /operands /out/pristine > /out/pristine/run.log &
/out/traced/oracle /reader /operands /out/traced > /out/traced/run.log &
wait -n; wait -n
for stamp in 1994102321 1994102400 1994102403; do
    cmp "/out/pristine/$stamp.original-matrix.f32" "/out/traced/$stamp.original-matrix.f32"
done
grep -E '^(VARIANT312|HEIGHT312|REMAP312) ' /out/traced/run.log > /out/trace.txt
objdump -d "$build/verttransform_mod.o" > "$scratch/original.asm"
fused=$(grep -ciE 'vfn?m(add|sub)' "$scratch/original.asm" || true)
printf '%s\n' "$fused" > /out/fused-instructions.txt
{ gfortran --version | sed -n 1p; ldd --version | sed -n 1p; } > /out/toolchain.txt
(cd /out && sha256sum pristine/oracle traced/oracle pristine/*.f32 trace.txt traced/verttransform_mod.f90 \
    "$build/verttransform_mod.o" > run.sha256)
checkout
rm -rf "$scratch"
