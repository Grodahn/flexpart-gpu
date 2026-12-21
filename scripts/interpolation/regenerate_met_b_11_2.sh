#!/usr/bin/env bash
# ---------------------------------------------------------------------------
# Regenerate the #333 (321-B) direct routine oracles on FLEXPART 11.2.
#
# Links the unchanged #118 shared-height, #186 interior-W and #120
# surface-flux drivers against the unmodified 11.2 objects of the #318 build
# receipt (scripts/oracle_routine_probe.py view/run) and runs them on the
# unchanged v1 case inputs. The 11.1 launchers rebuild FLEXPART with
# makefile_gfortran, which 11.2 no longer ships; this launcher replaces only
# that build step and reuses the #80 linking harness (w_production_oracle.sh)
# and the #120 link line unchanged.
#
# Interior W additionally needs two independent 11.2 builds: each "fresh"
# stage compiles the pristine pinned source of the view from scratch with
# the qualified #318 build profile in its own container and scratch tree,
# then links and runs the same driver on the same input.
#
# Every stage runs inside the receipt's locked image. Results go to a new run
# directory; fixtures/ is never written here.
#
# Usage (repository root, Git Bash or Linux, Docker available):
#   bash scripts/interpolation/regenerate_met_b_11_2.sh <build-status.json> <new-run-dir>
# ---------------------------------------------------------------------------
set -euo pipefail

