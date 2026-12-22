# GDB 12.1 of the #320 observer on the modern glibc: only its non-glibc libraries are kept.
FROM flexpart-320-observer:11.2 AS gdb
FROM ghcr.io/grodahn/flexpart-gpu-oracle-fortran@sha256:2fa7636a75341458c473959e299338b76942f3bc0cd7f0282f5d0de7f96963f2
COPY --from=gdb /usr/bin/gdb /opt/observer-gdb/bin/gdb.real
COPY --from=gdb /usr/share/gdb /opt/observer-gdb/share/gdb
COPY --from=gdb /usr/lib/python3.10 /opt/observer-gdb/lib/python3.10
COPY --from=gdb /usr/lib/x86_64-linux-gnu /opt/observer-gdb/libs
RUN cd /opt/observer-gdb/libs && rm -f ld-linux* libc.so* libc-* libm.so* libm-* libmvec* libpthread* libdl* librt* libutil* libresolv* libthread_db* libnss* libanl* libBrokenLocale* libnsl* && printf '%s\n' '#!/bin/sh' 'export PYTHONHOME=/opt/observer-gdb' 'exec /lib64/ld-linux-x86-64.so.2 --library-path /opt/observer-gdb/libs /opt/observer-gdb/bin/gdb.real --data-directory=/opt/observer-gdb/share/gdb -iex "set auto-load safe-path /usr/lib/x86_64-linux-gnu" "$@"' > /usr/local/bin/gdb && chmod +x /usr/local/bin/gdb
