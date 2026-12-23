#!/usr/bin/env bash
# Original-only FLEXPART 11.2 M1 reference regeneration (#320) and registered cases (#446).
#
# Runs inside the locked Fortran image extended only by GDB (#415). Mounts:
#   /repo    this repository (read-only)
#   /cache   the verified cache entry of that image: build.json and artifacts/ (read-only)
#   /source  the pristine v11.2 checkout (read-only)
#   /data    FLEXPART_DATA_ROOT (read-only)
#   /run     the new run directory staged by m1_reference_11_2.py or m1_registered_run.py (writable)
# Stages of #320 run in order: probes, reader, trajectory, fields. Stages of #446 run in
# order: cases-build, cases. Every stage writes a new directory below /run/original and
# fails non-zero on any missing receipt. A registered case also needs /run/permit.json.
set -euo pipefail
shopt -s extglob

stage=${1:?stage required: probes, reader, trajectory, fields, cases-build or cases}
root=/repo
run=/run
original="$run/original"
inputs="$run/inputs"
readers=/data/Target/issue-266
pin=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["pinned_commit"])' \
    "$root/reference/flexpart-11.2.json")
export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0=/source
export OMP_NUM_THREADS=1 OMP_THREAD_LIMIT=1 OMP_DYNAMIC=FALSE OMP_NESTED=FALSE
export OMP_MAX_ACTIVE_LEVELS=1 OMP_SCHEDULE=static OMP_PROC_BIND=FALSE OMP_WAIT_POLICY=PASSIVE
# Fortran objects compiled by the qualified build. The original model main
# program object is excluded from every probe link.
build=/cache/artifacts
objects=("$build"/!(FLEXPART).o)

verify_checkout() {
    test "$(git -C /source rev-parse HEAD)" = "$pin"
    test -z "$(git -C /source status --porcelain --untracked-files=all)"
    printf '%s\n' "$pin"
}

verify_build() {
    # Every cached artifact must match the build receipt before use.
    python3 - "$1" <<'PY'
import hashlib, json, sys
from pathlib import Path
receipt = json.loads(Path("/cache/build.json").read_bytes())
identity = receipt["identity"]
assert identity["reference_version"] == "11.2" and identity["oracle_commit"] == sys.argv[1], "wrong build identity"
assert identity["build_profile"]["make_arguments"][1:5] == ["eta=no", "arch=x86-64", "ncf=yes", "serial=no"]
expected = dict(receipt["artifacts_sha256"], FLEXPART=receipt["oracle_executable_sha256"])
names = sorted(p.name for p in Path("/cache/artifacts").iterdir())
assert names == sorted(expected), "cache artifact set differs from receipt"
for name, digest in expected.items():
    assert hashlib.sha256(Path("/cache/artifacts", name).read_bytes()).hexdigest() == digest, name
print(receipt["identity"]["cache_key"])
PY
}

# Link one unchanged repository probe against the cached original objects and
# prove that the routines named on the command line are called by the driver
# and resolved from the original objects.
link_probe() {
    local name=$1 driver=$2 binary=$3
    shift 3
    local out="$original/probes/$name"
    mkdir -p "$out"
    gfortran -O0 -I"$build" -fopenmp -mcmodel=large -c "$driver" -o "$out/driver.o"
    gfortran -fopenmp -mcmodel=large "$out/driver.o" "${objects[@]}" \
        -leccodes -leccodes_f90 -lm -lnetcdff -o "$out/$binary"
    objdump -dr "$out/driver.o" > "$out/call-sites.txt"
    : > "$out/linked-routines.txt"
    for symbol in "$@"; do
        grep -Eq "R_X86_64_.*__${symbol}([+-]|$)" "$out/call-sites.txt"
        nm "$out/$binary" | grep -E " T __${symbol}$" >> "$out/linked-routines.txt"
    done
    test "$(wc -l < "$out/linked-routines.txt")" -eq "$#"
    cp "$driver" "$out/driver.f90"
    cp "$original/checkout-before.txt" "$out/checkout-before.txt"
    verify_checkout > "$out/checkout-after.txt"
    (cd "$out" && sha256sum "$binary" driver.f90 driver.o call-sites.txt linked-routines.txt > build.sha256)
}

open_original() {
    mkdir "$original"
    verify_checkout > "$original/checkout-before.txt"
    verify_build "$pin" > "$original/cache-key.txt"
    {
        gfortran --version | sed -n 1p
        gdb --version | sed -n 1p
        # ecCodes is no package in this image; its identity is measured below.
        dpkg-query -W libnetcdff7 gdb python3-numpy
    } > "$original/toolchain.txt"
    git -C /source ls-tree -r HEAD src options > "$original/source-blobs.txt"
}

