# Normal forcing in pinned FLEXPART 11.2

Decision preparation for [#739](https://github.com/Grodahn/flexpart-gpu/issues/739) and
the production release work of [#650](https://github.com/Grodahn/flexpart-gpu/issues/650).
Reference revision `d511c8cf8877a7fd1e57c48308706d0930687a62`, environment
`resolute-eccodes-2.34.1`. Scope is the M3 Gaussian PBL branch with CTL ≥ 0.1 and
CBL off.

**Decided and implemented.** The maintainer decided to [follow 11.2](https://github.com/Grodahn/flexpart-gpu/issues/739#issuecomment-8238598329).
The kernels now limit each number to -3 and 3; see [Implementation](#implementation). The sections before it are the research on the
candidate without a limit, up to revision `7140d99e`. Their tools and modes are in that revision.

## What the original samples

`random_mod.f90:115–135` implements the Marsaglia polar form of Box–Muller.
It calls `ran3(idum,0)` twice, forms `v_i = 2 U_i - 1` and
`s = v_1² + v_2²`, and retries the **uniform pair** if `s >= 1` or `s == 0`.
On acceptance it multiplies each component by `sqrt(-2 log(s)/s)` and
clips each resulting normal independently to `[-3,+3]`. It neither redraws a
normal outside that interval nor clips the pair's radius. A uniform zero makes
one coordinate −1, so that proposal is rejected. A pair at the centre is
also rejected before the logarithm or division. `ran3` scales a subtractive
integer stream by `1/10⁹` in default real precision. This is a finite generator
with Fortran rounding, including rounding at the proposal boundary. The
separate cached `gasdev` routine has no component clip and is not the table
producer. The audited `random_mod.f90` Git blob is
`f43075ac775d1658e2318fc6bc7cf4626db7849d`.
[Pinned source](https://gitlab.phaidra.org/flexpart/flexpart/-/blob/d511c8cf8877a7fd1e57c48308706d0930687a62/src/random_mod.f90#L115).

`FLEXPART.f90:191,227–234` fills `rannumb` with `gasdev1` from seed
−320. The final call overwrites entry 5,999,999 with its second component
and entry 6,000,000 with its first. `initialise_mod.f90:705–707,778–781`
selects three adjacent entries for release. In the admitted branch they
become along-wind and cross-wind velocities in m/s after sigma scaling,
and normalized vertical state `w/sigma_w` directly. The initial sign is +1.
`advance_mod.f90:160,552–553` chooses a new table index for transport and
calls `turbulence_pbl`, which uses adjacent entries in its horizontal and
vertical updates (`turbulence_mod.f90:67–76,136–150`). These are separate
index draws into a shared finite table. Overlap between particles and between
release and transport remains possible.

For ideal continuous inputs the accepted polar transform gives two independent
standard normals before clipping. With `a = 3`, standard normal density
`φ`, and upper tail `Q`, each clipped marginal has density `φ` on
`(-a,a)` and a point mass `Q(a) ≈ 0.00134990` at each of `−a,+a`.
Its mean is zero and its variance is
`1 - 2aφ(a) + 2(a² - 1)Q(a) ≈ 0.9950073`.
Componentwise redraw outside the interval, whole-pair redraw when either
component exceeds the interval, and a direct conditional inverse CDF all give
truncated marginals under independent ideal inputs. Their endpoint masses
are zero and their variance is `1 - 2aφ(a)/(1 - 2Q(a)) ≈ 0.9733369`.
Clipping the **pair radius** instead constrains the pair to a disk and
changes joint behavior. For example, the original's component rule admits
`(+3,+3)` with ideal probability `Q(3)²`.

## Evidence already retained

The [#650 report](release-initialization-650.md#new-evidence) and
[receipt](../../fixtures/turbulence/release-ensemble-650-v1/oracle.json)
bind two equal runs of the isolated original routines. Section T enumerates
5,999,999 adjacent start positions. Each of its three component columns
covers nearly the entire 6,000,000-entry table, with a different end
omitted. Each reports maximum absolute value 3, mean about 0.000725 and
second moment about 0.99567. The outer bins account for about 0.26778% in
each column. Their boundaries are ±2.9997, so this is a near-endpoint
fraction. The retained bins do not isolate exact endpoint counts. The
source establishes the exact saturation rule.

Section E covers 983,040 original releases in 15 profile/height cells.
Every state agrees bitwise with the prescribed table lookup and scale in
that driver, and the 285 registered tests passed. Only 904,970 distinct
start indices occur. Section P covers 80 releases on nonuniform fields.
These observations support the reference marginal and release arithmetic.
They do not measure candidate draws, stationarity, tail displacement,
threshold-crossing rates or ensemble concentration effects. The ideal
law is the #650 comparison target, with the finite original table as
supporting oracle evidence. Reproducing the original table's particular
sample bias, overlap, sequence, and reuse would require a distinct contract.

## Candidate paths and edge behavior

| Surface | Normal consumer and scope |
| --- | --- |
| [Fused WGSL](../../src/shaders/langevin_fused.wgsl) | Forward fused PBL pass. Horizontal normals use block 0 XY. Vertical normals use block 0 ZW and, for three or four substeps, block 1 XY. |
| [Separated WGSL](../../src/shaders/langevin.wgsl) | Forward separated and backward PBL passes use the same lane map. The zero-substep diagnostic consumes W0 without vertical displacement. |
| [#630 route](../../tests/support/timestep_route.wgsl) | Uses the production transform in its validation-only shader with a distinct diagnostic counter range. Prescribed noise bypasses sampling. |
| [Rust Langevin](../../src/physics/langevin.rs) | Slot-ordered CPU migration diagnostic and public normal helper. Samples U/V and W from two pairs. The update also accepts prescribed noise. |
| [Standalone CBL WGSL](../../src/shaders/cbl.wgsl) and [Rust CBL](../../src/physics/cbl.rs) | Accept caller-supplied branch and Gaussian uniforms for a bi-Gaussian velocity sample. Rust also uses the helper for constrained reinjection. In the original, `cbl_mod::init_cbl_vel` uses the unclipped cached `gasdev` (401–407), while `reinit_particle` uses the clipped `rannumb` table (282,315,323). Qualify each call path via #669. An unconditional edit of the public CPU helper would also affect these callers. |
| [Standalone Philox](../../src/shaders/philox_rng.wgsl) | Emits uniforms only, including the zero bin. Release positioning also uses uniform draws. Neither needs a changed uniform conversion. |

With the M3 Philox conversion, the upper 24 bits give `U = k·2⁻²⁴`,
`0 <= k < 2²⁴`. The two Langevin shaders use direct radial/angle
Box–Muller. Their maximum guard `0.99999994` is the largest grid value.
The minimum guard is binary32's minimum positive normal, `2⁻¹²⁶`.
It prevents `log(0)` but turns the zero radial bin (probability `2⁻²⁴`
per pair under uniform words) into radius `sqrt(252 log 2) ≈ 13.22`.
At the next radial bin the radius is only `sqrt(48 log 2) ≈ 5.77`.
A zero angle is valid. The 13.22 is a radius, attained by an individual
component only at an axis in ideal arithmetic. The unmodified candidate
also produces ordinary `|eta| > 3` away from the zero radial bin.
The ideal continuous unbounded variance is 1. In the ideal uniform-word
model, relative to using the first positive grid value for zero, the
present zero guard alone adds about `4.21e-6` to a component's second
moment. These are analytical predictions.

## Decision proposed

Accepted for the transport as written here. The release belongs to #650.

Apply the component clamp to the output of the fixed-cost polar-angle
transform in the Gaussian PBL release and transport consumers. In the
same Gaussian-specific transform, use `2⁻²⁴` for the zero radial bin
before taking the log. This is the nearest attainable positive grid
value. It duplicates that one radius bin and leaves the other positive
radial values and all angles alone. Under uniform words the changed
zero mapping can affect a fraction at most `2⁻²⁴` of a marginal,
before considering numerical rounding. The guard keeps a rare
candidate-specific radius from affecting the smaller component even
after clipping the larger one. Retain the raw uniform contract.

| Alternative | Decision rationale |
| --- | --- |
| Keep current tails or change only the zero guard | Both retain draws outside ±3 and miss the reference endpoint masses. |
| Keep the existing tiny guard and clip | Reproduces the leading-order marginal but leaves an artificial radius in the zero bin. At angle `2π/64`, the smaller normal component is about 1.295 with the old guard and 0.565 with the grid guard. |
| Truncate or redraw outlying normals, cap the radius, or rescale to unit variance | Changes the support, point masses or second moment. A rescale of clipped values also moves the endpoint locations. |
| Reproduce the original polar rejection and `ran3` table | Reproducing finite-table interactions is outside this decision. Polar rejection would require a variable number of uniforms, incompatible with the existing fixed lane ownership without an additional addressing policy. The direct transform already gives the same ideal pre-clip law. |
| Adopt a new half-open radial mapping for every word | A full-grid change is unnecessary for the zero singularity and would change ordinary positive radii that are already valid. |

**Release (#650).** Use one block per released logical ID from the independently
reserved release-velocity process proposed in PR #738, at
`base + 2·2⁶⁴ + ID` with the run key. Use XY and ZW, taking the first
three normals. Clamp before sigma scaling. This changes the initial
velocity variance to approximately `0.9950073 σ²` in physical units at
fixed profile. Preserve normalized vertical state and the carried sign.
Apply exactly once at release, including staggered releases. The first
proposal and its scheduler still belong to #630. #650 owns production
adoption and the registered release-state gate.

**Langevin transport (#739 decision).** Clip the driving variate `eta`,
before multiplying by the update coefficient. Velocity memory, drift,
and reflection can make the final normalized state exceed 3 without
violating this rule. With frozen coefficients `W' = A W + D + B eta`
and independent noise, conditional variance changes from `B²` to
`0.9950073 B²`. A one-substep pre-reflection vertical displacement has
conditional variance `(dt σ_w B)² Var(eta)`. For the fixed-coefficient
stationary recurrence with `|A| < 1`, variance is
`B² Var(eta)/(1 - A²)`. This implies about a 0.50% reduction in the
noise-driven variance and about 0.25% in its standard deviation for
that ideal comparison. It gives no universal correction to reflected,
inhomogeneous or adaptively stepped trajectories. Large innovations can
change crossings, and drift in a variable profile can couple to the change
in the velocity distribution. Do not change any drift, time scale or
profile to compensate under #739.

Keep the #168 Philox identity, run key, 128-bit carry, lane map,
resident logical ID and counter ownership. For full population `N`,
step `s`, and `B = 1` for one or two substeps or `B = 2` for three
or four, transport uses `base + s N B + ID B + block` modulo `2¹²⁸`.
Coordinators commit one full-population advance per step, including
cohort runs. Release placement keeps its distinct range at `2⁶⁴`.
The proposed release-velocity range starts at `2·2⁶⁴` and claims no
transport or diagnostic words. Keep CPU migration tests explicit about
which Gaussian semantics they compare. Preserve standalone CBL behavior
until its original call path and bounds are qualified by its owner.

## Qualification registration

The protocol below must be frozen before device observations. A failed
test is a finding. Do not select another key or increase the sample size
after seeing a result.

| Claim | Required check and acceptance |
| --- | --- |
| Raw WGSL marginal and joint behavior | One capture per adapter, each with the two Langevin source extracts. Use #650 key `[3737180555,305419896]`, base zero, step zero, 65,536 contiguous logical IDs, four substeps. Evaluate all six lanes for each route. Each lane uses mean, second moment, 34-bin shape and adjacent-ID product as in #650 plus two exact endpoint counts. All 15 within-ID lane pairs use product and squared product. This is 66 hypotheses per route, 264 across both routes and both adapters. All p-values must meet `0.001/264`, with #650 normal and chi-square approximations and a two-sided equal-tail binomial test per atom. Expect about 88.5 values at each endpoint per lane. Report min/max, separate atom counts, bins, variance and p-values. Require finite values and exact inclusive ±3 support. The two extracts must give equal bits on the same adapter. Cross-adapter float bits need not agree. |
| Forced endpoints and zero behavior | Send the nine word pairs in [the probe](../../tests/normal_distribution_739.rs). Zero at axis angles saturates the large component while the orthogonal component stays near zero. Zero at 1/8 gives (+3,+3). Zero and the next radial word at 1/64 exercise the smaller nonzero component. The highest words and an interior pair exercise the other end and an ordinary value. Compare exact endpoint bits and absolute error ≤ 2e−5 elsewhere, with finite readback. |
| Negative controls | Current unbounded source and zero-only repair fail exact support, the endpoint population requirement and forced angles. Clipping with the old minimum fails the 1/64 zero vector. Truncation fails both atom counts even when every sample is in range. Radial capping fails the (+3,+3) injection. Wrong sigma, shifted, uniform, duplicate-component, duplicate-ID and release/first-step alias controls remain required under #650. A changed counter or lane fails the integer/bitwise address check even if it gives the right marginals. |
| Address and scheduling identity | Run the existing logical-ID device test for one- and two-block paths. Compare base vs proposed change for exact integer keys, counters, raw Philox words and uniform bits. At fixed revision and adapter, require exact per-ID output bits in natural and permuted slots, repack and three cohorts. Check first/last ID, maximum N, last step and carry with wrapping base; verify no overlap among release placement, proposed release velocities, step/block ranges and the diagnostic namespace. Recheck one committed counter advance per step. The raw probe exercises only the registered step-zero address slice. |
| #500 prescribed arithmetic and well-mixed control | Keep the 1,776 prescribed-noise comparisons, including the two-level drift group (2 s, four substeps, six registered profiles), with the original `1e-4 m/s OR 1e-4 relative` velocity rule and original reflection exclusions. Its ±1 inputs are prescribed and have second moment 1. This checks drift arithmetic with common forcing. Use the existing full #500 target on the baseline. Its live fused/separated rows use an oracle fixture driven by the **old** candidate Box–Muller draws. For a future clipping change, replay identical clipped prescribed draws on both sides for live-row comparison in a separate, revision-bound fixture. Preserve the historical fixture. Never relax the #500 tolerance to absorb a noise mismatch. |
| Transport effect | Use the #500 memory group (20 s, one substep), first step at 0.5 h in its six profiles, zero vertical state and sign +1, with 65,536 IDs per profile and the raw transport W0 lane above. Compare a baseline, proposed transform and frozen-coefficient prediction from the same words. Log pre-reflection vertical displacement and carried `w/σ_w` with mean, variance, maximum magnitude, 0.99 and 0.999 absolute quantiles (nearest rank) and count of proposals crossing either boundary. For prescribed arithmetic require the #500 velocity rule after dividing displacement by 20 s. For the stochastic check require the raw law and exact prediction of the affine conditional variance using the measured forcing second central moment, within `1e-4` relative. Keep crossing counts and tail-quantile changes as effect estimates. This paired diagnostic needs a step capture at the authorized implementation revision. It cannot certify well-mixed stationarity or field-scale dispersion. |
| Production release | Keep all 15 × 65,536 cases, all 285 tests at `0.001/285`, the registered scaled range and prescription rules of [#650](../../fixtures/turbulence/release-ensemble-650-v1/registration.json). Keep pooled release–first-step independence and the once/continuation, invalid-input and staggered-cohort tests. Also require exact raw-normal support and signed atoms before scaling, using the same two atom tests per lane per adapter with family level `0.001/12` on each lane pooled over the 15 cells. Production path evidence waits for #650. |
| Deterministic mode | On the same adapter and inputs, exact base vs proposed particle/ledger outputs, Philox counters, pipeline and buffer admission, allocation bytes and dispatch counts. The advection-only mode continues to draw zero turbulence words and requires no RNG initialization dispatch. Use the compact forward deterministic regression as a smoke test. It can skip for an absent adapter, so its exit status alone is insufficient. Use the four frozen stage-B declarations used by [M3](m3-integration-status.md#effect-on-the-deterministic-mode-m1-and-m2) for the merge gate, with actual device execution and matching receipts. |

Require MX150 Vulkan hardware and independent Linux Vulkan Lavapipe for
the device claims. Retain adapter name/class/backend/driver and fallback
request, candidate revision and source/shader hashes, complete binary
readback and hashes, the comparison verdict, launch arguments and logs,
plus the pinned original receipt, inputs and outputs. Missing capture,
invalid dimensions, nonfinite values, adapter mismatch and absent required
checks cannot pass. The raw probe compiles the RNG section verbatim from
each production WGSL file into a test-only sampling entry point. Production
composition, counter scheduling and original velocity arithmetic are
separate evidence. The registration does not authorize runtime changes.

## Hosted Lavapipe baseline

The test ran on GitHub Actions Ubuntu 22.04 with the Vulkan Lavapipe ICD,
`llvmpipe` (LLVM 15.0.7, Mesa `23.2.1-1ubuntu3.1~22.04.4`, recorded as
`software_wgsl`), at baseline revision
`11a67eb85b272f47d3e97cbdbb405ea4bc412c7a`. Both source extracts produced
bitwise equal readbacks for 65,536 IDs with six normals each and nine
forced pairs. Their common readback SHA-256 is
`7e4f774479a9fdb495a8c32fb5671e0da8d239c8c14495df90b91b00160967b7`.
[Hosted run and logs](https://github.com/Grodahn/flexpart-gpu/actions/runs/52763867426).
[Raw readbacks, shader sources, runner and verdict](https://github.com/Grodahn/flexpart-gpu/actions/runs/52763867426/artifacts/18247235619).

- Every sampled lane exceeded both bounds. The overall range was
  `[-4.5047655, 4.7034025]`. There were zero exact ±3 values in every
  lane, failing all 12 signed endpoint tests per route. The remaining
  54 statistical tests per route passed at the registered threshold.
  Lane second moments ranged from 0.9991854 to 1.0113381.
- The first seven forced pairs failed as predicted. A zero radial word
  and zero angle gave `(13.2163954, 0)`. At angle `2π/64` the zero
  radial word gave a smaller component of 1.2954333. The next positive
  radial word gave 0.5653734 at the same angle.
- An additional failure occurred for `(0xffffffff, 0xffffffff)`, where
  the radius uses a logarithm with an input very close to one.
  The first component was `0.00045450407` against the binary64 target
  `0.00034526699`, an absolute error of `0.00010923708` against the
  registered `0.00002` limit. The ordinary interior control passed.

The capture executed successfully. The compatibility verdict failed, and
the hosted job remains failing for the additional upper-grid discrepancy.
The comparator reports the expected unbounded signature and the additional
forced failure separately under `--expect-unbounded-baseline`. The
registered numerical rule is still binding. This is isolated software
WGSL evidence. Hardware, production release and displacement evidence
remain pending.

### Upper-grid intermediate trace

The follow-up at `eec87df56ac0c63a215a1a353f6cb325307820c1` ran on the
same GitHub-hosted Ubuntu, Lavapipe, Mesa and LLVM versions. A separate
test-only entry point read back four binary32 values for each forced
pair. Both routes gave the same trace and preserved the original
readback hash above. For radial word `0xffffffff` the trace was:

| Stage | Device readback | Binary64 reference |
| --- | ---: | ---: |
| Uniform before clamp | `0.9999999403953552` (`0x3f7fffff`) | `1 − 2⁻²⁴` |
| Uniform after clamp | `0.9999999403953552` (`0x3f7fffff`) | `1 − 2⁻²⁴` |
| `log(clamped_uniform)` | `−1.0328697896966332e−7` (`0xb3ddce9e`) | `−5.960464655174753e−8` |
| `sqrt(-2 * log)` | `0.0004545040719676763` (`0x39ee4a81`) | `0.0003452669881461230` from the exact clamped uniform |

Using the observed logarithm, the binary64 radius is
`0.0004545040791228684`, about `7.16e−12` from the device radius.
The uninstrumented output magnitude is `0.0004545040719676970`.
The observed discrepancy enters at the WGSL logarithm on this adapter.
The uniform conversion and clamp are exact for this input, and the
radius and final magnitude follow the device logarithm. The trace
does not identify the internal instruction that caused the logarithm
error or establish its behavior on other drivers. The original upper
grid tolerance still fails. [Trace run](https://github.com/Grodahn/flexpart-gpu/actions/runs/52765782294).
[Raw traces and verdict](https://github.com/Grodahn/flexpart-gpu/actions/runs/52765782294/artifacts/18246313703).

### Test-only stable logarithm experiment

For the near-one branch, let `d = 1 - u`. The probe variant uses
`-d * (1 + d * (1/2 + d/3))` when `d <= 2⁻⁸` and the existing WGSL
`log(u)` elsewhere. Subtracting these binary32 values near one is exact.
The omitted series is bounded by `d⁴ / (4(1-d))` in exact arithmetic.
The variant changes only the logarithm in the extracted test shader.
Both routes use the same words, input guards and normal construction as
the unbounded baseline.

The experiment requires the existing upper-grid and interior forced
controls to pass at the original absolute tolerance and applies the
same 66 statistical tests per route. Of those, exactly the 12 signed
endpoint tests should still fail for the unbounded law. The support
and first seven forced controls should still reject that law. The
variant and baseline verdicts are separate. Report the paired change
counts and largest changes, with the existing means, second moments,
bins, correlations and endpoint counts for both captures.

On GitHub-hosted Lavapipe at `f05b5f28d934c605dbe61a82733d6de3ca2819e5`,
both routes passed the stable-log experiment and returned bitwise equal
variant readbacks. The unmodified readback hash also matched the earlier
baseline. For the maximum word the variant gave
`log(u) = -5.960464477539063e-8` and radius `0.0003452669770922512`.
The maximum error of the two forced components was `2.50e-11`, below the
registered `2e-5`. The unmodified control still failed.

In each route, 1,552 of 393,216 sampled components changed. The maximum
paired change was `1.99969e-5`. Across the six lanes, the largest changes
in mean, second moment and variance were `5.49e-10`, `7.13e-11` and
`7.12e-11`. All 34-bin histograms, extrema and signed
endpoint counts agreed with the baseline. Fifty-four statistical tests
passed per route. The 12 signed endpoint tests and the ±3 support check
still rejected the unbounded law. This is a numerical result on the
tested software adapter. It leaves clipping and hardware qualification
open. [Hosted run](https://github.com/Grodahn/flexpart-gpu/actions/runs/52767271292).
[Paired readbacks, traces and verdicts](https://github.com/Grodahn/flexpart-gpu/actions/runs/52767271292/artifacts/18246593836).

### Hardware capture on the MX150

**The registered verdict fails, as it does on Lavapipe.** This is a measurement of the unmodified candidate and qualifies nothing.
Revision `86e00dc95dcad7ad5565dadc4cd9adf2a29ef5f9`, NVIDIA GeForce MX150, Vulkan, driver 582.42, 2026-12-30.
SHA-256 of the raw readback, equal for both routes: `6417704ff923ea1bffe45fbe51050640584e84a6358b656b14ef5696d846c003`.

| Quantity | Result, equal in both routes |
| --- | --- |
| Range of 393,216 components | -4.504765 to 4.703403, outside of the limit of 3 |
| Statistical tests | 12 of 66 fail: the signed endpoint counts, as expected without a limit |
| Forced pairs with a zero or small radial word | 7 of 7 fail as predicted |
| Forced pair `(0xffffffff, 0xffffffff)` | **fails in addition**, as on Lavapipe but in the other direction |
| `log(1 - 2^-24)` on the device | -8.20042e-9; the exact value is -5.96046e-8 |
| Radius | 0.000128066; the exact value is 0.000345267. The registered limit is 2e-5 |

So the inaccurate logarithm near one is not special to Lavapipe: both adapters differ from the exact value, with opposite signs. The
largest observed effect is about 2e-4 standard deviations, at the largest radial word. The registered rule is unchanged.

The test-only stable logarithm passes its control on this adapter too: radius 0.000345267, 1,560 changed components, largest change
2.2e-5. This experiment was defined after the first observation. It is no registered evidence for a production choice.

## Implementation

`limited_normals` in [`langevin_update.wgsl`](../../src/shaders/langevin_update.wgsl) is the only device source. Both kernels compile it; their two
copies of the former transform are gone. The rules were [registered](../../fixtures/turbulence/normal-limit-739-v1/registration.json) in commit
`6e56dc6c`, before the first device run of the new transform.

| Item | Rule |
| --- | --- |
| Limit | Each number on its own, -3 to 3, before it is multiplied with the coefficient of the step |
| Radial word 0 | takes 2^-24, the next grid point. The original draws a new pair, which fixed addresses do not allow |
| Logarithm near one | for d = 1 - u up to 2^-8 the series `-d (1 + d (1/2 + d/3))` |
| Random addresses | not changed: key, counters, blocks and lanes |
| Convective closure (#669) | not changed. In 11.2 only the start velocity (`init_cbl_vel`) uses numbers without a limit; the step and `reinit_particle` use limited ones. #669 decides each call |

### Result on the MX150

Revision `7036d95baf2ee9432c2a8ae90ff479f3d58016f6`, NVIDIA GeForce MX150, Vulkan, driver 582.42, 2026-12-31. **All registered rules pass.**

- **Numbers:** 393,216 for each kernel, equal bits in both, 540 at exactly +3 and 515 at -3, none outside. All 66 tests of each kernel and all 12 forced
  pairs pass. Second moment 0.99962; without the limit it was 1.00448 for the same words. The expected value is 0.99501; the difference is within the
  registered test.
- **Largest radial word:** radius 0.000345267, the exact value. The logarithm of the device alone gives 0.000128066 and still fails.
- **One step:** 65,536 particles in each of six regimes, both kernels. Velocity, height and reflection follow the prediction from the same words, and the
  variance does within 5e-7. No particle reached a boundary in this step, so it does not test a reflection; [#62](pbl-vertical-boundaries-62.md) does.
- **Runs without turbulence:** the four frozen stage B workloads of M2 give the same particles, ledgers, plans and device memory as `main` `7140d99e`.
  The receipts do not count compute passes; no code that dispatches them changed.
- **Run on real weather:** [two equal runs](../standard-runs.md#run-with-the-density-drift) with turbulence; mass and memory as before.
- **Substeps of #500:** 4752 comparisons, largest difference 6.1e-6 m/s. The [original ran again](../../fixtures/turbulence/normal-limit-739-v1/oracle.json)
  with the limited numbers, twice with equal bytes. The former fixture is unchanged.

| Negative control | Rejected by |
| --- | --- |
| No limit | support, the 12 counts at the ends, 7 forced pairs; in #500 only lanes with a limited number leave the rule |
| Former smallest radius | the forced pair of word 0 at an angle of 1/64 |
| Limit of the radius | 18 tests and 3 forced pairs |
| Redraw outside of the limit | the counts at the ends (computed, not on the device) |

### Effect on one step

w'/sigw after one step of 20 s from rest at half the mixing height, for the same random words:

| Regime of #500 | Variance, before and now | 0.999 quantile, before and now | Largest, before and now |
| --- | --- | --- | --- |
| 0 | 0.2476, 0.2464 | 1.6360, 1.4965 | 2.1342, 1.4965 |
| 1 | 0.1346, 0.1340 | 1.2009, 1.1052 | 1.7387, 1.1052 |
| 2 | 0.3561, 0.3545 | 1.9786, 1.8118 | 2.3553, 1.8118 |
| 3 | 0.3748, 0.3734 | 1.9682, 1.8550 | 2.6027, 1.8550 |
| 4 | 0.1489, 0.1480 | 1.2951, 1.1608 | 1.7351, 1.1608 |
| 5 | 0.2276, 0.2264 | 1.5813, 1.4363 | 2.3350, 1.4363 |

The 0.99 quantile does not change. This is one step. It says nothing about concentrations or the well-mixed state of a run (#64), and it is no
comparison of a run with 11.2.

## Commands

On Windows with a hardware adapter:

```powershell
$env:WGPU_BACKEND = 'vulkan'
$env:FLEXPART_GPU_SOFTWARE = '0'
$env:FLEXPART_GPU_CANDIDATE_REVISION = git rev-parse HEAD
$env:FLEXPART_GPU_739_OUTPUT = "target/739-hardware-$env:FLEXPART_GPU_CANDIDATE_REVISION"
cargo test --locked --test normal_distribution_739 test_normal_distribution_739_capture_device_pairs -- --ignored --exact --nocapture
python scripts/turbulence/normal_distribution_739.py $env:FLEXPART_GPU_739_OUTPUT --adapter-class hardware_gpu --revision $env:FLEXPART_GPU_CANDIDATE_REVISION
cargo test --locked --test normal_distribution_739 --test turbulence_substep_500 -- --nocapture --test-threads=1
```

The output folder must not exist. For Lavapipe the [workflow](../../.github/workflows/normal-distribution-739.yml) has the commands.

Stored evidence, no device: `python scripts/turbulence/test_normal_distribution_739.py`, `python scripts/turbulence/test_normal_limit.py` and
`python scripts/turbulence/normal_limit.py check`. The original runs again in the group `normal-limit` of
[`gate_oracle.py`](../../scripts/gate_oracle.py).
