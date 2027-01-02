# Release above the mixing height (#650)

A particle that is released above the mixing height `h` now gets the start velocity of FLEXPART 11.2 for that place. Before, such a release ended
the run. This is the last part of [#650](https://github.com/Grodahn/flexpart-gpu/issues/650) that #643 had to wait for: the
[step above the layer](above-layer-transport-643.md) came first. The evidence is at the level of kernels and drivers. There is no ensemble and no parity claim.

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
It expected one changed value. In fact 13 other `sigw` also changed, by at most 1.4e-7 relative, because the driver now takes u\*, w\* and L from the fields and not from
their interpolation. No value of a particle changed.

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

@RESULTS@

## Limits and open work

| Limit | Owner |
| --- | --- |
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
(`python scripts/gate_oracle.py --groups release-above`), and a new recording works as in [#643](above-pbl-references-643.md#repeat) with
`release_above_oracle.sh` and `release_above.py`.
