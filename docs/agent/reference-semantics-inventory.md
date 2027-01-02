# Reference-semantics inventory (#490)

Finite worklist for epic #489: where local reference context or a small structural
alignment helps maintenance, and where the code should stay as it is. It is an index
of responsibilities, not a second description of the code. Domain ownership stays in
the [repository map](repo-map.md), scientific qualification in the linked contracts.

- Candidate baseline: `698eea9`. Reference: pristine FLEXPART 11.2 `d511c8cf`.
- Method: every row compares the candidate source with the named 11.2 routine. Nothing
  was executed, so no row is a parity claim. A difference listed here is a reading
  result, to be qualified by the owner named in the row.
- Existing 11.1 -> 11.2 traces reused:
  [physics](https://github.com/Grodahn/flexpart-gpu/blob/9634d1b08de0d4544953db4d21bc9520ac7339a1/docs/research/flexpart-11.2-physics-322.md),
  [meteorology](https://github.com/Grodahn/flexpart-gpu/blob/9634d1b08de0d4544953db4d21bc9520ac7339a1/docs/research/flexpart-11.2-meteorology-321.md).

Classes: **RETAIN** (good as is), **ANNOTATE** (category A), **REORGANIZE** (category B),
**DEFER** (blocked, owner named), **FOLLOW-UP** (science or architecture, own issue).

## State of the Fortran citations

99 of the Rust/WGSL sources cite a Fortran file. Citations that name a line range were
aligned mechanically between the two pinned source trees.

| Citation state against 11.2 | Not M1-bound | M1-bound |
| --- | ---: | ---: |
| File does not exist in 11.1 or 11.2 (10.x name) | 75 | 5 |
| Lines moved | 47 | 10 |
| Cited lines changed | 5 | 25 |
| Lines identical | 59 | 28 |
| File or routine only, resolvable | 40 | 5 |
| flex_extract | 4 | 0 |

1. **The largest defect is not 11.1 against 11.2.** 80 citations in 36 files use 10.x file
   names (`advance.f90`, `hanna.f90`, `get_wetscav.f90`, ...). No pinned tree contains
   them, so a reader cannot open them. The rule in
   [the reference environment](../reference-environment.md#source-citations) that an
   unversioned line means 11.1 does not hold for these.
2. "Moved" and "changed" assume an 11.1 origin. `src/output/*` and
   `src/gpu/meteorology/shared_wind.rs` already cite correct 11.2 lines and need nothing.

## Matrix

Line numbers are the start of the 11.2 routine. "Bound" means M1 source binding, see below.

| 11.2 routine | Candidate | Existing reference | Difference | Recommendation |
| --- | --- | --- | --- | --- |
| **Control** `timemanager_mod::timemanager` 16 | `simulation/timeloop.rs`, `timeloop/forward/{timestep,operators}.rs` | `timemanager.f90` (10.x), no order anchor | Original: `getfields`, wet deposition, release, convection, sampling, `advance`, dry deposition with decay (an old comment in the routine still puts wet deposition before the fields). Candidate: release, PBL, advection, turbulence, dry, wet, decay. Ledger runs reject active deposition and decay. | ANNOTATE `timeloop.rs`; `operators.rs` is bound. Order owned by #34/#37/#39 |
| **Advection** `advance_mod::{advance 38, petterssen_corr 664, update_xy 776, pushpartdown 871}` | `gpu/advection_resident.rs`, `advection_{predictor_query,corrector,step_guard,step_commit}.wgsl` | Precise, 11.1 label; file identical in 11.2 | Documented at the site and in [advection](../science/advection.md) | RETAIN; label with the next binding |
| Legacy advection | `physics/{advection,interpolation}.rs`, `advection.wgsl` | 10.x names | Not the production path | DEFER to #117/#132 |
| **Interpolation** `interpol_mod` 128-552 | `meteorology/{horizontal,vertical_sampling,temporal}.rs`, `gpu/{horizontal,vertical,temporal}.rs` and kernels | Precise, 11.1 lines | 11.2 clamps indices and guards equal memory times | ANNOTATE free files (anchors only), DEFER bound files |
| **Vertical** `verttransform_mod`, `windfields_mod` | `meteorology/vertical/*`, `gpu/shared_height*.rs` and kernels | Precise, 11.1 lines | `drhodz` index order changed in 11.2 (#321) | As above |
| **Precipitation** `interpol_mod::interpol_rain` 1214 | `gpu/precipitation_*.rs`, `accumulation.rs`, kernels | Precise, 11.1 lines | Documented | ANNOTATE (anchors only) |
| **Release** `initialise_mod::releaseparticles` 68, `readoptions_mod` | `release/{allocation,legacy,spec,injection}.rs`; `release/mod.rs` bound | Good, 11.1 lines | Release-instant rule documented | ANNOTATE (anchors only), DEFER `mod.rs` |
| **PBL** `getfields_mod::{calcpar 879, obukhov 1391, richardson 1459, scalev 1703}` | `pbl_diagnostics.wgsl`, `gpu/pbl.rs`, `io/pbl_params.rs`, `pbl/mod.rs` | 10.4 names, no lines | Flux sign, dry instead of virtual temperature, no excess-temperature iteration, fallback mixing height instead of Richardson on the GPU, floors; none stated at the site | ANNOTATE; science #62/#63/#113 |
| **PBL, canonical weather** `getfields_mod::{calcpar 879, obukhov 1391, richardson 1459}`, `interpol_mod::interpol_pbl` | `native_column.wgsl` + `pbl_derivation.wgsl`, `surface_stress_fill.wgsl`, `pbl_particle_sample.wgsl` | At the site, 11.2 lines | No orography excess | Added with M3 (#113, #667). The row above now covers host fields only |
| **Tropopause** search in `getfields_mod::calcpar` | `tropopause_height.wgsl` | At the site, 11.2 lines | Missing column is reported (#737) | Added with M3 (#651). Consumer: the row below |
| **Turbulence above the layer** `turbulence_mod::turbulence_above_pbl 187`, `advance_mod::adv_above_pbl 351` | `above_layer_turbulence.wgsl` (velocities, column), `above_layer_height.wgsl` (heights of both stages) | At the site, 11.2 lines | One step for each interval; none in the rest of an interval after an exit (#630) | Added with M3 (#643) |
| **Local steps of an interval** `advance_mod::advance 208-334`, `adv_in_pbl 499-656` | `diagnostic_local_steps.wgsl` (diagnostic arms only) | At the site and in [the trace](../research/timestep-local-steps-630.md), 11.2 lines | Production makes one step and moves with the pair before it (#630) | Diagnostic, removal #685 |
| **Turbulence** `turbulence_mod::{turbulence_pbl 24, hanna 265, hanna_short 525}` | `langevin_fused.wgsl` (production), `hanna_params.wgsl` + `langevin.wgsl` (validation, backward), `physics/{hanna,langevin}.rs` | 10.x names; two science documents contradict the code | See [pilot](#pilot-turbulence) | ANNOTATE + REORGANIZE: **pilot** |
| `turbulence_mod::{hanna1 386, turbulence_mesoscale 229}` | None | None | Not implemented | Science #63 |
| **CBL** `cbl_mod::{cbl 13, reinit_particle 237}` | `physics/cbl.rs`, `gpu/cbl.rs`, `cbl.wgsl` | 10.x names | Standalone, not composed | ANNOTATE status and names; science #63 |
| **Dry deposition** `drydepo_mod::{drydepo_probability 827, drydepo_massloss 324, getvdep 867, partdep 1236, getrb 1437}` | `dry_deposition.wgsl`, `gpu/deposition.rs`, `physics/deposition.rs` | 10.x names | One factor per step instead of accumulation over PBL substeps; `getrb` differs (Prandtl number 0.72, exponent 0.67, inverse meaning of `reldiff`) | ANNOTATE; science #36/#37 |
| **Wet deposition** `wetdepo_mod::{wetdepo 17, get_wetscav 204}` | `wet_deposition.wgsl`, `gpu/wet_deposition.rs`, `physics/wet_scavenging.rs` | 10.x names | **CPU rates are the 10.x scheme**, see below | ANNOTATE; science #33/#34 |
| **Settling** `settling_mod::get_settling` 93 | `settling_velocity.wgsl`, `gpu/settling.rs` | Complete local semantics | Documented | RETAIN: model for the convention |
| **Convection** `conv_mod::{convmix 138, calcmatrix 554, redist 711, CONVECT 1002}` | `physics/convection.rs`, `gpu/convection.rs`, `convective_mixing.wgsl` | 10.x names, simplification stated | Not an Emanuel port, not composed | ANNOTATE names and status; science #23-#25 |
| **Decay** `timemanager_mod` particle loop, `unc_mod::deposit_decay` 200 | `decay.wgsl`, `gpu/decay.rs`, `physics/species.rs` | Good | Documented | RETAIN; two moved anchors |
| **Particle state** `particle_mod`, `com_mod` | `particles/mod.rs` | 10.x lines | Layout owned by #162 | DEFER (bound) |
| **RNG** `random_mod` | Philox kernels | Correctly has no original counterpart | Deliberate | RETAIN |
| **Sampling** `output_mod::conccalc` 598 | `concentration_gridding.wgsl`, `gpu/gridding.rs` | 10.x names | Count and mass per host cell; no kernel, half weights or volume | ANNOTATE header only; #41 replaces it |
| **Output contract** `output_mod`, `binary_output_mod`, `outgrid_mod` | `output/*` | Exact 11.2 lines with a checker | Documented | RETAIN |
| Provider input `readwind`, `verttransform_mod` | `io/{netcdf_output,temporal}.rs` | 10.x names | Transitional | DEFER to #117/#132 |

### Findings that reading alone would not reveal

- **Wet scavenging rates.** `physics/wet_scavenging.rs` says "ported from `get_wetscav.f90`",
  but 11.1 and 11.2 differ from it: below-cloud aerosol follows Wang et al. (2014) there and
  Laakso/Kyrö here; `ratio_incloud` is 0.005 there (`par_mod.f90:85`) and 6.2 here; the
  precipitating fraction is 1 unless `lgridfraction` (`par_mod.f90:311`, false); the 0.01 mm/h
  threshold is also subtracted; mixed phase spans 250.16-273.16 K there and 253-273 K here.
  The coefficients are host-side and the production ledger rejects wet deposition, so no
  production result is affected today. #33 owns the decision.
- **Neutral `hanna_short` (resolved by #500).** The original stores `dsigwdz` before `sigw` is
  multiplied by `ust` (`turbulence_mod.f90:561-563`). The candidate now follows this and three
  related [substep points](../research/turbulence-substep-500.md).
- **Abandoned kernel labelled as production.** `particle_step.wgsl` (884 lines) calls itself
  the default production path. `gpu/mod.rs` records it as abandoned and no driver uses it.
  Removal belongs to #132; the label should be corrected now.
- **Vertical boundary operations (open, #62).** Inside the layer the candidate reflects as the
  original: the sign is carried (#640), and one reflection at the ground or at `h` follows the
  `mod(delz, h)` reduction (#641). The model top applies after the turbulence (#644). A particle
  above `h`, from the start of the step or after its mean displacement, leaves the layer and keeps its turbulent
  state (#642; owner of the rule: `turbulence_lane_inputs.wgsl`). Its turbulence there follows the original (#643). Classified and measured
  in the [#62 report](../research/pbl-vertical-boundaries-62.md); #62 owns the production change.
- `src/io/pbl_oracle.rs` and `tests/integration/pbl_vertical_parity.rs`, named in #62 and #63, do
  not exist at this baseline.

## Documentation

| Document | Finding | Recommendation |
| --- | --- | --- |
| [Turbulent diffusion](../science/turbulent-diffusion.md) | Neutral sigma_v wrong, above-PBL scheme does not exist, `hanna_short` misdescribed | Correct with the pilot |
| [Known limitations](../science/known-limitations.md) | Items 1 and 2 ask questions that 11.2 answers; item 5 predates per-species slots; item 8 describes the duplication | Correct with the owning slice |
| [Simulation flow](../science/simulation-flow.md) | 18.7 KB; repeats formulas owned by kernels and cites files that do not exist | Keep order and data flow, replace repeated formulas with owner links |
| [Deposition](../science/deposition.md) | Presents the 10.x scheme without a version | State version and owner |
| [GPU pipeline](../GPU_PIPELINE.md) | Two "11.1" interpolation labels | Correct labels |
| Decomposition records in `docs/agent/` | Historical evidence of completed work | RETAIN |

## Source bindings

The M1 registration (#292, #445, #446) binds sources by content hash. A comment changes
the hash. `scripts/corpus/test_m1_registration.py` fails when a bound file changes without
a reviewed entry, and probe sources may not change at all without new evidence.

- **No slice below edits a bound file.** Bound: all production advection, query,
  shared-height and ledger kernels, their `src/gpu` owners, `coords/mod.rs`,
  `particles/mod.rs`, `release/mod.rs`, `meteorology/temporal.rs`,
  `simulation/timeloop/{time,meteorology}.rs` and `forward/operators.rs`. The list is
  `sources` in `fixtures/etex/m1-registration-292-v1/binding.json`.
- `src/gpu/meteorology/m1_paired_production.rs` and `src/shaders/release_init.wgsl` are hashed
  by the M1 run manifest and by release receipts and are excluded too.
- Bound files hold 73 of the 303 citations. Their anchors are refreshed when the maintainer
  approves the next successor binding for another reason. Comments alone do not justify one.
- `particles/mod.rs` changed with #640 for another reason, so its stale comment on `turb_w` (w/sigw
  since #500, not m/s) was corrected in the same step.
- Turbulence, PBL, deposition, convection and gridding sources are not bound.

## Pilot: turbulence

Clear original (`turbulence_mod.f90`), existing device and time-loop tests, no open pull
request on these files, no M1 binding, and the worst navigation of all domains: the
production kernel names files that do not exist, and the formulas exist in three kernels,
one CPU module and two documents that disagree.

- **A:** one local reference at the owner of the Hanna profile and one at the Langevin update,
  with the deliberate differences.
- **B:** `compute_hanna`, `hanna_short_w`, the two update functions and their constants are
  textual copies in the production and validation kernels. One WGSL source, concatenated at
  compile time as `shared_wind.rs` already does, removes the copies. Entry points, bindings,
  dispatches and buffers stay the same. Proof: identical compiled modules before and after,
  plus the existing device tests.
- **Not in the pilot:** any formula, the `ust` factor above, `hanna1`, above-PBL diffusion,
  adaptive substeps, `particle_step.wgsl` beyond its status label.

## Navigation tasks

Repeatable measurement: list the files a reader must open to answer the question with
evidence, then sum `wc -c`. Whole files are counted, so the numbers compare layouts and do
not predict tokens. The map section is excluded because it is the same before and after.

| Task | Files at baseline | Count | Bytes |
| --- | --- | ---: | ---: |
| N1 Which 11.2 routine does the production sigma/T_L profile follow, and where does it differ on purpose? | `langevin_fused.wgsl`, `hanna_params.wgsl`, `turbulent-diffusion.md`, `known-limitations.md`, original `turbulence_mod.f90` | 5 | 59,815 |
| N2 Change the vertical Langevin update consistently in production and validation | `langevin_fused.wgsl`, `langevin.wgsl`, `particle_step.wgsl` (to learn that it is unused), `gpu/mod.rs`, `turbulent-diffusion.md`, original | 6 | 113,691 |
| N3 Which sign does the surface heat flux have, and how is L derived compared with `obukhov`? | `pbl_diagnostics.wgsl`, `gpu/pbl.rs`, `io/pbl_params.rs`, `meteorology-contract.md`, original `getfields_mod.f90` | 5 | 167,299 |
| N4 Is the below-cloud aerosol rate the 11.2 scheme? | `wet_deposition.wgsl`, `physics/wet_scavenging.rs`, `deposition.md`, original `wetdepo_mod.f90` | 4 | 71,099 |
| N5 Control: which drag scheme does settling use, and where does it differ? | `settling_velocity.wgsl` | 1 | 5,359 |

N5 shows the target: one file answers the question because the kernel already carries its
reference.

### Pilot result (#491)

| Task | Before | After | What the reader still opens |
| --- | ---: | ---: | --- |
| N1 | 5 files, 59,815 bytes | 1 file, 7,144 bytes | `hanna_profiles.wgsl`; the original only to verify |
| N2 | 6 files, 113,691 bytes | 3 files, 22,376 bytes | `langevin_update.wgsl` and the two kernels with the substep loop |

- Accesses to the original: one per task before, because no candidate file stated the
  differences; none after, unless the statement itself is to be checked (23,691 bytes).
- One owner for the profile and one for the update; before, each formula had three WGSL copies
  in use or abandoned, one CPU copy and one document.
- The gain comes from the local statement of differences. Removing the copies alone would not
  have answered N1. Tokens were not measured.
- Cost: the two reference headers must be checked at each reference upgrade.
- Execution is unchanged: the three modules are identical before and after in canonical form
  (naga 24, unreachable items dropped, local names normalized), and a changed coefficient is
  detected by the same comparison. No dispatch, binding or buffer changed, so no benchmark ran.
- The substep loop stays written twice. Sharing it would need a function boundary in the hot
  loop, which is a different module.

## Slices

| Issue | Slice | Class | Files | Lines in files | Evidence | Depends on |
| ---: | --- | --- | ---: | ---: | --- | --- |
| #491 | Turbulence pilot | A+B | 15 | 7,717 | Module equality, Hanna/Langevin device tests, forward/backward time loop in both modes | This report |
| #495 | PBL diagnosis | A | 5 | 2,281 | Comment-only proof, PBL tests | Pilot convention |
| #496 | Deposition and scavenging | A | 7 | 3,553 | Comment-only proof, deposition tests | Pilot convention |
| #497 | Convection, sampling, control order | A | 6 | 1,838 | Comment-only proof | Pilot convention |
| #498 | Moved 11.1 anchors in unbound meteorology, precipitation, release and species files | A | about 20 | n/a | Mechanical alignment plus reading of the changed ranges | Pilot convention |
| #499 | Bound M1 files | DEFER | 41 | n/a | Maintainer-approved successor binding | Next binding |

"Lines in files" is the size of the files, not the size of the change. Slices #495 to #498 change
comments and documents only. Files of #117, #132, #162, #41 and #487 stay untouched, apart
from status labels that are wrong today.

Each slice stops when a comment cannot be made true without changing a formula, a tolerance,
an operator order, a buffer layout or a bound file. The finding then goes to the owner issue.

## Final state (#492)

The sections above keep the state of the baseline. Result of the slices:

| Matrix rows | Disposition | Owner of the rest |
| --- | --- | --- |
| Turbulence, CBL | Done in #491 (A+B) | Substep done in #500; #62, #64; #63 [crosswalk](../research/convective-pbl-63.md) with #668, #669 |
| PBL | Done in #495 (A) | #113; #63 with #667 |
| Dry and wet deposition | Done in #496 (A) | #33, #34, #36, #37 |
| Control order, convection, sampling | Done in #497 (A) | #23 to #25, #34, #37, #39, #41 |
| Unbound interpolation, vertical, precipitation, release, species, settling | Done in #498 (A, anchors) | None |
| Advection, bound interpolation and vertical kernels, `release/mod.rs`, particle state | Deferred, bound | #499; layout #162 |
| Output contract, RNG, decay | Retained, already good | None |
| Legacy advection, interpolation, provider input | Deferred, legacy | #117, #132 |
| `particle_step.wgsl` | Removed in #514 | None |

- Citations in unbound sources that name a missing 10.x file: 75 before, 18 now. 17 are in the
  legacy files above; one names the 10.x origin of `physics/wet_scavenging.rs` on purpose.
- Every line anchor in unbound sources resolves to 11.2. Exception:
  `src/gpu/meteorology/m1_paired_production.rs`, whose bytes are recorded evidence.
- N3 now needs 1 file with 10,881 bytes (`pbl_diagnostics.wgsl`) instead of 5 files with 167,299.
  N4 needs 1 file with 24,784 bytes (`wet_scavenging.rs`) instead of 4 files with 71,099. For N4
  the first screen of the file is enough. The caveats of the pilot measurement apply.
- Documents still cite 11.1 lines under the
  [citation rule](../reference-environment.md#source-citations). For example,
  [the interpolation contract](../interpolation-contract.md) describes `find_grid_indices` without
  the clamping of 11.2; `meteorology/horizontal.rs` states it.
- Architecture topics (category C) have owners already: accumulation #41, legacy removal #132,
  particle layout #162, runtime safety #487. No new issue was needed.
