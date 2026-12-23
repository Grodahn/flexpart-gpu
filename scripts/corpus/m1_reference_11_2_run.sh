#!/usr/bin/env bash
# Execute the original-only FLEXPART 11.2 M1 reference again and compare it (#320, #415).
#
# Stages the published inputs into a new FLEXPART_DATA_ROOT/Target run directory,
# executes the original stages in the GDB observer image (built from
# m1_reference_11_2_observer_resolute.Dockerfile on the locked Fortran image),
# decodes the trajectory NetCDF in the local CDO image and requires every
# original output to equal the published reference.
#
# Environment:
#   FLEXPART_DATA_ROOT  shared data root (required)
#   ORACLE_11_2_SOURCE  pristine v11.2 checkout at the pinned commit (required)
#   M1_INPUTS           prepared inputs (default $FLEXPART_DATA_ROOT/Target/issue-320/run-4/inputs)
#   BUILD_STATUS        build status (default of scripts/oracle_ci_images.py)
#   OBSERVER_IMAGE      default flexpart-415-observer:resolute
#   DECODER_IMAGE       default flexpart-gpu-cdo-302:2.6.5 (netCDF4 Python)
set -euo pipefail

run=${1:?usage: m1_reference_11_2_run.sh <new FLEXPART_DATA_ROOT/Target run directory>}
: "${FLEXPART_DATA_ROOT:?}" "${ORACLE_11_2_SOURCE:?}"
repo=$(git rev-parse --show-toplevel)
status=${BUILD_STATUS:-$repo/target/oracle-11.2/build-status-resolute-eccodes-2.34.1.json}
observer=${OBSERVER_IMAGE:-flexpart-415-observer:resolute}
decoder=${DECODER_IMAGE:-flexpart-gpu-cdo-302:2.6.5}

python "$repo/scripts/corpus/m1_reference_11_2.py" stage --run "$run" --build-status "$status" \
    --source "$ORACLE_11_2_SOURCE" --inputs "${M1_INPUTS:-$FLEXPART_DATA_ROOT/Target/issue-320/run-4/inputs}"

cache=$(python -c 'import json, pathlib, sys
print(pathlib.Path(json.load(open(sys.argv[1]))["metadata"]).parent.as_posix())' "$status")
read_only() { printf 'type=bind,source=%s,target=%s,readonly' "$1" "$2"; }
for stage in probes reader trajectory fields; do
    MSYS_NO_PATHCONV=1 docker run --rm --network none \
        --mount "$(read_only "$repo" /repo)" --mount "$(read_only "$cache" /cache)" \
        --mount "$(read_only "$ORACLE_11_2_SOURCE" /source)" \
        --mount "$(read_only "$FLEXPART_DATA_ROOT" /data)" \
        --mount "type=bind,source=$run,target=/run" \
        "$observer" bash /repo/scripts/corpus/m1_reference_11_2_original.sh "$stage"
done

mkdir "$run/decode"
MSYS_NO_PATHCONV=1 docker run --rm --network none --entrypoint "" -e PYTHONDONTWRITEBYTECODE=1 \
    --mount "$(read_only "$repo" /repo)" --mount "type=bind,source=$run,target=/run" \
    "$decoder" /opt/conda/bin/python3 /repo/scripts/corpus/decode_m1_reference_11_2.py \
    /run/original/trajectory /run/decode/trajectory.json
python "$repo/scripts/corpus/m1_reference_11_2.py" compare --run "$run" --build-status "$status"
