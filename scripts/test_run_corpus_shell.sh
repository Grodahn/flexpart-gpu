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
  */oracle_reference.py | */corpus_selection.py | -c) exec "${REAL_PYTHON}" "$@" ;;
  */oracle_release_build.py) printf '{"checkout": "%s"}\n' "${SCRATCH}/source" ;;
  */oracle_ci_images.py) exit "${BUILD_EXIT:-0}" ;;
  */write_oracle_run_manifest.py) shift; printf '<%s>' "$@" > "${SCRATCH}/arguments" ;;
  *) exit 97 ;;
esac
EOF
chmod +x "${SCRATCH}/python"
mkdir -p "${SCRATCH}/source/options"
touch "${SCRATCH}/source/options/"{IGBP_int1.dat,sfcdata.t,sfcdepo.t}
write_partoptions() {
  printf '&PARTOPTIONS\n  HEIGHT=  .true., !\n%s  MASS_AVERAGE=  .false., !\n  /\n' "$1" \
    > "${SCRATCH}/source/options/PARTOPTIONS"
}
write_partoptions $'  MASS=  .false., !\n'

run() { CORPUS_PYTHON="${SCRATCH}/python" FLEXPART_DATA_ROOT="${SCRATCH}/data" bash "${RUNNER}" "$@"; }
fail() { echo "$*" >&2; exit 1; }

# The active reference runs without any selection, in its own evidence directory.
run oracle ADV-ANA-001-FP112 >/dev/null
[[ "$(cat "${SCRATCH}/arguments")" == *"<--case><ADV-ANA-001-FP112><--fixture-case><ADV-ANA-001>"* ]] ||
  fail "the successor case does not use its predecessor fixture"
compgen -G "${SCRATCH}/data/Target/corpus/oracle-releases/11.2-resolute-eccodes-2.34.1/run.*" >/dev/null ||
  fail "unexpected evidence directory"

# Originals without deposition and decay write particle masses; nothing else changes (#564).
consumed_partoptions() {
  cat "${SCRATCH}"/data/Target/corpus/oracle-releases/11.2-resolute-eccodes-2.34.1/run.*/fortran_run/"$1"/options/PARTOPTIONS
}
cmp <(sed 's/^  MASS=  .false./  MASS=  .true./' "${SCRATCH}/source/options/PARTOPTIONS") \
  <(consumed_partoptions ADV-ANA-001-FP112) || fail "the run does not switch on exactly the MASS output"
run oracle DRY-007-FP112 >/dev/null
cmp "${SCRATCH}/source/options/PARTOPTIONS" <(consumed_partoptions DRY-007-FP112) ||
  fail "a deposition case changed its particle output"
run oracle ADV-ANA-001 >/dev/null
cmp "${SCRATCH}/source/options/PARTOPTIONS" <(consumed_partoptions ADV-ANA-001) ||
  fail "the qualified ADV-ANA-001 route changed its particle output"
write_partoptions ""
if run oracle WIND-UNI-002-FP112 >/dev/null 2>&1; then fail "accepted PARTOPTIONS without a MASS field"; fi
write_partoptions $'  MASS=  .false., !\n'

# Seed spellings reach the instrument unchanged, even an empty one.
run oracle WIND-UNI-002 --seedable-mode reject "" >/dev/null
[[ "$(cat "${SCRATCH}/arguments")" == *"<--seedable-mode><reject><--seed=>" ]] || fail "the seed spelling changed"
# Input evidence of two candidate members; an empty seed before it stays an empty seed (#151).
run oracle WIND-UNI-002 --seedable-mode reject "" --input-evidence "a b.json" --input-evidence c.json >/dev/null
[[ "$(cat "${SCRATCH}/arguments")" == *"<--seedable-mode><reject><--seed=><--input-evidence><c.json><--input-evidence><a b.json>" ]] ||
  fail "the input evidence is not passed on"
run oracle ADV-ANA-001 --input-evidence c.json >/dev/null
[[ "$(cat "${SCRATCH}/arguments")" == *"<--input-evidence><c.json>" ]] || fail "a pristine run lost its input evidence"
compgen -G "${SCRATCH}/data/Target/corpus/oracle-releases/11.2-seedable-resolute-eccodes-2.34.1/run.*" >/dev/null ||
  fail "a seedable run shares the evidence directory of the pristine reference"

# The ETEX reference has a fixed run set: the ETEX runner executes it with its own arguments.
mkdir "${SCRATCH}/scripts"
cp "${RUNNER}" "${SCRATCH}/scripts/"
printf '%s\n' 'echo "${ETEX_PROFILE} $*"' > "${SCRATCH}/scripts/run-etex.sh"
[ "$(CORPUS_PYTHON=unused bash "${SCRATCH}/scripts/run-corpus.sh" oracle ETEX-MINI-013-FP112 --jobs 2)" = \
    "mini oracle --jobs 2" ] || fail "the ETEX successor does not use the original-only step of run-etex.sh"

