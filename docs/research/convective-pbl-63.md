# Unstable and convective boundary layer of FLEXPART 11.2: crosswalk, originals and packages (#63)

Research for [#63](https://github.com/Grodahn/flexpart-gpu/issues/63). It maps the original, records its results for prescribed
inputs and splits the remaining work. #63 itself changed no shader and no driver. There is no parity verdict.

**Result**

- With `CBLFLAG=0`, which every reference configuration of this repository uses, an unstable column uses the Gaussian Hanna update.
  The production kernel has this branch. The derivation of `calcpar` is on the GPU ([#667](https://github.com/Grodahn/flexpart-gpu/issues/667),
  [result](#device-result-667)), and invalid inputs at the particle end the step ([#668](https://github.com/Grodahn/flexpart-gpu/issues/668), [result](#device-result-668)).
- `CBLFLAG=1` is another scheme, not a detail: skewed closure for `-h/L > 5`, velocity in m/s in every regime, forced adaptive steps,
  more substeps, another release velocity. The candidate has no such option. Its [CBL kernel](../../src/shaders/cbl.wgsl) samples a velocity
  but has no drift and no diffusion. Support is a [maintainer decision](#open-decisions) before [#669](https://github.com/Grodahn/flexpart-gpu/issues/669).
- The documented rules, evaluated in binary32, give the original in all 1392 rows. One registered expectation is **not met**: the
  [density quotient](#density-lane-d3-of-625).

CBL turbulence is not Emanuel convection. `LCONVECTION` and `conv_mod` belong to #9 and #23 to #25; nothing here uses them.

## Source crosswalk

Original: `d511c8cf8877a7fd1e57c48308706d0930687a62`, environment `resolute-eccodes-2.34.1`. The column "Row" names the section of the
[original output](../../fixtures/turbulence/convective-pbl-63-v1/output.txt); "source" means read, not observed.

### Options

| Step | Lines | Rule | Row |
| --- | --- | --- | --- |
| `CBLFLAG=1` | `readoptions_mod.f90:624-640` | adaptive steps on; `LSYNCTIME` at most 1200 s; `CTL` at least 5; if `IFINE*CTL < 50`, `IFINE = int(50/CTL)+1` | O |
| `CBLFLAG=0` | 641-653 | adaptive steps only for `CTL >= 0.1`, otherwise `IFINE=1` | O |
| Conversion | 654-655, 786-794 | `fine = 1/IFINE`, `ctl = 1/CTL`; `ctl > 0` gives `method=1`, `mintime=1` | O |

With the corpus values `CTL=5`, `IFINE=4` the option changes `IFINE` to 11. The upstream default is `CBLFLAG=0`.

### Derivation for one analysis

`getfields_mod::calcpar` (879-1151) runs once for each analysis, before any time interpolation.

| Quantity | Lines | Rule | Row |
| --- | --- | --- | --- |
| u* | `scalev` 1703-1736 | `max(sqrt(stress/rho), 1e-8)`; `rho` from the surface pressure and the virtual temperature at 2 m | P |
| 1/L | `obukhov` 1391-1457 | heat flux positive downward; potential temperature of the first model level; `abs(theta*) <= 1e-10` gives L = 9999 m; L limited to ±9999 m | P |
| Mixing height | `richardson` 1459-1701 | first level with Ri > 0.25 and a virtual potential temperature above that of the level below; Ri uses the 2 m virtual temperature, the wind relative to the first model level, `100 u*²` and at least 0.1 m²/s²; then 20 sublevels | P |
| Excess temperature, w* | same | only for upward flux: three passes; `w* = (-h g/theta H/cp)^0.333`, without density; excess `-8.5 H/cp/w*` | P |
| Limits | `calcpar` | orography excess, limited by the kinetic energy, if `LSUBGRID=1`; then 100 m to 4500 m. **w* keeps the height before both** | P |
| No stable layer | same | the original stops | [failure](../../fixtures/turbulence/convective-pbl-63-v1/failure.txt) |

The candidate derives the same in [`pbl_derivation.wgsl`](../../src/shaders/pbl_derivation.wgsl) (#667); its header lists the differences.

### Fallbacks

| Input state | Original | Canonical path |
| --- | --- | --- |
| Heat flux or stress zero everywhere, or absent | `pbl_profile` (`pbl_profile_mod.f90:96-215`) for all cells, called in `windfields_mod.f90:2412-2437` (row F) | `AbsentFlux` error. Stays an error; not part of a package |
| Both stress components zero in one cell | filled from neighbours | [#649](zero-surface-stress-649.md) |
| Stress still zero | u* = 1e-8 m/s, a value (row P, `calm-unstable`) | the same (#667) |
| Zero heat flux in a cell | L = 9999 m, w* = 0, a value (row P, `neutral`) | the same (#667) |
| 1/L zero after interpolation | L = 99999 m (`interpol_mod.f90:719-750`, source) | the same (#668) |
| Non-finite input | used; NaN fails every comparison and so selects a branch by accident | error (#113 P6, #668) |

`pbl_profile` has five ends: no shear, neutral, critical Richardson number, converged iteration, ten iterations. All are in row F.

### Values at a particle

`interpol_mod.f90:719-750`: u*, w* and 1/L are bilinear in space and linear in time, then L is the inverse of the interpolated 1/L.
The mixing height is **not** interpolated: `interpolhmix` is a constant `.false.` (`com_mod.f90:549`), so the height is the largest of
the four corners at both analyses (`interpol_mod.f90:1124-1163`). The driver of this report uses uniform fields and cannot show it.
[P6](../pbl-turbulence-meteorology-migration.md#p6-sample-pbl-diagnostics-on-resident-particle-lanes) observed it with other values in every node. It answers E-3 of the [#113 inventory](../pbl-turbulence-meteorology-migration.md#part-e--open-scientific-decisions) for the pinned
original.

### Regime selection

`turbulence_mod::hanna` and `hanna_short`, in this order: `h/abs(L) < 1` neutral, else `L < 0` unstable, else stable. A ratio of exactly 1
is not neutral. The first substep uses `hanna`, each later one `hanna_short` at the new height. The rows
`stable-at-1`, `neutral-below-1`, `neutral-above-minus-1` and `unstable-at-1` lie on the bound and on the next binary32 value of L.

### Device result (#668)

[`hanna_profiles.wgsl`](../../src/shaders/hanna_profiles.wgsl) has the rule of the original. The [rule for the comparison](../../fixtures/turbulence/convective-pbl-63-v1/device-registration-668.json)
was registered before the first device value. All checks passed on the MX150 (Vulkan, driver 582.42) at `aa52870b` and before on WARP (DX12).
On the MX150 the largest relative difference from the original is 7.7e-6, against the rule of 1e-4.

| Claim | Check | Result |
| --- | --- | --- |
| The regime of the original at the bound and away from it, in each of three substeps | [test](../../tests/turbulence_regime_668.rs): the production kernel with L of the case, 90 rows; two states also with 1/L, 30 rows. Diagnostic text records branch and profile | branch equal in all rows, no value outside the rule |
| Refresh in each substep at the height of the original | the same rows. Wrong rules: ratio 1 as neutral, `hanna` in each substep, height after the displacement | each wrong rule fails (114, 20 and 143 values) |
| No limit hid a wrong value of a valid state | 324 lanes with u\* down to 1e-8 m/s, 1/L from 0 to 1e22 1/m, z = 0 and z = h | all profiles finite |
| Invalid 1/L, u\*, w\*, mixing height | [canonical weather](../../src/gpu/meteorology/pbl_surface_tests.rs) and [host winds](../../src/simulation/timeloop/turbulence_tests.rs), both drivers | the run ends with an error before a particle moves |
| Invalid velocity, density gradient or overflow | the same tests and [both kernel paths](../../src/gpu/turbulence_inputs_tests.rs) | the same step ends with an error; nothing is replaced by 0 |
| `PBL-STABLE-004-R2`, `PBL-NEUTRAL-005-R2`, `PBL-UNSTABLE-006-R2` | surface fields of the cases through `ForwardTimeLoopDriver`, then the profile kernel on the lanes that the driver sampled | stable, neutral, unstable |

No binary32 value of 1/L gives L = 960 m, so 1/L in a lane cannot hold a state at the bound. This is why the rows at the bound use L.
Level: isolated kernel against originals, and composition in both drivers. No comparison of a run with 11.2 and no parity claim.

### Vertical update inside the boundary layer

`turbulence_mod::turbulence_pbl` (89-184); row T.

| Case | Update | Unit of the velocity |
| --- | --- | --- |
| `CBLFLAG=0` | Gaussian, normalized by sigw ([#500](turbulence-substep-500.md)) | none (w/sigw) |
| `CBLFLAG=1`, substep below `tlw/2`, `-h/L > 5` | `cbl_mod::cbl`: bi-Gaussian drift and diffusion | m/s |
| `CBLFLAG=1`, substep below `tlw/2`, all other regimes, also stable and neutral | Gaussian with the additional term `w²/sigw * dsigw/dz` | m/s |
| `CBLFLAG=1`, substep at least `tlw/2` | the exponential form of `CBLFLAG=0` | the original treats the value in m/s as if it were normalized |

- The bound is strict: at exactly 5 the update is Gaussian. The skewness grows from zero at 5 to its full value at 15.
- The drift uses the time scale of the current substep. The Gaussian noise keeps the ratio of the first substep.
- A velocity more than 6 standard deviations from both plumes, or not finite, is replaced by `reinit_particle` (row R): same plume as
  before, drawn again until the sign fits. Each draw takes the next random number, so the number of draws depends on the state.
- `C0` cancels: drift and diffusion depend only on sigw, tlw and the skewness.
- Release: `init_cbl_vel` (row I) for `-h/L > 5`, else `rann*sigw`, in m/s (`initialise_mod.f90:705, 734-813`, source).

### Interfaces

| Interface | Rule | Owner |
| --- | --- | --- |
| Boundaries | Reflection, `mod(delz, h)` and the carried sign are the same code for all updates. The sign multiplies the skewed update too, but **not** a new velocity of `reinit_particle` | #62, #640, #641 |
| Leaving the boundary layer | no special rule for unstable columns; no confinement at the mixing height | #642, #643 |
| Local step | `advance_mod.f90:558-575`: `h/(2 abs(w*sigw))` also with `CBLFLAG=1`, where w already has the unit m/s. The original limits the step with a value of the wrong unit (row A) | #630 |
| Substeps | `CBLFLAG=1` needs adaptive steps and at least `50/CTL` substeps; the candidate allows 4 | #630 |
| Gradient of sigw | exponents of the unstable profile | #648 |

## Original cases

[Registration](../../fixtures/turbulence/convective-pbl-63-v1/registration.json), written before the first run, with three amendments
after it; [report](../../fixtures/turbulence/convective-pbl-63-v1/report.json); [receipt](../../fixtures/turbulence/convective-pbl-63-v1/oracle.json).
The [driver](../../scripts/turbulence/convective_oracle.f90) calls unmodified routines and has no PBL formula. `calcpar` is private: the launcher
makes its symbol global in a copy of the verified object and compares all sections with the original object.

| Row | Routine | Rows | Values with equal bits |
| --- | --- | --- | --- |
| P | `calcpar` | 12 | 41 of 48; largest relative difference 8.5e-8 |
| F | `pbl_profile` | 6 | all 12 |
| C | `cbl` after `hanna` | 293 | all 2344 |
| R | `reinit_particle` | 144 | all 144 |
| I | `init_cbl_vel` | 80 | all 80 |
| T | `turbulence_pbl`, each substep | 845 | all 4225 |
| A | `advance`, next local step | 6 | all 6 |
| O | `readcommand` | 6 | all 12 |

Two runs are byte-identical. Each of the 17 wrong rules fails in its registered section.

### Findings

1. **Zero skewness gives NaN.** For `-h/L` just above 5 the transition factor can be exactly zero. `cbl` handles that, but
   `reinit_particle` and `init_cbl_vel` divide zero by zero. All 48 new velocities and all 20 release velocities of `skewed-above-5` are NaN, and
   the NaN height stays in the particle.
2. **The drift is badly conditioned in the tails.** The original compared with its own formula in binary64:

   | Distance to the nearer plume | Rows | Difference above 1e-4 | Largest |
   | --- | --- | --- | --- |
   | below 4 standard deviations | 188 | 0 | 3e-5 |
   | 4 to 6 | 45 | 26 | sign different |
   | outside (result is replaced) | 28 | 28 | not used by the caller |

   A device rule for the drift must be decided with this table before the first device value. It cannot be copied from the replay rule.

### Density lane (D3 of #625)

Drift and diffusion depend on density only through the quotient of gradient and density: numerator and denominator have the same
factor. Observed: twice the density and gradient keep the bits of both. With density 1 and the quotient, the diffusion keeps its bits, but
the drift leaves the registered rule in 4 of 30 rows. All four are in the tails of finding 2: 4.6, 5.6 and 5.9
standard deviations from the nearer plume, and one replaced velocity at 7.2. In binary64 the two forms agree.

So a second density lane is **not needed by the formula**, contrary to the note in
[`shared_height_density_sample.wgsl`](../../src/shaders/shared_height_density_sample.wgsl). The registered proof in binary32 is not complete.
#669 settles D3 with its device rule. Until then active CBL stays unsupported, and the present single lane is enough for `CBLFLAG=0`.

## Device result (#667)

Implementation: [`pbl_derivation.wgsl`](../../src/shaders/pbl_derivation.wgsl) with the column formulas in
[`native_column.wgsl`](../../src/shaders/native_column.wgsl). [Rule](../../fixtures/turbulence/convective-pbl-63-v1/device-registration-667.json),
committed before the first device value and derived from the documented accuracy of each operation
([`calcpar_device.py`](../../scripts/turbulence/calcpar_device.py)).

All 10 cases in scope meet the rule on the MX150 (Vulkan, driver 582.42, revision 90976cde) and on WARP (DX12). Level, sublevel and number of
iterations are the same as in the original in each case. Largest part of the bound on the MX150:

| Value | Part of the bound | Case |
| --- | ---: | --- |
| u\* | 0.068 | `shallow-stable` |
| 1/L | 0.036 | `strongly-unstable` |
| w\* | 0.034 | `shallow-unstable` |
| Mixing height | 0.088 | `elevated-unstable-layer` |

The failure column of the original gives no height and ends the preparation with an error. A stress of zero gives the floor of u\* with equal bits.

[Tests](../../src/gpu/meteorology/calcpar_oracle_tests.rs): `cargo test --lib calcpar_oracle_tests -- --nocapture --test-threads=1`.
Level: isolated kernel against the original `calcpar`. The two columns with orography excess are not in scope: unsupported.

### The logarithm of the layer thickness

**Question of #151:** the original takes the logarithm of a rounded quotient near 1 (`richardson`, 1601-1605), the kernel a series in
(a-b)/(a+b). Can the kernel follow the original more closely? The kernel stays as it is; this is a finding only.

**Reason of the series.** The rule of #667 and the header of `native_column.wgsl` give it: the documented error of `log` is too large there.
[WGSL](https://www.w3.org/TR/WGSL/#floating-point-accuracy) guarantees an absolute error of 2^-21 for `log` between 0.5 and 2, and 2.5 ULP
for a quotient. The logarithm itself is 0.0025 to 0.025 for the layers of these columns up to the mixing height.

**Effect on the mixing height** of the three R2 columns, a replay in binary32 (`python scripts/corpus/test_surface_wind_rule.py logarithm`),
as difference to the stored original:

| Form of ln(a/b) | Stable | Neutral | Unstable |
| --- | ---: | ---: | ---: |
| As in the original | 0 | 1 word | 1 word |
| Series in (a-b)/(a+b), as in the kernel | +0.3 mm | -2.9 mm | -1.7 mm |
| Correctly rounded quotient q, then the series in (q-1)/(q+1) | 0 | 1 word | 1 word |
| `log(q)` with the error that WGSL allows, the same sign in every layer | 0.13 m | 0.31 m | 0.37 m |

One word is 0.12 or 0.24 mm. So the rounded quotient of the original explains nearly the whole difference. The kernel is closer to the exact
formula than the original is, by a factor of 4 or more.

**Could the kernel follow?** Yes, with the third form, not with `log`. The host already does it for the stored heights, with the exact words of the
library logarithm ([#424](m1-pinned-logf-424.md)). That code needs binary64, which WGSL does not have. On the device:

- WGSL does not guarantee a correctly rounded quotient. Integer arithmetic could correct it: one long product for each quotient, two quotients for
  most layers, for each level, pass and cell.
- WGSL also leaves the direction of rounding open and may fuse or reorder operations. Equal words remain without guarantee.
- `native_column.wgsl` also serves the air density. All results of #667, #625 and the canonical driver with this file would need new evidence.

**Use:** small. The gain is at most 3 mm in these columns, against bounds of 0.09 to 0.45 m. It could matter where rounding decides a level: 83 of
the 275 real columns below have several admissible results. No other level was seen there, and the height differs by at most 0.006 m.

## Real analyses (#667)

Input: the 11 analyses of `m1-scale-b-pbl-fluxes` (ERA5, 121 x 81 cells, 137 levels, 1994-10-23 15 UTC to 10-24 21 UTC).

- **Sample:** 275 columns on a regular grid (x 0 to 120 by 30, y 0 to 80 by 20, each analysis).
  [Rule](../../fixtures/turbulence/calcpar-real-667-v1/registration.json), committed before the first original and the first device value.
- **Undecided comparisons:** the layers of real columns are thin, so rounding can change a level or sublevel. The rule therefore holds each
  result that rounding admits ([`calcpar_real.py`](../../scripts/turbulence/calcpar_real.py)). 192 columns have one result, 83 have several. In 4
  of them the admissible heights lie more than 50 m apart, in the first cell of 1994-10-23 18 UTC between 343 m and 651 m. This is
  a property of the search in the original, not of the device.
- **Original:** the unmodified `calcpar` meets the rule in all 275 columns. Each wrong rule of #63 fails in 8 or more columns.
- **Device:** on the MX150 (Vulkan, driver 582.42, revision c838e790) all 107,811 columns of the 11 analyses are complete. No column lacks a
  stable layer, no analysis has a zero stress pair, and no height is at 4500 m. The mixing height is at 100 m in 11,059 columns. WARP (DX12)
  gives the same counts.
- **Comparison:** all 275 columns meet the rule on the MX150. Largest part of the bound in the 192 columns with one result: u\* 0.068,
  1/L 0.065, w\* 0.048, height 0.049. In the other 83 columns the height differs from the original by at most 0.006 m.

Limits:

- The columns are not committed, only their hash. The oracle gate does not run this original again.
- CI does not run the device test, because it has no such data. The test is ignored by default.
- The test calls the preparation of an analysis directly and not through `WeatherStream`.
- A comparison of single columns, also in a later run, must expect jumps of the height: the original selects a level.

Test, with ecCodes and the prepared dataset:

```bash
FLEXPART_GPU_624_PREPARED="$FLEXPART_DATA_ROOT/Prepared/ERA5/m1-scale-b-pbl-fluxes" cargo test --locked --features eccodes --lib calcpar_real_tests -- --ignored --nocapture --test-threads=1
```

Level: isolated derivation on real input against the original routine. No run of a model and no parity claim.

## Split of the obligations of #63

| Obligation | State | Owner |
| --- | --- | --- |
| Source crosswalk | done here | - |
| Regime selection at the bounds, stable and neutral controls, refresh at each substep | originals here (T); [device](#device-result-668) | #668 |
| No silent sanitization, unsupported data fail | done, except the floor of u\* (#746) | #667, #668 |
| Mixing height, excess temperature, w*, u*, 1/L | originals here (P); [device](#device-result-667) | #667 |
| Profile method for absent fluxes | originals here (F); remains an explicit error | - |
| Orography excess | originals here (P); no canonical input, unsupported | decision E-5 |
| `CBLFLAG`, skewed closure, new and release velocity | originals here (C, R, I, T, O) | #669, after the decision |
| Boundary coordination | rule above | #62 packages |
| Local time integration | rule above | #630 |
| `PBL-UNSTABLE-006` through the production driver | done: the driver selects the Gaussian unstable profile (`CBLFLAG=0`), although `-h/L` is large | #668 |
| Distributions | open | #64 |

Order: #113 P4 to P6, #667 and #668 are done. #669 waits for the decision; its composition also needs #625, #630 and #62.

## Open decisions

1. Is `CBLFLAG=1` in the supported production scope? If not, it must be an explicit unsupported option.
2. If yes: the device rule for the drift between 4 and 6 standard deviations.
3. If yes: the behaviour at zero skewness. The original gives NaN.
4. If yes: whether the unit mix in the local step and in the long substep is reproduced. Both are results of the original.

## Maintainer policy and reevaluation tracking (2026-12-28)

The pinned 11.2 remains the scientific parity oracle. Under the
[reference discrepancy policy](../GPU_CONTRACT.md#known-reference-discrepancies),
preserve admissible finite reference behavior within the registered rule
before considering corrections. The binary64 replay is diagnostic, not a
replacement oracle. The nonfinite zero-skewness case remains non-passing
and must fail closed; no silent NaN propagation or substitution.

Reevaluation owners (no correction or CBL scope expansion authorized here):

- [#678](https://github.com/Grodahn/flexpart-gpu/issues/678): zero-skewness
  singularity in release/reinitialization.
- [#679](https://github.com/Grodahn/flexpart-gpu/issues/679): drift rounding
  sensitivity and the related #625 D3 density representation proof.
- [#680](https://github.com/Grodahn/flexpart-gpu/issues/680): velocity
  representation in timestep selection and the long-substep update, with
  separate proof boundaries for the two sites.

The open decisions above describe the original research handoff; the
reference-first numerical policy now resolves the intended target for
admissible finite results, not the concrete device tolerance, nonfinite
correction, or decision to support CBLFLAG=1. The affected implementation
issues must reference these owners at their code sites. Add concrete upstream
GitLab issue/MR links when available. The original cases, reports, and
qualification status are unchanged.

## Repeat

Offline, no Docker: `python scripts/turbulence/test_convective_pbl.py`. The oracle gate runs the original again
([`gate_oracle.py`](../../scripts/gate_oracle.py), group `convective-pbl`). New record, with the
[verified build](../reference-environment.md#build-and-execution):

```bash
python scripts/oracle_routine_probe.py view --build-status target/oracle-11.2/build-status.json --output target/cbl/view
python scripts/oracle_routine_probe.py run --view target/cbl/view --output target/cbl/run-1 -- bash /workspace/flexpart-gpu/scripts/turbulence/convective_oracle.sh
python scripts/oracle_routine_probe.py run --view target/cbl/view --output target/cbl/run-2 -- bash /workspace/flexpart-gpu/scripts/turbulence/convective_oracle.sh
python scripts/turbulence/convective_pbl.py record --view target/cbl/view target/cbl/run-1 target/cbl/run-2
python scripts/turbulence/convective_pbl.py report
```
