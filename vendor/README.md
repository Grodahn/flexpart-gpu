# Vendored dependencies

## eccodes 0.14.0

The published crate `eccodes` 0.14.0 builds on Unix only. `[patch.crates-io]` in
[Cargo.toml](../Cargo.toml) replaces it on every platform by the copy in [eccodes](eccodes), so a clean
checkout needs no change of the Cargo registry. `eccodes-sys` 0.7.0 comes unchanged from crates.io.

| Item | Value |
| --- | --- |
| Source | crates.io, `eccodes-0.14.0.crate`, SHA-256 `5dccc5ca41f38faa517f9d27c6b46ad81cb4f96a4d47e7f9005546b55f289ec3` |
| Upstream | <https://github.com/ScaleWeather/eccodes>, commit `9fcf823b31dfedf66697b27b9ba7d59fe78c7b61` |
| License | [Apache-2.0](eccodes/LICENSE) |
| Changes | [eccodes-0.14.0-windows.patch](eccodes-0.14.0-windows.patch): the [patch tested in #579](../docs/native-weather-579-windows/eccodes-0.14.0-windows.patch) and a notice in the first line of each changed file |
| Left out | `Cargo.lock`, `Cargo.toml.orig` and `.gitignore` of the crate |

What the patch changes:

- **C integers.** Reads use the C `long` of the platform, also for arrays, and widen it to `i64`. Writes on Windows
  convert each value with a check; a value outside the 32 bits returns `CodesInvalidArgument` and changes nothing.
  Flags use the C `unsigned long`.
- **Input on Windows.** `fdopen` and `fmemopen` do not exist there. The reader keeps the bytes in memory and passes each
  GRIB frame to `codes_handle_new_from_message`. It takes GRIB1 frames without the ECMWF extension for large messages and
  GRIB2 frames. Any other byte between frames is an error, whereas Unix skips it.
- **Unix.** The calls and types stay the same.

[The offline test](../scripts/windows/test_decoder_checks.py) takes the patch back and compares every file with the
hashes of the published crate in [eccodes-source.json](eccodes-source.json). To change the copy, change the patch with it.
Remove the copy when upstream supports Windows with these properties.
