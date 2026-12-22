#!/usr/bin/env bash
# Host driver for the #320 original-only FLEXPART 11.2 M1 reference.
#
# Stages verified inputs into a new FLEXPART_DATA_ROOT/Target run directory,
# executes the original stages in the GDB observer image (built from
# m1_reference_11_2_observer.Dockerfile on the locked #318 image, see
# OBSERVER_IMAGE) and decodes
# the trajectory NetCDF in the local CDO image. Publishing the fixture is a
# separate step: python scripts/corpus/m1_reference_11_2.py publish.
#
# Environment:
#   FLEXPART_DATA_ROOT  shared data root (required)
#   ORACLE_11_2_SOURCE  pristine v11.2 checkout at the pinned commit (required)
#   ETA_W_HANDOFF       #264 typed snapshot/motion handoff directory, or
#   RETAINED_INPUTS     prepared inputs of a published run, verified against the fixture
#   ORACLE_ENVIRONMENT  environment of the target, e.g. resolute-eccodes-2.34.1 (#415);
#                       without it the #318 toolchain applies
#   BUILD_STATUS        build status (default target/oracle-11.2/build-status[-ENVIRONMENT].json)
#   OBSERVER_IMAGE      default flexpart-320-observer:11.2, or flexpart-415-observer:resolute
#                       (m1_reference_11_2_observer_resolute.Dockerfile) with an environment
#   DECODER_IMAGE       default flexpart-gpu-cdo-302:2.6.5 (netCDF4 Python)
set -euo pipefail

run=${1:?usage: m1_reference_11_2_run.sh <new FLEXPART_DATA_ROOT/Target run directory>}
: "${FLEXPART_DATA_ROOT:?}" "${ORACLE_11_2_SOURCE:?}"
environment=${ORACLE_ENVIRONMENT:-}
status=${BUILD_STATUS:-target/oracle-11.2/build-status${environment:+-$environment}.json}
observer=flexpart-320-observer:11.2
[[ -z "$environment" ]] || observer=flexpart-415-observer:resolute
observer=${OBSERVER_IMAGE:-$observer}
if [[ -n "${RETAINED_INPUTS:-}" ]]; then
    prepared=(--reuse-inputs "$RETAINED_INPUTS")
else
    prepared=(--handoff "${ETA_W_HANDOFF:?ETA_W_HANDOFF or RETAINED_INPUTS is required}")
fi
decoder=${DECODER_IMAGE:-flexpart-gpu-cdo-302:2.6.5}
repo=$(git rev-parse --show-toplevel)

python "$repo/scripts/corpus/m1_reference_11_2.py" stage --run "$run" --build-status "$status" \
    --source "$ORACLE_11_2_SOURCE" "${prepared[@]}" ${environment:+--environment "$environment"}

cache=$(python -c 'import json, pathlib, sys
print(pathlib.Path(json.load(open(sys.argv[1]))["metadata"]).parent.as_posix())' "$status")
read_only() { printf 'type=bind,source=%s,target=%s,readonly' "$1" "$2"; }
for stage in probes reader trajectory fields; do
    MSYS_NO_PATHCONV=1 docker run --rm --network none --env ORACLE_ENVIRONMENT="$environment" \
        --mount "$(read_only "$repo" /repo)" --mount "$(read_only "$cache" /cache)" \
        --mount "$(read_only "$ORACLE_11_2_SOURCE" /source)" \
        --mount "$(read_only "$FLEXPART_DATA_ROOT" /data)" \
        --mount "type=bind,source=$run,target=/run" \
        "$observer" bash /repo/scripts/corpus/m1_reference_11_2_original.sh "$stage"
done

mkdir "$run/decode"
MSYS_NO_PATHCONV=1 docker run --rm --network none --entrypoint "" \
    -e PYTHONPATH=/repo/scripts/corpus -e PYTHONDONTWRITEBYTECODE=1 \
    --mount "$(read_only "$repo" /repo)" --mount "type=bind,source=$run,target=/run" \
    "$decoder" /opt/conda/bin/python3 /repo/scripts/corpus/decode_m1_reference_11_2.py \
    /run/original/trajectory /run/decode/trajectory.json
