# Canonical driver preparation (#173 / #197)

Both real driver `prepare_canonical_meteorology` methods adopt
`CanonicalMeteorologyBracket::from_shared_height_vector`. The bracket lends two
exact Snapshots, their opaque #30 runtime views and matching #184 prepared U/V
and #188 corrected W owners. The slot calls the existing
`CanonicalGpuField::from_shared_height_vector` constructor for all three fields.
No wind, target, normalization or correction is reconstructed at this boundary.
A canonical W field is optional; #30 normalized interface motion is authoritative.

An `IdentifiedSnapshot` owns its data read-only and carries the SHA-256 that was
computed from them. Hand it to the bracket to adopt an analysis without hashing it
again (#473). A plain `Snapshot` still works and is hashed once for each bracket.
Adoption compares this identity with the #30 lineage and with the prepared U/V
owner, as before. Nobody can state an identity: the type has no such constructor,
no deserialization and no mutable access. Changed data need a new
`IdentifiedSnapshot`. The hash function and all recorded values are unchanged.
Geometry reconstruction and the uploads of U, V and W take the same two kinds of
source (#486). Create the `IdentifiedSnapshot` first and use it for all of them, then
an analysis is hashed once. Each of these steps hashes a plain `Snapshot` again.

The same types carry the proof that the data are valid (#586). The first consumer runs all
checks of `Snapshot::validate`; later ones check only what depends on them: required
fields, time, grid, target, device and identities. Only a passed check records the proof.
Loaded, changed and plain data have none ([checks and cost](benchmarks/snapshot-validation-586-v1.md)).

Use `driver.meteorology_context()` for explicit source uploads and caller-owned
#184/#188 preparation encoders. Initialize the existing `SharedHeightTarget`
once at initial mother-member preparation, retain it for the run and prepare new
members against that owner. Submit preparation before the timestep in queue
order. Adoption does not submit, wait or read status. The first timestep of an
adopted bracket checks the target, every U/V/W column status and all prepared
values on device, and every timestep reads that [verdict](resident-advection.md)
(#476). An unsubmitted, incomplete or failed preparation therefore cannot publish
scientific state. It rejects all timesteps of that bracket, also if the preparation
is submitted later.

Each driver retains its first successfully adopted target independently of every
caller slot; even replacing the slot cannot reinitialize the target. The target
is bound only after complete host validation.

The caller retains `CanonicalMeteorologySlot` across steps. It owns an Arc of
three canonical fields and the complete prepared source dependencies. Unchanged
source identities and identical prepared owners reuse the Arc without uploads.
Replacement calls #190's exact source/geometry/time/normalization/context checks.
A different target owner rejects even for equal height bytes, and a prepared run
cannot revert to native meteorology. Failed adoption leaves the previous slot
intact. Adjacent source members can be cloned into the next pair against the same
run target. The timestep also retains the prepared W owners (and thus U/V,
native uploads that were not [released](shared-height-w-preparation.md#release-of-the-native-uploads),
context and target) through deferred submission checkpoints.

Both current and signed advanced times resolve through #89 before production
work. Forward adds dt; backward subtracts it. Both times must be covered, even
when the legacy diagnostic bounds option permits clamping. Production preflight
checks the exact driver context, coordinate grid and retained shared-target
transport boundary before releases. See [resident advection](resident-advection.md).

The construction of a bracket checks every U and V value and all time metadata of
both snapshots once and keeps the validated times. The adoption checks the same borrowed
snapshots again. A step resolves its two times from these and reads no wind value
again (#475). The bracket borrows its snapshots immutably and lives as long as the
adopted fields, so the values cannot change under a finished check. The fields hold no
copy of a snapshot or of field values and create no device buffer (#541). New data need a new bracket and
therefore a new check. `resolve_temporal_bracket` serves callers without such an owner
and still checks everything on every call.

`CanonicalMeteorologyBracket::new` retains the #173 native/normalized-center-W
representation for explicit diagnostic sampling only. Production timesteps reject
it. The existing `canonical_timeloop_meteorology` target still verifies that
compatibility owner's resident queries, source/motion transitions, retained-owner
execution and context/time rejection. Its diagnostic clock steps are explicitly
named legacy calls; they are not #197 production evidence.

## Evidence and supported envelope

[Shared advection evidence](shared-advection.md) exercises the actual forward and
backward production drivers, current and advanced samples, signed time, resource
reuse, failures and supported displacement. The #186 genuine linked binary
replays exact driver queries on an invariant-top control; the unchanged #190
query target covers the original nonuniform fractional-stencil cases.

The supported production route is regional mother-grid AGL, #184's accepted
initial (0,0) pressure selection, normalized interface omega and complete prepared
U/V/W. Native column/member heights may differ. [#198's ordinary transport action](transport-top.md)
uses the device run-target endpoint before advanced sampling and after correction.
Restart/fallback, global/nested/polar/ETA/ASL, requested settling (#203), wider
precision/adaptive-PBL routes and operational provider decoding remain unsupported.
No full FLEXPART production parity is claimed; scenario-8 trajectory precision
remains without an approved comparison policy (#204).

## Surface input of the PBL diagnosis (#113)

`CanonicalMeteorologyBracket::with_pbl_surface` adds the surface fields of its own two snapshots to a bracket. Only a run
with turbulence asks for them. The forward and the backward driver then diagnose the PBL from these fields and read no
host surface field, also if the `MetTimeBracket` has some.

| Item | Rule |
| --- | --- |
| Fields | surface pressure, 2 m temperature, 10 m wind, both stress components, sensible heat flux, solar radiation |
| Identity | snapshots, times and grid of the bracket. `CanonicalMeteorologyIdentity::pbl_surface` names the fields |
| Path | #76 upload per bracket; [`pbl_surface_input.wgsl`](../src/shaders/pbl_surface_input.wgsl) forms the input cells of each analysis and the stress magnitude; [`surface_stress_fill.wgsl`](../src/shaders/surface_stress_fill.wgsl) follows only for an analysis with zero stress pairs; [`pbl_diagnostics.wgsl`](../src/shaders/pbl_diagnostics.wgsl) derives the PBL grids of each analysis; the #89 kernel interpolates them |
| Order | derive at the time of each analysis, then interpolate the results, as FLEXPART 11.2 does (`getfields_mod.f90:188-282`, `interpol_mod.f90:719-750`). The other order is not reachable with canonical fields. The host path still blends first |
| Zero stress pair | filled for each analysis on the complete grid, before the diagnosis and before the interpolation in time, with the in-place scan of 11.2 ([contract](research/zero-surface-stress-649.md#contract-v1)). Only the working cells change; the canonical fields keep the zeros |
| Stress still zero | a value: u\* gets its floor and there is no estimate from the 10 m wind. The floor is 1e-4 m/s, in 11.2 1e-8 m/s; [#667](https://github.com/Grodahn/flexpart-gpu/issues/667) owns this difference. In host fields a stress of zero still means that it is missing |
| Interpolated | u\*, w\*, 1/L, both fluxes and the stress magnitude: linear in time. At the time of an analysis they are the values of this analysis |
| Mixing height | the larger of both analyses at every time, also at the time of an analysis: 11.2 does not interpolate it (`interpolhmix` is `.false.`). [`pbl_mixing_height_bracket.wgsl`](../src/shaders/pbl_mixing_height_bracket.wgsl) owns the rule. Today both have the fallback height |
| Not provided | u\*, 1/L and mixing height: the kernel derives the first two and uses its fallback for the third, as before |

The request fails before any upload if an analysis

- lacks one of the fields, has a value that is not finite, or a flux is not a point value;
- has a heat flux of zero in every cell, or both stress components of zero in every cell;
- has a stress whose square exceeds binary32;
- has a zero stress pair and fewer than two cells in a direction, or more than 3,276 rows.

`FLEXPART_GPU_PBL_CPU=1` cannot replace this diagnosis: the step ends with an error.

- **Without the request** a run has no further pipeline, upload, buffer or dispatch, and its identity has no new key.
- Every step derives both analyses again, so no step depends on the submission of an earlier one. `CanonicalPblSurface::derived` lends
  the grids of both analyses to the [sampler at the particles](../src/gpu/pbl_sample.rs) (P6). No driver calls it yet.
- An analysis without a zero pair needs nothing for the fill. An analysis with one needs a dispatch with its parameters for each
  band of columns, about 3,200 cells, and the run one pipeline. The band bounds the loop iterations of an invocation, because Mesa's
  software drivers [end all loops after 65,535 without an error](research/zero-surface-stress-649.md#device-result-113). The fill has no failure status: it is in the encoder of the step like the diagnosis.
  `CanonicalPblSurface::download_zero_stress_evidence` reads back the pairs before and the zeros after it, only on request.
- Memory: 232 bytes per column for each bracket. The [plan](cohort-planning.md) does not count them yet, because no
  weather stream asks for them. [P7](pbl-turbulence-meteorology-migration.md#p7-standard-mode-entry-on-the-native-weather-stream) must add them.
- Evidence: [tests](../src/gpu/meteorology/pbl_surface_tests.rs) on software WGSL. The grids of each analysis have the bits of the
  host path at this time. A constructed case shows the order: for heat fluxes of +128 and -128 W/m² the old order gives w\* = 0 and
  1/L = 0 at the middle time, the new order gives half of w\* and an unstable 1/L. This is no comparison with 11.2.
- Evidence of the fill: [tests](../src/gpu/meteorology/zero_stress_fill_tests.rs) on the MX150 (Vulkan). The magnitudes meet the registered rule against
  the original reader (isolated kernels). Both drivers run with zero pairs in both analyses and have the grids of the standalone stages
  (production composition, synthetic fields). This is no parity of u\* or of a run.
- Stale text in two files that the [M1 registration](agent/reference-semantics-inventory.md#source-bindings) binds, for its next successor: the error
  `ZeroSurfaceStress` in `src/gpu/meteorology.rs` says that the fill is not implemented and nothing returns it any more; the comment of
  `with_pbl_surface` in `src/simulation/timeloop/meteorology.rs` says that cells with a stress of zero are refused.

## Air density and its gradient (#625)

Only physics that reads them asks for them. `WeatherStream::with_air_density` then prepares both fields for each
analysis in the submission of U, V and W, and `CanonicalMeteorologyBracket::with_air_density` adds them to the bracket.
`CanonicalMeteorologyResources::density_fields` lends them, or fails if the bracket has none. A consumer must stop then.

| Identity | How it is bound |
| --- | --- |
| Snapshot, #30 geometry, time, grid, `SharedHeightTarget`, GPU context | The pair must come from exactly the U/V owner of the bracket, compared as an object. Equal bytes of another preparation are refused. That owner is checked against snapshot and geometry like the winds. |
| Temperature, humidity, 2 m values, level coefficients, algorithm | digests in `CanonicalMeteorologyIdentity::density` and in the `density` part of every query |
| Device status | Every query requires status 2 of the target and of all columns. The scalar route also reads all values of **both** fields, the [particle sampler](research/air-density-gradient-625.md#sampler-of-the-bracketing-heights-647) only the nodes that it uses |

- **Without the request** a run has no further pipeline, upload, buffer or dispatch. Its identity and its plan have no new
  key. The [tests](../tests/weather_stream.rs) count this on the device.
- The density pair is not part of the wind verdict of #476. Transport does not read it, not even a damaged one.
- Memory: 8 bytes per column and height and 4 bytes per column for each analysis. `MeteorologyResidency::with_air_density`
  adds it to the [plan](cohort-planning.md).
