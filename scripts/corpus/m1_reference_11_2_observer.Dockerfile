FROM ghcr.io/grodahn/flexpart-gpu-oracle-fortran@sha256:0ebf93dab66258911176fd8a9534bc8a78edfe986a1391a84a69dcf879316411
RUN apt-get update && apt-get install -y --no-install-recommends gdb=12.1-0ubuntu1~22.04.2 && rm -rf /var/lib/apt/lists/*
