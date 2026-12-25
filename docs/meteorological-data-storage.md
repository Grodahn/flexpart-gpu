# Shared meteorological input storage

`FLEXPART_DATA_ROOT` is an optional absolute path to the parent of the direct
provider directories `ERA5`, `ICON-EU` and `IFS`. Point it outside the checkout
so independent worktrees can use the same bytes. For example, on Windows the
directories can be `D:\Dev\FLEXPART-gpu\ERA5`,
`D:\Dev\FLEXPART-gpu\ICON-EU` and `D:\Dev\FLEXPART-gpu\IFS`.
A `Target` directory at the same level is a build-artifact directory. Limit
operations to the selected dataset directory and its acquisition staging area.

Before requesting data, inspect the provider directory and read the available
request and provenance records. Use a dataset-specific directory whose identity
includes the source and product, cycle or coverage period, spatial domain and
resolution, levels and fields, and exact request where applicable. Check the
complete file inventory against that request and verify any recorded checksums.
A filename or date alone cannot establish identity. The owning scientific
contract determines admission of reused inputs.

Treat verified inputs as immutable. Keep downloaded source bytes, requests,
retrieval manifests, checksums and licensing together. Put prepared
meteorology, build files and issue-specific evidence elsewhere. For example,
`ERA5/ETEX-1994/issue-264-evidence` can hold an archived run with its original
relative paths preserved.

Use one writer per dataset. Keep in-progress acquisitions in separate staging
directories and make completed inputs visible only after verification. If the
request cannot be matched or a write is already underway, stop with an explicit
diagnostic or use a distinct unused dataset directory. Resolve abandoned
acquisitions with their owner before reattempting them.

Datasets of a declared region and period have their own tool, which follows these
rules for retrieval, verification and preparation: [ERA5 datasets](era5-datasets.md).

## Shell setup

PowerShell can set the user-scoped value for future sessions and assign it to
the current shell immediately.

```powershell
[Environment]::SetEnvironmentVariable('FLEXPART_DATA_ROOT', 'D:\Dev\FLEXPART-gpu', 'User')
$env:FLEXPART_DATA_ROOT = 'D:\Dev\FLEXPART-gpu'
```

In a POSIX shell, export the absolute path. Choose a directory writable by the
user responsible for acquisition and readable by the consumers.

```bash
export FLEXPART_DATA_ROOT="/srv/shared meteorology"
```

Use Git Bash to run the ETEX shell script on Windows. The script accepts the
inherited Windows path from PowerShell or a quoted Git Bash drive path.

```bash
export FLEXPART_DATA_ROOT="/d/Dev/FLEXPART data"
# Equivalent Windows spelling in Git Bash:
export FLEXPART_DATA_ROOT='D:\Dev\FLEXPART data'
bash scripts/run-etex.sh download
bash scripts/run-etex.sh prepare
```

For the explicit-output examples below, use POSIX spelling in a POSIX shell or
set the value to a drive path with forward slashes in Git Bash, such as
`D:/Dev/FLEXPART data`. Quote every path expansion.

## ETEX raw inputs

With the root configured, full-profile `download` and `prepare` use
`ERA5/ETEX-1994/arco-era5` under that root. The existing hourly pressure-level
ARCO request determines the source, period, grid, levels and fields. Before
reuse, the script verifies request metadata, coordinate arrays and the
required array inventory, shapes and file lengths. Acquisition takes a
dataset-specific `.arco-era5.lock`, stages under the lock and publishes the
validated directory in one rename. A leftover lock after interruption requires
the acquisition owner to confirm that the writer has stopped before clearing
the lock and its staging data. An invalid existing dataset produces an error
and stays available for inspection.

The unset-root fallback is `target/etex/era5_raw` in the current checkout.
The mini profile uses `fixtures/etex/native-mini`. Prepared meteo and run
outputs remain under the checkout's `target/etex` (or `target/etex/mini`).

## Explicit retrieval destinations

Use the appropriate existing CLI and pass a dedicated output directory. These
commands are acquisition examples. Coordinate one writer and verify the
resulting request and retrieval artifacts before making the dataset available
to consumers.

For ICON-EU use a new or empty directory and a request that fixes the cycle,
domain, levels and fields. The example uses the repository's frozen request
and manifest. A byte-identical mirror can serve archived requests.

```bash
python scripts/provider/icon_eu_fetch.py \
  --request fixtures/meteorology/icon-eu-audit-v1/sample-request.json \
  --expect fixtures/meteorology/icon-eu-audit-v1/retrieval-manifest.json \
  --output "${FLEXPART_DATA_ROOT}/ICON-EU/dwd-audit-v1/sample-request"
```

For IFS Open Data set `IFS_CYCLE` to an available `YYYYMMDDHH` cycle at 00 or
12 UTC. Use a new or empty directory for the fixed representative selection.

```bash
cycle="${IFS_CYCLE:?Set an available IFS 00 or 12 UTC cycle}"
python scripts/provider/ifs_open_fetch.py --cycle "$cycle" --messages \
  --output "${FLEXPART_DATA_ROOT}/IFS/open-data/${cycle}/oper-fc-representative"
```

For the pinned ERA5 Complete ETEX pressure requests, each day has distinct
destination files. The CLI rejects an existing payload, request record or
partial file for the selected day. [Retrieval prerequisites](era5-etex-native-decoder.md).

```bash
python scripts/etex/retrieve_etex_lnsp.py 23 "${FLEXPART_DATA_ROOT}/ERA5/ETEX-1994/cds-complete-lnsp"
python scripts/etex/retrieve_etex_lnsp.py 24 "${FLEXPART_DATA_ROOT}/ERA5/ETEX-1994/cds-complete-lnsp"
```

## Containers

Full-profile ETEX preparation reads raw arrays on the host. The default Fortran
container consumes the prepared files under `/workspace/target/etex`, and mini
uses the existing checkout mount at `/workspace/flexpart-gpu`. Both retain their
existing Compose mounts.

If running a preparer inside a container, bind the completed dataset at a
container path and pass that path to the consumer. For example, merge these
volumes into the service running the preparer. Use `--era5-dir /inputs/era5`
and `--output-dir /outputs/meteo` inside the container.

```yaml
volumes:
  - type: bind
    source: "${FLEXPART_DATA_ROOT}/ERA5/ETEX-1994/arco-era5"
    target: /inputs/era5
    read_only: true
  - type: bind
    source: ../target/etex
    target: /outputs
```

For Compose launched from Windows, supply a Docker-visible host path, such as
`D:/Dev/FLEXPART data`, and ensure Docker can access that drive. The bind mount
gives the container access to the data. Use the existing fixture mounts for CI
and the mini profile.
