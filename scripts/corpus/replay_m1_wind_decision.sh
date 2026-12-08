#!/usr/bin/env bash
# Run inside the Fortran oracle image with GDB, with /upstream and /meteo read-only.
set -euo pipefail
out=${1:?new output directory required}
root=$(cd "$(dirname "$0")/../.." && pwd)
pin=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["pinned_commit"])' \
    "$root/reference/flexpart-11.1.json")

export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0=/upstream
verify_checkout() {
    test "$(git -C /upstream rev-parse HEAD)" = "$pin"
    test -z "$(git -C /upstream status --porcelain --untracked-files=all)"
    printf '%s\n' "$pin"
}

mkdir "$out"
out=$(cd "$out" && pwd)
verify_checkout > "$out/checkout-before.txt"
git -C /upstream ls-tree -r HEAD src options > "$out/source-blobs.txt"
mkdir "$out/build"
git -C /upstream archive HEAD:src | tar -x -C "$out/build"
(
    cd "$out/build"
    find . -type f -print0 | sort -z | xargs -0 sha256sum > "$out/source.sha256"
    make -f makefile_gfortran FC=gfortran eta=no arch=x86-64 O_LEV=0 -j4 > "$out/build.log" 2>&1
    sha256sum --quiet -c "$out/source.sha256"
    sha256sum FLEXPART > "$out/executable.sha256"
)
{
    gfortran --version
    gdb --version
    dpkg-query -W libeccodes0 libnetcdff7 gdb
} > "$out/toolchain.txt"

export OMP_NUM_THREADS=1 OMP_THREAD_LIMIT=1 OMP_DYNAMIC=FALSE OMP_NESTED=FALSE
export OMP_MAX_ACTIVE_LEVELS=1 OMP_SCHEDULE=static OMP_PROC_BIND=FALSE OMP_WAIT_POLICY=PASSIVE
for mode in frozen trace ground; do
    python3 "$root/scripts/corpus/stage_m1_wind_decision.py" /upstream/options /meteo "$out/$mode" \
        > "$out/$mode-equivalence.json"
    (
        cd "$out/$mode"
        find options -type f -print0 | sort -z | xargs -0 sha256sum > staged.sha256
        sha256sum pathnames AVAILABLE >> staged.sha256
        rc=0
        if [[ "$mode" == frozen ]]; then
            "$out/build/FLEXPART" > stdout.log 2> stderr.log || rc=$?
        else
            export M1_GROUND_CONTROL=0
            if [[ "$mode" == ground ]]; then M1_GROUND_CONTROL=1; fi
            gdb -nx -batch -ex 'set disable-randomization off' \
                -ex "source $root/scripts/corpus/trace_m1_wind_decision.gdb.py" \
                "$out/build/FLEXPART" > gdb.log 2>&1 || rc=$?
        fi
        printf '%s\n' "$rc" > exit-code.txt
        test "$rc" -eq 0
        sha256sum --quiet -c staged.sha256
        grep -q 'YOU HAVE SUCCESSFULLY COMPLETED A FLEXPART MODEL RUN' stdout.log
    )
done
verify_checkout > "$out/checkout-after.txt"
