# Tropopause height of the original (#651)

Phase A of [#651](https://github.com/Grodahn/flexpart-gpu/issues/651): where FLEXPART 11.2 takes the tropopause height
from, which inputs it needs, and which contract a producer has to meet. This document gives no device result and no
parity verdict. There is no producer yet, so there is no usable production field.

- **Reference.** FLEXPART 11.2, commit `d511c8cf8877a7fd1e57c48308706d0930687a62`, environment
  `resolute-eccodes-2.34.1`, `eta=no`, unmodified routines, ECMWF branch, mother grid.
- **Registration.** [`registration.json`](../../fixtures/meteorology/tropopause-651-v1/registration.json): columns,
  expectations, wrong rules and candidate rules, committed before the first original run.
- **Evidence.** [Original rows](../../fixtures/meteorology/tropopause-651-v1/output.txt) from two byte-equal runs,
  [receipt](../../fixtures/meteorology/tropopause-651-v1/oracle.json),
  [report](../../fixtures/meteorology/tropopause-651-v1/report.json).

## Rule of the original

The original reads no tropopause from its weather files. `getfields_mod::calcpar` derives it once for each grid point of
each analysis when it reads the analysis.

| Step | Source | Rule |
| --- | --- | --- |
| Heights | `getfields_mod.f90:1081-1103` | Hydrostatic heights above ground from surface pressure, 2 m temperature and dew point, and the native columns of temperature and humidity. The formula and its order are those of `verttransform_ecmwf_heights` (`verttransform_mod.f90:2018-2043`). |
| Minimum height | 958-970 | 5000 m up to 20 degrees latitude, 2500 m from 40 degrees, linear in between, the same in both hemispheres. It is a height above ground. |
| First candidate | 1111-1124 | The lowest model level at or above the minimum height. The ground level does not count. |
| Criterion | 1130-1141 | From the candidate `k`, the first level `l` more than 2000 m above it decides: `(T(k) - T(l)) / (z(l) - z(k)) < 0.002 K/m`. Otherwise the next level is the candidate. |
| Result | 1134 | The height of level `k` in metres above ground. There is no interpolation between levels. |

Points that a general thermal tropopause would do differently:

- The quotient uses the temperature, not the virtual temperature. The heights use the virtual temperature.
- Only one level decides. The levels less than 2000 m above the candidate have no effect. The WMO definition tests them.
- The result is always the height of a model level.
- The heights are above ground. The original does not add the orography. Particle heights have the same reference.

### No tropopause found

If no level meets the criterion, `calcpar` assigns nothing (1130-1141). The field keeps the value that the memory slot had:
the value of an older analysis, or the undefined content after `allocate` (`windfields_mod.f90:4004`). Rows
`missing` and `stale-after` show it. The original gives no warning.

An old or undefined value is not a rule to copy. The candidate must report such a column as missing
([discrepancy policy](../GPU_CONTRACT.md#known-reference-discrepancies)). The case needs a stable layer that starts less than
2000 m below the top, or a top below the minimum height. It did not occur in the 137-level data below.

### Time, space and consumers

| Reader | Source | Sampling |
| --- | --- | --- |
| Turbulence above the boundary layer | `advance_mod.f90:198` calls `interpol_htropo_hmix` (`interpol_mod.f90:1124-1163`), then `turbulence_mod.f90:203-211` | Point `int(x), int(y)`, limited to the grid (143-147), of memory field `memind(1)`. No interpolation. |
| Particle output `TR`, `tr` | `output_mod.f90:270-277,1353-1357` | Bilinear, then in time |
| Plume trajectories | `plume_mod.f90:191-200` | Bilinear, then in time |
| Gridded dump | `netcdf_output_mod.f90:2357` | Field `memind(1)` |

Only the first reader acts on transport. The finding of
[#643](above-pbl-references-643.md#results) is confirmed in the source and by its 40 stored `advance` rows.

`memind(1)` is the analysis at or before the simulation time in the direction of integration
(`getfields_mod.f90:155-187`). In a backward run this is the later analysis in calendar time. At an analysis time it is that analysis. The height changes in one step there.

### Other branches of the original

- **GFS**: the search starts at the first level above ground. Outside the supported envelope.
- **Nests** (`calcpar_nest`, 1322-1373): the search starts at level 1, whose height the routine never sets. Outside the
  supported envelope. A nest port must not copy this without its own decision.

## Results

| Columns | Rows | Result |
| --- | ---: | --- |
| ETEX, 1994-10-23 21 UTC, 43 to 53 N | 25 | 8018 to 10101 m |
| Europe, 2018-12-20 00 UTC, 30 to 72 N | 92 | 4084 to 21303 m |
| Minimum height, 41 S to 41 N in steps of 1 degree | 83 | Level at the minimum height in every row |
| Layers, equalities, terrain, memory | 28 | 6 rows without a tropopause keep the old value |

- The documented rule selects the level of the original in all 222 rows with a tropopause. The heights have equal bits.
- The 4963 level heights of the synthetic columns also have equal bits in the original and in the replay.
- Each of the nine registered wrong rules fails in at least one row. The WMO rule fails in 132 rows.
- The limits are strict or not strict as in the table. The rows `edge-*` meet a span of exactly 2000 m, a level at exactly
  2500 m and a quotient that is exactly the binary32 number 0.002.

The first original run is void: its lapse edge was two binary32 steps away from the limit, because the search used
another logarithm. The search now uses the pinned `logf`. One temperature word changed. No rule and no other column changed.
The registration was not touched.

Diagnosis, not evidence: a numpy replay over three complete Europe analyses (142,467 columns) and the complete ETEX analysis
(2,665 columns) found a tropopause in every column.

## Input availability

The rule needs surface pressure, 2 m temperature, 2 m dew point, the complete columns of temperature and humidity, the
hybrid coefficients and the latitude. The canonical geometry needs the same fields. So each analysis with a
canonical geometry has every input.

| Data | Inputs | Usable |
| --- | --- | --- |
| Prepared `flex_extract` analyses: committed ETEX file, 11 of stage B, 171 of Europe | all, 137 levels up to about 75 km | yes |
| Native ERA5 ETEX decoder (#237) | no 2 m temperature and dew point | no; it has no canonical geometry either |
| Corpus weather (`flexpart-synthetic-grib-v2`) | all; the original derived 10892, 10996 and 12780 m (#151) | yes |
| ICON-EU | provider heights instead of hybrid pressure levels | not in the envelope; a separate decision with #32 |
| IFS Open Data | pressure levels only | no (#238) |

No new weather data are needed.

## Contract for the producer

The registered `candidate_rules` are binding. The decisions behind them:

- **Boundary.** One GPU pass for each analysis, in the submission that prepares the winds. It runs only if the run needs the
  field. It reads buffers that this submission already has and uploads no weather field:
  the level heights in the native wind lanes (`PreparedSharedHeightUv::native`, `[height, U, V, surface pressure]`)
  and the temperature columns of `SharedHeightDensitySource`.
- **Heights have one owner**: [`model_levels.rs`](../../src/meteorology/vertical/model_levels.rs) with the pinned `logf`.
  The pass does not integrate heights again. The result has the bits of a canonical level height.
- **Identity.** `FieldId::TropopauseHeight`, metres above ground, instantaneous, time of the source analysis. The field
  carries the identity of the snapshot and of the geometry.
- **Missing.** One status for each column. A consumer must check it. A run that reads a missing column fails.
- **Sampling** belongs to the consumer (#643): column `int(x), int(y)` of the first analysis of the bracket.
- **Resources.** One height and one status for each column. A deterministic run has neither the pass nor the buffers.

### Shared part with the Richardson height (#667)

`richardson` (`getfields_mod.f90:1575-1603`) integrates the same layers with the same formula, but starts at 2 m instead of 0 m.
Its difference `z - zref` is the canonical height except for rounding. The canonical heights, winds, temperature and humidity
are in the two buffers above, so #667 needs no second height integration on the GPU. If it needs the exact rounding of the
original, this is a decision of #667.

## Supported envelope

ECMWF hybrid levels on a regular latitude-longitude mother grid with a canonical geometry. Not supported: nests, GFS,
ICON-EU, a prescribed or constant tropopause.

## Handoff and open work

- **#651, phase B**: the producer, its device evidence on software WGSL and on a physical adapter, and the connection to the
  weather stream.
- **#643**: reads the field and its status with the sampling rule above.
- **Reference discrepancy**: the old or undefined value has no reevaluation issue yet. The rule itself (one deciding level) is
  the method of the original and stays.

## Repeat

Offline, no Docker: `python scripts/meteorology/test_tropopause.py`. The oracle gate runs the original again
([`gate_oracle.py`](../../scripts/gate_oracle.py), group `tropopause`). New record, with the
[verified build](../reference-environment.md#build-and-execution):

```bash
python scripts/oracle_routine_probe.py view --build-status target/oracle-11.2/build-status.json --output target/tropopause/view
python scripts/oracle_routine_probe.py run --view target/tropopause/view --output target/tropopause/run-1 -- bash /workspace/flexpart-gpu/scripts/meteorology/tropopause_oracle.sh
python scripts/oracle_routine_probe.py run --view target/tropopause/view --output target/tropopause/run-2 -- bash /workspace/flexpart-gpu/scripts/meteorology/tropopause_oracle.sh
python scripts/meteorology/tropopause.py record --view target/tropopause/view target/tropopause/run-1 target/tropopause/run-2
python scripts/meteorology/tropopause.py report
```

The ERA5 columns contain modified Copernicus Climate Change Service information 2026, DOI
[10.24381/cds.143582cf](https://doi.org/10.24381/cds.143582cf), licence CC BY.
