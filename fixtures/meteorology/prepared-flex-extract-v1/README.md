# Prepared flex_extract fixtures (#540, #624, #812)

| File | Content | Evidence |
| --- | --- | --- |
| `synthetic.grib` | 5 x 4 cells, 3 levels, 23 records with invented values | Mapping and rejections only. It is no output of `calc_etadot`. |
| `1994102321.grib` | Prepared analysis 1994-10-23 21 UTC of the 65 x 41 M1 grid, 137 levels | Genuine output of `calc_etadot` and `deacc_fluxes`. The original FLEXPART 11.2 reader read these bytes in #320. |
| `fluxes-1994102406.grib`, `fluxes-1994102412.grib` | The four surface flux records of two stage B analyses of #623, 121 x 81 cells | Genuine output of `deacc_fluxes`, bytes as in the prepared files. Sunrise has negative solar radiation, noon an upward heat flux. |
| `stage-b-fluxes.json` | Digests, extremes and means of the canonical fluxes of all 11 stage B analyses | Independent decode. The prepared files are not in the repository. |
| `europe-negative-humidity.json` | Digests of all canonical fields and the cells with negative humidity, for three analyses of both Europe datasets; digests of 11 height columns | Independent decode, and heights from the original FLEXPART 11.2 routines on the same files. The prepared files are not in the repository. |
| `stage-b.json` | Receipt of the local comparison with all 11 stage B bundles of #466 | Bit-identical. The GRIB files are not in the repository. Its times are no benchmark. |

Each other JSON file holds the declaration and the binary32 digests from an independent decode with the ecCodes
Python bindings. [`prepared_flex_extract.py`](../../../scripts/fixtures/prepared_flex_extract.py) writes and checks them.
A listed file that is absent makes the check and the Rust test fail
([local acceptance](../../../docs/prepared-flex-extract-decoder.md#local-acceptance)).

The ERA5 data were retrieved from the CDS dataset ERA5 Complete, DOI
[10.24381/cds.143582cf](https://doi.org/10.24381/cds.143582cf), licence CC BY.
Contains modified Copernicus Climate Change Service information 2026. Neither the European Commission nor ECMWF
is responsible for any use that may be made of this information.
