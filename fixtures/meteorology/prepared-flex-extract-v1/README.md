# Prepared flex_extract fixtures (#540)

| File | Content | Evidence |
| --- | --- | --- |
| `synthetic.grib` | 5 x 4 cells, 3 levels, 23 records with invented values | Mapping and rejections only. It is no output of `calc_etadot`. |
| `1994102321.grib` | Prepared analysis 1994-10-23 21 UTC of the 65 x 41 M1 grid, 137 levels | Genuine output of `calc_etadot` and `deacc_fluxes`. The original FLEXPART 11.2 reader read these bytes in #320. |

Each JSON file holds the declaration and the binary32 digests from an independent decode with the ecCodes
Python bindings. [`prepared_flex_extract.py`](../../../scripts/fixtures/prepared_flex_extract.py) writes and checks them.
A listed file that is absent makes the check and the Rust test fail
([local acceptance](../../../docs/prepared-flex-extract-decoder.md#local-acceptance)).

The ERA5 data were retrieved from the CDS dataset ERA5 Complete, DOI
[10.24381/cds.143582cf](https://doi.org/10.24381/cds.143582cf), licence CC BY.
Contains modified Copernicus Climate Change Service information 2026. Neither the European Commission nor ECMWF
is responsible for any use that may be made of this information.
