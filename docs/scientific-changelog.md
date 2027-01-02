# Scientific changelog

Track physics-affecting changes to flexpart-gpu. Every PR that modifies
shaders, physics kernels, or advection logic must add an entry here.

## Release above the mixing height (#650)

**Date**: 2027-01-02
**Impact**: forward runs with turbulence on canonical weather that release particles above the mixing height. Such a run ended with an error. All other runs keep
their bits, passes and memory.
**Files**: `src/shaders/turbulent_release.wgsl`, `src/simulation/timeloop/error.rs`, `src/bin/standard-run/run.rs`

Such a particle starts with the velocity of `init_particle` (`initialise_mod.f90:826-851`): two normal numbers times 0.3 m/s along and across the wind, no vertical
velocity, sign 1. The pair does not move the particle above the layer. It is the memory of the first step in the layer. The numbers are the first two of the existing
release block. The standard workload of #625 runs again.

**Deviation**: the proposal of the first step is not stored (#630).

**Validation**: [original rows of the release and of the first steps in both drivers, with the registered wrong rules](research/release-above-layer-650.md#results). One
registered comparison is not met: the horizontal displacement of the steps in the layer (0 of 144). Each such step uses the turbulent pair
from before the step. This obligation is open and belongs to #630. No ensemble and no parity claim.

## Turbulence above the boundary layer (#643)

**Date**: 2027-01-01
**Impact**: every run with turbulence on canonical weather in which a particle starts a step above the mixing height, forward and backward. Other particles
and deterministic runs keep their bits. A run with turbulence on native weather derives the tropopause of each analysis from fields that it
already needed.
**Files**: `src/shaders/{above_layer_turbulence,above_layer_height,mean_wind_height,pbl_sample_gate,turbulence_lane_inputs,langevin_fused,hanna_params,advection_predictor_query,advection_corrector}.wgsl`,
`src/gpu/{turbulence_inputs,advection_resident}.rs`, `src/physics/rng.rs`, `src/simulation/{weather.rs,timeloop/}`, `src/bin/standard-run/run.rs`

Such a particle had only its mean displacement (#642). Now it gets the velocities of `turbulence_above_pbl` (`turbulence_mod.f90:187-227`): horizontal noise
below the tropopause, vertical noise above it, and between both a band of 1000 m with a mixture of the variances and a drift of 1e-4 m/s. A particle below
the ground is mirrored, at most up to the mixing height (`advance_mod.f90:447`). The turbulent state of the layer waits for the return.

The random numbers have a process of their own in the Philox counter (offset `3 * 2^64`), and the tropopause (#651) is now an input of the transport. A
particle above the mixing height in a column without a tropopause ends the run.

**Deviation**: a particle that leaves the layer inside a step gets its first step above it in the next one; the original makes one in the rest of the interval
(#630). A release above the mixing height was still refused; the entry above changed this.

**Validation**: [original rows in the gate and in both drivers, with the registered wrong rules](research/above-layer-transport-643.md#results). No ensemble and
no parity claim.

## The revised PBL cases run on the production step (#520)

**Impact**: `corpus-run`, `run-corpus.sh` and `candidate_ensemble.py` for `PBL-STABLE-004-R2`, `PBL-NEUTRAL-005-R2` and `PBL-UNSTABLE-006-R2`. Their
results change, because the diagnostic timestep with one synthetic column is no longer used. No kernel and no other case changes.
**Files**: `src/bin/corpus-run.rs`, `src/bin/corpus-run/`, `scripts/run-corpus.sh`, `scripts/corpus/{canonical_route,candidate_ensemble,field_evidence}.py`

The cases take the canonical step with regional native weather, as one realization already could. A build without ecCodes refuses them. The old route has
to be named, and every comparison with the original refuses its output. A scored run is bound to its [input evidence](canonical-corpus-route.md) by route, build, case, dataset,
realization, adapter, integration and result.

**Validation**: controls of each binding, and a qualification of the tools on two adapters. No case is `INPUT_EQUIVALENT`, no ensemble is scored, and there is no parity claim.

## Gaussian turbulent velocities at release (#650)

**Date**: 2027-01-01
**Impact**: every canonical forward run with turbulence. Its particles start with turbulent velocities, so all later states have other bits. A
release above the mixing height is now an error until #643, so the standard workload of #625 (10 to 500 m above ground) does not run any more.
Backward runs with turbulence are refused (#113). Deterministic runs keep their bits.
**Files**: `src/shaders/{turbulent_release,pbl_sample_profile,philox_core,pbl_particle_sample,philox_rng}.wgsl`, `src/gpu/{release_turbulence,release,pbl_sample,rng}.rs`,
`src/physics/rng.rs`, `src/simulation/timeloop/{backward,forward,error}.rs`, `src/simulation/timeloop/forward/{timestep,ledger}.rs`
**Validation**: prescribed 11.2 rows, the registered distribution and the addresses of the release and of the first transport on MX150 and Lavapipe, driver
tests, deterministic comparison with the base. No comparison of concentrations.

The canonical forward driver samples the two derived PBL analyses at the position and
synchronization time of each newly placed particle. As in FLEXPART 11.2
`initialise_mod.f90:705,734-781`, it takes the mixing-height maximum of eight values and
evaluates Hanna at release height. The horizontal velocities are limited normal draws
scaled by their respective standard deviations in the wind-aligned frame. The vertical
draw is normalized by sigma_w and the initial reflection sign is +1.

The device uses the run key and one Philox block at relative address
`2 * 2^64 + logical_id`, at step zero. The first horizontal displacement consumes the
initialized pair through the existing frame conversion. The release step leaves a
pre-transport state in the existing release payload. It adds one dispatch and an
80-byte uniform per canonical turbulent release batch.

Scope and evidence are recorded in [the #650 implementation handoff](research/release-initialization-650-handoff.md).
A release at the last boundary of a run is placed and booked, and has no turbulent start velocity: 11.2 leaves
its time loop before `init_particle` (`timemanager_mod.f90:353,418,477`).
The pending adaptive first-step proposal belongs to #630.

## The mean wind may carry a particle out of the boundary layer (#642)

**Impact**: every run with turbulence in which a particle is above the mixing height, forward and backward. A particle that stays in the layer
keeps its bits, and so do deterministic runs.
**Files**: `src/shaders/{pbl_sample_gate,turbulence_lane_inputs,langevin_fused,hanna_params,langevin_update}.wgsl`, `src/gpu/turbulence_inputs.rs`,
`src/simulation/timeloop/forward/observation.rs`, `src/bin/standard-run/run.rs`

A particle above the mixing height h was reflected and clamped into the layer by the turbulence of the same step. FLEXPART 11.2 treats h as the
border of a regime (`advance_mod.f90:208-234, 630-637`). Now a particle that starts a step above h, or that the wind carries above it, gets no
turbulence of the layer. Its velocities and its sign stay as they are until it returns. The reflection at h inside a substep is unchanged.

**Deviation**: above h a particle has only its mean displacement, because the turbulence there is missing (#643). `standard-run` lists this in each
receipt. In the step in which a particle leaves, the original makes a turbulent update before the mean displacement; the candidate moves with
the wind first and makes none (#630). With host winds the horizontal velocities still act above h (until #117).

The gate marks a start above h with a negative mixing height in its own buffer. An observation of a run has the height without that mark.

**Validation**: [136 original rows in both production drivers](research/pbl-vertical-boundaries-62.md#exit-from-the-layer-adopted-642). One registered comparison
failed because it named a wrong number of substeps; its replacement is documented there. No ensemble and no parity claim.

## The horizontal turbulence acts along and across the wind (#757)

**Impact**: every run with turbulence on canonical weather, forward and backward. Runs with host winds and deterministic runs keep their bits.
**Files**: `src/gpu/meteorology/{start_wind,shared_wind}.rs`, `src/gpu/turbulence_inputs.rs`, `src/simulation/timeloop/turbulence.rs`,
`src/shaders/{pbl_sample_gate,start_wind_completion,turbulence_lane_inputs,langevin_fused,hanna_params}.wgsl`, `src/bin/standard-run/run.rs`

`windalign` (`turbulence_mod.f90:612-663`, called at `advance_mod.f90:273`) turns the horizontal turbulent displacement into the direction of the mean
wind. The candidate added it as (x, y), so spread along the wind and across it were mixed up for any wind that does not blow to +x. Now each step with
turbulence samples the wind at the start position, height and time and turns the velocities for the transport. The stored `turb_u` and `turb_v` stay along
and across the wind.

- Without wind there is no horizontal turbulent displacement. This is the behaviour of the original (#749 owns the question of a better rule).
- A wind below 2^-63 m/s that is not zero ends the run, unless the sampler already flushed a subnormal one to zero. So does a start wind that was not sampled completely.
- One pass in each step. Several passes belong to #630. The deviation for host winds stays until #117.

**Validation**: [105 original rows in both production drivers](research/turbulence-wind-frame-757.md#implementation). No ensemble, no comparison of a run with 11.2
and no parity claim.

## The tropopause kernel tests the exponent bits of its inputs (#651)

**Impact**: none on results. Finite columns keep their bits, and no run reads the field yet.
**Files**: `src/shaders/tropopause_height.wgsl`

A compiler may assume that no float is NaN or infinite, so a comparison is no safe test. Each height, temperature and latitude value that the
kernel reads is now tested by its bits. Six other kernels still compare: `shared_height_density.wgsl`, `shared_height_uv.wgsl`,
`shared_height_w_remap.wgsl`, `interior_w_slope.wgsl`, `cbl.wgsl` and `pbl_diagnostics.wgsl`. They are not part of this change.

**Validation**: the 222 original heights and 6 columns without a tropopause again on a GeForce MX150 (Vulkan) and on software WGSL (WARP), and
[70 columns and 20 latitude values that are not finite](research/tropopause-height-651.md#producer). No parity claim.

## The normal numbers of the turbulence are limited to 3 (#739)

**Impact**: every run with turbulence, forward and backward. Runs without turbulence keep their bits.
**Files**: `src/shaders/{langevin_update,langevin_fused,langevin}.wgsl`, `src/physics/langevin.rs`, `src/bin/standard-run/run.rs`

`gasdev1` (`random_mod.f90:115-135`) limits each normal number to -3 and 3. The candidate had no limit. Now both kernels limit each number on its
own, which changes about 0.27 % of them and lowers the variance of the random part by 0.5 %. The start velocities at release are not
part of this (#650).

- A radial word of 0 (1 pair in 17 million) takes the next grid point instead of a radius of 13.2. The original draws a new pair.
- The logarithm near one no longer depends on the error that WGSL allows there. On the MX150 it
  changed 0.4 % of the sampled numbers by at most 2.2e-5; at the largest radial word the change is 2.2e-4.
- Random addresses and the convective closure (#669) do not change.

**Validation**: [registered rules, one step and #500 on the MX150](research/normal-distribution-739.md#implementation). No ensemble, no comparison of
a run with 11.2 and no parity claim.

## Each particle has its own density term in the vertical drift (#625 D)

**Impact**: every run with turbulence on canonical weather, forward and backward. Runs with host winds and deterministic runs keep their bits.
**Files**: `src/gpu/turbulence_inputs.rs`, `src/shaders/{turbulence_lane_inputs,langevin_fused,hanna_params,langevin,pbl_sample_gate}.wgsl`,
`src/simulation/timeloop/turbulence.rs`, `src/bin/standard-run/run.rs`

`advance` (`advance_mod.f90:529-545`) interpolates density and gradient separately to the start of a pass, and `turbulence_pbl`
(`turbulence_mod.f90:82`) forms `rhograd/rhoa` once for all substeps. The candidate used zero on canonical weather. Now each step samples the pair at
the start position, height and time, before the transport, and the kernel forms the quotient. In real columns a step of 300 s without the term
ended 0.5 to 0.8 m too high in the median of neutral and unstable layers.

- Canonical turbulence without air density is refused, and so is a value of `rho_grad_over_rho` beside it. `standard-run` refuses `density_drift: "none"`.
- A step in which one of both samplers did not run is refused.
- A step is one pass. Several passes belong to #630. The scalar for host winds stays until package E.

**Validation**: [2016 comparisons with 1008 original passes](research/density-drift-625.md#implementation), isolated kernels with device fields; both
drivers on synthetic weather. No ensemble, no comparison of a run with 11.2 and no parity claim.

## The floor of u\* acts in the neutral Hanna profile only (#746)

**Impact**: runs with turbulence on canonical weather, in stable and unstable columns with u\* below 1e-4 m/s. Nothing else changes.
**Files**: `src/shaders/hanna_profiles.wgsl`, `src/physics/hanna.rs`

`hanna` (`turbulence_mod.f90:303-304`) and `hanna_short` (559-560) raise u\* to 1e-4 m/s in the neutral branch. The candidate did it in
every branch. In an unstable column with 10 W/m2 upwards and u\* = 1e-8 m/s, the original gives a σ\_u of 0.39 m/s; the former floor gave
3830 m/s in a replay. The smallest u\* of the 11 real analyses of #667 is 0.005 m/s, so none of them changes.

**Validation**: 1344 original profiles with a rule that was registered before the first device value.
**Hardware**: passed on the MX150 ([commands and result](research/turbulence-substep-500.md#hardware-qualification-746)). Isolated kernels only; no parity claim.

## A forward run with turbulence on native weather alone (#113 P7)

**Impact**: new configuration. The forward driver takes canonical weather with PBL grids as its only input in the standard mode.
**Files**: `src/simulation/timeloop/forward/{timestep,meteorology}.rs`, `src/bin/standard-run/`

No formula, kernel, random number or resource changes. A step gives the bits of the same step with host fields, which it did not read
before either. Refused before the release: weather without PBL grids, a density-gradient value for the whole domain, and a
foreign run target. Deterministic runs are unchanged.

**Validation**: [registered stage B run](standard-runs.md#result-of-the-registered-run) on an MX150, two equal runs of 6 h with 10,000
particles, all criteria met. Production composition only.

**Limits**: the [list of missing and different parts](standard-runs.md). No comparison with 11.2 and no parity claim.

## The turbulence step ends on invalid values instead of replacing them (#668)

**Impact**: runs with invalid values in the turbulence step end with an error. Valid states change at most by rounding, see below.
**Files**: `src/shaders/hanna_profiles.wgsl`, `src/shaders/langevin_update.wgsl`, `src/shaders/langevin_fused.wgsl`,
`src/shaders/hanna_params.wgsl`, `src/shaders/langevin.wgsl`, `src/shaders/turbulence_lane_inputs.wgsl`, `src/gpu/hanna.rs`,
`src/gpu/langevin.rs`, `src/simulation/timeloop/forcing.rs`, both drivers

The regime follows `turbulence_mod::hanna` and `hanna_short`: `h/|L| < 1` neutral, else `L < 0` unstable, else stable. The shaders
already had this order, but limits around it turned invalid values into results:

- Removed: the lower limits of w\* and the mixing height, the limits of every profile value, and the replacement of a non-finite
  velocity by 0. The floor of u\* stays; it belongs to #746.
- A non-finite velocity, profile or result raises the fatal word of the run. In the separated kernels the second stage raises it, too,
  because the path with host winds has no later check. Finiteness is tested by the exponent bits.
- A density gradient that is not finite is an error of the step in both drivers (`InvalidDensityGradient`).
- 1/L = 0 gives L = 99999 m as in `interpol_mod.f90:719-750`. Before it was infinity, with the same regime and the same profile.

There is no new dispatch, and the drivers allocate no new buffer. The second separated kernel binds the existing run status.
`src/physics/hanna.rs` and `src/physics/langevin.rs` follow the same rule. Their formulas are diagnostic code only: tests use them, no run does.

**Validation**: [result and limits](research/convective-pbl-63.md#device-result-668).
No comparison of a run with 11.2 and no parity claim.

**Valid states, before and after**: `1176ee50` against `f786d987`, one seed. Compared are the isolated reports of #62, #500, #630 and
#635, deterministic runs with their resources, a canonical run with three regimes and nine corpus cases.

- MX150 (Vulkan, driver 582.42): every bit is equal, except the stored L of neutral lanes (99999 m instead of infinity).
- WARP (DX12): in WIND-SHEAR-003 215 and in WIND-UNI-002 174 of 1000 particles end at another height, by at most 0.0006 m. All else is equal.
- The cause on WARP is the removed limit `max(w*, 0)`: with it alone put back, all bits return. It returns every valid w\* unchanged, so
  only the compiled arithmetic can differ. This is inferred; the compiled code was not inspected.
- The limit stays removed ([decision](https://github.com/Grodahn/flexpart-gpu/issues/668#issuecomment-8211155275)). 11.2 has none, and it would hide a negative or non-finite w\*, which the gate refuses before the profile.

## Stage-local X scaling with turbulence (#743)

**Impact**: none on existing runs; the default is still the fixed X scale. A standard forward run with canonical sources can now select
`ForwardXDisplacementScaling::StageLocalLatitude`.
**Files**: `src/simulation/timeloop/forward.rs`, `src/simulation/timeloop/config.rs`

The predictor converts mean and turbulent displacement together at the latitude of the start of the step, the corrector the half wind
difference at the latitude of the predictor, as `update_xy` (`advance_mod.f90:792-794`). The kernels already did this; only the driver
refused the mode. The legacy diagnostic route still refuses it.

**Deviation**: not in the conversion. Frame of the velocity pair and calm wind (#7, #749), order of the velocity update, local steps and height
of the second wind (#630) still differ from the original.

**Validation**: 197 rows of the unmodified 11.2 `advance` in the standard driver, two wrong rules that fail, and equal X and Y bits against the
deterministic run without forcing. [Evidence and limits](research/turbulent-x-scaling-743.md). No parity claim.

## Turbulence reads boundary-layer values at the particle (#113, P6b)

**Impact**: every run with turbulence, forward and backward, also with host surface fields. Runs without turbulence do not change.
**Files**: `src/shaders/langevin_fused.wgsl`, `src/shaders/hanna_params.wgsl`, `src/shaders/langevin.wgsl`,
`src/shaders/turbulence_lane_inputs.wgsl`, `src/shaders/pbl_sample_gate.wgsl`, `src/gpu/turbulence_inputs.rs`,
`src/simulation/timeloop/turbulence.rs`, both drivers

The kernels took u\*, w\*, 1/L and the mixing height from the south-west grid node of the particle, after the transport of the step.
They now read the sample of P6a at the start position and start time (`advance_mod.f90:190-198`, 520). Effects:

- u\*, w\* and 1/L change between the nodes, and with them the selected regime. L is formed at the particle.
- The mixing height is the largest of the nodes around the particle, so it is never smaller than before.
- In uniform fields only the rounding of the blend changes u\*, w\* and 1/L. The mixing height keeps its bits.
- A lane without valid values ends the run: an unusable node, or a position outside the grid. No transport leaves an active particle
  outside, as before: with host winds the particle stops at the edge node and stays active, with canonical weather it ends there.
- A grid with a full circle of longitude, or across the end of its longitude range, is refused with turbulence.
- Random numbers, their addresses, the Hanna and Langevin formulas and the substeps are the same.

**Deviation**: host surface fields still give one grid at the step time instead of both analyses (until #117). The profile uses the height
after the transport (#630). The original clamps a position outside the grid and does not check values.
[Contract](canonical-timeloop-meteorology.md#boundary-layer-values-at-the-particles-113).

**Measured**: revision `18e6937c` against `193db8f0` on the MX150 (Vulkan, driver 582.42), one seed. The synthetic corpus cases have uniform
surface fields and show rounding only: less than 1.7 mm in height after the run. A synthetic case with strongly varying fields (the nodes
of the P6a case `distinct`, 4096 particles, 32 steps of 64 s) shows a median difference of 136 m in height and 913 m in the horizontal
after 2048 s; at the same positions the two rules select another regime in 37% of the particle steps. This case is no estimate for
real weather.

**Validation**: the fused and separated kernels give the same reports as before with prescribed values (#62, #500, #630, #635), and a
deterministic run has the same resources and particles. Refused steps end both drivers on both paths before a result. No comparison of
a run with 11.2 and no parity claim.

## PBL derivation of `calcpar` for canonical analyses (#667)

**Impact**: none on existing runs. Only a run that asks its weather stream for PBL grids changes; no runner does yet. The host path does not change.
**Files**: `src/shaders/pbl_derivation.wgsl`, `src/shaders/native_column.wgsl`, `src/gpu/meteorology/pbl_surface.rs`,
`src/gpu/meteorology/pbl_surface/preparation.rs`, `src/simulation/weather.rs`, `src/simulation/timeloop/meteorology.rs`

u\*, 1/L, w\* and the mixing height now follow `calcpar`, `scalev`, `obukhov` and `richardson` (`getfields_mod.f90:879-1736`) on the
native columns of each analysis: virtual temperature, Richardson mixing height with 20 sublevels, excess temperature, and
the floor 1e-8 m/s of u\*. Before, canonical fields used the reduced formulas for host fields with a fallback height. A column without a
stable layer is an error. The density producer of #625 shares its column formulas with the derivation; its values keep their bits.
[Contract](canonical-timeloop-meteorology.md#surface-input-of-the-pbl-diagnosis-113).

**Deviation**: no subgrid orography excess (`LSUBGRID=1`); unsupported.

**Validation**: 10 columns of the unmodified routine and its failure case meet a rule that was registered before the first device value
([result](research/convective-pbl-63.md#device-result-667)). Both production drivers and a run on the native weather stream use the grids. No
comparison of a run with 11.2 and no parity claim.

## Boundary-layer values at the particles, sampler only (#113, P6a)

**Impact**: none on existing runs. No driver uses the sampler yet; the turbulence kernels still read the nearest cell.
**Files**: `src/shaders/pbl_particle_sample.wgsl`, `src/gpu/pbl_sample.rs`

One dispatch gives u\*, w\*, 1/L and the mixing height at the particle lanes. As in `interpol_mod.f90` (719-750, 1124-1163), the first
three are bilinear at each analysis and then linear in time, and the height is the largest of the four corners of both analyses.
[Rule and packages](pbl-turbulence-meteorology-migration.md#p6-sample-pbl-diagnostics-on-resident-particle-lanes).

**Deviation**: a position outside the grid is refused; the original clamps it. Unusable grid values are refused, too.

**Validation**: 162 queries of the unmodified routines on grids with other values in every node; the documented rule gives every word. The rule for
the device was registered before any device value. On the MX150 (Vulkan, driver 582.42) all 162 queries meet it: the largest difference
is 0.085 of its bound, and the mixing height has the same words. Isolated device stage without a driver; no parity claim.

## Fill of zero stress pairs, and a zero stress as a value (#113, Z-2 and Z-3)

**Impact**: none on existing runs. Only a bracket built with `with_pbl_surface` changes; no runner uses it yet.
**Files**: `src/shaders/surface_stress_fill.wgsl`, `src/shaders/surface_stress_cell.wgsl`, `src/shaders/pbl_surface_input.wgsl`,
`src/shaders/pbl_diagnostics.wgsl`, `src/gpu/meteorology/pbl_surface.rs`, `src/gpu/pbl.rs`

A cell with zero in both stress components gets the mean of its neighbours, in place and in the scan order of
`windfields_mod.f90:2371-2410`, for each analysis before the PBL derivation. Before, such an analysis was refused. A stress that stays
zero is a value and gives the floor of u\*. Host fields keep the estimate from the 10 m wind.
[Contract](canonical-timeloop-meteorology.md#surface-input-of-the-pbl-diagnosis-113).

**Deviation**: the floor of u\* was 1e-4 m/s; 11.2 has 1e-8 m/s. #667 adopted it.

**Validation**: 15 cases of the unmodified reader meet a rule that was registered before the first device value. Both production drivers
run with zero pairs. MX150, Vulkan. No comparison of u\* or of a run with 11.2 and no parity claim.

## Exponents of the unstable Hanna profile (#648)

**Impact**: every run with turbulence in an unstable boundary layer. Neutral and stable layers and runs without turbulence do not change.
**Files**: `src/shaders/hanna_profiles.wgsl`, `src/physics/hanna.rs`

`hanna` (`turbulence_mod.f90:338,342-346`) and `hanna_short` (577-580) write the exponents 0.33333 and 0.66666. The candidate used
1/3 and 2/3. The unstable σ and dσ\_w/dz now use the constants of the original. The slope changes by up to 2.6e-7 1/s and
σ\_w by up to 7e-6 of its value.

**Validation**: the 6048 profiles that the #500 cases use and all 4752 velocity steps are inside the unchanged rules on a GeForce MX150 (Vulkan) and
on software WGSL (WARP). The two slopes that #500 left open are resolved, and so are the two heights that
[#62](research/pbl-vertical-boundaries-62.md#reflection-adopted-641) left open. Isolated kernels only; no parity claim.
[Residuals](research/turbulence-substep-500.md#original-exponents-648).

## GPU producer of the tropopause height (#651)

**Impact**: none on existing runs. Only a run that asks its weather stream for the field prepares it; no run does yet, and nothing reads it.
**Files**: `src/shaders/tropopause_height.wgsl`, `src/gpu/tropopause.rs`, `src/simulation/weather.rs`

One pass for each analysis applies the thermal criterion of `calcpar` (`getfields_mod.f90:958-970,1111-1141`) to the native level
heights and temperatures that are already on the device. The result is the unchanged height of one model level.
**Difference**: a column without a tropopause has a status and no number; the original keeps an old value (#737). It does not end the run.

**Validation**: 222 original heights with equal bits and 6 columns without a tropopause, on a GeForce MX150 (Vulkan) and on
software WGSL (WARP), 117 of them also through the weather stream (winds zero). No consumer and no parity claim. [Report](research/tropopause-height-651.md#producer).

## Originals and contract of the tropopause height (#651)

**Impact**: none. Original results, preregistered candidate rules and the contract only; no shader or driver changes.
**Files**: `docs/research/tropopause-height-651.md`, `scripts/meteorology/tropopause.py`

FLEXPART 11.2 derives the thermal tropopause in `calcpar` (`getfields_mod.f90:958-970,1075-1141`) for each analysis, as the
height above ground of one model level. One level more than 2000 m above it decides. Without such a level the original
keeps an old value; a candidate must report the column as missing.

**Validation**: a binary32 replay selects the level of the unmodified routine in all 222 rows with a tropopause, among them 117
real ERA5 columns, with equal bits of the height. No device result and no parity claim.
## Negative humidity in prepared analyses becomes zero (#812)

**Impact**: prepared flex_extract analyses with negative specific humidity. They were rejected and are now usable.
Every analysis that was accepted before keeps its values, so no earlier result changes.
**Files**: `src/io/prepared_flex_extract.rs`

The decoder follows `readwind_ecmwf` (`windfields_mod.f90:2080-2081`): a negative value becomes zero, whatever its size.
The provenance counts and lists the cells. The canonical contract still rejects negative humidity, and the decoder still
rejects humidity above one, missing cells and values that are not a number. The decoder identities are now `v3` and `v4`.

**Validation**: three real ERA5 analyses of both Europe datasets equal an independent ecCodes decode, and the model level heights of
the 11 affected columns equal those of the unmodified 11.2 routines bit for bit. All 11 stage B analyses are unchanged.
Decoder and host geometry only: no device result and no parity claim.

## Model top after the turbulence (#644)

**Impact**: runs in which the mixing height exceeds the uppermost model level. The default limit of
the mixing height is 4500 m, so runs with a higher model top do not change. Runs without turbulence do not execute the pass.
**Files**: `src/shaders/turbulence_model_top.wgsl`, `src/gpu/turbulence_top.rs`, `src/gpu/advection_resident.rs`,
`src/simulation/timeloop/{forward,backward}.rs`, `src/simulation/timeloop/forward/operators.rs`

The turbulence could leave a particle at or above `height(nz)` until the next advection. Now the rule of
`pushpartdown` (`advance_mod.f90:625,871-898`), which the advection already follows (#198), also applies after the
turbulence of each step. The particle is placed at `height(nz) - 100*eps`. A backward run with settling ends the
trajectory instead. Margin, stop route and records are the buffers of the advection step.

**Deviation**: the candidate checks the displacements of the wind and of the turbulence one after the other, not
their sum (#630).

**Validation**: the placement and the stop equal the two `advance` rows of the unmodified 11.2 routine. The forward
and the backward driver show both routes with a mixing height above the top. Software WGSL.
[Evidence](research/pbl-vertical-boundaries-62.md#model-top-adopted-644). No parity claim.

## Originals of the transport above the boundary layer (#643)

**Impact**: none. Original results and preregistered candidate rules only; no shader or driver changes.
**Files**: `docs/research/above-pbl-references-643.md`, `scripts/turbulence/above_pbl.py`

The originals cover troposphere, transition band and stratosphere (`turbulence_mod.f90:187-227`) and the turbulent state of
a particle that leaves the boundary layer and enters it again. The state keeps its bits. The tropopause is read at one
grid point of the first memory field, without interpolation.

**Validation**: a binary32 replay gives the 1728 velocities of the unmodified routine with equal bits, and every
registered expectation for `advance` is met. No device result and no parity claim.

## PBL grids derived at the analyses and then interpolated (#113, package P5)

**Impact**: none on existing runs. Only a bracket built with `with_pbl_surface` changes; no runner uses it yet.
**Files**: `src/gpu/meteorology/pbl_surface.rs`, `src/shaders/pbl_mixing_height_bracket.wgsl`, `src/simulation/timeloop/`

With canonical surface fields both drivers derive u\*, w\*, 1/L and the mixing height at the time of each analysis and interpolate
the results, as `calcpar` and `interpol_pbl` of 11.2 do (`getfields_mod.f90:188-282`, `interpol_mod.f90:719-750`). Before, they
derived from blended fluxes. The mixing height is the larger of both analyses (`interpol_mod.f90:1142-1150`), not an interpolation.
No equation changed. The host path keeps its order. The fill of zero stress pairs (#649, Z-2) stays open and such an analysis
stays refused. [Contract](canonical-timeloop-meteorology.md#surface-input-of-the-pbl-diagnosis-113).

**Validation**: the grids of each analysis have the bits of the host path at this time; the interpolation meets the tolerance of the
temporal contract (#74, #89); a constructed case separates both orders; both production drivers on software WGSL (WARP). No
comparison with 11.2 and no parity claim.

## PBL diagnosis from canonical surface fields (#113, package P4)

**Impact**: none on existing runs. Only a bracket built with `with_pbl_surface` uses the new input; no runner does yet.
**Files**: `src/shaders/pbl_surface_input.wgsl`, `src/gpu/meteorology/pbl_surface.rs`, `src/simulation/timeloop/`

The forward and the backward driver can diagnose the PBL from the canonical surface fields of a bracket instead of
host-packed cells. The device forms the stress magnitude (`windfields_mod.f90:2407`). The equations and the order (blend, then
derive) are unchanged; 11.2 derives first (P5). An analysis with a missing flux or with a cell without stress is refused
(#649, Z-1). [Contract](canonical-timeloop-meteorology.md#surface-input-of-the-pbl-diagnosis-113).

**Validation**: equal inputs give equal bits in all seven PBL grids and in the particles of both drivers, compared with the
host path on software WGSL (WARP). No comparison with 11.2 and no parity claim.

## Corrected inputs of the PBL corpus cases (#151)

**Impact**: none on the production path. New case revisions and their weather for the original; no shader or driver change.
**Files**: `scripts/generate_pbl_grib.py`, `reference/oracle-meteorology/synthetic-grib-v2.json`, `fixtures/corpus/cases/PBL-*-R2.json`

The first revision gave the original the wrong sign of the heat flux and an inverted temperature column. The stable and
the unstable case each ran the other regime, with a mixing height of 4500 m. In the new revisions the original runs the
intended regime, and the case declares the values that it derives.

**Validation**: unmodified 11.2 runs with a logging observer, and an independent replay of the documented rule. The
[#52 verdict](research/pbl-input-equivalence-151.md) stays `INPUT_EQUIVALENCE_NOT_DEMONSTRATED`. No parity claim.

## Originals of the unstable and convective boundary layer (#63)

**Impact**: none. Crosswalk and original results only; no shader or driver changes.
**Files**: `docs/research/convective-pbl-63.md`, `scripts/turbulence/convective_pbl.py`

The crosswalk separates what the supported `CBLFLAG=0` path still lacks (#667, #668) from the skewed closure of `CBLFLAG=1` (#669).
Just above `-h/L = 5` the original gives NaN velocities, and its binary32 drift is badly conditioned far from both plumes.

**Validation**: the documented rules give the unmodified 11.2 routines in 1392 prescribed rows. One registered expectation about the
density quotient is not met and stays recorded. No device result and no parity claim.

## One reflection at the ground or at the mixing height (#641)

**Impact**: every run with turbulence inside the boundary layer changes. Runs without turbulence do not.
**Files**: `src/shaders/{langevin_update,langevin_fused,langevin}.wgsl`, `src/simulation/timeloop/config.rs`,
`src/physics/langevin.rs`, `src/validation/candidate_physics.rs`

A turbulent displacement larger than the mixing height h is first reduced to `mod(delz, h)`. The particle is then
reflected at most once, at 0 or at h, and not clamped (`turbulence_mod.f90:159-174`). Before, it was reflected up to
ten times between 0.01 m and h, which lifted it by 0.02 m at every ground reflection. The option
`langevin_min_height_m` is removed. Version 1 of the candidate profile records its value as retired.

**Deviation** (ended by #642): a particle that starts a substep above h is still brought back into the layer. The original does not
enter this routine there.

**Validation**: against the unmodified 11.2 routine the sign and the velocity memory of all 792 traced substeps are
inside the registered tolerance, and the height in 790. The other two are the registered cancellations. A run of the
production forward driver stays in the layer and conserves mass. Software WGSL.
[Evidence](research/pbl-vertical-boundaries-62.md#reflection-adopted-641). No parity claim.

## Reflection sign carried into the next turbulence update (#640)

**Impact**: every run with turbulence inside the boundary layer changes. Runs without turbulence do not.
**Files**: `src/shaders/{langevin_update,langevin_fused,langevin,convective_mixing}.wgsl`, `src/particles/mod.rs`,
`src/physics/convection.rs`

A reflection at the ground or at the mixing height no longer flips `turb_w` at once. It leaves the sign -1 in
`Particle::cbt`, and the sign multiplies the complete next vertical update: memory, noise and drift
(`turbulence_mod.f90:89-92,136-146,164-174`). The sign is particle state, so it also reaches the next time step.
A released particle starts at +1 (`initialise_mod.f90:705`); it was 0 and unread before. The standalone convective
mixing no longer writes a level index into the same word. Layout, bindings, dispatches and random numbers are unchanged.

**Validation**: in the lane classes `top-near` and `carried-sign` the sign equals the unmodified 11.2 routine in all
396 traced substeps. Height and velocity are inside the registered tolerance in 390; the other six follow a ground
reflection at 0.01 m and belong to #641. A run of the production forward driver shows that the sign after a step is
the one that the next step consumes. Software WGSL. [Evidence](research/pbl-vertical-boundaries-62.md#sign-state-adopted-640).
No parity claim.

## Owner of the zero stress fill (#649)

**Impact**: none. Contract and originals only; no consumer reads the fluxes yet.
**Files**: `docs/research/zero-surface-stress-649.md`, `scripts/turbulence/zero_stress.py`

The original fills cells with zero in both stress components from their neighbours, in place and in scan order
(`windfields_mod.f90:2371-2410`). The PBL derivation for each source analysis will own this step (#113 P5). The decoder stays unchanged.

**Validation**: the documented rule gives every word of the original reader in 15 prescribed cases and in all 11 stage B
analyses, which have no such pair. No device result and no parity claim.

## Air density and its gradient from the bracketing heights only (#647)

**Impact**: none on existing runs. No run uses the sampler yet; the Langevin drift still uses the run-wide scalar.
**Files**: `src/shaders/shared_height_density_sample.wgsl`, `src/gpu/meteorology/shared_density_sample.rs`

One dispatch samples both fields of both analyses at the particle lanes, as `interpol_mod.f90` (782-783, 798-799,
879-880, 909-924) does: separately, with the same weights, without a quotient. Height comes before time, as in all
samplers here. [Contract](research/air-density-gradient-625.md#sampler-of-the-bracketing-heights-647).

**Validation**: equal bits with the scalar route at 4, 13 and 138 heights and for all 344 original samples of #625, on
software WGSL (WARP). The hardware run is pending. Isolated device stage; no parity claim.

## Resident samples of air density and its gradient (#625, package C)

**Impact**: none. Tests and evidence for existing sampling stages; no shader changed.
**Files**: `tests/support/density_sampling.rs`

**Validation**: all 344 original samples of the eight cases on a GeForce MX150 and on software WGSL. The largest
difference is 5.2 % of the
[registered bound](../fixtures/turbulence/density-gradient-625-v1/sampling-registration.json). No parity claim.

## Surface fluxes of prepared ERA5 analyses (#624)

**Impact**: none on existing runs. No consumer reads the new fields, and files without fluxes decode as before.
**Files**: `src/io/prepared_flex_extract.rs`, `src/simulation/weather/dataset_manifest.rs`

Sensible heat flux, both surface stress components and solar radiation become canonical point values. As in
`windfields_mod.f90` (2175-2213), negative solar radiation is zero. The heat flux is positive upward here.

**Deviation**: the original fills zero stress pairs from their neighbours (2371-2410). The decoder does not and
counts them. The owner was decided later (#649).

**Validation**: all 11 stage B analyses equal an independent ecCodes decode bit for bit, two of them in CI.
Decoder evidence only. [Rules](prepared-flex-extract-decoder.md#surface-fluxes).

## Air density and its gradient in the canonical bracket (#625, package B)

**Impact**: none on existing runs. The fields are prepared only on request, and nothing requests them yet.
**Files**: `src/gpu/meteorology/shared_density.rs`, `src/gpu/meteorology/shared_uv.rs`, `src/simulation/timeloop/meteorology.rs`,
`src/simulation/weather.rs`

Both fields enter a bracket only together and only from its own prepared U/V. [Contract](canonical-timeloop-meteorology.md#air-density-and-its-gradient-625).

**Validation**: adoption, rejection and memory tests on a required adapter; a deterministic step has the same stages and
particle bytes with and without the pair.

## Air density and vertical density gradient on the device (#625, package A)

**Impact**: none on existing runs. No consumer reads the new fields; the Langevin drift still uses the run-wide scalar.
**Files**: `src/gpu/shared_height_density.rs`, `src/shaders/shared_height_density.wgsl`

A new GPU stage derives both fields for each analysis as `verttransform_mod.f90` (2019-2031, 538-599, 661-670) does:
moist density on model levels, linear remap to the common heights, difference quotient there.

**Validation**: all 1656 stored densities and 1584 gradients of the eight original cases, on a GeForce MX150 and
on software WGSL (WARP). The largest difference is 11.3 % of the
[registered rounding bound](../fixtures/turbulence/density-gradient-625-v1/device-registration.json). Isolated producer.
No parity claim.

## Admission of ICON-EU component-sum precipitation (#240)

**Impact**: accepted inputs widen exactly to the frozen #232 class. Existing inputs, ERA5/GRIB1 rules, kernels and
tolerances are unchanged.
**Files**: `src/meteorology/quantization.rs`, `src/meteorology/accumulation.rs`,
`src/meteorology/accumulation/packing_decrease/icon_eu.rs`

LSP and CP with ICON-EU component records are accepted only if the #232 rule admits them. A same-run decrease inside
its bound becomes a `+0.0` interval through the #219 projection. [Rule and limits](accumulation-contract.md#icon-eu-component-sums-232).
FLEXPART 11.2 has no ICON reader, so this is a provider mapping and no deviation from an original routine.

**Validation**: all 47 controls and 8 genuine rows with the frozen verdict, code and bound; the 6 admitted genuine rows
sampled as `+0.0` on hardware and software WGSL. No parity claim.

## Vertical turbulence substep follows FLEXPART 11.2 (#500)

**Impact**: every run with turbulence inside the boundary layer changes. Runs without turbulence do not.
**Files**: `src/shaders/{hanna_profiles,langevin_update,langevin_fused,langevin}.wgsl`, `src/physics/langevin.rs`

Four points now follow `turbulence_mod.f90` (`turbulence_pbl` 24-185, `hanna_short` 525-610) for CTL >= 0.1:

1. Neutral `hanna_short` takes `dsigwdz` without the factor `ust`. `hanna` keeps the factor, as the original does.
2. `hanna_short` uses the height before the displacement of the substep.
3. `dt/TLw` is fixed before the substeps.
4. The kernels integrate w/sigw. `Particle::turb_w` therefore has no unit; it was a velocity in m/s before.

The candidate had only about half of the drift that keeps a well-mixed tracer well mixed. At the 300 s
step of the PBL corpus cases the displacement differed from the original by 9 % RMS.
[Measurements per point](research/turbulence-substep-500.md).

**Validation**: the production and the separated kernels equal the unmodified 11.2 routines in 4752 steps of
six regimes, at most 3.05e-5 m/s apart, on a GeForce MX150 and on software WGSL. This is isolated-kernel
evidence. Concentrations are not compared yet (#64). No parity claim.

## Runtime geometry from provider half-level heights (#243)

**Impact**: none on existing runs. Schema-v2 terrain-following snapshots, rejected before, now give #30 geometry.
**Files**: `src/meteorology/vertical/{terrain_following,runtime,model_levels,motion,provenance,error}.rs`

ICON-EU `HHL` is used directly, without the FLEXPART height integration and without its `wzlev` construction.
Interior and top interface pressure and every vertical motion are refused with typed errors.
[Transformations and blocked quantities](vertical-transform.md#height-based-terrain-following-coordinates-243).
FLEXPART 11.2 has no counterpart.

**Validation**: all seven real columns of #231 equal the analytical values up to one binary32 rounding, and the frozen
bytes of the hybrid geometry are unchanged. No parity claim.

## Migration to wgpu 31 (#599)

**Impact**: none on results. No shader, layout, precision or dispatch order changed.
**Files**: `Cargo.toml`, `src/gpu/`, `src/simulation/`

A refused submission and an unfinished wait are now errors of their own and end the run.
[Changes, risks and the open hardware run](wgpu-31-migration-599.md). FLEXPART 11.2 has no counterpart.

**Validation**: nine corpus cases give the same particles and metrics with both versions, on software WGSL. No parity claim.

## One complete validation for each immutable snapshot (#586)

**Impact**: none on results. Checks changed their place, no value, buffer or dispatch.
**Files**: `src/meteorology/{identity,snapshot}.rs`, `src/meteorology/vertical/{model_levels,pressure}.rs`,
`src/gpu/shared_height.rs`, `src/gpu/meteorology/shared_uv.rs`, `src/simulation/timeloop/meteorology.rs`

An `IdentifiedSnapshot` keeps the proof that its data are valid. Later consumers check only what depends on them.
[Which checks stay, and the cost](benchmarks/snapshot-validation-586-v1.md). FLEXPART 11.2 has no such validation.

**Validation**: counted validations, rejections for plain, identified and validated data, and bit-identical particles,
ledgers and winds on the production path. No parity claim.

## Execution of one population in cohorts (#577)

**Impact**: none on existing runs. A new, separate entry runs a deterministic population in parts.
**Files**: `src/simulation/timeloop/cohorts.rs`, `src/simulation/timeloop/forward.rs`,
`src/simulation/timeloop/forward/ledger.rs`, `src/release/injection.rs`, `src/bin/m1-scale-run/cohorts.rs`

FLEXPART 11.2 has no cohorts. Identity, mass bits, release position and random address of a particle follow from
the complete allocation. The exact ledger digits of the cohorts are added before the conversion to kilograms.
[Contract, limits and open hardware run](cohort-scheduler.md).

**Validation**: bit-identical final particles and equal ledgers against the ordinary driver for five partitions of
four releases, on software WGSL. No parity claim.

## Wind lanes packed in storage order (#571)

**Impact**: none on results. Lanes, digests, prepared winds, particles and ledgers keep every bit.
**Files**: `src/gpu/shared_height.rs`, `src/gpu/shared_height_w.rs`, `src/meteorology/vertical/runtime.rs`,
`src/bin/m1-scale-run.rs`

The host writes the upload lanes of U, V and W plane by plane instead of column by column, and the bundle reader
decodes each field directly from the verified bytes. No equation and no check changes.

**Validation**: lanes and first rejections against the column loop, 24 cases of #466, five cases of #446 and
1,000,000 particles over 24 h, all bit-identical ([report](benchmarks/meteorology-packing-571-v1.md)). No parity claim.

## Large meteorology digests computed with ring (#587)

**Impact**: none on results. Same SHA-256, another implementation.
**Files**: `src/content_digest.rs`, `src/meteorology/content_identity/binary.rs`, `src/gpu/vertical/provenance.rs`, `src/io/prepared_flex_extract.rs`, `src/bin/m1-scale-run.rs`

Encodings, framing and recorded digests do not change. [Measurement and rejected alternatives](benchmarks/sha256-587-v1.md).

**Validation**: published vectors, the vectors and nine analyses of #553, and equal particles and ledgers of stage B
with 1,000,000 particles. No parity claim.

## Weather stream for native prepared analyses (#579)

**Impact**: none on results. The preparation of `m1-scale-run` moved into the library, and its calls and their order are unchanged.
**Files**: `src/simulation/weather.rs`, `src/simulation/weather/prepared_dataset.rs`, `src/bin/m1-scale-run.rs`

A run can read `complete.grib` with the decoder of #540 instead of the `member.f32` bundles, only on request.
[Interface, rules and open acceptance](native-weather-loader.md).

**Validation**: equal identities, prepared winds, particles and ledgers with both readers on the production path.
No parity claim.

## MVP GRIB2 and NetCDF readers removed (#519)

**Impact**: none on results, no removed item had a caller.
**Files**: `src/io/mod.rs`; removed: `src/io/grib2.rs`, `src/io/netcdf.rs`, `src/io/vertical_transform.rs`

The readers wrote level ids into `heights_m`, and the transform averaged the heights of all columns. The canonical
decoders stay as they are ([decision and remaining inputs](research/m2-operational-meteorology.md#f-legacy-readers-519)).

**Validation**: builds with `eccodes` and with `netcdf`, decoder suites with their rejections, and the CI suites on
software WGSL. No parity claim.

## Unused legacy driver resources removed (#518)

**Impact**: none on results, no removed item had a caller.
**Files**: `src/simulation/timeloop/{forward,error}.rs`, `src/simulation/timeloop/forward/meteorology.rs`, `src/gpu/workgroup.rs`;
removed: `src/io/grib2_async.rs`, `src/gpu/pbl_reflection.rs`, `src/shaders/pbl_reflection.wgsl`

The forward driver loses its single-wind setup and its GRIB prefetch. The standalone reflection kernel is gone; the
reflection stays inside the turbulence substep loops ([origin and differences](../src/shaders/langevin_update.wgsl)).
The variable `FLEXPART_WG_SIZE_PBL_REFLECTION` no longer exists.

**Validation**: forward and backward time loops with and without validation and compaction on software WGSL.
Production-path integration evidence, no parity claim.

## A release fraction that rounds to one belongs to the next cell (#565)

**Impact**: release corners just below a cell edge are admitted. Every position that was valid before keeps its bits.
**Files**: `src/coords/mod.rs`, `src/release/injection.rs`, `src/bin/corpus-run.rs`

The host split of a release coordinate now carries like the transport kernels (#538). The physical domain is
unchanged ([contract and remaining conflict](release-injection.md#production-release-boundary)). FLEXPART 11.2
has no such split value. Production-path integration evidence, no parity claim.

## A missing mass audit is found by the next one (#530)

**Impact**: none for complete runs, their particles and ledgers are bit-identical.
**Files**: `src/shaders/forward_mass_ledger.wgsl`

The completion counters prove the eight passes before the audit, but not the audit itself. If it did not run in a
step without a release or an exit, the next audit closed all balances and the run was accepted. A state that was
invalid only in the step without an audit stayed unknown. The audit now accepts a step only directly after the
accepted step before it. It refuses a gap with code 5 and lane 8. No buffer, dispatch or host wait was added.

**Validation**: the audit left out in the first, a middle and the last step, without a host readback in between
([tests](../src/gpu/meteorology/pass_completion_tests.rs), [report](benchmarks/missing-audit-530-v1.md)). Production-path integration evidence, no parity claim.

## Reused intermediate buffers of the forward transport (#548)

**Impact**: none, the particles and the ledger are bit-identical.
**Files**: `src/gpu/advection_resident.rs`, `src/gpu/meteorology/shared_wind.rs`, `src/simulation/timeloop/{forward,backward}.rs`,
`src/simulation/timeloop/forward/operators.rs`, `src/shaders/{advection_predictor_query,advection_corrector}.wgsl`

The query lanes, sampled winds and predictor state (104 bytes per particle) belong to the forward run and are no
longer allocated in every step. Each step writes them completely before it reads them. The owner word of a
predictor lane now also names the step, so the stage-local X mode does not accept the state of an earlier step.
FLEXPART has no such buffers. The backward driver still allocates new ones.

**Validation**: reused, poisoned and new buffers give equal bits
([tests](../src/gpu/meteorology/transport_scratch_tests.rs), [report](benchmarks/transport-scratch-548-v1.md)).
Production-path integration evidence, no parity claim.

## Versioned binary identity of canonical meteorology (#553)

**Impact**: none on results. New runs record other meteorology digests than before and name their scheme.
**Files**: `src/meteorology/content_identity.rs`, `src/meteorology/identity.rs`, `src/meteorology/vertical/provenance.rs`,
`motion.rs`, `src/gpu/meteorology.rs`, `src/gpu/meteorology/resident.rs`, `src/gpu/precipitation_members.rs`,
`src/gpu/vertical/provenance.rs`

Snapshots and native vertical motion get SHA-256 of a frozen binary encoding (`canonical-binary-v1`) instead of
SHA-256 of their JSON text. The JSON identity stays for the verification of older evidence, which is not changed.
Values, buffers, shaders and dispatches are the same ([format](meteorology-content-identity.md),
[report](benchmarks/meteorology-identity-553-v1.md)). Production-path integration evidence, no parity claim.

## A cell fraction that rounds to one belongs to the next cell (#538)

**Impact**: runs that ended with `code 1` now finish. Every position that was valid before keeps its bits.
**Files**: `src/shaders/advection_predictor_query.wgsl`, `advection_corrector.wgsl`

A particle that crossed a west or south cell edge by at most 2^-25 of a cell got the fraction 1.0, because
binary32 has no closer value. The next wind sample refused it, and the whole run ended. The kernels now store
the edge itself: fraction 0 of the cell that starts there. The place moves by at most 2^-25 of a cell, which is
one rounding of the fraction. Decisions about exits, the admission of the sampler and the checks of invalid
values are unchanged. FLEXPART 11.2 keeps one binary64 position and has no such split value
([report](benchmarks/cell-fraction-538-v1.md)). Production-path integration evidence, no parity claim.

## Native uploads end with the preparation (#542)

**Impact**: none, all particles, ledgers and prepared winds are bit-identical.
**Files**: `src/gpu/shared_height.rs`, `src/gpu/shared_height_w.rs`, `src/bin/m1-scale-run.rs`

`PreparedSharedHeightW::release_native_uploads` gives up the native U/V and W uploads after the device has
reported every column of U, V and W as complete. An incomplete preparation releases nothing, and a released
source cannot be prepared again. No time step waits for this, and shaders and dispatches are unchanged
([report](benchmarks/native-uploads-542-v1.md)). Production-path integration evidence, no parity claim.

## Snapshot identity without a complete text buffer (#547)

**Impact**: none on results. All recorded identities and particles are the same.
**Files**: `src/meteorology/vertical/provenance.rs`

The compact JSON text of a snapshot or of the native vertical motion goes to SHA-256 in blocks instead of
one buffer of up to 64 MiB. Bytes, hash and error are the same.

**Validation**: recorded fixture hashes, special values, block borders and a late encoding error; nine real
analyses with equal hashes; stage B of #466 with 1,000,000 bit-identical particles
([report](benchmarks/snapshot-identity-547-v1.md)). No parity claim.

## Bracket adoption without copies and empty planes (#541)

**Impact**: none, all particles, ledgers and prepared winds are bit-identical.
**Files**: `src/gpu/meteorology.rs`, `src/gpu/meteorology/shared_uv.rs`, `shared_w.rs`, `resident.rs`

An adopted bracket of prepared winds keeps metadata only. It no longer copies the snapshots and fields and
creates no level planes. The scalar query routes create the planes for each sample. Checks, shaders and
dispatches of the transport are unchanged ([report](benchmarks/bracket-resources-541-v1.md)). Production-path
integration evidence, no parity claim.

## Deposition resources only for enabled operators (#546)

**Impact**: none, all particles and probabilities are bit-identical.
**Files**: `src/simulation/timeloop/config.rs`, `src/simulation/timeloop/forward.rs` and its modules

`ForwardTimeLoopConfig::deposition` names the deposition operators of a run. A disabled operator has no
device buffers, pipeline or host scratch, and a step that supplies forcing for it is refused. Deterministic
runs never have one. The default of the standard mode keeps both, because its callers may supply nonzero
forcing in any step; zero forcing still only skips the dispatch. Shaders and formulas are unchanged
([report](benchmarks/deposition-resources-546-v1.md)). Production-path integration evidence, no parity claim.

## A failed forward step ends the run (#511)

**Impact**: particles are bit-identical. A forward run no longer restores the particles after a failed step.
**Files**: `src/shaders/{advection_predictor_query,advection_corrector,advection_step_guard,langevin,langevin_fused,forward_release,forward_mass_partial,forward_mass_ledger}.wgsl`,
`src/gpu/{advection_resident,release,retirement_records}.rs`, `src/simulation/timeloop/forward.rs` and its modules

The driver keeps one particle population and changes it in place. Two complete copies and the publication
pass of each step are gone. A failure ends the run: no result is available then or later, and a new run is
needed ([contract](GPU_CONTRACT.md#a-failed-forward-step-ends-the-run)). FLEXPART 11.2 also stops on an
inconsistency (`particle_mod.f90:232,333`, `interpol_mod.f90:144-149`).

The mass ledger cannot compare populations any more. Each slot has a retirement record, and the exits are
compared with the booked stock ([contract](mass-ledger.md#retired-slots-on-one-population)). Tolerance and
rejection codes are the same. The reference is stricter: an equal error of all sums of 6.1e-5, which was
accepted, is now refused in the first step. The backward driver keeps its private copy and its commit.

**Validation**: injected faults, bit-identical particles of #199 and #466
([report](benchmarks/terminal-errors-511-v1.md)). Production-path integration evidence, no parity claim.

## Proof that every pass of a forward step ran (#530)

**Impact**: none for complete steps, their particles are bit-identical.
**Files**: `src/shaders/{pass_completion,transport_particle_query,shared_height_wind_sample,advection_predictor_query,advection_corrector,advection_step_guard,forward_mass_partial,forward_mass_combine,forward_mass_ledger}.wgsl`,
`src/gpu/advection_resident.rs`, `src/simulation/timeloop/forward/ledger.rs`

The transport passes and the mass sums count their finished workgroups on the device. The ledger compares
the counters with the dispatches of the whole run and refuses a difference with the new code 5. A pass that
did not run left no trace before.

**Validation**: each of the eight passes left out, and each with one workgroup less, after a complete first
step ([tests](../src/gpu/meteorology/pass_completion_tests.rs)). No parity claim.

## Independent expected stock in the forward mass ledger (#509)

**Impact**: particles are bit-identical. The ledger refuses systematic errors that it accepted before.
**Files**: `src/shaders/{exact_mass_sum,forward_mass_partial,forward_mass_combine,forward_mass_ledger}.wgsl`,
`src/simulation/timeloop/forward/ledger.rs`

The ledger used its own previous sum as the expected airborne stock. An equal error of all device sums
therefore cancelled. The expected stock is now the injection that the release producer books from the
host payload, minus the credited exits ([contract](mass-ledger.md#independent-inventory)). Clauses,
tolerance, rejection codes and the meaning of stored masses are the same.

**Validation**: injected faults on the previous and the new ledger, a run of 240 steps without a
residual, and bit-identical particles ([report](benchmarks/mass-ledger-booking-509-v1.md)).
Production-path integration evidence, no parity claim.

## Snapshot identity during preparation (#486)

**Impact**: none on results. Preparing one analysis no longer hashes its snapshot three times.
**Files**: `src/meteorology/identity.rs`, `src/meteorology/vertical/{provenance,model_levels,motion}.rs`,
`src/gpu/shared_height.rs`, `src/gpu/shared_height_w.rs`

Geometry reconstruction and the uploads of U, V and W use the identity that an `IdentifiedSnapshot`
computed once from its immutable data. A plain `Snapshot` is still hashed in each step. The hash
function, the recorded identities, the comparisons, the reconstruction and all prepared values are
unchanged.

**Validation**: counted hashes, rejected changes of one wind value, one level coordinate and the time
stamps, and 24 bit-identical cases of #466 on Vulkan
([report](benchmarks/snapshot-preparation-486-v1.md)). No parity claim.

## Transport status for the whole run (#510)

**Impact**: none for runs without a failure, their particles are bit-identical.
**Files**: `src/gpu/advection_resident.rs`, `src/simulation/timeloop/{forward,backward}.rs`,
`src/simulation/timeloop/forward/operators.rs`

A transport failure now refuses all later steps of the run on the device. Before, each step started
with a new, cleared status. The forward ledger already refused later steps. The backward driver
accepted a retry after a failed step; it now refuses it. No kernel changed. The GPU contract states
that a clean status is no proof of execution.

**Validation**: device tests with failures in the sampling and in the corrector, two later steps in
the same submission, a change of the meteorology and a backward retry; bit-identical particles
against the previous revision ([report](benchmarks/transport-status-510-v1.md)). No parity claim.

## Exact sums in the forward mass ledger (#505)

**Impact**: particles are bit-identical. The ledger accepts correct steps that it refused before.
**Files**: `src/shaders/{exact_mass_sum,forward_mass_partial,forward_mass_combine,forward_mass_ledger}.wgsl`,
`src/simulation/timeloop/forward/ledger.rs`, `src/simulation/timeloop/forward.rs`

The ledger compares a transfer with the difference of two inventories. It rounded both to `f32` and
could not see the exit or release of one particle in a large population. It now adds the stored
masses as integers ([method](mass-ledger.md#exact-mass-sums)). The clauses, the tolerance of `1e-4`
of the transfer, the zero rule and the rejection codes are the same.

A release that `f32` could not resolve next to the inventory, such as 1 kg into 1e8 kg, is now
accepted. The reported inventories are the exact sums, so they differ from the earlier values by the
former rounding.

**Validation**: exact reference sums from the stored masses at 100,000 and 1,000,000 particles,
injected faults, and bit-identical particles against the previous revision
([report](benchmarks/mass-ledger-accuracy-505-v1.md)). Production-path integration evidence, no
parity claim.

## FLEXPART 11.2 line anchors in unbound sources (#498)

**Impact**: none, comments only. **Files**: meteorology, precipitation, release, species
and settling sources that are not bound by the M1 registration

All line numbers point to FLEXPART 11.2. The cited blocks are textually equal in both releases,
except `find_grid_indices` and `find_grid_distances`, which now clamp to the grid; the candidate
rejects such coordinates.

**Validation**: the sources are identical without comments, and the existing tests pass. No parity
claim.

## FLEXPART 11.2 references for convection, sampling and operator order (#497)

**Impact**: none, comments only. **Files**: `src/simulation/timeloop.rs`,
`src/physics/convection.rs`, `src/gpu/{convection,gridding}.rs`,
`src/shaders/{convective_mixing,concentration_gridding}.wgsl`

The time-loop documentation shows the operator order of `timemanager` next to the candidate order.
Wet deposition follows `getfields` in the original; a comment there still says the opposite.

**Validation**: the sources are identical without comments, and the existing tests pass. No parity
claim.

## FLEXPART 11.2 references for deposition (#496)

**Impact**: none, comments only. **Files**: `src/shaders/{dry,wet}_deposition.wgsl`,
`src/gpu/{deposition,wet_deposition}.rs`, `src/physics/{deposition,wet_scavenging}.rs`,
`src/simulation/timeloop/forcing.rs`

The diagnostic wet scavenging coefficients are labelled as the FLEXPART 10.x scheme and the 11.2
scheme is described next to them (#33). The dry velocity module states that its relative
diffusivity is the inverse of the FLEXPART species value (#36).

**Validation**: the sources are identical without comments, and the existing tests pass. No parity
claim.

## FLEXPART 11.2 references for the PBL diagnosis (#495)

**Impact**: none, comments only. **Files**: `src/shaders/pbl_diagnostics.wgsl`,
`src/gpu/pbl.rs`, `src/io/pbl_params.rs`, `src/pbl/mod.rs`

The shader header names the routines in `getfields_mod.f90` and lists the differences. One was not
documented before: the original convective velocity scale divides the heat flux by `cp` only, the
candidate by `rho cp`. Owner of the inputs: #113, of the profile method: #63.

**Validation**: the sources are identical without comments, and the existing tests pass. No parity
claim.

## One source for the Hanna profile and the Langevin update (#491)

**Impact**: none; the compiled kernels are the same.
**Files**: `src/shaders/{hanna_profiles,langevin_update,hanna_params,langevin,langevin_fused}.wgsl`,
`src/gpu/{hanna,langevin,langevin_fused}.rs`

The production and validation kernels compile one shared source instead of textual copies. Its
header names the FLEXPART 11.2 routines (`turbulence_mod.f90`) and lists the known differences.
Two of them were not documented before: the neutral `dsigwdz` of `hanna_short` (561-563) and the
height at which `hanna_short` is evaluated (176-180). The entry of 2026-03-06 below calls this
call an exact match; that is not correct. No formula changed; #500 owns the decision.

**Validation**: canonical comparison of the compiled modules before and after, Hanna, Langevin,
forward (both modes) and backward device tests on software WGSL. No parity claim.

## Prepared winds checked once per bracket (#476)

**Impact**: none on accepted results; fixed device time of canonical transport.
**Files**: `src/shaders/shared_height_wind_qualification.wgsl`,
`src/shaders/shared_height_wind_sample.wgsl`, `src/gpu/meteorology/shared_wind.rs`

FLEXPART prepares a wind field once and then only reads it (`getfields_mod.f90:159-165`).
The device now checks status and values of all prepared columns in the first step of a bracket,
not in every step, and every step reads that verdict on the device. Equations, sampling, query
checks and reason codes are the same.

One rejection is stricter: if a bracket is used before its preparation is submitted, all steps of
this bracket are rejected, also after a late submission. Before, a later step could succeed.

**Validation**: device tests with invalid, missing and late preparation, bitwise repetition of the
24 science cases of #466 and the five M1 cases. No new parity claim. See
[the report](benchmarks/wind-qualification-476-v1.md).

## Cohort accumulation contract version 2 (#484)

**Impact**: none on current results; no production path uses the contract yet.
**Files**: `src/output/accumulation.rs`, `src/output/dyadic.rs`,
`schemas/scientific-output-v1.schema.json`,
`fixtures/output/one-cell-cohort-fixed-point-v2.json`.

The per-cell bound is now `floor(B * S + E / 2)`, which includes half a quantum
of rounding for each of the `E` contributions, and the scale is chosen from it.
Version 1 used the rounded physical bound and could reject legitimate cells. An
accuracy that needs more than the 63-bit scale limit is refused; version 1
capped the requirement and admitted a quantum that was too coarse. Contributions
are declared per quantity, because deposition follows the model step and not the
output sampling. The documented WGSL addition reports the wrap of
`high_add + carry`, and a rejected cohort merge leaves the totals unchanged.

Lane layout, quantum, rounding point and decoded values are unchanged. Version 1
datasets stay readable and the #170 fixture is untouched.

**Validation**: analytical only. `cargo test --test output_accumulation_hardening`,
`cargo test --lib output::`. See
[the contract](output-accumulation.md#contract-versions).

## Additive cohort accumulation representation (#170)

**Impact**: none on current results; it fixes how additive output fields are
accumulated and how a partitioned population assembles. **Files**:
`src/output/accumulation.rs`, `src/output/schema.rs`,
`fixtures/output/one-cell-cohort-fixed-point-v1.json`.

Additive produced fields accumulate as unsigned 64-bit quantum counters with a
binary scale, built from two 32-bit WGSL atomics plus a fault word. Quantization
happens once per particle sample, so the assembled total is identical for any
cohort partition and any completion order. The scale is the finest one whose
worst case still fits a lane: a range failure is detected and fails closed, a
coarse quantum loses mass silently.

This supersedes the `u32` mass atomic of `src/gpu/gridding.rs`, which quantizes
with a decimal scale of `1e6` and saturates at `0xffffffff`. That accumulator
holds `4.29e3 kg s`, while one cell of a 1 kg, 3 h window envelope needs
`1.08e4 kg s`; saturation also lost mass without reporting it. #41 owns the
production path that replaces it.

Normalized fields (concentration, deposition area density) are derived once from
the assembled population total and are never accumulated per cohort, so no
cohort-dependent division enters a published field.

**Validation**: analytical only. `cargo test --test output_accumulation`,
`cargo test --lib output::accumulation`. See
[the contract](output-accumulation.md).

## Produced-output units and geometry evaluation (#40)

**Impact**: none on current results; it fixes how produced output datasets are
expressed. **Files**: `src/output/`, `schemas/scientific-output-v1.schema.json`.

The produced-output contract stores SI kilograms: `kg s` for the airborne
residence-time integral, `kg m-3` for time-averaged concentration and `kg m-2`
for deposition. FLEXPART 11.2 writes the same physics scaled by `1e12`, as
`ng m-3` and `1e-12 kg m-2` (`netcdf_output_mod.f90:139,569`). A comparison
against reference fields must apply that factor; no other difference is implied.

Cell area and volume are evaluated in binary64 with `std` constants, while the
reference evaluates `outgrid_mod.f90:211-228` in binary32 with
`pi=3.14159265`. The relative difference is of order `1e-7`, far below any
scientific threshold, but it exceeds the `1e-12` self-consistency bound this
contract uses to audit stored geometry against its own metadata.

**Validation**: analytical only. `cargo test --test scientific_output`,
`cargo test --lib output::`. See [the contract](scientific-output.md).

## Transport winds from the two bracketing levels only (#471)

**Impact**: none on results; memory and time of canonical transport.
**Files**: `src/shaders/shared_height_wind_sample.wgsl`, `src/gpu/meteorology/shared_wind.rs`,
`src/gpu/advection_resident.rs`

Both Petterssen stages now sample U, V and W in one kernel, in the order of
`interpol_wind_meter` (`interpol_mod.f90:1656-1708`): level pair, horizontal, vertical, time.
Before, every component was interpolated horizontally on all levels, with buffers per level.
Equations, operation order, tolerances and endpoint handling are those of #87, #88 and #89.

One reason code can differ in a step that is rejected in both versions: a nonfinite value on a
level that a particle does not need no longer marks its lane with reason 8. The preparation
check covers all levels and still rejects the whole step.

Known deviation, unchanged: FLEXPART multiplies by `1./(h2-h1)` (`interpol_mod.f90:411-434`),
#88 divides by the difference.

**Validation**: bitwise device comparison with the previous route, the 24 science cases of
#466 and the five M1 cases. No new parity claim. See
[the report](benchmarks/transport-sampling-471.md).

## Forward ledger audit without an early return before barriers (#348)

**Impact**: none on results; avoids a crash and wrong execution on Windows WARP.
**Files**: `src/shaders/forward_mass_ledger.wgsl`, `src/simulation/timeloop/forward/ledger.rs`

A rejected ledger now passes all workgroup barriers with an empty particle scan
and returns before it writes anything. Equations, tolerances and checks are the same.
The audit pipeline also skips the generated zeroing of workgroup memory, which the
shader overwrites before any read; it made WARP compile for about 30 s.

**Validation**: device execution, not parity evidence. All nine ledger cases give
identical records with the old and new shader on NVIDIA Vulkan. The deposition and
ledger tests pass on WARP. See [the attribution](warp-crash-348.md).

## Pinned `logf` in the hypsometric height integration (#424)

**Impact**: native model-level and interface heights on every platform.
**Files**: `src/meteorology/vertical/model_levels.rs`, `src/meteorology/vertical/pinned_logf.rs`

The pressure and temperature logarithms of the layer thickness
(`verttransform_ecmwf_heights`) now return the words of the pinned `logf` (glibc 2.43)
instead of those of the platform. On Windows this changes about 5 % of these logarithms
by one ULP. The M1 heights above ground are now bit-equal to FLEXPART 11.2, and full W,
X-slope and Y-slope have no exceedance of the unchanged rule. Shaders, tolerances and
schemas are unchanged. See [the paired result](research/m1-pinned-logf-424.md).

## RRINT=1 member timing in FLEXPART 11.2 (#212)

With `numpf=3`, FLEXPART 11.2 uses the RRINT=1 members of flex_extract 7.1.2 one
meteorological interval too late in forward runs. In backward runs their order
inside each interval is reversed. RRINT=1 input stays rejected. The RRINT=0 path,
production calculations and tolerances do not change; see
[the #212 note](research/rrint1-numpf3-timing-11.2-212.md).

## Canonical JSON samples round through binary64 (#422)

**Impact**: input values of snapshots read from JSON.
**Files**: `src/meteorology/field.rs`

`Field::values` now rounds each decimal sample to binary64 and then to binary32. This
gives the words of the 11.2 GRIB reader and of the native ERA5 decoder. Before, the
text was rounded directly to binary32, which selected the other neighbor at exact
binary64 ties.
On the three M1 analyses this changes 91,114 specific-humidity samples by one ULP
and no other field. All nine committed snapshot fixtures keep every sample.
Serialized bytes, schema, shaders and tolerances are unchanged. See
[the paired result](research/m1-json-rounding-422.md).

## Native ETEX release mass in kilograms (#392)

FLEXPART 11.2 reads the `MASS` of the timed ETEX release in kilograms. The ETEX mini and
real configurations change from `3.4000E+05` to `3.4000E+02`, the published 340 kg. The
ETEX comparisons read native `grid_conc` as ng/m³ instead of pg/m³ and reject output of a
release that is not 340 kg. They also scale the candidate mass by 1e15 pg/kg instead of
1e12, which made its station values 1,000 times too small. The candidate already released
340 kg; no production calculation, shader, tolerance or verdict changes.

ETEX original runs before this change used `3.4000E+05`, including the two ETEX mini runs
of 2026-09-16 below. These records stay as written. See
[the proof and the affected evidence](science/forward-release-mass.md#timed-etex-release-392).

## Retired FLEXPART 11.1 and Jammy references

FLEXPART 11.2 in `resolute-eccodes-2.34.1` is the only reference. The 11.1 fixtures,
runners, selectors and the Ubuntu 22.04 toolchain are removed; their evidence stays in Git
at revision [`9634d1b0`](https://github.com/Grodahn/flexpart-gpu/tree/9634d1b08de0d4544953db4d21bc9520ac7339a1).
No production calculation, tolerance, reference value or admission changes. The accumulated-field
provenance (`PINNED_ACCUMULATION_FIXTURE_SHA256`) now names the 11.2 fixture
`contract-v2.json` (`aa6ed15a…`) instead of `contract-v1.json` (`4bf7d901…`); the files differ
only in the path of their source fixture.

## FLEXPART 11.2 as default reference (#327)

FLEXPART 11.2 in `resolute-eccodes-2.34.1` replaces 11.1 as the default of
selectors, runners, fixture consumers and CI. No production calculation,
tolerance or fixture changes, and no result becomes a parity claim. See
[the cutover record](https://github.com/Grodahn/flexpart-gpu/blob/9634d1b08de0d4544953db4d21bc9520ac7339a1/docs/reference-cutover-327/README.md).

## FLEXPART 11.2 placement precision (#375)

The #204 decision is renewed for FLEXPART 11.2: split-cell X/Y and binary32
AGL height are retained for the deterministic, non-crossing Scenario 8
envelope under the unchanged conditional comparison. No tolerance is added and
no production calculation changes; trajectory acceptance stays with #292. See
[the #375 note](research/transport-precision-11.2-375.md).

## Independent ERA5 trajectory registration (#292)

Five deterministic ERA5 cases have finite error budgets for every predictor and
corrector position. The budgets follow from prepared fields and arithmetic, not
from trajectories. No production calculation changes, no trajectory is scored,
and the maintainer accepted the scientific ceilings and the registration (#297).
#445 adds the missing proof for the exit step, the complete dependency list and
the execution identity, and corrects the rationale of the ceiling. No case or
limit changes. #460 changed five bound sources without an effect on a calculation, so
the text is bound again. The maintainer accepted it in #463; #446 owns the execution. See
[the registration report](research/m1-trajectory-registration-292.md).

## Paired execution of the registered ERA5 trajectories (#446)

FLEXPART 11.2 and the GPU ran the five registered cases A to E in pairs on an MX150 with
Vulkan. All positions, fates, masses and projections pass the unchanged registered rules;
the largest error uses 42.7 % of its budget. No production calculation, case or limit
changes. The verdict covers only these cases. See
[the validation report](research/m1-validation-446.md).

## Acceptance of milestone M1 (#263)

All eight gates of #263 pass on the committed evidence, so M1 is accepted for the five
registered cases. No production calculation, case, limit or earlier verdict changes. The
historical case `M1-ERA5-DET-320` stays unscored with its open finding (#465). The project
status stays `NONPASSING`, and no FLEXPART parity is claimed. See
[the acceptance report](research/m1-acceptance-263.md).

## Time resolution of an adopted bracket (#475)

A transport step resolves its times and weights from the metadata that the bracket
validated at its construction, instead of reading all wind values of both snapshots
again. The checks, their errors, the weights and all results are unchanged. FLEXPART
11.2 also compares only two times while the fields are in memory
(`getfields_mod.f90:159-165`). A V series that does not match across the snapshots is
now rejected when the bracket is built and no longer at its adoption. See
[the report](benchmarks/step-time-resolution-475-v1.md).

## Snapshot identity at bracket adoption (#473)

An adopted meteorology bracket uses the snapshot identity that was computed once from
the immutable data, instead of hashing each snapshot four times. The hash function, all
recorded identities, field values, interpolation and preparation are unchanged. Three
sources that the M1 registration binds change, so a new registered M1 execution needs a
new binding and its acceptance; the accepted evidence stays valid for its commit. See
[the report](benchmarks/bracket-adoption-473-v1.md).

## GRIB2 producer and reader compatibility (#357)

The unmodified 11.2 reader stores LSP, CP, SD and TCC of flex_extract 7.1.2
GRIB2 output correctly only when both the conversion and the reader use
ecCodes 2.34.1. That exact pair is admitted for the opt-in
`resolute-eccodes-2.34.1` reference. The #346 `REJECT` stays in force and also
holds for the 2.34.1 reader, because the factor 1000 is in the file. No
conversion, tolerance or production calculation changes; see
[the #357 note](research/grib2-compatibility-matrix-357.md).

## FLEXPART 11.2 GRIB2 CP admission (#346)

The maintainer decided `REJECT` for flex_extract 7.1.2 GRIB2 output converted
by ecCodes 2.24.2 under FLEXPART 11.2. Every 11.2-bound run and paired
comparison rejects this class fail-closed. No `/1000` conversion is
admitted, so no deviation from the 11.2 reader is introduced. GRIB1 stays
accepted, and the other GRIB2 classes stay unresolved (#357). No production
calculation changes; see [the #346 note](research/grib2-cp-units-admission-11.2-346.md).

## FLEXPART 11.2 precipitation references (#334)

Re-executing the #202, #119 and #211 controlled inputs through unmodified
FLEXPART 11.2 leaves the `numpf=1` member mapping and time sampling unchanged.
11.2 no longer divides GRIB2 CP by 1000: for flex_extract 7.1.2 GRIB2 output
converted by ecCodes 2.24.2 it stores CP at 1000 x the prepared mm/h. The
#211 `/1000` handoff therefore no longer describes the 11.2 reference, and
the 11.2 admission of that class is blocked on #346. No production
calculation changes; see [the 321-C note](research/grib2-cp-units-11.2-334.md).

## FLEXPART 11.2 stochastic validation instrument (#323)

The separate seedable validation executable selects and reports the initial
RNG state on the qualified fresh point-release path. Default mode reproduces
the pristine logical outputs. The original source and RNG algorithms remain
unchanged outside the versioned initialization-only patch. See the
[stochastic identity contract and execution evidence](oracle-stochastic-identity-11.2.md).

## Release seed of the stochastic validation instrument (#444)

Version 2 of the instrument also derives the initial `ran1` seed of `releaseparticles`
from the requested identity (`initialise_mod.f90:110`). Without an identity the seed stays
-7. The random generators, distributions, number and order of the draws and the release
physics are unchanged, and version 1 stays available. See
[version 2](oracle-stochastic-identity-11.2.md#version-2-release-seed-444).

## ECMWF binary32 full-level pressure (#314)

Canonical hybrid geometry averages adjacent A and B coefficients before
computing full-level pressure, matching the pinned FLEXPART reader's
binary32 multiply and addition. The real ERA5 initializer column matches all
137 original pressure words and retains nine height residuals with maximum
0.0001220703125 m. The fresh native geometry comparison passes. The prepared
wind comparison retains V and terrain-slope discrepancies under the existing
policies. See the [replay and handoff](https://github.com/Grodahn/flexpart-gpu/blob/9634d1b08de0d4544953db4d21bc9520ac7339a1/docs/research/m1-full-level-pressure-314.md).

## Prepared ERA5 winds on the frozen M1 support (#294)

The paired comparison detects prepared U/V/W differences against FLEXPART 11.1
for M1-ERA5-DET-277. Native winds, geometric W before remapping and the
zero-slope W comparison meet their existing checks. Some remapped U/V and
both directional W slope contributions exceed the prepared velocity policy.
See the [prepared wind study](https://github.com/Grodahn/flexpart-gpu/blob/9634d1b08de0d4544953db4d21bc9520ac7339a1/docs/research/m1-prepared-wind-294.md) for the
paired evidence and the scope of the comparison. The production calculation
is unchanged.

## Stage-local regional Petterssen X scaling (#286)

`ForwardXDisplacementScaling::StageLocalLatitude` adopts the FLEXPART 11.1
regional `update_xy` metric `dxconst / cos(latitude)` for deterministic
forward advection. The predictor scales `u0 * dt` at the current particle
latitude. The corrector scales `((u1 - u0) * 0.5) * dt` at the latitude of
the same lane's placed predictor and starts from that predictor's X. The
default `FixedRunScale` keeps the existing run-wide X scale and mean-wind
corrector. Y and Z keep their existing formulation.

Deviation from the original: WGSL evaluates the cosine with the Cephes
binary32 `cosf` polynomials instead of the builtin, whose 2^-11 absolute
error bound exceeds the budget. FLEXPART calls the C library `cosf`. The
measured scale difference is at most two binary32 ulps. Positions remain
binary32 split coordinates rather than binary64. All eight frozen #284
X increments pass the 3e-6 grid-interval budget on hardware. See the
[#286 report](https://github.com/Grodahn/flexpart-gpu/blob/9634d1b08de0d4544953db4d21bc9520ac7339a1/docs/research/m1-petterssen-x-286.md).

## Deterministic forward advection-only mode (#273)

The opt-in forward mode for one stable gas and one canonical release excludes
PBL diagnostics, stochastic transport, deposition and decay from the timestep
encoder. It retains the existing shared-height Petterssen transport, boundary
actions and GPU mass ledger. See the [operator inventory and device evidence](resident-advection.md#deterministic-forward-mode-v1-273).
The equivalent FLEXPART 11.1 process setup and ERA5 trajectory verdict belong to #263.

## Forward RELEASES mass in synthetic oracle fixtures (#259)

Synthetic inputs now pass the literal case inventory in kg to pinned
FLEXPART 11.1 for `LDIRECT=1, IND_SOURCE=1`. The first native particle
snapshot of ADV-ANA-001 records 1 kg per particle with the corrected input
and 1,000 kg with the historical input. The
[execution evidence](science/forward-release-mass.md) records affected
comparisons and replay requirements.

## Release allocation v1 (#169)

The [allocation contract](release-allocation.md) assigns each logical particle
a fixed release, a binary32 mass per lane and a nominal release instant before
any execution partitioning. The particle ABI, transport and the existing M1
scheduler are unchanged. The contract deviates from pinned FLEXPART 11.1 in
two places. The lane mass is the correctly rounded binary32 quotient of the
`f64` inventory and count, while `initialise_mod.f90:249-251` divides
binary32-rounded inputs. For `npart > 2^24` the two can differ by about one
ulp. A uniform window releases exactly `N` members at
`s + ceil((k + 1) D / N)`, while FLEXPART uses per-step fractions with
half-weight endpoints and a binary32 carry (`initialise_mod.f90:191-209`).
Analytical tests cover inventory bounds, cohort partitions and the #38 record
audit. No production injection or device evidence exists yet. #27 and #28 own
those proofs.

## ReleaseSpec v1 (#26)

Forward release inputs preserve UTC endpoints, explicit geographic and height
semantics, and identified kg inventories before particle initialization.
Compared with the pinned FLEXPART namelist reader, the canonical adapter
requires explicit height reference, positive particle count, unambiguous mass
and species fields, and preserves the declared interval without FLEXPART's
run-window clipping or short-window collapse. See the
[RELEASES crosswalk](release-spec.md#pinned-flexpart-111-crosswalk).

## Format

```
### YYYY-MM-DD — <one-line summary>
**Impact**: <physics | numerics | output-only | none>
**Files**: <list of changed shaders / physics modules>
**Validation**: <what was tested, results>
```

---

### 2026-12-16 - Decide dapoly point values for ICON-EU de-averaged surface fluxes (#244)
**Impact**: none (research decision; no production scientific behavior changes).
**Files**: `docs/research/icon-eu-flux-point-reconstruction-244.md`, decision,
oracle evidence and manifests under `fixtures/meteorology/icon-eu-flux-points-244-v1/`,
research-only tooling (`scripts/provider/icon_eu_flux_points_244.py`, step listing capture, fetcher
request v2, grid template 3.101 identity in the octet reader).
**Validation**: unmodified pinned flex_extract `dapoly`/`deacc_fluxes` executed in
the pinned oracle image on synthetic cases with analytical expectations and on
408 real native-grid ICON-EU messages (ecCodes and libaec agree exactly).
Night-stencil short-wave points stay within the propagated packing bound
(largest ratio 0.989). Deliberate deviation from the original for ICON: the
flex_extract period-edge records are not admitted as point values. They are
the forward mean at the run start, a `dapoly` with a fabricated zero at the
first boundary, and a shifted duplicate plus the backward mean at the last two
boundaries. Cadence-change stencils are also excluded. These boundaries stay
`IntervalMean` only. No FLEXPART parity claim is made.

### 2026-12-03 - Select the first eligible regional ERA5 shared target on the GPU (#272)

The shared-height initializer copies the existing #30 AGL profile at the
first x-fastest column with pressure above 100,000 Pa. The complete 138-level
profile agrees with pinned FLEXPART 11.1 under the unchanged #30 tolerance.
Without a candidate the GPU rejects initialization. FLEXPART instead uses
the northwest column in that branch. The [initializer evidence](https://github.com/Grodahn/flexpart-gpu/blob/9634d1b08de0d4544953db4d21bc9520ac7339a1/docs/research/shared-height-initializer-272.md)
records the scope and comparisons.

### 2026-11-29 - Validate the spherical settling input and evidence contract (#35)

The isolated GPU operator accepts spherical aerosol carriers within the
[documented domain](science/settling.md), including a geometric width of
1.01 to 10 for the pinned one-bin reduction. Broader widths require separate
validation. The paired test loads the #10 species diameter in metres at both
domain endpoints. Unwritten device output fails readback. The recorded replay
requires byte-identical raw output from the pristine pinned routines.

### 2026-11-28 - Account for stable forward release and horizontal exits (#38)

**Impact** - physics and numerics. Regional forward trajectories now terminate
at the horizontal boundaries defined in pinned `advance_mod.f90:857-867`.
The terminal boundary observes release and sample stock without an outgoing
interval. Periodic longitude uses the canonical sample-grid period. Polar
crossing awaits a separate transport proof.

**Files** - `src/shaders/advection_predictor_query.wgsl`,
`src/shaders/advection_corrector.wgsl`, `src/shaders/forward_mass_ledger.wgsl`,
`src/shaders/forward_mass_commit.wgsl` and the forward coordinator.

**Validation** - The [stable ledger device test](mass-ledger.md#reproduce)
uses the production forward driver for fixture replay, multi-interval closure
and rejected transition checks. The loss-enabled handoffs remain open.

### 2026-11-03 - Decide admission of ICON-EU GRIB2 precipitation run accumulations (#232)
**Impact**: none (decision only; no production Rust/WGSL, tolerance or #75/#90 behaviour change).
**Files**: `docs/research/icon-eu-precipitation-232.md`,
`fixtures/meteorology/icon-eu-precipitation-232/`, `tests/icon_eu_precipitation_decision.rs`.
**Validation**: 45 real ICON-EU messages decoded bit-identically by ecCodes 2.24.2 and an
independent octet reader plus libaec; WMO GRIB2 tables `ad61905d` and DWD ICON database
reference 2.5.6 cited for units and TOT_PREC composition.

Decides kg m-2 amounts, LSP = RAIN_GSP + SNOW_GSP and CP = RAIN_CON + SNOW_CON with a
per-cell TOT_PREC closure check, and the template-5.42 analogue of the #216 bound. ICON-EU
has no FLEXPART reader, so this defines a provider mapping rather than a deviation from a
Fortran routine; #240 owns adoption and no parity claim is made.

### 2026-11-03 - Sample #207 precipitation on resident particle lanes (#227)
**Impact**: numerics (new lane-parallel port of the unchanged #119 arithmetic; no new semantic).
**Files**: `src/gpu/precipitation_resident.rs`, `src/shaders/precipitation_resident_rates.wgsl`,
`src/shaders/precipitation_resident_publish.wgsl`.
**Validation**: 49 genuine steps / 588 resident lanes are bitwise equal to the
#119 batch API (interior, exact-member, final) and match the pinned FLEXPART
11.1 `interpol_rain` fixture under the unchanged #71 rule, on hardware Vulkan
and software WGSL, plus fresh matched-input original replay. Memory is
`4 x cell_count x 4 B + 164 B/lane`; 12 dispatches + 4 copies per step. No
deposition consumer and no wet-deposition or FLEXPART parity claim.

### 2026-11-03 - Decide ICON-EU time-averaged surface-flux semantics (#233)
**Impact**: none (research decision; no production scientific behavior changes).
**Files**: `docs/research/icon-eu-surface-fluxes-233.md`, versioned decision and
decoded evidence under `fixtures/meteorology/icon-eu-flux-233-v1/`, research-only tooling.
**Validation**: real ICON-EU cycle decoded with ecCodes 2.24.2/2.48.0 (0 mismatches),
offline identity/formula/hash tests and a Rust decision lock. Averages become
sign-normalized `IntervalMean` with an exact quantization bound, never
`Instantaneous`; FLEXPART-equivalent PBL/deposition use is deferred to #244. No
original FLEXPART behavior is changed and no parity claim is made.

### 2026-11-01 - Audit real deterministic IFS Open Data 0.1 degrees (#238)
**Impact**: none (research decision; no production scientific behavior changes).
**Files**: `docs/research/ifs-open-provider-238.md`, versioned IFS provider
matrix, archived real GRIB2 messages/indexes and research-only audit checks.
**Validation**: ecCodes 2.48.0/2.24.2 numeric and independent octet/libaec
comparisons, offline negative controls and canonical field coverage lock.
NO_GO for existing production consumers: native hybrid geometry, near-surface
profile and required P0 source/preparation are absent or unproved. No original
FLEXPART behavior is changed and no parity claim is made.

### 2026-10-31 - Sample reconstructed numpf=1 precipitation point members on GPU (#119)
**Impact**: numerics (new precipitation temporal stage and genuine composition).
**Files**: `src/gpu/precipitation_temporal.rs`, `src/shaders/precipitation_temporal.wgsl`.
**Validation**: unchanged pinned FLEXPART 11.1 `interpol_rain`, 13 genuine memory
configurations, 588 queries / 1,176 LSP/CP comparisons, independent original
fixture plus exact matched-member replay. Hardware Vulkan and software WGSL
are separate required gates; results are retained under
`target/ci-gate/precipitation-temporal/` and in the PR.
Original `dt/3` and rounded final duplicate-time division are preserved.
#90/#207/#87 science, #216 admission and #71 tolerance are unchanged. Outside
genuine four-interval coverage, fail closed rather than extrapolate. No
deviation within the admitted #202 window is intended. PR #205's historical
blocker is superseded; #114 retains consumer migration. No full wet-deposition
or FLEXPART parity claim. Provenance: **GPT6.1 Sol**.

#
### 2026-10-30 - Integrate original zero-carrier settling stop in resident Petterssen (#214)
**Impact**: physics (scientific particle fate and eligibility).
**Files**: resident advection owner, predictor/corrector/guard shaders, run routes and both drivers.
**Validation**: genuine #213 v2 forward/backward matrix, v1 disabled controls,
three-workgroup mixed lanes, two real backward steps, fatal-peer atomicity and
fail-closed evidence mutations. Actual results and limitations are retained in
issue-214 logs and the PR validation report; missing execution never counts as a pass.
The original `advance_mod.f90:889-895` inclusive predicate retains height and
sticky stop through correction; `timemanager_mod.f90:534-541` terminates before
later physics. No new settling velocity or tolerance. The supported f32 state
still excludes f64-only predicate probes; #204 retains trajectory precision.
No deviation from the frozen stop lifecycle is intended. #35/#37 retain velocity
physics and coupling; no whole-FLEXPART parity claim. Provenance: **GPT6.1 Sol**.

### 2026-10-30 - Admit #216 GRIB-quantized LSP/CP same-run decreases in #75/#90 (#219)
**Impact**: numerics (accepted inputs widen exactly to the frozen #216 class; no tolerance change).
**Files**: `src/meteorology/quantization.rs`, `src/meteorology/accumulation.rs`,
`src/meteorology/accumulation/packing_decrease.rs`, `src/gpu/accumulation.rs`,
`src/shaders/accumulated_interval.wgsl`, `src/gpu/meteorology.rs`,
`src/gpu/meteorology/interval_rates.rs`, `src/gpu/precipitation_members.rs`.
**Validation**: all 32 #216 controls through the production classifier (exact verdict and
code); the three genuine rows admitted with the artifact's exact `B`; genuine #202 upload
through `CanonicalGpuField::upload`, #90 and #207 in one encoder and one submission:
18/18 series equal `max(deac_vals, 0)` and 234/234 members equal original `darain` (#71
policy) on hardware and software WGSL adapters.

Implements the #216 decision without widening it. A same-run LSP/CP decrease with complete
GRIB1 `grid_simple`/OD provenance and `-d < B` becomes a `+0.0` interval amount and rate,
exactly as original `darain` and the FLEXPART reader use it after clipping. The signed
difference is kept as a typed diagnostic; the run total equals the final value plus the
projected decreases. Every other decrease still fails closed; inputs without the record
keep `NegativeDelta`. The #207 kernel, reset semantics and tolerances are unchanged.

### 2026-10-29 - Record genuine flagged gas-carrier transport-top rows (#213)
**Impact**: none (original-reference evidence only; no production Rust/WGSL or tolerance change).
**Files**: sibling original driver/observers, `fixtures/transport/top-boundary-v2/`, #203 matrix.
**Validation**: two independently archived pinned public-advance builds, exact raw/decoded
comparison, observation-free controls, v1 byte immutability and fail-closed mutation tests.
The original density<=0 branch retains exactly zero settling while the backward inclusive
stop remains enabled, including inward correction after a predictor stop. No deviation
from original physics is introduced; #214 remains the production owner.

### 2026-10-28 - Enforce the #216 source-class boundary in decision tooling
**Impact**: decision/provenance correction only; no production or tolerance change.
**Validation**: regression reproduces the prior admission of an excluded EA pair;
both decision classifiers now require declared OD provenance, matching the #202
trace control. Missing, EA and unexercised classes remain unresolved. Pinned
EcFlexpart.py:1136-1138 skips differencing for EA; #219 must carry the class.

### 2026-10-27 - Decide bounded admission of GRIB-packing accumulation decreases (#216)
**Impact**: none (decision only; no production Rust/WGSL, tolerance or #75/#90 behaviour change)
**Files**: `docs/research/grib-packing-accumulation-216.md`, `docs/accumulation-contract.md`,
`fixtures/accumulation/grib-packing-decrease-decision-v1.json`, `tests/grib_packing_decision.rs`.
**Validation**: committed #202 GRIB bytes decoded by ecCodes 2.24.2, a stdlib parser and a Rust
parser (bit-identical); pinned flex_extract `e0005c99` arithmetic and `darain` clip reproduced.

Records the #207 admission deviation as a decided rule: a same-run LSP/CP decrease inside
`1000 (2^E_prev + 2^E_cur) + r_prev + r_cur` becomes a `+0.0` interval, equal to what original
`darain` uses after clipping. Not active until #219 adds the packing provenance; until then
#75/#90 still reject every same-run decrease.

### 2026-10-27 - Define settling flag and sticky particle-stop handoff (#203)
**Impact**: none (architecture contract; no production Rust/WGSL, fixture or tolerance change)
**Files**: `docs/research/settling-stop-203.md`, `docs/research/settling-stop-203-matrix.json`,
`scripts/transport/check_settling_stop_contract.py`, `docs/resident-advection.md`.
**Validation**: source anchors audited against pinned `c70586c2`; matrix selectors
resolved against frozen #180 rows; no settling, GPU or transport parity claimed.

Records a production deviation without changing it: original `lsettling` defaults to
`.true.` (`com_mod.f90:175`) and is disabled only for multi-species release points
(`readoptions_mod.f90:2574-2585`). The backward driver is single-species and applies
the ordinary top placement. FLEXPART would stop and terminate those particles
(`advance_mod.f90:889-895`, `timemanager_mod.f90:534-541`). Results match only when no
backward particle reaches the transport top. #214 owns the fix (genuine rows: #213).

### 2026-10-27 - Reconstruct numpf=1 precipitation members with flex_extract darain (#207)
**Impact**: numerics (new GPU preprocessing stage; no consumer adopted)
**Files**: `src/shaders/darain_precipitation_member.wgsl`, `src/gpu/precipitation_members.rs`,
`src/gpu/meteorology/interval_rates.rs`
**Validation**: original pinned flex_extract 7.1.2 `darain` (genuine #202 trace and direct
execution), #71 rule, hardware and software WGSL; see [contract](precipitation-members.md).

Ported from `disaggregation.py:106-157` without deviation in arithmetic or operation order;
the kernel runs in `f32` against the float64 original. Deviation in admission: #75/#90
rejects same-run accumulation decreases that flex_extract passes to `darain` (which clips
them), so GRIB-packed inputs with such jitter fail closed instead of yielding members.

### 2026-10-27 - Make the #198 top placement and predictor decision exact (#198 review)
**Impact**: numerics (upper transport placement margin and Petterssen stage hand-off)
**Files**: typed transport boundary, resident advection, predictor/corrector WGSL.
**Validation**: [transport-top adoption](transport-top.md).

The original f32 margin `100*(nxmax/3.e5)` is now computed once on the host in IEEE
f32. WGSL division allows 2.5 ULP error and the device may contract the placement
expression, so the previous device evaluation could differ from the pinned value by
one ulp. The corrector now consumes the predictor's private raw height instead of
recomputing it, so both stages share one boundary decision. No scientific semantics,
fixture or tolerance changes.

### 2026-10-27 - Admit approved instantaneous surface fluxes to #89 time sampling (#120)
**Impact**: numerics (eligibility only; no consumer adopted)
**Files**: `src/meteorology/temporal.rs`, `src/gpu/meteorology.rs`,
`src/gpu/meteorology/resident.rs`; no shader change
**Validation**: direct pinned FLEXPART 11.1 memory-slot oracle, #89 and #76 device
paths on hardware and software WGSL; see [temporal contract](temporal-interpolation.md#surface-flux-eligibility-120).

`sensible_heat_flux`, `surface_solar_radiation` and both stress components stored as
`Instantaneous` now resolve through the unchanged #74/#89 bracket and blend. Interval
means, totals and accumulations remain rejected. Deviation from the pinned model:
FLEXPART never time-interpolates these raw fluxes. It forms `ustar/oli/hmix/wstar/vdep`
at each memory time and interpolates those (`getfields_mod.f90:976-1067`,
`interpol_mod.f90:706-737`). A `linear_interior` raw-flux sample is therefore not
FLEXPART's operation order. Consumers (#113/#114) must request exact source
timestamps to reproduce it.

### 2026-10-25 - Adopt original ordinary-particle transport top in production (#198)
**Impact**: physics/numerics (upper transport boundary and Petterssen stage order)
**Files**: resident advection, typed transport boundary, predictor/corrector WGSL,
forward/backward production preflight and explicit settling-request rejection.
**Validation**: [finite real-driver/original-oracle evidence](transport-top.md).

Pinned `advance_mod.f90:287-333,664-779,872-900` supplies the inclusive predicate,
f32 regional placement and correction of the already adjusted predictor. Both
production paths bind #184's device endpoint/status and #197's complete vector.
Native column/member tops may differ. Existing horizontal/lower and downstream
physics remain unchanged. No CPU scientific fallback or wind sampler is added.
Settling remains rejected (#203). Non-crossing scenario-8 trajectory precision
has no approved policy (#204); no tolerance or complete trajectory parity is claimed.

### 2026-10-21 - Adopt complete prepared winds in both production drivers (#197)
**Impact**: numerics (consumer handoff and explicit supported-route rejection)
**Files**: `src/simulation/timeloop/meteorology.rs`, forward/backward drivers,
`src/gpu/advection_resident.rs`, predictor/corrector shaders
**Validation**: real driver device/oracle matrix in [shared advection](shared-advection.md).

Forward and backward Petterssen stages require #190's same-source/same-target
#184/#188 prepared U/V/W vector. Normalization, correction and sampling equations
are unchanged. Production rejects the retired center-W handoff, varying native
tops and initial/predicted/corrected upper-boundary crossings. These restrictions
preserve the scoped no-boundary-crossing envelope; #198 still owns the known
`pushpartdown` and adjusted-predictor sequencing difference from pinned
`advance_mod.f90:287-333,664-779,872-900`. No upper-boundary parity is claimed.

## 2026-10-20 — Adopt prepared shared-height U/V/W queries (#190)
**Impact**: numerics (validated prepared full-vector route only)
**Files**: `src/gpu/meteorology.rs`, `src/gpu/meteorology/shared_uv.rs`,
`src/gpu/meteorology/shared_w.rs`
**Validation**: 90 direct #186 public-API comparisons plus 45 vector-consumer
comparisons on actual software and hardware WGSL adapters; identity/status regressions.

The canonical #76 prepared-field and #171 resident APIs consume #188's corrected
interface-source W with its exact #184 U/V and target owners. Preparation status
and normalization/correction identities remain mandatory. No scientific equation,
normalization, correction, sampler, tolerance or native-field behavior changes.
Validation compares all 15 genuine #186 full QUERY rows through both APIs, plus
a status-aware vector fixture. This is canonical query integration evidence;
production consumers and #180 transport boundaries remain separate. See the
[handoff and reproduction contract](shared-height-vector.md).

### 2026-10-15 — Prove pinned transport top action and signed correction order (#180)
**Impact**: none (direct Fortran research; no production GPU change)
**Files**: `docs/research/transport-top-180.md`, `docs/science/advection.md`,
`scripts/transport/`, `fixtures/transport/top-boundary-v1/`.
**Validation**: Genuine optimized pinned `advance` and `pushpartdown` execute
equal/differing native profiles, both source epochs/directions, inclusive top
probes, predictor/corrector crossings and real backward settling. The transport
top is the run-owned shared AGL endpoint. The original below-top placement and
sticky backward-settling stop differ from a final clamp. Exact raw/decoded
reproducibility is checked across independent fresh builds; f64-only predicate
probes expose the explicit f32 representability limit. No Fortran source changes,
scientific tolerance or GPU/full-production parity claim is introduced.

### 2026-10-15 - Adopt prepared shared-height U/V in canonical queries (#185)
**Impact**: numerics (validated prepared U/V route only)
**Files**: `src/gpu/meteorology{,/shared_uv,/resident}.rs`, resident adapter and preparation status guard
**Validation**: all #118 U/V queries through #76/#171; device status/identity regressions

Adopt #184's immutable prepared U/V and run-owned common AGL target in the
existing #76/#171 query handoff. Reuse horizontal, vertical and temporal kernels
in pinned `interpol_mod.f90:1651-1703` order. Only this verified representation
accepts fractional stencils with differing native heights. No new scientific
equation or deviation from the accepted #118 route is introduced. Preparation
status, finite results and fatal batch gating remain mandatory. The complete
U/V/W production-vector requirement, W preparation/adoption and transport-top
physics remain outside this U/V query integration proof.

### 2026-10-10 — Freeze pinned interior W slope correction (#186)
**Impact**: none (direct-oracle research; production rejection retained)
**Files**: `docs/research/interior-w-186.md`, `docs/interpolation-contract.md`,
`scripts/interpolation/interior_w_oracle.f90`, shared research harness and fixtures.
**Validation**: Four genuine pristine FLEXPART 11.1 calls on a nonuniform 3x3
regional grid independently distinguish X/Y and additive full W correction at
both source times, with fractional interior and boundary-height sampling. Native
center-height slopes multiply remapped U/V after normalized-interface W remap.
Two fresh source builds reproduce frozen values exactly under unchanged #80
velocity policy. No Fortran deviation, production calculation, additional
normalization contract, or GPU/full-production parity claim is introduced.

### 2026-10-09 — Verify shared-height remapping for nonuniform native columns (#118)
**Impact**: none (research and architecture decision; production rejection retained)
**Files**: `docs/research/shared-height-118.md`, `docs/interpolation-contract.md`,
`scripts/interpolation/shared_height_oracle.*`, shared-height research fixtures.
**Validation**: Genuine pinned FLEXPART 11.1 initialization, native height,
field transformation and public meter-wind sampling distinguish native sampling
and invented averaged geometry from remap-then-sample. U/V and regional boundary
interface omega/W are supported by this experiment; interior W slope, center-W,
ASL sampler execution and #180 transport boundaries are not proved. Future GPU
preparation must preserve #30 geometry and #80 normalization; no production
calculation or numerical policy changes here.

### 2026-10-08 — Adopt canonical resident Petterssen transport in both production drivers
**Impact**: physics / numerics (consumer migration; no new interpolation equations)
**Files**: `src/gpu/advection_resident.rs`, four `advection_*` consumer shaders,
forward/backward timestep operators.
**Validation**: Required-adapter analytical production-driver checks retain both
stage queries/times, U/V/W status, inactive tails and cross-workgroup fatal atomicity.
Existing #87/#88/#89 pinned sampling gates retain authority and tolerances.
Advanced-time sampling follows `advance_mod.f90:664-779`; existing legacy diagnostics
retain their one-alpha behavior and cannot validate this migration. Repository
clamping and horizontal-turbulence coupling remain as before; full Fortran
reflection, nested/global-domain and stochastic parity are not claimed.
Changing physical model tops reject pending #180; real provider inputs need #32.
See `docs/resident-advection.md` for the exact inventory and evidence level.


## Entries

### 2026-10-04 — Bound separated Hanna and Langevin accesses by the dispatch prefix (#139)
**Impact**: none (resource bounds only; no deviation from existing equations or numerical policy)
**Files**: `src/gpu/hanna.rs`, `src/gpu/langevin.rs`, `.github/workflows/software-wgpu.yml`
**Validation**: Capacity-8 outputs serve active prefixes 1, 3 and 8 through real Hanna and Langevin WGSL with a full-capacity device control, distinct particle identities, preserved mass and trailing sentinels. Calculated particle fields use the existing Langevin tolerances; unchanged fields, mass and trailing sentinels retain exact checks. Input identities cover particles, PBL shape/fields, dispatch count, RNG key/counter, all Langevin step parameters and sentinel initialization. Logical ranges and actual storage too small for the accessed prefix fail before binding/submission. Existing analytical tests and tolerances remain unchanged; the #135 dry-only and #138 mixed driver regressions run with compaction on/off in separated and fused modes. The existing slot-based RNG and counter advancement, operator order, resident lifetime and caller-owned submission/readback are unchanged. Final gate results and retained adapter/input/output evidence are recorded in the #139 PR. This finite resource handoff does not establish new FLEXPART scientific parity.

### 2026-10-04 — Accept capacity-backed wet-deposition IO for active-prefix dispatch (#138)
**Impact**: none (resource bounds only; no deviation from the existing wet-deposition equations or numerical policy)
**Files**: `src/gpu/wet_deposition.rs`, `tests/forward_timeloop.rs`, `.github/workflows/software-wgpu.yml`
**Validation**: The original post-#135 mixed dry/wet/decay driver regression and capacity-8 cases with active counts 1, 3 and 8 execute real WGSL with compaction on/off at the unchanged 1e-5 analytical tolerance. Wet kernel tests retain the existing 1e-6 tolerance and compare distinct particle/species forcing lanes against a full-capacity device control, preserve inactive tail sentinels, and reject undersized logical IO, each of the four actual storage buffers, and nonfinite timesteps before submission. Full logs retain inputs, hashes, adapter provenance, masses and probabilities; required software-WGSL CI retains the focused evidence. No shader, forcing/indexing, operator order, lifetime, submission/readback, precipitation or mass semantics change. The separated-Hanna compaction handoff remains owned by #139. Final gate results are recorded in the issue #138 PR; this resource repair does not claim FLEXPART scientific parity.

### 2026-10-04 — Accept capacity-backed dry-deposition IO for active-prefix dispatch (#135)
**Impact**: none (resource bounds only; no deviation from the existing dry-deposition equations or numerical policy)
**Files**: `src/gpu/deposition.rs`, `tests/forward_timeloop.rs`, `.github/workflows/software-wgpu.yml`
**Validation**: Required-adapter WGSL tests exercise capacity 8 with active counts 1, 3 and 8, species/particle lane identity against a full-capacity device control, untouched trailing slots, and undersized-resource rejection before submission. Dry-only forward driver checks retain the existing tolerances with compaction on/off in the fused production path and compaction off in the separated path. The original mixed dry/wet/decay compaction-on case now reaches the excluded wet-deposition length mismatch; that blocker and the separated-path Hanna output mismatch remain separate follow-ups. Final results and adapter provenance are recorded in the issue #135 PR; this resource repair does not claim FLEXPART scientific parity.

### 2026-10-03 — Validate GPU gravitational settling velocity against FLEXPART 11.1 (#35)
**Impact**: physics (new WGSL settling kernel; no existing physics altered)
**Files**: `src/shaders/settling_velocity.wgsl`, `src/gpu/settling.rs`, `tests/settling_gpu.rs`, `fixtures/settling/`, `oracle/settling_oracle.f90`
**Validation**: Review repairs replace the duplicated Fortran formulas with a driver linked to pristine pinned `part0` and `get_settling`; 32 vectors include all domain corners and the initial Re=0.02 bracket. Raw oracle output and source/build/object identities are retained and audited; the frozen audit also rejects rehashed changes to canonical units or domain. Host upload rejects directly constructed invalid queries, malformed/conflicting shapes, mixed gas carriers and invalid widths. Required software-WGSL CI records the executed revision and rendered shader hash. Stable-state verification results are recorded in PR #122. WGSL uses the algebraic single-bin diameter instead of Fortran's exp/log bin initialization; f32 rounding differences are compared under the declared 1% or 1e-9 m/s rule. No timeloop, ground, removal or gridding behavior is claimed.

### 2026-10-06 - Complete downstream handoff evidence and readiness inventory (#76)
**Impact**: none (composition fixtures/documentation only; stage algorithms unchanged)
**Files**: `tests/meteorology_composition.rs`, `.github/workflows/software-wgpu.yml`,
`docs/gpu-meteorology-composition.md`
**Validation**: Extend the same-encoder composition matrix with northward wind,
temperature and specific humidity from existing canonical fixtures. Assert their
field identities, canonical units/signs, exact source/stage records and geometry
provenance under existing #87–#90 policies. Document available #112–#115 slices,
query/ownership boundaries, the unchanged #118–#120 blockers and the missing
resident-particle query surface tracked by #152. No Fortran
semantic deviation, new shader, production migration or oracle is introduced.

Review repair: Compare every vertical handoff against the fixture runtime's exact
geometry identities, full #30 provenance and resolved AGL heights, and retain
these expectations in the hashed inputs for independent CI auditing. This closes
a metadata-preservation proof gap; scientific algorithms remain unchanged.

### 2026-10-03 - Compose canonical device-resident meteorology stages (#76)
**Impact**: none (existing #87-#90 science; no new shader or consumer migration)
**Files**: `src/gpu/meteorology.rs`, `tests/meteorology_composition.rs`,
`.github/workflows/software-wgpu.yml`
**Validation**: Field-specific surface/model/W/interval/static paths use the
existing encode APIs in caller-owned encoding with device-only intermediate
copies. Evidence records stage order, adapter, handoff identity and numerical
results under existing stage policies. Runtime geometry and motion provenance
remain intact. Review repairs align accumulated timestamp/hash history, verify
complete stage/source/plane identity, bind source/handoff artifacts, and
independently audit the numerical verdict. No new Fortran deviation is introduced: nonuniform fractional
geometry (#118), precipitation time sampling (#119), and instantaneous surface-
flux eligibility (#120) fail closed. #80/#88's single-column W limit remains.

### 2026-10-02 — Identify the executed horizontal CI revision (#87)
**Impact**: none (validation provenance; horizontal device arithmetic unchanged)
**Files**: `.github/workflows/software-wgpu.yml`, `src/gpu/mod.rs`
**Validation**: The horizontal software-WGSL step now records the checked-out
GitHub merge revision and explicitly checks it against `git rev-parse HEAD`.
This prevents evidence for an unexecuted PR head from being accepted. Both
horizontal and vertical oracle gates survive the rebase. Only the new horizontal
exports receive formatting repairs; no Fortran semantics or #76/#77 scope changes.

### 2026-10-02 � Validate vertical GPU evidence batches and runtime ordering (#88)
**Impact**: none (host validation and verification; device arithmetic unchanged)
**Files**: `src/gpu/vertical.rs`, `tests/vertical_gpu.rs`
**Validation**: Regressions reproduce accepted empty/malformed input batches and
queries absent from their hashed batch. Evidence now shares the upload geometry
checks and validates query membership and level-index bounds. Ordering checks
exercise actual increasing/decreasing canonical snapshots through #30 runtime
geometry, including all five pristine #80 W queries. The paired W report now
uses the one-encoder composition API. All 24 GPU tests, 499 library tests,
14 vertical integration tests and six fixture-contract tests pass; Clippy
completes with existing repository warnings. No new Fortran deviation or
#76/#77 consumer behavior is introduced.

### 2026-10-02 — Bind vertical GPU remapping and validation evidence (#88)
**Impact**: numerics (reject mismatched shared W geometry before device encoding)
**Files**: `src/gpu/vertical.rs`, `tests/vertical_gpu.rs`,
`.github/workflows/software-wgpu.yml`
**Validation**: Regression tests reproduce previously accepted mismatched heights,
non-finite evidence metadata and JSON-null input hashes. Evidence now enforces the
issue-owned tolerance limits, explicit height reference and exact query identity.
All #71 model queries and #80 pristine W queries produce paired device reports,
with a required software-WGSL CI check and artifact upload. Validation passes:
22 GPU tests on hardware and software adapters, 499 library tests, 14 vertical
integration tests, six pinned-fixture contract tests, and `cargo clippy --all-targets`
(with existing repository warnings). The CI checker also rejects six injected
missing/stale/failed-evidence cases. WGSL arithmetic and
the pinned two-stage W semantics are unchanged; no new Fortran deviation is
introduced. #76 composition and #77 consumer migration remain separate.

### 2026-10-01 — Preserve canonical horizontal cells in GPU sampling (#87)
**Impact**: numerics (WGSL bilinear sampling preserves #72 cell selection near
integer boundaries and the periodic seam before f32 rounding)
**Files**: `src/gpu/horizontal.rs`, `src/meteorology/horizontal.rs`,
`src/shaders/horizontal_interpolation.wgsl`, `tests/horizontal_gpu.rs`
**Validation**: All seven immutable #71 FLEXPART 11.1 horizontal oracle queries
pass with the existing absolute `1e-6` OR relative `1e-5` policy on the device.
Regression tests cover valid f64 coordinates that round across cells or to the
periodic endpoint, resource/input mismatches, device storage limits and tampered
or incomplete evidence. Host validation prepares geometry without evaluating a
CPU sampled value; weights and blending execute in WGSL. CPU sampling remains
available for diagnostics. The split integer/fraction representation preserves
the canonical f64 input boundary; it does not change the pinned f32 oracle
fixtures, tolerances, or downstream composition/consumer ownership.

### 2026-09-28 — Complete interface-W vertical sampling (#73)
**Impact**: numerics (interface-staggered pressure velocity now follows the
pristine FLEXPART 11.1 `eta=no` two-stage production semantics on the CPU)
**Files**: `src/meteorology/vertical_sampling.rs`,
`tests/integration/vertical_sampling.rs`, `tests/w_production_oracle.rs`,
`scripts/ci-gate.sh`
**Validation**: The #30 runtime-owned `omega * pinmconv` interface values are
remapped onto FLEXPART's shared `[ground, model levels]` grid before particle-height
sampling, matching all five boundary/strict-interior values in the frozen #80
direct-oracle report within its unchanged `1e-6 m/s + 1e-5 relative` tolerance.
The nonlinear case continues to reject direct interface interpolation. Integration
tests cover AGL/ASL requests, both vertical storage orderings and 2/3/5 model-level
columns. Unsupported interface provenance, single-level columns, and multi-column
geometry that would require FLEXPART's unfrozen horizontal slope correction remain
fail-closed. The checked-in real ERA5/ETEX fixture still has no vertical-motion
field, so no real-W or provider claim is made. GPU execution remains with #88/#91.

### 2026-09-26 — Freeze pristine interface-W production sampling (#80)
**Impact**: none (oracle evidence only; candidate interface-W sampling remains blocked)
**Files**: `scripts/interpolation/w_production_oracle.f90`,
`scripts/interpolation/w_production_oracle.sh`,
`scripts/interpolation/prepare_w_production_oracle.py`,
`fixtures/interpolation/w-production-oracle-v1.json`,
`fixtures/vertical/synthetic-omega-interface-nonlinear-v1.json`
**Validation**: The pinned, clean FLEXPART 11.1 `eta=no` objects directly execute
`verttransform_ecmwf_heights -> verttransform_ecmwf_windfields -> ww on height[]
-> interpol_wind -> interpol_wind_meter`. Linked symbol and call-site evidence is
retained. A nonlinear interface-omega profile covers both boundaries and three
strict-interior heights. Direct #30-interface interpolation is not equivalent to
the pristine two-stage path: the maximum observed absolute difference is
`0.057038949297001734 m/s` under the declared `1e-6 m/s` absolute plus `1e-5`
relative tolerance. The canonical checked-in ERA5/ETEX fixture has no vertical
motion, so no real W sample is claimed and no provider/#70 scope was added.

### 2026-09-23 — Canonical temporal interpolation for instantaneous fields (#74)
**Impact**: numerics (instantaneous meteorology sampling now goes through a
canonical, fail-closed contract)
**Files**: `src/meteorology/temporal.rs`, `src/meteorology/mod.rs`,
`src/bin/temporal-interpolation-report.rs`, `tests/temporal_interpolation.rs`,
`fixtures/temporal/`
**Validation**: `sample_field` reproduces the pinned FLEXPART 11.1
`temporal_interpolation` primitive (memtime bracket, `dt1`/`dt2` edge weights,
`dtt` prefactor) on the frozen #71 `temporal-bilinear` case at ITIME
0/1800/3600, including the exact closed-form dts values. A synthetic
time-linear temperature field matches hand-computed values to relative
tolerance 1e-5 (f32-representable arithmetic); 7/7 integration tests pass.
Documented divergence: requests outside the first/last snapshot coverage fail
closed with `BeforeFirstCoverage`/`AfterLastCoverage`, whereas the raw
FLEXPART primitive extrapolates without a range guard.

### 2026-09-23 — Canonical vertical sampling on the #30 runtime geometry (#73)
**Impact**: numerics (new sampling path; no consumer migration)
**Files**: `src/meteorology/vertical_sampling.rs` (new), `src/meteorology/mod.rs`,
`tests/integration/vertical_sampling.rs` (new), `tests/integration.rs`
**Validation**: `sample_vertical` consumes only
`VerticalTransformResult::runtime_view()`/`VerticalRuntimeView` (#30) and
reproduces the pinned METRE-mode primitive
`find_z_level_meters -> find_vert_vars_lin -> vert_interpol`
(`interpol_mod.f90:215-242,406-430,539-547`) on model-level geometry
(`LevelCenter`). Unit oracle evidence: `vertical-model-levels` and
`real-era5-etex-temperature-column` (137-level) goldens match within 1e-4
relative / 1e-6 absolute, including levels, dz weights and bound flags.
Integration evidence via the real #30 runtime view: synthetic linear profiles
reproduce hand values to 1e-5 relative and both `Increasing`/`Decreasing`
orderings with 2/3/5 levels are covered. Machine-readable reports are retained
under `target/ci-gate/vertical-sampling/`, validated fail-closed, included in
the CI artifact upload and hashed by the technical-gate run manifest.
Explicit fail-closed: `ModelNative` reference, non-finite heights/values,
shape mismatch, wrong center/interface association, unsupported fields,
horizontal out-of-bounds, single-level center sampling and non-monotonic
geometry. Canonical center-staggered vertical velocity is sourced directly
from the same #30 runtime transform as its geometry; caller-supplied motion is
rejected. Interface-staggered vertical motion is not implemented and fails
closed until #80 resolves the end-to-end `eta=no` W production semantics.
Logarithmic interpolation, ETA mode, nesting and `numpf=3` remain unsupported.

### 2026-09-17 — Preserve constant gas dry deposition and reject excess species
**Impact**: physics
**Files**: `config/mod.rs`, `physics/species.rs`
**Validation**: A positive `PDRYVEL` without `PRELDIFF` now maps to the
constant-velocity gas branch. Species counts above the four GPU mass slots
fail at config load and direct decay-parameter mapping instead of truncating.
The project-owned species schema accepts explicit version 1; unversioned
FLEXPART files retain their documented legacy interpretation.

### 2026-09-16 — Per-species deposition and radioactive decay (multi-nuclide forcing)
**Impact**: physics
**Files**: `dry_deposition.wgsl`, `wet_deposition.wgsl`, `decay.wgsl` (new),
`gpu/deposition.rs`, `gpu/wet_deposition.rs`, `gpu/decay.rs` (new),
`physics/species.rs` (new), `config/mod.rs`, `release/mod.rs`,
`simulation/timeloop.rs`
**Validation**: Deposition kernels now attenuate each species mass slot with
its own survival factor (`vec4` forcing lanes) instead of one shared factor;
new decay kernel applies `exp(-lambda_s*|dt|)` per slot (commutes with
deposition, dispatched last). `ForwardStepForcing` carries per-species vectors
(zero-lane padded uploads, unchanged skip semantics for all-zero forcing).
`SpeciesConfig` ports the FLEXPART 11.1 `SPECIES_PARAMS` set (half-life to
decay-constant conversion with the oracle `0.693147` factor, PDRYVEL cm/s to
m/s, PDIA m to um, gas/aerosol branching, gas+particle exclusion, PDSIGMA > 1
rule, Henry requirement for gas wet removal). Releases distribute
`species_masses_kg` across slots (one `xmass` row, positional mapping).
Verified: 23/23 integration tests pass (WARP, `--test-threads=1`), including new
`species_nuclide` per-lane CPU/GPU parity (tolerances unchanged: CPU 2e-6, GPU
2e-5) and a closed-form timeloop mass check with explicit PBL prescription;
234/234 lib tests pass. Out of scope (follow-ups): OH chemistry, emissions,
temporal release variation, non-spherical settling (`PSHAPE != 0` rejected),
`SPECNUM_REL` number mapping, spatially varying resistance/scavenging forcing
from meteo grids.
### 2026-09-17 — Align versioned evaluation moments with cell mass
**Impact**: output-only (evaluation metrics; no trajectory or GPU calculation change)
**Files**: `scripts/evaluate/io_gpu.py`, `scripts/evaluate/metrics.py`,
`scripts/evaluate/evaluate_case.py`, `scripts/evaluate/test_metrics.py`,
`docs/evaluation.md`
**Validation**: The pinned 10,000-particle paired output gives a mass-weighted
horizontal center distance of 0.204 km, vertical center difference of -5.2 m,
and covariance eigenvalue ratios of 1.68 and 1.18. Concentration shape remains
a separately labeled diagnostic. The evaluator tests pass.

### 2026-09-17 — Compare output-cell mass on both sides
**Impact**: output-only (comparison analysis; no trajectory or GPU calculation change)
**Files**: `scripts/compare_concentrations.py`,
`scripts/test_compare_concentrations.py`, `docs/validation-report.md`
**Validation**: The pinned FLEXPART 11.1 and GPU 10,000-particle outputs for
05:30–06:00 UTC were reanalyzed after converting the oracle concentration to
mass per cell using FLEXPART's output-cell area and layer thickness. Normalized field
correlation is 0.919 and the GPU-minus-oracle vertical center difference is
-5.2 m. Four focused regression tests pass. Scientific parity remains open.

### 2026-09-17 — Reproducible Issue #6 test corpus (point 2)
**Impact**: none (new fixtures, runners and documentation; no shader or physics change)
**Files**: `fixtures/corpus/`, `docs/corpus-matrix.md`, `src/bin/corpus-run.rs`,
`tests/integration/corpus.rs`, `scripts/run-corpus.sh`, `scripts/corpus/`,
`scripts/generate_synthetic_grib.py` (optional shear/surface overrides)
**Validation**: 6/6 corpus CI tests pass on software WGSL (18.9 s);
full synthetic candidate (8 cases, 10 Philox seeds) runs on the Microsoft Basic
Render Driver with mass conserved, PBL-confined and regime-separated vertical
mixing; restart/decay/convection stay blocked with verifiable causes; ETEX mini
remains `INPUT_EQUIVALENCE_NOT_DEMONSTRATED`.

### 2026-09-16 — Replace mini pressure-level weather with native ERA5
**Impact**: numerics (meteorological forcing and vertical interpolation)
**Files**: `fixtures/etex/native-mini/`,
`scripts/etex/prepare_native_era5.py`, `scripts/run-etex.sh`
**Validation**: Six 137-level ERA5 snapshots and separate eta-coordinate
velocity fields were SHA-256 verified. The pinned FLEXPART 11.1 oracle ran
with the native hybrid levels; the software-WGSL candidate ran with 16
interpolated AGL levels. The end-to-end ETEX mini workflow completed 48 GPU
steps, four paired three-hour output windows and 108 observation matches.
The candidate's ETEX station concentrations still differ substantially from
the oracle; vertical-coordinate equivalence and scientific parity are not
established by this smoke run.

### 2026-09-16 — Add a checked-in real ERA5 ETEX mini run
**Impact**: output-only (ETEX forcing conversion, grid and averaging windows)
**Files**: `scripts/etex/prepare_flexpart_input_from_npy.py`,
`scripts/etex/prepare_gpu_meteo.py`, `src/bin/etex-run.rs`,
`fixtures/etex/mini/`, `fixtures/etex/real/config/OUTGRID`
**Validation**: A SHA-256-verified 16-hour ERA5 subset drives the pinned
FLEXPART 11.1 oracle and software-WGSL candidate for 12 hours. The four
three-hour candidate windows now use 13 endpoint-inclusive samples with
half-weighted endpoints and stop after exactly 48 steps. The paired ETEX
comparison matched 108 station records. The pressure-level to hybrid-level
conversion for Fortran is approximate, while the candidate retains pressure
levels, so these concentration metrics are pipeline diagnostics only and do
not establish scientific parity.

### 2026-09-16 — Align synthetic comparison time windows
**Impact**: output-only (validation runner timing and concentration averaging)
**Files**: `src/bin/fortran-validation.rs`,
`scripts/compare_concentrations.py`, `scripts/compare-fortran.sh`
**Validation**: The candidate now runs exactly 24 900-second steps and
averages its 05:30, 05:45, and 06:00 concentration samples with FLEXPART's
half-weight endpoints for the oracle's 05:30–06:00 window. The comparator
rejects mismatched output windows. A local 10,000-particle run against pinned
FLEXPART 11.1 measures gridded covariance and center differences; these are
diagnostics from one run, so RISK-03.3G-02 parity remains unverified.

### 2026-09-16 — Enforce the software WGSL advection acceptance gate
**Impact**: none (test coverage and CI)
**Files**: `tests/integration/software_advection.rs`,
`.github/workflows/software-wgpu.yml`
**Validation**: The required software adapter is asserted before dispatch.
The test measures signed eastward motion and individual particle end positions
against the #139 200 m bound. Lavapipe CI runs the same WGSL path; local WARP
execution is used during development.

### 2026-09-16 — Pair ETEX concentration windows with the Fortran oracle
**Impact**: output-only (three-hour mean replaces an end-time snapshot)
**Files**: `src/bin/etex-run.rs`, `scripts/etex/compare_oracle_observations.py`,
`fixtures/etex/real/config/COMMAND`, `fixtures/etex/real/config/OUTGRID`
**Validation**: The ETEX driver now samples every 900 seconds and averages
12 post-step samples for each 10,800-second window. The later mini-run entry
above corrects this to FLEXPART's 13 endpoint-inclusive, half-weighted
samples. The paired comparator rejects unmatched windows,
missing fields, and incomplete station coverage. Focused synthetic comparator
tests and a release build passed. A real ERA5/ETEX run is still required
before reporting observational metrics or a parity result.

### 2026-09-16 — Pin oracle environment and capture run provenance
**Impact**: none (Fortran build environment and comparison reporting)
**Files**: `docker/Dockerfile.fortran`, `scripts/compare-fortran.sh`,
`scripts/run-etex.sh`, `scripts/write_oracle_run_manifest.py`
**Validation**: The image uses a digest-pinned Ubuntu base, a dated apt
snapshot and the portable `arch=x86-64` Fortran build profile. Both Docker
comparison paths record the image, installed packages, executable hash,
revision, adapter and raw-artifact hashes. The manifest states when a random
seed is unavailable; it does not claim scientific parity.

### 2026-03-06 — Fused Hanna+Langevin default production path
**Impact**: none (identical physics, different execution path)
**Files**: `langevin_fused.wgsl`, `gpu/langevin_fused.rs`, `simulation/timeloop.rs`
**Validation**: The production path fuses Hanna PBL turbulence parameterisation
and Langevin velocity update into a single GPU dispatch (`langevin_fused.wgsl`),
eliminating the intermediate HannaParams buffer and one dispatch barrier.
Physics is identical to the separated shaders (verified by textual diff of
every function). The separated Hanna → Langevin path is retained under
`FLEXPART_GPU_VALIDATION=1` for scientific validation.

*Note*: A full mega-kernel approach (advection + Hanna + Langevin + deposition
in one dispatch) was attempted and abandoned due to severe register pressure
on the target GPU. Its source, `particle_step.wgsl` and `particle_step.rs`, was
removed in #514; the last revision that contains it is `b92e862`.

### 2026-03-06 — GPU-side PBL diagnostics
**Impact**: numerics (minor — f32 vs previous CPU f32, same formulas)
**Files**: `pbl_diagnostics.wgsl`, `gpu/pbl.rs`, `simulation/timeloop.rs`
**Validation**: PBL parameters (u*, w*, L, h) now computed on GPU per grid
cell. Same formulas as CPU reference (`io/pbl_params.rs`). CPU reference
retained for tests.

### 2026-03-06 — GPU-side dual-wind temporal interpolation
**Impact**: numerics (minor — interpolation order changed)
**Files**: `advection_dual_wind.wgsl`, `advection_texture_dual_wind.wgsl`,
`gpu/advection.rs`, `simulation/timeloop.rs`
**Validation**: Wind brackets (t0, t1) uploaded once per met change. GPU
performs `(1−α)·t0 + α·t1` inline during advection. Removes per-step CPU
interpolation and wind re-upload. Interpolation result is mathematically
identical (same linear formula).

### 2026-03-06 — Active particle compaction
**Impact**: none (reorders particle buffer, physics unchanged)
**Files**: `compaction.wgsl`, `gpu/compaction.rs`, `simulation/timeloop.rs`
**Validation**: Prefix-sum compaction packs active particles to the front
of the buffer, reducing wasted GPU work on inactive particles.

### 2026-03-06 — hanna_short recalculation between sub-steps
**Impact**: physics
**Files**: `langevin.wgsl`
**Validation**: Fortran comparison shows vertical mean gap reduced from 86m
to 22m (74% improvement). sigma_z ratio = 0.94. Between each vertical
sub-step (except the last), `sigw`, `dsigwdz`, and `tlw` are recalculated
at the particle's new height using the Hanna (1982) profile equations,
exactly matching Fortran's `hanna_short(zt)` call in `advance.f90`.

### 2026-03-06 — Vertical turbulence sub-stepping (ifine=4)
**Impact**: physics
**Files**: `langevin.wgsl`, `advection.wgsl`, `advection_texture.wgsl`,
`gpu/langevin.rs`, `physics/langevin.rs`, `simulation/timeloop.rs`
**Validation**: All 35 tests pass. `physics_validation_advection_turbulence_pbl`
confirms PBL confinement, mass conservation, and advection direction with
n_substeps=4. Vertical turbulence now matches Fortran's `ifine` sub-stepping:
each timestep splits the vertical Langevin update into 4 sub-steps with
`dt_sub = dt/4`, applying displacement and PBL reflection between each.
Advection shader no longer applies `turb_w` to vertical displacement.

### 2026-03-06 — PBL boundary reflection kernel
**Impact**: physics
**Files**: `pbl_reflection.wgsl`, `gpu/pbl_reflection.rs`,
`simulation/timeloop.rs`
**Validation**: Fortran comparison shows GPU particles confined within
[0, BLH] with correct reflection behavior. Vertical mean z gap reduced
from >1000m to 180m vs Fortran.

### 2026-03-06 — Fix has_level_heights() ground-level detection
**Impact**: physics (critical)
**Files**: `advection.wgsl`, `advection_texture.wgsl`,
`concentration_gridding.wgsl`
**Validation**: Fixed bug where `level_heights[0]=0.0` caused fallback to
grid-level indexing. Now checks top-most level. Prevents particle clamping
to [0, nz-1] meters when first wind level is at ground.

### 2026-03-06 — Apply turbulent velocities to advection
**Impact**: physics (critical)
**Files**: `advection.wgsl`, `advection_texture.wgsl`
**Validation**: Particles now disperse correctly. Before this fix, Langevin
computed turb_u/v/w but advection ignored them — dispersion was zero.

### 2026-03-06 — Fix pos_z meters-vs-levels in advection and gridding
**Impact**: physics (critical)
**Files**: `advection.wgsl`, `advection_texture.wgsl`,
`concentration_gridding.wgsl`
**Validation**: `pos_z` (meters) is now correctly converted to fractional
grid level for wind sampling and to output level for gridding. Before,
particles were clamped to z < 3m.

---

## PR checklist (copy into PR description)

```markdown
### Scientific impact

- [ ] Does this PR modify shaders, physics modules, or advection logic?
- [ ] If yes: entry added to `docs/scientific-changelog.md`
- [ ] `cargo test` passes (all integration + scientific invariant tests)
- [ ] `physics_validation_advection_turbulence_pbl` test passes
- [ ] No new linter warnings in modified files
```

### 2026-10-10 — Add scoped shared-height U/V GPU preparation (#184)
**Impact**: numerics (new preparation stage; no consumer adoption)
**Files**: `src/gpu/shared_height.rs`, `src/shaders/shared_height_uv.wgsl`
**Validation**: Every #118 direct pinned U/V row on actual WGSL, software and hardware,
with retained finite differences and resource provenance; vertical nonregression.

Add a GPU-only preparation stage ported from pinned FLEXPART 11.1
`verttransform_mod.f90:296-353,487-623`, using #30 heights and explicit U10/V10.
The accepted initializer is restricted to the directly verified non-restart
regional mother column `(0,0)` with pressure >100000 Pa; other routes fail closed.
No interpolation equations, W semantics, production consumers or existing
nonuniform-geometry rejections change. This establishes preparation-only device
evidence, not production advection parity. See [the lifecycle contract](shared-height-preparation.md).

## Issue #188: GPU shared-height W preparation

Add the #186 normalized-interface remap and regional interior X/Y correction on
the existing #184 target and same-source U/V resources. No physical equation,
normalization, query or production-consumer contract changes. Evaluate the
pinned latitude cosine with an f32 degree-14 even polynomial because native
GPU cosine rounding can exceed the unchanged velocity budget near
cancellation; see [the numerical proof and scope](shared-height-w-preparation.md).

## Logical particle Philox addressing (#168)

Production candidate turbulence draws are assigned to immutable logical release
members through the versioned [logical identity contract](logical-particle-identity.md).
The ordinary full-population slot order preserves existing Philox draws. The
candidate now retains those draws under reordering, repacking and artificial
cohorts. FLEXPART oracle identities and the stochastic physics formulas are
unchanged.

## Verified forward release initialization (#27)

The canonical forward path now consumes the #169/#308/#108 allocation contract
and #168 logical identity through the [verified release injection interface](release-injection.md).
Device sampling preserves the exact allocated species mass bits and releases
eligible members on the next synchronization boundary. The scoped count and
mass checks use analytical allocation evidence and actual device snapshots.
Seeded uniform sampling and unseeded stratification are candidate initialization
semantics; paired release distribution and terrain validation belong to #28.
