# ICON-EU interface (half-level) pressure decision (#242)

Issue: [#242](https://github.com/Grodahn/flexpart-gpu/issues/242)
(MET-INGEST-32-ICON-PIFC), parent #32 via [#230](icon-eu-provider-230.md) and
[#231](icon-eu-vertical-231.md), tracking #12.

This note records a research decision. It is **not** a schema change, a #30 or
#243 implementation, a convection change, a GPU kernel or a FLEXPART 11.1
parity result.

Evidence level: ICON source definitions, decoded real ICON-EU columns and
offline consistency checks. No pinned FLEXPART oracle consumes ICON input:
FLEXPART 11.1 stops on GRIB centre 78 ("Unknown metdata format",
`FLEXPART.f90:255-265`). No production-path or GPU validation was performed
or claimed.

## Outcome

| Interface class | Half levels | Verdict | Decision |
| --- | --- | --- | --- |
| Surface | 75 | `SUPPORTED_AS_IS` (#231, reaffirmed) | `PS`. ICON defines `pres_ifc(nlev+1) = pres_sfc`, and DWD's `PS` is `pres_sfc` |
| Interior | 2–74 | `UNSUPPORTED` | No published field set determines ICON's native interface pressure uniquely. The published fields violate ICON's own identities beyond packing precision |
| Top | 1 | `UNSUPPORTED` | ICON defines a non-zero top value (≈3.4–3.6 kPa), but it cannot be reconstructed with proof. Zero is not admissible |

The machine-readable decision is
[`decision.json`](../../fixtures/meteorology/icon-eu-interface-pressure-242-v1/decision.json)
(`flexpart-gpu.icon-eu-interface-pressure-decision` v1). It pins by SHA-256 the
[evidence](../../fixtures/meteorology/icon-eu-interface-pressure-242-v1/evidence.json),
the #231 source columns and every ICON source file it cites.

The remaining gap is a **provider data dependency**, not an implementation step.
A `pres_ifc` export from the same run and remap would close it. ICON can write
that field, but DWD open data does not publish it (see
[Missing provider data](#missing-provider-data)).

## Phase 1: consumers in pinned FLEXPART 11.1

Reference: FLEXPART `c70586c2b7f5258850705325881c61f557ea9bd8`. Every use of
the half-level coefficients `akm`/`bkm` and of `phconv`/`dpr` was traced.

| Consumer | Location | What it reads | Category for ICON |
| --- | --- | --- | --- |
| Convection matrix (`calcmatrix`) | `conv_mod.f90:606,624-631,683` | ECMWF: `phconv = akm + bkm·ps`, native hybrid interfaces. `dpr` = layer Δp; layer mass `dpr/ga` | **1 – needs native interface pressure.** Blocked |
| `redist`, Emanuel `convect` | `conv_mod.f90:655-656,770-805,852,885-932,1300-1430` | `phconv`/`phconv_hpa`/`dpr` downstream: interface Tv, log-p displacement, subsidence, layer masses, `GZ` | **1.** Blocked |
| Convection, non-ECMWF branch | `conv_mod.f90:628-629` | `phconv = ½(pconv(k)+pconv(k−1))` for NCEP/GFS pressure-level input | **2 – FLEXPART-defined approximation.** Not admitted for ICON (see below) |
| `obukhov` | `getfields_mod.f90:1391-1460` | ECMWF: `plev = ½(akm(1)+akm(2)) + ½(bkm(1)+bkm(2))·ps`, i.e. the **lowest full-level** pressure | **3 – no interface pressure.** Provider `P(74)` |
| `richardson`, `calcpar`, plume | `getfields_mod.f90:1092,1333,1598`; `plume_mod.f90:367,674` | `akz + bkz·ps` (full levels) | **3.** Provider `P` |
| `pinmconv` | `verttransform_mod.f90:1437-1448` | `aknew = akz` (full levels, `windfields_mod.f90:862-863`); converts ECMWF `etadot·dp/deta` | **3.** Not an interface pressure; ICON `W` is #234 |
| ETA `wweta` conversion | `verttransform_mod.f90:449-466,2370-2382` | `dp/deta` from `akm`/`bkm` | **3.** Hybrid-eta builds only |
| Log-pressure interpolation | `interpol_mod.f90:337-387` (`log_interpol`, `readoptions_mod.f90:603`) | `akm`/`akz` pressures | **3.** Eta coordinates only; metre levels interpolate linearly |
| Hypsometric heights | `verttransform_mod.f90:1975-2051` | `akz + bkz·ps` | **3.** Rejected for ICON by #231 |
| GFS RH → q | `windfields_mod.f90:3362,3385` | `akm` = GFS pressure levels, `bkm = 0` (`:1366-1399`) | **3.** GFS only |
| #30 runtime `interface_pressure_pa` | `src/meteorology/vertical/runtime.rs`; [vertical-transform](../vertical-transform.md) | every interface | **1.** Surface only for ICON |

**The arithmetic mean is not an ICON reconstruction.** Pinned FLEXPART uses
the arithmetic mean only for NCEP/GFS pressure-level data. It defines no ICON
behaviour, because centre 78 is rejected. On ICON's stretched layers the mean
of two adjacent full levels sits at their mid-height, `(dz_upper − dz_lower)/4`
above the true interface. For the lowest layers (≈20 m below ≈44 m) this
inflates the lowest-layer Δp, and with it the layer mass, by up to **+32 %**
(evidence; analytical test in the Python suite).

**Convection never reads the top interface.** `set_conv_top`
(`conv_mod.f90:116-133`) stops at the first level below 50 hPa. Its index
counts FLEXPART's artificial surface level, so `calcmatrix` reads interfaces up
to the upper interface of the level just below. In every retained column
`P(1..3) < 50 hPa`. The FLEXPART-analogue cut therefore reads half levels 75
down to **2**. Half level 1 is needed only by the #30 runtime role (column
total), not by any pinned consumer.

## Phase 2: authoritative ICON definition

Source: `https://gitlab.dkrz.de/icon/icon-model`, tag `icon-2024.10-public`,
commit `a1324166fa60ec5bda5e838fdbfef4c19ae67899`. This is the same release as
#231. SHA-256 values are in the decision.

| What | Location | Content |
| --- | --- | --- |
| Pressure diagnosis | `src/atm_dyn_iconam/mo_nh_diagnose_pres_temp.f90:240-328` (`diag_pres`) | The comment says "the physics schemes actually need the air mass represented by a given model layer", so pressure is integrated hydrostatically |
| Surface | `:272-276` | `pres_sfc = p0ref·exp(cpd/rd·ln exner(nlev−2) + g/rd·(dz(nlev)/Tv(nlev) + dz(nlev−1)/Tv(nlev−1) + ½dz(nlev−2)/Tv(nlev−2)))`; `pres_ifc(nlev+1) = pres_sfc` |
| Interfaces | `:296-297` | `pres_ifc(k) = pres_ifc(k+1)·exp(−g/rd·dz(k)/Tv(k))`, for k = nlev … 1. This includes the top `pres_ifc(1)` |
| Full levels | `:300-301` | `pres(k) = sqrt(pres_ifc(k)·pres_ifc(k+1))` |
| Layer Δp | `:304-305` | `dpres_mc(k) = pres_ifc(k+1) − pres_ifc(k)` |
| Virtual temperature | `diag_temp`, `:339-378`; `src/configure_model/mo_advection_config.f90:612-625` | `T = Tv/(1 + vtmpc1·qv − qsum)`, where `qsum` sums **all** hydrometeor condensates (water loading) |
| Output variables | `mo_nonhydro_state.f90:2332-2341,2415-2445` | `pres_sfc`, `pres` and `pres_ifc` are output variables, all GRIB2 0/3/0 |
| Output diagnosis | `mo_nh_stepping.f90:3401-3406` (`diag_for_output_dyn`) | `diagnose_pres_temp(opt_calc_pres)`, i.e. `diag_pres`, runs before output |
| DWD names | `run/dict.output.dwd:17-18,39` | `HHL = z_ifc`, `P = pres`, `PS = pres_sfc`. **No shortName for `pres_ifc`** |
| Constants | `src/shared/mo_physical_constants.f90:96,108,121,148` | `g = 9.80665`, `rd = 287.04`, `rv = 461.51` |

`dz(k) = HHL(k) − HHL(k+1)` is `ddqz_z_full`. Model state, diagnosis and
product therefore differ as follows:

- The prognostic state is `exner`/`theta_v`/`rho`.
- `P`, `PS` and the never-published `pres_ifc` are hydrostatic diagnostics of
  that state.
- The open-data product interpolates every field separately from the native
  triangular grid to the 0.0625° grid, then packs it into 16-bit GRIB2.

**Version stability.** In `diag_pres` of the newest public tag,
`icon-2026.10-public` (`7de85335`), only OpenACC directives, an `lacc`
argument and whitespace differ. Every numerical statement is identical. The
DWD operational ICON-EU build and its remap configuration are not public.
Whether the product preserves the identities is therefore tested on the data
below, not assumed.

### Identities implied by the ICON definition

Indices are top-down and 1-based. Full level k lies between half levels k and
k+1, with `Tv(k) = T(k)(1 + vtmpc1·QV(k) − qsum(k))`.

- **Half-layer from below:** `pres_ifc(k) = P(k)·exp(−g·dz(k) / (2·rd·Tv(k)))`.
  This follows from the interface and full-level relations.
- **Half-layer from above:** `pres_ifc(k+1) = P(k)·exp(+g·dz(k) / (2·rd·Tv(k)))`.
- **Geometric-mean inverse:** `pres_ifc(k) = P(k)² / pres_ifc(k+1)`, starting
  from `PS`.
- **Self-consistency, which uses no `PS` and no candidate:** each interior
  interface has one estimate from above and one from below, and natively they
  agree exactly.

## Phase 3/4: candidates and numerical evidence

Data: the seven complete columns retained by #231 (2026-11-03 00 UTC,
pinned `decoded-evidence.json`). It covers the subtropical Atlantic, Central
Europe, the Dead Sea and four Caucasus/Black Sea columns, including the worst
#231 outliers. `FLEXPART_DATA_ROOT/ICON-EU`
holds no ICON-EU dataset, and the cycle has left DWD's rolling window. No
download was made, so no full-field recomputation was possible. GRIB2 packing
steps come from the decoded message metadata:

- `P`: 2⁻⁷ … 1 Pa per level;
- `PS`: 1 Pa;
- `T`: ≤ 2⁻¹⁰ K;
- `HHL`: ≤ 0.125 m.

Candidates, all evaluated at the true `HHL` half levels:

| Id | Formula | Basis |
| --- | --- | --- |
| `arithmetic_mean_adjacent_p` | `½(P(k−1)+P(k))` | FLEXPART GFS branch |
| `geometric_mean_adjacent_p` | `sqrt(P(k−1)P(k))` | — |
| `log_p_linear_in_height` | ln P linear in z between full levels (extrapolated at the top and bottom) | — |
| `icon_half_layer_from_below` / `_from_above` | identities above; Tv from T, QV | ICON `diag_pres` |
| `icon_integration_from_ps_tv_from_t_qv` | integrate `diag_pres` from `PS` | ICON `diag_pres` |
| `icon_geometric_mean_inverse_from_ps` | `P(k)²/p(k+1)` from `PS` | ICON `diag_pres` (algebraic inverse) |

No candidate is used as the reference for another. Pairwise differences are
reported as spreads.

### Native identity on the published product

The residual is from-above minus from-below. The bound is the first-order
effect of half a packing step in `P`, `T`, `QV` and `HHL`.

| Column | HSURF (m) | Within bound | max \|residual\| (Pa) | ICON-relation envelope (Pa) | Top envelope (Pa) |
| --- | --- | --- | --- | --- | --- |
| FLEXPART init (29.5 N 23.5 W) | 0 | 100 % | 0.66 | 1.3 | 0.22 |
| 50 N 10 E | 272 | 100 % | 0.84 | 2.1 | 0.07 |
| steepest gradient (41.1 N 47.7 E) | 1 944 | 92 % | 1.6 | 6.2 | 0.67 |
| worst lowest-level (Black Sea coast, 41.4 N 41.3 E) | 0 | 68 % | 12.9 | 37.1 | 1.3 |
| max terrain (Elbrus, 43.3 N 42.4 E) | 3 802 | 48 % | 4.7 | 45.8 | 4.35 |
| hypsometric outlier (Caucasus, 43.0 N 43.5 E) | 3 377 | 32 % | 111.8 | 242.1 | 3.7 |
| min terrain (Dead Sea, 31.4 N 35.4 E) | −414 | 22 % | 3.7 | 29.0 | 2.3 |

- **Over smooth terrain the published `P` behaves as ICON `diag_pres` output to
  packing precision.** In both benign columns, every interior interface
  satisfies the identity, at relative residuals of order 1e-6. Together with
  the dictionary entry `P = pres`, this supports `P` being the hydrostatic
  geometric-mean diagnosis rather than the nonhydrostatic
  `p0ref·exner^(cpd/rd)`.
- **Overall, 337 of 511 interior samples lie within the bound.** By height
  band:
  - flat levels 2–13: 64/84 (max 0.64 Pa);
  - 14–50: 165/259 (max 4.7 Pa);
  - 51–74: 108/168 (max 111.8 Pa).
- **Missing condensate loading explains only part of the excess.** Omitting
  water loading makes `Tv(T, QV)` too warm, so it can only make the residual
  negative. Yet **85 of the 174** beyond-bound residuals are positive, and
  condensate cannot explain them at all. Of the negative ones, the equivalent
  condensate is typically plausible (median over all excess 0.39 g/kg). Eight
  would need more than 20 g/kg, and one needs 280 g/kg. That points to the
  regular-lat-lon remap mixing native columns over complex terrain, where the
  non-linear relations no longer hold.
- **Surface:** `P(74)·exp(g·dz(74)/(2·rd·Tv(74))) − PS` ranges from −4.39 to
  +0.63 Pa. Six of seven columns are within the bound. This is consistency
  only.

### Candidate spreads (all 7 columns)

| Pair | Interface spread (Pa), min / p50 / max | Lowest-layer Δp, relative max |
| --- | --- | --- |
| arithmetic − half-layer-from-below | −79.9 / −0.97 / 10.5 | **+32.2 %** |
| geometric − half-layer-from-below | −80.1 / −6.9 / 0.8 | +32.3 % |
| log-p-linear − half-layer-from-below | −56.3 / −1.05 / 8.6 | 1.4 % |
| half-layer below − above | −16.4 / 0.01 / 111.8 | 4.5 % |
| integration − inverse | −29.0 / −0.05 / 242.1 | 3.5 % (56 % in some layer) |

- All candidates are positive and strictly monotone. They also interleave with
  the published `P` in every column, so these checks do not discriminate.
- The inverse propagates packing error with alternating sign. Its worst-case
  first-order bound reaches 13.9 Pa. Its difference from the integration
  changes sign 28 and 55 times in the two smooth columns, which is the zigzag
  signature.
- The integration from `PS` is well conditioned, but it accumulates every
  remap and condensate inconsistency over the column.
- At the top, the four candidates that define half level 1 agree within
  4.35 Pa (0.13 %). Agreement is not evidence of correctness.

## Phase 5: decision

A proven transformation needs an authoritative formula, complete inputs and a
demonstrated validity domain. For the interior and the top:

1. **The formula exists** (ICON `diag_pres`). Its **inputs are incomplete**:
   `Tv` needs `QR`, `QS` and `QG` on model levels, which DWD does not publish.
   Only `QC`/`QI` are on levels, and `TQR`/`TQS` are column integrals.
2. **The published fields over-determine each interface inconsistently.** In
   complex terrain the from-above and from-below estimates disagree by up to
   112 Pa. Neither packing nor condensate explains it: half of the excess
   residuals have the sign condensate cannot produce. Which one
   is "native" is undetermined.
3. Every ICON-consistent reconstruction then becomes an **unvalidated choice**.
   Integration from `PS`, the inverse, one-sided half layers or their average
   spread up to 242 Pa and 56 % in layer Δp. Validating such a choice needs an
   independent `pres_ifc`.
4. The **arithmetic/geometric means** carry a systematic +32 % lowest-layer
   mass bias on ICON's stretched grid, and FLEXPART defines them only for GFS.
5. **Top:** the only local relation (from below) has no cross-check at half
   level 1. In the flat levels 2–13 the identity already fails packing
   precision in 3 of 7 columns, and it needs `Tv(1)` with unpublished
   condensate. Seven deliberately extreme columns cannot define a validity
   domain.

**Verdicts:**

- surface: `SUPPORTED_AS_IS` (`PS`, #231 semantics unchanged);
- interior: `UNSUPPORTED`;
- top: `UNSUPPORTED`.

Pressure at the top interface must never be set to zero: ICON's value is
≈3.4–3.6 kPa.

| Consumer | ICON status |
| --- | --- |
| Convection (`phconv`, `dpr`, `redist`, Emanuel) | Blocked: needs interfaces 2–74 |
| Convection arithmetic branch | Not admitted |
| `obukhov`, `richardson`/`calcpar`, plume | Full-level `P`, supported (#231) |
| `pinmconv`, eta, log-interpolation, GFS paths | Not applicable to ICON |
| #30 `interface_pressure_pa` | Surface only; interior/top fail closed |

## Missing provider data

| Field | Closes | Public? |
| --- | --- | --- |
| `pres_ifc`, GRIB2 0/3/0 on generalVertical 150, half levels 1–75. Same run, valid time and remap as `P`/`PS`/`HHL` | Interior and top directly. It is a registered ICON output variable but has no DWD shortName | No. The DWD open-data listing `weather/nwp/v1/m/icon-eu/p/` was checked on 2026-12-15 |
| `QR`, `QS`, `QG` on model levels | The condensate gap in `Tv`; not the remap inconsistency | No |
| Full-field or multi-cycle evidence, or native-grid ICON-EU `P`/`PS` | A validity domain for any future rule | No native grid; regular-lat-lon cycles are rolling |

A `pres_ifc` export would close the evidence gap, provided it is remapped
exactly like the other fields. A re-decision would then compare it against the
identities above on the full field, before any consumer adopts it.

The #231 base URL `opendata.dwd.de/weather/nwp/icon-eu/grib` returned 404 on
2026-12-15, because DWD now serves a `v1` layout. That affects future fetches
with `scripts/provider/icon_eu_fetch.py`; it is outside this decision.

## Phase 6: handoff

- **#243:** implement interior and top interface pressure as a **permanent**
  typed fail-closed path for this provider product, not a placeholder awaiting
  #242. The surface interface is `PS`. The dense runtime
  `interface_pressure_pa` vector cannot be filled for ICON, so #243 owns how
  the runtime rejects or flags it. No candidate formula from this note may be
  used.
- **Convection integration (later):** must stay blocked for ICON until a
  provider supplies `pres_ifc` and a new decision admits it. Neither the
  FLEXPART GFS arithmetic branch nor any candidate here may be substituted.
  Pinned FLEXPART offers no ICON oracle; such a run could be validated only
  against a new ICON-specific reference.
- **Other consumers:** these need only full-level `P` and are unaffected.
- **Follow-up issue:** none opened. What remains is a data dependency, not an
  implementation step.

## Reproduction

Run from the repository root. Nothing is downloaded.

```bash
python -I scripts/provider/icon_eu_interface_pressure_242.py analyze
```

```bash
python -I scripts/provider/icon_eu_interface_pressure_242.py check
```

```bash
python -I scripts/provider/test_icon_eu_interface_pressure_242.py
```

```bash
cargo test --test icon_eu_interface_pressure_decision
```

- **`analyze`** verifies the pinned #231 evidence hash. It fails closed on:
  - shape drift;
  - non-monotone `HHL` or `P`;
  - `P(74) ≥ PS`;
  - `HHL(75) ≠ HSURF`;
  - missing packing metadata.

  It then writes the evidence deterministically.
- **`check`** regenerates the evidence. It requires equality with the
  committed file and with the decision's pinned hash.
- **The Python suite** covers:
  - analytical `diag_pres` columns, where every ICON relation recovers the
    native interfaces to 1e-12 and the top is positive;
  - the analytical stretched-layer bias of the adjacent means;
  - the sign and size of the condensate-loading signature;
  - the alternating error of the inverse;
  - the convection-cut mapping;
  - refusals for input, hash, packing and evidence drift.
- **The Rust lock**:
  - pins the decision digest and the evidence and source hashes, and the #231
    and FLEXPART pins;
  - checks the verdicts, references and consumer categories;
  - re-derives offline the identity residuals, the packing-bound counts, the
    candidate profiles, the envelopes, the lowest-layer bias and the
    convection-top finding.

ICON sources were read at the pinned commit. Each file is checksummed in the
decision. To re-verify a file, download its raw path at that commit and run
`sha256sum` on it.
