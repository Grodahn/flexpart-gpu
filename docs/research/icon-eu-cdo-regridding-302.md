# Native ICON-EU through external CDO regridding (#302)

Issue: [#302](https://github.com/Grodahn/flexpart-gpu/issues/302)
(MET-INGEST-32-ICON-PRODUCT), parent [#32](https://github.com/Grodahn/flexpart-gpu/issues/32),
tracking #12.

This is a research and qualification issue. It adds no decoder, provider
adapter, GPU kernel or schema change, and implements no interpolation of its
own. CDO runs as an external program in a pinned container. Evidence levels:

- real-source decoding of the native GRIB2 octets with two decoders;
- external CDO execution (weights and remapping) in a pinned container, twice;
- independent geometric verification of weights and coverage on the ICON grid file;
- two independent NetCDF readers for every CDO output.

No FLEXPART 11.1 parity, production-path, GPU or field-admission claim is made.

## Outcome

DWD withdrew the regular lat-lon ICON-EU Open Data export. The current product
(`https://opendata.dwd.de/weather/nwp/v1/m/icon-eu/p/...`) is the native
triangular grid 62. #302 qualifies **one restricted external profile**:

| Item | Decision |
| --- | --- |
| Profile | `nn-legacy-0p0625-v1` |
| Operator | CDO 2.6.5 `genknn,grid=<target>,k=1,extrapolate=false`, applied with `remap,<target>,<weights>` to `-setgrid,<cell_area>` of one native message |
| Target | the geometry of the withdrawn export (#230): 1377 × 657 points, 0.0625°, first point 29.5° N / −23.5° E, rows south to north, −180…180 |
| Output | NetCDF (`-f nc2`), float64 (`-b F64`), one output per native message, read with `--double` |
| Value semantics | every output value is the float64 value of exactly one native cell (bitwise) |
| Not admitted | DWD's `gennn` (extrapolates), first-order conservative `gencon` (diagnostic only), any other target |
| Unsupported | edge-located messages (ELAT/ELON); W for consumers (#234); horizontal derivatives of any output |

The qualification covers the horizontal transformation only. Whether a field
enters FLEXPART-GPU meteorology is still decided by its owning issue
([field/operator matrix](../../fixtures/meteorology/icon-eu-cdo-302-v1/field-operator-matrix.json)).
A #32 adapter consumes a manifest of the
[handoff contract](../../fixtures/meteorology/icon-eu-cdo-302-v1/handoff-manifest-contract.json)
and never runs CDO or re-decides any of this.

Nearest neighbour is chosen because it is the only profile whose value
semantics can be proven completely, not because it is the most accurate
interpolation. It keeps every native value, category, sentinel, sign and
packing bound, and every per-cell temporal rule of #232, #233, #235 and #244
commutes with it bitwise. Its price is a piecewise-constant field (no smooth
gradients) and no area conservation.

Key results of the 2026-12-16 00 UTC replay (753 native messages, 1364 CDO
outputs per run, two runs):

- All 751 cell messages are template 3.101, grid 62, reference 1, UUID
  `832c1507…2c60`, 768 608 cells; both decoders agree bitwise on all 753.
- Every one of the 904 689 target points lies inside a native triangle; the
  admitted weights have one link of weight 1.0 per point and pick the
  independently computed nearest centre (305 differences, all exact ties).
- All 751 NN outputs equal their native source-cell values bitwise; the two
  NetCDF readers agree bitwise; the repeated replay is byte-identical.
- Native `TOT_PREC` closure fails only in the nest lateral-boundary rows
  `refin_c_ctrl` 1–4, which the target never samples; on the target there are
  zero closure violations and every temporal rule commutes bitwise.
- CDO's `extrapolate=false` still filled 3 419 probe points outside the native
  domain, and DWD's `gennn` 17 248: no operator flag replaces the independent
  containment test, which is why other targets are rejected.

## Artifacts

All in [`fixtures/meteorology/icon-eu-cdo-302-v1/`](../../fixtures/meteorology/icon-eu-cdo-302-v1/):

| Artifact | Role |
| --- | --- |
| `decision.json` | Versioned decision, carry-over matrix, hash bindings of every artifact below |
| `field-operator-matrix.json` | Per-class native identity, operator, order, checks, status and owning issue |
| `handoff-manifest-contract.json` | Versioned contract a #32 adapter validates against; fail-closed rules |
| `handoff-manifest.json` | Reference manifest of the 2026-12-16 00 UTC replay (every admitted output, source and output hashes, packing) |
| `evidence.json` | Compact evidence of the evaluation (policies, per-message rows, all sections below) |
| `target-grid-legacy-0p0625.txt` | CDO grid description of the target |
| `probe-grid-beyond-domain-0p5.txt` | Coarse probe beyond the native domain (extrapolation test only) |
| `sample-request.json`, `retrieval-manifest.json` | Bounded request (version 3, model levels) and SHA-256 of all 753 native files |
| `schedule-listings.json` | Frozen DWD step listings of every published cycle for 11 fields |

Tooling: [`docker/Dockerfile.cdo`](../../docker/Dockerfile.cdo) with the explicit
conda lock [`docker/cdo/conda-linux-64.lock`](../../docker/cdo/conda-linux-64.lock),
[`icon_eu_cdo_302.py`](../../scripts/provider/icon_eu_cdo_302.py) (listings, replay,
evaluate), [`icon_eu_cdo_302_evaluate.py`](../../scripts/provider/icon_eu_cdo_302_evaluate.py)
(container-only checks), [`icon_eu_cdo_302_handoff.py`](../../scripts/provider/icon_eu_cdo_302_handoff.py)
(stdlib manifest builder and validator), and the offline locks
[`test_icon_eu_cdo_302.py`](../../scripts/provider/test_icon_eu_cdo_302.py) and
[`tests/icon_eu_cdo_302_decision.rs`](../../tests/icon_eu_cdo_302_decision.rs).

Large data stays in `FLEXPART_DATA_ROOT/ICON-EU` (see [Data](#data)).

## 1. What DWD publishes, and what it does not

| Source | Status on 2026-12-16 | What it says |
| --- | --- | --- |
| DWD Open Data help page (`dwd.de/DE/leistungen/opendata/hilfe.html`) | current | points to the GitLab recipe below for regridding native ICON data |
| [`dwd/open-data/regrid-native-icon-grid`](https://gitlab.opencode.de/dwd/open-data/regrid-native-icon-grid) (MIT), commit `b86c3f8627fed044d7df7430852ce89a3e73cd2d` (2026-10-28) | **official DWD recipe** | reads `numberOfGridUsed`, looks the grid up in `dwd_grids.xml`, downloads it, `cdo selname,cell_area`, `cdo gennn,<target> -setgrid,<cell_area> sample weights`, `cdo -f grb2 remap,<target>,<weights>`; example targets only; no CDO version, no ICON-EU target, no field rules |
| GitHub `DeutscherWetterdienst/regrid` (Apache-2.0, last commit 2021-03-15) | legacy, unmaintained | CDO 1.9.8 images and weights for global ICON, ICON-EPS, ICON-EU-EPS (grid 28) and ICON-D2; its ICON-EU description has transposed sizes; no grid 62 |
| `opendata.dwd.de/weather/lib/cdo/`, legacy `weather/nwp/icon-eu/grib/`, DWD CDO how-to PDF | HTTP 404 | — |
| [`dwd_grids.xml`](http://icon-downloads.mpimet.mpg.de/dwd_grids.xml) (MPI-M/DWD) | current | grid 62: "Extended regional grid (EU nest). 6.5 km mesh size", parent 39, file `icon_grid_0062_R03B08_N02.nc`; no checksum, plain HTTP |
| DWD ICON database reference manual (cited by #233) | current | the withdrawn export was produced inside DWD with barycentric interpolation, not with CDO |

Consequences:

- **DWD-official:** that native ICON data should be regridded externally with
  CDO; the `cell_area` recipe; `gennn` in the example; grid 62 identity and file.
- **CDO-general:** operator semantics (`gennn` = `genknn,...,extrapolate=true`
  in 2.6.5, `gencon` = YAC first-order conservative), SCRIP weight format,
  `--double`, `-b F64`.
- **Own justified choice (this issue):** CDO version, container, target grid,
  `extrapolate=false` plus an independent containment test, NetCDF float64
  output, the field/operator matrix, processing order and every check.

The withdrawn export's values cannot be reproduced (internal barycentric
interpolation from an unknown native grid); only its geometry is reproduced.

## 2. Native product identity

Bounded sample: cycle 2026-12-16 00 UTC, request
[`sample-request.json`](../../fixtures/meteorology/icon-eu-cdo-302-v1/sample-request.json)
version 3 (new: model-level groups, `lvt1/150/lv1/<level>`), 753 files, 498 MB:
U, V, T, QV, P, QC, QI on all 74 full levels and W on all 75 half levels at
+6 h; HHL (75) and the static fields at +0 h; surface fields at +6 h;
precipitation components and fluxes at +3…+9 h. The #244 flux cycle
2026-12-15 00 UTC and its coordinates were reused, not downloaded again.

From the octets of every message (own reader and ecCodes 2.50.0 with libaec,
bitwise identical values for all 753):

| Property | Observed |
| --- | --- |
| Grid definition template | 3.101 (unstructured), all messages |
| Points | 768 608 for cell messages; 1 154 162 for ELAT/ELON |
| `numberOfGridUsed` / `numberOfGridInReference` | 62 / 1 (cells); 62 / 3 (edges: ELAT, ELON) |
| `uuidOfHGrid` | `832c1507fbc73eb384139890094d2c60`, all messages |
| Vertical | generalized height (150), full levels 1–74, half levels 1–75; `uuidOfVGrid` `f4e27f3a…2e40` (same as the withdrawn export) |
| Products | PDT 4.0 instantaneous; PDT 4.8 average (fluxes) and accumulation (precipitation) from the run start; valid time = start + range for every message |
| Packing | CCSDS (template 5.42) as in #232/#233 |
| Winds | template 3.101 has no grid-relative flag; ICON writes geographic components |

The grid file (`icon_grid_0062_R03B08_N02.nc`, 484 837 600 bytes) carries
the same UUID and grid number (parent `a27b8de6…`, DWD icon tools rev
`af199a17`). The decoded CLAT/CLON differ from the file's centres by at most
the GRIB packing bound (4.9e-4°); ELAT/ELON likewise from the edge midpoints.
CLAT/CLON of 2026-12-15 06 UTC (#244) and 2026-12-16 00 UTC are bitwise
equal (temporal stability). The `cell_area` variable is labelled `steradian`
but holds m²: the cells sum to 3.33e13, which is 6.53 % of the area of the
6 371 229 m sphere, the fraction the domain covers (in steradian the sum
would be about 0.82), which matters only for consumers that trust the
label; CDO's `cell_area` recipe uses it only to attach the grid.

Grid 62 spans cell centres 24.86–71.64° N and −25.45–63.98° E; its
equivalent mesh is 6.58 km on average (√area, 5.35–6.70 km; cells 28.6–44.9 km²). Lateral-boundary rows: 14 rows of about
4 800–5 000 cells (`refin_c_ctrl` 1–14), 699 928 interior cells.

## 3. Target grid

The pinned target reproduces the geometry of the withdrawn export exactly
([`target-grid-legacy-0p0625.txt`](../../fixtures/meteorology/icon-eu-cdo-302-v1/target-grid-legacy-0p0625.txt)):

| Property | Withdrawn export (#230) | Target / CDO output |
| --- | --- | --- |
| Points | 1377 × 657 | 1377 × 657 |
| First / last point | 29.5° N, 336.5° E (−23.5°) / 70.5° N, 62.5° E | lat 29.5…70.5, lon −23.5…62.5 (bitwise the definition) |
| Increment | 0.0625° | 0.0625° |
| Row order | scanning mode 64 (south to north, longitude fastest) | NetCDF `(time, lat, lon)`, latitude ascending |
| Longitude convention | 0…360 in octets | −180…180 (canonical `minus180_to180`) |
| Point semantics | values at grid points | values at cell centres; CDO bounds ±0.03125° |
| Canonical grid | `nx 1377, ny 657, xlon0 −23.5, ylat0 29.5, dx = dy 0.0625` | identical (Rust lock compares the two `HorizontalGrid` values) |

Spacing: 6.95 km north–south; east–west 6.02 km at 30° N, 4.47 km at 50° N,
2.38 km at 70° N. That meets the 5–8 km goal in the south and is finer than
the 6.5 km native mesh in the north; a coarser target would discard native
information there, a finer one would only add duplicates.

Coverage: all 904 689 points lie inside a native triangle (spherical
point-in-triangle test on the grid-file vertices, independent of CDO). The
nearest native centre is at most 5.86 km away. The admitted weights select
584 335 distinct native cells, 92.7 % of the 628 489 cells under the target
box; 323 141 cells are used once and up to 6 times in the north. NN never
samples the boundary rows 1–4 (the target lies inside them) but does sample
the nudging rows 5–14 (14 980 points), where ICON relaxes towards its parent
model; the values there are still model output and pass every check.

The target is reused because #230's canonical grid, the historic evidence and
the legacy consumers all refer to it; it is not claimed optimal. A new target
needs a new containment test and a new manifest contract version.

## 4. Field/operator matrix

Summary of [`field-operator-matrix.json`](../../fixtures/meteorology/icon-eu-cdo-302-v1/field-operator-matrix.json)
(owner = issue that decides admission of the field):

| Class | Fields | Status | Owner | Class-specific check / note |
| --- | --- | --- | --- | --- |
| Full-level instantaneous | U, V, T, QV, P, QC, QI | qualified | #231 | P increasing, P > 0, P(74) < PS on every column; U/V from the same cell, rotation ≤ 0.14° |
| Half-level instantaneous | W | transformed, consumer unsupported | #234 | slopes impossible from NN |
| Vertical geometry | HHL, HSURF | qualified | #231, #230 | HHL strictly decreasing; HHL(75) = HSURF bitwise on all columns |
| Surface instantaneous | PS, T_2M, TD_2M, QV_2M, U_10M, V_10M, T_G, H_SNOW, W_SNOW, Z0 | qualified | #230 | NN identity |
| Not replayed | CLCT | qualified by class | #230 | must pass the manifest checks when first carried |
| Accumulated precipitation | RAIN_GSP, SNOW_GSP, RAIN_CON, SNOW_CON, TOT_PREC | qualified | #232 (#240 adopts) | closure, bounded decrease, differences commute |
| Averaged fluxes | ASHFL_S, ASOB_S, AUMFL_S, AVMFL_S | qualified | #233 (#244/#303) | de-averaging, `dapoly`, clip commute |
| Land fractions | FR_LAND, FR_LAKE, PLCOV | qualified | #230 / none | ranges [0, 1] and [0, 85.2] % preserved |
| Categorical | SOILTYP | qualified (NN only) | none | NN: 0 non-categories; conservative: 385 569 |
| Land continuous | LAI, ROOTDP, DEPTH_LK | qualified | none | DEPTH_LK −1 sentinel preserved |
| Coordinates | CLAT, CLON | diagnostic only | — | — |
| Edge-located | ELAT, ELON | unsupported | — | cell weights do not apply |
| Not published | QR, QS, QG, `pres_ifc` | — | #242 | still absent from the v1 listing |
| Non-canonical (#230) | CLC, OMEGA, MH, HBAS_CON, HTOP_CON | unsupported | — | unchanged |

One operator serves all admitted classes on purpose: every class needs exact
value provenance, and NN is the only profile that gives it. The matrix does
not apply it blindly: edge fields are excluded, W is blocked at its consumer,
conservative remapping is shown to break SOILTYP, DEPTH_LK and the temporal
identities, and the precipitation class records that conservation is not
provided.

## 5. Validation

Policies were fixed in the evaluator (`POLICIES` in
[`icon_eu_cdo_302_evaluate.py`](../../scripts/provider/icon_eu_cdo_302_evaluate.py))
before the full run and are copied into the evidence. No tolerance was
derived from an observed deviation: identities are bitwise, packing-related
checks use the bounds of #232/#233/#242, and the only numeric slack is the
float64 summation bound for conservative weights and an exact-tie threshold
(1e-12 chord) for the nearest-centre comparison.

| Check | Policy | Result |
| --- | --- | --- |
| Decoders (native) | ecCodes vs own octet reader + libaec, bitwise | 753/753 identical |
| Readers (outputs) | netCDF4 (netcdf-c 4.10.1) vs `scipy.io.netcdf_file`, bitwise incl. coordinates | all outputs identical |
| NN weights | one link per point, weight 1.0, index valid, same cell as an independent k-d tree except exact ties | 904 689 links; 305 differences, all ties (≤ 1.2e-13 chord) |
| NN value identity | output = native value of the selected cell, bitwise | 751/751 |
| Coverage | every point inside a native triangle; outside points must be missing | 0 outside on the target; probe: see below |
| Constant/static fields | HSURF, FR_LAND, SOILTYP, CLAT/CLON through NN | bitwise native; CLAT/CLON reproduce the selected centres |
| Missing values | none allowed | 0 in every admitted output |
| Conservative weights (diagnostic) | non-negative, Σw = 1 within n·2⁻⁵² | 3 788 071 links, max |Σw − 1| 4.4e-16, 0 negative, `dst_frac` ≥ 1 − 1e-12 |
| Repeat | second replay byte-identical; else values bitwise | 1364/1364 outputs byte-identical; weight files differ only in the dated `history` attribute, weight content hashes identical |
| Metadata | CDO NetCDF names/units/time vs native octets | units carried; time = valid time (interval end for PDT 4.8); statistical processing and packing **not** carried → manifest |
| Vertical | HHL, P per column | all native and target columns pass; HHL(75) = HSURF bitwise |
| Precipitation | #232 closure and bounded decrease | see section 5.1 |
| Fluxes | #233 rule 5, de-averaging, #244 `dapoly` | see section 5.2 |
| Wind orientation | same cell for U and V; rotation reported | max meridian-convergence rotation 0.138° (p99 0.084°) between source centre and target point; no rotation needed |
| Categorical | only native categories | NN 0, conservative 385 569 non-categories |
| GRIB2 output (DWD form, diagnostic) | `cdo -f grb2` repacks to `grid_simple` 16 bit | values equal to F64 NN for the 4 tested messages, but the packing is CDO's choice and not admitted |

Three levels are kept apart: **bitwise reproducibility** (repeat replay,
identical weights content), **numerical identity** (NN outputs equal native
values; temporal operations commute), **scientific consistency** (closure,
vertical, flux rules on the target). A deviation in the first two would be a
tool or pipeline defect; the third is meteorology and is reported as found.

Probe beyond the domain (0.5° grid 50° W–70° E, 10–80° N, 33 981 points,
16 733 inside): DWD `gennn` filled all 17 248 outside points; `genknn …
extrapolate=false` left 13 829 missing but still filled 3 419 outside points
near the domain edge, and missed none inside. CDO's flag is therefore no
coverage guarantee; on the pinned target, coverage rests on the containment
test. On the pinned target, `gennn` and the admitted weights have identical
links and give bitwise identical output.

Reading GRIB values as float32 (CDO default without `--double`) gives the
same HSURF output, because those values are exactly representable; `--double`
is kept because nothing guarantees that in general.

### 5.1 Precipitation

#232 closure `|TOT_PREC − Σ4| ≤ Σ quanta` per cell, steps 3–9 h:

| Step | Native violations | of which rows 1–4 | Max native residual | NN violations | Conservative violations (max residual) |
| --- | --- | --- | --- | --- | --- |
| 3 | 721 | 721 | 0.249 kg m⁻² | 0 | 0 (6.4e-4) |
| 6 | 733 | 733 | 0.266 | 0 | 0 (8.7e-4) |
| 9 | 780 | 780 | 0.266 | 0 | 0 (9.4e-4) |

(all seven steps in the evidence). Every native violation lies in the nest
lateral-boundary rows 1–4, spread evenly over them and around the whole
domain, with mixed signs. Interior and nudging rows close exactly within the
bound. Monotonicity: three component intervals decrease in up to 17 472
cells (SNOW_CON 3→4 h, RAIN_CON 4→5 h, SNOW_CON 7→8 h), always where the
packing keys change and by at most one previous quantum, i.e. inside the
#232 bounded-decrease rule (0 outside). NN carries exactly these decreases to
the target (up to 22 563 points). Interval differences commute bitwise under
NN for all five fields; conservative differs by up to 6.4e-15 kg m⁻².

### 5.2 Fluxes

De-averaging (#233) commutes bitwise under NN for all four fluxes at 3–9 h
(conservative: up to 7.4e-13 W m⁻²); #244 `dapoly` at 5, 6 and 7 h on the
target equals `dapoly` of the selected native cells bitwise; the #233 `ASOB_S`
clip commutes bitwise (about 187 000 native cells below zero before the clip).
Rule 5 finds no `ASOB_S` interval mean below −B and no night value beyond ±B
on native cells or NN points. Conservative remapping narrows extremes
(`ASOB_S` `dapoly` at 7 h: native minimum −7.18, conservative −6.48).

## 6. Order of spatial and temporal operations

Fixed per field class in the [matrix](../../fixtures/meteorology/icon-eu-cdo-302-v1/field-operator-matrix.json)
(`order` lists) and recorded in every manifest (`processing_order`):

1. Verify the native octets (template 3.101, grid 62, reference 1, UUID,
   reference time, step) of every input. Paths are never identity.
2. Remap each native message on its own (one message, one output). No CDO
   temporal operator, mask, missing-value handling or clipping is applied.
3. Temporal and vertical operations (#232 closure, #235 differences, #233
   de-averaging, #244 `dapoly`, the #233 `ASOB_S` clip, #231/#242 column
   operations) run afterwards on the target, in the owning issue's code.

Why this order is safe, and when it would not be:

| Operation | Native-then-remap vs remap-then-operation (NN) | Conservative (diagnostic) |
| --- | --- | --- |
| Accumulation differences, component sums | bitwise equal | differ by up to 6.4e-15 kg m-2 |
| Flux de-averaging (#233) | bitwise equal | differ by up to 7.4e-13 W m-2 |
| `dapoly` (#244) | bitwise equal for all four fluxes | ranges change (e.g. `ASOB_S` minimum −7.18 native vs −6.48 at 7 h) |
| `ASOB_S` lower clip | bitwise equal | not commuting in general (clip is non-linear) |
| Quantization bounds | per value, carried by the copied value; quanta come from the source message in the manifest | no longer per value: a weighted mean of values with different quanta |
| Masks / missing values | none in sources or outputs; a missing value rejects the output | — |
| Temporal edges (run start, cadence changes, last leads) | owned by #235/#244 classes, which are schedule-driven per cell | — |

NN is a per-target selection of one source cell, so any per-cell function `f`
satisfies `NN(f(x)) = f(NN(x))` exactly; the evidence checks this numerically
rather than assuming it. A non-linear cross-cell operator (conservative,
bilinear) would break the identity, which is one reason it is not admitted.
Runs are never mixed: every input of a temporal or cross-field operation must
carry the manifest's single reference time and weights hash.

## 7. #242 interface pressure on the new product

The #242 decision (interior and top interface pressure `UNSUPPORTED`,
surface = `PS`) stands for the product it examined and is not re-decided. On
the current product, `pres_ifc`, QR, QS and QG are still not published, so
the missing inputs of #242 remain missing.

Reported, without a paired claim against the historic run (different cycle,
season and product) and without any interface-pressure reconstruction: the
#242 interior self-consistency residual `ln(from_above) − ln(from_below)` with
`Tv(T, QV)`, compared with the #242 first-order packing bound.

| Columns | Samples | Within bound | Max residual | p99 |
| --- | --- | --- | --- | --- |
| Native (768 608) | 56.1 M | 99.60 % | 4.55 Pa | 0.85 Pa |
| Native, Tv with QC + QI loading | 56.1 M | 99.82 % | 4.55 Pa | 0.83 Pa |
| NN target (904 689) | 66.0 M | 99.53 % | 4.55 Pa | 0.86 Pa |
| Conservative target | 66.0 M | 99.46 % | 13.5 Pa | 0.74 Pa |

NN columns are native columns, so their residuals are a re-weighted subset of
the native ones (identical maxima). Conservative columns mix neighbouring
columns' P, T and QV non-linearly and produce larger maxima over terrain
(13.5 Pa in 500–1500 m terrain versus 2.2 Pa native), one more reason not to
admit it for vertical consumers. The excess is dominated by the negative side
and shrinks with hydrometeor loading, consistent with #242's finding that the
missing QR/QS/QG matter; that interpretation is not a new decision.

## 8. #233/#244 eastern-column ASOB_S anomaly

The withdrawn export showed #233 rule-5 `ASOB_S` anomalies at 62.375–62.5° E,
68–70° N and #232 closure cells at its two easternmost columns (69.5° N).
On the new product:

- The 99 target points of that box copy 56 native cells (62.26–62.61° E),
  all in grid 62's nudging rows 5–7, none in boundary rows 1–4.
- Both available cycles (2026-12-15 00 UTC, 92 intervals; 2026-12-16 00 UTC,
  6 intervals) show no rule-5 violation there, but every interval mean is
  zero: it is polar night. **The absence is not evidence that the anomaly is
  gone in daylight.**
- Hypothesis test (not established): if the export was interpolated from
  DWD's earlier EU nest, grid 27, its anomalous box lay in grid 27's boundary
  rows 3–6 (48 of 99 points in rows 3–4) and three of the four #232 closure
  cells nearest to row 4, where the new product's native closure failures
  live. The export's octets name no native grid, and grid 27 has no
  `refin_c_ctrl`; its rows were derived from the cell topology, a method that
  reproduces grid 62's `refin_c_ctrl` for every cell.

Conclusion: the anomaly is classified as a property of the withdrawn
product, plausibly a nest-boundary artefact, and **superseded** for the new
product; rule 5 itself carries over and holds on the target. A summer cycle
would test the daytime case; it is not needed for the transformation claim.

## 9. Temporal availability

From the frozen v1 directory listings of every published cycle
([`schedule-listings.json`](../../fixtures/meteorology/icon-eu-cdo-302-v1/schedule-listings.json),
2026-12-15 09 UTC to 2026-12-16 06 UTC) and the octets of every fetched
message (valid time = forecast time, or interval end for PDT 4.8, equals the
listed step for all 753):

| Cycle family | Fields | Steps |
| --- | --- | --- |
| 00/06/12/18 | T_2M, PS, ASOB_S, ASHFL_S, TOT_PREC, RAIN_GSP, U (74), W (75) | 93: hourly 0–78 h, then 3-hourly to 120 h |
| 00/06/12/18 | U_10M, V_10M | 121: hourly 0–120 h |
| 03/09/15/21 | all of the above | 52: hourly 0–51 h |
| every cycle | HHL (75) | step 0 only |

The schedule is per field, not per cycle family: winds at 10 m stay hourly
to 120 h while other fields switch to 3-hourly after 78 h. Consumers must
derive available leads from the listing or a manifest, never from a hard-coded
table; #235/#244 classes are already schedule-driven. Only main cycles reach
beyond 51 h.

## 10. Carry-over

Machine-readable in [`decision.json`](../../fixtures/meteorology/icon-eu-cdo-302-v1/decision.json)
(`carry_over`), each with four layers: (1) general meteorological semantics,
(2) native ICON product properties, (3) withdrawn lat-lon product properties,
(4) the CDO-transformed product.

| Issue | Verdict | Reason |
| --- | --- | --- |
| #230 provider audit | REQUIRES_RE_EVIDENCE | semantics carry over and the geometry is reproduced, but the product identity (template 3.0, legacy URLs, BCT values) is withdrawn; #32 restates identity from the manifest |
| #231 vertical geometry | CARRIES_OVER | NN columns are native columns; all vertical checks pass |
| #232 precipitation | REQUIRES_RE_EVIDENCE | rules carry over and hold exactly; its identity class (template 3.0 keys) lists native grids and NetCDF as UNRESOLVED |
| #233 fluxes | CARRIES_OVER | semantics and rule 5 unchanged; eastern-column finding superseded for this product (see section 8) |
| #234 W | REQUIRES_RE_EVIDENCE | still unsupported; NN cannot supply slopes |
| #235 precipitation time | CARRIES_OVER | per-cell, commutes bitwise; schedule re-observed |
| #240 precipitation implementation | REQUIRES_RE_EVIDENCE | transformed records are outside the frozen #232 identity class; stays open |
| #242 interface pressure | CARRIES_OVER | decision unchanged; inputs still unpublished |
| #243 HHL runtime geometry | CARRIES_OVER | HHL/HSURF columns unchanged; stays open |
| #244 flux points | CARRIES_OVER | `dapoly` commutes bitwise; lat-lon conditional rejection superseded |
| #303 GPU `dapoly` | CARRIES_OVER | may run before or after NN; stays open |

## 11. Handoff to #32

The [contract](../../fixtures/meteorology/icon-eu-cdo-302-v1/handoff-manifest-contract.json)
(schema `flexpart-gpu.icon-eu-external-preprocessing-manifest-contract` v1)
defines what a #32 adapter receives. A manifest names: native product identity
(read from the octets of every source), source messages with file and decoded
SHA-256, packing and quantum, run and time identity per output, the CDO
version, image, Dockerfile and lock hashes, the source grid file hash, the
target definition hash and geometry, the admitted weights with their content
hash (the SCRIP arrays and method attributes; CDO writes a dated `history`
attribute into weight files even with `--no_history`, so file hashes are not
portable), the processing order, and per output the output file and decoded
SHA-256, the method and the admission status from the matrix.

[`icon_eu_cdo_302_handoff.py validate`](../../scripts/provider/icon_eu_cdo_302_handoff.py)
is the fail-closed reference validator. It rejects (offline tests in
[`test_icon_eu_cdo_302.py`](../../scripts/provider/test_icon_eu_cdo_302.py)):
mixed reference times, duplicate outputs, a non-admitted method or operator
(`gennn`, `gencon`), a weights hash, contract hash, CDO version or target
definition that differs from the pin, a source whose grid identity is not grid
62/reference 1/UUID, edge-located sources, missing values, and outputs whose
values were not verified as native values. The
[reference manifest](../../fixtures/meteorology/icon-eu-cdo-302-v1/handoff-manifest.json)
lists all 751 outputs of the 2026-12-16 00 UTC replay.

What #32 owns and #302 does not: reading NetCDF in the adapter, choosing which
admitted fields to ingest, unit transformations and canonical mapping, the
#240/#243/#303 consumers, and whether to re-run CDO for further cycles (it must
use the pinned image and validate the result against this contract). CDO stays
a preprocessing dependency: the simulation core and the `flexpart_gpu` crate
never invoke it.

## 12. Later GPU migration (not decided)

Recorded for a later decision only; #302 implements no GPU regridding.

| Part of the CDO workflow | Later GPU migration? | Note |
| --- | --- | --- |
| Grid definition (target description, source grid file) | host data, not compute | stays a pinned input either way |
| Weight generation (`genknn`, containment test) | possible, low value | one-off per (source grid, target); a GPU k-d tree adds risk for no runtime gain |
| Weight storage and identity | host | content hash stays the identity |
| Weight application (NN gather) | natural GPU candidate | a pure index gather, bitwise reproducible; would let the core ingest native messages directly |
| Field transforms (differences, de-averaging, `dapoly`, clip) | already per cell | commute with NN, so they can run on native or target cells (#303) |
| Masks and boundaries | containment flags per target point | precomputed host data |
| Temporal processing | owned by #235/#244 consumers | unchanged by the transformation |
| Validation | stays on the host | two decoders/readers and geometric checks are research tooling |

A GPU gather would have to reproduce the admitted weights exactly (same
`src_address` per target point) and be validated against this CDO reference
after ICON transport itself is validated, as the issue requires.

## 13. Limitations and follow-ups

- **One cycle.** Values come from the 2026-12-16 00 UTC cycle (plus the
  2026-12-15 00 UTC #244 flux cycle). The transformation is per message and
  value-preserving, so more cycles add no information about the operator; they
  would add meteorological coverage, which #302 does not claim.
- **Polar night.** The eastern-column `ASOB_S` test has no daytime values in
  the 68–70° N box in December. A summer cycle would close that gap; it is
  not needed for the transformation claim (NN copies native values).
- **NN is not accurate interpolation.** Representativeness error of up to
  half a native cell (max distance 5.86 km) and staircase structure
  are accepted for value provenance. No consumer may differentiate the output
  horizontally; a smooth or conservative profile needs its own qualification
  with a named consumer.
- **No DWD-endorsed operator.** DWD publishes `gennn` as an example only; the
  admitted operator is this project's choice (section 1).
- **Grid server.** The grid file is served over plain HTTP without a checksum;
  its pin rests on agreement with the octets (UUID, grid number, cell centres).
- **Retention.** DWD keeps each cycle about one day; the native sample cannot
  be re-downloaded. Reproduction from the data root or from the run manifest's
  hashes only.
- **Not done here (stop rule):** a provider adapter or NetCDF reader (#32),
  admission of transformed precipitation records (#240), GPU `dapoly` (#303),
  #243, any change to the canonical schema, to #242's decision or to existing
  tolerances. No new follow-up issue is needed: every open consumer already has
  its owning issue, and #302's carry-over verdicts tell each what to re-evidence.

## Data

All under `FLEXPART_DATA_ROOT/ICON-EU` (one writer, staged and then moved,
never modified afterwards):

| Dataset | Content |
| --- | --- |
| `native-grid-62_model-surface_2026121600_issue-302` | 753 native GRIB2 files (498 MB) of the 2026-12-16 00 UTC cycle, `retrieval-manifest.json`, request, `PROVENANCE.md` |
| `icon-grid-0062-R03B08-N02_issue-302` | grid file (SHA-256 `432ed645…a741`), `dwd_grids.xml` snapshot, headers, `PROVENANCE.md` |
| `icon-grid-0027-R03B08-N02_issue-302` | earlier EU nest grid 27 (SHA-256 `de22bb24…4c16`), hypothesis test only |
| `native-grid-62_flux-averages_2026121500-2026121503_issue-244`, `native-grid-62_coordinates_2026121506_issue-244` | reused from #244 (read-only) |
| `issue-302-cdo-reference` | derived: run manifests, weights, `cell_area` extract and evidence of the reference replay (outputs are reproducible from the replay and their hashes are in the run manifest) |

The native files are DWD Open Data under CC BY 4.0 (*Source: Deutscher
Wetterdienst*). The grid files carry no licence statement and are used for
research only, never redistributed; nothing large is committed.

## Reproduction

From the repository root, with `FLEXPART_DATA_ROOT` at the data root
(Windows paths shown as used for the reference run):

```powershell
docker build -f docker/Dockerfile.cdo -t flexpart-gpu-cdo-302:2.6.5 docker
```

```powershell
python -I scripts/provider/icon_eu_fetch.py --request fixtures/meteorology/icon-eu-cdo-302-v1/sample-request.json --output <staging dir> --expect fixtures/meteorology/icon-eu-cdo-302-v1/retrieval-manifest.json
```

```powershell
python -I scripts/provider/icon_eu_cdo_302.py listings --out fixtures/meteorology/icon-eu-cdo-302-v1/schedule-listings.json T_2M PS ASOB_S ASHFL_S TOT_PREC RAIN_GSP U_10M V_10M U:74 W:75 HHL:75
```

Replay twice into a Docker volume (a Windows bind mount is IO-bound) and evaluate:

```powershell
docker volume create icon-eu-cdo-302-work
```

```powershell
docker run --rm -v "D:/Dev/FLEXPART-GPU/ICON-EU:/data:ro" -v icon-eu-cdo-302-work:/work -v "${PWD}:/workspace/flexpart-gpu:ro" flexpart-gpu-cdo-302:2.6.5 python -I scripts/provider/icon_eu_cdo_302.py replay --data-root /data --run-dir /work/run-a --image-id <image id>
```

(repeat with `--run-dir /work/run-b`), then

```powershell
docker run --rm -v "D:/Dev/FLEXPART-GPU/ICON-EU:/data:ro" -v icon-eu-cdo-302-work:/work -v "${PWD}:/workspace/flexpart-gpu:ro" flexpart-gpu-cdo-302:2.6.5 python -I scripts/provider/icon_eu_cdo_302.py evaluate --data-root /data --run-dir /work/run-a --repeat-run-dir /work/run-b --listings fixtures/meteorology/icon-eu-cdo-302-v1/schedule-listings.json --out /work/evidence.json
```

Copy `/work/evidence.json` to the fixture directory, then build and validate
the manifest and run the offline locks:

```powershell
python -I scripts/provider/icon_eu_cdo_302_handoff.py build
```

```powershell
python -I scripts/provider/test_icon_eu_cdo_302.py
```

```powershell
cargo test --test icon_eu_cdo_302_decision
```

Replay wall time was about 5 minutes per run and evaluation about 12 minutes
on 8 cores; the container needs about 6 GB of memory.