stage_probes() {
    open_original
    link_probe reader "$root/scripts/etex/era5_reader_oracle.f90" era5-reader-oracle \
        windfields_mod_MOD_gridcheck_ecmwf windfields_mod_MOD_readwind_ecmwf
    link_probe columns "$root/scripts/vertical/direct_oracle_driver.f90" vertical-direct-oracle \
        verttransform_mod_MOD_verttransform_ecmwf_heights
    link_probe initializer "$root/scripts/interpolation/shared_height_initializer_oracle.f90" \
        shared-height-initializer-oracle \
        verttransform_mod_MOD_verttransform_init verttransform_mod_MOD_verttransform_ecmwf_heights
    link_probe geometry "$root/scripts/etex/m1_geometry_oracle.f90" m1-geometry-oracle \
        windfields_mod_MOD_readwind_ecmwf verttransform_mod_MOD_verttransform_ecmwf_heights
    link_probe wind "$root/scripts/etex/m1_prepared_wind_oracle.f90" m1-prepared-wind-oracle \
        windfields_mod_MOD_readwind_ecmwf verttransform_mod_MOD_verttransform_ecmwf \
        verttransform_mod_MOD_verttransform_ecmwf_heights verttransform_mod_MOD_verttransform_ecmwf_windfields
    link_probe attribution "$root/scripts/interpolation/shared_height_attribution_oracle.f90" \
        shared-height-attribution-oracle \
        windfields_mod_MOD_readwind_ecmwf verttransform_mod_MOD_verttransform_init \
        verttransform_mod_MOD_verttransform_ecmwf_heights
    link_probe petterssen "$root/scripts/interpolation/era5_petterssen_oracle.f90" era5-petterssen-oracle \
        windfields_mod_MOD_readwind_ecmwf verttransform_mod_MOD_verttransform_ecmwf \
        interpol_mod_MOD_interpol_wind interpol_mod_MOD_interpol_wind_short
    build_observation "$original"/probes/*/*-oracle
}

# Build the traced executable, and measure it with the qualified one and the given probes.
build_observation() {
    # Observation build for line-level GDB tracing: the same pristine source and
    # qualified make arguments, except O_LEV=0 and debug symbols. FUSER replaces
    # the makefile's -march default, so it restates the qualified architecture.
    local observation="$original/observation-build"
    mkdir "$observation"
    git -C /source archive HEAD:src | tar -x -C "$observation"
    (
        cd "$observation"
        find . -type f -print0 | sort -z | xargs -0 sha256sum > "$original/source.sha256"
        make FC=gfortran eta=no arch=x86-64 ncf=yes serial=no debug=no shared=no \
            O_LEV=0 "FUSER=-march=x86-64 -g" V=1 -j4 > "$original/observation-build.log" 2>&1
        python3 - "$original/observation-build.log" "$original/observation-flags.txt" <<'PY'
import json, re, sys
qualified = json.load(open("/cache/build.json"))["identity"]["build_profile"]["effective_fortran_flags"]
expected = qualified.replace("-O3 ", "-O0 ").replace("-march=x86-64", "-march=x86-64 -g")
assert expected != qualified and expected.count(" -g ") == 1
flags = set()
for line in open(sys.argv[1]):
    if line.startswith("gfortran -c "):
        words = [w for w in line.split()[2:] if not w.endswith((".f90", ".o")) and w != "-o"
                 and not w.startswith("-I")]
        flags.add(" ".join(words))
assert flags == {expected}, flags
open(sys.argv[2], "w").write(expected + "\n")
PY
        test -x FLEXPART
        sha256sum FLEXPART > "$original/observation-executable.sha256"
    )
    (cd "$build" && sha256sum FLEXPART > "$original/pristine-executable.sha256")
    python3 "$root/scripts/oracle_eccodes_identity.py" --output "$original/eccodes-identity.json" \
        "$build/FLEXPART" "$observation/FLEXPART" "$@"
    verify_checkout > "$original/checkout-after-probes.txt"
}

stage_reader() {
    mkdir "$original/reader-logs"
    FLEXPART_DATA_ROOT=/data python3 "$root/scripts/etex/check_reader_envelope.py" \
        "$original/probes/reader/era5-reader-oracle" "$readers/vertical-replay" \
        "$readers/rain-review-4" "$original/reader" \
        --analysis 1994102321 --analysis 1994102400 --analysis 1994102403 --analysis 1994102406 \
        > "$original/reader-logs/check.log" 2>&1
}

# Staged inputs and results of run_flexpart. The registered cases replace both.
staged="$inputs/trajectory"
results="$original/trajectory"

run_flexpart() {
    # $1 mode, $2 executable, remaining arguments select the GDB tracer.
    local mode=$1 executable=$2 tracer=${3:-} control=${4:-0} exits=${5:-0}
    local dir="$results/$mode"
    cp -a "$staged" "$dir"
    (
        cd "$dir"
        find options -type f -print0 | sort -z | xargs -0 sha256sum > staged.sha256
        sha256sum pathnames AVAILABLE >> staged.sha256
        cmp staged.sha256 "$staged.sha256"
        rc=0
        if [[ -z "$tracer" ]]; then
            "$executable" > stdout.log 2> stderr.log || rc=$?
        else
            M1_GROUND_CONTROL=$control M1_EXIT_TRACE=$exits gdb -nx -batch -ex 'set disable-randomization off' \
                -ex "source $tracer" "$executable" > gdb.log 2>&1 || rc=$?
        fi
        printf '%s\n' "$rc" > exit-code.txt
        test "$rc" -eq 0
        sha256sum --quiet -c staged.sha256
        grep -q 'YOU HAVE SUCCESSFULLY COMPLETED A FLEXPART MODEL RUN' stdout.log
    )
}

verify_executables() {
    (cd "$original/observation-build" && sha256sum --quiet -c "$original/source.sha256" \
        && sha256sum --quiet -c "$original/observation-executable.sha256")
    (cd "$build" && sha256sum --quiet -c "$original/pristine-executable.sha256")
}

stage_trajectory() {
    mkdir "$original/trajectory"
    ln -sfn "$readers/reader-review-4" /meteo
    local observation="$original/observation-build/FLEXPART"
    verify_executables
    run_flexpart pristine "$build/FLEXPART"
    run_flexpart pristine-repeat "$build/FLEXPART"
    run_flexpart observation "$observation"
    run_flexpart trace "$observation" "$root/scripts/corpus/trace_m1_wind_decision.gdb.py" 0
    run_flexpart ground "$observation" "$root/scripts/corpus/trace_m1_wind_decision.gdb.py" 1
    run_flexpart update-xy "$observation" "$root/scripts/corpus/trace_m1_petterssen_x.gdb.py"
    grep '^M1_X ' "$original/trajectory/update-xy/gdb.log" > "$original/trajectory/update-xy.txt"
    test "$(wc -l < "$original/trajectory/update-xy.txt")" -eq 8
    verify_checkout > "$original/checkout-after-trajectory.txt"
}

stage_cases_build() {
    open_original
    build_observation
    observe_execution > "$original/execution.json"
}

# What this container consumes. Every value is measured here, none is copied from a receipt.
observe_execution() {
    python3 - "$inputs/cases" "$readers/reader-review-4" <<'PY'
import hashlib, json, os, subprocess, sys
from pathlib import Path
digest = lambda path: hashlib.sha256(Path(path).read_bytes()).hexdigest()
cases, meteo = map(Path, sys.argv[1:])
identity = json.loads(Path("/cache/build.json").read_bytes())["identity"]
json.dump({
    "revision": subprocess.check_output(["git", "-C", "/source", "rev-parse", "HEAD"], text=True).strip(),
    "oracle_executable_sha256": digest("/cache/artifacts/FLEXPART"),
    "build_receipt_sha256": digest("/cache/build.json"), "build_profile": identity["build_profile"],
    "docker_image_id": identity["docker_image_id"],
    "runtime_environment": {key: os.environ[key] for key in sorted(os.environ) if key.startswith("OMP_")},
    "envelope_sha256": {path.parent.name: digest(path) for path in sorted(meteo.glob("*/complete.grib"))},
    "cases": {case.name: {path.relative_to(case).as_posix(): digest(path)
                          for path in sorted(case.rglob("*")) if path.is_file()}
              for case in sorted(cases.iterdir()) if case.is_dir()},
}, sys.stdout, indent=1, sort_keys=True)
PY
}

