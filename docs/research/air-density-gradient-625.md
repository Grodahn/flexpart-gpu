# Air density and vertical density gradient: contract and originals of FLEXPART 11.2 (#625)

Scientific preparation for [#625](https://github.com/Grodahn/flexpart-gpu/issues/625). It decides
E-4 of the [PBL migration inventory](../pbl-turbulence-meteorology-migration.md): where
`air_density` and `density_gradient` come from. Package A, the producer, is
[implemented](#package-a-producer). Nothing consumes it yet. There is no parity verdict.

**Result**

- FLEXPART 11.2 derives both fields. No provider field is read for them.
- The gradient is a difference quotient on the **common heights of the run**, not on the model
  levels of each column.
- Density and gradient are interpolated **separately** and divided **at the particle**. Dividing on
  the grid first gives other values: up to 2.3 % in a real ERA5 cell and 25 % in synthetic cases.
- Producer: a separate canonical GPU stage behind #30 and #184, once for each analysis.
- The stored ERA5 data has every input. #622-#624 are not needed.

Evidence level: direct calls of unmodified 11.2 routines with prescribed columns, and one read of
two complete prepared analyses. It is not a model run.

## Source crosswalk

Original: `d511c8cf8877a7fd1e57c48308706d0930687a62`, environment `resolute-eccodes-2.34.1`,
built with `eta=no`. For every analysis `getfields_mod.f90` (188-198, 250-261, 272-282) calls
`readwind`, `calcpar` and `verttransform_ecmwf`, once for each memory slot.

### Derivation

| Step | Original | Rule | Unit |
| --- | --- | --- | --- |
| Level coefficients | `windfields_mod.f90:733-779` | `akz(1)=0`, `bkz(1)=1` is an artificial ground level. Others: mean of the two adjacent half-level coefficients | Pa, 1 |
| Inputs | `windfields_mod.f90:2052-2151` | T, q (negative values set to 0), surface pressure, T2m, Td2m, all binary32 | K, kg/kg, Pa |
| Ground level | `windfields_mod.f90:2446-2451` | T is T2m, q is copied from the lowest model level. The density does not use this q | |
| Surface density | `verttransform_mod.f90:2019-2024` | `Tv = T2m (1 + 0.378 e(Td2m)/ps)`, `rho = ps/(r_air Tv)`; `e` is Goff-Gratch over water, `qvsat_mod.f90:144-196` | kg/m3 |
| Model density | `verttransform_mod.f90:2028-2031` | `p = akz + bkz ps`, `Tv = T (1 + 0.608 q)`, `rho = p/(r_air Tv)` | kg/m3 |
| Column heights | `verttransform_mod.f90:2033-2039` | hypsometric, from the same Tv; owned by #30 | m AGL |
| Common heights | `verttransform_mod.f90:95-122, 296-353` | Heights of the first column in scan order (x fastest) with ps > 100000 Pa, from the first analysis. Fixed for the run; owned by #184 | m AGL |
| Density on common heights | `verttransform_mod.f90:485-521, 538-539, 569-599` | Ground and top are copied. Between them linear in height. Above the top of a column: its top value | kg/m3 |
| Gradient | `verttransform_mod.f90:661-670` | Ground: `(rho2-rho1)/(h2-h1)`. Inside: `(rho(k+1)-rho(k-1))/(h(k+1)-h(k-1))`. Top: copy of the level below | kg/m4 |

- `r_air` is 287.05 J/kg/K. The hydrostatic equation enters only through the heights. The gradient is
  **not** computed from `-rho g/p` and dT/dz.
- The gradient is positive when density increases upward. The declaration comments
  (`windfields_mod.f90:67,80`) say kg/m2; the formula gives kg/m4.
- The centred quotient is not weighted for unequal spacing. At uneven levels it is only first order.
  This is reference behaviour, not an error to repair.
- Nests (2119-2411), GFS (1487-1581) and the ETA branch (438-449) have their own variants. They are
  outside this contract.

### Interpolation

`interpol_mod.f90`, order: horizontal, then time, then height. Same weights for both fields.

| Step | Lines | Rule |
| --- | --- | --- |
| Horizontal | 128-185, 486-497 | bilinear, four corners |
| Time | 187-203, 536-542 | linear between the two analyses |
| Height | 220-247, 411-435, 544-552 | linear on common heights, clamped at both ends |
| Fields | `interpol_pbl` 782-783, 798-799; `interpol_pbl_misslev` 879-880; `interpol_pbl_short` 909-924 | `rho` and `drhodz` separately |

The height weights are linear because `log_interpol` is false by default (`com_mod.f90:570`). The
option `logvertinterp` can switch it on (`readoptions_mod.f90:603`); that mode is not covered.

### Use

| Consumer | Lines | Use |
| --- | --- | --- |
| `adv_in_pbl` | `advance_mod.f90:515-552` | The first pass of the PBL loop fixes horizontal position and time for the synchronisation step. Each pass samples the height again, then calls `turbulence_pbl` |
| `turbulence_pbl` | `turbulence_mod.f90:82, 138, 144, 151` | `rhoaux = rhograd/rhoa` once, constant for all `ifine` substeps |
| Gaussian branch of CBL | `turbulence_mod.f90:120-121` | the same quotient |
| `cbl` | `cbl_mod.f90:80-81, 200-217` | needs density **and** gradient |
| `initialise` | `initialise_mod.f90:753-761` | interpolates both and does not use them |

The sign does not change in backward runs. Other users of density have other rules, for example
settling takes the nearest column at the first memory time (`settling_mod.f90:189-200`). They need
their own contracts.

## Order of interpolation and quotient

Three formulations were examined:

| Formulation | Original? | Finding |
| --- | --- | --- |
| Interpolate `rho` and `drhodz`, then divide | **yes** | `turbulence_pbl(rho, drhodz)` equals `turbulence_pbl(1, drhodz/rho)` in every sample, bit for bit |
| Divide on the grid, then interpolate the quotient | no | see below |
| Gradient on the levels of each column, then interpolate | no | fails the registered gradient rule in both real cells (159 and 308 nodes) and in all synthetic cases |

The quotient of two interpolated fields is not the interpolated quotient. The rules for height and
time are the same for both fields, so no difference comes from there.

| Case | Samples outside the rule | Largest difference of the quotient | Of the drift result |
| --- | ---: | ---: | ---: |
| `real-lowland` | 0 of 40 | 0.31 % | 0.14 % |
| `real-relief` | 12 of 40 | 2.3 % | 21 % |
| `order` (synthetic) | 16 of 44 | 24 % | 48 % |
| other synthetic | 4 to 18 of 44 | 23-25 % | 12-14 % |

The last column is relative to the velocity result of one `turbulence_pbl` call. That result can be
near zero, so read it as sensitivity and not as an effect on concentrations.

In the two real cells the sampled quotient is between -4.0e-4 and +5.5e-4 1/m. Size **and sign**
change between particles. One value for all particles cannot represent this.

## Data availability

| Input | ERA5 raw | Prepared `complete.grib` | Prepared decoder and `Snapshot` | #30 / #184 |
| --- | --- | --- | --- | --- |
| Temperature, 130 | levels 1-137 | yes | yes | read by #30 |
| Specific humidity, 133 | levels 1-137 | yes | yes, negative value becomes zero as in the original (#812) | read by #30 |
| Surface pressure | 152 (log, spectral) | 134 | yes | in the #184 lanes |
| T2m, Td2m, 167/168 | yes | yes | yes | read by #30 |
| Hybrid coefficients | GRIB header | yes | yes | read by #30 |
| Orography, 129 | yes | yes | yes | not needed: heights are AGL |
| Column heights | - | - | - | #30 |
| Common heights | - | - | - | #184, resident |
| Pressure and Tv of a level | - | - | - | computed in #30; pressure kept, Tv dropped |
| Artificial ground level | - | - | no | added by #184 for U/V |
| `air_density`, `density_gradient` | **no** | **no** | ids and units only | **missing** |

- Checked on the stored ETEX-1994 request files and two of its prepared analyses. The Europe 2018
  dataset has the same kinds of files; its fields were not checked. Nothing was downloaded.
- The separate raw decoder [`era5_etex/native.rs`](../../src/io/era5_etex/native.rs) has no T2m
  and Td2m. The producer must use the prepared path.
- **#622-#624 are not needed.** They supply surface fluxes for the PBL diagnosis. The original
  reported that these analyses have no flux data and still produced both fields. A complete
  drift needs PBL values too, but that is a dependency of the consumer, not of this producer.
- Negative q: the original sets it to zero, and since #812 the decoder does the same. The rule is
  documented in [`prepared_flex_extract.rs`](../../src/io/prepared_flex_extract.rs) and stays there.

## Producer contract

| Option | Decision | Reason |
| --- | --- | --- |
| Decode from the provider | no | ERA5 and the prepared file have no such field; the original derives it |
| Derived field in `Snapshot` | no | The gradient depends on the common heights of the run, a snapshot does not |
| Part of #30 | no | #30 owns column geometry. The gradient needs the target of #184 |
| **Separate canonical producer** | **yes** | Sibling of the U/V (#184) and W (#188) preparation, adopted like them (#190) |

The stop rule of #625 is not triggered. Heights, artificial ground and common target exist already;
no new geometry semantic is needed.

**Inputs.** T, q, surface pressure, T2m, Td2m and hybrid coefficients of one validated `Snapshot`;
the #30 geometry of the same snapshot; the retained `SharedHeightTarget` of the run.

**Stages, once for each analysis, on the GPU**

1. density on model levels with the artificial ground level;
2. linear remap to the common heights;
3. gradient on the common heights.

**Outputs.** Two resident `f32` fields on the common heights, x fastest, bottom to top:

| Field | Unit | Sign | Valid |
| --- | --- | --- | --- |
| `air_density` | kg/m3 | positive | finite and > 0 |
| `density_gradient` | kg/m4 | positive when density increases upward | finite |

Both carry the source snapshot identity, the #30 provenance, the target identity, an algorithm id
and the device status, like the prepared U/V.

**Fails closed**: missing input; T, Tv or p not positive; q outside [0, 1]; source, geometry and
target from different snapshots, grids or contexts; no column with ps > 100000 Pa (existing rule of
#184; the original then takes the first column); nests, global grids with wrap, ETA, GFS and
`logvertinterp`. ICON-EU uses height levels and needs its own admission.

**Sampling.** Through #76/#171, each field on its own, then divide at the particle. The candidate
samples height before time, the original time before height. On common heights both are the same
bilinear form; only rounding differs. The existing rules cover rounding.

**Handoff.** With CBL off, one `f32` for each particle is enough: the quotient. With CBL on, the
formula also depends only on the quotient, but the binary32 proof is not complete
([#63 evidence](convective-pbl-63.md#density-lane-d3-of-625)). Until #669 decides, the [split](../../src/gpu/cbl.rs) CBL
kernel must not receive only the quotient.

## Originals

[`fixtures/turbulence/density-gradient-625-v1`](../../fixtures/turbulence/density-gradient-625-v1/),
criteria in [`registration.json`](../../fixtures/turbulence/density-gradient-625-v1/registration.json),
committed before the first registered run (`f92c61a9`).

| Case | Purpose |
| --- | --- |
| `dry`, `moist` | same T and ps, without and with humidity |
| `superadiabatic` | hot ground, density increases upward |
| `inversion` | strong negative gradient near the ground |
| `relief` | surface pressure from 718 to 1015 hPa, column tops below the common top |
| `order` | large horizontal and temporal contrast, separates the two orders |
| `real-lowland`, `real-relief` | ERA5/ETEX, 1994-10-23 21 UTC and 10-24 00 UTC, 137 levels: cells with the smallest and largest range of surface pressure |

Synthetic cases have 12 model levels with unequal spacing. All cases sample at the ground, below the
second level, inside and near the top, at four places and times.

**Regenerate**

```sh
python scripts/oracle_ci_images.py fortran --expect REUSED
python scripts/oracle_routine_probe.py view --output <view>
python scripts/oracle_routine_probe.py run --view <view> --output <new directory> -- \
  bash /workspace/flexpart-gpu/scripts/turbulence/density_gradient_oracle.sh
python scripts/turbulence/density_gradient.py check
```

The [driver](../../scripts/turbulence/density_gradient_oracle.f90) links the verified, unmodified
objects. `oracle.json` holds commit, build receipt, compiler and the hashes of all inputs, outputs,
analyses and sources. The reduced real cells need no meteorology file. To repeat the read of the
complete grid, put the two analyses in `analyses/` of the run directory.

**Results**

- Two independent links and runs: all bytes equal. The technical gate repeats this (`density-gradient`).
- The reduced real cells equal the run on the complete 65 x 41 grid, byte for byte.
- A binary32 [replay](../../scripts/turbulence/density_gradient.py) of the formulas above gives the
  same words for model density, density on common heights, gradient and all samples. The surface
  density differs by at most 2.0e-7 relative, because it uses powers of the platform libm.
- The registered device rules reject all three wrong formulations (dry density, gradient on native
  levels, quotient first) in the case made for each.

**Limits.** The real cells store the lowest 41 and two uppermost levels. The first device rule was
weak near the ground: it allowed 1 to 3 % of a typical gradient. Package A replaced it.

## Package A: producer

[`shared_height_density.rs`](../../src/gpu/shared_height_density.rs) and
[its kernel](../../src/shaders/shared_height_density.wgsl), with the column formulas of
[`native_column.wgsl`](../../src/shaders/native_column.wgsl), which the PBL derivation (#667) shares. It follows the contract above in one dispatch.

- **Input.** Temperature, humidity and level coefficients are uploaded. Heights, surface pressure and
  target come from the prepared U/V member of the same analysis. Therefore call it before
  `release_native_uploads`; afterwards it returns `NativeUploadReleased`.
- **Status.** The invocation of a column writes 2 last. 0 means that it did not run.

**Rule.** [`device-registration.json`](../../fixtures/turbulence/density-gradient-625-v1/device-registration.json),
committed before the first device value (`7000103b`). It is a rounding bound from the operation count:
2.86e-6 relative for the density, propagated to the gradient. That is 3.5 times tighter than before
and allows 0.15 % at the first level above the ground of `dry`. The #30 heights equal the
original words in all cases, so the rule has no height error.

**Result.** All 1656 stored densities and the 1584 gradients whose neighbour levels are stored:

| Adapter | Largest share of the density rule | Of the gradient rule |
| --- | ---: | ---: |
| GeForce MX150, Vulkan | 11.3 % | 8.1 % |
| WARP, software WGSL | 3.4 % | 1.7 % |

Three changed kernels (no humidity, one-sided difference, no remap) each fail in more than 1400 rows.
Missing, foreign and changed input, another device and a run without a valid target are rejected.
Evidence level: isolated kernel stage.

## Package B: adoption

[`shared_density.rs`](../../src/gpu/meteorology/shared_density.rs) adopts the pair, next to U/V and W.
[Contract](../canonical-timeloop-meteorology.md#air-density-and-its-gradient-625).

- **On request only.** `WeatherStream::with_air_density` switches the preparation on. The default run is unchanged:
  3 pipelines and 5 buffers per analysis, counted on the device, and the same transport stages and particle bytes.
- **Rejected:** exchanged, repeated, missing and foreign members, members of another run target with equal bytes,
  another device, a changed snapshot. An incomplete preparation releases nothing and stops the stream.
- **Requirements.** The density reads only fields that #30 needs in every run.
- **Memory** of one analysis: 8 bytes per column and height and 4 per column. That is 10.86 MB for stage B
  (121 x 81 x 138), on top of 16.31 MB for the winds. While it loads, 10.8 MB of upload and equal staging come on top.
- **Two complete analyses** of stage B (1994-10-23 15 and 18 UTC) on a GeForce MX150: all columns are complete, and all
  values are finite. The allocator holds 10 859 664 bytes more per analysis, 156 more than the formula. This run has no
  original for its values; the comparison with originals is the one of package A.
  [Probe](../../src/bin/m1-scale-run/density_memory.rs), in test builds only.

## Package C: resident sampling

The existing `ResidentQueryBatch` samples each field in a batch of its own. No library stage was added.
[Tests](../../tests/support/density_sampling.rs): preparation, particles, both samplers and a consumer run in one
submission without a transfer to the host. The consumer is test code. It forms the quotient at the particle.

**Rule.** [`sampling-registration.json`](../../fixtures/turbulence/density-gradient-625-v1/sampling-registration.json),
committed before the first device sample (`1441af9e`). It carries the node rule through the interpolation and adds
3.34e-6 for its rounding. From original values alone it rejects, in the case `order`, the quotient formed on the grid and
a sample without interpolation in time, height or horizontal position.

**Result.** All 344 `SAMPLE` rows of the eight cases:

| Adapter | Largest share, density | Gradient | Quotient at the particle |
| --- | ---: | ---: | ---: |
| GeForce MX150, Vulkan | 5.2 % | 4.3 % | 4.3 % |
| WARP, software WGSL | 3.7 % | 2.0 % | 1.2 % |

- Each field can have its own time. Heights below the ground or above the top give exactly the value of that end.
- Inactive lanes stay untouched. A lane outside the domain or with a non-finite height stops the consumer for the batch.
- Another grid, another device and a time outside the bracket are rejected.
- Evidence level: isolated device stages with a test consumer. No Langevin step reads the fields.

## Sampler of the bracketing heights (#647)

[`shared_density_sample.rs`](../../src/gpu/meteorology/shared_density_sample.rs) and
[its kernel](../../src/shaders/shared_height_density_sample.wgsl). It is the sibling of the wind sampler
[`shared_height_wind_sample.wgsl`](../../src/shaders/shared_height_wind_sample.wgsl) (#471): one dispatch finds the two
heights of a lane once and reads eight nodes for each field and analysis.

- **Input.** The pair of `density_fields()`, an instantaneous time, and the lanes and status words of a
  `ResidentQueryBatch`. Its reset and the producer of its lanes come first in the same encoder.
- **Output.** `vec2(density, gradient)` for each lane, and the status of the batch: the shared fatal word and one #171
  reason for both fields. A consumer stops if the fatal word is set. The kernel forms no quotient.
- **Memory.** 8 bytes per lane for the samples and 32 bytes of parameters, next to the 36 bytes per lane of the query
  batch. Nothing depends on the number of heights: the device counts two new buffers and one bind group, so one
  dispatch, at 4 and at 138 heights. The scalar route of one field needs 18 and 286.
- **Failed columns.** The same dispatch reads the status of the run target and of every column of both analyses. A column
  without the complete status sets the fatal word, also far from all lanes. The preparation gives that status only to
  finite columns, so values outside the stencils are not read again. The scalar route reads them all; this is the only
  difference, and it needs a value that changed after its preparation.

**Result.** All 344 `SAMPLE` rows have the bits of the scalar route, so the shares of the registered rule are those of
package C. At 4, 13 and 138 heights with random fields, values and lane reasons have equal bits for both ends, exact
heights and their neighbours in binary32, the interior, both analyses and times between them.

| Adapter | Evidence |
| --- | --- |
| WARP, software WGSL | all of the above; `density-sampler.json` of the test names the adapter |
| GeForce MX150, Vulkan, driver 582.42 (2026-12-29, revision `3c4e8e45`) | all of the above. 344 of 344 rows inside the registered rule; largest share: density 5.2 %, gradient 4.3 %, quotient at the particle 4.3 %. 35,544 values with equal bits. SHA-256 of `density-sampler.json`: `4e0fffa74ed768055d67a08e903707742d289124dc7cbfde1dfea8ea74eae365` |

Evidence level: isolated device stage with a test consumer. Runs with turbulence use the sampler since [D](density-drift-625.md#implementation). The deterministic
path has no new pipeline, buffer or dispatch.

## Handoff to D and E

**D gets** `CanonicalMeteorologyResources::density_fields()`: density and gradient, in this order, or an error. A run asks
for them with `WeatherStream::with_air_density`, only if its physics needs them. The values are kg/m3 and kg/m4.

**D samples with [the sampler of #647](#sampler-of-the-bracketing-heights-647).** `ResidentQueryBatch` is a correct
reference, but not a production route: it samples every height of the column. For L heights it holds 44 L bytes per lane,
field and analysis and needs L + 1 sampling dispatches. With 138 heights, two fields and two analyses that is 24 kB per
particle and 556 dispatches for one time, calculated from its buffers, and D samples again in each pass of the PBL loop.

**D also needs** P6 and P7 of #113, the substep rule of #630, and the decision D3 for CBL. It must not form the quotient on
the grid. An absent field or a failed lane ends the step.

D is implemented for one pass in each step: [evidence, design and result](density-drift-625.md#implementation). The original samples the pair once
for each pass of the PBL loop, not for each substep. Several passes stay with #630.

**E** stays as planned: it removes `rho_grad_over_rho` after D covers the forward and the backward path.

## Implementation order

Each package is one pull request with one claim.

| | Package | Depends on |
| --- | --- | --- |
| A | Producer, **done** | #30, #184 (done) |
| B | Canonical adoption and provenance, **done** | A |
| C | Resident sampling, **done** | B, #76/#171 (done) |
| D | Handoff to the Langevin kernels, [input](#handoff-to-d-and-e) | C, #113 P6 and P7 (vertical substep: #500, done) |
| E | Remove the scalar | D on forward and backward path |

**A. Producer**
- Claim: the device computes both fields as the original does. [Result](#package-a-producer).

**B. Adoption**
- Claim: both fields enter a canonical bracket only with complete, matching provenance.
- Surface: `CanonicalGpuField` / `CanonicalMeteorologyBracket`, next to `from_shared_height_vector`;
  the preparation in [`simulation/weather`](../../src/simulation/weather/cache.rs).
- Tests: provenance assertions; stale, foreign and mixed members are rejected; one real prepared analysis.

**C. Sampling**
- Claim: `ResidentQueryBatch` returns both fields for each particle as the original does.
- Surface: [`meteorology/resident.rs`](../../src/gpu/meteorology/resident.rs). The field ids are
  already accepted; no new sampling stage.
- Tests: `SAMPLE` rows of the fixtures, including both bracket ends and both height ends; inactive lanes.

**D. Handoff**
- Claim: the drift of each particle reads its own quotient.
- Surface: one storage binding in [`langevin_fused.wgsl`](../../src/shaders/langevin_fused.wgsl) and
  [`langevin.wgsl`](../../src/shaders/langevin.wgsl) with their hosts, and `forward/operators.rs`,
  `backward.rs`. The particle layout does not change.
- Rule: horizontal position and time stay fixed for the synchronisation step; the height is sampled
  again in each pass of the PBL loop; the quotient stays constant for the substeps of one pass.
- Tests: two particles with different quotients in one dispatch; `drift` of the fixtures; missing
  or short lane fails; production path with device proof.

**E. Removal**
- Claim: no production path can use a value for the whole population.
- Surface: `ForwardStepForcing::rho_grad_over_rho`
  ([`forcing.rs`](../../src/simulation/timeloop/forcing.rs)), the kernel uniforms, the CLI runners
  and `validation/`. Validation cases with a prescribed value write it into the lane.
- Tests: contract test that the field is gone; an absent lane ends the step.


## Cost and cache

The run time of these fields was not measured.

- Work: one preparation for each analysis, like U/V and W. Sampling is the only cost for each step,
  and [its sampler](#sampler-of-the-bracketing-heights-647) needs 8 bytes per lane and one dispatch for each time.
- Memory: two more fields. In the stage B setup the retained U, V and W take 16.3 MB
  ([weather cache](../weather-cache.md)); both fields add [10.86 MB](#package-b-adoption) for each analysis.
- An analysis stays valid for two brackets. The existing in-process retention already covers this.
- **A persistent cache is not justified now.** The fields depend on the common heights, so the key
  needs the target identity, and a run with another first analysis cannot reuse them. The input
  hashes and geometry on the host dominate the
  [measured preparation](meteorology-preparation-cost-570.md); a cache would still need them.
  #167 owns the question.
- Possible saving: the PBL loop uses only levels up to about `hmixmax` (4500 m). Storing fewer gradient
  levels is an optimisation after C.

## Open decisions and blockers

| | Point | Owner | Blocks |
| --- | --- | --- | --- |
| D1 | Decided: Tv is computed on the device from T and q | #625 A | - |
| D2 | Decided: rounding bound instead of the generic rule | #625 A | - |
| D3 | Second lane or fail closed when CBL is active. [Evidence of #63](convective-pbl-63.md#density-lane-d3-of-625): the formula needs only the quotient, the binary32 proof is not complete. Fail closed until #669 | #625 D with #63 | D for CBL |
| D4 | First column when no ps > 100000 Pa | #184 | high-altitude domains only |
| B1 | PBL values on particle lanes (P6) and standard mode on native weather (P7) | #113 | D, E |
| B3 | Done: a sampler that reads only the eight nodes of a particle | [#647](#sampler-of-the-bracketing-heights-647) | - |
| B2 | Fixed or adaptive number of substeps. It decides how often D samples the height again | #630 | sampling rule of D |
