#!/usr/bin/env bash
# The #30 vertical, #71 interpolation, #80 W-production and GRIB2 dispatch
# originals of the technical gate. Runs inside the locked image through
# oracle_routine_probe.py (gate_oracle.py, group met-a): /workspace/flexpart
# holds the pinned checkout with the objects of the verified build.
set -euo pipefail

R=/workspace/flexpart-gpu
O=/workspace/target/probe
CHECKOUT=/workspace/flexpart
MANIFEST="${R}/reference/flexpart-11.2.json"
mkdir -p "${O}/vertical-column/oracle-build" "${O}/interpolation/oracle-build" \
  "${O}/interpolation/oracle-output" "${O}/w-production-oracle/oracle-build"

# #30 vertical routine oracle: synthetic and real ERA5/ETEX columns.
python3 "${R}/scripts/vertical/prepare_oracle_column.py" \
  --snapshot "${R}/fixtures/vertical/synthetic-column-v1.json" \
  --motion "${R}/fixtures/vertical/synthetic-omega-interface-v1.json" \
  --output "${O}/vertical-column/oracle-input.txt"
python3 "${R}/scripts/vertical/extract_real_etex_column.py" \
  --canonical "${R}/fixtures/meteorology/era5-etex-native-v1.json" \
  --canonical-provenance "${R}/fixtures/meteorology/era5-etex-native-v1.provenance.json" \
  --surface-archive "${R}/fixtures/etex/native-mini/era5-surface-19941023-24.npz" \
  --output "${O}/vertical-column/real-column-snapshot.json" \
  --provenance-output "${O}/vertical-column/real-column-fixture-provenance.json"
python3 "${R}/scripts/vertical/prepare_oracle_column.py" \
  --snapshot "${O}/vertical-column/real-column-snapshot.json" \
  --output "${O}/vertical-column/real-oracle-input.txt"
build="${O}/vertical-column/oracle-build"
bash "${R}/scripts/vertical/build_direct_oracle.sh" "${build}" > "${O}/vertical-column/build.log" 2>&1
for kind in '' real-; do
  "${build}/flexpart-vertical-routine-oracle" "${O}/vertical-column/${kind}oracle-input.txt" \
    "${O}/vertical-column/${kind}routine-oracle-output.txt"
  "${build}/vertical-conformance-harness" "${O}/vertical-column/${kind}oracle-input.txt" \
    "${O}/vertical-column/${kind}conformance-output.txt"
done
python3 "${R}/scripts/vertical/write_direct_oracle_provenance.py" \
  --binary "${build}/flexpart-vertical-routine-oracle" \
  --driver-source "${R}/scripts/vertical/direct_oracle_driver.f90" \
  --oracle-checkout "${CHECKOUT}" --reference-manifest "${MANIFEST}" \
  --output "${O}/vertical-column/routine-oracle-provenance.json"

# #71 interpolation contract.
interp=(--input-dir "${O}/interpolation/oracle-input"
  --output-dir "${O}/interpolation/oracle-output"
  --binary "${O}/interpolation/oracle-build/interpolation-oracle"
  --oracle-checkout "${CHECKOUT}" --reference-manifest "${MANIFEST}"
  --vertical-routine-oracle-output "${O}/vertical-column/routine-oracle-output.txt"
  --real-vertical-routine-oracle-output "${O}/vertical-column/real-routine-oracle-output.txt"
  --out-fixture "${O}/interpolation/contract-v2.json")
python3 "${R}/scripts/interpolation/prepare_interpolation_fixtures.py" --emit-inputs-only "${interp[@]}"
for name in horizontal-interior horizontal-geographic-interior horizontal-periodic-wrap \
    vertical-model-levels vertical-interface-wzlev temporal-bilinear rain-layer-fields \
    real-era5-etex-temperature-column; do
  bash "${R}/scripts/interpolation/direct_oracle.sh" "${O}/interpolation/oracle-build" \
    "${O}/interpolation/oracle-input/${name}/${name}.txt" "${O}/interpolation/oracle-output/${name}.out"
done > "${O}/interpolation/oracle-build-run.log" 2>&1
python3 "${R}/scripts/interpolation/prepare_interpolation_fixtures.py" --offline "${interp[@]}" \
  --out-provenance "${O}/interpolation/contract-v2.provenance.json"

# #80 production W oracle.
w=(--snapshot "${R}/fixtures/vertical/synthetic-column-v1.json"
  --motion "${R}/fixtures/vertical/synthetic-omega-interface-nonlinear-v1.json"
  --oracle-input "${O}/w-production-oracle/oracle-input.txt")
python3 "${R}/scripts/interpolation/prepare_w_production_oracle.py" "${w[@]}" --emit-input-only
wb="${O}/w-production-oracle/oracle-build"
bash "${R}/scripts/interpolation/w_production_oracle.sh" "${wb}" \
  "${O}/w-production-oracle/oracle-input.txt" "${O}/w-production-oracle/oracle-output.txt" \
  > "${O}/w-production-oracle/oracle-build-run.log" 2>&1
python3 "${R}/scripts/interpolation/prepare_w_production_oracle.py" "${w[@]}" \
  --oracle-output "${O}/w-production-oracle/oracle-output.txt" \
  --oracle-checkout "${CHECKOUT}" --reference-manifest "${MANIFEST}" \
  --binary "${wb}/w-production-oracle" \
  --driver "${R}/scripts/interpolation/w_production_oracle.f90" \
  --harness "${R}/scripts/interpolation/w_production_oracle.sh" \
  --nm-output "${wb}/w-production-oracle.nm" --call-sites "${wb}/w-production-oracle.call-sites" \
  --link-map "${wb}/w-production-oracle.link-map" --linked-objects "${wb}/linked-objects.txt" \
  --compiler-identity "${wb}/compiler-identity.txt" \
  --real-fixture "${R}/fixtures/meteorology/era5-etex-native-v1.json" \
  --report "${O}/w-production-oracle/w-production-oracle-v2.json"

# 11.2 GRIB2 parameter dispatch for the omega/etadot reader crosswalk.
d="${O}/grib2-dispatch"
mkdir -p "${d}"
objects=$(find "${CHECKOUT}/src" -maxdepth 1 -type f -name '*.o' ! -name 'FLEXPART.o' -print | sort)
# shellcheck disable=SC2086
gfortran -O0 -I"${CHECKOUT}/src" -J"${d}" -fopenmp -mcmodel=large \
  "${R}/scripts/meteorology/grib2_param_dispatch_oracle.f90" ${objects} \
  -leccodes -leccodes_f90 -lm -lnetcdff -o "${d}/grib2-param-dispatch-oracle"
printf '%s\n' ${objects} | sed "s#^${CHECKOUT}/src/##" > "${d}/linked-objects.txt"
gfortran --version | sed -n '1p' > "${d}/compiler-identity.txt"
nm "${d}/grib2-param-dispatch-oracle" > "${d}/grib2-param-dispatch-oracle.nm"
grep -q '__windfields_mod_MOD_grib2_to_grib1_param' "${d}/grib2-param-dispatch-oracle.nm"
cp "${R}/scripts/meteorology/omega-dispatch-input-v1.txt" "${d}/dispatch-input.txt"
"${d}/grib2-param-dispatch-oracle" "${d}/dispatch-input.txt" "${d}/dispatch-output.txt" \
  > "${d}/dispatch-stdout.txt"
