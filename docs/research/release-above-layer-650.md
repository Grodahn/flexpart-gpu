# Release above the mixing height (#650)

A particle that is released above the mixing height `h` now gets the start velocity of FLEXPART 11.2 for that place. Before, such a release ended
the run. This is the last part of [#650](https://github.com/Grodahn/flexpart-gpu/issues/650) that #643 had to wait for: the
[step above the layer](above-layer-transport-643.md) came first. The evidence is at the level of kernels and drivers. There is no ensemble and no parity claim. **One
registered comparison is not met:** [the horizontal displacement in the layer](#horizontal-displacement-in-the-layer-not-met).

- **Reference.** FLEXPART 11.2, commit `d511c8cf8877a7fd1e57c48308706d0930687a62`, environment `resolute-eccodes-2.34.1`, `eta=no`, unmodified routines.
- **Registration.** [`registration.json`](../../fixtures/turbulence/release-above-650-v1/registration.json), committed in `21f6f13e` before the first run of the
  driver and before any candidate value. It has the cases, the questions to the original and the rules for the candidate.
- **Original evidence.** [Rows](../../fixtures/turbulence/release-above-650-v1/output.txt) of two equal runs, [receipt](../../fixtures/turbulence/release-above-650-v1/oracle.json),
  [report](../../fixtures/turbulence/release-above-650-v1/report.json), [driver](../../scripts/turbulence/release_above_oracle.f90).

## Rule of the original

`initialise_mod.f90:721-751, 826-851`. `h` is the largest of eight values: four grid points, two analyses. `n1`, `n2` are the next two normal numbers.

| | `z <= h` | `z > h` |
| --- | --- | --- |
| `turbvel%u`, `turbvel%v` | `n1 sigu`, `n2 sigv` | `n1 * 0.3`, `n2 * 0.3` m/s |
| `turbvel%w` | `n3` (w/sigw) | 0 |
| Sign `icbt` | 1 | 1 |
| First step proposal `idt` | from the time scales | the whole interval |
| Numbers used | 3 | 2 |

The release above `h` reads neither u\*, w\*, L nor the tropopause.

## What the rows show

72 releases in six cases, then 108 steps above the layer and 144 in it, and 32 older single releases of
[`release-ensemble-650-v1`](release-initialization-650.md) (section P). All registered questions hold.

1. **The pair is along and across the wind.** Above `h` nothing reads it: the step there moves the particle with the wind and its own noise, and no bit of the
   state changes. The first step in the layer takes the pair as its memory and turns the new pair with `windalign`. A pair in grid axes is rejected in 72 of 72 first steps.
   So the release writes the numbers without a turn, as it does in the layer.
2. **The vertical velocity starts from zero.** It is stored as w/sigw, and the original leaves `sigw = 0` after this release. The zero makes the scale irrelevant. The third number has no
   effect on any later value.
3. **The boundary belongs to the layer.** The next binary32 number above `h` gets the other rule (16 rows of section P).
4. **The proposal is the whole interval.** It acts only with adaptive steps, which the candidate does not have (#630).

One audit failed after the first run. The driver had calculated the `sigw` of one row with the layer values of an earlier case. This is a value of
the driver, not of the particle. [Addendum 1](../../fixtures/turbulence/release-above-650-v1/registration-addendum-1.json) corrected the driver before any candidate value.
It expected one changed value. **This expectation is not met:** 14 values changed, all of them `sigw`. The 13 others changed by at most 1.4e-7 relative, because the driver now takes u\*, w\* and L from the fields and not from
their interpolation. The [result](../../fixtures/turbulence/release-above-650-v1/addendum-1-result.json) lists
every change. A check takes them back and gets the digest of the first output, so every value of a particle is equal.

## Implementation

[`turbulent_release.wgsl`](../../src/shaders/turbulent_release.wgsl) owns the rule. The release pass already knew height and `h` and refused the particle. Now it writes the
other velocity. There is no further pass, binding, buffer or uniform.

- **Random numbers.** The first two numbers of the existing release block, `2 * 2^64 + logical index`. A particle is released once, either in the layer or above
  it, so the block needs no second meaning. The third number stays unused.
- **One release on both sides.** Each particle takes the rule of its own place.
- **Errors.** As before: an invalid boundary-layer value at one of the eight points, a wrong release time or identity, a height below the ground or not finite, no canonical PBL
  grids, no logical identities, and a backward run in production. A column without a tropopause does not stop the release, because the original reads none there.
  The first step of the particle is then refused (#643), and the error names the step with its release.

## Results

NVIDIA GeForce MX150 (Vulkan, driver 582.42) and WARP (DX12), the same counts on both.

| Question | Result |
| --- | --- |
| Release kernel against the original | 72 of 72 rows, 216 of 216 components with equal bits. Section P: 32 of 32 rows above `h`, 96 of 96 components with equal bits; the 48 rows in the layer keep their result |
| Steps above the layer after the release, with the height at the end | 108 of 108, in the forward driver (fused kernels) and the backward driver (separated kernels), as whole cases and as single intervals |
| First and second steps in the layer: displacement and end height, u, v, w, sign | 144 of 144, in the same four ways |
| The same steps: horizontal displacement | **0 of 144, NOT MET** |
| Draws | 65,536 particles have the first two numbers of their release block |
| Distribution | 11 statistics, largest 2.83 standard errors, limit 5 |
| Slot and partition | equal bits in another slot and as two cohorts |
| Native driver with a declared tropopause | 48 releases from 10 to 200 m, `h` 137 to 183 m: 34 in the layer, 14 above it |

Wrong rules that the tests reject: sigma of the layer above `h`, the third number as vertical velocity, exchanged numbers, `>=` instead of `>`, an interpolated mixing height, the
pair in grid axes (115 steps, by u and v of the state), a released pair that moves the particle above the layer (20 of 24 steps; the other lanes have a first number of zero), the random block of the first step
for the release (185 standard errors), and a particle that is 1 m too high at the start and at the end of a step (252 of 252 steps, by the height at the end alone).

### Horizontal displacement in the layer: not met

The registration asks for the horizontal displacement of the original in each step in the layer. The candidate has it in 0 of 144 steps. The original moves the particle
with the pair that the step has just made. The candidate moves it with the pair from before the step. Example `rise-troposphere 1 3`, wind (4, -2) m/s: 5.3345 m/s to the east in the original,
4.1954 m/s here. This is a [known difference](../standard-runs.md) of every step in the layer and not of the release. The registration did not exclude it.

The registration is unchanged. After this result the test got another check for these steps: the displacement must be that of the pair before the step. This
describes the candidate. It is no agreement with 11.2. The test also expects 0 of 144 for the original comparison, so it fails as soon as the order changes.

**The obligation is open and belongs to [#630](https://github.com/Grodahn/flexpart-gpu/issues/630)**, by decision of the maintainer of 2027-01-02
([addendum 2](../../fixtures/turbulence/release-above-650-v1/registration-addendum-2.json)). Rule and tolerance are unchanged, and the verdict stays NOT MET until all 144 steps are accepted. The [device records](../../fixtures/turbulence/release-above-650-v1/device.json) of both adapters have
the two values of every step, and the [report](../../fixtures/turbulence/release-above-650-v1/report.json) gives the status `NOT_MET` with the registered tolerance and the owner.

### Runs on native weather

The [workload of #625](../../fixtures/scale/standard-stage-b-625-v1/workload.json) (ERA5, 10,000 particles from 10 to 500 m above ground, 24 steps of 900 s) ended at step 0 since #650.
It now completes. Two processes at `106caf1b` on the MX150 have equal bytes: [digests and figures](../standard-runs.md#release-above-the-mixing-height). The
workload with a release at 10 m keeps the bytes that it had with #643. These runs show the composition and no agreement with 11.2.

### Runs without turbulence

The four workloads of Stage B without turbulence and the dispatch check of #273 against #643:
particles and ledgers have equal bytes, and the dispatch reports differ only in the revision and in 36 identities that also differ between two runs of one process. MX150, normal, validation and
compaction mode (the reports of the last two against `0dd6726b`).

## Limits and open work

| Limit | Owner |
| --- | --- |
| **The registered horizontal displacement in the layer is not met.** It uses the pair before the step | open, [#630](https://github.com/Grodahn/flexpart-gpu/issues/630) |
| The proposal of the first step is not stored | [#630](https://github.com/Grodahn/flexpart-gpu/issues/630) |
| Backward receptors with turbulence are refused in production. The backward rows use the driver with prescribed starts | [#113](https://github.com/Grodahn/flexpart-gpu/issues/113) |
| A refused release and another refusal of the same step have one error. An own word in the run status does not exist | not planned |
| The distribution check of the input evidence covers releases in the layer only | [#744](https://github.com/Grodahn/flexpart-gpu/issues/744) |
| Synthetic columns. The run on native weather proves the composition and no agreement with 11.2 | #64 |

## Repeat

```powershell
python scripts/turbulence/test_release_above.py
```

```powershell
cargo test --lib release_ -- --nocapture --test-threads=1
```

The first command needs no device and no Docker. The second one needs a device. The oracle gate runs the original again
([`gate_oracle.py originals`](../reference-environment.md), group `release-above`), and a new recording works as in [#643](above-pbl-references-643.md#repeat) with
`release_above_oracle.sh` and `release_above.py`.
