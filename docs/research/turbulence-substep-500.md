# Vertical turbulence substep: attribution against FLEXPART 11.2 (#500)

Basis of the decision in [#500](https://github.com/Grodahn/flexpart-gpu/issues/500).
It measures the four differences P1-P4 one by one and gives no parity verdict.

**Decision (2026-12-26).** The maintainer adopted all four points. The production kernels now follow
the original; see [Adoption](#adoption). In the rest of this report, "candidate" and "today" mean
revision `c972f074`, before the adoption.

**Result.** The four points explain the whole difference in the measured configuration: with all
four adopted, the device equals the original within the registered tolerance. All four are
numerically relevant. P1 and P4 also change a known physical property and bring the candidate
closer to it. P2 and P3 can only be judged by ensembles (#64).

Evidence level: isolated kernel, with prescribed random numbers. It says nothing about
concentrations and does not replace #64.

## Adoption

P1 was adopted first, then P2, P3 and P4 in one change. `turb_w` now holds w/sigw and has no unit.
Particle layout, bindings, dispatches and random-number addresses did not change. No other kernel
reads `turb_w`: `cbl.wgsl` only declares it, and no code stores particles for a restart.

[`turbulence_substep_500.rs`](../../tests/turbulence_substep_500.rs) now compares the unchanged
production and separated kernels directly with the original values. This table is the result of that time. Since #739 the kernels limit their
normal numbers, and their own numbers are compared with [new original rows](normal-distribution-739.md#implementation):

| Adapter | Compared steps | Outside the tolerance | Largest difference |
| --- | --- | --- | --- |
| NVIDIA GeForce MX150, Vulkan | 4752 | 0 | 3.05e-5 m/s |
| Microsoft Basic Render Driver, D3D12 | 4752 | 0 | 3.05e-5 m/s |

The steps are 1776 with prescribed random numbers and 1488 on each of the two unchanged paths. The
effect on concentrations is still open (#64).

## Original exponents (#648)

[#648](https://github.com/Grodahn/flexpart-gpu/issues/648) resolved the two unstable slopes that this report left open. The unstable
branch of the original has decimal constants as exponents, in default real (binary32). The text for sigw and `dsigwdz` is the same in both routines:

| Quantity | `hanna` | `hanna_short` | Exponent of the original | Candidate before |
| --- | --- | --- | --- | --- |
| sigu = sigv | 338 | - | 0.33333 | 1/3 |
| sigw | 342 | 577 | 0.66666 | 2/3 |
| `dsigwdz`, first term | 346 | 580 | -.33333 | -1/3 |
| `dsigwdz`, second term | 346 | 580 | 0.66666 | 2/3 |

The order of the operations was already the same. Neutral and stable profiles have no such exponent (`zeta**0.8` is equal).
[`hanna_profiles.wgsl`](../../src/shaders/hanna_profiles.wgsl) is the only device source, for the fused and the separated kernels.
[`physics/hanna.rs`](../../src/physics/hanna.rs), the CPU diagnostic, changed with it. The Python replays already used the
constants of the original. `hanna1` (458-471) has them too and is not ported.

The [registration](../../fixtures/turbulence/hanna-gradient-648-v1/registration.json) keeps the rules of #500. It adds every profile that
the original substeps used: 6048 instead of 144. The former exponents stay in the test as a negative control.

| Unstable profiles | GeForce MX150, Vulkan | WARP, D3D12 |
| --- | --- | --- |
| Outside the rule, 1/3 and 2/3 | 4 on the grid, 33 of the substeps | 4 on the grid, 34 of the substeps |
| Outside the rule, original exponents | 0 | 0 |
| `dsigwdz` at 800 m (unstable), relative | 1.76e-4 before, 2.8e-6 now | 1.78e-4 before, 1.3e-7 now |
| `dsigwdz` at 240 m (unstable-weak), relative | 1.60e-4 before, 1.3e-10 now | 1.62e-4 before, 1.3e-10 now |
| Largest difference of `dsigwdz` | 2.6e-7 before, 1.9e-9 1/s now | 2.6e-7 before, 2.8e-9 1/s now |
| Same, for original slopes below 1e-5 1/s (8 heights) | 5.6e-9 before, 1.5e-10 1/s now | 5.6e-9 before, 6.8e-11 1/s now |
| Displacement velocity, largest difference | 3.1e-5 before, 3.1e-6 m/s now | 3.1e-5 before, 3.8e-7 m/s now |
| Velocity memory, largest difference | 4.4e-6 before, 4.7e-7 m/s now | 4.4e-6 before, 3.1e-7 m/s now |

The grid rows are the two historical ones, each in `hanna` and in `hanna_short`. The velocities are those with prescribed random
numbers; the unchanged kernels stay below 6.2e-6 m/s. Neutral and stable profiles do not change; they are at most 1.8e-6 relative from the original.

**Near the zero crossing** the relative difference has no meaning. The original slope closest to zero is -2.6e-8 1/s, at 842.28 m. There the
device differs by 1.5e-10 1/s (MX150), 0.6 % of the slope. This row passes by the absolute part of the registered rule, 1e-9 1/s.

Raw residuals: [profile](../../fixtures/turbulence/hanna-gradient-648-v1/profile-geforce-mx150.json) and
[velocity](../../fixtures/turbulence/hanna-gradient-648-v1/velocity-geforce-mx150.json) on the MX150 (driver 582.42), and the same for
[WARP](../../fixtures/turbulence/hanna-gradient-648-v1/profile-software-wgsl.json). Isolated kernels only; the effect on concentrations is open (#64).

## Small friction velocity (#746)

**State: corrected and qualified on one hardware adapter.** The [candidate](../../src/shaders/hanna_profiles.wgsl) now limits u\* as the original does.
See the [hardware result](#hardware-qualification-746).

`hanna` (303-304) and `hanna_short` (559-560) limit u\* to 1e-4 m/s only in the neutral branch. The candidate limited it in every branch.
`calcpar` gives u\* down to 1e-8 m/s (`getfields_mod.f90:981`), and so does the
[device derivation](../../src/shaders/pbl_derivation.wgsl).

The [registration](../../fixtures/turbulence/ustar-floor-746-v1/registration.json) prescribes 8 columns with 7 values of u\* and 12 heights.
Both unmodified routines ran twice with equal bytes: 1344 profiles, 6720 values.

- **Every original value is finite.** The stop rule of #746 does not apply.
- After the call, `ust` is 1e-4 m/s in neutral columns and has its old word in all others.
- A binary32 replay of the documented formulas, with the floor only in the neutral branch, gives every word of the original.

Largest effect of the former floor, from the replay at u\* = 1e-8 m/s:

| Column | Quantity | Original | With the floor |
| --- | --- | --- | --- |
| Stable, h = 100 m, 1 m height | sigu | 0.0100 m/s | 0.0102 m/s |
| Stable, h = 100 m | `dsigwdz` | -1.3e-10 1/s | -1.3e-6 1/s |
| Unstable, h = 1000 m, L of 10 W/m2 upwards | sigu = sigv | **0.39 m/s** | **3830 m/s** |
| Same column | tlu = tlv | 382 s | 10 s |

The last column is the important one. Its L is proportional to u\* cubed, so u\* times (h/L) to the power 1/3 stays finite in the original.
The floor changes u\* but not L, and sigu grows by the factor 1e-4/u\*.

| Profiles outside the rule of #500 | `hanna` | `hanna_short` |
| --- | --- | --- |
| Floor in every branch, u\* < 1e-4 m/s | 60 of 60 in each stable and unstable column | 60 of 60, but 54 with w\* = 0.01 m/s and 0 with w\* = 0.65 m/s |
| No floor, neutral columns | 5 of 60 | 10 of 60 |
| Either control, u\* >= 1e-4 m/s | 0 | 0 |

Limits: prescribed states, no model run. 468 slopes are below 1e-9 1/s, where the absolute part of the rule decides. 24 neutral slopes
are subnormal; a device may return them as zero, and the candidate then gives 1e-10 1/s, which is inside the rule.

Check: `python scripts/turbulence/test_ustar_floor.py` (no Docker, no device). The oracle gate runs the
original again ([`gate_oracle.py`](../../scripts/gate_oracle.py), group `ustar-floor`).

### Correction (#746)

The [device rule](../../fixtures/turbulence/ustar-floor-746-v1/device-registration.json) was committed before the change and before any device value.
It keeps the bounds of #500. The fused and the separated kernels compile the one changed file, so both drivers use the correction.
[`physics/hanna.rs`](../../src/physics/hanna.rs) changed with it.

| Check in [`turbulence_ustar_floor_746.rs`](../../tests/turbulence_ustar_floor_746.rs) | Rows |
| --- | --- |
| Fused kernel with L of the state, `hanna` and `hanna_short` | 672 each |
| Unmodified separated kernel with 1/L, `hanna` | 574; 98 at a branch bound are left out |
| u\* that the full profile hands to the later substeps | equal word in all rows |
| Former floor put back, and no floor at all | each must fail in its registered columns only |
| u\* >= 1e-4 m/s, with and without the former floor | 192 rows with equal bits |

**Reach.** Only canonical weather gives u\* below 1e-4 m/s. The legacy diagnosis from host surface fields
([`pbl_diagnostics.wgsl`](../../src/shaders/pbl_diagnostics.wgsl)) has its own lower limit of 1e-4 m/s and ends with these fields (#117).
The profile then never sees a smaller value there. The deterministic mode has no turbulence kernel.

### Hardware qualification (#746)

**Result, 2026-12-30: pass.** NVIDIA GeForce MX150, Vulkan, driver 582.42, clean trees, measurement lock.

| Step below | Revision | Result |
| --- | --- | --- |
| 1 | `10cc1414` (head of the correction), again at `86e00dc9` | 2 of 2 tests |
| 2 | `10cc1414` and its base `716c7ed3` | 9 of 9 tests each |
| 3 | `86e00dc9`, not the head of the correction: the later kernels with the density drift (#625 D) | the complete library (855 tests), forward and backward driver |
| 4 | reports of step 2 | 7 of 7 are equal except `shader_sha256` |

So the correction changes no result of the present fixtures. Prescribed states and isolated kernels; no run was compared with 11.2.

**Registered procedure.** Prerequisites: a clean tree at the head of the pull request, a
second clean worktree `<base>` at its merge base with `feat/m3-integration`, a `target/` without old reports for each worktree, a physical Vulkan
adapter, and the [measurement lock](../benchmarks.md#hardware-campaign-coordination) for the whole run. Build before you take the lock.

```powershell
$env:WGPU_BACKEND = 'vulkan'; $env:FLEXPART_GPU_SOFTWARE = '0'; $env:WGPU_FORCE_FALLBACK_ADAPTER = '0'
```

1. Head only, the claim of #746:

```powershell
cargo test --test turbulence_ustar_floor_746 -- --nocapture --test-threads=1
```

2. Head **and** `<base>`, the present fixtures:

```powershell
cargo test --test turbulence_regime_668 --test turbulence_substep_500 --test turbulence_boundaries_62 --test turbulence_release_state_635 --test turbulence_timestep_630 -- --nocapture --test-threads=1
```

3. Head only, kernels and drivers:

```powershell
cargo test --lib gpu::hanna::tests -- --nocapture --test-threads=1
cargo test --lib gpu::langevin::tests -- --nocapture --test-threads=1
cargo test --lib turbulence -- --nocapture --test-threads=1
cargo test --lib pbl_surface_tests -- --nocapture --test-threads=1
cargo test --test forward_timeloop --test backward_timeloop -- --nocapture --test-threads=1
```

4. Compare the reports of step 2. Only `shader_sha256` and `revision` may differ:

```powershell
git diff --no-index <base>/target/ci-gate target/ci-gate
```

Pass: every test passes, the reports `target/ci-gate/ustar-floor-746/{fused,separated}.json` name the hardware adapter, and step 4 shows no
changed value. The directory of #746 exists only at the head. Keep the reports, the logs, both revisions and the driver version.
A changed value is reported with its cause; the rule stays.

## Source crosswalk

Original: `d511c8cf8877a7fd1e57c48308706d0930687a62`, `turbulence_mod.f90`. Order in one call of
`turbulence_pbl` (24-185) with CTL >= 0.1 and CBL 0:

1. `hanna` (265-384) at the start height; `u`, `v`; then `dtftlw = dtf/tlw` once (85).
2. For each of the `ifine` substeps: update `wp` (w/sigw), displace by `wp*sigw*dtf`, reflect
   (159-174), and, except after the last substep, `hanna_short` (176-180).
3. `zts` takes the new height only after `hanna_short`. The profile is therefore one displacement old.

| Point | Original | Candidate |
| --- | --- | --- |
| P1 | `hanna_short`, neutral (561-563): `dsigwdz = -2e-4*sigw` before `sigw` is multiplied by `ust` | [`hanna_short_w`](../../src/shaders/hanna_profiles.wgsl) includes the factor `ust` |
| P2 | `hanna_short(zts)` before `zts` is updated (176-180) | Substep loops of [`langevin_fused.wgsl`](../../src/shaders/langevin_fused.wgsl) and [`langevin.wgsl`](../../src/shaders/langevin.wgsl) use the new height |
| P3 | `dtftlw` fixed before the loop (85); `tlw` itself is updated | Same loops: each substep uses its own `dtf/tlw` |
| P4 | `turbswitch`: `wp` is w/sigw, drift `dsigwdz + rhoaux*sigw` | [`update_vertical_component`](../../src/shaders/langevin_update.wgsl): w in m/s, drift multiplied by `sigw` |

Units: `z`, `h`, `ol` in m; `ust`, `wst`, `sigw` in m/s; `tlw`, `dt` in s; `dsigwdz` in 1/s;
`rhoaux = rhograd/rhoa` in 1/m.

Callers and inputs:

- Original: `advance_mod.f90`, `adv_in_pbl`, sets `zeta = zts/h`, interpolates density, calls
  `turbulence_pbl` and then derives the next step from `tlw`, `h/w` and `dsigwdz`, times `ctl`.
  `readoptions_mod.f90:645-653` sets `turbswitch` for CTL >= 0.1 and `ctl = 1/CTL`.
- Candidate: the [forward sequence](../../src/simulation/timeloop/forward/operators.rs) encodes the
  fused kernel, the [backward path](../../src/simulation/timeloop/backward.rs) the separated ones.
  The step is fixed. The PBL corpus cases use 300 s with 4 substeps, so `dtf` is 75 s.

## Method

The rules were committed before the first candidate run (`bda4fa67`):
[`registration.json`](../../fixtures/turbulence/substep-500-v1/registration.json).

- **Original.** A [driver](../../scripts/turbulence/substep_oracle.f90) calls the unmodified
  `hanna`, `hanna_short` and `turbulence_pbl`. The random numbers are written into the array that
  the original reads. Two independent builds gave identical bytes.
  [`oracle.json`](../../fixtures/turbulence/substep-500-v1/oracle.json) holds the build identity.
- **Candidate.** The device test of revision `b7bba46e` runs the unchanged production kernel, the separated kernels, and 16 diagnostic variants, one
  for each subset of P1-P4. The variants are made in that test by checked text replacement of the
  production source.
- **Cases.** Six regimes: two neutral, two stable, two unstable. Groups differ in step length:

| Group | Step, substeps | Purpose |
| --- | --- | --- |
| memory | 20 s, 1 | Only the velocity memory between steps can differ |
| short | 20 s, 4 | Close to the adaptive steps of the original |
| medium | 60 s, 4 | Transition between both update forms |
| corpus | 300 s, 4 | Step of the candidate in the PBL corpus cases |
| density | 60 s, 4 | With a density gradient |
| drift | 2 s, 4 | Mean acceleration in well-mixed turbulence |

- **Tolerance.** 1e-4 m/s or 1e-4 relative. Steps from the first reflection on are left out,
  because reflection belongs to #62: 1 particle in `medium`, 16 of 72 in `corpus`.

"Alone" adds one point to the candidate. "Last" adds it when the other three are already adopted.
The interaction is what remains of the total effect after the four "alone" effects are subtracted.

## Results

NVIDIA GeForce MX150 (Vulkan), revision `c972f074`, 1776 compared steps:
[raw values](../../fixtures/turbulence/substep-500-v1/device-geforce-mx150.json),
[report](../../fixtures/turbulence/substep-500-v1/report-geforce-mx150.json).
A run on the software adapter (Microsoft Basic Render Driver, D3D12) gave the same classes; its
files are not stored.

- **All four points against the original:** at most 3.0e-5 m/s, nothing outside the tolerance.
  There is no fifth difference in this configuration.
- **Fused and separated kernels:** equal bits.

RMS difference relative to the original, in percent. First number: mean velocity of the
displacement. Second number: turbulent velocity passed to the next step.

| Group | Candidate today | P1 alone | P2 alone | P3 alone | P4 alone | Interaction, share of the total |
| --- | --- | --- | --- | --- | --- | --- |
| memory | 1.4 / 3.7 | 0 / 0 | 0 / 0 | 0 / 0 | 1.4 / 3.7 | 0 / 0 |
| short | 1.7 / 3.3 | 0.1 / 0.2 | 0.5 / 0.6 | 0.9 / 1.1 | 1.6 / 3.0 | 31 / 18 |
| medium | 3.5 / 6.6 | 0.2 / 0.4 | 1.5 / 2.3 | 2.5 / 4.1 | 2.6 / 4.9 | 48 / 37 |
| corpus | 9.1 / 18.0 | 0.7 / 1.2 | 6.3 / 8.7 | 7.6 / 10.4 | 4.7 / 15.5 | 77 / 58 |
| density | 4.8 / 8.2 | 0.2 / 0.3 | 2.3 / 3.1 | 4.7 / 7.4 | 1.5 / 3.2 | 48 / 38 |

In `corpus`, the displacement differs by 13.7 and 8.3 % (neutral), 15.8 and 16.2 % (stable), 6.7 and
13.4 % (unstable).

### Known physical properties

**S1, slope of sigma_w.** The original `hanna_short` returns the exact derivative of its own
neutral profile. The candidate value is too small by the factor `ust`: 50 % at 0.5 m/s, 87.5 % at
0.125 m/s.

**S2, well-mixed drift.** In well-mixed turbulence of uniform density the mean acceleration must be
`d(sigw^2)/dz` (Thomson 1987). Deviation from it, in percent:

| Regime | Original | Candidate today | Candidate with P4 only |
| --- | --- | --- | --- |
| neutral / weak | 6.8 / 11.2 | 78 / 94 | 28 / 44 |
| stable / strong | 1.4 / 1.4 | 53 / 54 | 4 / 4 |
| unstable / weak | 0.8 / 1.3 | 51 / 48 | 1 / 5 |

The candidate has about half of the required drift. It integrates w in m/s but uses the drift that
belongs to w/sigw, and so lacks the term `w^2/sigw * dsigwdz`. The original has no such mixture:
its w/sigw branch needs no extra term, its CTL < 0.1 branch uses `dsigw2dz`, and its Gaussian CBL
branch contains the term. Particles can therefore collect where `sigw` is small. How much this
changes concentrations is not measured here.

## Decision table

| Point | Proven equivalent | Numerically relevant | Scientifically relevant | Not yet decidable | Recommendation |
| --- | --- | --- | --- | --- | --- |
| P1 | Stable and unstable; one substep | Yes, neutral | **Yes** (S1, S2) | Effect on concentrations | Adopt, in `hanna_short_w` only |
| P2 | One substep | Yes | No decision by S1 or S2 | **Yes**, needs #64 | Adopt together with P3 and P4 |
| P3 | One substep | Yes | No decision by S1 or S2 | **Yes**, needs #64 | Adopt together with P2 and P4 |
| P4 | First step with one substep, displacement only | Yes, all regimes | **Yes** (S2) | Effect on concentrations | Adopt |

P2 and P3 are not improvements in themselves: they use an older height and an older time scale. The
reason to adopt them is that the effects interact strongly at the 300 s step. A partial adoption
gives a scheme that is neither the original nor validated on its own.

## Recommended production packages

Packages 1 and 2 are done, with entries in the [scientific changelog](../scientific-changelog.md).

1. **P1.** One line in `hanna_short_w`. Keep `compute_hanna` as it is, because the original
   `hanna` does contain the factor `ust`. Neutral regime only.
2. **P4 with P2 and P3.** Changes `update_vertical_component` and both substep loops. `turb_w` then
   holds w/sigw instead of m/s. Particle layout, bindings and random-number addresses stay the same.
3. **Ensembles after both** (#64), before any statement about concentrations.

## Limits and open questions

- One hardware adapter. The software run used a second backend, but no second vendor.
- **Registered profile tolerance exceeded.** Two unstable values of `dsigwdz` differ by 1.75e-4 and
  1.60e-4 relative (limit 1e-4), or 5e-9 1/s. Both lie near the zero crossing of the slope. The cause
  is the exponents 1/3 and 2/3 instead of 0.33333 and 0.66666. The tolerance was not changed, and the
  velocities stay within theirs. Resolved by [#648](#original-exponents-648).
- **Time step.** The original adapts its step; the candidate uses 300 s in the PBL cases. The
  differences grow with the step, so this choice may matter as much as P1-P4. It has no owner yet.
- **Initial velocity.** The original starts with a random turbulent velocity
  (`initialise_mod.f90:779-789`), the candidate with zero. Not measured.
- **`hanna` in the original.** Its neutral slope contains the factor `ust` and is not the derivative
  of its own profile, unlike `hanna_short`. Parity means keeping it.
- Not covered: reflection (#62), `hanna1`, CTL < 0.1 and the convective closure (#63).

## Reproduce

```sh
python scripts/turbulence/substep_attribution.py check     # stored evidence, no GPU
python scripts/turbulence/test_substep_attribution.py
python scripts/gate_oracle.py --help                       # group turbulence-substep: fresh original
cargo test --test turbulence_substep_500 -- --nocapture    # production kernels; hold gpu-measurement.lock
```

The 16 variants need the former production source. In a checkout of `b7bba46e`:

```sh
FLEXPART_GPU_TURBULENCE_SUBSTEP_REPORT=device.json cargo test --test turbulence_substep_500
python scripts/turbulence/substep_attribution.py compare --device device.json --output report.json
```

The device test runs locally; the software-adapter workflow in CI does not include it. The offline
suite in CI checks the stored evidence.