# A failed build must not reach the execution.
rm "${SCRATCH}/arguments"
if BUILD_EXIT=42 run oracle ADV-ANA-001 >/dev/null 2>&1; then fail "accepted a failed build"; fi
test ! -e "${SCRATCH}/arguments" || fail "executed after a failed build"

# Retired selections, subcommands and unknown cases are usage errors.
for arguments in "oracle ADV-ANA-001 --reference historical" "oracle ADV-ANA-001 --version 11.1" \
    "oracle ADV-ANA-001 --environment jammy-eccodes-2.24.2" "oracle all --jobs 2" "oracle REPEAT-009" \
    "oracle WIND-UNI-002 --seedable-mode identity" "oracle WIND-UNI-002 --input-evidence" "oracle-repeatability all 5" "oracle-seed-identities" \
    "compare" "manifest" "audit" "all --seeds 2" "candidate UNKNOWN"; do
  status=0
  # shellcheck disable=SC2086
  run ${arguments} >/dev/null 2>&1 || status=$?
  test "${status}" = "2" || fail "run-corpus.sh ${arguments}: expected usage error 2, got ${status}"
done
if ORACLE_REFERENCE=historical run oracle ADV-ANA-001 >/dev/null 2>&1; then
  fail "accepted a retired reference variable"
fi

# Every candidate case runs in its own corpus-run process, and the first failed
# process stops the series (#409). The launcher runs as a copy because it clears
# the candidate directory of the repository that contains it.
REPOSITORY="$(cd "${SCRIPT_DIR}/.." && pwd)"
mkdir -p "${SCRATCH}/bin" "${SCRATCH}/repository/scripts/corpus" "${SCRATCH}/repository/fixtures/corpus"
cp "${RUNNER}" "${SCRATCH}/repository/scripts/"
cp "${SCRIPT_DIR}"/corpus/{corpus_selection,canonical_route}.py "${SCRATCH}/repository/scripts/corpus/"
cp "${REPOSITORY}/fixtures/corpus/corpus.json" "${SCRATCH}/repository/fixtures/corpus/"
cp -r "${REPOSITORY}/fixtures/corpus/canonical-route-520-v1" "${SCRATCH}/repository/fixtures/corpus/"
cat > "${SCRATCH}/bin/cargo" <<'EOF'
#!/usr/bin/env bash
echo "$*" >> "${CARGO_LOG}"
case " $* " in *" --case ${FAILING_CASE} "*) exit 139 ;; esac
EOF
chmod +x "${SCRATCH}/bin/cargo"
run_candidates() {
  local log="$1" failing="$2"
  shift 2
  CARGO_LOG="${log}" FAILING_CASE="${failing}" PATH="${SCRATCH}/bin:${PATH}" CORPUS_PYTHON="${REAL_PYTHON}" \
    bash "${SCRATCH}/repository/scripts/run-corpus.sh" candidate "$@" >/dev/null
}
run_candidates "${SCRATCH}/passing.log" none
expected_cases="$("${REAL_PYTHON}" "${SCRIPT_DIR}/corpus/corpus_selection.py" candidate | tr -d '\r' | tr ' ' '\n')"
started_cases="$(sed -n 's/.* --case \([^ ]*\) .*/\1/p' "${SCRATCH}/passing.log")"
test -n "${expected_cases}" || fail "no synthetic cases found"
test "${started_cases}" = "${expected_cases}" || fail "the started processes do not match the candidate cases"
if grep -Eq -- '--all|--case .*--case' "${SCRATCH}/passing.log"; then
  fail "one corpus-run process was asked for several cases"
fi
status=0
run_candidates "${SCRATCH}/failing.log" WIND-SHEAR-003 || status=$?
test "${status}" = "139" || fail "a failed candidate process returned ${status}"
test "$(wc -l < "${SCRATCH}/failing.log")" -eq 3 || fail "the series continued after a failed process"

# The revised PBL cases, and only they, are built for the canonical route. The
# diagnostic route has to be named, and then nothing asks for ecCodes (#520).
canonical_cases="$(sed -n 's/.*--features eccodes --bin corpus-run -- --case \([^ ]*\) .*/\1/p' "${SCRATCH}/passing.log" | sort | tr '\n' ' ')"
test "${canonical_cases}" = "PBL-NEUTRAL-005-R2 PBL-STABLE-004-R2 PBL-UNSTABLE-006-R2 " ||
  fail "built for the canonical route: ${canonical_cases}"
if grep -q -- '--route' "${SCRATCH}/passing.log"; then fail "a default run names a diagnostic route"; fi
run_candidates "${SCRATCH}/legacy.log" none PBL-STABLE-004-R2 --seeds 2 --legacy-diagnostic
grep -q -- '--seeds 2 .*--route legacy-diagnostic$' "${SCRATCH}/legacy.log" || fail "the diagnostic route was not passed on"
if grep -q -- '--features' "${SCRATCH}/legacy.log"; then fail "the diagnostic route asks for ecCodes"; fi
