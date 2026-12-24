# Time resolution of an adopted bracket (#475)

A transport step read 12 complete wind fields on the host only to find its two time weights. It now reads none. A warm step takes about 2.5 ms instead of 11.7 ms at up to 1,000 particles. All results are bit-identical. This is no parity claim and changes nothing in the accepted M1 evidence.

## Result

Workload [`M1-SCALE-B-466-v1`](../../fixtures/scale/m1-scale-b-v1.json): 121 x 81 nodes, 138 interfaces, real ERA5, first 3 h bracket with 12 steps of 900 s, Vulkan on an NVIDIA MX150. "Before" is `main` at `250ab91` with #471 and #473. Medians with minimum and maximum of 3 processes each.

| Quantity | Before | After |
| --- | ---: | ---: |
| Complete field reads per step, forward and backward | 12 | 0 |
| Complete field reads per bracket adoption | 16 | 10 |
| Time resolution per step, 1 particle | 12.8 ms (12.5 to 12.8) | not measurable |
| Warm step, 1 particle | 11.7 ms (11.3 to 11.7) | 2.6 ms (2.6 to 2.7) |
| Warm step, 1,000 particles | 11.7 ms (11.5 to 11.8) | 2.3 ms (2.1 to 2.9) |
| All 12 steps of the bracket, 1 particle | 154 ms (154 to 155) | 46 ms (45 to 47) |
| All 12 steps of the bracket, 1,000 particles | 150 ms (149 to 157) | 41 ms (40 to 50) |
| Adoption of the bracket | 232 ms (212 to 260) | 236 ms (211 to 251) |

- A field read is one wind field in one snapshot, about 1.3 million values. One call of the time resolution reads two.
- The step times come from the unmodified executable. The time resolution comes from the executable with the host probe of [#472](m1-step-cost-472-v1.md), as the gaps between `wgpu` calls above 1 ms. That executable is slower: its complete step took 15.3 ms before. The two rows must therefore not be subtracted. After the change no such gap remains, so the rest is below 1 ms and part of "other host code", 0.1 ms.
- The two revisions alternate. The machine was 10 to 21 % busy, including the runner. The laptop GPU changes its clock, which explains part of the spread at this step length.
- The first step after an adoption keeps an extra cost of about 14 ms, before and after. This work did not examine it.

## Cause and original

`resolve_temporal_bracket` checks a series and resolves one time in it. The check reads every value. A step called it 6 times: U and V at the current and the predicted time, and U once in each of the two sampling stages.

`getfields` of FLEXPART 11.2 (`d511c8cf8877a7fd1e57c48308706d0930687a62`) only compares two times while the right fields are in memory (`getfields_mod.f90:159-165`). Fields are checked when they are read, and stay unchanged until the bracket moves on. The GPU path now has the same lifetime.

## Decision

The function has two parts now, in [`temporal.rs`](../../src/meteorology/temporal.rs). `ValidatedTemporalSeries::validate` runs all existing checks and keeps only times and metadata. `resolve` contains the existing time arithmetic. `resolve_temporal_bracket` calls both, so it still checks everything for callers without a validated owner, and there is no second implementation of the weights.

Two owners keep such a series, each in a private field:

- `CanonicalMeteorologyBracket` borrows its snapshots immutably. The compiler rejects a change while the bracket exists.
- `CanonicalGpuField` owns copies of its snapshots and never changes them after its construction.

The type has no other constructor and cannot be deserialized or edited. New data need a new owner and therefore a new check. The identity checks of #473 between snapshot, geometry and prepared resources are unchanged.

One rejection comes earlier: a V series that does not match across the two snapshots now fails when the bracket is built. Before, it failed when the driver adopted the bracket.

## Checks

| Requirement | Check | Result |
| --- | --- | --- |
| Values are checked at adoption | [`step_time_tests`](../../src/gpu/meteorology/step_time_tests.rs) | NaN and both infinities in U and V are rejected in either snapshot. In W they are rejected by the geometry reconstruction, which every bracket needs. |
| No reads in a step | same tests, both drivers on Vulkan | 0 reads in each of 4 steps, forward and backward. The same test on the old code counts 12. |
| Same decisions | [`temporal::tests`](../../src/meteorology/temporal.rs) and `step_time_tests` | Start, middle, end, interior time stamps, both sides of the coverage and a wrong calendar give the same bracket, weights and errors as the public function. Nine kinds of invalid data give the same error. |
| No change under a finished check | documentation test of `CanonicalMeteorologyBracket` | Does not compile. |
| Results unchanged | 24 science cases of #466 on Vulkan, two passes | Positions, fates, winds and mass ledgers are bit-identical to #466 and to #471. |
| M1 device observation unchanged | [`m1_regression.py`](../../scripts/corpus/m1_regression.py), five cases of #446 | 81,848 values, 0 differ. This is no registered result. |

## M1 registration

Four sources that the M1 registration binds change. Three of them had already changed with #471 or #473, `meteorology/temporal.rs` is new. The registration, its acceptance and the evidence of #446 stay untouched. A new registered run stays blocked until a new binding is accepted, see the [registration report](../research/m1-trajectory-registration-292.md#bound-sources-that-changed-after-the-execution).

## What remains in a step

| Part of a warm step, 1 particle | Time |
| --- | ---: |
| Device work | 1.0 ms (1.0 to 1.4) |
| of this: check of the prepared fields, 6 passes ([#476](https://github.com/Grodahn/flexpart-gpu/issues/476)) | 0.8 ms (0.8 to 1.0) |
| Buffer allocation and release | 0.7 ms (0.6 to 0.8) |
| Command encoding, bind groups, submission and other host code | 0.5 ms |

The field check is now the largest single part of a small step. Per bracket, 0.24 s of adoption remain, and the preparation of the analyses.

Only one machine was measured, and only up to 1,000 particles. Complete 24 h runs belong to the joint benchmark of #199 and #466.

## Receipts and reproduction

Numbers are in [`receipt.json`](../../fixtures/scale/step-time-resolution-475-v1/receipt.json), raw reports in `Target/issue-475` under `FLEXPART_DATA_ROOT`. The probe executables are built as described in [#472](m1-step-cost-472-v1.md#reproduction), once for `250ab91` and once for `37a883a`.

```text
cargo test --lib meteorology::temporal::tests
cargo test --lib step_time_tests -- --nocapture --test-threads=1
python scripts/scale/m1_step_cost.py run <stage> <plain> <probe> <new directory> --revision <revision>
python scripts/scale/m1_step_cost.py report <campaign> <new file>
python scripts/scale/m1_scale.py stage fixtures/scale/m1-scale-b-v1.json <prepared> <executable> <run>
python scripts/scale/m1_scale.py candidate <run>
python scripts/scale/m1_scale.py repeat <run> <run of #466>
python scripts/corpus/m1_regression.py <accepted #446 run> <new directory>
```

`run` measures one revision. For this report, a small script called its functions in turn for both revisions.
