# Vertical boundaries of the turbulence path (#62)

Preparation and reference phase. This document says what the pinned FLEXPART 11.2 original does at
the ground, at the mixing height and at the uppermost model level, what the candidate does after
#500, and which of the differences belong to which production package. It changes no production
kernel and gives no parity verdict.

The preparation describes the candidate before #640. What a package has adopted since then stands in
[Sign state adopted](#sign-state-adopted-640), [Reflection adopted](#reflection-adopted-641),
[Model top adopted](#model-top-adopted-644) and [Exit from the layer adopted](#exit-from-the-layer-adopted-642).

- **Reference.** FLEXPART 11.2, commit `d511c8cf8877a7fd1e57c48308706d0930687a62`, environment
  `resolute-eccodes-2.34.1`, built with `eta=no`.
- **Candidate.** Revision `dda921cb` (after PR #629), production kernels unchanged.
- **Registration.** [`fixtures/turbulence/vertical-boundaries-62-v1/registration.json`](../../fixtures/turbulence/vertical-boundaries-62-v1/registration.json),
  committed in `bbec76fe` before the first candidate run.
- **Evidence.** Original: [`output.txt`](../../fixtures/turbulence/vertical-boundaries-62-v1/output.txt)
  with [receipt](../../fixtures/turbulence/vertical-boundaries-62-v1/oracle.json). Device:
  [raw values](../../fixtures/turbulence/vertical-boundaries-62-v1/device-geforce-mx150.json),
  [report](../../fixtures/turbulence/vertical-boundaries-62-v1/report-geforce-mx150.json).

Not covered here: the CBL closure and `hanna1` (#63), adaptive step control (#630), the turbulence
formulas themselves (#500), the initial turbulent velocity of a released particle, density fields
(#625), deposition (#14) and ensemble parity (#64).

## Source crosswalk

| Question | Original | What it does |
| --- | --- | --- |
| Ground as a turbulence boundary | `turbulence_mod.f90:165-167` | Inside a substep: `delz < -zts` reflects at **0**, `z = -zts - delz`, and sets `icbt = -1`. No minimum height exists. |
| Ground below the deterministic step | `advance_mod.f90:645`, `:762` | After the vertical wind: `zts < 0` sets `z = min(h - 1e-9, -z)`. The same line stands in `petterssen_corr:762` and in `adv_above_pbl:447`. |
| Minimum allowed turbulence height | none | 11.2 has no floor inside the turbulence. The only floors are the release clamps `initialise_mod.f90:406-407` (`z <= height(nz) - 0.5`) and the reflections above. |
| Crossing the mixing layer inside a substep | `turbulence_mod.f90:168-170` | `delz > h - zts` reflects at `h`, `z = -zts - delz + 2h`, `icbt = -1`. |
| Crossing the mixing layer by the mean wind | `advance_mod.f90:630-637` | After `update_z` and `pushpartdown`: if `zts > h` the routine **returns**, and sets `abovePBL` when the interval is not finished. The particle leaves the PBL; `h` is not a wall for the deterministic step. |
| Transport already above the mixing layer | `advance_mod.f90:208, 233`, `turbulence_mod.f90:187-227` | `zeta = z/h > 1` skips `adv_in_pbl` entirely. `adv_above_pbl` does one step of `abs(lsynctime - itimec + itime)` with `turbulence_above_pbl`: below the tropopause `wp = 0`, in a 1000 m band above it a mixture, in the stratosphere `sqrt(2*d_strat/dt)` noise (`d_trop = 50`, `d_strat = 0.1`, `par_mod.f90:83`). |
| Return into the mixing layer | `advance_mod.f90:199, 208` | Nothing special. The next call of `advance` recomputes `h` and `zeta`; `zeta <= 1` puts the particle back on the PBL path. |
| Crossing the model top | `advance_mod.f90:871-898` | `pushpartdown`: `z >= height(nz)` becomes `height(nz) - 100*eps`, `eps = nxmax/3e5`, unless `ldirect == -1` **and** `lsettling`, which sets `nstop`. Called at `:284` after the horizontal update, at `:625` in every PBL iteration and at `:772` after the Petterssen correction. `adv_in_pbl:621` is the ETA-only variant. |
| Invalid or unsupported vertical state | `advance_mod.f90:862-866`, `turbulence_mod.f90:111,127` | Only the horizontal domain exit sets `nstop` in `update_xy`. A non-finite vertical velocity is caught inside the CBL branch of `turbulence_pbl` only; the Gaussian branch has no such guard. |

Three boundaries, with different characters:

- **Ground** is a physical turbulence boundary: a reflection that also flips the sign state.
- **The PBL top** is a regime boundary. Inside a substep it reflects; for the deterministic step it
  is permeable, and the particle finishes the interval in another turbulence regime.
- **`height(nz)`** is the uppermost supported meteorological level, a numerical limit of the
  interpolation. Its semantics are frozen by #180/#198 and
  [`fixtures/transport/top-boundary-v3`](../../fixtures/transport/top-boundary-v3).

### Order of operations in one call of `advance`

1. `:198` `interpol_htropo_hmix` — `h` is the **maximum** `hmix` over the four corners and both
   memory times (`interpol_mod.f90:1134-1147`), not an interpolated value.
2. `:199` `zeta = z/h`, `:208` regime decision.
3. In the PBL, per iteration of `pbl_loop` (`:499`):
   `idt` from the previous iteration → interpolation (`:521` once, `:528` `interpol_pbl_misslev`
   afterwards) → `:545` `interpol_pbl_short` → `:552` `turbulence_pbl` → `:558-575` the next `idt`
   → `:583-601` settling → `:609-612` horizontal accumulation → `:624` `update_z` → `:625`
   `pushpartdown` → `:630` escape test → `:641` deposition probability → `:645` ground reflection
   → `:648` end-of-interval test.
4. Inside `turbulence_pbl`, per substep `i = 1..ifine`:
   `:92` `icbt_r = real(icbt)` → `:136-146` the whole update multiplied by `icbt_r`, `delz` from the
   new `wp` → `:159` `mod` reduction → `:165-173` exactly one reflection and the new `icbt` →
   `:177-178` `hanna_short` at the height **before** the displacement → `:181` new `zts`.
   `:182-183` store `wp` and `icbt`.
5. Above the PBL, `:233` `adv_above_pbl` — `ux`, `vy` and `wp` are **local** to that routine, so
   `part%turbvel` and `part%icbt` survive the excursion untouched.
6. `:273-279` `windalign` and `update_xy` (horizontal exit sets `nstop`), `:284` `pushpartdown`,
   `:299-334` `petterssen_corr` with its own `update_z`, ground reflection and `pushpartdown`.

`petterssen_corr` runs only when `idt == abs(lsynctime)` (`:299`). With turbulence active in the
PBL the CTL rule almost always chooses a shorter `idt`, so the Petterssen correction is in practice
skipped there and applies to the above-PBL and no-turbulence paths.

### What `icbt` is

`icbt` is not a counter and not a CBL marker. It is the deferred sign of a forbidden state: a
reflection sets it to `-1`, and the **next** substep multiplies its complete Langevin update by it
— memory term, noise term and drift term alike (`turbulence_mod.f90:136-146`). The flag survives
between substeps, between the `pbl_loop` iterations and between calls of `advance`, including an
excursion above the PBL. A released particle starts at `icbt = 1` (`initialise_mod.f90:705`).

### The candidate after #500

`src/shaders/langevin_fused.wgsl` and `src/shaders/langevin.wgsl` share one substep loop:

- the displacement is `turb_w * sigw * dt_sub`, as in the original (`turb_w` holds `w/sigw` since
  PR #629);
- the lower reflection point is `params.min_height_m`, `0.01 m` by default
  (`src/simulation/timeloop/config.rs:137`);
- a loop reflects up to ten times between `min_height_m` and `h` and negates `turb_w` **at once**
  on each reflection, then clamps the height into `[min_height_m, h]`;
- `cbt` is flipped with every reflection but never read back into the update;
- there is no above-PBL path and no model-top action in the turbulence kernels. The model top is
  owned by the advection kernels (`advection_corrector.wgsl:121`, `placed_z = top - top_margin_m`).

Two defects were found on the way and are not repaired here (both are since #640): `src/particles/mod.rs:131-133` still calls `turb_w` a velocity
in m/s, which PR #629 made wrong, and `src/shaders/convective_mixing.wgsl:116` writes a level index
into the same `cbt` word that the turbulence loop uses as a sign state. #62's mandatory-reading
list also names `src/io/pbl_oracle.rs` and `tests/integration/pbl_vertical_parity.rs`, which do not
exist at this baseline.

## Method

Two observation levels, both of unmodified original routines
([`scripts/turbulence/boundary_oracle.f90`](../../scripts/turbulence/boundary_oracle.f90)):

- **T rows** — `turbulence_pbl` with prescribed `ust`, `wst`, `ol`, `h`, `zeta`, prescribed
  `rannumb` and prescribed `icbt`. 66 lanes in four classes (`ground-near`, `top-near`,
  `overshoot`, `carried-sign`) over three Gaussian regimes, in three groups (`fine1` 75 s/1 substep,
  `fine4` 300 s/4, `coarse1` 300 s/1), two steps each. `turbulence_pbl` returns only its last
  substep, so substep *k* is observed by a call with `ifine = k` and `dt = k*dtf` from the same
  start state — the method of the #500 driver.
- **A rows** — `advance` on the synthetic three-layer grid of
  [`fixtures/interpolation/shared-height-v2`](../../fixtures/interpolation/shared-height-v2/input.txt)
  with `lturbulence = 1`, `rannumb = 0`, no horizontal wind and a prescribed vertical wind. Eight
  chain cases cover the ground below the deterministic step, the escape above `h`, a start above
  the PBL, the return into it and both model-top routes.

The committed output is the byte-equal result of two independent links and runs against the
verified objects; the gate group `turbulence-boundary` reproduces it on every run.

The device side ([`tests/turbulence_boundaries_62.rs`](../../tests/turbulence_boundaries_62.rs))
dispatches the unchanged production kernels and five diagnostic variants of the fused kernel. The
variants read the registered random numbers from the unused mass lanes, count reflections and
return the `sigw` of the last substep; `v1`, `v2` and `v4` adopt one registered point each and `v7`
adopts all three. Each variant is traced per substep with the same `ifine = k` method.

The registered tolerance is 1 mm of height, 1e-4 m/s of velocity memory or 1e-4 relative.

## Results

### What the original did

Over the 792 compared substeps the original reflected at the ground in 101 and at `h` in 76, and
reduced `|delz| > h` by `mod` in 11. The 177 reflections are exactly the 177 substeps that leave
`icbt = -1`, which is an independent check of the branch reconstruction.

### Candidate today against the original

Unchanged fused and separated kernels agree bit for bit. Against the original, over the 396
compared calls:

| Lane class | Rows | Outside tolerance | Largest height difference | Largest velocity difference |
| --- | --- | --- | --- | --- |
| `ground-near` | 162 | 88 | 411 m | 5.1 m/s |
| `top-near` | 162 | 109 | 1154 m | 12.6 m/s |
| `overshoot` | 36 | 33 | 1797 m | 60.2 m/s |
| `carried-sign` | 36 | 36 | 1303 m | 3.4 m/s |

These are not rounding differences. The first divergence of each class names the mechanism:

- `carried-sign`, `fine1` step 1 lane 61: the original moves from 400 m to **348.489 m**, the
  candidate to **451.511 m**. The particle entered with `icbt = -1`; the original reverses the whole
  update, the candidate ignores the flag and moves the opposite way. This is **B1**.
- `ground-near`, `fine1` step 1 lane 3: 50.7563 m against 50.7762 m — exactly `2 * 0.01 m` higher.
  Every ground reflection of the candidate lifts the particle by two minimum heights. This is **B2**.
- `overshoot`, `fine1` step 1 lane 55: `delz = -1022.34 m` with `h = 800 m`. The original reduces it
  to `mod(delz, h) = -222.34 m` and lands at **177.659 m**; the candidate reflects the unreduced
  displacement and lands at **622.361 m**. This is **B3**.
- `top-near`, `fine1` step 1 lane 28: **733.990 m** in both. The reflection at `h` itself is
  identical as long as `icbt = 1` and `|delz| <= h`; that class diverges later, through B1 and B2.

The candidate reflected more than once within a substep in 34 of the 792 traced substeps. The
original never does: after the `mod` reduction one reflection always lands inside the layer.

### Attribution

Each variant adopts one registered point and is traced per substep. Rows outside the tolerance, out
of 792:

| Variant | `ground-near` | `top-near` | `overshoot` | `carried-sign` |
| --- | --- | --- | --- | --- |
| Candidate today | 188 | 236 | 69 | 72 |
| B1 adopted | 149 | 5 | 53 | 1 |
| B2 adopted | 188 | 236 | 69 | 72 |
| B3 adopted | 188 | 236 | 60 | 72 |
| B1 + B2 + B3 | 1 | 0 | 1 | 0 |

B1 is the dominant point and removes the `top-near` and `carried-sign` divergence almost completely.
B2 alone changes nothing measurable against the original, because B1 still reverses the sign of the
following update; against the unchanged candidate it is a 0.02 m bias at every ground reflection and
up to 2.85 m after it has propagated. B3 alone only repairs the `overshoot` class. Together the
three points reproduce the original for every traced substep: the sign state agrees everywhere, the
velocity memory to 4.5e-5 m/s and the height to 5.4e-3 m.

Two rows of the unstable regime stay outside the 1 mm height tolerance (`coarse1` step 2, lanes 23
and 60; 2.0e-3 m and 5.0e-3 m). Both are small differences of much larger numbers: lane 23 is
`56.561 m - 50.135 m = 6.426 m`, lane 60 is `1346.540 m - 1388.886 m = 42.346 m` after a ground
reflection. The registered relative tolerance applied to the magnitudes the subtraction consumed
bounds both at 1.07e-2 m and 2.74e-1 m, and `sigw`, the velocity memory and the sign state all stay
inside the tolerance. The registered 1 mm bound was derived from the f32 resolution of an absolute
height and does not account for this cancellation. The bound is not changed here; the closure rule
states the cancellation explicitly, and a successor issue should register the displacement rather
than the absolute height.

**Correction (#648).** The two rows were not only amplified last digits. They came from the exponents 1/3 and 2/3 of the unstable profile,
where the original writes 0.33333 and 0.66666. With the constants of the original both rows are inside the registered tolerance, so
no other height rule is needed. The stored report describes the former kernels and is unchanged.

There is no sixth difference in the substep boundary of this configuration.

### The chain around the substep

The A rows of the original, neutral regime, `h = 800 m`, `height(nz) = 9521.84375 m`:

| Case | Result | What it shows |
| --- | --- | --- |
| `ground-wind` | 10.769 m after 300 s from 5 m with `w = -0.05 m/s` | The deterministic step drives the particle below 0; `:645` reflects it. |
| `ground-wind-backward` | 10.769 m, identical | `ldirect = -1` with the mirrored wind gives the same trajectory; the lower boundary is direction-symmetric. |
| `escape` | **942.638 m**, `nstop = false` | The mean wind carries the particle above `h` and the interval is completed above the PBL. The PBL top is permeable. |
| `escape-slow` | **807.638 m** | The same with a late crossing; the particle still ends above `h`. |
| `above-start` | 850 m, `turbvel = 0`, `idt = 300 s` | A particle that starts above `h` never enters `adv_in_pbl`; below the tropopause `wp = 0`. |
| `reentry` | 900 → 750 → 597.595 → 444.479 m | After the excursion the particle re-enters the PBL with its turbulent state unchanged (`turb_w = 0`, `icbt = 1`), and the PBL path resumes. |
| `model-top` | **9521.8427734375 m**, `nstop = false` | `pushpartdown` places the forward particle at `height(nz) - 100*eps`; the f32 result is one ulp below the top. |
| `model-top-backward-settling` | 9669.17 m, **`nstop = true`** | Backward with settling the trajectory stops instead; the height is left beyond the top. |

The model-top rows reproduce the frozen #180/#198 authority from a second, independent driver.

**Correction (#642).** The A rows were made with `ifine = 1`, not with the registered 4. The driver sets `ifine` for each
call of the T rows and does not restore it, and the last group there has one substep. The classification stays: with either
number the mean step alone carries `escape` and `escape-slow` above `h`. Only the turbulent part of the rows with a step in the layer
belongs to one substep of 300 s. The fixture is unchanged.

## Sign state adopted (#640)

Package A is in the production kernels. A reflection leaves `cbt = -1`, a substep without one leaves
`cbt = 1`, and the sign multiplies the complete next update. `turb_w` itself is no longer negated.

| Claim | Evidence | Result |
| --- | --- | --- |
| The kernel carries the sign as `turbulence_mod.f90:89-92,136-146,164-174` | `tests/turbulence_boundaries_62.rs`, production kernel with the registered random numbers | Classes `top-near` and `carried-sign`: sign equal in all 396 traced substeps; height and velocity inside the registered tolerance in 390 |
| The fused and the separated kernel are the same | the same test, unchanged kernels | Equal bits; the end of each call follows the same rule against the original |
| A released particle starts at 1 (`initialise_mod.f90:705`) | `turbulence_sign_tests.rs`, forward driver without turbulence | Every released record on the device holds 1 |
| The sign survives a time step | the same file, forward driver with turbulence over five steps | If the sign of a particle is replaced after step *n*, only the sign of its `turb_w` changes in step *n* + 1. With the observed sign every record keeps its bits. |
| `cbt` has one meaning | `convective_mixing.wgsl` and its host counterpart no longer write a level index; no code read it | `tests/convection_chain.rs` keeps the sign |

**Six rows stay open until #641**: `fine4` step 2 lanes 48 (substeps 3 and 4) and 51 (substep 2), and
`coarse1` step 2 lanes 36, 51 and 61. Each follows a ground reflection, which the candidate still makes
at 0.01 m, so the particle ends 0.02 m too high. The attribution above already shows them for B1 alone
(5 and 1 rows). If the kernel also reflects at 0, both classes are completely inside the tolerance. The
registered tolerance is not changed. The sign may differ in the class `overshoot`, where the
`mod` reduction (B3) is missing. #641 closed these rows and that class.

The classification of this document needs the kernels before #640. `vertical_boundaries.py compare`
reads their raw values only; the test that wrote them is in the revision `18b830c1`.

## Reflection adopted (#641)

Package B is in the production kernels. A displacement with `|delz| > h` becomes `mod(delz, h)`, and
one reflection at 0 or at `h` follows. There is no minimum height, and inside the layer nothing is
clamped. Both kernels compile the same function, `displace_in_layer` in `langevin_update.wgsl`.

| Claim | Evidence | Result |
| --- | --- | --- |
| The kernel reflects as `turbulence_mod.f90:159-174` | `tests/turbulence_boundaries_62.rs`, production kernel with the registered random numbers, all 792 traced substeps of the four lane classes | Sign equal in all; velocity memory inside the registered tolerance in all; height in 790 |
| One reflection per substep | a counter at each reflection of the production text | One in exactly the 177 substeps in which the original reflects (101 at the ground, 76 at `h`), none elsewhere; 11 `mod` reductions |
| No height leaves the layer | the same rows | Every height is in `[0, h]` |
| The unchanged kernels do the same | fused and separated kernel with their generator | Equal bits; the end of each call passes the same check |
| The driver uses it | `turbulence_sign_tests.rs`, forward driver, releases at 0.5 m and 0.5 m below the mixing height | Heights stay in `[0, h]`, also below 0.01 m; none is exactly 0.01 m; the mass is conserved |

The two rows outside are the cancellations that the attribution names: `coarse1` step 2, lanes 23 and 60,
with 2.0e-3 m and 5.1e-3 m. The tolerance is not changed. The six rows that #640 left open are inside.

Since #648 all 792 heights are inside. The unchanged base showed exactly these two rows on the GeForce MX150, and only the
exponents of the profile changed. The test accepts no exception any more. Height differences with the registered random numbers:

| Row | Original height | MX150, Vulkan: before, now | WARP, D3D12: now | Rule that applies on the MX150 |
| --- | --- | --- | --- | --- |
| `coarse1` step 2, lane 23 | 6.426 m | 2.0e-3, 2.3e-5 m | 7.6e-6 m | absolute, 1e-3 m |
| `coarse1` step 2, lane 60 | 42.346 m | 5.0e-3, 1.5e-3 m | 1.2e-4 m | relative, 4.2e-3 m |
| largest on the MX150: `fine4` step 2, lane 59, substep 2 | 82.882 m | -, 2.1e-3 m | at most 2.4e-4 m | relative, 8.3e-3 m |

The largest difference on WARP is 2.4e-4 m (`coarse1` step 2, lane 51). Lane 60 stays sensitive, because its height is a
small difference of large numbers.

**Particles above `h`.** The original never enters this routine above `h`. The candidate has no transport
there, so a substep can start above `h` after the wind or after a drop of `h`. One reflection at `h` would
place a particle above `2h` below the ground. For such a start the candidate kept its former treatment,
up to ten reflections and a clamp, with the ground at 0. #642 removed it.

**The option.** `langevin_min_height_m` is gone from the driver configuration, and the kernels ignore its
former uniform word. The candidate profile `candidate-forward-timeloop-v1` still contains
`min_height_m`, because the case manifests and stored evidence bind this version. The loader accepts
only the recorded 0.01 and reports the field as retired. Results of runs with turbulence are therefore
tied to the revision of the candidate and not to the profile version alone.

Software WGSL (WARP, D3D12). No concentration comparison and no parity claim.

## Model top adopted (#644)

Package E is in both production drivers. After all turbulent substeps of a step, one pass applies the
frozen rule of #180/#198 to the displacement of the turbulence:
[`turbulence_model_top.wgsl`](../../src/shaders/turbulence_model_top.wgsl). It runs before deposition and
decay. The Langevin kernels and the advection kernels are unchanged.

| Claim | Evidence | Result |
| --- | --- | --- |
| Forward placement as `advance_mod.f90:871-898` | `turbulence_top_tests.rs`, the pass on declared heights around `height(nz)`, against row `A model-top` | The exact stored value 9521.8427734375 m for every live particle at or above the top; no other word changes |
| Backward with settling stops | the same, against row `A model-top-backward-settling` | The trajectory ends, its height stays beyond the top, and the record names the step |
| One constant | the corrector of the advection and the pass on the same control buffer, with the original margin and with 1 m | Equal bits in both cases. In production the pass binds the control buffer of the advection step. |
| The check runs in each step of the forward driver | releases 5 m below the top, `h` 200 m above it, no wind, four steps of 600 s | No particle ends a step at or above `height(nz)`, particles are placed in every step, and the mass is conserved. With `h` 1 m below the top no height exceeds `h`. |
| The check runs in the backward driver | the same problem with deposition, two steps | With settling, particles end with reason 2, keep their mass in that step and do not change later. Without settling they are placed. |
| An unusable height or top is an error | the pass with NaN, a target that is not ready and an infinite top | The fatal word of the run is raised and no particle changes |

**When it acts.** Inside the layer the turbulence reflects at `h`, so only a run with `h > height(nz)` can
reach the top here. The default limit of `h` is 4500 m. The tests raise the option `hmix_max_m`.

**A stop is not an error of the run.** #644 asks that the stop "surfaces as a step failure". The contract
that it adopts says the opposite: `nstop` ends one trajectory, keeps its mass and is separate from a fatal
status ([#203](settling-stop-203.md)). The drivers follow that contract. The stop is visible in the
retirement record, in the cleared live flag and in the particle count of the step report.

**Difference.** The original checks the sum of the turbulent and the mean displacement once per iteration.
The candidate moves with the wind first and with the turbulence after it, and checks each part. #630 owns
the composition of the step. The diagnostic path without canonical meteorology has no `height(nz)` and
therefore no check.

Software WGSL: the complete set runs in CI on Lavapipe (Vulkan), also with validation and with compaction.
WARP (D3D12) ran it before the last merge of main, except for the backward run without settling.
No concentration comparison and no parity claim.

## Exit from the layer adopted (#642)

Package C is in both production drivers. The mixing height is the border of a regime and no wall for the mean step.

**Before.** `return_into_layer` in `langevin_update.wgsl`, called by both Langevin kernels, reflected any particle that was above
`h` after the transport up to ten times and clamped it into `[0, h]`. On the base `6b751cbf` all 26 original exits below ended in
the layer (`escape`: 699.332 m instead of 942.638 m), and all 110 starts above `h` were moved or changed.

**Now.** The decision is made twice in a step, both times with the mixing height at the start of the step
(`advance_mod.f90:198`):

| Particle | Transport | Turbulence of the layer | `turb_u`, `turb_v`, `turb_w`, `cbt` |
| --- | --- | --- | --- |
| starts above `h` (`:208`) | mean wind only | none, also if it is back in the layer after the transport | keep their bits |
| starts in the layer, above `h` after the transport (`:630-637`) | mean wind and its turbulent pair | none | keep their bits |
| otherwise | as before | as before | as before |

The gate marks the first group with a negative mixing height of the lane, so no buffer, dispatch or transfer is new.
`is_in_layer` in `turbulence_lane_inputs.wgsl` decides in the kernels. A particle at exactly `h` is in the layer, as in the original.
Random numbers have fixed addresses, so a particle that uses none changes no other one. A state that is not finite still ends the run.

| Claim | Evidence | Result |
| --- | --- | --- |
| Exit and start above `h` as in the original | `pbl_exit_tests.rs`, one production step, 4 rows of #62 and 132 of [#643](above-pbl-references-643.md) with steps of 300 s, forward and backward | All 26 exits end above `h`. In the 110 rows above `h` the displacement is that of the original (at most 0.003 of the bound) and the state has its bits |
| No turbulent displacement above `h` | the same rows with and without a velocity pair | Equal bits of the position |
| The state waits for the return | several steps, 70 particles, both directions | Unchanged over four steps above `h`; after a return the next step in the layer changes it |
| Nothing changes in the layer | 65 particles in the layer beside 65 above it or in it | Equal bits |
| Reflection at `h` inside a substep | `tests/turbulence_boundaries_62.rs` | Unchanged, all 792 substeps in the registered tolerance |
| Mass | every run above | Conserved |
| Wrong rules | [registered controls](../../fixtures/turbulence/pbl-exit-642-v1/registration.json): reflection at `h`, clamp at `h`, start above `h` not marked, state reset, pair kept above `h` | Each one is rejected; reflection and clamp miss by more than 9,000 times the bound |

**What is not the original yet.** The candidate moves with the wind first and with the turbulence after it, so a particle that leaves the
layer has no turbulent update in that step. The original has made one before the mean step of the same pass: `escape` ends at
942.638 m there and at 945.000 m here. The difference is this part alone: the production kernel gives -2.362 m and the `w/sigw`
of the row for one substep of 300 s. The registration had stated four substeps, and that comparison
[failed](../../fixtures/turbulence/pbl-exit-642-v1/amendment-1.json), see the correction above.

| Depends on #630 | Does not |
| --- | --- |
| when a particle leaves inside an interval, and the time that is left for the step above the layer | that a particle above `h` at the start of a step has no turbulence of the layer |
| the update and the displacement of the pass in which it leaves, and so its state and height after the exit | that the mean wind can carry it above `h` and that no substep follows there |
| whether the height before or after the Petterssen correction decides: the original tests before it, here it is after it | that its state does not change above `h` |

Above `h` a particle has only its mean displacement. The velocities of `turbulence_above_pbl` and a height at or above the tropopause
belong to #643, as does the original ground reflection `min(h - eps2, -z)` of a step above the layer (`:447`): the wind transport ends
such a particle at 0. On the route with host winds the pair still moves a particle above `h`, because nothing would keep it; #117
removes that route. One GeForce MX150 and software WGSL, synthetic column, no ensemble, no parity claim.

## Interface to #630

Which boundary operation runs at which cadence, and what adaptive step control changes about it:

| Operation | Cadence | Dependence on the step size |
| --- | --- | --- |
| `mod(delz, h)` reduction | every substep | None in form. `delz` grows with `dtf = idt*fine`, so a larger `idt` makes the branch more frequent. |
| Reflection at 0 and at `h`, new `icbt` | every substep | None in form. Incidence scales with `dtf`. |
| `hanna_short` at the pre-displacement height | every substep except the last | None. The last substep of a call deliberately keeps the profile of the call. |
| `icbt` multiplication of the next update | every substep, across calls | None. The flag is state, not a step quantity. |
| Ground reflection after the mean wind (`:645`) | every `pbl_loop` iteration | Runs once per particle-local step, so its frequency is the adaptive step count. |
| Escape test `zts > h` (`:630`) | every `pbl_loop` iteration | **Direct.** The CTL rule caps `idt` at `h/max(2*abs(w*sigw), 1e-5) * ctl` (`:560`), which exists precisely to keep one step from crossing the layer. Whether the particle escapes, and when, is a function of the adaptive step. |
| `pushpartdown` in the loop (`:625`) | every `pbl_loop` iteration | Frequency only. |
| `abovePBL` completion (`:233`) | once per synchronization interval | **Direct.** `adv_above_pbl` uses `abs(lsynctime - itimec + itime)` (`:382`), the remaining time of the interval, which only adaptive control produces. |
| `pushpartdown` after `update_xy` (`:284`) and in `petterssen_corr` (`:772`) | once per interval | `petterssen_corr` runs only when `idt == abs(lsynctime)` (`:299`), that is only when the control chose the full step. |
| `mintime` floor (`:575`) | every iteration | The floor itself is step control (#630), but it bounds how small a boundary-limited step can become. |

So: the substep boundary operations can be validated independently of #630 — the #62 evidence above
does exactly that with prescribed `ifine` and `dt`. The time of an escape above `h`, the above-PBL completion
and the Petterssen route cannot. They are registered as dependent, not simplified. That a particle may leave,
and what does not act on it above `h`, is independent ([#642](#exit-from-the-layer-adopted-642)). #630 owns the
step rule and its `h/(2|w*sigw|)` term; #62 owns what happens once a boundary is reached.

## Interface to #63

`icbt` is also the flag that the CBL closure reads (`turbulence_mod.f90:99-134`, `cbl_mod.f90`),
and `reinit_particle` resets a particle whose state becomes invalid. The sign semantics adopted for
the Gaussian path must therefore not be re-invented by #63; the CBL branch adds the
`flagrein`/NaN route on top of the same flag. `hanna1`, used when `turbswitch` is false
(`CTL < 0.1`), carries the boundary in units of m/s instead of `w/sigw` and is out of scope here.

## Production packages

One claim each, derived from the decision matrix. Package A is the largest effect and the
prerequisite of the rest; E is independent of A–D.

| Package | Claim | Surface | Reference | Depends on |
| --- | --- | --- | --- | --- |
| [**A** (#640)](https://github.com/Grodahn/flexpart-gpu/issues/640) — sign state | The candidate carries the forbidden-state sign in `cbt` and multiplies the complete next vertical update by it, across substeps and calls. | `langevin_update.wgsl`, the substep loop of `langevin_fused.wgsl` and `langevin.wgsl`, release initialisation of `cbt = 1`, the `cbt` collision with `convective_mixing.wgsl` | B1 rows of this fixture, `v1` and `v7` | — |
| [**B** (#641)](https://github.com/Grodahn/flexpart-gpu/issues/641) — reflection point and count | The candidate reflects at 0, reduces `|delz| > h` by `mod(delz, h)` and reflects at most once per substep, without a clamp. | the same substep loop, `min_height_m` in `config.rs` and the candidate profile | B2 and B3 rows, `v2`, `v4`, `v7` | A (the sign enters the same expression) |
| [**C** (#642)](https://github.com/Grodahn/flexpart-gpu/issues/642) — permeable PBL top | A particle that the mean wind carries above `h` leaves the PBL regime instead of being reflected, and the rest of the interval is integrated above it. | the forward driver's regime decision, a new above-PBL step | A rows `escape`, `escape-slow` | A, B; registers a #630 dependency for the escape time |
| [**D** (#643)](https://github.com/Grodahn/flexpart-gpu/issues/643) — above-PBL transport and state | Above the PBL the candidate performs the `turbulence_above_pbl` step (`wp = 0` below the tropopause, transition band, stratosphere) and leaves `turbvel` and `cbt` untouched. | a new above-PBL kernel, driver composition | A rows `above-start`, `reentry`; `turbulence_mod.f90:187-227`; [originals of all branches](above-pbl-references-643.md) | C |
| [**E** (#644)](https://github.com/Grodahn/flexpart-gpu/issues/644) — model top in the turbulence path | The turbulence path applies the same `pushpartdown` semantics as the advection path, including the backward-with-settling stop. | the turbulence step of the forward and backward driver | A rows `model-top`, `model-top-backward-settling`; `fixtures/transport/top-boundary-v3` | — |

Each package needs, beyond its fixture rows: a device test on the production kernel, proof of
actual device execution per `docs/GPU_CONTRACT.md`, and a `ForwardTimeLoopDriver` case, because the
evidence here is isolated-kernel level and does not cover the production driver. Each package stops
and registers a dependency rather than inventing semantics if it discovers a physics-relevant
behaviour that this document does not name — in particular the CBL closure (#63), the step rule
(#630) and the initial turbulent velocity of a released particle.

## Limits

- The evidence is **isolated-kernel level** for the candidate and **original-routine level** for the
  reference. No production driver ran; no parity is claimed.
- One hardware adapter (GeForce MX150, Vulkan), one software run not stored.
- The T rows prescribe `ust`, `wst`, `ol` and `h`; no field sampling, no `hmix` gradient, no
  horizontal motion. The A rows use a synthetic constant column.
- Only the Gaussian PBL with `turbswitch` true is covered. `CTL < 0.1`, `hanna1` and the CBL closure
  are not.
- The existing production cases pin `hmix` to a constant and never let a particle leave the PBL.
  That is a property of those cases, not a scientific contract: nothing in them establishes that the
  PBL top is a wall.

## Reproduce

```sh
python scripts/turbulence/vertical_boundaries.py check          # stored evidence, no GPU
python scripts/gate_oracle.py --help                            # group turbulence-boundary
cargo test --test turbulence_boundaries_62 -- --nocapture       # production kernels since #641
```

The classification of the kernels before #640, on a checkout of `18b830c1`:

```sh
FLEXPART_GPU_VERTICAL_BOUNDARY_REPORT=device.json cargo test --test turbulence_boundaries_62
python scripts/turbulence/vertical_boundaries.py compare --device device.json --output report.json
```

The device test runs locally; CI checks the stored evidence offline.
