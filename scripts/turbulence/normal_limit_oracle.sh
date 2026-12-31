#!/usr/bin/env bash
# The unchanged #500 recipe with the input of #739. Runs inside the locked image through
# oracle_routine_probe.py; the current directory receives output.txt.
set -euo pipefail
former=/fixtures/turbulence/substep-500-v1/input.txt
recipe=/workspace/flexpart-gpu/scripts/turbulence/substep_oracle.sh
test "$(grep -c "$former" "$recipe")" = 1
sed "s#$former#/fixtures/turbulence/normal-limit-739-v1/input.txt#" "$recipe" > recipe.sh
bash recipe.sh
