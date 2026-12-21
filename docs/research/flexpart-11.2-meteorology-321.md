# FLEXPART 11.2 meteorology and interpolation references (#321)

Status of the #321 sub-epic: the inventoried #319 meteorology families are
regenerated from, or re-decided against, the unmodified FLEXPART 11.2 release.
This note holds the shared 11.1 → 11.2 source delta, the per-package
results, the completion status and the handoff to #326. The machine-readable
handoff is the [versioned #321 index](../meteorology-reference-11.2-v1.json).
Evidence level: original-routine fixtures and original-source analysis. **No GPU execution, no candidate comparison and no parity claim.**
Historical 11.1 artifacts stay byte-identical.

| Reference | Pin | Role |
| --- | --- | --- |
| FLEXPART 11.2 ([manifest](../../reference/flexpart-11.2.json)) | `d511c8cf8877a7fd1e57c48308706d0930687a62` | Normative migration target |
| FLEXPART 11.1 ([manifest](../../reference/flexpart-11.1.json)) | `c70586c2b7f5258850705325881c61f557ea9bd8` | Immutable historical reference |
| #318 build receipt ([receipt](../../fixtures/corpus/proofs/flexpart-11.2-execution-v1/build.json)) | cache key `922efdd4…b1d24e5` | Objects linked by every probe |

## How the references are produced

[`scripts/oracle_routine_probe.py`](../../scripts/oracle_routine_probe.py)
runs the existing routine launchers against the #318 objects:

1. `view` checks the explicit target selection, the pristine release
   checkout, the build receipt identity and the SHA-256 of every cached
   object and module. It clones the pinned commit byte-exactly into a new
   scratch directory and copies the verified objects into its `src/`. The
   upstream `.gitignore` ignores `*.o`/`*.mod`, so the view is a clean
   checkout at the pin. It also exports the repository as git would commit
   it (temporary index, no end-of-line conversion) and records the tree id,
   so in-container source hashes equal the committed blob bytes on any host.
2. `run` executes a launcher in the receipt's locked image with the view at
   `/workspace/flexpart`, the snapshot at `/workspace/flexpart-gpu` (both
   read-only) and the 11.2 single-thread OpenMP profile.
3. `freeze_family` copies selected raw outputs into a **new** versioned
   fixture directory (it refuses to overwrite) and writes `recipe.json`
   (routines, invocation, source and input blob ids, repository tree, build
   receipt hash) and a #53 `run_manifest.json`. The manifest's case identity
   is the recipe. Each manifest binds one probe executable. Its attribution
   is `PARTIAL` by construction: it records an oracle execution without a
   candidate, like the #318 qualification run.

The existing launchers and packers are reused byte-for-byte: historical
evidence binds their SHA-256 (for example `contract-v1.provenance.json` and
the #186/#118 research reports). Where a packer writes 11.1-specific labels,
a separate step rewrites only those labels for the successor.
[`relabel_met_a_11_2.py`](../../scripts/interpolation/relabel_met_a_11_2.py)
does this for the #71 contract: fixture and reference-manifest paths, the
retained real-column evidence paths and the release named in the scope prose.
It replaces a label only if it holds its exact historical value. The #30
provenance writer, which no evidence binds, names the release from the
reference manifest.

## 11.1 → 11.2 source delta relevant to the ECMWF `eta=no` path

Every hunk of `interpol_mod`, `verttransform_mod`, `windfields_mod`,
`getfields_mod`, `coord_ecmwf_mod`, `timemanager_mod` and `par_mod` was
mapped to its routine. GFS-only changes in `verttransform_gfs`/`readwind_gfs`
and the `eta=yes` routine `z_to_zeta` are outside the supported path.

| 11.2 location | Change | Exercised by existing #321 case inputs | Owner of the consequence |
| --- | --- | --- | --- |
| `interpol_mod.f90:134-176` (`find_grid_indices`, `find_grid_distances`) | Indices clamped to `[0, nx-1]`/`[0, ny-1]`, `ixp`/`jyp` clamped, `ddx`/`ddy` clamped to `[0, 1]` | No: all #71 cases sample interior or periodic points; goldens are identical. 321-B: the `ixp`/`jyp` clamp acts on 36 of 77 #120 surface-flux queries (last grid line, zero neighbour weight); raw output byte-identical | Out-of-domain sampling semantics: follow-up (#326 routing) |
| `interpol_mod.f90:191-201` (`find_time_vars`) | `memtime(1) = memtime(2)` gives `dt1 = 0`, `dt2 = 1`, `dtt = 1` instead of a division by zero | No: the temporal case has distinct memory times | Last-field temporal semantics: follow-up |
| `interpol_mod.f90:452-478` (`find_ngrid_*`) | Nest interior test divides the nest spacing by the mother spacing | No: no nested case exists | Nests are unsupported candidate input |
| `verttransform_mod.f90:663-670` (`verttransform_ecmwf_windfields`) | `drhodz` at the top level is copied after, not before, the interior gradients | Executed by the #118/#186 probes (321-B) but not observed: their records hold heights, U/V and W only; raw outputs byte-identical | #326: `drhodz` consumers (`src/wind/mod.rs`, `scripts/etex/prepare_gpu_meteo.py`; M1 production path #325) |
| `verttransform_mod.f90` (`verttransform_ecmwf_polar`) | `cc2gll` uses `southpolemap` for the south pole | No: regional, non-polar cases only | Polar handling is unsupported candidate input |
| `windfields_mod.f90:690-693` (`gridcheck_ecmwf`) | `nwz = nuvz + 1` always; 11.1 used `nwz = iwmax` unless the column was complete (upstream #83) | No: v1 inputs are full columns | Top-clipped ERA5 M1 input: #320 |
| `windfields_mod.f90:2296-2301` (`readwind_ecmwf`) | Top half-level W set to zero when `iwmax = nwz - 1` | Full columns behave as in 11.1 | #320 for top-clipped input |
| `windfields_mod.f90:4302-4401` (`grib2_to_grib1_param`) | GRIB2 identification shared by all ECMWF readers. LSP/CP matched by `paramId` 142/143 or WMO 0/1/9 and 0/1/10. SD matched by `paramId` 141 only | ERA5 omega: executed (321-A). CP: 321-C | 321-A, 321-C |
| `windfields_mod.f90:1877, 2107, 2170` (`readwind_ecmwf`) | `conversion_factor` removed: GRIB2 CP and SD are no longer divided by 1000 | Re-decided by 321-C | 321-C (#211) |
| `windfields_mod.f90:4213-4300` (`mark_precip_field`, `check_precip_fields`) | Precipitation `stepRange` must be 0 for `numpf = 1`. Both LSP and CP at step 0 are required, otherwise the reader stops. `lprecint = (numpf > 1)` | 321-C | 321-C (#212) |
| `getfields_mod.f90:1451` (`calcpar_nest`) | `karman` replaced by `vonkarman`; both 0.4 | Value-identical | None |
| `timemanager_mod.f90:598-599` | Mass-fraction check skipped only for domain filling | Not meteorology | #324 |

## 321-A results (#332)

Producer: [`regenerate_met_a_11_2.sh`](../../scripts/interpolation/regenerate_met_a_11_2.sh),
then [`freeze_met_a_11_2.py`](../../scripts/interpolation/freeze_met_a_11_2.py) and
[`derive_met_a_11_2.py`](../../scripts/interpolation/derive_met_a_11_2.py).
Integrity check: [`check_met_a_11_2.py`](../../scripts/interpolation/check_met_a_11_2.py);
negative controls: [`test_met_a_11_2.py`](../../scripts/interpolation/test_met_a_11_2.py).

```bash
build_status=target/oracle-11.2/build-status.json   # from oracle_release_build.py prepare
bash scripts/interpolation/regenerate_met_a_11_2.sh "$build_status" target/oracle-11.2/met-a-run-N
python scripts/interpolation/freeze_met_a_11_2.py target/oracle-11.2/met-a-run-N   # new fixtures only
python scripts/interpolation/derive_met_a_11_2.py
python scripts/interpolation/check_met_a_11_2.py && python scripts/interpolation/test_met_a_11_2.py
```

Freezing and deriving refuse existing destinations, so a rerun into the
committed fixtures fails instead of overwriting them.

| Family | 11.2 successor | Result |
| --- | --- | --- |
| `MET-INTERP-071` | [`contract-v2.json`](../../fixtures/interpolation/contract-v2.json) + [provenance](../../fixtures/interpolation/contract-v2.provenance.json), raw outputs and inputs in [`contract-v2/`](../../fixtures/interpolation/contract-v2/), #30 routine evidence in [`contract-v2/vertical-column/`](../../fixtures/interpolation/contract-v2/vertical-column/) | All eight case inputs and all goldens identical to v1. The #30 `verttransform_ecmwf_heights` outputs for the synthetic and the real ERA5/ETEX column are byte-identical to the v1 outputs, matched by their recorded SHA-256 |
| `MET-INTERP-071` temporal scenario | [`oracle-temporal-bilinear-v2-scenario.json`](../../fixtures/temporal/oracle-temporal-bilinear-v2-scenario.json) + [provenance](../../fixtures/temporal/oracle-temporal-bilinear-v2-scenario.provenance.json) | Derived from the 11.2 `temporal-bilinear` VALUEs and dts. No difference from the v1 scenario. The snapshot inputs are the unchanged v1 snapshots |
| `MET-ACC-075` | [`accumulation/contract-v2.json`](../../fixtures/accumulation/contract-v2.json) + [provenance](../../fixtures/accumulation/contract-v2.provenance.json) | Rate golden derived from the 11.2 `rain-layer-fields` golden, unchanged (LSP 159.75, CP 3.0 mm/h). The analytical interval/reset cases are copied. The only difference from v1 is `/oracle_source/fixture`, recorded in the sidecar |
| `MET-WPROD-080` | [`w-production-oracle-v2.json`](../../fixtures/interpolation/w-production-oracle-v2.json) + [run](../../fixtures/interpolation/w-production-oracle-v2/) | Pristine values, comparisons, verdict `not_equivalent` and maximum difference 0.057038949297 m/s are unchanged. The real-data obligation is still unavailable: the canonical fixture has no vertical motion |
| `MET-ERA5-OMEGA-257` | [`era5-etex-native-omega-v2.decision.json`](../../fixtures/meteorology/era5-etex-native-omega-v2.decision.json) + [dispatch run](../../fixtures/meteorology/era5-etex-native-omega-v2/) | Status unchanged: `REQUIRES_PREPROCESSING`. Executed `grib2_to_grib1_param`: ERA5 native omega 0/2/8 (`paramId` 135) → `is6 = -1` (ignored); etadot 0/2/32 and 0/128/77 → 135. Every cited line range is re-anchored to 11.2. The top-clipped half-level change is recorded as not exercised |
| `MET-ERA5-NATIVE-237`, `VERT-CALC-ETADOT` | unchanged (independent) | Valid: 11.2 still ignores native omega and consumes etadot through the unchanged dispatch and `kz1` staggering |

The derived-family conclusion depends on the case set. Neither v1 nor v2
exercises the new boundary clamps or the equal-memory-time guard. Their
consequences are recorded above for routing and are not inferred from these
fixtures.

Each successor is a `REGENERATED` family in [the inventory](../reference-inventory-v1.json)
with its own #53 receipt (`MET-INTERP-071-V2`, `MET-ACC-075-V2`,
`MET-WPROD-080-V2`, `MET-ERA5-OMEGA-257-V2`). Consumers keep their v1
bindings until the #326 campaign and the #327 cutover rebind them. The
handoff for #326 is the successor's `planned_consumers` list. The lock
requires the successors of one predecessor to plan each of its active
consumers exactly once:

- `rebind_artifact`: the consumer reads a regenerated output.
- `rebind_revision_constant`: the consumer hard-codes the 11.1 commit.
- `rebuild_on_target`: the consumer only builds a shared, unchanged driver
  source, such as the #202/#235 precipitation launchers or the M1 eta-W
  geometry build. Its own family regenerates its outputs. The lock rejects
  this action for a consumer that names a regenerated output.

| Successor | Planned consumers |
| --- | --- |
| `MET-INTERP-071-V2` | 27: 18 `rebind_artifact`, 1 `rebind_revision_constant` (`src/gpu/accumulation.rs`), 8 `rebuild_on_target` (including the #334 MET-C producers and the two #320 M1 drivers) |
| `MET-ACC-075-V2` | 3 `rebind_artifact` (accumulation and member-mapping tests) |
| `MET-WPROD-080-V2` | 9 `rebind_artifact` |
| `MET-ERA5-OMEGA-257-V2` | 2 `rebind_artifact` (`src/io/era5_etex/native.rs`, `tests/era5_etex_decoder.rs`) |

## 321-B results (#333)

Producer: [`regenerate_met_b_11_2.sh`](../../scripts/interpolation/regenerate_met_b_11_2.sh),
then [`freeze_met_b_11_2.py`](../../scripts/interpolation/freeze_met_b_11_2.py).
Integrity check: [`check_met_b_11_2.py`](../../scripts/interpolation/check_met_b_11_2.py);
negative controls: [`test_met_b_11_2.py`](../../scripts/interpolation/test_met_b_11_2.py),
also discovered by the existing `scripts/test_oracle_run_manifest.py` CI entry.

```bash
build_status=target/oracle-11.2/build-status.json   # from oracle_release_build.py prepare
bash scripts/interpolation/regenerate_met_b_11_2.sh "$build_status" target/oracle-11.2/met-b-run-N
python scripts/interpolation/freeze_met_b_11_2.py target/oracle-11.2/met-b-run-N \
  --legacy-checkout ../flexpart --flex-extract ../flex_extract   # new fixtures only
python scripts/interpolation/check_met_b_11_2.py && python scripts/interpolation/test_met_b_11_2.py
```

The original probes `shared_height_oracle.f90`, `interior_w_oracle.f90` and
`surface_flux_temporal_oracle.f90`, the #80 linking harness
`w_production_oracle.sh` and the v1 packers are unchanged; v1 evidence binds
their hashes. The 11.1 launchers rebuild FLEXPART with `makefile_gfortran`,
which 11.2 no longer ships. `regenerate_met_b_11_2.sh` replaces only that
step: it links the drivers against the receipt-verified #318 objects of a
`oracle_routine_probe.py` view. For interior W it also compiles the pristine
pinned source twice from scratch with the qualified profile (`src/makefile`,
the receipt's make arguments and effective flags), each in its own container
and scratch tree, and links the same driver against those objects. The
freeze re-decodes every raw output with the unchanged v1 decoders and audits
(`decode`, `investigate`, `audit`), compares every linked routine with the
pristine 11.1 source, and writes one oracle-only #53 manifest per probe
executable. A recipe whose driver, launcher, packer or input blob differs
from the committed file is rejected as stale.

| Family | 11.2 successor | Result |
| --- | --- | --- |
| `MET-SHH-118` | [`shared-height-v2/`](../../fixtures/interpolation/shared-height-v2/report.json) | Input and raw output byte-identical to v1; target heights, native/shared rows, all 9 query comparisons and the verdict `shared_grid_remapping_required_for_supported_route` unchanged |
| `MET-INTW-186` | [`interior-w-v2/`](../../fixtures/interpolation/interior-w-v2/report.json) + [reproducibility](../../fixtures/interpolation/interior-w-v2/reproducibility.json) | Input and raw output byte-identical to v1; all 15 queries per control and the verdict `independent_x_y_interior_correction_verified` unchanged. Both independent builds compile all 87 objects/modules byte-identical to the #318 receipt, link a byte-identical probe executable and reproduce the raw output exactly |
| `MET-SFLUX-120` | [`surface-flux-temporal-v2/`](../../fixtures/interpolation/surface-flux-temporal-v2/report.json) | Declared input equal to v1; raw output byte-identical; all 308 memory-slot records unchanged. Every cited 11.1 source block is text-identical in 11.2 and re-anchored (reader `windfields_mod.f90:2174-2209`, `sfcstress` 2371-2407, fallback 2411-2437, GRIB2 flux keys in `grib2_to_grib1_param` 4379-4386; `interpol_mod.f90` surface chain 702-742, hmix 1124-1163). The flex_extract pin and source hashes are unchanged |

Reached 11.2 routine changes, recorded per routine in each report
(`routine_crosswalk`, `semantic_changes`). No changed semantic alters a
321-B output:

| Routine | Probes | Active for the case | Consequence |
| --- | --- | --- | --- |
| `verttransform_ecmwf_windfields` (`drhodz(nz)` after the interior gradients) | #118, #186 | Executed, not observed (no `drhodz` output) | #326 routes it to the `drhodz` consumers |
| `find_grid_indices` (`ixp`/`jyp` clamp) | all | #120 only: 36 of 77 queries on the last grid line, zero neighbour weight | #326 (boundary/out-of-domain sampling) |
| `find_grid_distances` (`ddx`/`ddy` clamp) | all | No: every query lies inside the grid | #326 |
| `find_time_vars` (equal-memtime guard) | all | No: memory times always differ | #326 (last-field semantics) |
| `find_ngrid_sp` (nest test) | #118, #186 | No: `numbnests = 0` | Nests unsupported |

Each successor is a `REGENERATED` family (`MET-SHH-118-V2`,
`MET-INTW-186-V2`, `MET-SFLUX-120-V2`). Consumers keep their v1 bindings
until #326/#327 rebind them:

| Successor | Planned consumers |
| --- | --- |
| `MET-SHH-118-V2` | 13 `rebind_artifact`: the #185/#184 GPU checks (`check_shared_height_gpu.py`, `check_shared_height_query.py`, `tests/support/shared_height.rs`), `test_shared_height_oracle.py`, ICON-EU vertical (`scripts/provider/icon_eu_vertical_231.py`, `tests/icon_eu_vertical_geometry.rs`) and seven transport-top consumers (`scripts/transport/check_transport_top.py`, `top_boundary_oracle.sh`, `flagged_top_boundary_oracle.sh`, `verify_top_boundary_oracle.py`, `verify_flagged_top_boundary_oracle.py` and the #322 11.2 drivers `top_boundary_oracle_11_2.sh`, `regenerate_top_boundary_11_2.py`) |
| `MET-INTW-186-V2` | 6 `rebind_artifact` (`check_shared_height_vector.py` and `check_shared_height_w_gpu.py` (added by #377), `shared_height_oracle.sh`, `test_shared_advection_evidence.py`, `tests/shared_height_w_gpu.rs`, `tests/support/interior_w.rs`), 1 `rebuild_on_target` (`shared_advection_evidence.py` adapts the unchanged driver source) |
| `MET-SFLUX-120-V2` | 4 `rebind_artifact` (`check_surface_flux_temporal_gpu.py`, its test, `test_surface_flux_temporal_oracle.py`, `tests/surface_flux_temporal_gpu.rs`) |

Handoff details for #326:

- The transport-top consumers, including the #322 11.2 drivers, read only
  `shared-height-v1/input.txt`. `shared-height-v2/input.txt` has the same
  bytes, so rebinding changes the path, not the hashed input.
- The v2 reports keep every v1 scientific key unchanged (`native_rows`,
  `shared_rows`, `comparisons`, `scientific`, `records`, ...). The
  `provenance` block keeps `pinned_commit`, `checkout_clean`, `compiler` and
  `artifacts_sha256["input.txt"|"output.txt"]`. The probe executable hash
  moves from `artifacts_sha256["build/<executable>"]` to
  `provenance.executable_sha256` (equal to the run manifest's
  `oracle.executable_sha256`), because only committed files are listed.
- The 11.2 pin of a consumer comes from `reference/flexpart-11.2.json`; the
  reports carry `reference_version` and `pinned_commit`.

## 321-C results (#334)

Producer: [`regenerate_met_c_11_2.sh`](../../scripts/precipitation/regenerate_met_c_11_2.sh),
then [`freeze_met_c_11_2.py`](../../scripts/precipitation/freeze_met_c_11_2.py).
Integrity check: [`check_met_c_11_2.py`](../../scripts/precipitation/check_met_c_11_2.py);
negative controls: [`test_met_c_11_2.py`](../../scripts/precipitation/test_met_c_11_2.py).
Commands, anchors and the full CP decision are in
[the 321-C note](grib2-cp-units-11.2-334.md).

| Family | 11.2 successor | Result |
| --- | --- | --- |
| `MET-PRECIP-MAP-202` | [11.2 confirmation](../../fixtures/accumulation/precipitation-member-mapping-11.2-confirmation.json) + [evidence](../../fixtures/accumulation/precipitation-member-mapping-evidence-v2.json) | All six `interpol_rain` raw outputs byte-identical to 11.1; `numpf=1` member selection and `dt/3` arithmetic unchanged. The v1 verdict `INCOMPATIBLE` stays in force |
| `MET-PRECIP-TIME-119` | [`precipitation-temporal-v2.json`](../../fixtures/interpolation/precipitation-temporal-v2.json) | All 14 cases identical to v1 on the unchanged darain members; no changed time index, weight or member selection |
| `MET-CP-211` | [`grib2-cp-units-v2.json`](../../fixtures/accumulation/grib2-cp-units-v2.json) + [evidence](../../fixtures/accumulation/grib2-cp-units-evidence-v2.json) | 11.2 stores flex_extract 7.1.2 / ecCodes 2.24.2 GRIB2 CP at 1000 × mm/h: `INCORRECT_AS_PREPARED`; #346 decided `REJECT` ([admission](../../fixtures/accumulation/grib2-cp-units-admission-11.2-v1.json)). GRIB1 stays `ACCEPT`; the ecCodes 2.50.0 variant still stops the reader |
| `MET-RRINT-212` | none (BLOCKED) | Re-scoped to the 11.2 anchors: numpf=3 `interpol_rain` branch unchanged; new `mark_precip_field`/`check_precip_fields` stops |
| `MET-DARAIN-207`, `MET-GRIBPACK-216` | unchanged (independent) | Valid: producers re-executed byte-identically and their FLEXPART consumer semantics are confirmed unchanged |

The boundary clamps and the equal-memory-time guard in the delta table are
again not exercised by these case inputs.

| Successor | Planned consumers |
| --- | --- |
| `MET-PRECIP-MAP-202-V2` | 4 `rebind_artifact` |
| `MET-PRECIP-TIME-119-V2` | 3 `rebind_artifact` (the #219 auditor and the #119/#227 GPU tests; #326 GPU regression) |
| `MET-CP-211-V2` | 1 `rebind_artifact` (`tests/grib2_cp_units.rs`; the #32 admission is the #346 `REJECT`) |

## 321-D results (provider consumer review)

Package 321-D stays in this ticket. It re-reviews the FLEXPART consumer rows
that the ICON-EU and IFS Open provider decisions cite. Nothing is
re-retrieved, no oracle runs and no provider field is admitted. The provider
evidence stays pinned by its retrieval manifests and decision fixtures.

Method: every FLEXPART source anchor cited by the ten decisions (60 anchors)
was read from the git blobs of both pins and located in 11.2. The index stores
the 11.1 and 11.2 line spans, a SHA-256 of each block, a state and a
disposition. `python scripts/check_meteorology_reference_11_2.py
--flexpart-checkout ../flexpart` recomputes every block hash from the pinned
commits and only reads the checkout. The FLEXPART-side evidence per decision
is the 11.2 successor of the cited family (#332-#334).

| Family | Verdict | 11.2 finding |
| --- | --- | --- |
| `ICON-AUDIT-230` | CONFIRMED | `pinmconv` and the etadot 77 → 135 relabel are text-identical. The zeroed W level changed condition (see below). |
| `ICON-VERT-231` | CONFIRMED | `verttransform_ecmwf_heights`, `verttransform_init` and the `calcmatrix` `phconv`/`dpr` lines are text-identical |
| `ICON-PRECIP-232` | CONFIRMED | `get_gridfract` is unchanged and the GFS split rule is preserved. The ECMWF reader drops the GRIB2 CP divisor. No ÷1000 applies to the canonical ICON amounts, so the decision stands. |
| `ICON-FLUX-233` | CONFIRMED | The GRIB2 SHF/SR/EWSS/NSSS mapping moved unchanged into `grib2_to_grib1_param`. Point-value reading, the `ssr` clip, `obukhov` (`karman` → `vonkarman`, both 0.4) and the stress magnitude are unchanged. |
| `ICON-W-234` | CONFIRMED | Endpoint normalization and interface remapping are text-identical. Same W erratum as #230. |
| `ICON-PTIME-235` | CONFIRMED | `interpol_rain` sampling is text-identical. The only routine change is `stop` → `error stop`. The 11.1 legacy-sampler control stays 11.1 evidence. |
| `ICON-PIFC-242` | CONFIRMED | 11.2 still stops on an unknown GRIB centre, so it has no ICON reader either. Convection, `obukhov`, `calcpar`, `richardson` and the log-pressure path hold. Two `plume_mod` citations are not locatable. |
| `ICON-FLUXPT-244` | CONFIRMED | Point-value reading at `memtime` and the `ssr < 0` clip are text-identical |
| `ICON-CDO-302` | CONFIRMED | No FLEXPART anchor is cited. The decision is provider/CDO-only. |
| `IFS-OPEN-238` | CONFIRMED | Hybrid identities and height reconstruction are unchanged. 11.2 now identifies IFS Open CP (0/1/195) by `paramId` 143 and stores it without a divisor. The product has no LSP, so `check_precip_fields` stops the reader. The NO_GO fails closed. |

Recorded semantic changes and errata (none reopens a decision):

- **Zeroed W level** (`windfields_mod.f90:2470-2473` → `2296-2301`). 11.2 zeroes
  the top half level whenever etadot covers `nwz − 1` half levels, including
  top-clipped input (upstream #83). Erratum for #230 and #234: in both releases
  this index is the model top, because `kz1 = nlev_ec − k + 1` puts the surface
  at index 1. It is not the surface level. The decisions do not use the
  claim: ICON W is not an identity input, and #234 already records nonzero
  W at the ICON top.
- **GRIB2 identification** (`readwind_ecmwf` inline block → `grib2_to_grib1_param`
  `4302-4401`). CP is matched by `paramId` 143 and SD by `paramId` 141, with no
  divisor. This matches the `non-flex-extract-grib2` class (REJECT) of the
  MET-CP-211-V2 decision. Any future GRIB2 provider admission must target this
  identity. GRIB2 CP bound to 11.2 is excluded by the #346 `REJECT`; the other
  GRIB2 CP classes stay with #357.
- **Citation erratum** (#242). 11.1 `plume_mod.f90:367,674` hold no pressure
  expression, and the module references no `akz`/`bkz`/`akm`. The row's
  full-level pressure rule is carried by `calcpar`/`richardson`, which are
  text-identical.

The inventory now names the FLEXPART consumer families of #230 and #231, which
were empty, and adds `MET-CP-211` to #232 and #238. Their obligations point to
this review.

## Completion status and handoff to #326

The [versioned #321 index](../meteorology-reference-11.2-v1.json) lists all 35
#321 inventory families. The lock is
[`check_meteorology_reference_11_2.py`](../../scripts/check_meteorology_reference_11_2.py),
with negative controls in
[`test_check_meteorology_reference_11_2.py`](../../scripts/test_check_meteorology_reference_11_2.py).
CI discovers both through `scripts/test_oracle_run_manifest.py`. The lock binds
every family to the inventory. It checks the git blob of each 11.2 receipt,
fixture and independent pin and requires a #53 receipt bound to 11.2. It
compares the planned consumer counts per action with the inventory. It
requires the CP entry to repeat the merged #346 decision: outcome `REJECT`,
rejection code, #326 routing `EXCLUDE` and #357 as owner of the unresolved
GRIB2 CP classes.

| Status | Families |
| --- | --- |
| REGENERATED (10) | `MET-INTERP-071-V2`, `MET-ACC-075-V2`, `MET-WPROD-080-V2`, `MET-ERA5-OMEGA-257-V2`, `MET-SHH-118-V2`, `MET-INTW-186-V2`, `MET-SFLUX-120-V2`, `MET-PRECIP-MAP-202-V2`, `MET-PRECIP-TIME-119-V2`, `MET-CP-211-V2` |
| SUPERSEDED 11.1 predecessors (10) | immutable; consumers keep v1 bindings until #326/#327 rebind them |
| INDEPENDENT_UNCHANGED (14) | `MET-ERA5-NATIVE-237`, `VERT-CALC-ETADOT` (321-A), `MET-DARAIN-207`, `MET-GRIBPACK-216` (321-C) and the ten 321-D provider decisions |
| BLOCKED with owner | `MET-RRINT-212` (#212, numpf=3 stays rejected); `MET-CP-211` admission of any GRIB2 CP class other than the #346-rejected one (#357) |
| Decided | `MET-CP-211-V2`: #346 `REJECT` for `fe712-grib2-eccodes-2.24.2`; 11.2-bound runs accept only `fe712-grib1` CP |

Remaining blockers are owned outside #321 and fail closed:

- **#346** decided `REJECT` for flex_extract 7.1.2 / ecCodes 2.24.2 GRIB2 CP
  under 11.2 (merged in parallel; repeated here, not re-decided). #326
  excludes every GRIB2 CP class from 11.2 paired comparisons and reports such
  a comparison as excluded, never as passed.
- **#357** owns the other GRIB2 CP classes. They stay `UNRESOLVED` and are
  rejected.
- **#212** owns the 11.2 numpf=3 / RRINT=1 qualification. No artifact exists,
  and every consumer rejects numpf=3.
- **#354** owns a modern reference environment. This package used the
  existing #318 environment unchanged.

For #326, the index's `campaign_handoff` names the consumer rebinding, the
fail-closed routes and the reached but unobserved 11.2 semantics. They are the
`drhodz` top-level order, the boundary clamps, the equal-memtime guard, the
top-clipped W level (#320) and the GRIB2 identification change. The
`MET-INTERP-071-V2` and `MET-ACC-075-V2` integrity check
(`check_met_a_11_2.py`) compares the immutable v1 blobs with the inventory
scan commit, so it needs git history. CI uses a shallow checkout and does not
run it. Run it locally before #326 consumes those families. Evidence level:
original-routine fixtures and original-source review. No candidate is
compared and no parity is claimed.
