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

A run with turbulence asks its stream for the PBL grids: `WeatherStream::with_pbl_surface` (#667). The stream derives them once for
each source analysis, next to the winds, from the same native columns. `CanonicalMeteorologyBracket::with_pbl_surface` takes the
finished grids of its two analyses. The forward and the backward driver then read no host surface field, also if the
`MetTimeBracket` has some.

| Item | Rule |
| --- | --- |
| Fields | surface pressure, 2 m temperature and dew point, both stress components, sensible heat flux, solar radiation; temperature, humidity and wind on model levels; the 10 m wind as the lowest wind |
| Path | [preparation](../src/gpu/meteorology/pbl_surface/preparation.rs) of one analysis: [`surface_stress_fill.wgsl`](../src/shaders/surface_stress_fill.wgsl) only for zero stress pairs, then [`pbl_derivation.wgsl`](../src/shaders/pbl_derivation.wgsl). [Step](../src/gpu/meteorology/pbl_surface.rs): the #89 kernel interpolates in time |
| Formulas | u\*, 1/L, w\* and the Richardson mixing height of `calcpar` (`getfields_mod.f90:879-1701`), without orography excess. The header of the kernel has the crosswalk. `pbl_diagnostics.wgsl` serves host fields only, until #117 |
| Order | derive at the time of each analysis, then interpolate the results, as FLEXPART 11.2 does (`getfields_mod.f90:188-282`, `interpol_mod.f90:719-750`). The other order is not reachable with canonical fields. The host path still blends first |
| Zero stress pair | filled on the complete grid before the derivation, with the in-place scan of 11.2 ([contract](research/zero-surface-stress-649.md#contract-v1)). Only the upload changes; the canonical snapshot keeps the zeros |
| Stress still zero | a value: u\* = 1e-8 m/s, as in 11.2, and no estimate from the 10 m wind. In host fields a stress of zero still means that it is missing |
| Interpolated | u\*, w\*, 1/L, both fluxes and the stress magnitude: linear in time. At the time of an analysis they are the values of this analysis |
| Mixing height | the larger of both analyses at every time, also at the time of an analysis: 11.2 does not interpolate it (`interpolhmix` is `.false.`). The value of a particle comes from [`pbl_particle_sample.wgsl`](../src/shaders/pbl_particle_sample.wgsl). [`pbl_mixing_height_bracket.wgsl`](../src/shaders/pbl_mixing_height_bracket.wgsl) applies the same rule to the grids at the step time, which only tests read (#683) |
| Identity | hashes of the uploaded words, identity of the U/V member, algorithm and fill contract (`PblSurfaceIdentity`). `CanonicalMeteorologyIdentity::pbl_surface` names the fields |

The preparation fails before it uploads the surface if an analysis

- lacks one of the fields, has a value that is not finite, or a flux is not a point value;
- has a heat flux of zero in every cell, or both stress components of zero in every cell;
- has a stress whose square exceeds binary32;
- has a zero stress pair and fewer than two cells in a direction, or more than 3,276 rows;
- has more than 487 model levels.

The host reads the status of every column once per analysis. The stream ends with an error if a column has an invalid input, a result
that is not finite, or no stable layer below its last level, where 11.2 stops. There is no default height. A bracket refuses grids of
other U/V owners and grids whose status nobody has read. So no particle uses a result without this proof.
`FLEXPART_GPU_PBL_CPU=1` cannot replace the derivation: the step ends with an error.

- **Without the request** a run has no further pipeline, upload, buffer or dispatch, requires no further field, and its identity has no new key.
- **Unsupported**: the subgrid orography excess (`LSUBGRID=1`). There is no canonical input for it.
- The native uploads end with the preparation. The grids and the selection of each column stay: 32 bytes per column and analysis, in the
  [plan](cohort-planning.md) and in the [cache](weather-cache.md). Density and PBL grids share one upload of temperature and humidity.
- `CanonicalPblSurface::analyses` lends the grids of both analyses, their times and their horizontal grid to the
  [sampler at the particles](../src/gpu/pbl_sample.rs) (P6). Both drivers call it before the transport of each step
  ([next section](#boundary-layer-values-at-the-particles-113)).
- An analysis without a zero pair needs nothing for the fill. One with a pair needs a dispatch with its parameters for each band of
  columns, about 3,200 cells, and the run one pipeline. `PreparedPblSurface::read_zero_stress_evidence` reads the pairs before and the
  zeros after it.
- Both limits of rows and levels bound the loop iterations of one invocation. Mesa's software drivers
  [end all loops after 65,535 without an error](research/zero-surface-stress-649.md#device-result-113).
- Evidence of the derivation: [device result](research/convective-pbl-63.md#device-result-667) against the original (isolated kernel).
- Evidence of the composition: [tests](../src/gpu/meteorology/pbl_surface_tests.rs). Both drivers and a forward run on the native weather
  stream have the bits of the standalone stages in each step, also with [zero pairs](../src/gpu/meteorology/zero_stress_fill_tests.rs).
  A constructed case shows the order: for heat fluxes of +128 and -128 W/m² the old order gives w\* = 0 at the middle time, the new
  one half of w\* and an unstable 1/L. Synthetic fields; no comparison of a run with 11.2.
- Stale text in a file that the [M1 registration](agent/reference-semantics-inventory.md#source-bindings) binds, for its next successor: the error
  `ZeroSurfaceStress` in `src/gpu/meteorology.rs` says that the fill is not implemented, and nothing returns it any more.

## Boundary-layer values at the particles (#113)

A step with turbulence records, before the transport moves a particle: the query lanes at the start positions, the
[sampler](../src/gpu/pbl_sample.rs) at the start time, with canonical weather the density and the wind sampler at the same lanes and time, and a [gate](../src/shaders/pbl_sample_gate.wgsl). The Hanna and Langevin kernels
read the sampled u\*, w\*, 1/L and mixing height of their lane ([owner](../src/gpu/turbulence_inputs.rs)). No kernel looks up a grid node.

| Item | Rule |
| --- | --- |
| Input of a forward step (P7) | the canonical bracket alone, if it has PBL grids, or a bracket with host surface fields. Without grids or with a domain-wide density-gradient value, canonical weather alone is refused before the release |
| Canonical PBL grids | sampled from both analyses: linear in space, then in time; mixing height is the largest of the eight nodes |
| Host surface fields | the one grid that was derived at the step time stands for both analyses. Known difference from 11.2; ends with #117. `CanonicalMeteorologyIdentity::pbl_surface` is present only in the first case |
| Density pair (#625) | canonical weather needs [air density](#air-density-and-its-gradient-625); without it the step is refused. The kernel forms `gradient/density` of its lane. Host winds have no density: their lanes hold (1, 0), and `rho_grad_over_rho` of the forcing applies. A value of the forcing beside sampled pairs is refused |
| Start wind (#757) | canonical weather: the gate turns `turb_u`, `turb_v` from along and across the wind into (x, y) for the transport and keeps the pair, which the kernels put back before their update. Without wind there is no horizontal turbulent displacement, as in the original. A wind below 2^-63 m/s that is not zero is refused, unless the sampler already flushed a subnormal one to zero. Host winds: no turn, a known difference that ends with #117. [Report](research/turbulence-wind-frame-757.md#implementation) |
| Refused lane | an unusable node, or a position outside the grid. The whole run ends; no particle moves in that step. No transport leaves an active particle outside: the diagnostic one with host winds stops it at the edge node, the canonical one ends it |
| Particles without a part | ended particles and slots before their release refuse nothing, also in a step without any active particle |
| Permit | cleared in each step, like both sample buffers. So a sampler that did not run cannot hide behind the other one; each gate workgroup adds one. A kernel that finds no complete permit moves nothing and ends the run |
| Verdict, canonical | the fatal word of the transport status, which corrector, step guard, ledger audit and backward commit check |
| Verdict, host winds | a copy of the same word, read at the next wait that the path has anyway, at the latest before a result: `RefusedPblSample`. Without synchronization in each step the error appears one step later |
| Horizontal extent | a full circle of longitude is refused (`Unsupported`), also with host winds. So is a grid that crosses the end of its longitude range. A grid across the date line with 0-360 longitudes needs no wrap |
| Memory | 60 bytes for each particle slot, allocated by the first step with turbulence. A deterministic run has none of it. The [cohort plan](cohort-planning.md#one-cohort-with-turbulence) counts them for one cohort |

The mixing height is the border of a regime (#642). The gate makes the mixing height of a lane negative if its particle starts above
it. Then the kernels of the layer leave the particle alone, as they do with one that the transport has carried above the
mixing height. Its state stays for its return. [Report](research/pbl-vertical-boundaries-62.md#exit-from-the-layer-adopted-642)

**Above the layer (#643)** the gate also calculates the turbulent velocities of the step: horizontal ones below the tropopause, a
vertical one above it. It puts them into `turb_u`, `turb_v` and `turb_w` for the two Petterssen stages and keeps the state of the
particle in the lanes of the start wind until the turbulence kernels restore it. The velocities are the same for both stages and
have the directions of the grid. The tropopause is the height of the column `int(x)`, `int(y)` in the analysis at or before the
step in the direction of time. A particle above `h` whose column has no height refuses the step.
[Rule, random numbers and evidence](research/above-layer-transport-643.md)

The Hanna profile still uses the height after the transport (#630).

## Air density and its gradient (#625)

Only physics that reads them asks for them. `WeatherStream::with_air_density` then prepares both fields for each
analysis in the submission of U, V and W, and `CanonicalMeteorologyBracket::with_air_density` adds them to the bracket.
`CanonicalMeteorologyResources::density_fields` lends them, or fails if the bracket has none. A consumer must stop then.
The turbulence is the [consumer](research/density-drift-625.md#implementation).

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

The tropopause height (#651) follows the same pattern with `WeatherStream::with_tropopause` and `CanonicalMeteorologyBracket::with_tropopause`.
`with_pbl_surface` of the stream includes it, because every run with turbulence can need it (#643).
[Contract](research/tropopause-height-651.md#contract-for-the-producer)
