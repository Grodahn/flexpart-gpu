# Independent ERA5 trajectory precision registration (#292)

**Status: ACCEPTED on 2026-12-24. The maintainer accepted the current text `1e5ed607…`
([comment](https://github.com/Grodahn/flexpart-gpu/pull/463#issuecomment-8012192477)).**
An execution also needs a matching observed identity. The maintainer had accepted the
[#445](https://github.com/Grodahn/flexpart-gpu/issues/445) text `051592f2…` on 2026-12-23
([comment](https://github.com/Grodahn/flexpart-gpu/pull/450#issuecomment-8009168110)). After its merge,
[PR #460](https://github.com/Grodahn/flexpart-gpu/pull/460) changed five bound sources on `main`, so that text
cannot admit an execution any more. The current text binds the new file states. Only the source binding
differs; cases, budgets, ceilings, fates, pass rules and execution identity are the accepted ones.

Earlier acceptances stay on record and do not carry over: `085afc0f…`
([PR #297](https://github.com/Grodahn/flexpart-gpu/pull/297)), `3ccfe397…`
([comment](https://github.com/Grodahn/flexpart-gpu/pull/450#issuecomment-8002210864)) and `fe52ac95…`
([comment](https://github.com/Grodahn/flexpart-gpu/pull/450#issuecomment-8002412020)). The agent posted the three
comments in #450 and the one in #463 on the explicit instruction of the maintainer. No paired trajectory was run for these
cases, and no residual of #288, #325, #422 or #424 enters a limit.

| Item | Result |
| --- | --- |
| Reference | FLEXPART 11.2 `d511c8cf`, `resolute-eccodes-2.34.1`, metre wind coordinate |
| Cases | Five: A to D of the draft and the new noncrossing control E |
| #52 verdict | `INPUT_EQUIVALENT` for all five |
| Numerical budgets | Finite for every scored predictor and corrector position |
| Fate | D leaves through the east edge, proven for step 10, predictor stage. A, B, C and E stay inside |
| Accepted (#463) | The complete text with hash `1e5ed607…` ([decision](#decision-of-the-maintainer)) |
| Paired execution | [PASS for all five cases](m1-validation-446.md) (#446) |

The [registration][registration] is the contract. [`m1_registration.py`][tool] derives it from the
committed evidence and rejects every deviation. The derivation of the bounds is in
[`m1_registration_budget.py`][budget], the dependency list in [`m1_registration_binding.py`][binding].

## Cases

The three analyses, the 65x41 grid, 138 target levels, 16 x 1 kg of `SPECIES_024`, 900 s sync steps
and 1800 s checkpoints are those of `M1-ERA5-DET-320`. Every release is a cell centre and exact in
binary32, so the initial encoding error is zero.

| Case | Longitude, latitude | Height | Start (UTC) | Steps | Cells X, Y, layers | Largest wind U, V | Purpose |
| --- | --- | ---: | --- | ---: | --- | --- | --- |
| A | -1.375, 47.625 | 10 m | 23 Oct 22:00 | 4 | 2, 1, 1 | 4.9, 0.8 m/s | near-ground release below the first wind level |
| B | 2.125, 48.375 | 500 m | 23 Oct 21:30 | 16 | 11, 5, 3 | 12.9, 8.9 m/s | longest run, across the analysis at midnight |
| C | 4.875, 46.875 | 3000 m | 23 Oct 23:30 | 8 | 6, 3, 2 | 14.2, 6.8 m/s | mid-level ascent and descent, across midnight |
| D | 6.125, 49.625 | 8500 m | 23 Oct 22:00 | 12 | 8, 4, 1 | 16.2, 12.7 m/s | upper troposphere, exit at the east edge |
| E | 5.625, 49.625 | 8500 m | 23 Oct 22:00 | 12 | 10, 5, 1 | 16.1, 12.4 m/s | noncrossing control of D, two cells farther west |

"Cells" counts the grid cells or layers that the complete tube of possible positions enters.

- All times lie inside an analysis pair. A pair spans 10800 s, a multiple of 900 s, so the original
  never skips its corrector. At midnight the endpoint uses the old pair and the next step the new pair.
- The field evidence contradicts the draft's plan for D: with 15 m/s westerly wind it cannot stay on
  the grid for 12 steps. D therefore became the crossing case. E is the same release two cells farther
  west and stays inside.
- The winds and gradients of each tube are listed under `coverage`.

## Representation differences

The [#422](m1-json-rounding-422.md) and [#424](m1-pinned-logf-424.md) reruns left the
representation differences as the only #52 field without demonstrated equivalence. For these cases
each one is inactive on the complete tube or bounded in every step:

| Difference | Treatment |
| --- | --- |
| Ground: original reflects, GPU clamps | Inactive. The lowest possible position is 9.5 m above ground |
| Placement at the model top | Inactive. All tubes stay below 9 km, the top is at 76.6 km |
| Lateral edges | Same predicate (`advance_mod.f90:863`). The tube touches no edge or crosses it completely |
| PBL route or upper-air route | Same interpolant in real arithmetic. The rounding bound covers every operation order |
| Binary64 or split binary32 position | Placement and query rounding of both programs is part of every step |
| Cosine and scales | Equal binary32 constants; the registration fixes the Y scale, which is a run setting on the GPU. The original cosine was compared on all 2.9 million binary32 angles of the grid, the shader polynomial has an analytical bound |
| Prepared winds | On the complete grid they differ by at most 2.0e-05, 1.6e-05, 5.6e-06 m/s (U, V, W). The largest node difference of each tube is part of every step |
| Target heights | Bit-identical |

## Numerical error budget

Both programs approximate the same ideal step with step length h, prepared winds w0 and w1 at the
two times, and the diagonal scale S(q) = (`dxconst`/cos latitude, `dyconst`, 1):

    P = q + h S(q) w0(q)
    F = q + h [S(q) - S(P)/2] w0(q) + h/2 S(P) w1(P)

1. **Tube.** Interval arithmetic encloses every position that either program can reach. A
   multilinear field takes its extremes at cell corners and box corners, so these ranges are exact.
   The margin per step (the pad) is larger than every local defect, which the tool checks for every
   step, also for the one that ends in an exit.
2. **Local defects.** For each stage: the largest prepared-wind difference in the tube, the sampler
   rounding of both programs, the binary32 query of the original, the cosine and scale errors and
   the placement rounding. The GPU bound allows either neighbour of an inexact sum or product and
   2.5 units for a division, as WGSL does.
3. **Propagation.** A nonnegative recurrence per axis multiplies the previous error by the largest
   wind gradients of the tube, including the latitude dependence of S.

The two field probes sampled 2551 independent points inside the tubes. No sample exceeded its
rounding bound; the largest used fraction was 0.24.

| Case | East, budget / ceiling (m) | North (m) | Vertical (mm) |
| --- | ---: | ---: | ---: |
| A | 0.13 / 18.7 | 0.036 / 27.8 | 0.01 / 10 |
| B | 1.45 / 18.1 | 0.87 / 27.8 | 5.2 / 60 |
| C | 0.59 / 18.9 | 0.30 / 27.8 | 12 / 222 |
| D | 0.92 / 17.7 | 0.74 / 27.8 | 28 / 284 |
| E | 1.37 / 17.7 | 1.27 / 27.8 | 44 / 284 |

The values are maxima over all steps. A trajectory result must meet the budget of each step, stage
and axis for every lane.

## Scientific ceiling

The ceiling is one thousandth of a grid cell, and one thousandth of the thinnest wind layer in the
tube. The draft proposed this rule before any budget existed, and the maintainer accepted it with #297.
The ceiling is reported separately: a result above the numerical budget fails, also when it is below
the ceiling.

What the number 0.001 limits:

| Quantity | Largest change at the ceiling |
| --- | ---: |
| Interpolation fraction of one axis | 0.001 |
| One combined trilinear weight | 0.003 |
| Sum of the absolute changes of all weights | 0.006 |

A combined weight is a product of three factors between 0 and 1, one per axis. Each factor is a hat
function with slope at most 1 per cell or layer, also across a cell face. So the change of the product is
at most the sum of the three changes. The value is nearly reached at a grid node, where
1 - 0.999^3 = 0.002997. The first version of this section claimed 0.001 for every weight, which is only
true if one axis moves. The time weights do not change, because both programs sample at the same times.

The rule limits the difference between two programs in units of the grid. It is not a statement about the
accuracy of ERA5, of the interpolation or of the dispersion model.

## Fate and mass

D must stop at step 10 in the predictor stage on both sides, before a second wind lookup, and its
16 kg must appear as horizontal exit. All other cases end with 16 kg airborne. The
[mass ledger contract](../mass-ledger.md) owns the exit semantics.

### Stop order

Lines of the original are those of `d511c8cf`; eta=no selects the `#else` branches.

| Order | FLEXPART 11.2 | GPU |
| ---: | --- | --- |
| 1 | Current wind: `advance_mod.f90:372`, in the PBL `:520` | Current sampling pass, `advection_resident.rs:502` |
| 2 | Height: `:446`. Reflection below ground: `:447`. In the PBL `:624`, top `:625`, reflection `:645` | Height computed, not stored: `advection_predictor_query.wgsl:126` |
| 3 | X with the latitude before the step, then Y: `:792-794` | The same operands: `:113-124` |
| 4 | Horizontal test `:863-867`, return `:280` | Horizontal test `:135`, return `:136` |
| 5 | Model top: `pushpartdown`, `:284` | Model top and ground clamp: `:146-149` |
| 6 | Endpoint wind: `petterssen_corr`, `:334` and `:706` | Endpoint sampling pass after the predictor (`advection_resident.rs:510`, `:548`); a stopped lane has an inactive query (`:99`, `resident_query_adapter.wgsl:43-46`) |
| 7 | Correction: height `:761-762`, X and Y `:768`, horizontal test, top `:772` | `advection_corrector.wgsl:100` skips a stopped lane; else test `:156-157`, then top and ground `:162-164` |
| 8 | Next particle `timemanager_mod.f90:518`, termination `:536-537` | `advection_step_guard.wgsl:28` clears the active flag, `forward_mass_ledger.wgsl:85` books the exit |

- The predicate is the same: `x < 0`, `x >= nx-1`, `y < 0` or `y > ny-1`. The production driver passes
  `forward_exits = true` (`forward/operators.rs:162`); without it the shader would clamp at the edge.
- The regional grid is not cyclic (`windfields_mod.f90:565`). So the original neither wraps a particle nor
  moves it back by `eps` near the edge (`advance_mod.f90:830-838`).
- The programs treat ground and top at different places in this order. That matters only if one of these
  boundaries is reachable in the same stage. The proof therefore excludes them.
- The original has already changed the height of a stopped particle; the GPU has not. The pass rules
  compare no position of a stopped lane.

### Proof of the exit

Let `B` be the box of step 10 before the step, `P(B)` the interval image of the ideal predictor and
`p = (5e-5, 5e-5, 0.02)` the pad. By induction over the steps 1 to 9 both programs are in `B`.

1. For each axis, `local = h S_max d + r`. Here `d` is the sum of the prepared-wind difference, the sampler
   rounding of both programs and the query rounding of the original. `r` is the sum of both programs'
   scale and placement rounding. So `local` bounds the *sum* of the two distances to the ideal predictor,
   and therefore each of them.
2. `local <= p` on every axis. Hence both placed predictors lie in `P(B)` extended by `p`.
3. This box is completely beyond the edge: `x >= 64.128 > 64 = nx-1`. Hence both programs evaluate the
   same predicate as true.
4. In the complete box `y` is inside the grid and `z` is between ground and top. Hence no other boundary
   can act first, and the edge is unambiguous.
5. Both programs return before the endpoint wind. The proof does not read it either.

| Step 10 of D | X (cells) | Y (cells) | Z (m) |
| --- | ---: | ---: | ---: |
| Local defect, both programs | 4.45e-6 | 1.96e-6 | 0.00129 |
| Pad | 5e-5 | 5e-5 | 0.02 |
| Distance to the boundaries | 0.128 beyond the east edge | 29.9 south, 10.0 north | 8395 ground, 68155 top |

Before #445 the tool returned the exit before steps 1, 2 and 4. The same check now runs for every
predictor in one function, `predictor_stage`. The largest use of the pad in all cases and stages is 12 %.
E stays inside: its tube never reaches the edge in 12 steps.

## Excluded

The registration lists the excluded envelope. The main entries are other durations and intervals
(including the 600 s variant of the draft), ground contact, the model top, the other lateral edges
and all physics beyond deterministic advection. Nothing here extends to 24 or 48 hours.

## Bound dependencies

`verify --for-execution` passes only if all of these checks pass, in this order:

1. The registration follows from the committed evidence, and no case or limit differs from the
   [text accepted in #297][old].
2. All 55 bound sources have the registered hash.
3. The acceptance names the maintainer, one comment or review, the hash of the text, and a reviewed commit.
   That commit must be an ancestor that holds the same text without an acceptance. So one commit cannot
   change the contract and accept it.
4. The execution identity that the runner observed equals the registered one in every field.

A source is bound by hash if it can change a registered number and nothing compares its output with this
evidence before the first step:

| Group | Files |
| --- | --- |
| Kernels | the 17 shaders that the #270 route records, including stop, commit and ledger |
| Host preparation | `shared_height.rs`, `shared_height_w.rs` |
| Position encoding | `coords/mod.rs`, `release/mod.rs`, `release_adapter.rs`, `particles/mod.rs` |
| Geometry and sampling | canonical field, resident query, horizontal, vertical and temporal sampler hosts |
| Scale, time step and order | `advection_resident.rs`, `transport_boundary.rs`, time and bracket selection, `operators.rs` |
| Options and audit | the #51 generator and schema, the #52 audit, the template case, `SPECIES_024`, the #320 preflight |
| Original | release pin, environment manifest, committed build receipt |
| Evidence and derivation | both field probes with their helpers, the three registration modules |

Everything except the three derivation modules and the nine files below is byte-identical to the revision
that produced the field evidence (`5fb4339e`); `bind` checks this with Git. So the evidence was not collected
again. The registration lists the nine changes with both hashes (`reviewed_source_changes`):

| File | Change on `main` | Why no registered number changes |
| --- | --- | --- |
| `meteorology/resident.rs` | A second constructor with compilation options (#348) | `QueryPass::new` still passes the defaults; only the ledger audit uses the new one |
| `release/mod.rs` | Three more re-exported names (#308) | No placement or encoding code changed |
| `forward_mass_ledger.wgsl` | All lanes reach the barriers after a rejected step (#348) | An accepted step is scanned as before; the audit writes no position |
| `input_equivalence.py` | Optional path that binds a report to verified #53 artifacts (#108) | The five reports are derived again with this version in every `verify` and equal the committed ones |
| `meteorology.rs` | An error variant for a failed buffer transfer (#460) | No sampling parameter, layout or dispatch changed |
| `horizontal.rs`, `temporal.rs` | The wait after pipeline creation and in the isolated dispatch helper returns an error if it takes 59 s or longer (#460) | Same device call at the same place; the error scopes are closed in the same order. The resident route does not call the dispatch helpers |
| `vertical/pipeline.rs` | The same change after the creation of both pipelines (#460) | As above |
| `advection_resident.rs` | A failed readback of the final status keeps its error type (#460) | Control words, dispatches and the check of a status that was read are unchanged |

The #460 changes cannot change a result, only withhold one: a wait of 59 s or longer now ends the run with an
error, also in the rare case that the device had finished in time. If only this wait and error handling is
undone in the five files, each file has the hash that the maintainer accepted in #450. So they contain no
other change, no bound shader changed, and the operation counts and field evidence behind the budgets still
apply.

Apart from the recomputed reports and this comparison, the conclusion comes from reading the changes, not from
a new probe run. `bind` admits only these exact file states, and never a changed probe source or counted kernel.

Where a complete output exists before the first step, the registration binds that output instead
(`execution_identity`):

| Part | Compared values |
| --- | --- |
| Original | revision, environment, build profile, executable hash, thread profile, ancillary option files |
| GPU | hardware adapter, Vulkan, mode, X scaling, the control words of both stages as bits |
| Prepared state | hashes of the three analyses, the 138 heights and the complete winds of both programs |
| Case | manifest, support block, the six rendered option files, start, step length, steps, release words |

The registration also lists what is deliberately not bound, with the reason (`unbound_dependencies`). For
example, another adapter needs no source hash: its prepared winds either have the registered bytes, or the
execution is rejected.

**Particle dump.** The #51 generator renders `IPOUT=2`, a dump at the end only. The registered 1800 s
checkpoints need `IPOUT=1`, which the qualified #320 run also used. The registered `COMMAND` hash therefore
includes this one setting. In 11.2 the two values differ only in output (`output_mod.f90:138`,
`timemanager_mod.f90:389`). A test derives the six #320 option files in the same way and gets their qualified
hashes, apart from the case name in a comment.

**Limits of the check.** The tool cannot prove that the maintainer wrote the linked comment, or that an
identity document was observed and not copied. #446 has to write the identity from the consumed bytes and
keep it with its #53 receipts.

## Bound sources that changed after the execution

The paired execution of #446 belongs to commit `e9991aad` and stays valid for it. These bound sources
changed later on `main`. The registration, its accepted hash and the published evidence are not touched,
because the execution permit names the exact registration bytes.

| Source | Change | Effect on a registered number |
| --- | --- | --- |
| `meteorology/shared_uv.rs`, `meteorology/shared_w.rs`, `timeloop/meteorology.rs` | A bracket takes over the snapshot identity that was computed from its immutable data, instead of hashing it again (#473) | None expected: field values, buffers, dispatches and the compared identities are the same. The 24 science cases of #466 and the five device observations of #446 are [bit-identical](../benchmarks/bracket-adoption-473-v1.md) |
| `meteorology/temporal.rs`, `gpu/meteorology.rs`, `meteorology/shared_uv.rs`, `timeloop/meteorology.rs` | A step resolves its times from the metadata that the bracket validated once, instead of reading the wind values again (#475) | None expected: the time arithmetic, weights, buffers and dispatches are the same. The 24 science cases of #466 and the five device observations of #446 are [bit-identical](../benchmarks/step-time-resolution-475-v1.md) |
| `gpu/shared_height.rs`, `gpu/shared_height_w.rs`, `gpu/meteorology.rs` | The uploads take the snapshot identity that was computed from the immutable data, instead of hashing it again. Test builds count the hashes (#486) | None expected: inputs, buffers, dispatches and the compared identities are the same. The 24 science cases of #466 and the five device observations of #446 are [bit-identical](../benchmarks/snapshot-preparation-486-v1.md) |
| `gpu/meteorology.rs`, `meteorology/shared_uv.rs`, `meteorology/shared_w.rs`, `meteorology/resident.rs` | An adopted bracket keeps metadata only: no snapshot copies, field copies or empty level planes (#541) | None expected: the transport sampler reads the same prepared buffers with the same dispatches. The 24 science cases of #466 and the five device observations of #446 are [bit-identical](../benchmarks/bracket-resources-541-v1.md) |
| `gpu/shared_height.rs`, `gpu/shared_height_w.rs`, `gpu/meteorology.rs` | The native uploads are released after the device has completed U, V and W (#542) | None expected: the uploads, passes, prepared buffers and identities are the same. The 24 science cases of #466 and the five device observations of #446 are [bit-identical](../benchmarks/native-uploads-542-v1.md) |
| `shaders/forward_mass_ledger.wgsl` | The audit sums exactly (#505) and compares the stock with booked transfers instead of its previous sum (#509) | None expected: no particle value passes through this shader. The 24 science cases of #466 are [bit-identical](../benchmarks/mass-ledger-booking-509-v1.md) |
| `shaders/advection_predictor_query.wgsl`, `shaders/advection_corrector.wgsl`, `shaders/advection_step_guard.wgsl`, `shaders/forward_mass_ledger.wgsl`, `gpu/advection_resident.rs`, `forward/operators.rs` | The passes count their workgroups (#530). The step changes one population in place, and a failed step ends the run (#511). `forward_mass_commit.wgsl` is unchanged, but the driver no longer uses it | None expected: the position arithmetic and its order are the same. **The first two are counted kernels.** The 24 science cases of #466 and the five device observations of #446 are [bit-identical](../benchmarks/terminal-errors-511-v1.md). A new binding needs a new `collect` for them |
| `shaders/advection_predictor_query.wgsl`, `shaders/advection_corrector.wgsl` | A cell fraction that rounds to 1.0 is stored as the start of the next cell (#538). In `gpu/advection_resident.rs`, test builds can run the two passes alone | None expected: the registered runs finished, so no stored position had the fraction 1.0, and every other position keeps its bits. **Both are counted kernels**, so a new binding needs a new `collect`. See the [report](../benchmarks/cell-fraction-538-v1.md) |
| `forward/operators.rs` | Dry and wet deposition take their buffers and pipelines from the enabled operator, and a deterministic run owns none (#546) | None expected: a deterministic run never dispatched these operators, and every transport pass is the same. The final particles of stage B of #466 with 1,000,000 particles are [bit-identical](../benchmarks/deposition-resources-546-v1.md) |
| `shaders/advection_predictor_query.wgsl`, `shaders/advection_corrector.wgsl`, `gpu/advection_resident.rs`, `forward/operators.rs` | The forward run reuses the query lanes, sampled winds and predictor state. The owner word of a predictor lane also names the step (#548) | None expected: the position arithmetic, the passes and their order are the same. **The first two are counted kernels.** All particles of stage B of #466 with 1,000,000 particles over 24 h are [bit-identical](../benchmarks/transport-scratch-548-v1.md). A new binding needs a new `collect` for them |
| `gpu/meteorology.rs`, `meteorology/resident.rs` | New snapshot identities are SHA-256 of a [versioned binary encoding](../meteorology-content-identity.md) and name their scheme (#553) | None expected: an identity is a name and enters no calculation. **A new binding must name the scheme `canonical-binary-v1`.** The five device observations of #446 and stage B of #466 are [bit-identical](../benchmarks/meteorology-identity-553-v1.md) |
| `coords/mod.rs` | A release fraction that rounds to 1.0 is stored as the start of the next cell (#565) | None expected: canonical positions keep their bits, and the registered runs finished without a refused fraction |
| `gpu/shared_height.rs`, `gpu/shared_height_w.rs` | The host writes the upload lanes plane by plane instead of column by column (#571) | None expected: order, bits and digests of the lanes are the same. The 24 science cases of #466 and the five device observations of #446 are [bit-identical](../benchmarks/meteorology-packing-571-v1.md) |
| `shaders/forward_mass_ledger.wgsl` | The audit refuses a step if the audit of the step before did not run (#530) | None expected: no particle value passes through this shader, and the clauses and the tolerance are the same. The final particles of stage B of #466 with 1,000,000 particles are [bit-identical](../benchmarks/missing-audit-530-v1.md) |
| `gpu/shared_height.rs`, `meteorology/shared_uv.rs`, `timeloop/meteorology.rs` | An immutable snapshot is validated completely once. Later consumers check only what depends on them (#586) | None expected: the checks change no value, and buffers, dispatches and identities are the same. Stage B of #466 and the five device observations of #446 are [bit-identical](../benchmarks/snapshot-validation-586-v1.md) |
| `timeloop/meteorology.rs` | A bracket takes the finished PBL grids of its two analyses instead of deriving them from surface fields (#667) | None expected: only a run with turbulence asks for the grids, and no M1 run does. Without the request the resources of bracket, adoption and step and the particles of each step are the same as at `abcdc739`, in both modes |
| `timeloop/meteorology.rs` | The comment says that runs with turbulence can also take canonical weather alone (#113 P7) | None: comment only |
| `meteorology/resident.rs` | Owned forms of the query batch and its pipelines, so that the turbulence can keep both between steps (#113) | None expected: only new items were added and no existing line changed. A deterministic run does not use them |
| `forward/operators.rs` | A run with turbulence samples the boundary-layer values of the turbulence before the transport, and the kernels read them (#113) | None expected: a deterministic run calls none of it, and its passes and their order are the same |
| `shaders/advection_predictor_query.wgsl`, `shaders/advection_corrector.wgsl`, `gpu/advection_resident.rs`, `forward/operators.rs`, `timeloop/meteorology.rs` | A particle above the boundary layer moves with its turbulent vertical velocity. The height of the two stages is a prepended function: `mean_wind_height.wgsl` without turbulence, another file with it (#643) | None expected: a deterministic run has the same arithmetic, passes, bindings and buffers. Its final particles are [bit-identical](above-layer-transport-643.md#deterministic-runs) |
| `input_equivalence.py` | A caller can supply an evidence record for single fields (#673). Its rules are in `field_evidence.py` | None: no M1 report uses a record, and without one every report has the same bytes |
| Six sources of the transport sampling, listed in `CHANGED_AFTER_EXECUTION` | Winds are sampled on the two bracketing levels only (#471) | See the [report of #471](../benchmarks/transport-sampling-471.md) |

Until a new binding is accepted, `verify --for-execution` stops at these sources, so no registered case can run
with the current code. A requalification needs, in this order: a new registration text that binds the changed
files and lists `1e5ed607…` as accepted and executed, its acceptance by the maintainer, and new paired evidence
beside the evidence of #446. [`test_m1_registration.py`](../../scripts/corpus/test_m1_registration.py) compares every
changed file with its recorded state (`CHANGED_AFTER_EXECUTION`). An unrecorded change fails there.

## Decision of the maintainer

| | Accepted in #450 | This revision |
| --- | --- | --- |
| Registration SHA-256 | `051592f2e2308b8d71889b64ffb6d3091770b6c083b67f93ccae0484f16e4cbf` | `1e5ed607428d37909f688a8cce4286f4ec261fd8b4926327931b1e1a70c5311f` |
| Cases, releases, steps, analyses | A to E | unchanged |
| Numerical budgets, tubes and pad | all steps, stages and axes | unchanged |
| Scientific ceiling | 0.001 cells or layers | unchanged |
| Fates, mass and pass rules | D exits at step 10, the others stay | unchanged |
| Execution identity, run options | bound | unchanged |
| Bound sources | 55 | the same 55; five with the file state of #460, two derivation modules with the new records |
| Reviewed source changes | 4 | 9 |
| Execution | authorized, but blocked by the changed sources | authorized, with a matching execution identity |

The cases and limits are also those of the first accepted text,
`085afc0f1fedb16ff898b06a7b58b66d4b080a657d63fd11962ce99b05ae1528` (#297); `verify` compares them.

Question: *Is the text with the new hash accepted as the contract for #446?* The answer is **yes**
([comment](https://github.com/Grodahn/flexpart-gpu/pull/463#issuecomment-8012192477), reviewed commit `1ae12df`). The agent posted the comment
on the explicit instruction of the maintainer. The options were:

- **Yes:** the maintainer states the hash and the reviewed commit in one comment. A separate commit then sets
  `status` to `ACCEPTED`, `execution_authorized` to `true` and `acceptance` to `maintainer`, `url`,
  `registration_sha256` and `reviewed_revision`. The reviewed commit must stay in the history, so the pull
  request needs a merge commit, not a squash.
- **No:** #446 stays blocked, and the objection becomes an issue.

A merge of the technical changes is not an acceptance. If a bound source changes, the admission check fails
again, and the new text needs a new acceptance.

## Reproduce

`verify` is offline and part of the Python suite in CI. It checks the retired
`src/shaders/forward_mass_commit.wgsl` against the registered SHA-256 using the
local Git blob at `5fb4339e747f8b4e9a49ea1a287fe8f02c0fd861`, with the same LF
normalization as the original source binding. Git replacements and lazy fetching
are disabled. A shallow checkout needs the pinned commit before verification:

```bash
git fetch --no-tags --depth=1 origin 5fb4339e747f8b4e9a49ea1a287fe8f02c0fd861
python scripts/corpus/m1_registration.py verify
```

The historical lookup applies only to this archived shader check. Execution
admission still requires the live bytes of all registered sources and rejects
the current checkout, where the shader is absent and other bound sources have
changed.

The probes need the shared data root, Docker with the locked image and a Vulkan hardware adapter:

```
python scripts/corpus/m1_registration.py collect --run <new directory> --build-status target/oracle-11.2/build-status.json --oracle-checkout <pristine v11.2>
python scripts/corpus/m1_registration.py publish --run <directory>
```

After a change of a derivation module, `bind` renews the hashes and the derivation from the same evidence.
It refuses to run if another bound source changed. That needs a new `collect`, or for a file that is no
probe source an entry in `REVIEWED_CHANGES` with its reason, which also changes the hash. The admission check is:

```
python scripts/corpus/m1_registration.py verify --for-execution --identity <observed identity.json>
```

The acceptance holds the hash of the accepted text, so any later change needs a new acceptance. `publish`
and `bind` always write an unaccepted registration. #446 has to add the case-driven trajectory runner; the
current one is fixed to `M1-ERA5-DET-320`.

Evidence level: field, geometry and arithmetic. This is not a trajectory validation and not a parity
claim.

[registration]: ../../fixtures/etex/m1-registration-292-v1/registration.json
[tool]: ../../scripts/corpus/m1_registration.py
[budget]: ../../scripts/corpus/m1_registration_budget.py
[binding]: ../../scripts/corpus/m1_registration_binding.py
[old]: ../../fixtures/etex/m1-registration-292-v1/superseded/registration-085afc0f.json
