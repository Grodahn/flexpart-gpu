#!/usr/bin/env bash
# One CPU-heavy job (cargo, docker/oracle, software WGSL, large scripts) at a time for the M3 qualification workflow.
# Usage: heavy.sh <task> <absolute log> <command...>    Exit 75 = slot not free in time.
# Waits while gpu-measurement.lock exists and never touches that lock. Backend variables are the caller's.
set -u
root=/d/Dev/FLEXPART-GPU/Target; slot=$root/m3-qualification/heavy.lock; measure=$root/gpu-measurement.lock
id=$1; log=$2; shift 2; mkdir -p "$(dirname "$log")"; rm -f "$log.exit"
deadline=$((SECONDS + ${HEAVY_MAX_WAIT:-7200}))
while :; do
  if [ ! -e "$measure" ] && mkdir "$slot" 2>/dev/null; then [ ! -e "$measure" ] && break; rmdir "$slot"; fi
  if [ "$SECONDS" -ge "$deadline" ]; then
    echo "slot not free; gpu: $(cat $measure/owner.txt 2>/dev/null) heavy: $(cat $slot/owner.txt 2>/dev/null)" | tee "$log"; echo 75 > "$log.exit"; exit 75; fi
  sleep 5
done
echo "$id pid $$ since $(date -Is): $*" > "$slot/owner.txt"
release() { grep -q "pid $$ " "$slot/owner.txt" 2>/dev/null && rm -rf "$slot"; }
trap release EXIT
unset CARGO_TARGET_DIR
"$@" > "$log" 2>&1; code=$?
echo "$code" > "$log.exit"; echo "exit $code; log $log"; exit "$code"
