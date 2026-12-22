# Impact of `resolute-eccodes-2.34.1` on the 11.2 references (#360)

Research and routing record. It changes no reference, tolerance, default or
production code. Sources: [matrix](matrix.json), [probe receipt](probes.json).

## Result

The modern environment leaves every admitted 11.2 reference scientifically
unchanged. No fixture has to be regenerated before the cutover.

| Decision | Families | Meaning here |
| --- | ---: | --- |
| `VERIFIED_UNCHANGED` | 45 | Reproduced in the modern images, or derived only from such families |
| `INDEPENDENT_UNCHANGED` | 17 | Provider, analytical or observation evidence |
| `REQUIRES_CONTRACT` | 1 | `CORPUS-ETEX-MINI-013` (#392, then #362 and #363) |
| `BLOCKED` | 2 | `MET-RRINT-212` (#212), `CORPUS-RESTART-010` (#364) |
| `REGENERATE` | 1 | `BENCH-EARLY-V2-FP112`: wall times only (#199), not needed for the cutover |

The other 47 of the 113 inventory families are superseded 11.1 references (44)
or historical records (3). They stay bound to 11.1 and get no modern successor.

## What was executed

[`probe_environment_impact.py`](../../scripts/probe_environment_impact.py) ran the
unchanged original recipes in the locked #358 and #359 images, offline, on
retained inputs. FLEXPART 11.2 and flex_extract 7.1.2 kept their pins. The run is
`Target/issue-360/run-1` in the shared data root. The receipt stores hashes only,
because an identical file needs no second copy.

| Probe | Compared with | Result |
| --- | --- | --- |
| M1 stages of #320: reader, columns, geometry, wind, initializer, attribution, Petterssen, trajectory and debugger trace | 221 retained files, decoded trajectory | byte-identical |
| MET-A, MET-B and rain routines, flex_extract member trace | 73 committed inputs and outputs | byte-identical |
| Settling and transport top | 5 committed outputs | byte-identical |
| Pristine corpus (8 cases), mass controls, benchmark workloads | #324, #335 and benchmark receipts | native binary output byte-identical |
| Seed instrument of #323: 7 cases, default, identities 1-10, four repeats | 105 qualified realizations | native binary output byte-identical; 5 invalid seeds rejected |
| Synthetic GRIB weather | Jammy cache | byte-identical |

Reused without repetition: the GRIB2 reader matrix of #357, the build and
`ADV-ANA-001` receipts of #358, and the `calc_etadot` and `deacc_fluxes` routes
of #359. That includes the six ERA5 analyses that feed M1.

**The only numerical difference.** In `partoutput_*_init.nc` the particle averages
`lon_av` and `lat_av` can differ by one float32 step, at most 3.8e-6 degrees. All
other NetCDF values are equal; the file attribute `history` differs. No
repository consumer reads these averages. This is a recorded fact, not a
tolerance: the checker rejects any other change.

## Answers to the specific questions

**M1 (#325).** All original bytes that the paired comparison consumes are
unchanged, and the candidate side does not use the reference environment. The
verdicts of #325 stay valid. No GPU run and no new pairing is needed.

**Seed instrument (#323).** Patch, contract and seed mapping hold. The patch
changes the same three build products. [#413](https://github.com/Grodahn/flexpart-gpu/issues/413)
explicitly admits the modern executable and its pristine parent. The runner
binds each registered `-FP112` case to the inherited base manifest and records
the actual environment in its #53 receipt. The [#413 receipt](../../fixtures/corpus/proofs/corpus-environment-413-v1/report.json)
covers 28 official runs and five rejections, with the same native equality and
recorded NetCDF differences as #360.

**EA GRIB2 output (#359).** The pristine 11.2 reader accepts it. `paramId` 228004
(`mean2t`) is mapped to 167 and stored as 2 m temperature. For all eight
analyses, the 21 observed fields are bit-identical to those of the GRIB1 files
before conversion, which carry 167. The parameters 27, 28 and 244 are ignored in
both editions. `RRINT 1` output stops with `set numpf=3`, the known limit of
#212, not a 228004 problem. Limit: the harness does not observe cloud water.

**CI.** All evidence of #357-#360 comes from one workstation.
[#414](https://github.com/Grodahn/flexpart-gpu/issues/414) adds a workflow that
pulls both modern digests and builds and runs the 11.2 original on GitHub Actions
([scope and limits](../reference-environment.md#execution-on-github-actions-414)).

**#356.** Not needed. #357 attributes the difference to ecCodes and its
definitions, and no probe here leaves a residual effect to isolate.

## Remaining work

The remaining follow-ups touch disjoint files and can run in parallel.

| Issue | Claim | Needed before | Main files |
| --- | --- | --- | --- |
| [#414](https://github.com/Grodahn/flexpart-gpu/issues/414) | Modern images and 11.2 original in CI | #361, #327 | one new workflow |
| [#415](https://github.com/Grodahn/flexpart-gpu/issues/415), done [below](#recipes-without-a-jammy-image-415) | M1 and MET-C recipes run without a Jammy image | archiving Jammy | the two recipes, observer image |

Existing owners keep #212, #362, #363, #364, #392 and #199. No further
regeneration issue is justified by the evidence.

## Handoff to #361

1. **Successor coverage.** Read `families` in the [matrix](matrix.json). For the
   45 unchanged families the committed files in `successor_paths` stay the
   reference, and the `evidence` pointer is their modern receipt. For the 17 independent families
   `basis` is the justification.
2. **Regression handoff.** No #326 row changes. No original byte that a
   candidate comparison consumes has changed, so no comparison is repeated.
   `ledger_package` and `consumers` link each family to the closed #326 ledger.
3. **Before approval.** The #413 admission is recorded in the matrix and
   `STOCH-IDENTITY-050-V2` is `VERIFIED_UNCHANGED`. Merge #414.
4. **GRIB2 classes for #346 and #32.** Accept only flex_extract 7.1.2 GRIB2
   written and read with ecCodes 2.34.1. Reject every other pair, as decided in
   the [#357 matrix](../../fixtures/accumulation/grib2-compatibility-matrix-v1.json).
   EA output with `RRINT 0` is covered by the reader probe, `RRINT 1` is not.
5. **Explicitly open.** #212, #364 and #392/#362/#363 stay blocked or undecided
   in both environments and are not migration regressions.
6. **After the cutover.** #327 changes the default. #415 is done, so no M1 or
   MET-C recipe needs the archived Jammy environment. The 11.1 compatibility is archived separately.

## Limits

- Original and producer evidence only. No GPU run and no parity or M1 verdict.
- The #360 probe ran the seed instrument in an isolated cache. The separate
  #413 official execution receipt supplies the admission evidence.
- Logs, compiler identities, build products and timings differ as expected and
  are not compared.
- The M1 observer image of this probe took GDB 12.1 from the Jammy observer. #415
  replaced it, so `--only m1` no longer builds. Rerun M1 with the recipe below.
- `era5-etex-native-v1.json` was extracted outside both reference images with
  ecCodes 2.48.0. Some of its hybrid coefficients differ from the GRIB `pv`
  values by up to 3e-4 Pa. Both reference images agree with each other, so
  this is not an environment effect.

## Recipes without a Jammy image (#415)

The original M1 (#320) and MET-C (#334) recipes run end to end in the locked
modern images. The [receipt](recipes-415.json) holds hashes only:

| Recipe | Compared with | Result |
| --- | --- | --- |
| M1, stages `probes reader trajectory fields` | the 221 files of [`probes.json`](probes.json), decoded trajectory | byte-identical |
| MET-C member mapping and time sampling | the committed #334 inputs and outputs | byte-identical |
| MET-C prepared files and CP reader | the three modern reader rows of the #357 matrix | byte-identical |

- **NetCDF.** The 12 M1 trajectory files differ from the retained #320 files exactly as
  in #360: the `history` attribute, and one file by one float32 step in `lat_av`.
- **ecCodes.** It is no package in these images. The
  [identity check](../../scripts/oracle_eccodes_identity.py) records
  `codes_info -v` and the hash of the library that every executable and Python
  load. A missing, foreign or second ecCodes stops the recipe.
- **Observer.** The [image](../../scripts/corpus/m1_reference_11_2_observer_resolute.Dockerfile)
  adds only GDB 17.1 from the Ubuntu snapshot of the environment. The tracers
  are unchanged.
- **Inputs.** M1 reuses the prepared #320 inputs. The published run manifest
  binds every file. The #211 tracer reads the definitions below
  `/usr/share/eccodes`, so the producer container links that path to the
  installed ecCodes.
- **Not run here.** The ecCodes 2.50.0 variant of #334 belongs to the Jammy
  reader decision and has no modern matrix row.
- Without `ORACLE_ENVIRONMENT` both recipes still write the Jammy records of
  #320 and #334. That branch goes away with the Jammy environment.

```bash
export ORACLE_ENVIRONMENT=resolute-eccodes-2.34.1
status=target/oracle-11.2/build-status-$ORACLE_ENVIRONMENT.json
python scripts/oracle_ci_images.py fortran --reference target \
  --environment "$ORACLE_ENVIRONMENT" --status-output "$status"
docker build --platform linux/amd64 --provenance=false --sbom=false -t flexpart-415-observer:resolute \
  -f scripts/corpus/m1_reference_11_2_observer_resolute.Dockerfile scripts/corpus
ORACLE_11_2_SOURCE="$FLEXPART_DATA_ROOT/Target/oracle-cache/sources/flexpart-11.2" \
RETAINED_INPUTS="$FLEXPART_DATA_ROOT/Target/issue-320/run-4/inputs" \
  bash scripts/corpus/m1_reference_11_2_run.sh "$FLEXPART_DATA_ROOT/Target/issue-415/NEW_RUN/m1"
bash scripts/precipitation/regenerate_met_c_11_2.sh "$status" \
  "$FLEXPART_DATA_ROOT/Target/issue-415/NEW_RUN/met-c" /path/to/flex_extract
python scripts/modern_recipe_receipt.py check
```

## Check and rerun

```bash
python scripts/check_environment_impact.py
python scripts/test_check_environment_impact.py
```

A rerun of the other groups needs Docker, `FLEXPART_DATA_ROOT`, both verified builds, a local
flex_extract clone and the local image `flexpart-gpu-cdo-302:2.6.5`. The full run takes about four minutes; `--only GROUP` selects
one group. `recipes` in the matrix names the group of each family.

```bash
FLEX_EXTRACT_GIT=/path/to/flex_extract \
  python scripts/probe_environment_impact.py run --output "$FLEXPART_DATA_ROOT/Target/issue-360/NEW_RUN"
python scripts/probe_environment_impact.py receipt --output "$FLEXPART_DATA_ROOT/Target/issue-360/NEW_RUN"
```

## Decisions per family

<!-- BEGIN GENERATED: scripts/check_environment_impact.py --write -->

| Family | Decision | Evidence | Owner | Consumers |
| --- | --- | --- | --- | --- |
| `M1-CASE-277-V2` | VERIFIED_UNCHANGED | `probes:/m1/files` | #361 | 14 |
| `M1-SOURCE-ERA5` | INDEPENDENT_UNCHANGED | `probes:/era5_native` | #361 | 21 |
| `M1-ETAW-264-V2` | VERIFIED_UNCHANGED | `probes:/m1/files`<br>`routes-359:calc_etadot.era5-analyses` | #361 | 5 |
| `M1-READER-266-V2` | VERIFIED_UNCHANGED | `probes:/m1/files`<br>`routes-359:deacc_fluxes.era5-rain` | #361 | 7 |
| `M1-INIT-272-V2` | VERIFIED_UNCHANGED | `probes:/m1/files` | #361 | 1 |
| `M1-GEOM-293-ORIG-V2` | VERIFIED_UNCHANGED | `probes:/m1/files` | #361 | 1 |
| `M1-WIND-294-ORIG-V2` | VERIFIED_UNCHANGED | `probes:/m1/files` | #361 | 1 |
| `M1-ATTR-311-V2` | VERIFIED_UNCHANGED | `probes:/m1/files` | #361 | 2 |
| `M1-PETT-270-ORIG-V2` | VERIFIED_UNCHANGED | `probes:/m1/files` | #361 | 3 |
| `M1-TRAJ-280-V2` | VERIFIED_UNCHANGED | `probes:/m1/files`<br>`probes:/m1/decoded_equal`<br>`probes:/m1/netcdf` | #361 | 5 |
| `M1-PETX-284-ORIG-V2` | VERIFIED_UNCHANGED | `probes:/m1/files`<br>`probes:/m1/decoded_equal`<br>`probes:/m1/netcdf` | #361 | 3 |
| `MET-INTERP-071-V2` | VERIFIED_UNCHANGED | `probes:/routines/met-a` | #361 | 27 |
| `MET-ACC-075-V2` | VERIFIED_UNCHANGED | via MET-INTERP-071-V2 | #361 | 3 |
| `MET-WPROD-080-V2` | VERIFIED_UNCHANGED | `probes:/routines/met-a` | #361 | 9 |
| `MET-ERA5-OMEGA-257-V2` | VERIFIED_UNCHANGED | `probes:/routines/met-a` | #361 | 2 |
| `MET-ERA5-NATIVE-237` | INDEPENDENT_UNCHANGED | `probes:/era5_native` | #361 | 11 |
| `VERT-CALC-ETADOT` | VERIFIED_UNCHANGED | `routes-359:calc_etadot.l137-columns`<br>`routes-359:calc_etadot.installation-example` | #361 | 1 |
| `MET-SHH-118-V2` | VERIFIED_UNCHANGED | `probes:/routines/met-b` | #361 | 13 |
| `MET-INTW-186-V2` | VERIFIED_UNCHANGED | `probes:/routines/met-b` | #361 | 7 |
| `MET-SFLUX-120-V2` | VERIFIED_UNCHANGED | `probes:/routines/met-b` | #361 | 4 |
| `MET-PRECIP-MAP-202-V2` | VERIFIED_UNCHANGED | `probes:/routines/met-c` | #361 | 4 |
| `MET-DARAIN-207` | VERIFIED_UNCHANGED | `routes-359:deacc_fluxes.rrint0-darain` | #361 | 8 |
| `MET-PRECIP-TIME-119-V2` | VERIFIED_UNCHANGED | `probes:/routines/met-c`<br>via MET-DARAIN-207 | #361 | 3 |
| `MET-CP-211-V2` | VERIFIED_UNCHANGED | `reader-357:/executions`<br>`grib2-matrix-357:/combinations` | #361 | 1 |
| `MET-RRINT-212` | BLOCKED | `probes:/ea_reader/rrint1` | #212 | 1 |
| `MET-GRIBPACK-216` | INDEPENDENT_UNCHANGED | `probes:/packing` | #361 | 5 |
| `ICON-AUDIT-230` | INDEPENDENT_UNCHANGED | dependency only | #361 | 10 |
| `ICON-VERT-231` | INDEPENDENT_UNCHANGED | dependency only | #361 | 6 |
| `ICON-PRECIP-232` | INDEPENDENT_UNCHANGED | dependency only | #361 | 1 |
| `ICON-FLUX-233` | INDEPENDENT_UNCHANGED | dependency only | #361 | 4 |
| `ICON-W-234` | INDEPENDENT_UNCHANGED | dependency only | #361 | 1 |
| `ICON-PTIME-235` | INDEPENDENT_UNCHANGED | dependency only | #361 | 1 |
| `ICON-PIFC-242` | INDEPENDENT_UNCHANGED | dependency only | #361 | 1 |
| `ICON-FLUXPT-244` | INDEPENDENT_UNCHANGED | dependency only | #361 | 2 |
| `ICON-CDO-302` | INDEPENDENT_UNCHANGED | dependency only | #361 | 3 |
| `IFS-OPEN-238` | INDEPENDENT_UNCHANGED | dependency only | #361 | 2 |
| `MET-SYNTH-ANALYTICAL` | INDEPENDENT_UNCHANGED | dependency only | #361 | 33 |
| `PHYS-LEDGER-ANALYTICAL` | INDEPENDENT_UNCHANGED | dependency only | #361 | 2 |
| `STOCH-IDENTITY-050-V2` | VERIFIED_UNCHANGED | `probes:/corpus/instrument`<br>`probes:/corpus/rejected_seed_values`<br>`admission-413:/runs`<br>`admission-413:/rejections` | #361 | 11 |
| `CORPUS-REPEAT-009-V2` | VERIFIED_UNCHANGED | `probes:/corpus/stochastic/WIND-UNI-002`<br>`probes:/runner/WIND-UNI-002`<br>`admission-413:/runs` | #361 | 13 |
| `CORPUS-ADV-001-V2` | VERIFIED_UNCHANGED | `probes:/corpus/deterministic/pristine`<br>`probes:/runner/ADV-ANA-001`<br>`admission-413:/runs` | #361 | 35 |
| `CORPUS-WIND-002-003-V2` | VERIFIED_UNCHANGED | `probes:/corpus/stochastic/WIND-UNI-002`<br>`probes:/corpus/stochastic/WIND-SHEAR-003`<br>`probes:/runner/WIND-UNI-002`<br>`probes:/runner/WIND-SHEAR-003`<br>`admission-413:/runs` | #361 | 30 |
| `CORPUS-PBL-004-006-V2` | VERIFIED_UNCHANGED | `probes:/corpus/stochastic/PBL-STABLE-004`<br>`probes:/corpus/stochastic/PBL-NEUTRAL-005`<br>`probes:/corpus/stochastic/PBL-UNSTABLE-006`<br>`probes:/runner/PBL-STABLE-004`<br>`probes:/runner/PBL-NEUTRAL-005`<br>`probes:/runner/PBL-UNSTABLE-006`<br>`admission-413:/runs` | #361 | 8 |
| `CORPUS-DEPO-007-008-V2` | VERIFIED_UNCHANGED | `probes:/corpus/stochastic/DRY-007`<br>`probes:/corpus/stochastic/WET-008`<br>`probes:/runner/DRY-007`<br>`probes:/runner/WET-008`<br>`admission-413:/runs` | #361 | 13 |
| `CORPUS-RESTART-010` | BLOCKED | dependency only | #364 | 5 |
| `CORPUS-MASS-PROOF-V2` | VERIFIED_UNCHANGED | `probes:/corpus/deterministic/mass-corrected`<br>`probes:/corpus/deterministic/mass-legacy` | #361 | 2 |
| `CORPUS-SPECIES-V2` | VERIFIED_UNCHANGED | `build-358:/identity/source`<br>`probes:/corpus/deterministic/pristine` | #361 | 3 |
| `CORPUS-SYNTH-GRIB` | INDEPENDENT_UNCHANGED | `probes:/weather` | #361 | 7 |
| `CORPUS-ETEX-MINI-013` | REQUIRES_CONTRACT | dependency only | #392 | 25 |
| `ETEX-OBS` | INDEPENDENT_UNCHANGED | dependency only | #361 | 4 |
| `BENCH-EARLY-V2-FP112` | REGENERATE | `probes:/corpus/deterministic/benchmark-100000`<br>`probes:/corpus/deterministic/benchmark-1000000` | #199 | 3 |
| `PHYS-SETTLING-035-V2` | VERIFIED_UNCHANGED | `probes:/routines/settling` | #361 | 4 |
| `PHYS-TOP-180-V3` | VERIFIED_UNCHANGED | `probes:/routines/top-boundary` | #361 | 3 |
| `PHYS-TOP-213-V3` | VERIFIED_UNCHANGED | `probes:/routines/top-boundary` | #361 | 3 |
| `PHYS-STOP-203-V2` | VERIFIED_UNCHANGED | `build-358:/identity/source`<br>via PHYS-TOP-180-V3<br>via PHYS-TOP-213-V3 | #361 | 1 |
| `PHYS-PREC-204-V2` | VERIFIED_UNCHANGED | via PHYS-TOP-180-V3<br>via PHYS-TOP-213-V3<br>via M1-TRAJ-280-V2 | #361 | 1 |
| `PHYS-LEDGER-038-V2` | VERIFIED_UNCHANGED | `build-358:/identity/source` | #361 | 1 |
| `PHYS-DEPO-INV-114-V2` | VERIFIED_UNCHANGED | `build-358:/identity/source` | #361 | 1 |
| `M1-DEV-270-V2` | VERIFIED_UNCHANGED | via M1-PETT-270-ORIG-V2 | #361 | 1 |
| `M1-DEV-272-V2` | VERIFIED_UNCHANGED | via M1-INIT-272-V2 | #361 | 3 |
| `M1-DEV-281-V2` | VERIFIED_UNCHANGED | via M1-TRAJ-280-V2 | #361 | 2 |
| `M1-DEV-286-V2` | VERIFIED_UNCHANGED | via M1-PETX-284-ORIG-V2 | #361 | 3 |
| `M1-GEOM-293-CMP-V2` | VERIFIED_UNCHANGED | via M1-GEOM-293-ORIG-V2 | #361 | 4 |
| `M1-WIND-294-CMP-V2` | VERIFIED_UNCHANGED | via M1-WIND-294-ORIG-V2 | #361 | 3 |
| `M1-PAIRED-288-V2` | VERIFIED_UNCHANGED | via M1-TRAJ-280-V2 | #361 | 6 |
| `M1-IEQ-291-V2` | VERIFIED_UNCHANGED | via M1-CASE-277-V2 | #361 | 2 |

<!-- END GENERATED -->
