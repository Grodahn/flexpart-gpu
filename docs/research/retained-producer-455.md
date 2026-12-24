# Retained ADV-ANA-001-FP112 producer artifacts (#455)

The [original #53 receipt](../../fixtures/corpus/proofs/corpus-11.2-v1/ADV-ANA-001-FP112/run_manifest.json)
binds FLEXPART `d511c8cf8877a7fd1e57c48308706d0930687a62`, run
`49dfc56e33638ec99034260758ff3f45f044325bc607a63d4276e8d893a25aaf`, and
execution `fcea4e2940fb718d866c8f051dcce9ead885098bf5be75780abba664efba846c`.
The receipt is byte-identical to the one published in #324, with SHA-256
`31f47a19b35305d8463b329e9d1edcb1d243094fe6f83adc633dae577ea44636`.
Full #53 verification covers 30 inputs and 17 outputs. Paired attribution is
`PARTIAL` because the receipt represents one original execution.

## Materialize and verify

```text
python scripts/corpus/retained_original.py materialize --case ADV-ANA-001-FP112 --artifact-root target/retained-455
python scripts/corpus/retained_original.py verify --case ADV-ANA-001-FP112 --artifact-root target/retained-455
```

The first command requires a new directory. It verifies all paths and hashes
before publishing the tree. Each file is stored at `<artifact-root>/<key>`.
The original receipt is at `<artifact-root>/ADV-ANA-001-FP112/run_manifest.json`.
The second command checks the published root and prints the complete key/hash
inventory. Both commands call `run_provenance.verify_run_manifest` with the
explicit artifact root. The root is self-contained and can be copied to another
host. To consume original #52 inputs, the exact staged options are under
`ADV-ANA-001-FP112/options/` and the archived repository inputs are under
`ADV-ANA-001-FP112/repository/`.

## Recovery sources

- Historical Git paths are relative to commit `12ab0449f304dc077ca9f9dd4a2b63584df9eb0a`.
  Four files came from the existing #324 Windows checkout. Their CRLF bytes
  match the receipt and their LF-normalized contents match that Git revision.
- The options and `pathnames` came from
  `FLEXPART_DATA_ROOT/Target/corpus/oracle-releases/11.2/run.CRsq3RzD/fortran_run/ADV-ANA-001-FP112`.
- The four weather files came from
  `FLEXPART_DATA_ROOT/Target/oracle-cache/meteo/739538e2e19ab081b34799d4fd5f5c056022a957a0796604d46b5e295cc543e7`.
  The two synthetic GRIB members total about 31 KB before compression.
- The [input ZIP](../../fixtures/corpus/proofs/corpus-11.2-v1/ADV-ANA-001-FP112-producer-inputs.zip)
  retains those exact source bytes under their normalized keys. The existing
  [build receipt](../../fixtures/corpus/proofs/corpus-11.2-v1/build.json) and
  [original output directory](../../fixtures/corpus/proofs/corpus-11.2-v1/ADV-ANA-001-FP112/)
  supply the remaining files. The historical build identity comes from the
  original receipt and is preserved independently of the current reference environment.

Keep the input ZIP, build receipt, and original output directory together. The
retained corpus tools and #53 verification also remain active dependencies for
#457. The materialization requires only Python and the checked-out files. It
establishes artifact availability and integrity for the recorded execution.

## Checked artifact inventory

Every key below has the prefix `ADV-ANA-001-FP112/`.

| Artifact key | Expected SHA-256 | Available source | Verification state | Materialization |
| --- | --- | --- | --- | --- |
| `repository/reference/flexpart-11.2.json` | `36a04f9d9ba4d89fdb4be7eced13400373b8c25b733e16a78a063ac824325fa2` | Historical Git blob | SHA-256 matched | Input ZIP |
| `repository/fixtures/corpus/cases/ADV-ANA-001-FP112.json` | `7c4c5045ae1e7c700116789730d9a32388b5e796f610a0704fd3642780e5d7df` | Historical Git blob | SHA-256 matched | Input ZIP |
| `repository/fixtures/corpus/fortran/ADV-ANA-001/INPUT_DERIVATION.json` | `24e65d3b807b41dcc6fb189d43877aeeeee1a252ba42491ff77a76c4789d1779` | Historical Git blob | SHA-256 matched | Input ZIP |
| `repository/fixtures/corpus/fortran/ADV-ANA-001/METEO.txt` | `5dcea289b59e7d46ba0259ad541572ec7d144fba7f79cae87e85dc0a318a5667` | Historical Git blob | SHA-256 matched | Input ZIP |
| `repository/scripts/write_oracle_run_manifest.py` | `bb40f0d6d53596353b336cea76acc1672d6eebf2551aa5e3a8de302c6bd1c57d` | Historical Git blob | SHA-256 matched | Input ZIP |
| `repository/scripts/run-corpus.sh` | `1c8375d674e7d0e3ecf5c8fef78070e32826a163ba2732e7c24953abdfe1a06d` | Historical Git blob | SHA-256 matched | Input ZIP |
| `repository/scripts/corpus/decode_oracle_output.py` | `60e2f677a379e419d7392a7f0daaed50e25157b27c7a6a286ada06d84134134c` | Historical Windows checkout | SHA-256 matched | Input ZIP |
| `repository/scripts/provenance/run_provenance.py` | `3343c4d8aea7be9a77e278bc5cd8c1041bacee7c028378abde99ac81f32abb8f` | Historical Windows checkout | SHA-256 matched | Input ZIP |
| `repository/fixtures/corpus/corpus.json` | `ea2529980683059d23665a87d74c679fc869d1b087a1553dc804dee6c309dc4d` | Historical Git blob | SHA-256 matched | Input ZIP |
| `repository/fixtures/corpus/cases/ADV-ANA-001.json` | `6a5b8c95f69cb857daadf7960061a3a4e30a3da35e4f04b8d47c760ffc689917` | Historical Git blob | SHA-256 matched | Input ZIP |
| `repository/reference/species-physics/flexpart-11.2-sources-v2.json` | `e66dd84ac39d2f8cb9679317a660b02f4c22ef481f4eda001873e67c38dfe0bd` | Historical Git blob | SHA-256 matched | Input ZIP |
| `repository/scripts/generate_synthetic_grib.py` | `b537e50eae27333e2bed5d592d2381a6136a60a22d3130bbc6add8217effc353` | Historical Windows checkout | SHA-256 matched | Input ZIP |
| `repository/fixtures/corpus/fortran/ADV-ANA-001/METEO_ARGS.txt` | `fa07a45adf7e4cb5571074a9c257144facca1305d8de2dfa2dfc63d11e5a423d` | Historical Git blob | SHA-256 matched | Input ZIP |
| `repository/reference/oracle-meteorology/synthetic-grib-v1.json` | `3c2e66381adbff8f35b32b292a8643f3aaa5dcd1b43024f26c71a64adfd1c56b` | Historical Windows checkout | SHA-256 matched | Input ZIP |
| `options/AGECLASSES` | `9841fc0f1d25f2658cd44e7a8d6fb6b218bb0a196e4adcb2e069d2a27e0f9b98` | Shared original run | SHA-256 matched | Input ZIP |
| `options/COMMAND` | `c77ed0cbc8ecdb45521a49a97dcf9aac4868a7c64d70256fae6d636b9249f3a1` | Shared original run | SHA-256 matched | Input ZIP |
| `options/IGBP_int1.dat` | `0931bb9989bf96b2cb4361118d807e7df0d0429fdec19ada4cbd9a15d9e0d124` | Shared original run | SHA-256 matched | Input ZIP |
| `options/OUTGRID` | `74905f40c14902fc1bbd25b895d7007eed28680e4870a973556ecd09dcf826c6` | Shared original run | SHA-256 matched | Input ZIP |
| `options/PARTOPTIONS` | `daade94ca7d871cdf6c633147244866bc1bec944381ab58154b32fb775270fb0` | Shared original run | SHA-256 matched | Input ZIP |
| `options/RECEPTORS` | `d4695cc54c7178b43e2c874bbef65b1d2e3fad5a70b7da3143b39fdafa9d199d` | Shared original run | SHA-256 matched | Input ZIP |
| `options/RELEASES` | `87182b4dd826046dc9decc410346da4480914d03a6a486de25d4be3d70109a9c` | Shared original run | SHA-256 matched | Input ZIP |
| `options/sfcdata.t` | `f64072e7f7dcf0fa0bafda7662c6dbaee29f36da0f1f62f64e53778c2d2607d7` | Shared original run | SHA-256 matched | Input ZIP |
| `options/sfcdepo.t` | `8a361624d3986b66208a1842f55a48a6fdf97c249fe5a04b3bbf48f853e2d818` | Shared original run | SHA-256 matched | Input ZIP |
| `options/SPECIES/SPECIES_024` | `bca206e6b79baefbad0478d0e95ae21ef50a5958ee0463df159d3d0a63386020` | Shared original run | SHA-256 matched | Input ZIP |
| `meteo/AVAILABLE` | `7d8a3ddcd94d8e6cee9bf11a46b64f47c37adb8977dbdfdcc9e199bf15124687` | Shared weather cache | SHA-256 matched | Input ZIP |
| `meteo/EN2024010100` | `2869f1320e1688272a1befb9c1199dda8a61948edd137c5a71e95c92964c5fd5` | Shared weather cache | SHA-256 matched | Input ZIP |
| `meteo/EN2024010103` | `f08f6a2c64507cbf0d4793d4ce7d9cbe48ca770f2efe242aebfabd1b03d36f3d` | Shared weather cache | SHA-256 matched | Input ZIP |
| `meteo/meteo.json` | `ed1d456860a2931a8feaeed8177045c955bb70cfb290d1d04d8e8c1c58b4783f` | Shared weather cache | SHA-256 matched | Input ZIP |
| `pathnames` | `2d7c186bf1b65d25dc4b5134e714c06e06884a20802b89eff7534667e61728be` | Shared original run | SHA-256 matched | Input ZIP |
| `build.json` | `ba49f4212f186e362890d5f44cc7f91325cafd68a16a8f2ec51b02fe717dc509` | Tracked build receipt | SHA-256 matched | Copy from Git |
| `fortran.log` | `8cab491e1fb4ff4e93264671130db5af3544f4bbf88d32bf520e4ce0767d44a7` | Tracked original output | SHA-256 matched | Copy from Git |
| `oracle_summary.json` | `6637c0344324fea5293c2fb7d16bc89c4cfc1495000840fe4afaebc3e940f53e` | Tracked original output | SHA-256 matched | Copy from Git |
| `raw/COMMAND.namelist` | `d4a7472635c43bd03c82d2c31015a4187d132b0c15c1576a1aaeeba2dc656430` | Tracked original output | SHA-256 matched | Copy from Git |
| `raw/dates` | `ffe80f4cacf16ce048e9c249a4bc63b348e55109b94d3011f19f600a6be33020` | Tracked original output | SHA-256 matched | Copy from Git |
| `raw/factor_drygrid` | `e8131a49645c7554f4e5012bf21c7e99d235169f6822f4778331499a1d7779ca` | Tracked original output | SHA-256 matched | Copy from Git |
| `raw/grid_conc_20240101003000_001` | `9fc3d9a24ed81635cc067dd7de9d7aab87d6597cce7db75c6a6fbc30b2e597e9` | Tracked original output | SHA-256 matched | Copy from Git |
| `raw/grid_conc_20240101010000_001` | `3c7c5632e05398c14dedf5e0e6d6f25d8dfedc35b5a842f8bc964f34966fe2c5` | Tracked original output | SHA-256 matched | Copy from Git |
| `raw/header` | `1a8a2052a3fa21eb78766d8b9e886cfc5748d99150e6b567cda139239f1a5a32` | Tracked original output | SHA-256 matched | Copy from Git |
| `raw/header_txt` | `274793890ad76f5333ddd148452409f7623ee64e347c56b4a4f601d347c21e42` | Tracked original output | SHA-256 matched | Copy from Git |
| `raw/header_txt_releases` | `00afe8e0d6e5f2265d05122911359bb3698cdea60e5083862d46dfc5d1e8f0f2` | Tracked original output | SHA-256 matched | Copy from Git |
| `raw/OUTGRID.namelist` | `0a8bebaf0cb5316e4198ec00ba2e0a5db0e49f74f8b8eae027e1f942273922ef` | Tracked original output | SHA-256 matched | Copy from Git |
| `raw/PARTOPTIONS.namelist` | `314e24a63e66d82720d9afe52f18800b07cc883f0952c3dfcba3334df443a2d3` | Tracked original output | SHA-256 matched | Copy from Git |
| `raw/partoutput_20240101000000_init.nc` | `7e8f4eb85e349ac000f7b9a13c04f7c33356fff90273780b3f7caac57b0f6e1f` | Tracked original output | SHA-256 matched | Copy from Git |
| `raw/RELEASES.namelist` | `1403838536b3ad7197481faca76bd6adcd8a19e615deb2c6da6807d96d0daba1` | Tracked original output | SHA-256 matched | Copy from Git |
| `raw/SPECIES_024.namelist` | `55c674f0193c9d3857d7685b103f549548103b410e3d7243b161b11db7c3967c` | Tracked original output | SHA-256 matched | Copy from Git |
| `raw/totals.nc` | `51398481d703f20750b90774cc72e09720f007ba67422543dd6561b6943db6ae` | Tracked original output | SHA-256 matched | Copy from Git |
| `runtime_profile.json` | `6699678ae6919a2a525d5e6002375836ebc62dfdfb715cc915da2f078048b121` | Tracked original output | SHA-256 matched | Copy from Git |
