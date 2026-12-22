#!/usr/bin/env bash
# Link the #313 probe against the cached, unmodified FLEXPART 11.2 objects and run it.
# Container paths: /build (read-only artifacts), /era5 (read-only reader), /operands, /repo, /out.
set -euo pipefail
shopt -s extglob
test -z "$(ls -A /out)"
export OMP_NUM_THREADS=1 OMP_THREAD_LIMIT=1
gfortran -O0 -fopenmp -mcmodel=large -I/build -J/out /repo/docs/w-slope-attribution-313/original_probe.f90 \
  /build/!(FLEXPART).o -leccodes -leccodes_f90 -lnetcdff -o /out/w-slope-313-probe
nm /out/w-slope-313-probe >/tmp/symbols
for routine in verttransform_ecmwf verttransform_ecmwf_heights verttransform_ecmwf_windfields; do
  grep -q "__verttransform_mod_MOD_$routine\$" /tmp/symbols
done
# The probe must contain exactly the cached routine object.
(cd /build && sha256sum verttransform_mod.o windfields_mod.o qvsat_mod.o) >/out/objects.sha256
gfortran --version | head -1 >/out/toolchain.txt
ldd --version | head -1 >>/out/toolchain.txt
/out/w-slope-313-probe /era5 /operands /out >/out/probe.log
cd /out && sha256sum w-slope-313-probe ./*.probe.f32 >run.sha256
