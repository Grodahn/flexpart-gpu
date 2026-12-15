# Resolved input-equivalence decision for M1-ERA5-DET-277 (#291)

The [resolved v1 report][resolved] gives **INPUT_EQUIVALENCE_NOT_DEMONSTRATED**.
The archived #288 pair establishes source identity, temporal coverage and
horizontal grid equivalence for this case. It supplies partial evidence for
both transformation chains, native vertical geometry and the declared
representation differences. The original #52 preflight is still the
declaration check. The new evaluation consumes hashes and observations of
the inputs already used by the frozen original and GPU runs.

## Evidence matrix

All seven fields previously had status `not_demonstrated` in the
[historical input audit][preflight]. The original revision is
`c70586c2b7f5258850705325881c61f557ea9bd8`. The [paired manifest][pair] and
[original manifest][original] identify the frozen original and trace runs
separately. The resolved report records the full SHA-256 values for the
consumed evidence and the #53 execution IDs. The #288 paired manifest
SHA-256 is `4d8734f02925ec635c78fc53fa1093eafb26c398f5c9c38fb0bad90faef61e0f`.

| #52 field | Old → resolved | Verified evidence and supported scope | Remaining proof |
| --- | --- | --- | --- |
| `meteorology.identity` | `not_demonstrated` → `equivalent` | `m1_era5_member_lineage:v1` connects the actual 21:00, 00:00 and 03:00 UTC `complete.grib` bytes in both execution records to #266's reader receipt. The per-member map rehashes the original envelope, `fort.15`, surface inputs, precipitation flux, decoded reader slots, #264 snapshot and motion, #270 enriched candidate snapshot and independent original U/V reader dump. The mapping retains the source-matched prepared 134 Pa pressure and interface 77 Pa/s motion; the archived pressure representation used in the GPU receipt is the same `fort.15`. Derived bytes retain separate identities. [#264 handoff][handoff] · [#266 reader evidence][reader] · [#270 production preparation][production] | Source identity covers the three admitted analyses and inputs for this frozen run. Transformation equivalence has its own fields below. |
| `meteorology.coverage` | `not_demonstrated` → `equivalent` | `m1_era5_analysis_brackets:v1` matches both original `AVAILABLE` files, the pristine run's instrumented buffer times, and the GPU's resident member/geometry IDs, sample times and weights. Four 900 s steps span 23:30–00:30. The 00:00 endpoint uses 21/00 with offsets 10800/0 s, and the 00:00 current uses 00/03 with offsets 0/10800 s. The last endpoint evaluates 00:30 on 00/03 and the GPU ledger closes at 3600 s. The candidate repeat repeats the same source and sampling observations. [Original trace][trace] · [GPU observations][device] | Covers the complete frozen window and terminal acquisition with no extrapolation. |
| `domain_grid` | `not_demonstrated` → `equivalent` | `m1_era5_scan_to_southwest:v1` reads each original reader grid header and the admitted GRIB scan metadata, compares all three staged canonical grids and the runtime initializer grid, and checks original mother-domain and observed GPU query-cell placement. The 65 × 41 grid begins at 8°W, 43°N with 0.25° increments. GRIB scan mode 0 starts at the northwest corner. Runtime indices are zero-based from the southwest, with source row `j` mapped to `40-j` and longitude normalized to −180°…180°. [#266 reader evidence][reader] · [GPU observations][device] | Covers this regional regular latitude/longitude grid and its observed cells. |
| `vertical_coordinate` | `not_demonstrated` → `not_demonstrated` | Three typed 137-center/138-interface inputs and the observed AGL/ASL and terrain datum identifiers are bound. Native order is top-down in the canonical pressure snapshot; FLEXPART's reader reverses native slots and the shared AGL target increases from ground. At the #272 first qualifying column (44,0) all 138 candidate target levels compare within the existing initializer policy (maximum absolute difference 0.00244140625 m). The original queries select the expected adjacent AGL target levels. #264's paired pressure, W and AGL/ASL geometry checks are limited to its ETEX and Pyrenees columns. [#264 geometry][geometry] · [#272 initializer][initializer] | Compare source-matched terrain and native AGL/ASL geometry on a declared sufficient support set for the frozen case. [#293][geometry-issue] |
| `meteorology.candidate_transformation` | `not_demonstrated` → `not_demonstrated` | The #264 native motion receipt and #288 normalization bind parameter 77 interface pressure velocity (positive toward increasing pressure), original surface pressure from parameter 134, and `omega_interface_flexpart11_pinmconv_v1` (upward geometric m/s). The runtime observes `shared_height_uvw_190` and `flexpart11_regional_interior_w_slope_v1` on those sources. #270 establishes actual production admission. #281 passes eight same-position queries, comprising 24 component comparisons. [#264 geometry][geometry] · [#270][production] · [#281 wind control][wind] | Paired candidate and original prepared U/V/W and geometric-W slope evidence over the support used by the sampled forcing. [#294][wind-issue] |
| `meteorology.oracle_transformation` | `not_demonstrated` → `not_demonstrated` | #266 decodes and checks original `readwind_ecmwf` slots and the ancillary inputs; #270 retains original U/V and height outputs. The pristine non-ETA #280 execution/trace identifies the original `verttransform_ecmwf`, current `adv_in_pbl` and ordinary endpoint handoffs. #281 covers its eight original positions under the existing velocity policy. [#266][reader] · [#280 decision][pbl] · [#281][wind] | Observe and compare the original prepared U/V/W and slope quantities on the same preregistered support as the candidate. A matching source or a limited same-point sample does not establish field-wide equivalence. [#294][wind-issue] |
| `representation_differences` | `not_demonstrated` → `not_demonstrated` | The frozen declaration is preserved. Its forcing limitation is narrowed by the three proved fields above. The original current branch uses PBL wind despite disabled stochastic turbulence; #280 identifies the common linear wind ingredients and #281 checks their combined effect at its original positions. Readbacks show the expected deterministic GPU operators and no ground crossing or stop in either path. Reflection versus clamp remains a conditional difference. #286 verifies the isolated stage-local X metric. Different binary32/binary64 placement and operation order remain distinct numerical questions. [#280][pbl] · [#281][wind] · [#286 X control][x] | Establish prepared forcing and account for branch ordering on the declared support in [#294][wind-issue]. Position precision and isolated X attribution belong to [#204][precision] and [#289][x-precision]. Missing trajectory/exit tolerances concern downstream scientific scoring, independently of source equivalence. |

The other #52 fields retain their existing contract. The verified original
options are checked by the canonical preflight. The candidate observation
additionally checks the 10 m AGL point release, passive AIRTRACER
`SPECIES_024`, 16 × 1 kg, disabled stochastic and loss operators, 900 s step,
run window and 1800 s particle checkpoint interval. Forward RELEASES mass
uses native kg. The preflight concentration-grid and averaging declarations
describe original options; the GPU observation concerns particle checkpoints.

The disposition is **BLOCKED** for scientific scoring. The historic #288
comparison is retained as a diagnostic, with the original 1.748 mm terminal
horizontal difference and its original trajectory verdict. The narrow
resolved audit uses #53 verification and keeps the new report outside the
sealed run manifest. [#108][binding] owns the generic audit/run binding.

## Offline reproduction

Use the retained #264 handoff, #270 staging and reader-probe directories, and
the #280 run root with `build/FLEXPART`, `frozen/` and `trace/` matching the
published hashes. Use Python with ecCodes and NumPy as for #266. The
`FLEXPART_DATA_ROOT` defaults use `Target/issue-266/{reader-review-4,vertical-replay,rain-review-4}`.
Explicit overrides are `--reader`, `--vertical-replay` and `--rain`.

```bash
python scripts/corpus/input_equivalence.py --case M1-ERA5-DET-277 \
  --m1-paired-dir fixtures/etex/m1-paired-production-v1 \
  --handoff "$HANDOFF" --members "$RUN_270/members" --reader-probe "$RUN_270/oracle" \
  --original-run "$RUN_280" --output target/issue-291/input-equivalence-resolved-v1.json
```

This command reuses the actual #288 archive and external raw inputs. It emits
the canonical schema v1 report with resolved evidence v1 and exits 2 for the
reproduced blocked verdict. Exit 3 indicates a verified input contradiction;
exit 4 indicates an integrity error, including missing raw prerequisites.
The default declaration-only audit retains its legacy interface. The normal
#288 replay also writes the resolved report after sealing its existing
manifest. Neither offline command execution nor replay admission scores a
trajectory.

[resolved]: ../../fixtures/etex/m1-resolved-input-equivalence-v1/report.json
[preflight]: ../../fixtures/etex/m1-paired-production-v1/input-equivalence.json
[pair]: ../../fixtures/etex/m1-paired-production-v1/run-manifest.json
[device]: ../../fixtures/etex/m1-paired-production-v1/device.json
[original]: ../../fixtures/etex/m1-wind-decision-v1/run-manifest.json
[trace]: ../../fixtures/etex/m1-wind-decision-v1/frozen-trace.txt
[handoff]: ../../fixtures/etex/eta-w-handoff-v1/handoff-manifest.json
[reader]: ../../fixtures/etex/reader-envelope-v1/comparison.json
[geometry]: ../../fixtures/etex/eta-w-handoff-v1/comparison.json
[production]: era5-petterssen-270.md
[initializer]: ../../fixtures/interpolation/shared-height-initializer-v1/hardware-report.json
[pbl]: m1-deterministic-wind-parity-280.md
[wind]: ../../fixtures/etex/m1-frozen-wind-281-v1/hardware-report.json
[x]: ../../fixtures/etex/m1-petterssen-x-v2/hardware-report.json
[geometry-issue]: https://github.com/Grodahn/flexpart-gpu/issues/293
[wind-issue]: https://github.com/Grodahn/flexpart-gpu/issues/294
[precision]: https://github.com/Grodahn/flexpart-gpu/issues/204
[x-precision]: https://github.com/Grodahn/flexpart-gpu/issues/289
[binding]: https://github.com/Grodahn/flexpart-gpu/issues/108