stage_cases() {
    ln -sfn "$readers/reader-review-4" /meteo
    local observation="$original/observation-build/FLEXPART"
    local tracer="$root/scripts/corpus/trace_m1_wind_decision.gdb.py"
    verify_executables
    observe_execution | cmp - "$original/execution.json"
    local names=() name
    for name in "$inputs/cases"/*/; do names+=("$(basename "$name")"); done
    # A registered case never starts without the permit of m1_registered_run.py.
    python3 "$root/scripts/corpus/m1_execution_permit.py" "$run" "${names[@]}"
    mkdir "$original/cases"
    for name in "${names[@]}"; do
        staged="$inputs/cases/$name"
        results="$original/cases/$name"
        mkdir "$results"
        run_flexpart pristine "$build/FLEXPART"
        run_flexpart pristine-repeat "$build/FLEXPART"
        run_flexpart observation "$observation"
        run_flexpart trace "$observation" "$tracer" 0 1
        run_flexpart trace-repeat "$observation" "$tracer" 0 1
    done
    verify_checkout > "$original/checkout-after-cases.txt"
}

stage_fields() {
    local fields="$original/fields"
    local reader="$original/reader"
    mkdir "$fields"
    for stamp in 1994102321 1994102400 1994102403; do
        cmp "$reader/$stamp/complete.grib" "$readers/reader-review-4/$stamp/complete.grib"
    done

    # #264 direct original columns on the frozen column inputs.
    mkdir "$fields/columns"
    while read -r name; do
        "$original/probes/columns/vertical-direct-oracle" "$inputs/columns/$name.input" \
            "$fields/columns/$name"
    done < "$inputs/columns/names.txt"

    # #272 initializer and its ordering controls.
    mkdir "$fields/initializer"
    for name in era5 ordering first no_match; do
        "$original/probes/initializer/shared-height-initializer-oracle" \
            "$inputs/initializer/$name.input" "$fields/initializer/$name.output"
    done

    # #293 geometry and #294 prepared wind with a repeat.
    mkdir "$fields/geometry" "$fields/wind" "$fields/wind-repeat"
    "$original/probes/geometry/m1-geometry-oracle" "$reader" "$fields/geometry" > "$fields/geometry.log"
    "$original/probes/wind/m1-prepared-wind-oracle" "$reader" "$fields/wind" > "$fields/wind.log"
    "$original/probes/wind/m1-prepared-wind-oracle" "$reader" "$fields/wind-repeat" > "$fields/wind-repeat.log"

    # #270 Petterssen probe on the same complete envelopes.
    mkdir "$fields/petterssen"
    "$original/probes/petterssen/era5-petterssen-oracle" "$reader" "$fields/petterssen" \
        > "$fields/petterssen.log"

    # #311 pristine observation and a trace-instrumented copy of the original
    # routine. Only verttransform_mod.o is replaced; it is compiled with the
    # qualified flags, and the full output bytes must stay identical.
    local attribution="$fields/attribution"
    mkdir -p "$attribution/instrumented"
    "$original/probes/attribution/shared-height-attribution-oracle" "$reader" \
        "$attribution/original.f32" > "$attribution/original.log"
    git -C /source show HEAD:src/verttransform_mod.f90 > "$attribution/instrumented/pristine.f90"
    python3 "$root/scripts/interpolation/instrument_shared_height_attribution.py" \
        "$attribution/instrumented/pristine.f90" "$attribution/instrumented/verttransform_mod.f90"
    local scratch
    scratch=$(mktemp -d)
    cp "$build"/*.mod "$scratch/"
    flags=$(python3 -c 'import json; print(json.load(open("/cache/build.json"))["identity"]["build_profile"]["effective_fortran_flags"])')
    # shellcheck disable=SC2086
    gfortran $flags -I/usr/include -I/usr/include/x86_64-linux-gnu \
        -I/usr/lib/x86_64-linux-gnu/fortran/gfortran-mod-15 -I"$scratch" -J "$scratch" \
        -c "$attribution/instrumented/verttransform_mod.f90" -o "$attribution/instrumented/verttransform_mod.o"
    local others=()
    for object in "${objects[@]}"; do
        [[ "$(basename "$object")" == verttransform_mod.o ]] || others+=("$object")
    done
    gfortran -O0 -I"$build" -fopenmp -mcmodel=large "$root/scripts/interpolation/shared_height_attribution_oracle.f90" \
        "$attribution/instrumented/verttransform_mod.o" "${others[@]}" \
        -leccodes -leccodes_f90 -lm -lnetcdff -o "$attribution/instrumented/oracle"
    "$attribution/instrumented/oracle" "$reader" "$attribution/instrumented/original.f32" \
        > "$attribution/instrumented/run.log"
    cmp "$attribution/original.f32" "$attribution/instrumented/original.f32"
    grep '^TRACE311 ' "$attribution/instrumented/run.log" > "$attribution/trace.txt"
    test "$(wc -l < "$attribution/trace.txt")" -eq 138
    printf '%s\n' "$flags" > "$attribution/instrumented/flags.txt"
    rm -rf "$scratch"
    verify_checkout > "$original/checkout-after.txt"
}

case "$stage" in
    probes) stage_probes ;;
    reader) stage_reader ;;
    trajectory) stage_trajectory ;;
    fields) stage_fields ;;
    cases-build) stage_cases_build ;;
    cases) stage_cases ;;
    *) echo "unknown stage: $stage" >&2; exit 2 ;;
esac
