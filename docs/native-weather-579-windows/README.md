# Stage B acceptance on native Windows

> Evidence of #579 at its recorded source revision. Since #602 the repository contains the binding patch:
> use [the Windows setup](../windows-eccodes.md) and leave out the steps for the registry copy and `$patch`.

This procedure builds the #579 runner on Windows x64 with MSVC, Rust 1.98.1, and ecCodes 2.34.1.
The [local binding patch](eccodes-0.14.0-windows.patch) applies to the registry source for `eccodes 0.14.0`.
It uses the ecCodes in-memory API for GRIB1 and GRIB2 frames and gives the C calls platform-width
`long` and `unsigned long` arguments. The runner continues to validate the file hash and GRIB
inventory before using decoded values.

Use an isolated worktree. The Cargo override creates a worktree-local lockfile entry for
`eccodes`; the rest of the lockfile remains pinned. The Windows reader in this patch is scoped to
the standard GRIB frames admitted by the repository decoders.

## Set up the local build

Install the MSVC C++ build tools and Windows SDK and make `micromamba` available. From PowerShell in
the worktree, use the [Windows package lock](conda-win-64.lock) to install the C library, DLLs and
build tools into a local environment. Fetch Cargo dependencies before copying the registry source.

```powershell
$artifacts = Join-Path $PWD 'docs/native-weather-579-windows'
$local = Join-Path $PWD '.local-eccodes'
$sdk = (Join-Path $local 'env/Library').Replace('\', '/')
micromamba create -y -r "$local/mamba-root" -p "$local/env" --file "$artifacts/conda-win-64.lock"
cargo fetch --locked
$upstream = Get-ChildItem "$env:USERPROFILE/.cargo/registry/src/*/eccodes-0.14.0" -Directory |
    Select-Object -First 1 -ExpandProperty FullName
Copy-Item -Recurse -LiteralPath $upstream -Destination "$local/eccodes-0.14.0"
git apply --directory=.local-eccodes/eccodes-0.14.0 "$artifacts/eccodes-0.14.0-windows.patch"
```

Give `eccodes-sys` the headers and import library for the DLL. The Conda package's original
`eccodes.pc` advertises `-lpng`, while the package environment provides `png16.lib`. The loader
resolves transitive DLLs from the environment's `Library/bin`.

```powershell
New-Item -ItemType Directory -Path "$local/pkgconfig"
@(
    "sdk=$sdk"
    'libdir=${sdk}/lib'
    'includedir=${sdk}/include'
    'Name: eccodes'
    'Description: ecCodes Windows DLL and import library'
    'Version: 2.34.1'
    'Libs: -L${libdir} -leccodes'
    'Cflags: -I${includedir}'
) | Set-Content "$local/pkgconfig/eccodes.pc"
$env:PATH = "$sdk/bin;$env:PATH"
$env:LIBCLANG_PATH = "$sdk/bin"
$env:PKG_CONFIG_PATH = "$local/pkgconfig"
$env:BINDGEN_EXTRA_CLANG_ARGS = '--target=x86_64-pc-windows-msvc'
$patch = 'patch.crates-io.eccodes.path=".local-eccodes/eccodes-0.14.0"'
pkg-config --modversion eccodes
codes_info -v
```

## Verify the decoder and run Stage B

Copy the retained prepared Stage B directory to a fresh evidence directory. Follow the
[dataset adoption and verification](../era5-datasets.md#stage-b-without-a-new-preparation)
instructions for the copy, and set `$PREPARED_STAGE_B` to it. Set `$EVIDENCE` to an existing
directory for the new receipts.

```powershell
$env:FLEXPART_GPU_540_PREPARED = $PREPARED_STAGE_B
$env:FLEXPART_GPU_540_OUTPUT = "$EVIDENCE/windows-decoder-stage-b.json"
cargo --config $patch test --offline --release --features eccodes --bin m1-scale-run -- --ignored --exact --nocapture prepared_decoder::test_prepared_decoder_equals_all_stage_b_bundles
cargo --config $patch test --offline --locked --release --features eccodes --test prepared_flex_extract --test prepared_weather_dataset -- --test-threads=1
git apply "$artifacts/complete-ledger.patch"
cargo --config $patch build --offline --locked --release --features eccodes --bin m1-scale-run --bin gpu-preflight
```

Require all eleven decoder comparisons to pass before running Stage B. Under the shared
`gpu-measurement.lock`, run `vulkaninfo.exe --summary` and
`target/release/gpu-preflight.exe --backend vulkan --json-output "$EVIDENCE/gpu-preflight.json"`.
Require hardware Vulkan on the MX150. Use the same `target/release/m1-scale-run.exe` and adapter for
both [Stage B invocations](../native-weather-loader.md#local-acceptance), and write a new
comparison receipt with `compare_weather_sources.py --output`. Keep both run directories.

The [ledger receipt patch](complete-ledger.patch) adds the observed `MassLedger` to each audited
report. The existing comparator includes that field in its exact comparison of `mass_ledgers`.
Require 97 observed boundaries per route, including the terminal boundary at 86,400 seconds.

The pinned Windows DLL was built with both ecCodes thread backends disabled. With parallel
decoder tests, the bundled definitions failed to initialize reliably. Run these checks serially.
The Stage B weather stream on this acceptance path decodes one analysis at a time.
