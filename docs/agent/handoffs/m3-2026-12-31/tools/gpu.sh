#!/usr/bin/env bash
# One physical MX150 job. Takes gpu-measurement.lock, waits until the heavy slot is empty, runs, releases its own lock.
# Usage: gpu.sh <task> <absolute log> <command...>   Build the test programs before with heavy.sh.
# Do not use it for tools that take gpu-measurement.lock themselves; start those with heavy.sh.
set -u
root=/d/Dev/FLEXPART-GPU/Target; slot=$root/m3-qualification/heavy.lock; measure=$root/gpu-measurement.lock
id=$1; log=$2; shift 2; mkdir -p "$(dirname "$log")"; rm -f "$log.exit"
deadline=$((SECONDS + ${GPU_MAX_WAIT:-7200}))
fail() { echo "gpu.sh: $1; gpu: $(cat $measure/owner.txt 2>/dev/null) heavy: $(cat $slot/owner.txt 2>/dev/null)" | tee "$log"; echo 75 > "$log.exit"; exit 75; }
until mkdir "$measure" 2>/dev/null; do [ "$SECONDS" -ge "$deadline" ] && fail "lock not free"; sleep 5; done
echo "$(hostname) m3-qualification $id pid $$ rev $(git rev-parse HEAD 2>/dev/null) since $(date -Is)" > "$measure/owner.txt"
release() { grep -q "pid $$ " "$measure/owner.txt" 2>/dev/null && rm -rf "$measure"; }
trap release EXIT
while [ -e "$slot" ]; do [ "$SECONDS" -ge "$deadline" ] && fail "heavy slot not free"; sleep 2; done
unset CARGO_TARGET_DIR
export WGPU_BACKEND=vulkan FLEXPART_GPU_SOFTWARE=0 WGPU_FORCE_FALLBACK_ADAPTER=0
{ echo "# $id $(date -Is) rev $(git rev-parse HEAD) dirty=$(git status --porcelain | wc -l)"; echo "# $*"
  nvidia-smi --query-gpu=name,driver_version --format=csv,noheader; } > "$log" 2>&1
"$@" >> "$log" 2>&1; code=$?
echo "$code" > "$log.exit"; echo "exit $code; log $log"; exit "$code"
