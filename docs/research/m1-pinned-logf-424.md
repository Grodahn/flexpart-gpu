# M1 prepared winds with the pinned `logf` in the height integration (#424)

The hypsometric height integration now returns the logarithm words of the pinned
FLEXPART 11.2 environment on every platform. Together with
[#422](m1-json-rounding-422.md), the frozen M1 comparison has **0 full-W, 0 X-slope
and 0 Y-slope exceedances** under the unchanged #186/#188 rule.

Evidence level: direct comparison with the pinned library, and a paired FLEXPART
11.2 comparison of prepared fields on a hardware GPU. It is not an M1 acceptance.

## Result

| Rows outside `1e-6 m/s + 1e-5*max(abs(GPU), abs(original))` | Rows | #325 | #422 | Now | Largest share of the limit |
| --- | ---: | ---: | ---: | ---: | ---: |
| Shared U | 1,656 | 0 | 0 | **0** | 2.3 % |
| Shared V | 1,656 | 2 | 0 | **0** | 2.3 % |
| Full W | 1,656 | 100 | 74 | **0** | 2.0 % |
| W X-slope | 1,632 | 90 | 47 | **0** | 1.6 % |
| W Y-slope | 1,632 | 54 | 54 | **0** | 1.7 % |
| W without slope | 1,656 | 0 | 0 | **0** | 0.9 % |

All other #325 surfaces stay inside their existing policies. The initializer error
is now 0. The forward, same-point, X-increment and trajectory results are unchanged,
including the 1.646 mm maximum residual.

The input state changes from `INPUT_MISMATCH` to
`INPUT_EQUIVALENCE_NOT_DEMONSTRATED`. Every audited field is equivalent except the
representation differences. These include boundary actions, split-position
arithmetic and the missing trajectory tolerance, and stay with
[#292](https://github.com/Grodahn/flexpart-gpu/issues/292).

## Native heights

| Quantity, 37 columns | Values | Different before (#422) | Different now |
| --- | ---: | ---: | ---: |
| Center height above ground | 5,069 | 464 | **0** |
| Interface height above ground | 5,106 | 379 | **0** |
| Center height above sea level | 5,069 | 626 | 188 |
| Interface height above sea level | 5,106 | 590 | 226 |
| Terrain | 37 | 28 | 28 |

This includes the 36 columns of #313. The heights above sea level differ only in the
28 columns whose terrain word differs, by at most 0.49 mm. The terrain difference is
at most 7.6 µm, already existed in #325 and lies inside the #293 policy. Slopes and
transport use heights above ground.

## The logarithm

`f32::ln` leaves its precision to the platform. On Windows it differed from the
original by one ULP in 300 pressure and 202 temperature logarithms of 4,932 each
([#313](../w-slope-attribution-313/README.md)). The private helper
[`pinned_logf`](../../src/meteorology/vertical/pinned_logf.rs) replaces it in these two
places only. It uses plain binary64 operations, no fused multiply-add and no
platform `ln`. Arguments other than positive normal numbers return NaN, which the
height check rejects.

| Check | Words | Different |
| --- | ---: | ---: |
| Original ratios and logarithms of #313 | 9,864 | **0** |
| Both edges, their neighbors and the middle of all 16 table intervals for 7 exponents; 1.0 and its neighbors; both ends of the normal range | 565 | **0** |
| Every positive normal binary32 number, by output hash | 2,130,706,432 | **0** |

The first two checks are ordinary unit tests and run on Windows and in Linux CI.
The third is too slow for an unoptimized build. It ran on Windows.

The oracle is `logf` of glibc 2.43 in the locked Fortran image
`sha256:2fa7636a75341458c473959e299338b76942f3bc0cd7f0282f5d0de7f96963f2`. The library
selects one of two variants by processor, with or without fused multiply-add. Both
return the same words for all arguments above. The
[report](../../fixtures/vertical/pinned-logf-424-v1/report.json) records the image,
library and output hashes.

**Origin and license.** glibc took its `logf` from ARM optimized-routines
(`math/logf.c`, `math/logf_data.c`). The port was written from release v24.05 of that
source, not from the glibc copy under LGPL. Its license is
`MIT OR Apache-2.0 WITH LLVM-exception`; the project uses the MIT terms.
[NOTICE.md](../../NOTICE.md) contains the copyright and permission notice.

**Not changed.** The surface vapor pressure (`ln`, `powf`), other uses of `f32::ln`,
all shaders, tolerances and schemas.

## Execution

| Item | Value |
| --- | --- |
| Candidate revision | `27d2a649092999817de5de9bf120e5cc97421776`, clean checkout |
| Reference | FLEXPART 11.2 `d511c8cf…`, `resolute-eccodes-2.34.1`, frozen #320 streams |
| Routine | `verttransform_ecmwf_windfields` |
| Adapter | NVIDIA GeForce MX150, Vulkan, driver 582.42, no software fallback |
| Harnesses | the nine unchanged #325 harnesses; prepared wind and trajectory ran twice with equal results |

The later commits of this change touch no production code. Original streams and
shader hashes are identical to #325. The
[fixture](../../fixtures/etex/m1-pinned-logf-424-v1/handoff.json) records the
executable, shader, input and output hashes. The #325 and #422 fixtures are unchanged.

## Evidence of #313

The [attribution evidence](../w-slope-attribution-313/README.md) is now registered in
the [reference inventory](../reference-inventory.json), and `era5-etex-decoder.yml`
runs its offline replay. Its files are unchanged, so its section "File location" still
describes the earlier state.

## Reproduce

```text
python scripts/vertical/pinned_logf.py verify
cargo test --lib pinned_logf                    # both word lists
cargo test --release --lib pinned_logf          # adds every positive normal number
python scripts/vertical/pinned_logf.py run      # needs the locked image, about 5 minutes

python scripts/corpus/rebaseline_m1_11_2.py verify --fixture fixtures/etex/m1-pinned-logf-424-v1
python scripts/corpus/test_rebaseline_m1_11_2.py
```

The offline test rescores every U, V and W row from the published values. For a new
hardware run, follow [#422](m1-json-rounding-422.md#reproduce) with `--issue 424`.

Contains modified Copernicus Climate Change Service information 2026.
Data source ERA5 Complete, DOI `10.24381/cds.143582cf`.
