# M2 operational meteorology analysis (#32)

Analysis for the planned milestone "M2 – Scalable Deterministic Transport": which weather
data the repository can process today, which provider suits which scenario, what is needed
for deterministic transport only, and how long periods over a large area stay bounded in
memory. It decides nothing. It links existing evidence instead of repeating it, and it
marks every number as measured, observed or calculated.

The milestone goals (Europe-wide, 5–8 km, 10M to 100M particles, 14–21 days, several runs
a day, 15 min output) are planning input here, not accepted acceptance criteria.

## Executive summary

1. **One input path works today, and it is narrow.** Real transport runs on prepared
   flex_extract analyses that a Python script assembles outside the Rust code
   ([stage B](../benchmarks/m1-scale-466-v1.md)). The only Rust decoder of real provider
   bytes is bound to six ETEX times on a 65 x 41 grid
   ([contract](../era5-etex-native-decoder.md)). No Rust path leads from prepared files of
   an arbitrary regional grid to the canonical snapshot. #540 has closed this gap at decoder level; no
   runtime uses that decoder yet.
2. **No provider is admitted**, and none of the three audited candidates delivers what the
   milestone wants. ERA5 is the only qualified source of native hybrid geometry, and it is
   reanalysis, not forecast. ECMWF IFS Open Data has no model levels at all. ICON-EU is
   blocked by four open decisions and by a withdrawn product.
3. **A 14–21 day forecast horizon is reachable in free open data**, which the earlier audit
   did not show: the deterministic IFS control forecast runs to +360 h, observed in the
   open-data index. But it is pressure-level data, so it is unusable for this repository's
   vertical geometry. A 14–21 day horizon on hybrid levels needs licensed ECMWF real-time
   data, and the open path cannot replace it.
4. **The transport does not accumulate meteorology in host RAM.** It holds exactly two
   analyses, like the original (`numwfmem=2`). Long periods are therefore not a memory
   problem but a throughput and storage problem.
5. **The resident cost per bracket was dominated by data that nothing reads.** Host snapshot
   copies, zero-filled level planes and native preparation lanes were about 86 % of what an
   adopted bracket kept at stage B, calculated. At a Europe 0.1° grid this is the
   difference between about 1.0 GB and about 9.8 GB per bracket. #541 removed the copies and
   the planes, #542 the lanes.
6. **#167 (cache) is useful but not the first lever, and #163 (cohorts) does not change the
   meteorology cost.** Every cohort runs the full horizon and therefore reads every analysis
   again; the saving lies in the bracket, not in the scheduler.

## A. What the implementation can really process

Eight stages per path. `yes` means proven by a check in the repository, `no` means absent,
not merely untested.

