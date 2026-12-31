# Tropopause height of the original (#651)

[#651](https://github.com/Grodahn/flexpart-gpu/issues/651): where FLEXPART 11.2 takes the tropopause height from, which
inputs it needs, which contract a producer has to meet, and the [GPU producer](#producer). The
[weather stream](#in-the-weather-stream) prepares the field if a run asks for it. No run does yet, and no kernel reads it. This
document gives no parity verdict.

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

`advance` reads the value once, at the position and time at which the synchronization interval starts (198). A particle that leaves
the boundary layer inside the interval uses this value too (233-234, 386).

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
- **Missing.** One status for each column. A consumer must check it. A run that reads a missing column fails. A missing column
  that nobody reads does not end the run.
- **Sampling** belongs to the consumer (#643): column `int(x), int(y)` of one analysis, without interpolation. A `WeatherBracket` is in
  calendar order, so this analysis is `analyses()[0]` in a forward run and `analyses()[1]` in a backward run
  ([rule](#time-space-and-consumers)).
- **Resources.** One height and one status for each column. A deterministic run has neither the pass nor the buffers.

### Shared part with the Richardson height (#667)

`richardson` (`getfields_mod.f90:1575-1603`) integrates the same layers with the same formula, but starts at 2 m instead of 0 m.
Its difference `z - zref` is the canonical height except for rounding. The canonical heights, winds, temperature and humidity
are in the two buffers above, so #667 needs no second height integration on the GPU. If it needs the exact rounding of the
original, this is a decision of #667.

## Producer

[`tropopause_height.wgsl`](../../src/shaders/tropopause_height.wgsl) owns the algorithm and its differences from the original.
[`tropopause.rs`](../../src/gpu/tropopause.rs) binds the native wind lanes and the temperature columns and keeps one height
and one status (8 bytes) for each column. It uploads no weather field.

The kernel does not use the WGSL quotient, which may be wrong by 2.5 ULP. It decides with integers whether the exact quotient
rounds to a number below binary32 0.002. Heights and temperature differences are exact in the qualified range. So the
[device rule](../../fixtures/meteorology/tropopause-651-v1/device-registration.json), registered before the first device value,
has no tolerance.

A column without a tropopause has the status 4 and no number. The original keeps an old value there, which can be a finite
height. This difference is deliberate; [#737](https://github.com/Grodahn/flexpart-gpu/issues/737) owns its reevaluation.

| Check | Rows | GeForce MX150 (Vulkan, driver 582.42) | WARP (DX12) |
| --- | ---: | --- | --- |
| Kernel, synthetic originals | 105 with and 6 without a tropopause | all equal | all equal |
| Preparation from a snapshot, real ERA5 columns | 117 | all equal | all equal |
| Lapse decision against IEEE binary32 on the host (arithmetic control, no original) | 65,535, of which 24,054 equal the limit | all equal | all equal |

"Equal" means the bits of the original height, or status 4 where the original assigns nothing. Other tests cover heights that do not
rise, a foreign device, released uploads and a preparation that was not submitted. Repeat:
`cargo test --lib gpu::tropopause::tests` and `cargo test --test tropopause_651`, both with `-- --nocapture --test-threads=1`.

**Nonfinite values.** The kernel tests the exponent bits of every value that it reads: height of the ground, heights and temperatures of
all model levels, southern latitude and latitude step. A comparison is not enough, because a compiler may assume that no float is
NaN or infinite ([review finding A2-5](m3-integration-review.md)). The differences of checked heights and temperatures are finite. A test
puts both infinities and eight NaN words, quiet and signalling, into each of these places: 70 columns and 20 latitude values. All
get status 3 and no number, and such a status ends the preparation. The largest finite number is accepted. The host already refuses such
values before the upload, so a run cannot reach this status today.

Controls on the MX150 and on WARP: with each negated comparison written as the opposite comparison, as a compiler without NaN may do, the
new test still refuses all columns, and the former one gives the height 3000 m to a column with a NaN at the ground. Without any test, and
with a test for infinity only, the test fails too. The former kernel as written refused all 70 columns on both adapters and did not check
the latitude, so no earlier result was wrong.

An invocation has at most 67 loop iterations for each level, with the assumption that a driver runs the 64 columns of a workgroup
together: the checks, the candidates, the last pass of the inner search for each candidate, and one inner search for each column.
That is 9,246 for the 138 levels of ERA5. Mesa's software drivers end all loops after 65,535 without an error
([finding](zero-surface-stress-649.md#device-result-113)), so the preparation refuses more than 32,768 iterations, which is
more than 488 model levels. A test runs the longest admitted search.

### In the weather stream

`WeatherStream::with_tropopause` asks for the field before the first analysis. The [stream](../../src/simulation/weather.rs) then

- derives it once for each prepared analysis, in the submission of the winds, on their native columns. Density, PBL grids and
  tropopause share one upload of temperature and humidity;
- reads the status of every column before it releases this upload. An analysis with status 0, 1 or 3 in a column ends the run;
- keeps 8 bytes per column and analysis, also in the [cache](../weather-cache.md). `MeteorologyResidency::with_tropopause` adds
  them to the [plan](../cohort-planning.md).

**Status 4 does not end the run.** The original continues, and perhaps no particle ever reads this column. The status stays with the
column, and the height there is not a number.

Without the request there is no pipeline, buffer or dispatch, and the plan has no new entry.

| Check ([tests](../../tests/support/tropopause_stream.rs)) | Result on the GeForce MX150 (Vulkan, driver 582.42) and on WARP (DX12) |
| --- | --- |
| Real ERA5 columns through the stream, both analyses of a bracket: 246 cells | all heights have the bits of the original |
| One and two columns without a tropopause, in the later two of three analyses | status 4 only there, all others keep their bits, the run ends regularly |
| Density, PBL grids and tropopause in one stream | equal bits to three streams with one request each |
| Cache: second pass, held field, eviction | three hits, the held entry stays, equal bits after a new preparation |
| No request | same winds, one pipeline and two buffers per analysis less |

The hardware run used revision `5b1815ae`; it also repeated the kernel tests and the 117 columns above. On both adapters a program without
the request gave the same resources, bytes, particles, density, winds and PBL grids as the revision before this work (`90976cde`).

Limits of this evidence:

- The winds of these cases are zero, and the columns without a tropopause are synthetic.
- There is no consumer. No particle is moved with the field, and no run is compared with 11.2.
- Nothing refuses the read of a missing column yet. [#643 must check the status](#handoff-and-open-work).

## Supported envelope

ECMWF hybrid levels on a regular latitude-longitude mother grid with a canonical geometry. Not supported: nests, GFS,
ICON-EU, a prescribed or constant tropopause.

## Acceptance items of the issue

| Item | Evidence | State |
| --- | --- | --- |
| Source crosswalk | [Rule](#rule-of-the-original), [readers](#time-space-and-consumers), [other branches](#other-branches-of-the-original) with routine and lines | met |
| Input availability | [Matrix](#input-availability) | met |
| Preregistered cases, reproducible original values | Registration before the first run, two byte-equal runs, oracle gate group `tropopause` | met |
| Supported envelope | [Envelope](#supported-envelope) | met |
| Producer decision, units, height reference, provenance | [Contract](#contract-for-the-producer); `PreparedTropopause::metadata` names unit, reference, algorithm, snapshot, geometry and time | met |
| Order in time and space | Derived for each column and analysis; the reader does not interpolate. 11.2 source and 40 rows of #643 | met as a contract |
| Canonical sampling | [Contract](#contract-for-the-producer) only. There is no reader, so there is no device evidence | not proven here; moved to #643 |
| Missing and invalid input | Absent or nonfinite field: the stream ends before the device. Status 0, 1 or 3: the preparation ends. Status 4: [kept for the reader](#in-the-weather-stream) | met; the refusal of a read belongs to #643, the reevaluation to #737 |
| Comparison with real and synthetic originals on the device | [Producer](#producer) and [stream](#in-the-weather-stream) | met |
| Negative tests | Nonfinite and inconsistent columns, foreign device, released upload, no submission, late request, too many levels | met |
| Deterministic mode unchanged | No request: equal winds, no pipeline, buffer or plan entry (`test_stream_prepares_the_tropopause_only_on_request`, `test_cohort_plan_counts_the_tropopause_only_on_request`) | met |
| Handoff to #643 and #113 | [Below](#handoff-and-open-work) | met |

This is a usable field of the weather stream, not a transport result. No particle moves with it.

## Handoff and open work

- **#643** is the only consumer and owns the check of the status. `PreparedWeather::tropopause` gives it the field of each
  analysis. Its kernel must
  1. read the column `int(x), int(y)` of the analysis at or before the start of the interval in the direction of integration, once at that
     start. The original limits the indices to the grid; the samplers here refuse a position outside the grid;
  2. read the status of this column together with the height for a particle that is above the mixing height at the start or leaves the
     layer inside the interval (`advance_mod.f90:198,233-234,386,634`). In both cases it is the column of the start position;
  3. set the error word of the step if the status is not 2, so that the run ends at the ordinary check of the driver. The height is
     then not a number, and no default may replace it. The check must come before the use: with NaN both comparisons of
     `turbulence_mod.f90:203,210` are false, and the particle would silently get the stratosphere branch.

  Open question for #643: the original rounds the position to binary32 before `int()` (`advance_mod.f90:190-192`). A position just below a
  cell edge can round up to it and read the next column. Without interpolation this changes the value. #643 must decide this knowingly.

  Until then nothing enforces this, because nothing reads the field. #643 also adds the two members that it needs: buffers of the
  field for its bind group, and the pair in `CanonicalMeteorologyBracket` with its identity, as for the density. They do not exist
  without a user.
- **#113**: the missing-physics list of `standard-run` keeps `tropopause_height_as_input_of_the_transport` until #643 reads the field.
- **[#737](https://github.com/Grodahn/flexpart-gpu/issues/737)**: the old or undefined value of the original. The rule itself
  (one deciding level) is the method of the original and stays.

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
