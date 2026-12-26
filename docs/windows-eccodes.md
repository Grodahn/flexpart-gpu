# Native ecCodes decoding on Windows x64

[#602](https://github.com/Grodahn/flexpart-gpu/issues/602) supports the Cargo feature `eccodes` on
`x86_64-pc-windows-msvc` with ecCodes 2.34.1. The [vendored binding](../vendor/README.md) is part of the checkout.
The claim ends at the decoder: equal fields, motion and identities on the #540 fixtures. It is no transport parity.

## Setup

Install the MSVC C++ build tools with a Windows SDK, Rust and Git. The CI uses Rust 1.98.1. Then run this in PowerShell in
the root of the checkout:

```powershell
powershell -ExecutionPolicy Bypass -File scripts/windows/provision_eccodes.ps1
```

```powershell
. ./.local-eccodes/env.ps1
```

```powershell
cargo build --locked --features eccodes --bin m1-scale-run
```

Load `env.ps1` in every new shell, also to start a finished program, because Windows finds the DLLs through `PATH`.
The checkout path must have no blanks; otherwise give another folder with `-Destination`. To start again, delete `.local-eccodes`.

## What is installed

[The script](../scripts/windows/provision_eccodes.ps1) needs `conda.anaconda.org` and writes only below `.local-eccodes`.

| Part | Source |
| --- | --- |
| Package manager | micromamba 2.4.0 from conda-forge, checked by SHA-256 |
| Library, headers, import library, DLLs, `pkg-config`, libclang | the 37 packages of [the lock](../scripts/windows/eccodes-win-64.lock), each checked by SHA-256. It is the package set of the #579 acceptance. |
| Definitions | inside `eccodes_memfs.dll`. The script clears `ECCODES_DEFINITION_PATH` and `ECCODES_SAMPLES_PATH`, which would replace them. |
| Variables | `PATH`, `PKG_CONFIG`, `PKG_CONFIG_PATH`, `LIBCLANG_PATH` and `BINDGEN_EXTRA_CLANG_ARGS` in `env.ps1` |

[eccodes-win-64.json](../scripts/windows/eccodes-win-64.json) names the package and the SHA-256 of `eccodes.dll` and
`eccodes_memfs.dll`. The script checks the files. The test
`test_eccodes_binding_loads_the_pinned_windows_libraries` checks the DLLs that its process really loaded.

## Threads

The package was built without an ecCodes thread backend. Its global context and definition tables have no protection, and
parallel decoder tests failed in #579.

- **Decoders of this crate:** each holds [one lock](../src/io/eccodes_access.rs) of the process from its first to its last
  ecCodes call. Callers on several threads are safe and wait for each other. On Linux there is no such lock.
- **Direct use of the crate `eccodes`:** has no lock. The tests change messages this way, so run them with
  `--test-threads=1` on Windows.
- **For #573 (asynchronous preparation):** one background thread may decode while other threads compute. Two analyses never
  decode at the same time in one process, so more decoding threads give no gain. Parallel decoding needs another ecCodes
  package and its own qualification.

## C integers

A C `long` has 32 bits on Windows. The binding refuses to write a larger value. When it reads, ecCodes itself has already
converted the key to a `long`: an unsigned header value above 2147483647 cannot be read correctly on Windows. No key of the
decoders reaches this size, because angles have at most 360000000 units and dates eight digits. A new decoder must check this.

## Checks

```powershell
python scripts/windows/decoder_checks.py
```

[The script](../scripts/windows/decoder_checks.py) needs a clean checkout. It builds `m1-scale-run` and runs the binding tests, the genuine
analysis, the other decoder tests and the dataset tests, one test at a time. Cargo also succeeds when a filter matches
no test, so each step requires exactly the tests that the source declares. Logs and `provenance.json` (source, toolchain,
package, loaded DLLs, passed tests) go to `target/windows-eccodes`, which must not exist yet.

The CI check `windows-eccodes-decoder` in [the decoder workflow](../.github/workflows/era5-etex-decoder.yml) runs the setup and this
script on `windows-2025` for every pull request and push to `main`, without a GPU or weather data from outside.
Repeat it after every change of `Cargo.lock`, for example the wgpu migration
([#599](https://github.com/Grodahn/flexpart-gpu/issues/599)).
