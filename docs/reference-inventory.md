# FLEXPART 11.2 reference migration inventory (#319)

This is the locked partition of existing scientific reference evidence for the
migration to FLEXPART 11.2 (#316). It is a migration work list, not an upstream
11.1/11.2 comparison and not evidence of parity. Evidence level: research/tooling.

- Machine-readable source of truth: [inventory v1](reference-inventory-v1.json).
- Lock and coverage check: [checker](../scripts/reference_inventory.py) with
  [negative regression tests](../scripts/test_reference_inventory.py).
- Reference identities resolve through the #317
  [selector](../scripts/oracle_reference.py) and
  [registry](../reference/flexpart-selection.json). The inventory stores
  versions, never duplicated SHAs, and refers to existing manifests instead
  of copying them.

## Basis

Scan base: `main` at `f918bad880ab427be88762abf6addf87ff91c45c` (2026-12-16),
including the merged #314, #302 and #318 work. The scan scope is every tracked file
under `fixtures/`, `reference/`, `oracle/`, `evaluation/`, `docs/research/`,
`docs/benchmarks/`, `tests/fixtures/` and every `scripts/**/*.f90` direct
routine probe: 515 files. The receipt is a SHA-256 over their index blob ids.

Parallel work was checked without being edited (`scan.parallel_branches_reviewed`):

- #318 (PR #331) merged during the scan. Its build and execution receipts
  (`fixtures/corpus/proofs/flexpart-11.2-execution-v1/`) form infrastructure entry
  `ORACLE-11-2-EXECUTION-RECEIPT`. They prove that 11.2 builds and executes;
  they are not a regenerated reference value. The updated
  `reference/flexpart-11.2.json` stays under `REF-PINS`.
- #292 (`docs/292-era5-preregistration-draft`) adds a draft M1 registration.
  On merge it becomes `REQUIRES_CONTRACT`, owned by #325.

## Rules enforced by the lock

`python scripts/reference_inventory.py` fails if any of these hold:

1. A tracked file in scope is unclassified, or two families or
   infrastructure entries claim it.
2. A declared artifact, producer or consumer is missing.
3. Code under `src/`, `tests/`, `scripts/`, `oracle/` or workflows references an
   artifact without being declared as a consumer of that family. A declared
   consumer that no longer references its family also fails. Readers that never
   spell the path are declared `via: indirect` against a reviewed
   `indirect_bindings` entry of the family: the quoted path segments, or the
   code that reads a manifest field. The checker resolves that field and
   requires it to name an artifact of the family. An undeclared file with the
   same code, or a binding without a declared consumer, fails.
4. A family names an unregistered version or a wrong commit. A family that
   claims the 11.2 target needs a #53 run-manifest receipt that passes
   `require_run_reference`. Without one, relabelling an 11.1 artifact as 11.2
   fails.
5. A `HISTORICAL_ONLY` family has an active consumer, an owner or a work
   package.
6. An active family lacks an owner (#320â€“#326), obligations, an active
   consumer or a stated reason for having none. Each active family must sit in
   exactly one work package of its owning ticket. `INDEPENDENT_REFERENCE_UNCHANGED`
   families name their pin and the FLEXPART consumer families their validity
   depends on. `REQUIRES_CONTRACT` and `BLOCKED` families name blockers.
   A `REGENERATED` family names its `REGENERATE` or `REQUIRES_CONTRACT`
   predecessor (same owner, different FLEXPART reference, #53 receipt). Its
   `planned_consumers` repeat active consumers of the predecessor, with the
   action their binding allows. Together, the successors of one predecessor
   plan each of its active consumers exactly once. `rebuild_on_target` is
   allowed only for a consumer that names a driver source of the predecessor
   and none of its outputs.
7. Code hard-codes a legacy pin commit without being declared.
8. The scan receipt is stale, or the generated block below differs from the JSON.

When a change touches a scope file, update the owning family, regenerate this
block with `python scripts/reference_inventory.py render`, and replace the
`scan` receipt with the output of `python scripts/reference_inventory.py receipt`.
Changing a classification still needs review against provenance: refreshing
the receipt alone never promotes an artifact.

Limits: consumer discovery matches artifact path spellings, unique file or
directory names, and per-family `match_tokens` such as case ids. A consumer
that assembles a path at run time from fragments can go undetected unless its
exact code is a reviewed `indirect_bindings` token. Such files stay listed when
they were declared by review. A file that only shares a name with a family and
reads none of its artifacts is not a consumer; narrow the `match_tokens` then.
The check proves coverage and identity, not scientific validity.

The #323 successor contract, patch and complete execution receipts are tracked
by STOCH-IDENTITY-050-V2 and CORPUS-REPEAT-009-V2 (#385). The historical 11.1 families and their
migration work list remain identifiable. See the [11.2 qualification and
handoff](oracle-stochastic-identity-11.2.md).

## Classification summary

| Classification | Families | Meaning |
| --- | --- | --- |
| REGENERATE | 40 | A versioned 11.2 successor is required; the 11.1 artifact stays immutable |
| INDEPENDENT_REFERENCE_UNCHANGED | 16 | flex_extract, provider or observation evidence; valid only while the listed FLEXPART consumer families keep their semantics |
| REQUIRES_CONTRACT | 5 | #211 GRIB2 CP units, #204 trajectory precision (11.2 successor decided by #375), stochastic identity (#49/#50), REPEAT-009 oracle cause, ETEX-MINI-013 seed admission (#362/#363) |
| ANALYTICAL_UNCHANGED | 3 | Synthetic meteorology/columns, analytical ledgers, synthetic oracle GRIB profile |
| BLOCKED | 2 | #212 RRINT=1/numpf=3 (no artifact), RESTART-010 |
| REGENERATED | 44 | 11.2 successors with #53 receipts and a planned #326 consumer handoff from #320, #322–#325, #332–#335 and #375 |
| HISTORICAL_ONLY | 3 | #314 candidate replay (superseded by #325), early benchmark result series, legacy benchmark reports |

Known distinctions:

- **#211 (CP units).** The flex_extract 7.1.2/ecCodes 2.24.2 encoding evidence
  stays pinned. The FLEXPART reader conversion (`windfields_mod` lines
  2145â€“2147 in 11.1) must be re-decided for 11.2. Until then, GRIB2 CP
  consumers fail closed.
- **#212 (RRINT/numpf=3).** This stays BLOCKED. It must be re-scoped to 11.2,
  and `numpf=3` stays rejected.
- **flex_extract/provider evidence** (`calc_etadot`, `darain`, GRIB packing,
  ICON-EU, IFS Open, ERA5 bytes and decodes) is not regenerated. Its validity
  is conditional on the named FLEXPART families, for example
  `MET-DARAIN-207` on `MET-PRECIP-MAP-202`.
- **Candidate comparisons** against 11.1 (`M1-DEV-*`, `M1-*-CMP`,
  `M1-PAIRED-288`, `M1-IEQ-291`) are active gates and are rerun by #325. They
  are never carried forward.
- **Hard-coded 11.1 revision constants** in Rust tests and sources are
  declared consumers, `via: revision_constant` where they cite no fixture
  path. They are rebound only when a family's regenerated fixture is adopted.
- **#322 scope.** No existing original-derived fixtures exist for
  Hanna/PBL, convection, release injection, decay or output kernels. Their
  only oracle evidence is the corpus (#324), so #322 has nothing to
  regenerate there and must not implement new physics.

## M1 slice (#320 first, then #325)

| Order | Package | Families | Starting points |
| --- | --- | --- | --- |
| 1 | 320-A | M1-CASE-277, M1-SOURCE-ERA5 | Successor case of `M1-ERA5-DET-277`; preflight `scripts/corpus/test_m1_oracle_preflight.py`; ERA5 bytes in `fixtures/etex/native-mini/` |
| 2 | 320-B | M1-ETAW-264, M1-READER-266, M1-INIT-272, M1-GEOM-293-ORIG, M1-WIND-294-ORIG, M1-ATTR-311, M1-PETT-270-ORIG | Probes `scripts/etex/{era5_reader,m1_geometry,m1_prepared_wind}_oracle.f90`, `scripts/interpolation/{shared_height_initializer,shared_height_attribution,era5_petterssen}_oracle.f90`, `scripts/etex/build_eta_w_geometry_oracle.sh` |
| 3 | 320-C | M1-TRAJ-280, M1-PETX-284-ORIG | `scripts/corpus/{stage,replay}_m1_wind_decision.*`, `scripts/corpus/replay_m1_petterssen_x.sh` and gdb tracers |
| 4 | 325-A | M1-DEV-270, M1-DEV-272, M1-DEV-281, M1-DEV-286, M1-GEOM-293-CMP, M1-WIND-294-CMP | Device tests `era5_forward_tests.rs`, `shared_height_era5_gpu.rs`, `petterssen_x_hardware.rs`; comparators `scripts/corpus/compare_m1_*.py` |
| 5 | 325-B | M1-PAIRED-288, M1-IEQ-291 | `scripts/corpus/replay_m1_paired_production.py`, `scripts/corpus/m1_resolved_inputs.py` |

Every #320 family runs on the merged #318 pristine 11.2 build receipt and the shared
ERA5 data in `FLEXPART_DATA_ROOT`. New outputs go into new versioned
directories and never overwrite the `-v1` evidence. Each family's exact
obligations, inputs, consumers and comparison policy are in the JSON.

## Child issues

#321 held 21 families at the #319 scan (its 11.2 successors are added as
`REGENERATED` families of the same packages), and #324-B completed original regeneration after #323 independently of the
rest of #324. Both were split into separately verifiable child issues: #332
(321-A), #333 (321-B), #334 (321-C) and #335 (324-B). The parent tickets track
completion. #321 package 321-D (provider-only consumer review) was done in the
ticket. The [versioned #321 index](meteorology-reference-11.2-v1.json) and its
[lock](../scripts/check_meteorology_reference_11_2.py) record the 11.2 status,
remaining blockers (#212, #357), the #346 GRIB2 CP `REJECT` and the #326 handoff of all #321 families
([summary](research/flexpart-11.2-meteorology-321.md#completion-status-and-handoff-to-326)).
#320, #322, #323 and #325 stay single tickets. Their packages are
either small or share one case identity or seed contract, so they are worked
in order inside the ticket.

## Original corpus handoff (#324)

The [versioned reference list](corpus-reference-11.2-v1.json) and [original-only execution handoff](corpus-reference-11.2.md) record the successor receipts and concrete blockers for the #324 families. The [#335 stochastic case admissions and original campaign](corpus-stochastic-11.2.md) cover the seven #324-B successors.

## Generated overview

<!-- BEGIN GENERATED: scripts/reference_inventory.py render -->

### Families

| Family | Kind | Origin | Classification | Owner / package |
| --- | --- | --- | --- | --- |
| M1-CASE-277 | input_definition | #277 | REGENERATE | #320 / 320-A |
| M1-CASE-277-V2 | input_definition | #320, #277 | REGENERATED | #320 / 320-A |
| M1-SOURCE-ERA5 | independent_provider | #237, #253, #263 | INDEPENDENT_REFERENCE_UNCHANGED | #320 / 320-A |
| M1-ETAW-264 | direct_routine_oracle | #264 | REGENERATE | #320 / 320-B |
| M1-ETAW-264-V2 | direct_routine_oracle | #320, #264 | REGENERATED | #320 / 320-B |
| M1-READER-266 | direct_routine_oracle | #266 | REGENERATE | #320 / 320-B |
| M1-READER-266-V2 | direct_routine_oracle | #320, #266 | REGENERATED | #320 / 320-B |
| M1-INIT-272 | direct_routine_oracle | #272 | REGENERATE | #320 / 320-B |
| M1-INIT-272-V2 | direct_routine_oracle | #320, #272 | REGENERATED | #320 / 320-B |
| M1-GEOM-293-ORIG | direct_routine_oracle | #293 | REGENERATE | #320 / 320-B |
| M1-GEOM-293-ORIG-V2 | direct_routine_oracle | #320, #293 | REGENERATED | #320 / 320-B |
| M1-WIND-294-ORIG | direct_routine_oracle | #294 | REGENERATE | #320 / 320-B |
| M1-WIND-294-ORIG-V2 | direct_routine_oracle | #320, #294 | REGENERATED | #320 / 320-B |
| M1-ATTR-311 | direct_routine_oracle | #311 | REGENERATE | #320 / 320-B |
| M1-ATTR-311-V2 | direct_routine_oracle | #320, #311 | REGENERATED | #320 / 320-B |
| M1-PETT-270-ORIG | direct_routine_oracle | #270 | REGENERATE | #320 / 320-B |
| M1-PETT-270-ORIG-V2 | direct_routine_oracle | #320, #270 | REGENERATED | #320 / 320-B |
| M1-TRAJ-280 | full_executable | #280 | REGENERATE | #320 / 320-C |
| M1-TRAJ-280-V2 | full_executable | #320, #280 | REGENERATED | #320 / 320-C |
| M1-PETX-284-ORIG | direct_routine_oracle | #284 | REGENERATE | #320 / 320-C |
| M1-PETX-284-ORIG-V2 | full_executable | #320, #284 | REGENERATED | #320 / 320-C |
| M1-DEV-270 | paired_candidate_evidence | #270 | REGENERATE | #325 / 325-A |
| M1-DEV-272 | paired_candidate_evidence | #272 | REGENERATE | #325 / 325-A |
| M1-DEV-281 | paired_candidate_evidence | #281 | REGENERATE | #325 / 325-A |
| M1-DEV-286 | paired_candidate_evidence | #286 | REGENERATE | #325 / 325-A |
| M1-PAIRED-288 | paired_candidate_evidence | #288 | REGENERATE | #325 / 325-B |
| M1-IEQ-291 | paired_candidate_evidence | #291 | REGENERATE | #325 / 325-B |
| M1-GEOM-293-CMP | paired_candidate_evidence | #293 | REGENERATE | #325 / 325-A |
| M1-WIND-294-CMP | paired_candidate_evidence | #294 | REGENERATE | #325 / 325-A |
| M1-FLP-314 | paired_candidate_evidence | #314 | HISTORICAL_ONLY | historical |
| MET-INTERP-071 | direct_routine_oracle | #71, #72, #74, #29, #30 | REGENERATE | #321 / 321-A |
| MET-INTERP-071-V2 | direct_routine_oracle | #332, #71, #72, #74, #29, #30 | REGENERATED | #321 / 321-A |
| MET-ACC-075 | generated_fixture | #75, #90 | REGENERATE | #321 / 321-A |
| MET-ACC-075-V2 | generated_fixture | #332, #75, #90 | REGENERATED | #321 / 321-A |
| MET-WPROD-080 | direct_routine_oracle | #80 | REGENERATE | #321 / 321-A |
| MET-WPROD-080-V2 | direct_routine_oracle | #332, #80 | REGENERATED | #321 / 321-A |
| MET-ERA5-OMEGA-257 | source_decision | #257, #237, #253 | REGENERATE | #321 / 321-A |
| MET-ERA5-OMEGA-257-V2 | source_decision | #332, #257, #237, #253 | REGENERATED | #321 / 321-A |
| MET-ERA5-NATIVE-237 | independent_provider | #237, #253 | INDEPENDENT_REFERENCE_UNCHANGED | #321 / 321-A |
| VERT-CALC-ETADOT | independent_flex_extract | #30, #81 | INDEPENDENT_REFERENCE_UNCHANGED | #321 / 321-A |
| MET-SHH-118 | direct_routine_oracle | #118 | REGENERATE | #321 / 321-B |
| MET-SHH-118-V2 | direct_routine_oracle | #333, #118 | REGENERATED | #321 / 321-B |
| MET-INTW-186 | direct_routine_oracle | #186 | REGENERATE | #321 / 321-B |
| MET-INTW-186-V2 | direct_routine_oracle | #333, #186 | REGENERATED | #321 / 321-B |
| MET-SFLUX-120 | direct_routine_oracle | #120 | REGENERATE | #321 / 321-B |
| MET-SFLUX-120-V2 | direct_routine_oracle | #333, #120 | REGENERATED | #321 / 321-B |
| MET-PRECIP-MAP-202 | source_decision | #202 | REGENERATE | #321 / 321-C |
| MET-PRECIP-MAP-202-V2 | source_decision | #334, #202 | REGENERATED | #321 / 321-C |
| MET-DARAIN-207 | independent_flex_extract | #207 | INDEPENDENT_REFERENCE_UNCHANGED | #321 / 321-C |
| MET-PRECIP-TIME-119 | direct_routine_oracle | #119, #219, #227 | REGENERATE | #321 / 321-C |
| MET-PRECIP-TIME-119-V2 | direct_routine_oracle | #334, #119, #219, #227 | REGENERATED | #321 / 321-C |
| MET-CP-211 | source_decision | #211 | REQUIRES_CONTRACT | #321 / 321-C |
| MET-CP-211-V2 | source_decision | #334, #211 | REGENERATED | #321 / 321-C |
| MET-RRINT-212 | source_decision | #212 | BLOCKED | #321 / 321-C |
| MET-GRIBPACK-216 | independent_provider | #216, #219 | INDEPENDENT_REFERENCE_UNCHANGED | #321 / 321-C |
| ICON-AUDIT-230 | independent_provider | #230 | INDEPENDENT_REFERENCE_UNCHANGED | #321 / 321-D |
| ICON-VERT-231 | independent_provider | #231 | INDEPENDENT_REFERENCE_UNCHANGED | #321 / 321-D |
| ICON-PRECIP-232 | independent_provider | #232 | INDEPENDENT_REFERENCE_UNCHANGED | #321 / 321-D |
| ICON-FLUX-233 | independent_provider | #233 | INDEPENDENT_REFERENCE_UNCHANGED | #321 / 321-D |
| ICON-W-234 | independent_provider | #234 | INDEPENDENT_REFERENCE_UNCHANGED | #321 / 321-D |
| ICON-PTIME-235 | independent_provider | #235 | INDEPENDENT_REFERENCE_UNCHANGED | #321 / 321-D |
| ICON-PIFC-242 | independent_provider | #242 | INDEPENDENT_REFERENCE_UNCHANGED | #321 / 321-D |
| ICON-FLUXPT-244 | independent_provider | #244 | INDEPENDENT_REFERENCE_UNCHANGED | #321 / 321-D |
| ICON-CDO-302 | independent_provider | #302 | INDEPENDENT_REFERENCE_UNCHANGED | #321 / 321-D |
| IFS-OPEN-238 | independent_provider | #238 | INDEPENDENT_REFERENCE_UNCHANGED | #321 / 321-D |
| MET-SYNTH-ANALYTICAL | analytical | #29, #30, #74 | ANALYTICAL_UNCHANGED | #326 / 326-A |
| PHYS-SETTLING-035 | direct_routine_oracle | #10, #35 | REGENERATE | #322 / 322-B |
| PHYS-TOP-180 | direct_routine_oracle | #180 | REGENERATE | #322 / 322-A |
| PHYS-TOP-213 | direct_routine_oracle | #213, #214 | REGENERATE | #322 / 322-A |
| PHYS-STOP-203 | source_decision | #203 | REGENERATE | #322 / 322-A |
| PHYS-PREC-204 | source_decision | #204 | REQUIRES_CONTRACT | #322 / 322-A |
| PHYS-LEDGER-038 | source_decision | #38 | REGENERATE | #322 / 322-C |
| PHYS-LEDGER-ANALYTICAL | analytical | #38 | ANALYTICAL_UNCHANGED | #326 / 326-B |
| PHYS-DEPO-INV-114 | source_decision | #114 | REGENERATE | #322 / 322-C |
| STOCH-IDENTITY-050 | source_decision | #49, #50 | REQUIRES_CONTRACT | #323 / 323-A |
| STOCH-IDENTITY-050-V2 | source_decision | #323, #49, #50 | REGENERATED | #323 / 323-A |
| CORPUS-REPEAT-009 | source_decision | #6, #49 | REQUIRES_CONTRACT | #323 / 323-A |
| CORPUS-REPEAT-009-V2 | source_decision | #323, #6, #49 | REGENERATED | #323 / 323-A |
| CORPUS-ADV-001 | full_executable | #6, #49, #51 | REGENERATE | #324 / 324-A |
| CORPUS-ADV-001-V2 | full_executable | #324, #6, #49, #51 | REGENERATED | #324 / 324-A |
| CORPUS-WIND-002-003 | full_executable | #6 | REGENERATE | #324 / 324-B |
| CORPUS-WIND-002-003-V2 | full_executable | #335, #6 | REGENERATED | #324 / 324-B |
| CORPUS-PBL-004-006 | full_executable | #6, #151 | REGENERATE | #324 / 324-B |
| CORPUS-PBL-004-006-V2 | full_executable | #335, #6, #151 | REGENERATED | #324 / 324-B |
| CORPUS-DEPO-007-008 | full_executable | #6, #33, #36 | REGENERATE | #324 / 324-B |
| CORPUS-DEPO-007-008-V2 | full_executable | #335, #6, #33, #36 | REGENERATED | #324 / 324-B |
| CORPUS-RESTART-010 | full_executable | #6 | BLOCKED | #324 / 324-D |
| CORPUS-MASS-PROOF | full_executable | #6, #51 | REGENERATE | #324 / 324-A |
| CORPUS-MASS-PROOF-V2 | full_executable | #324, #6, #51 | REGENERATED | #324 / 324-A |
| CORPUS-SPECIES | input_definition | #51 | REGENERATE | #324 / 324-A |
| CORPUS-SPECIES-V2 | input_definition | #324, #51 | REGENERATED | #324 / 324-A |
| CORPUS-SYNTH-GRIB | analytical | #51 | ANALYTICAL_UNCHANGED | #324 / 324-A |
| CORPUS-ETEX-MINI-013 | full_executable | #6, #52 | REQUIRES_CONTRACT | #324 / 324-C |
| ETEX-OBS | observational | #44 | INDEPENDENT_REFERENCE_UNCHANGED | #324 / 324-C |
| BENCH-EARLY-V2 | benchmark | #199, #225 | REGENERATE | #324 / 324-D |
| BENCH-EARLY-V2-FP112 | benchmark | #324, #199, #225 | REGENERATED | #324 / 324-D |
| BENCH-EARLY-HIST | benchmark | #199, #225 | HISTORICAL_ONLY | historical |
| BENCH-LEGACY-HIST | benchmark | #46, #116 | HISTORICAL_ONLY | historical |
| PHYS-SETTLING-035-V2 | direct_routine_oracle | #10, #35, #322 | REGENERATED | #322 / 322-B |
| PHYS-TOP-180-V3 | direct_routine_oracle | #180, #213, #214, #322 | REGENERATED | #322 / 322-A |
| PHYS-TOP-213-V3 | direct_routine_oracle | #180, #213, #214, #322 | REGENERATED | #322 / 322-A |
| PHYS-STOP-203-V2 | source_decision | #203, #322 | REGENERATED | #322 / 322-A |
| PHYS-PREC-204-V2 | source_decision | #204, #375 | REGENERATED | #322 / 322-A |
| PHYS-LEDGER-038-V2 | source_decision | #38, #322 | REGENERATED | #322 / 322-C |
| PHYS-DEPO-INV-114-V2 | source_decision | #114, #322 | REGENERATED | #322 / 322-C |
| M1-DEV-270-V2 | paired_candidate_evidence | #325, #270 | REGENERATED | #325 / 325-A |
| M1-DEV-272-V2 | paired_candidate_evidence | #325, #272 | REGENERATED | #325 / 325-A |
| M1-DEV-281-V2 | paired_candidate_evidence | #325, #281 | REGENERATED | #325 / 325-A |
| M1-DEV-286-V2 | paired_candidate_evidence | #325, #286 | REGENERATED | #325 / 325-A |
| M1-GEOM-293-CMP-V2 | paired_candidate_evidence | #325, #293 | REGENERATED | #325 / 325-A |
| M1-WIND-294-CMP-V2 | paired_candidate_evidence | #325, #294 | REGENERATED | #325 / 325-A |
| M1-PAIRED-288-V2 | paired_candidate_evidence | #325, #288 | REGENERATED | #325 / 325-B |
| M1-IEQ-291-V2 | paired_candidate_evidence | #325, #291 | REGENERATED | #325 / 325-B |

### Work lists

#### #320

- **320-A** (in ticket): M1 successor case, preflight and source admission. Families: M1-CASE-277, M1-SOURCE-ERA5, M1-CASE-277-V2.
- **320-B** (in ticket): M1 original reader, geometry and prepared-wind observations. Families: M1-ETAW-264, M1-READER-266, M1-INIT-272, M1-GEOM-293-ORIG, M1-WIND-294-ORIG, M1-ATTR-311, M1-PETT-270-ORIG, M1-READER-266-V2, M1-ETAW-264-V2, M1-INIT-272-V2, M1-GEOM-293-ORIG-V2, M1-WIND-294-ORIG-V2, M1-ATTR-311-V2, M1-PETT-270-ORIG-V2.
- **320-C** (in ticket): M1 full original trajectory and stage observations. Families: M1-TRAJ-280, M1-PETX-284-ORIG, M1-TRAJ-280-V2, M1-PETX-284-ORIG-V2.

#### #321

- **321-A** (child #332): Direct interpolation, accumulation and W routine oracles. Families: MET-INTERP-071, MET-ACC-075, MET-WPROD-080, MET-ERA5-OMEGA-257, MET-ERA5-NATIVE-237, VERT-CALC-ETADOT, MET-INTERP-071-V2, MET-ACC-075-V2, MET-WPROD-080-V2, MET-ERA5-OMEGA-257-V2.
- **321-B** (child #333): Shared-height, interior-W and surface-flux time oracles. Families: MET-SHH-118, MET-INTW-186, MET-SFLUX-120, MET-SHH-118-V2, MET-INTW-186-V2, MET-SFLUX-120-V2.
- **321-C** (child #334): Precipitation reader, member and time contracts. Families: MET-PRECIP-MAP-202, MET-DARAIN-207, MET-PRECIP-TIME-119, MET-CP-211, MET-RRINT-212, MET-GRIBPACK-216, MET-PRECIP-MAP-202-V2, MET-PRECIP-TIME-119-V2, MET-CP-211-V2.
- **321-D** (in ticket): Provider-only consumer-dependency review. Families: ICON-AUDIT-230, ICON-VERT-231, ICON-PRECIP-232, ICON-FLUX-233, ICON-W-234, ICON-PTIME-235, ICON-PIFC-242, ICON-FLUXPT-244, ICON-CDO-302, IFS-OPEN-238.

#### #322

- **322-A** (in ticket): Transport top boundary, settling-stop and precision contracts. Families: PHYS-TOP-180, PHYS-TOP-213, PHYS-STOP-203, PHYS-PREC-204, PHYS-TOP-180-V3, PHYS-TOP-213-V3, PHYS-STOP-203-V2, PHYS-PREC-204-V2.
- **322-B** (in ticket): Settling routine oracle. Families: PHYS-SETTLING-035, PHYS-SETTLING-035-V2.
- **322-C** (in ticket): Mass-ledger and deposition source crosswalks. Families: PHYS-LEDGER-038, PHYS-DEPO-INV-114, PHYS-LEDGER-038-V2, PHYS-DEPO-INV-114-V2.

#### #323

- **323-A** (in ticket): Stochastic identity and repeatability. Families: STOCH-IDENTITY-050, CORPUS-REPEAT-009, STOCH-IDENTITY-050-V2, CORPUS-REPEAT-009-V2.

#### #324

- **324-A** (in ticket): Deterministic corpus inputs and executable proofs. Families: CORPUS-ADV-001, CORPUS-MASS-PROOF, CORPUS-SPECIES, CORPUS-SYNTH-GRIB, CORPUS-ADV-001-V2, CORPUS-MASS-PROOF-V2, CORPUS-SPECIES-V2.
- **324-B** (child #335): Stochastic corpus cases after #323. Families: CORPUS-WIND-002-003, CORPUS-PBL-004-006, CORPUS-DEPO-007-008, CORPUS-WIND-002-003-V2, CORPUS-PBL-004-006-V2, CORPUS-DEPO-007-008-V2.
- **324-C** (in ticket): ETEX real-weather case and observations. Families: CORPUS-ETEX-MINI-013, ETEX-OBS.
- **324-D** (in ticket): Benchmark workload and blocked restart. Families: BENCH-EARLY-V2, BENCH-EARLY-V2-FP112, CORPUS-RESTART-010.

#### #325

- **325-A** (in ticket): M1 field-level GPU rebaseline. Families: M1-DEV-270, M1-DEV-272, M1-DEV-281, M1-DEV-286, M1-GEOM-293-CMP, M1-WIND-294-CMP, M1-DEV-270-V2, M1-DEV-272-V2, M1-DEV-281-V2, M1-DEV-286-V2, M1-GEOM-293-CMP-V2, M1-WIND-294-CMP-V2.
- **325-B** (in ticket): M1 paired trajectory and input-equivalence verdict. Families: M1-PAIRED-288, M1-IEQ-291, M1-PAIRED-288-V2, M1-IEQ-291-V2.

#### #326

- **326-A** (child #384): Analytical families kept separate in the regression campaign. Families: MET-SYNTH-ANALYTICAL.
- **326-B** (child #344): Physics regression and campaign ledger. Families: PHYS-LEDGER-ANALYTICAL.

<!-- END GENERATED -->
