# M1 observer of `resolute-eccodes-2.34.1` (#415): the locked #358 image plus the
# GDB of its own Ubuntu snapshot. A pin line reads: SHA256 PACKAGE VERSION.
FROM ghcr.io/grodahn/flexpart-gpu-oracle-fortran@sha256:2fa7636a75341458c473959e299338b76942f3bc0cd7f0282f5d0de7f96963f2
COPY <<'PINS' /opt/oracle-environment/observer-packages.sha256
e1034f3c120b99d9a34964b274d81d7525c4f22bf76f9f31308014a6bec20b3e gdb 17.1-2ubuntu1
PINS
RUN pinned-install /opt/oracle-environment/observer-packages.sha256
