#!/usr/bin/env bash
# Original FLEXPART 11.2 side of M1-SCALE (#466), inside the locked Fortran image with GDB (#415).
#
# Mounts, all read-only except /run:
#   /repo      this repository
#   /cache     the verified cache entry of the image: build.json and artifacts/
#   /prepared  output of prepare_m1_scale.py
#   /observe   the qualified observation build of #446 (trace stage only)
#   /run       a new run directory
#
#   m1_scale_original.sh fields <nx> <ny> <member>...   original reader and transform fields
#   m1_scale_original.sh trajectories                   two pristine and two traced runs of /run/case
#   m1_scale_original.sh performance <threads>          one timed pristine run of /run/case
set -euo pipefail
shopt -s extglob

stage=${1:?stage required: fields, trajectories or performance}
shift
export OMP_NUM_THREADS=1 OMP_THREAD_LIMIT=1 OMP_DYNAMIC=FALSE OMP_NESTED=FALSE
export OMP_MAX_ACTIVE_LEVELS=1 OMP_SCHEDULE=static OMP_PROC_BIND=FALSE OMP_WAIT_POLICY=PASSIVE
build=/cache/artifacts
success='YOU HAVE SUCCESSFULLY COMPLETED A FLEXPART MODEL RUN'

verify_build() {
    python3 - <<'PY'
import hashlib, json
from pathlib import Path
receipt = json.loads(Path("/cache/build.json").read_bytes())
pin = json.loads(Path("/repo/reference/flexpart-11.2.json").read_bytes())["pinned_commit"]
assert receipt["identity"]["oracle_commit"] == pin, "wrong reference revision"
expected = dict(receipt["artifacts_sha256"], FLEXPART=receipt["oracle_executable_sha256"])
assert sorted(p.name for p in Path("/cache/artifacts").iterdir()) == sorted(expected), "artifact set differs"
for name, digest in expected.items():
    assert hashlib.sha256(Path("/cache/artifacts", name).read_bytes()).hexdigest() == digest, name
PY
}

stage_fields() {
    local nx=$1 ny=$2
    shift 2
    mkdir /run/probe /run/fields
    local objects=("$build"/!(FLEXPART).o)
    gfortran -O0 -I"$build" -fopenmp -mcmodel=large -c /repo/scripts/scale/m1_scale_fields_oracle.f90 \
        -o /run/probe/driver.o
    gfortran -fopenmp -mcmodel=large /run/probe/driver.o "${objects[@]}" \
        -leccodes -leccodes_f90 -lm -lnetcdff -o /run/probe/oracle
    # The driver must call the original routines and link them from the original objects.
    objdump -dr /run/probe/driver.o > /tmp/calls.txt
    for symbol in windfields_mod_MOD_readwind_ecmwf verttransform_mod_MOD_verttransform_ecmwf; do
        grep -Eq "R_X86_64_.*__${symbol}([+-]|$)" /tmp/calls.txt
        nm /run/probe/oracle | grep -E " T __${symbol}$"
    done > /run/probe/linked-routines.txt
    /run/probe/oracle /prepared/members /run/fields "$nx" "$ny" "$@" > /run/probe/run.log
    (cd /run && sha256sum probe/oracle fields/*) > /run/fields.sha256
}

run_flexpart() {
    local mode=$1 executable=$2 tracer=${3:-}
    mkdir "/run/$mode"
    cp -a /run/case/. "/run/$mode/"
    (
        cd "/run/$mode"
        local rc=0
        if [[ -z "$tracer" ]]; then
            "$executable" > stdout.log 2> stderr.log || rc=$?
        else
            M1_EXIT_TRACE=1 gdb -nx -batch -ex 'set disable-randomization off' \
                -ex "source $tracer" "$executable" > gdb.log 2>&1 || rc=$?
        fi
        printf '%s\n' "$rc" > exit-code.txt
        test "$rc" -eq 0
        grep -q "$success" stdout.log
    )
}

stage_trajectories() {
    ln -sfn /prepared/members /meteo
    local observation=/observe/observation-build
    (cd "$observation" && sha256sum --quiet -c /observe/observation-executable.sha256)
    local tracer=/repo/scripts/corpus/trace_m1_wind_decision.gdb.py jobs=() job
    run_flexpart pristine "$build/FLEXPART" & jobs+=($!)
    run_flexpart pristine-repeat "$build/FLEXPART" & jobs+=($!)
    run_flexpart trace "$observation/FLEXPART" "$tracer" & jobs+=($!)
    run_flexpart trace-repeat "$observation/FLEXPART" "$tracer" & jobs+=($!)
    for job in "${jobs[@]}"; do wait "$job"; done
}

stage_performance() {
    # Inputs and outputs stay in memory, so that the bind mount is no part of the time.
    export OMP_NUM_THREADS=$1 OMP_THREAD_LIMIT=$1
    cp -a /run/case /work/case
    cp -rL /prepared/members /work/meteo
    ln -sfn /work/meteo /meteo
    ulimit -s unlimited
    export OMP_STACKSIZE=512M
    cd /work/case
    local rc=0
    python3 /repo/scripts/scale/timed_original.py "$build/FLEXPART" /run/timing.json || rc=$?
    cp stdout.log stderr.log /run/
    printf '%s\n' "$rc" > /run/exit-code.txt
    test "$rc" -eq 0
    grep -q "$success" stdout.log
}

verify_build
"stage_$stage" "$@"
