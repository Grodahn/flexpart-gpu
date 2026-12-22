#!/usr/bin/env bash
set -euo pipefail

# Exercise the argument contract of run-corpus.sh without Docker or Cargo: the
# Python entry points are replaced by a recorder.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUNNER="${SCRIPT_DIR}/run-corpus.sh"
SCRATCH="$(mktemp -d)"
trap 'rm -rf "${SCRATCH}"' EXIT
for name in python3 python; do
  # Windows ships a python3 stub that only opens the store.
  if "${name}" -c "" 2>/dev/null; then REAL_PYTHON="$(command -v "${name}")"; break; fi
done
export REAL_PYTHON SCRATCH
unset ORACLE_REFERENCE ORACLE_VERSION ORACLE_ENVIRONMENT

cat > "${SCRATCH}/python" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
case "$1" in
  */oracle_reference.py | -c) exec "${REAL_PYTHON}" "$@" ;;
  */oracle_release_build.py) printf '{"checkout": "%s"}\n' "${SCRATCH}/source" ;;
  */oracle_ci_images.py) exit "${BUILD_EXIT:-0}" ;;
  */write_oracle_run_manifest.py) shift; printf '<%s>' "$@" > "${SCRATCH}/arguments" ;;
  *) exit 97 ;;
esac
EOF
chmod +x "${SCRATCH}/python"
mkdir -p "${SCRATCH}/source/options"
touch "${SCRATCH}/source/options/"{IGBP_int1.dat,sfcdata.t,sfcdepo.t,PARTOPTIONS}

run() { CORPUS_PYTHON="${SCRATCH}/python" FLEXPART_DATA_ROOT="${SCRATCH}/data" bash "${RUNNER}" "$@"; }
fail() { echo "$*" >&2; exit 1; }

# The active reference runs without any selection, in its own evidence directory.
run oracle ADV-ANA-001-FP112 >/dev/null
[[ "$(cat "${SCRATCH}/arguments")" == *"<--case><ADV-ANA-001-FP112><--fixture-case><ADV-ANA-001>"* ]] ||
  fail "the successor case does not use its predecessor fixture"
compgen -G "${SCRATCH}/data/Target/corpus/oracle-releases/11.2-resolute-eccodes-2.34.1/run.*" >/dev/null ||
  fail "unexpected evidence directory"

# Seed spellings reach the instrument unchanged, even an empty one.
run oracle WIND-UNI-002 --seedable-mode reject "" >/dev/null
[[ "$(cat "${SCRATCH}/arguments")" == *"<--seedable-mode><reject><--seed=>" ]] || fail "the seed spelling changed"
compgen -G "${SCRATCH}/data/Target/corpus/oracle-releases/11.2-seedable-resolute-eccodes-2.34.1/run.*" >/dev/null ||
  fail "a seedable run shares the evidence directory of the pristine reference"

# A failed build must not reach the execution.
rm "${SCRATCH}/arguments"
if BUILD_EXIT=42 run oracle ADV-ANA-001 >/dev/null 2>&1; then fail "accepted a failed build"; fi
test ! -e "${SCRATCH}/arguments" || fail "executed after a failed build"

# Retired selections, subcommands and unknown cases are usage errors.
for arguments in "oracle ADV-ANA-001 --reference historical" "oracle ADV-ANA-001 --version 11.1" \
    "oracle ADV-ANA-001 --environment jammy-eccodes-2.24.2" "oracle all" "oracle REPEAT-009" \
    "oracle WIND-UNI-002 --seedable-mode identity" "oracle-repeatability all 5" "oracle-seed-identities" \
    "compare" "manifest" "audit" "all --seeds 2" "candidate UNKNOWN"; do
  status=0
  # shellcheck disable=SC2086
  run ${arguments} >/dev/null 2>&1 || status=$?
  test "${status}" = "2" || fail "run-corpus.sh ${arguments}: expected usage error 2, got ${status}"
done
if ORACLE_REFERENCE=historical run oracle ADV-ANA-001 >/dev/null 2>&1; then
  fail "accepted a retired reference variable"
fi
