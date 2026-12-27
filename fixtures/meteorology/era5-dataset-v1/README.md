# Declared ERA5 datasets (#578)

| File | Content |
| --- | --- |
| `m1-scale-b.json`, `m1-scale-c.json` | Declarations of the #466 workloads. They give the historical requests. |
| `europe-14d.json`, `europe-21d.json` | Declarations. The data of `europe-21d` are retrieved and prepared (#611), `europe-14d` is only a dry run. |
| `m1-scale-b-pbl-fluxes.json`, `europe-21d-pbl-fluxes.json` | [Supplements](../../../docs/era5-datasets.md#supplement-with-the-surface-flux-parameters) with the surface flux parameters (#622). Both are retrieved and [prepared](../../../docs/era5-datasets.md#evidence-of-the-europe-dataset). |
| `europe-21d-pbl-fluxes.plan.json` | Output of `plan` for the Europe supplement |
| `m1-scale-b.dataset.json` | Manifest of the accepted stage B preparation, derived from its [receipt](../../scale/m1-scale-b-466-v1/preparation.json). The GRIB files are not in the repository. |
| `m1-scale-b-pbl-fluxes.dataset.json` | Manifest of the same analyses with the surface fluxes added (#623) |
| `m1-scale-b-pbl-fluxes.inventory.txt` | The flux records of its 11 files, listed by `grib_ls` of ecCodes 2.34.1 |

Format, commands and open acceptance: [ERA5 datasets](../../../docs/era5-datasets.md).
