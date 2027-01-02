# PBL and turbulence meteorology consumer migration (#113)

Provenance marker: **Opus 5**.

Authority: FLEXPART 11.2 `d511c8cf8877a7fd1e57c48308706d0930687a62`,
flex_extract 7.1.2 `e0005c99ac81d12faa45a8ff799debbd592b0dc0`. Owning issue: #113.
Tracker: #77. Sibling inventory: [#114 deposition](deposition-meteorology-migration.md).

Planning document. It inventories the existing PBL/turbulence meteorology consumers, the
availability of every field they need, the smallest migration onto the #76/#171 handoff, and the
implementation packages that follow from it. It implements no migration, changes no turbulence
formula, adds no meteorological field and adds no shader. It does not satisfy any acceptance
criterion of #113 beyond the migration inventory that #113 and #77 require as a record.

- Inspection date: 2026-12-26. Candidate revision: branch base `e60531d3`.
- Normative reference: FLEXPART 11.2 `d511c8cf8877a7fd1e57c48308706d0930687a62` in
  `resolute-eccodes-2.34.1` ([selection contract](reference-environment.md#reference-selection)).
  Reference line numbers below are from that revision, read with
  `git show d511c8cf:src/<file>.f90`.
- Evidence level of this document: **repository and reference inspection**. No Cargo run, no GPU
  execution, no oracle comparison and no provider retrieval was performed for it, and none of its
  statements may be quoted as execution, parity or availability evidence.

## Method and evidence rules

1. A field counts as *available* only where a decoder, a derivation or a device resource was found
   that produces it. Field names, `FIELD_SPECS` entries, host struct members and synthetic test
   fixtures are **not** availability evidence, because `FIELD_SPECS` declares requirements rather
   than producers and fixtures construct their own values.
2. A consumer counts as a *production* consumer only where a call chain from a runner that a
   supported production path uses reaches it. Consumers that only tests, benchmarks or explicitly
   diagnostic binaries reach are listed separately in [A.3](#a3-test-diagnostic-and-legacy-consumers).
3. Raw provider content is taken from the stored retrieval requests and receipts under
   `FLEXPART_DATA_ROOT`, not from directory names.

## 1. Executive findings

| ID | Finding | Evidence |
| --- | --- | --- |
| F1 | The production turbulence path does not use the #76 composition facade or the #171 resident query batches at all. PBL diagnosis consumes a host-packed per-cell buffer, and the Langevin kernels read PBL diagnostics by nearest-cell index from the particle's own split coordinates. No canonical field identity, bracket identity, #30 geometry provenance or query status protocol takes part. | `src/shaders/pbl_diagnostics.wgsl`, `src/shaders/langevin_fused.wgsl:198-205`, `src/shaders/hanna_params.wgsl` |
| F2 | `ForwardTimeLoopMode::Standard` — the only mode that dispatches PBL and turbulence — requires `ForwardStepMeteorology::WithSurface`, i.e. a legacy `MetTimeBracket`. No native-weather runner constructs one: `MetTimeBracket` is built only in benchmarks, legacy/diagnostic binaries, validation and tests, and every native or scale runner opens the driver in `DeterministicAdvectionOnly`. **There is currently no production run that executes turbulence on canonically decoded weather.** **Changed by P7:** [`standard-run`](standard-runs.md) does. | `src/simulation/timeloop/forward/timestep.rs:114-121`; construction sites of `MetTimeBracket`; `ForwardTimeLoopMode::Standard` occurrences |
| F3 | The PBL kernel receives raw surface fields that were **time-blended on the host first** (`interpolate_surface_fields_linear`) and derives `ustar/oli/hmix/wstar` from the blend. FLEXPART 11.2 derives those quantities in `calcpar` at each source snapshot and interpolates the *derived* quantities afterwards. The order is inverted. | `src/simulation/timeloop/forward/meteorology.rs:140-177`; `getfields_mod.f90:879-1151`; `interpol_mod.f90:658-834`; #113 comment on the #120 follow-up. **Closed for canonical surface fields** by [P5](#p5-derive-the-diagnostics-at-source-times-and-interpolate-the-derived-quantities); host fields keep the old order |
| F4 | Particle-level PBL quantities use a nearest-cell lookup; 11.2 uses bilinear horizontal plus temporal interpolation for `ustar`, `wstar` and `oli` (inverting the interpolated `oli`, not interpolating `ol`), and for `hmix` either bilinear interpolation or the **maximum over the four stencil cells**, selected by `interpolhmix`. | `src/shaders/langevin_fused.wgsl:198-205`; `interpol_mod.f90:719-750`, `interpol_mod.f90:1124-1163` |
| F5 | The Langevin density drift uses one host `f32` for the whole population (`ForwardStepForcing::rho_grad_over_rho`), while 11.2 interpolates `rho` and `drhodz` bilinearly and temporally per particle and then vertically per substep position. Deterministic mode rejects any nonzero value. | `src/simulation/timeloop/forcing.rs:90-101`; `interpol_mod.f90:782-820`, `interpol_mod.f90:909-924` |
| F6 | The surface sensible heat flux and the two surface stress components are absent from the ERA5 raw requests, from the flex_extract preparation group, from the assembled analyses and from the decoder inventory. The gap is a **missing provider input**, not a decoding gap. **Closed for stage B** by #622-#624: a dataset with the flux supplement decodes to canonical fluxes. | `scripts/scale/retrieve_m1_scale.py:50-57`; `scripts/scale/prepare_m1_scale.py:188`; `src/io/prepared_flex_extract.rs` record inventory; stored receipts under `FLEXPART_DATA_ROOT` |
| F7 | `friction_velocity`, `inverse_obukhov_length`, `mixing_height`, `convective_velocity_scale` and `tropopause_height` have **no canonical producer**. They are FLEXPART-derived quantities; the candidate derives a reduced subset inside the PBL kernel and otherwise accepts host-provided values. | `src/meteorology/field.rs:373-401`; `src/shaders/pbl_diagnostics.wgsl`; `docs/gpu-meteorology-composition.md` readiness row |
| F8 | `turbulence_above_pbl` and `turbulence_mesoscale` have no candidate consumer at all, so `tropopause_height` has no consumer either although `Requirements::pbl_turbulence()` lists it. | `turbulence_mod.f90:187,229`; no corresponding kernel or operator in `src/shaders/`, `src/simulation/timeloop/forward/operators.rs` |
| F9 | `FLEXPART_GPU_PBL_CPU=1` still replaces the GPU PBL diagnosis with a host computation in both drivers. The CBL kernels exist but are composed into no driver. | `src/simulation/timeloop/forward/meteorology.rs:150-177`, `src/simulation/timeloop/backward.rs:57,601`; `cbl` references confined to `src/gpu/cbl.rs`, `src/physics/cbl.rs`, `src/shaders/cbl*.wgsl` and tests |

## Part A — consumer inventory

### A.1 Production consumers

"Production" here means: reachable from `ForwardTimeLoopDriver`/`BackwardTimeLoopDriver` operator
composition without a test harness. F2 qualifies what that currently means in practice.

| # | Consumer (file : symbol) | Production path | Required meteorological input | Residency | Spatial sampling | Temporal semantics |
| --- | --- | --- | --- | --- | --- | --- |
| A-1 | `src/gpu/pbl.rs : encode_pbl_diagnostics_gpu_with_kernel`, kernel `src/shaders/pbl_diagnostics.wgsl` | `forward/operators.rs:145` (`standard && use_gpu_pbl`); `backward.rs:601` | per grid cell: surface pressure, 2 m temperature, 2 m dewpoint, 10 m wind components, sensible heat flux, surface solar radiation, surface stress magnitude, and optionally provided `u*`, `1/L`, `hmix` | host-packed 48-byte `SurfaceCellInput` uploaded each step; outputs 7 device arrays per cell | met grid cell centres, no interpolation | inputs already blended on the host between the two bracket times (F3) |
| A-2 | `src/gpu/langevin_fused.rs : encode_langevin_fused_gpu`, kernel `src/shaders/langevin_fused.wgsl` with `hanna_profiles.wgsl` + `langevin_update.wgsl` prepended | `forward/operators.rs:218` (standard, non-validation) | A-1 outputs `pbl_ustar`, `pbl_wstar`, `pbl_hmix`, `pbl_oli`; one host scalar `rho_grad_over_rho`; `dt`, substep count | device-resident particles plus the A-1 grid arrays | **nearest cell** from the particle's split coordinates (`langevin_fused.wgsl:201-205`) | PBL arrays are one blended snapshot per step; no per-substep refresh |
| A-3 | `src/gpu/hanna.rs : encode_hanna_params_gpu_with_kernel` + `src/gpu/langevin.rs : encode_update_particles_turbulence_langevin_gpu_with_hanna_output_and_kernel`, kernels `hanna_params.wgsl` + `langevin.wgsl` | `forward/operators.rs:237` (validation mode) and `backward.rs:758-768` (always) | as A-2 | as A-2 | as A-2 | as A-2 |
| A-4 | Vertical substep orchestration inside A-2/A-3 (`params.n_substeps`, one reflection at the ground or at `h` (#641), `hanna_short` between substeps) | kernel-internal; host supplies only `langevin_vertical_substeps` (1..=4, default 4) | none beyond A-2 | device | — | fixed count; 11.2 derives `ifine` from CTL and re-evaluates `hanna_short` before the displacement (#500) |
| A-5 | Transport coupling: the resident advection predictor/corrector adds `turb_u`/`turb_v` to the sampled wind | `advection_predictor_query.wgsl`, `advection_corrector.wgsl` | none directly; consumes A-2/A-3 particle state | device | per-particle | per step; in deterministic mode the turbulence components stay zero |

#### Units, signs and reference frames of the A-1 inputs

| Quantity | Candidate boundary | FLEXPART 11.2 | Note |
| --- | --- | --- | --- |
| Sensible heat flux | W m⁻², **positive upward** at the canonical boundary (`src/meteorology/field.rs:345`) and in the kernel | GRIB 146 is accumulated and downward-positive; `windfields_mod` negates and de-accumulates, clamps to `[-400, 200]` in the profile fallback | the sign conversion is a decoder obligation that no decoder currently performs (F6) |
| Surface stress | two components, N m⁻² (`field.rs:359-366`); the kernel consumes the magnitude | `sfcstress = sqrt(ewss² + nsss²)` after de-accumulation, with a neighbour average filling zero pairs | the zero-pair fill is part of P5: [contract](research/zero-surface-stress-649.md) |
| 2 m temperature, 2 m dewpoint, 10 m wind, surface pressure | K, K, m s⁻¹, Pa; cell centres | same | decoded canonically by #540 but delivered to A-1 through the legacy host struct |
| `u*`, `1/L`, `hmix`, `w*` | m s⁻¹, m⁻¹, m, m s⁻¹; A-1 prefers provided values over its own derivation | derived in `calcpar` from `scalev`, `obukhov`, `richardson` | the candidate has no Richardson mixing height, no excess-temperature iteration and no subgrid orography excess; the differences are recorded in `pbl_diagnostics.wgsl` and in [reference-semantics-inventory](agent/reference-semantics-inventory.md) |
| `rho`, `drho/dz` | one run-wide host scalar `rho_grad_over_rho` | per-particle bilinear + temporal + vertical interpolation | F5 |
| Tropopause height | m (`field.rs:394`) | `interpol_htropo_hmix` supplies it to `turbulence_above_pbl` | no candidate consumer (F8) |

#### Provenance and validation contracts attached today

- A-1/A-2/A-3 carry GPU execution evidence through the normal pass counters and adapter class of
  the driver submission; they carry **no** canonical field identity, bracket identity or #30
  geometry provenance, because they do not consume canonical resources.
- The registered focused checks are `pbl_options_contract`, `gpu::pbl::tests`, `gpu::hanna::tests`,
  `physics::hanna::tests` and the `physics_validation` integration test
  ([test map](agent/test-map.md)).
- Open findings for the PBL corpus cases (`CORPUS-PBL-004-006`) are blocked on #64/#151 with
  `INPUT_EQUIVALENCE_NOT_DEMONSTRATED`; they are not unblocked by anything in this document.

### A.2 How the production consumers are reached

```
native weather (#579)  ->  canonical bracket only  ->  DeterministicAdvectionOnly  ->  no PBL, no turbulence
legacy MetTimeBracket  ->  WithSurface            ->  Standard                     ->  A-1 .. A-5
native weather with PBL grids  ->  canonical bracket only  ->  Standard (forward)    ->  A-1 .. A-5   (P7)
```

Before [P7](#p7-standard-mode-entry-on-the-native-weather-stream) the only configuration of `Standard` mode on canonical
input was "legacy surface bracket plus canonical fields", in tests and in no runner. The backward driver still needs it.

### A.3 Test, diagnostic and legacy consumers

| Consumer | Why it is not a production consumer |
| --- | --- |
| `src/bin/corpus-run.rs` (`Standard` + legacy `MetTimeBracket`) | legacy diagnostic timestep; recorded as such in `docs/open-findings.json` |
| `src/bin/etex-run.rs`, `src/bin/fortran-validation.rs` | validation binaries with their own meteorology construction |
| `src/bin/bench-timeloop.rs`, `src/bin/bench-canonical.rs`, `benches/advection.rs` | benchmarks |
| `compute_pbl_parameters_from_met` via `FLEXPART_GPU_PBL_CPU=1` | host replacement for the GPU kernel; not GPU evidence under `docs/GPU_CONTRACT.md`, and `scripts/check_ci_test_coverage.py:180` rejects coverage rows that set it |
| `src/gpu/cbl.rs`, `src/physics/cbl.rs`, `src/shaders/cbl*.wgsl` | standalone kernels and CPU reference, composed into no driver |
| `src/gpu/meteorology/*_tests.rs`, `tests/*` | harness-constructed brackets |

## Part B — field availability

### B.1 Classes

1. canonically available and productively consumed
2. canonically available, not connected to this consumer
3. present in the raw dataset, not decoded or not prepared
4. meteorological transformation not implemented
5. missing provider input
6. open scientific semantics
7. only present in legacy or synthetic test paths

A field may carry several classes when different parts of the chain fail for different reasons.

### B.2 Field-to-consumer matrix

| Canonical field | Consumers | Class | Justification |
| --- | --- | --- | --- |
| `wind_u`, `wind_v` | A-5 (advection), 11.2 profile fallback for `u*` | 1 for advection, 2 for the PBL fallback | decoded, device-resident and consumed through #76/#184/#188; never reaches A-1 |
| `temperature`, `specific_humidity` | required by `Requirements::pbl_turbulence()`; needed by a Richardson mixing height and by virtual temperature | 2 | decoded by #540; no PBL consumer |
| `surface_pressure` | A-1 | 2 + 7 | canonically decoded, but A-1 receives it through the legacy host `SurfaceFields` |
| `temperature2m`, `dewpoint2m`, `wind_u10m`, `wind_v10m` | A-1 | 2 + 7 | as above |
| `orography` | 11.2 uses subgrid orography for the mixing-height excess | 2 + 6 | decoded for #30 geometry; the excess term is unimplemented and its semantics are owned by #63 |
| `sensible_heat_flux` | A-1 | **5** (+4 for the sign/de-accumulation transform, +7 for today's host value) | not requested (param 146 absent from `retrieve_m1_scale.py:50-57`), not in `OG_acc_SL`, not in the 13-record decoder inventory |
| `surface_stress_eastward`, `surface_stress_northward` | A-1 | **5** (+4, +7) | params 180/181 absent from the same three places |
| `surface_solar_radiation` | A-1 consumes it; scientifically it belongs to dry deposition (#114) | 5 | param 176 absent; listed for completeness of the A-1 input set |
| `friction_velocity`, `inverse_obukhov_length`, `convective_velocity_scale` | A-1 output, A-2/A-3 input | **4** | derived in 11.2 `calcpar`; no canonical producer; candidate derivation is reduced |
| `mixing_height` | A-1 output, A-2/A-3 input | **4 + 6** | no Richardson height, no excess temperature, no orography excess; the fallback semantics are owned by #63 |
| `tropopause_height` | none (F8) | 4 + 6 | no consumer; above-PBL turbulence unported (#62) |
| `air_density`, `density_gradient` | A-2/A-3 drift term | **4** | declared in `field.rs:231-242` and accepted as vertically sampled by `src/gpu/vertical/preparation.rs:429-430` and `src/meteorology/vertical_sampling.rs:411-412`, but produced by no decoder and by no #30 derivation; production uses the host scalar of F5 |
| precipitation, land use, snow depth, cloud fields | deposition and wet scavenging | out of scope | owned by #114/#119/#227 |

### B.3 ERA5 chain for the missing flux fields

Stages, with the state of each for the sensible heat flux and the two stress components:

| Stage | Artifact | State |
| --- | --- | --- |
| raw request | `scripts/scale/retrieve_m1_scale.py:50-57` as consumed by `scripts/scale/era5_dataset.py` | surface analyses request `129/165/166/167/168`; model levels `77/130/131/132/133`; the only forecast request is `type=fc, levtype=sfc, param=142/143, step 1..12` at 06/18 UTC. **146/180/181/176 are not requested.** |
| stored raw bytes | `FLEXPART_DATA_ROOT/ERA5/europe-2018-12/complete` | inspected on 2026-12-26: 11 `*-ml.grib`, 12 `*-spectral-lnsp.grib`, 12 `*-surface.grib` with receipts, no rain files yet, `.staging/.lock` held and zero-byte staged files, i.e. the #611 retrieval was still running. The stored receipts confirm the parameter lists above. |
| preparation | `scripts/scale/prepare_m1_scale.py:188` | `producer.params = {"OG_acc_SL": ["LSP/CP", "SFC", "1", "0.25/0.25"]}`. Upstream flex_extract `EcFlexpart.py` uses `"LSP/CP/SSHF/EWSS/NSSS/SSR"` for the same group, so the de-accumulation step is deliberately restricted to precipitation. |
| assembled analysis | `complete.grib` consumed by the decoder | contains only what preparation wrote |
| canonical decoding | `src/io/prepared_flex_extract.rs` | fixed 13-record inventory (134, 129, 167, 168, 165, 166, 130, 133, 131, 132, 77, and 142/143 as `NotDecoded`); a file carrying extra flux records has no admission path |
| device residency | #76/#87-#90 | nothing to upload |

Therefore the flux gap is **class 5 at the provider stage**, and classes 4 and 3 appear only
downstream of a provider change. This conclusion rests on the stored requests, receipts and code
above, not on file or variable names.

### B.4 Proposed additive dataset extension

Additive change only; it must not alter the running #611 declaration, its `request_sha256`, its
raw directory or any published dataset. **No download was started for this document.**

Required MARS parameters, in the same request family as the existing rain forecast request
(`class=ea, expver=1, stream=oper, type=fc, levtype=sfc, format=grib`, identical `area` and
`grid`, base times 06/18 UTC, `step` as for 142/143):

| Parameter | Short name | Meaning | Needed by |
| --- | --- | --- | --- |
| 146.128 | `sshf` | surface sensible heat flux, accumulated, downward-positive | A-1 (`scalev`, `obukhov`, `w*`) |
| 180.128 | `ewss` | eastward turbulent surface stress, accumulated | A-1 (`u*`) |
| 181.128 | `nsss` | northward turbulent surface stress, accumulated | A-1 (`u*`) |
| 176.128 | `ssr` | surface net solar radiation, accumulated | A-1 input; scientifically dry deposition (#114) |

Preparation side: add the four parameters to the `OG_acc_SL` group so the pinned `deacc_fluxes`
step (`RRINT=0`) de-accumulates them into the flux file, and admit them into the assembled
analysis.

Cost, from `era5_dataset.py plan` for `europe-21d`: 43 forecast files, 1028 messages, 97.7 MB for
two parameters out of 11.61 GB raw. Four additional parameters triple the forecast volume, i.e.
roughly **+195 MB raw (+1.7 %)**; the model-level volume is unchanged.

The request side exists as a separate [supplement](era5-datasets.md#supplement-with-the-surface-flux-parameters)
to the unchanged declaration (#622). The supplements of stage B and of `europe-21d` are retrieved and
[prepared](era5-datasets.md#extended-prepared-dataset) (#623), with evidence for
[stage B](era5-datasets.md#evidence-of-the-small-dataset) and [Europe](era5-datasets.md#evidence-of-the-europe-dataset).
The decoder gives [canonical fluxes](prepared-flex-extract-decoder.md#surface-fluxes) (#624). Decoding the Europe files is not part of this evidence.

Open questions that the extension must answer rather than assume are listed in
Part E below.

### B.5 Migration status record

The record form that #113 and #77 require. "Blocked" names the package or issue that must land
first; no status below is a completion claim.

| Field or consumer | Status | Blocked by |
| --- | --- | --- |
| `wind_u`, `wind_v` for transport | MIGRATED (#112/#184/#188, not this issue) | — |
| `surface_pressure`, `temperature2m`, `wind_u10m`, `wind_v10m` into A-1 | MIGRATED on request, both drivers ([P4](#p4-feed-pbl-diagnosis-from-canonical-fields-through-76)) | read by [`standard-run`](standard-runs.md) (P7) |
| `dewpoint2m` | MIGRATED on request: virtual temperature at 2 m (#667) | read by `standard-run` (P7) |
| `sensible_heat_flux`, `surface_stress_eastward`, `surface_stress_northward` into A-1 | MIGRATED on request (P4), for datasets with fluxes (#624); zero stress pairs are filled (P5) | read by `standard-run` (P7) |
| `surface_solar_radiation` | MIGRATED on request (P4); the kernel only passes it on | scientific ownership #114 |
| `friction_velocity`, `inverse_obukhov_length`, `convective_velocity_scale` | Derived at the source times and interpolated in time on request ([P5](#p5-derive-the-diagnostics-at-source-times-and-interpolate-the-derived-quantities)); sampled at the particle on request ([P6](#p6-sample-pbl-diagnostics-on-resident-particle-lanes)) | read by `standard-run` (P7) |
| `mixing_height` | Larger of both analyses on request (P5), and of the four nodes at the particle (P6) | read by `standard-run` (P7) |
| `air_density`, `density_gradient` | ACTIVE | #625; canonical runs sample the pair of each particle: [handoff](research/density-drift-625.md#implementation). Host winds keep the prescribed value of F5 until package E |
| `tropopause_height` | NOT APPLICABLE while #62 is open | no consumer exists (F8) |
| `temperature`, `specific_humidity` for PBL | MIGRATED on request: the Richardson mixing height reads the native columns (#667) | read by `standard-run` (P7) |
| A-2/A-3 particle-level PBL lookup | MIGRATED (P6): both drivers sample in every step with turbulence; with host fields from one grid at the step time | #117 for the host fields |
| A-4 substep orchestration | NOT APPLICABLE to this migration | #500 owns the differences |
| A-5 transport coupling | MIGRATED | — |
| CPU PBL override | BLOCKED | [P8](#p8-retire-the-cpu-pbl-replacement-on-the-production-path), with #117/#132 |
| Standard mode on canonical weather | MIGRATED forward ([`standard-run`](standard-runs.md)); backward still needs the legacy bracket | [P7](#p7-standard-mode-entry-on-the-native-weather-stream) |


## Part C — target architecture

### C.1 Invariants that every migration step must preserve

- unique canonical meteorology identity per field and bracket, and #30 geometry provenance on the
  consuming side;
- existing release and particle identities, and the 32-byte #171 query lane ABI;
- device residency: no new host round trip per step, and shared weather resources for resident
  cohorts;
- unchanged numerical contracts: the Hanna profiles, the Langevin update and the substep reflection
  stay bit-for-bit as they are, except where an owning issue changes them;
- fail-closed behaviour: a missing field, an incompatible lane geometry or an unsatisfied query
  ends the step instead of substituting a default.

### C.2 Smallest migration per consumer

| Consumer | Smallest change | Prerequisite |
| --- | --- | --- |
| A-1 inputs | replace the host-packed `SurfaceCellInput` upload with canonical surface samples obtained through #76 at the **source** times, keeping the kernel equations untouched | canonical flux fields exist (B.4 → P1-P3) |
| A-1 order | derive `u*`, `1/L`, `hmix`, `w*` at each source snapshot and blend the derived grids, instead of blending the raw inputs first | A-1 inputs migrated |
| A-2/A-3 PBL lookup | read the derived diagnostics on resident particle lanes through #171 instead of the nearest-cell index, with the lane status protocol deciding failure | derived diagnostics exist as device resources |
| A-2/A-3 drift | per-particle `rho` and `drho/dz` instead of the run-wide scalar | a canonical producer for `air_density` and `density_gradient` |
| A-4 substeps | unchanged by this migration | #500 owns the substep differences |
| A-5 | unchanged | — |

Nothing in C.2 requires a new kernel next to #171, a new sampling stage next to #87-#90, or a change
to the particle ABI.

### C.3 Convective boundary layer versus Emanuel convection

They are different consumers and must not be conflated in planning:

- the **convective boundary layer** is the unstable branch of the PBL turbulence closure
  (`turbulence_mod.f90` `cblflag==1 .and. -h/ol>5`, with `cbl` and `reinit_particle`). Its candidate
  code exists (`src/physics/cbl.rs`, `src/gpu/cbl.rs`) but is composed into no driver, and its
  scientific scope is owned by #63;
- **Emanuel convection** is a separate parameterisation with its own fields and its own issue, and
  it is explicitly out of scope here.

### C.4 Dependency on the open scientific issues

| Work | Independent of #500/#62/#63? | Reason |
| --- | --- | --- |
| provider extension, preparation, decoding of the flux fields (P1-P3) | yes | pure input plumbing; no closure semantics |
| canonical surface input for A-1 (P4) | yes | the kernel equations stay as they are |
| source-time derivation order (P5) | yes, the order is already pinned by the #120 follow-up comment on #113 | the thresholds and the fallback remain with #8/#63 |
| resident lane sampling (P6) | yes | interpolation of already-derived quantities |
| per-particle density drift (P7-data) | no for the admission of the numbers as scientific input; yes for the plumbing | derivation decided, see E-4 |
| Richardson mixing height, excess temperature, orography excess | no | #63 |
| above-PBL and mesoscale turbulence | no | #62 |
| substep order and CTL semantics | no | #500 |
| stable/neutral/unstable thresholds and corpus admission | no | #64, #151, #52 |

## Part D — implementation packages

Each package has one verifiable main claim, an implementation surface, prerequisites, a boundary
against other issues, the tests it owns, its evidence level, acceptance criteria and a stop rule.
Packages are deliberately small enough to be implemented and proven one at a time.

### P1 Declare the PBL surface flux parameters in the ERA5 dataset tooling

- **Ownership**: #622.
- **Claim**: the dataset declaration and planner can declare 146/180/181/176 in the accumulated
  forecast requests, with request identity, message count, byte estimate and raw verification,
  without changing any existing declaration or published dataset.
- **Surface**: `scripts/scale/era5_dataset.py`, `scripts/scale/retrieve_m1_scale.py`, a new
  declaration fixture under `fixtures/meteorology/era5-dataset-v1/`.
- **Prerequisites**: none.
- **Boundary**: does not touch `europe-21d.json` or any dataset in `FLEXPART_DATA_ROOT`; starts no
  retrieval; makes no statement about scientific admission.
- **Tests**: planner unit tests for the new request identity and estimate; a check that existing
  declarations keep their `request_sha256`.
- **Evidence level**: tooling, offline.
- **Acceptance**: `plan` emits the four parameters in the forecast requests of the new declaration;
  existing declaration hashes are unchanged; `verify-raw` rejects an incomplete flux file.
- **Stop rule**: if the provider rejects a parameter or a different stream/type is required, stop and
  record the provider constraint instead of inventing a substitute field.

### P2 Prepare and assemble the flux fields with the pinned flex_extract

- **Ownership**: #623.
- **Claim**: with the four parameters present in the raw input, the pinned `deacc_fluxes`
  (`RRINT=0`) writes them and the assembled analysis carries them, with receipts and hashes.
- **Surface**: `scripts/scale/prepare_m1_scale.py` (`OG_acc_SL`), `prepare_era5_dataset.py`,
  prepared-dataset manifest handling.
- **Prerequisites**: P1; raw bytes for at least one analysis day.
- **Boundary**: no decoding, no canonical semantics, no change to existing prepared datasets; the
  prepared identity is additive and declared.
- **Tests**: a preparation run on one day with an ecCodes listing of the assembled file.
- **Evidence level**: preparation tooling with independent ecCodes inspection.
- **Acceptance**: the assembled analysis contains the four records with the expected `stepType`,
  units and grid; the manifest records them; previously published prepared datasets stay valid.
- **Stop rule**: if de-accumulation requires a different interval or a different flex_extract
  switch, stop and raise the reference question rather than post-processing the values locally.

### P3 Decode the flux fields into canonical fields

- **Ownership**: #624.
- **Claim**: a prepared analysis that contains the four records decodes into
  `sensible_heat_flux`, `surface_stress_eastward`, `surface_stress_northward` and
  `surface_solar_radiation` with the documented sign convention and temporal kind, and a file
  without them is still rejected or explicitly declared as not carrying them.
- **Surface**: `src/io/prepared_flex_extract.rs` record inventory and header checks,
  `docs/prepared-flex-extract-decoder.md`.
- **Prerequisites**: P2 or an equivalent real fixture; the temporal-kind decision E-1.
- **Boundary**: no consumer change, no derivation, no #76 composition change.
- **Tests**: decoder tests against a real prepared analysis; sign and unit assertions; a rejection
  test for a file missing the records.
- **Evidence level**: decoder level against real GRIB.
- **Acceptance**: decoded values match an independent ecCodes read after the documented sign
  conversion; the decoder id or version records the inventory change; `Requirements::pbl_turbulence()`
  reports the three flux fields as satisfied for such a file.
- **Stop rule**: if the de-accumulated values cannot be labelled as either instantaneous or interval
  without a new semantic, stop at E-1.

### P4 Feed PBL diagnosis from canonical fields through #76

- **Ownership**: slice of #113; no separate issue.
- **Claim**: `pbl_diagnostics.wgsl` is dispatched from canonical #76 samples instead of the
  host-packed legacy surface buffer, with identical outputs for identical inputs.
- **Surface**: `src/simulation/timeloop/forward/meteorology.rs`, `src/gpu/pbl.rs`, the host packing
  path; the kernel body stays unchanged.
- **Prerequisites**: P3.
- **Boundary**: does not change the derivation order (P5), the lookup (P6), the equations, or the
  legacy path's continued existence for validation binaries.
- **Tests**: equality of the PBL output grids between the canonical and the legacy input path on the
  same values; a fail-closed test for a missing field.
- **Evidence level**: production-path composition with device execution evidence.
- **Acceptance**: the dispatch consumes canonical resources with field and bracket identity; a
  missing flux field ends the step; the outputs are bit-identical to the legacy path on equal input;
  an analysis with a zero stress pair is rejected ([Z-1](research/zero-surface-stress-649.md#handoff-to-113)), until P5 fills it.
- **Stop rule**: if #76 cannot deliver a required surface field without a new stage, stop and record
  the composition gap against #76's limitations.
- **Result**: implemented for the forward and the backward driver, only on request:
  [contract and evidence](canonical-timeloop-meteorology.md#surface-input-of-the-pbl-diagnosis-113). The host path stays for brackets without
  the request. P5 replaced its order. #667 and P7 added the weather stream that asks for the fields, and the memory plan.

### P5 Derive the diagnostics at source times and interpolate the derived quantities

- **Ownership**: slice of #113; no separate issue.
- **Claim**: `u*`, `1/L`, `hmix` and `w*` are derived at each meteorology source snapshot and the
  derived grids are interpolated in time, in the order that FLEXPART 11.2 uses.
- **Surface**: the PBL dispatch and its bracket handling; no change to the equations.
- **Prerequisites**: P4.
- **Boundary**: does not add the Richardson height, the excess temperature or the orography excess
  (#63); does not change thresholds (#64/#151).
- **Tests**: a two-snapshot case where blending before and after derivation differ measurably; a
  provenance assertion that the derivation ran at the source times.
- **Evidence level**: production-path composition plus a constructed order-sensitivity case.
- **Acceptance**: the derived grids are produced per source snapshot; the interpolated result equals
  the reference order; the previous order is no longer reachable on the production path; zero stress
  pairs are filled by the #649 contract before the derivation, and a stress that stays zero is a value
  ([Z-2, Z-3](research/zero-surface-stress-649.md#handoff-to-113)).
- **Stop rule**: if a source snapshot is unavailable for a required derivation, fail closed instead
  of extrapolating.
- **Result**: the order is implemented for the forward and the backward driver on canonical surface fields:
  [contract and evidence](canonical-timeloop-meteorology.md#surface-input-of-the-pbl-diagnosis-113). The host path of legacy brackets keeps
  the old order; it goes with the legacy removal (#117, #132).
- **Z-2 and Z-3** are implemented on the same path: [device result](research/zero-surface-stress-649.md#device-result-113). Neither real
  dataset has such a cell.
- **#667** moved the derivation into the preparation of an analysis and replaced its formulas by those of `calcpar`, without orography excess.

### P6 Sample PBL diagnostics on resident particle lanes

- **Ownership**: slice of #113; no separate issue — this is #113's own resident-handoff claim.
- **Claim**: the Langevin kernels obtain `u*`, `w*`, `hmix` and `1/L` through #171 resident query
  lanes with the documented status protocol, instead of a nearest-cell index.
- **Surface**: `src/shaders/langevin_fused.wgsl`, `hanna_params.wgsl`, their dispatch code and the
  query batch preparation; the Hanna and Langevin formulas stay unchanged.
- **Prerequisites**: P5; a decision on the interpolation rule, E-3.
- **Boundary**: no new sampling infrastructure next to #171; no particle ABI change; no substep
  change (#500).
- **Tests**: a lane-status test for incompatible geometry; a numerical test against the chosen
  interpolation rule; a regression test that nearest-cell behaviour is reproduced where the rule
  says it should be.
- **Evidence level**: production-path composition with device execution evidence.
- **Acceptance**: no kernel reads PBL arrays by split-coordinate index on the production path; an
  unsatisfied lane ends the step; the interpolation matches the decided rule.
- **Stop rule**: if 11.2's `interpolhmix` branch cannot be mapped onto a lane query without new
  semantics, stop at E-3.
- **Split**: P6a is the [sampler](../src/gpu/pbl_sample.rs) as an isolated device stage. P6b makes the turbulence kernels read it.
- **Original evidence (P6a)**: [cases, output and rules](../fixtures/turbulence/particle-pbl-113-v1/registration.json),
  [replay](../scripts/turbulence/particle_pbl.py). The unmodified `init_interpol`, `interpol_htropo_hmix` and `interpol_pbl` ran on
  prescribed grids with other values in every node, because all older observations use uniform fields. The rule of E-3 gives every
  word of 162 queries. Seven wrong rules, among them the nearest cell, fail the device rule.
- **Device result (P6a)**: on the MX150 (Vulkan, driver 582.42) all 162 queries meet the rule that was registered before the first
  device value. The run used revision `834bb771`, before a rebase that left the kernel, its host module and its tests byte-equal. The largest difference is 0.085 of its bound (w\*, case `distinct`); the mixing height has the same
  words. Invalid lanes, unusable corners and foreign resources are refused ([tests](../src/gpu/pbl_sample_tests.rs)). This is an
  isolated device stage and no parity claim.
- **Difference (P6a)**: the original clamps a position outside the grid and does not check values. The sampler refuses such a lane,
  and a lane with an unusable corner of either analysis, also if the weight of this corner is zero.
- **Position**: the original takes the values once in each synchronization step, at its start position and start time
  (`advance_mod.f90:190-198`, 520). P6b does the same. Before, the candidate looked its node up after the advection.
- **Composition (P6b)**: [contract](canonical-timeloop-meteorology.md#boundary-layer-values-at-the-particles-113),
  [gate tests](../src/gpu/turbulence_inputs_tests.rs), refused steps [with host winds](../src/simulation/timeloop/turbulence_tests.rs) and
  [with canonical weather](../src/gpu/meteorology/pbl_surface_tests.rs). `PblBuffers` at the step time remain for the diagnosis tests of
  the canonical path; no kernel reads them there. Production still computes them in each step. #683 owns their removal.

### P7 Standard-mode entry on the native weather stream

- **Ownership**: slice of #113; no separate issue. The mode admission changes with the input migration.
- **Claim**: a production runner can execute `ForwardTimeLoopMode::Standard` on the canonical
  native weather stream, without constructing a legacy `MetTimeBracket`.
- **Surface**: `src/simulation/timeloop/forward/timestep.rs` meteorology admission, the native
  runner's mode selection.
- **Memory plan**: [one cohort with turbulence](cohort-planning.md#one-cohort-with-turbulence). It admits no run.
- **Prerequisites**: P4 (otherwise there is no PBL input).
- **Boundary**: no scientific claim about the resulting turbulence; no campaign; no removal of the
  legacy path from validation binaries.
- **Tests**: a native-stream run in standard mode that dispatches PBL and turbulence and produces
  GPU execution evidence.
- **Evidence level**: production-path integration.
- **Acceptance**: the run executes A-1..A-5 on canonical input; the legacy surface bracket is not
  required; a missing requirement fails closed.
- **Stop rule**: if standard mode needs a field that no decoder produces, record it and keep the mode
  refused for that configuration.
- **Result**: implemented for the forward driver. A step takes canonical weather alone if the bracket has the PBL grids of its
  analyses; otherwise it is refused before the release. Runner, evidence and the missing parts: [standard runs](standard-runs.md).
  Without fluxes in the dataset there are no grids, and the run does not start.

### P8 Retire the CPU PBL replacement on the production path

- **Ownership**: **#117** owns the transitional CPU cleanup; listed here only so the migration record is complete. No new issue.
- **Claim**: the production path has no host replacement for the GPU PBL diagnosis.
- **Surface**: `src/simulation/timeloop/forward/meteorology.rs`, `src/simulation/timeloop/backward.rs`,
  `src/simulation/timeloop/options.rs`.
- **Prerequisites**: P4; coordination with the legacy-removal issues #117/#132.
- **Boundary**: the CPU implementation may remain as a diagnostic comparison target but must not be
  reachable as a production substitute.
- **Tests**: an assertion that the production dispatch ignores the environment switch.
- **Evidence level**: contract test.
- **Acceptance**: setting the variable no longer changes which implementation the production path
  runs.
- **Stop rule**: if a consumer still depends on the switch, record that dependency instead of
  removing the switch silently.

### P9 Canonical air density and vertical density gradient for the Langevin drift

- **Ownership**: #625; the derivation decision is E-4. Originals, producer contract and packages A-E: [#625 contract](research/air-density-gradient-625.md).
- **Claim**: the Langevin drift consumes per-particle `rho` and `drho/dz` from a canonical producer
  instead of one run-wide host scalar.
- **Surface**: a canonical producer for `air_density` and `density_gradient` (decoding or a #30-style
  runtime derivation), the vertical sampling path that already accepts both fields, and the drift
  input of the Langevin kernels.
- **Prerequisites**: E-4; for the per-particle handoff, P6.
- **Boundary**: does not change the drift formula, the substep structure or the particle ABI; does
  not introduce a new sampling stage.
- **Tests**: a derivation test against the hydrostatic definition used by the reference; a sampling
  test on resident lanes; a fail-closed test when the fields are absent.
- **Evidence level**: production-path composition; scientific admission belongs to the owning
  physics issues.
- **Acceptance**: the production drift reads per-particle values; the run-wide scalar is no longer
  reachable on the production path; an absent field ends the step.
- **Stop rule**: if the derivation requires a vertical-geometry semantic that #30 does not own, stop
  and raise it against #30 instead of deriving it locally.

### D.1 Order and parallelism

```
#622 ──► #623 ──► #624 ──► P4 ──┬──► P5 ──► P6
 (P1)     (P2)     (P3)         ├──► P7
                                └──► P8 (#117)

#625 (P9, gated on E-4) ────────────► per-particle drift (after P6)
```

- P1 (#622), P2 (#623), P3 (#624) are strictly sequential, because each proves the stage the next one consumes.
- After P4, the branches P5/P6, P7 and P8 are independent and may be worked in parallel, with the
  usual single-writer rule per file.
- P9 runs beside the chain once E-4 is decided; its per-particle handoff waits for P6.
- Nothing in this chain unblocks #62, #63, #64, #151 or #500, and none of them blocks P1-P4.

## Part E — open scientific decisions

| ID | Decision | Owner candidate | Blocks |
| --- | --- | --- | --- |
| E-1 | Temporal kind of the de-accumulated fluxes: instantaneous point values from the `dapoly` interpolation, or interval means with an explicit interval. #120 defined the eligibility rule for instantaneous surface fluxes; the de-accumulated prepared values must be classified against it. **Decided** (#624): point values, `Instantaneous`. Edge records of `deacc_fluxes` are excluded by the preparation ([rule](prepared-flex-extract-decoder.md#surface-fluxes)). | #120 / #32 | P3 |
| E-2 | Whether the neighbour-average fill for zero stress pairs in `windfields_mod` is part of the canonical decoding or of the diagnosis. **Decided** (#649): neither. It is the first step of the PBL derivation for each source analysis (P5, Z-2), on the GPU. The decoder keeps the raw zeros and counts them. **Implemented** in P5. [Contract, originals and handoff](research/zero-surface-stress-649.md). Stage B has no pair. | #649 (decision), #113 | P4 (refusal), P5 (fill) |
| E-3 | Interpolation rule for the derived diagnostics on particle lanes: bilinear for `u*`, `w*`, `oli` with `ol = 1/interpolated(oli)`, and for `hmix` either bilinear or the stencil maximum, as 11.2 selects by `interpolhmix`. The candidate currently has neither. **Answered from the source** (#63): `interpolhmix` is a constant `.false.` in the pinned original, so `hmix` is the maximum of the four corners at both analyses ([crosswalk](research/convective-pbl-63.md#values-at-a-particle)). **Observed** in P6 with other values in every node: first space at each analysis, then time. | #8 / #63 | P6 |
| E-4 | Whether `air_density` and `density_gradient` become canonical derived fields (a #30-style runtime derivation) or stay a forcing input. Until then the Langevin drift uses one run-wide scalar, which cannot represent the reference. **Decided**: canonical derived fields from a separate GPU producer on the #184 common heights, [#625 contract](research/air-density-gradient-625.md). | #625 (decision part), #30 | per-particle drift |
| E-5 | Whether the mixing height stays the configured fallback or acquires the Richardson and excess-temperature treatment, and what happens to the subgrid orography excess. Package for the Richardson height and the excess temperature: #667, with [original cases](research/convective-pbl-63.md#derivation-for-one-analysis). The orography excess stays open. | #63 | PBL parity |
| E-6 | Whether above-PBL and mesoscale turbulence enter the candidate at all, which decides whether `tropopause_height` ever gets a consumer. **Decided** for the part above the PBL: #643 reads the tropopause height ([report](research/above-layer-transport-643.md)). Mesoscale turbulence stays out (off by default in 11.2). | #62, #643 | scope of #113's "all consumers" |

## Part F — what this document does not establish

- It does not show that any PBL or turbulence result is correct, and it changes no verdict in
  `docs/open-findings.json`.
- It does not show that the flux fields are retrievable; that requires P1 and a provider request.
- It does not claim that #113 is satisfied. #113 remains open; this document provides the migration
  inventory that #113 and #77 require, and the packages that would satisfy the rest.
