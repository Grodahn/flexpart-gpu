# M1 prepared winds after binary64 rounding of JSON samples (#422)

Canonical JSON field samples now round through binary64 to binary32. With this
correction, the frozen M1 comparison has **0 U and 0 V exceedances** of 1,656
rows each under the unchanged #184 rule.

Evidence level: paired FLEXPART 11.2 comparison of prepared fields and a
diagnostic production trajectory, on a hardware GPU. It is not an M1 acceptance.
The input state stays `INPUT_MISMATCH` because W still has exceedances
([#424](https://github.com/Grodahn/flexpart-gpu/issues/424)).

## Result

| Rows outside `1e-6 m/s + 1e-5*max(abs(GPU), abs(original))` | Rows | Before (#325) | Now |
| --- | ---: | ---: | ---: |
| Shared U | 1,656 | 0 | **0** |
| Shared V | 1,656 | 2 | **0** |
| Full W | 1,656 | 100 | 74 |
| W X-slope | 1,632 | 90 | 47 |
| W Y-slope | 1,632 | 54 | 54 |
| W without slope | 1,656 | 0 | 0 |

The W counts are reported, not judged here. They equal the device prediction of
[#313](../w-slope-attribution-313/README.md) for this correction alone. The
largest remaining V error uses 69 % of its limit. The two former V failures at
member 1994102321, cell (25,20), now have errors of 9.3e-9 m/s (slot 76) and 0
(slot 91).

All other surfaces of the #325 comparison stay inside their existing policies.
The trajectory residuals, including the 1.646 mm maximum, are unchanged. They
remain diagnostic until #292 defines a tolerance.

## Changed inputs

| Check | Result |
| --- | --- |
| Committed snapshot fixtures | 9 files, 2,523 samples, **no change** |
| M1 members, specific humidity | 32,019, 27,513 and 31,582 of 365,105 samples change by one ULP |
| M1 members, all other fields | no change |
| Native heights of the 37 compared columns | one column changes: 1994102321, cell (25,20), 98 centers and 89 interfaces |

A sample whose binary64 value rounds to binary32 infinity is rejected during
deserialization. Values just above `f32::MAX` that round to it are still accepted.

**Round trip.** All 2,139,095,040 positive finite binary32 values were written
with the serializer and read back through binary64. Exactly one changes:
`0x15ae43fd`, whose shortest text `7.038531e-26` is itself a binary64 tie,
returns as `0x15ae43fe`. The same holds for its negative.

## Execution

| Item | Value |
| --- | --- |
| Candidate revision | `96deb14f88285238785e3735b7f5bbc49b0b0d91`, clean checkout |
| Reference | FLEXPART 11.2 `d511c8cf…`, `resolute-eccodes-2.34.1`, frozen #320 streams |
| Routine | `verttransform_ecmwf_windfields` |
| Adapter | NVIDIA GeForce MX150, Vulkan, driver 582.42, no software fallback |
| Harnesses | the nine unchanged #325 harnesses; prepared wind and trajectory ran twice with equal results |

The later commits of this change touch no executable Rust code. Original streams
and shader hashes are identical to #325. The
[fixture](../../fixtures/etex/m1-json-rounding-422-v1/handoff.json) records the
executable, shader, input and output hashes. The #325 fixture is unchanged.

## Reproduce

```text
python scripts/corpus/rebaseline_m1_11_2.py verify --fixture fixtures/etex/m1-json-rounding-422-v1
python scripts/corpus/test_rebaseline_m1_11_2.py
python scripts/corpus/rebaseline_m1_11_2.py stage --issue 422 --output $FLEXPART_DATA_ROOT/Target/issue-422/run-N --handoff … --members … --reader …
python scripts/corpus/rebaseline_m1_11_2.py execute --output …          # hardware, clean checkout
python scripts/corpus/rebaseline_m1_11_2.py compare --output … --fixture <fresh dir>
```

The offline test rescores every U, V and W row from the published values. The
members, handoff and reader inputs are `Target/issue-374/members`,
`Target/issue-374/handoff` and `Target/issue-266/reader-review-4`.

Contains modified Copernicus Climate Change Service information 2026.
Data source ERA5 Complete, DOI `10.24381/cds.143582cf`.
