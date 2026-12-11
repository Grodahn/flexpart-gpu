#!/usr/bin/env bash
# Run after replay_m1_wind_decision.sh in the same pinned Oracle image and mounts.
set -euo pipefail
test "$#" -eq 2
replay=$(realpath "$1")
out=$2
root=$(cd "$(dirname "$0")/../.." && pwd)
pin=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["pinned_commit"])' \
    "$root/reference/flexpart-11.1.json")

export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0=/upstream
test "$(git -C /upstream rev-parse HEAD)" = "$pin"
test -z "$(git -C /upstream status --porcelain --untracked-files=all)"
for marker in checkout-before.txt checkout-after.txt; do
    test "$(cat "$replay/$marker")" = "$pin"
done
(
    cd "$replay/build"
    sha256sum --quiet -c "$replay/source.sha256"
    sha256sum --quiet -c "$replay/executable.sha256"
)
python3 "$root/scripts/corpus/stage_m1_wind_decision.py" /upstream/options /meteo "$out"
cd "$out"
cp "$replay/trace/staged.sha256" .
sha256sum --quiet -c staged.sha256
export OMP_NUM_THREADS=1 OMP_THREAD_LIMIT=1 OMP_DYNAMIC=FALSE OMP_NESTED=FALSE
export OMP_MAX_ACTIVE_LEVELS=1 OMP_SCHEDULE=static OMP_PROC_BIND=FALSE OMP_WAIT_POLICY=PASSIVE
gdb -nx -batch -ex 'set disable-randomization off' \
    -ex "source $root/scripts/corpus/trace_m1_petterssen_x.gdb.py" \
    "$replay/build/FLEXPART" > gdb.log 2>&1
grep -q 'YOU HAVE SUCCESSFULLY COMPLETED A FLEXPART MODEL RUN' stdout.log
sha256sum --quiet -c staged.sha256
test -z "$(git -C /upstream status --porcelain --untracked-files=all)"
grep '^M1_X ' gdb.log > update-xy.txt
test "$(wc -l < update-xy.txt)" -eq 8
python3 - "$replay" "$pin" <<'PY'
import hashlib
import json
from pathlib import Path
import sys

def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

replay, pin = Path(sys.argv[1]), sys.argv[2]
record = {
    "schema": {"id": "flexpart-gpu.update-xy-observation", "version": 1},
    "oracle_revision": pin,
    "executable_sha256": digest(replay / "build/FLEXPART"),
    "source_tree_sha256": digest(replay / "source.sha256"),
    "staged_inputs_sha256": digest("staged.sha256"),
    "toolchain_sha256": digest(replay / "toolchain.txt"),
    "gdb_log_sha256": digest("gdb.log"),
    "observation_sha256": digest("update-xy.txt"),
}
Path("observation-provenance.json").write_text(json.dumps(record, indent=2) + "\n")
PY