if [ "${1:-}" = "--in-container" ]; then
  R=/workspace/flexpart-gpu
  O=/workspace/target/probe
  CHECKOUT=/workspace/flexpart
  MANIFEST="${R}/reference/flexpart-11.2.json"
  PIN=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["pinned_commit"])' "${MANIFEST}")
  test "$(git -C "${CHECKOUT}" rev-parse HEAD)" = "${PIN}" || { echo 'view is not at the 11.2 pin' >&2; exit 1; }
  test -z "$(git -C "${CHECKOUT}" status --porcelain)" || { echo 'view checkout is dirty' >&2; exit 1; }

  # Link a #118/#186 driver with the #80 harness against ORACLE_SRC and run it.
  run_height_driver() {
    local kind="$1" directory="$2" source_dir="$3" build="$4"
    mkdir -p "${directory}" "${build}"
    cp "${R}/fixtures/interpolation/${kind}-v1/input.txt" "${directory}/input.txt"
    ORACLE_SRC="${source_dir}" DRIVER="${R}/scripts/interpolation/${kind//-/_}_oracle.f90" \
      bash "${R}/scripts/interpolation/w_production_oracle.sh" "${build}" \
      "${directory}/input.txt" "${directory}/output.txt" > "${directory}/driver-build-run.log" 2>&1
  }

  case "${2:-}" in
    cache)
      for kind in shared-height interior-w; do
        run_height_driver "${kind}" "${O}/${kind}" "${CHECKOUT}/src" "${O}/${kind}/build"
      done

      # #120 surface-flux temporal driver: the same link line as
      # surface_flux_temporal_oracle.sh, against the qualified objects.
      d="${O}/surface-flux-temporal"
      mkdir -p "${d}/build"
      python3 "${R}/scripts/interpolation/prepare_surface_flux_temporal_oracle.py" --emit-input "${d}/input.txt"
      cmp "${d}/input.txt" "${R}/fixtures/interpolation/surface-flux-temporal-v1/input.txt"
      {
        set -euo pipefail
        objects=$(find "${CHECKOUT}/src" -maxdepth 1 -type f -name '*.o' ! -name 'FLEXPART.o' -print | sort)
        test -n "${objects}" || { echo 'no qualified FLEXPART objects' >&2; exit 1; }
        cd "${d}/build"
        gfortran -O0 -I"${CHECKOUT}/src" -fopenmp -mcmodel=large -c \
          "${R}/scripts/interpolation/surface_flux_temporal_oracle.f90" \
          -o surface-flux-temporal-oracle-driver.o
        # shellcheck disable=SC2086
        gfortran -fopenmp -mcmodel=large surface-flux-temporal-oracle-driver.o ${objects} \
          -L/usr/lib/x86_64-linux-gnu -Wl,-rpath=/usr/lib/x86_64-linux-gnu \
          -Wl,-Map=surface-flux-temporal-oracle.link-map,--cref \
          -leccodes -leccodes_f90 -lm -lnetcdff -o surface-flux-temporal-oracle
        gfortran --version | sed -n '1p' > compiler-identity.txt
        printf '%s\n' ${objects} | sed "s#^${CHECKOUT}/src/##" > linked-objects.txt
        nm surface-flux-temporal-oracle > surface-flux-temporal-oracle.nm
        objdump -d --disassemble=MAIN__ surface-flux-temporal-oracle > surface-flux-temporal-oracle.call-sites
        ./surface-flux-temporal-oracle "${d}/input.txt" "${d}/output.txt"
      } > "${d}/driver-build-run.log" 2>&1
      ;;
    fresh)
      # One independent scratch build of the pristine 11.2 source. The
      # scratch prefix is the #186 fresh-build origin recorded in link maps.
      d="${O}/interior-w"
      mkdir -p "${d}"
      WORK=$(mktemp -d /tmp/flexpart-height-research.XXXXXXXX)
      mkdir -p "${WORK}/build/upstream"
      git -C "${CHECKOUT}" archive "${PIN}:src" | tar -x -C "${WORK}/build/upstream"
      mapfile -t make_arguments < <(python3 -c '
import json, sys
build = json.load(open(sys.argv[1]))["execution_profile"]["build"]
print("\n".join(build["make_arguments"]))' "${MANIFEST}")
      flags=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["execution_profile"]["build"]["effective_fortran_flags"])' "${MANIFEST}")
      (
        cd "${WORK}/build/upstream"
        make -f makefile "${make_arguments[@]}" "GIT_VERSION=${PIN}"
      ) > "${d}/full-build.log" 2>&1
      grep -qxF "FFLAGS: ${flags}" "${d}/full-build.log" || { echo 'fresh build flags differ from the qualified profile' >&2; exit 1; }
      test -z "$(git -C "${CHECKOUT}" status --porcelain)"
      (cd "${WORK}/build/upstream" && sha256sum ./*.o ./*.mod | sed 's#  \./#  #' | sort -k2) > "${d}/objects.sha256"
      run_height_driver interior-w "${d}" "${WORK}/build/upstream" "${WORK}/build"
      mkdir -p "${d}/build"
      cp -a "${WORK}/build/." "${d}/build/"
      rm -rf -- "${WORK}"
      ;;
    *)
      echo 'usage: --in-container cache|fresh' >&2
      exit 2
      ;;
  esac
  exit 0
fi

STATUS="${1:?usage: regenerate_met_b_11_2.sh <build-status.json> <new-run-dir>}"
RUN="${2:?missing new run directory}"
PY="${HOST_PYTHON:-python}"
# Container paths must reach Docker unchanged.
export MSYS_NO_PATHCONV=1
ROOT="$(cd "$(dirname "$0")/../.." && { pwd -W 2>/dev/null || pwd; })"
SELF=/workspace/flexpart-gpu/scripts/interpolation/regenerate_met_b_11_2.sh
test ! -e "${RUN}" || { echo "run directory already exists: ${RUN}" >&2; exit 1; }
"${PY}" "${ROOT}/scripts/oracle_routine_probe.py" view --build-status "${STATUS}" --output "${RUN}/view"
"${PY}" "${ROOT}/scripts/oracle_routine_probe.py" run --view "${RUN}/view" --output "${RUN}/probe" -- \
  bash "${SELF}" --in-container cache
for build in 1 2; do
  "${PY}" "${ROOT}/scripts/oracle_routine_probe.py" run --view "${RUN}/view" --output "${RUN}/fresh-${build}" -- \
    bash "${SELF}" --in-container fresh
done
"${PY}" "${ROOT}/scripts/oracle_routine_probe.py" verify-view --view "${RUN}/view"
echo "321-B 11.2 run complete: ${RUN}"