| Path | Research | Qualified source | Rust decoder | Canonical snapshot | Validated vertical geometry | Resident GPU sampling | Production run | Input equivalence |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| ERA5 native, ETEX six times (#237/#253) | yes | yes | yes | yes | yes | yes | yes, [M1](m1-acceptance-263.md) | yes, for those cases |
| Prepared flex_extract analyses, larger grids (#466) | yes | yes | yes, [#540](../prepared-flex-extract-decoder.md#status), bit-identical to the bundle; runs still use the Python bundle | yes, from the bundle | yes | yes | yes, stage B | bit-identical input check |
| ERA5 native omega as production W (#257) | yes | yes | yes, diagnostic only | n/a | **no**, `RequiresPreprocessing` | no | no | no |
| ECMWF IFS Open Data (#238) | yes | yes, bytes and hashes | no | no | **no**, no hybrid coefficients | no | no | no |
| ICON-EU regular lat/lon (#230) | yes | yes, bytes and hashes | no | no | **no**, #231/#242 open | no | no | no |
| ICON-EU native grid via CDO (#302) | yes | handoff manifest only | no | no | no | no | no | no |
| MVP GRIB2 reader (`src/io/grib2.rs`) | n/a | no | yes, five fields | **no**, writes level ids into `heights_m` | no | no | no, no caller | no |
| MVP NetCDF reader (`src/io/netcdf.rs`) | n/a | no | yes, five fields | no, same placeholder | no | no | no, no caller, not built in CI | no |

A decoder, or a GRIB record read without error, is not a qualified provider. Only the first
two rows reach the production path, and the second one only because `prepare_m1_scale.py`
produces its input outside Rust.

## B. Field inventories

### B1. Deterministic M2 transport

Derived from `Requirements::advection()` and the shared-height preparation, not from the
full P0 matrix. `advection` needs `wind_u`, `wind_v` and `vertical_velocity`; the
preparation additionally requires the surface anchor of the original
(`verttransform_init`, `windfields_mod.f90`).

| Requirement | Canonical field or artifact | Consumer | Owner |
| --- | --- | --- | --- |
| Horizontal wind | `wind_u`, `wind_v`, m/s, instantaneous, level center | shared-height preparation, Petterssen stages | #184, #190 |
| Vertical motion | normalized interface motion, m/s, positive upward | W preparation and correction | #30, #188 |
| Horizontal geometry | regular regional latitude/longitude grid, non-polar, non-periodic | upload validation | #29, #184 |
| Vertical geometry | hybrid A/B interfaces, 137 levels, 138 interfaces | #30 derivation | #30 |
| Surface reference | `surface_pressure`, plus `temperature2m`, `dewpoint2m`, `wind_u10m`, `wind_v10m` for the shared height column | preparation anchor and lowest lane | #184 |
| Terrain | `orography` | AGL/ASL heights | #30 |
| Time interpolation | two bracketing analyses, instantaneous, same geometry | bracket and step time resolution | #475, #89 |
| Thermodynamics for the heights | `temperature`, `specific_humidity` on model levels | #30 height integration | #30 |
| Model boundaries | top interface, upper transport action | transport | #198, #214 |
| Units and provenance | source hashes, parameters, schema and decoder version | admission | #32 |

Not needed for deterministic transport: precipitation, cloud water, surface fluxes, land
use, snow, friction velocity, mixing height, Obukhov length, tropopause, air density and
its gradient. They are in the canonical [contract](../meteorology-contract.md) for later
consumers and must not enter the M2 scope.

### B2. Later full physics

| Group | Fields | Consumer | Owner |
| --- | --- | --- | --- |
| PBL and turbulence | `sensible_heat_flux`, `surface_stress_eastward/northward`, `friction_velocity`, `convective_velocity_scale`, `mixing_height`, `inverse_obukhov_length`, `tropopause_height`, `air_density`, `density_gradient`, `temperature`, `specific_humidity` | #113 | #8, #62–#64 |
| Convection | `temperature`, `specific_humidity`, `pressure`, `surface_pressure` on all levels | #115 | #23–#25 |
| Wet deposition | `large_scale_precipitation`, `convective_precipitation`, `total_cloud_cover`, `cloud_total_water`, `air_density` | #114 | #33, #34 |
| Dry deposition and settling | `land_use_fractions`, `land_sea_mask`, `snow_depth`, `surface_solar_radiation`, `temperature2m`, `dewpoint2m`, `surface_pressure`, `friction_velocity`, `inverse_obukhov_length` | #114 | #36, #37 |
| Accumulated-field semantics | interval and reset meaning of every accumulated field | #75, #90 | #202, #232, #235 |

Several of these are FLEXPART-derived diagnostics, not provider fields. Each additional
accumulated field also needs its own interval decision, which is why the precipitation
route of ICON-EU is blocked by #235 and not by a decoder.

## C. Provider strategy

Checked against the current open-data product indexes on 2026-12-25 and against the
existing byte audits. ERA5 and ICON-EU documentation facts come from those audits and from
current provider documentation; `opendata.dwd.de` is outside this session's network, so no
new DWD listing was taken.

| Property | ERA5 Complete | ECMWF IFS Open Data | ICON-EU |
| --- | --- | --- | --- |
| Kind | reanalysis, 1940 to about 5 days before now | forecast, 4 cycles a day | forecast, 8 cycles a day |
| Native resolution | about 31 km | about 9 km, exported to 0.1° and 0.25° | about 6.5 km, native triangular |
| Area | global, regional extraction | global | Europe nest |
| Horizon | none, it is history | +360 h at 00/12, +144 h at 06/18, observed | +120 h at main cycles, +51 h otherwise |
| Steps | hourly analyses | 3-hourly to +144 h, 6-hourly to +360 h, observed | hourly to +78 h, then 3-hourly |
| Levels | 137 hybrid, A/B available | **14 pressure levels only**, observed: 1000 to 10 hPa; no `ml` file in the product index | 74 full, 75 half, height-based HHL |
| Vertical motion | parameter 77 eta-dot, prepared by `calc_etadot`; parameter 135 is Pa/s and not admitted (#257) | `w` in Pa/s on pressure centers | geometric W with non-zero surface value, `UNSUPPORTED` (#234) |
| Interface pressure | from hybrid A/B and lnsp | not derivable | `UNSUPPORTED`, needs a provider `pres_ifc` export (#242) |
| Accumulation semantics | flex_extract `deacc_fluxes` is pinned | run accumulations from initialization, decreases observed (#238) | run accumulations with CCSDS decreases, `REQUIRES_NEW_ORACLE` (#235) |
| Availability | about 5 days behind real time (ERA5T) | 0.1° about 2 h after 0.25° | about 24 h retention at DWD |
| Reproducibility of history | yes, archived | mirror keeps 0.25° back to at least 2024-06 and 0.1° from 2026-10-21, observed | no, must be archived locally |
| Licence | CC-BY-4.0 on the CDS entry | CC-BY-4.0 | open data, no FLEXPART land-use classes |
| Verdict for #32 | the only qualified source of hybrid geometry; **not a forecast** | `NO_GO` for every 3-D consumer (#238); surface diagnostics only | `NO_GO` as first provider (#230), four open decisions |

Native against exported resolution: the 0.1° product is a 3600 x 1801 export of an about
9 km forecast, and the ICON-EU lat/lon product was an export of an about 6.5 km triangular
grid, which DWD has since withdrawn (#302). A grid spacing of 0.1° gives about 7 km zonally
at 50°N, which does not establish a 5–8 km model.

### The 14 and 21 day horizon

The deterministic control forecast reaches +360 h (15 days) in free open data: 85 steps at
00 UTC, observed in the index of 2026-12-23. The ensemble reaches +360 h as well. So the
horizon exists, but only on 14 isobaric levels, which this repository's geometry cannot
consume and which the original reader does not accept for a hybrid route either. 21 days
exceeds every deterministic product; ECMWF's sub-seasonal system runs to 46 days at about
36 km, and it is a separate system with its own analyses.

Three graded scenarios follow, each with its scientific limit:

| Scenario | Data | Limit |
| --- | --- | --- |
| S1, retrospective | ERA5 hybrid analyses, any period | no forecast; about 5 days latency; about 31 km |
| S2, operational short range | licensed ECMWF model-level forecast, or an ICON-EU route after #231–#235 | needs a service agreement or four open decisions; ICON-EU cannot exceed +120 h |
| S3, operational 14 days | licensed ECMWF model-level control forecast to +360 h | needs a service agreement; skill at day 14 is a separate scientific question, not a data question |

No scenario mixes models or cycles. A 14–21 day operational product on hybrid levels is a
licensing decision for the maintainer, not an implementation task.

## D. Data volume and memory

Calculated by [`met_volume_model.py`](../../scripts/scale/met_volume_model.py), whose
checks compare it with the retained receipts of stage B: the source and decoded bytes equal
every prepared analysis, the snapshot bytes equal the #473 receipt, and the adoption figure
stays within 1 % of the measured retained heap. The source column scales stage B's packed
size by columns, so it holds for its fields, levels and packing only.

| One analysis | Columns | source | decoded | snapshot | geometry | prepared |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| #466 stage B, 0.25 deg | 9,801 | 14.5 MB | 27.1 MB | 21.7 MB | 37.8 MB | 16.3 MB |
| #466 stage C, 0.25 deg | 28,341 | 41.9 MB | 78.4 MB | 62.8 MB | 109.3 MB | 47.2 MB |
| Europe box, 0.25 deg | 47,489 | 70.2 MB | 131.4 MB | 105.2 MB | 183.1 MB | 79.0 MB |
| Europe box, 0.1 deg | 295,121 | 436.2 MB | 816.9 MB | 654.0 MB | 1.14 GB | 491.1 MB |


The three provider downloads for one 48 h window, by contrast, are observed and much
larger, because providers serve full domains and all parameters: about 2.85 GB for the
transport subset of IFS 0.1° (17 steps, observed), about 24.5 GB for ICON-EU steps 0–48
(#230), and 7.42 GB calculated for packed ERA5 analyses over the 0.1° Europe box.

| One bracket | host_members | gpu_retained | gpu_loading | gpu before #542 | host before #541 | gpu before #541 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| #466 stage B, 0.25 deg | 119.0 MB | 32.6 MB | 65.1 MB | 97.5 MB | 314.0 MB | 130.0 MB |
| #466 stage C, 0.25 deg | 344.2 MB | 94.3 MB | 188.2 MB | 282.0 MB | 908.0 MB | 375.9 MB |
| Europe box, 0.25 deg | 576.7 MB | 158.0 MB | 315.3 MB | 472.6 MB | 1.52 GB | 629.9 MB |
| Europe box, 0.1 deg | 3.58 GB | 982.2 MB | 1.96 GB | 2.94 GB | 9.46 GB | 3.91 GB |


`host_members` are the two analyses the loader keeps. `gpu_retained` are the prepared winds,
which is also what the transport sampler reads. `gpu_loading` adds the native lanes of the one
analysis that is being prepared. The last columns are earlier states:

- Before #542 the native lanes stayed as long as the prepared winds, 64.9 MB of 97.5 MB at stage B
  ([report](../benchmarks/native-uploads-542-v1.md)).
- Before #541 `adopt_shared_height` also allocated three fields times two analyses, each with a
  snapshot copy, a field copy and zero-filled level planes. At stage B this was 195.0 MB of
  314.0 MB on the host and 32.5 MB of 130.0 MB on the GPU
  ([report](../benchmarks/bracket-resources-541-v1.md)).

| Period | Analyses | source | snapshot | prepared |
| --- | ---: | ---: | ---: | ---: |
| #466 stage B, 0.25 deg, 48 h | 17 | 246.3 MB | 369.2 MB | 277.3 MB |
| #466 stage B, 0.25 deg, 336 h | 113 | 1.64 GB | 2.45 GB | 1.84 GB |
| #466 stage B, 0.25 deg, 504 h | 169 | 2.45 GB | 3.67 GB | 2.76 GB |
| #466 stage C, 0.25 deg, 48 h | 17 | 712.1 MB | 1.07 GB | 801.7 MB |
| #466 stage C, 0.25 deg, 336 h | 113 | 4.73 GB | 7.10 GB | 5.33 GB |
| #466 stage C, 0.25 deg, 504 h | 169 | 7.08 GB | 10.61 GB | 7.97 GB |
| Europe box, 0.25 deg, 48 h | 17 | 1.19 GB | 1.79 GB | 1.34 GB |
| Europe box, 0.25 deg, 336 h | 113 | 7.93 GB | 11.89 GB | 8.93 GB |
| Europe box, 0.25 deg, 504 h | 169 | 11.86 GB | 17.78 GB | 13.35 GB |
| Europe box, 0.1 deg, 48 h | 17 | 7.42 GB | 11.12 GB | 8.35 GB |
| Europe box, 0.1 deg, 336 h | 113 | 49.29 GB | 73.90 GB | 55.49 GB |
| Europe box, 0.1 deg, 504 h | 169 | 73.72 GB | 110.52 GB | 82.99 GB |

The period table is storage and read volume, not resident memory. It answers the direct
question of the assignment: the implementation does **not** materialize a period. At stage
B, 17 analyses are 369.2 MB of snapshots, but at most two are alive.

Temporary resources per analysis are the serialization buffer of the identity (67.1 MB
capacity for a 59.6 MB document, measured in the #473 receipt, now avoided for a prepared
analysis by #486) and one staging copy per upload. Persistent cache: none exists; #167 owns
it.

Additional fields change the picture linearly, not structurally. The ICON-EU audit's
figures are the reference point for a full-physics bracket: about 3.8 GB per time slice and
about 7.5 GB for two brackets on its full domain (#230). Interpolation and further
operators do not need more simultaneously resident analyses: the original bounds the bracket
at two (`par_mod.f90:193`, `numwfmem=2`) and rejects a gap wider than `idiffmax`
(2 x 10800 s). Accumulated fields are the one exception in principle, because #90 needs an
interval pair; that stays with #75/#90 and is outside the M2 scope.

### Streaming, as the code does it today

`m1-scale-run` reads one bundle, verifies its hash, builds the snapshot, derives the
geometry, uploads and prepares U/V/W, requires status 2 on the device, and then replaces
the older member. The host therefore holds at most two `Member` values. This mirrors
`getfields_mod.f90:174-188`, which swaps `memind(1)` and `memind(2)` and reads the new field
into `memind(2)`.

The measured host cost of nine analyses over a 24 h stage B run, after #486, is 4.32 s of
reading with one hash, 1.98 s of geometry, 1.54 s of uploads and 1.70 s of bracket
adoption, with a model wall time of 10.15 s. Meteorology is therefore about 95 % of a stage
B run and independent of the particle count, measured at 1M in the
[integrated benchmark](../benchmarks/integrated-transport-v1.md).

## E. #163 and #167

Every cohort of #163 runs the full horizon, so each cohort reads every analysis again.
Five options, with the cost of one stage B analysis as the unit:

| Option | Cost per cohort | What it removes | Risk |
| --- | --- | --- | --- |
| Decode GRIB again per cohort | full decode, not measured in Rust (the #540 decoder has no benchmark) | nothing | highest |
| Read a prepared bundle again | 4.32 s / 9 analyses = 0.48 s, measured | nothing | none, this is the status quo |
| Reusable canonical snapshots (#167) | the read remains, the decode disappears | provider decode | identity must be complete, or it is wrong data |
| Persistent prepared geometry | would also save about 0.22 s/analysis of geometry, calculated from the #486 receipt | #30 derivation | the artifact must bind the geometry identity |
| Sequential streaming of prepared analyses | status quo | nothing | none |

Two cases must stay apart. *Repeated simulations on the same weather* with different
releases are the case #167 is written for: the whole preprocessing is redundant. *Several
cohorts of one simulation* are different: the preprocessing is already done when cohort 2
starts, and the reuse window is a single run.

Quantified from existing measurements: at stage B a cohort pays about 10.1 s of meteorology
and 9.0 s of transport at 1M particles, measured. At 10M on one bracket the memory model
demands 6–9 GiB, extrapolated in the #466 report and explicitly labelled there as
calculated. Ten cohorts of 1M would therefore pay the meteorology about ten times, which
makes bracket cost the dominant term, not the scheduler.

**Can #167 be pulled forward for the deterministic path?** Partly, and not first. Its stated
dependency is #32, because a cache identity without a provider identity cannot fail closed.
The deterministic subset needs the snapshot and the geometry only, not the accumulated-field
semantics, so a bounded variant is possible once #540 gives a decoder whose output a cache
can be keyed on. The ordering below puts #541 and #542 first, because they are measured,
local and independent of any provider decision. This is not a re-scoping of #167; its
full-physics requirements stand.

No cohort scheduler is designed here.

## F. Legacy readers (#519)

**Done.** #519 removed the first three surfaces below and `compute_hybrid_level_pressure_pa`, which had
no other caller. Supported input is the native ERA5/ETEX fixture and the prepared flex_extract analysis.
This does not exclude GRIB2 or NetCDF later: a new reader must produce a validated canonical snapshot and
needs its own provider decision in #32. One finding differs from the table: the vertical domain and
`src/gpu` never used the `VerticalTransformError` of `src/io/vertical_transform.rs`. They use their own type
of the same name in `src/meteorology/vertical/error.rs`, which is unchanged. The unused one is gone.
The rest of this section is the analysis as written before the removal.

| Surface | Disposition | Reason |
| --- | --- | --- |
| `src/io/grib2.rs` | **REPLACE** by #540 | it is the only existing GRIB2 field-and-record reading code, but it writes level ids into `heights_m` and guesses pressure from level values. The record reading is reusable as a model; the snapshot construction is not. |
| `src/io/netcdf.rs` | **REMOVE**, after #540 | no caller, not built in CI, same placeholder geometry, and no audited provider in this analysis delivers NetCDF. If a NetCDF provider is ever admitted, it needs its own issue with its own unit and calendar evidence. |
| `transform_hybrid_sigma_to_height` in `src/io/vertical_transform.rs` | **REMOVE** with the GRIB reader | it is its only caller, and it collapses the column heights to one horizontally averaged profile (`horizontal_mean_height_profile_m`), which `src/meteorology/vertical/runtime.rs` explicitly forbids. |
| `VerticalTransformError` in the same file | **RETAIN and MOVE** | it is used by the whole vertical domain and by `src/gpu`. #519 already names this. |
| `compute_hybrid_level_pressure_pa` | **RETAIN** until #540 lands | the canonical equivalent lives in `src/meteorology/vertical/pressure.rs`; check for duplication, not for deletion. |

Nothing is deleted in this analysis.

### Handoff to Agent G for #519 and #520

- #519 is unblocked for a decision but not for deletion. The provider answer it waited for
  is: no new provider is admitted, and the supported input class is the prepared
  flex_extract analysis of #540. Scientific responsibility exists in none of the three
  surfaces above; their geometry is explicitly non-canonical. Format knowledge exists only
  in the record reading of `grib2.rs`, which is why #540 should land before the removal.
- Sequence: #540 first, then the removals of `netcdf.rs`, the MVP transform and
  `grib2.rs`, with `VerticalTransformError` moved rather than dropped.
- #520 is untouched by this analysis. Its `etex-run` row stays blocked: that binary still
  reads the legacy `MetTimeBracket` and carries an unused prefetch path, and #540 does not
  give it a canonical bracket.

## G. Issue order for M2

Reuse before creation. Existing owners: #32 (provider contract), #167 (cache), #163
(cohorts), #116 (48 h Europe benchmark), #519/#520 (legacy), #231–#235, #242, #302
(ICON-EU), #243 (HHL geometry). Three issues were missing and now exist:

| Order | Issue | Why here |
| --- | --- | --- |
| 1, done | #541, adopt a bracket without snapshot copies and zero planes | measured, local, no provider decision, largest single share of resident bracket cost |
| 2, done | #542, release the native preparation lanes | calculated, local, same boundary |
| 3, done | #540, decode prepared analyses in Rust | unblocks #519 and every larger real run; input for a later cache key |
| 4 | #167, bounded for snapshot and geometry | only sensible once #540 produces the artifact it would key on |
| 5 | #116 and #163 | both need the memory model of 1 and 2 to plan a Europe bracket |

Suggestions M2-MET-A (provider contract) and F (qualified Europe or long-period run) stay
with #32 and #116; nothing in this analysis justifies a new issue for them. M2-MET-E
(integration with cohort execution) stays with #163.

## Maintainer decisions required

1. **Licensing.** A 14–21 day operational product on hybrid levels needs licensed ECMWF
   real-time model-level data. Free open data cannot deliver it. Decide whether that path is
   pursued, because S2 and S3 above depend on it.
2. **ICON-EU.** Four open decisions (#234 W, #242 interface pressure, #235 precipitation
   time, #302 withdrawn product), of which #242 needs a provider export that does not exist.
   Decide whether the route stays open or is suspended.
3. **Target resolution.** 5–8 km is not reachable with ERA5 (about 31 km) and not
   established by a 0.1° export. Decide whether the target means native model resolution or
   export grid spacing.
4. **Reproducibility of forecast input.** With about 24 h (DWD) to a few days (ECMWF
   dissemination) of retention, any operational product must archive its bytes. Decide who
   owns that archive under the
   [storage contract](../meteorological-data-storage.md).

## Risks

| Risk | Kind | Consequence |
| --- | --- | --- |
| A Europe 0.1° bracket keeps about 1.0 GB on the GPU and 3.6 GB on the host after #541 and #542, calculated | technical | the loading of one analysis adds 0.98 GB on the GPU for a short time; no run on such a grid was made |
| Only one Rust decoder exists, for six ETEX times | technical | every larger real run depends on a Python preprocessing step outside the Rust checks |
| Pressure-level forecast data looks sufficient | scientific | admitting it would silently replace hybrid geometry; #238 is `NO_GO` for exactly this reason |
| Accumulated-field interval semantics differ per provider | scientific | a full-physics provider route can be blocked by time semantics alone, with a working decoder |
| Forecast retention is short | operational | unarchived operational runs are not reproducible |
| Day 14 skill | scientific | data availability at +360 h is not forecast quality; a long-horizon product needs its own validation |

## Scope of this analysis

Research only. No provider was admitted, no decoder written, no transport architecture
changed, no scientific tolerance touched, and #32 stays open. The numbers above are
measured where a receipt is named, observed where a provider index is named, and otherwise
calculated by the linked model.
