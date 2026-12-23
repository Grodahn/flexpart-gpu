#!/usr/bin/env bash
# The #118 shared-height, #186 interior-W and #120 surface-flux originals of
# the technical gate. Runs inside the locked image through
# oracle_routine_probe.py (gate_oracle.py, group met-b): /workspace/flexpart
# holds the pinned checkout with the objects of the verified build.
set -euo pipefail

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
  cp "${R}/fixtures/interpolation/${kind}-v2/input.txt" "${directory}/input.txt"
  ORACLE_SRC="${source_dir}" DRIVER="${R}/scripts/interpolation/${kind//-/_}_oracle.f90" \
    bash "${R}/scripts/interpolation/w_production_oracle.sh" "${build}" \
    "${directory}/input.txt" "${directory}/output.txt" > "${directory}/driver-build-run.log" 2>&1
}

for kind in shared-height interior-w; do
  run_height_driver "${kind}" "${O}/${kind}" "${CHECKOUT}/src" "${O}/${kind}/build"
done

# #120 surface-flux temporal driver.
d="${O}/surface-flux-temporal"
mkdir -p "${d}/build"
python3 "${R}/scripts/interpolation/prepare_surface_flux_temporal_oracle.py" --emit-input "${d}/input.txt"
cmp "${d}/input.txt" "${R}/fixtures/interpolation/surface-flux-temporal-v2/input.txt"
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
