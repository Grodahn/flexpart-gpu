# Transport status for the whole run (#510)

The transport status now belongs to the run and is never cleared. A fatal error in one step refuses
every later step without a host readback. The rule is in the
[GPU contract](../GPU_CONTRACT.md#failure-status-and-proof-of-execution).

## What changed

| | Before | Now |
| --- | --- | --- |
| Status buffer | New in every step | One per driver |
| Clearing | In every step | Never; the buffer does not allow it |
| Error in step n, forward | The mass ledger refused later steps | The transport status refuses them too |
| Error in step n, backward | A retry started with a clean status | A retry is refused |

The words for scientific stops keep their lifetime of one step and are still cleared. Tolerances,
rollback, snapshots and the particle layout are the same.

## Errors stay

The tests are in
[`transport_status_tests.rs`](../../src/gpu/meteorology/transport_status_tests.rs). They inject a
fault in step n. Steps n+1 and n+2 have valid inputs and run without a readback in between.

| Test | Result |
| --- | --- |
| Fault in the wind sample, then in the corrector | No step from n on publishes |
| Control: the same steps with a new status for each step | Later steps publish again |
| Other wind bracket after the fault | The status stays fatal |
| Clear, copy into or host write to the status buffer | Rejected by `wgpu` |
| Status of another run | Rejected before encoding |
| Forward and backward driver after a failed step | Nothing is published, a retry is refused |

They pass on an NVIDIA MX150 with Vulkan and DX12, and on WARP. On Vulkan they also pass with host
validation and with compaction enabled.

The mass ledger and bracket tests pass on the same three adapters. One of five WARP runs of these
tests crashed in `d3d10warp.dll` while a second test process was running. The four repetitions, each
with one process, passed. The same crash at the same address occurred with earlier revisions;
[#307](https://github.com/Grodahn/flexpart-gpu/issues/307) owns it.

## Status traffic at 1,000,000 particles

First bracket of M1-SCALE stage B, NVIDIA MX150 (Vulkan), four processes per value.

| Per step | Before | Now |
| --- | ---: | ---: |
| Clear commands | 2 | 1 |
| Cleared bytes | 28,000,028 | 4,000,000 |
| New status buffer | 24,000,028 bytes | none |
| Submissions | 2 | 2 |
| Host waits | 2 | 2 |

The remaining clear is for the scientific stops. The probe records no size for a clear, so the bytes
are the sizes of the cleared buffers.

## Time at 1,000,000 particles

| Median (range) | Before | Now |
| --- | ---: | ---: |
| Copies and clears before the first pass | 9.78 ms (9.78 to 9.79) | 9.23 ms (9.22 to 9.23) |
| Predictor query | 6.18 ms (6.13 to 6.24) | 6.19 ms (6.16 to 6.23) |
| Corrector | 9.24 ms (9.23 to 9.24) | 9.25 ms (9.24 to 9.26) |
| Eligibility | 0.39 ms | 0.39 ms |
| Publication | 22.9 ms (22.1 to 24.2) | 21.7 ms (20.7 to 23.2) |
| Complete command buffer | 63.6 ms (62.7 to 64.4) | 62.7 ms (60.8 to 63.5) |
| Step call and ledger readback, unmodified program | 81.2 ms (80.9 to 81.5) | 75.1 ms (74.4 to 75.8) |

The clear of the status cost 0.56 ms of device time. The passes are unchanged; the ranges of the
publication and of the command buffer overlap. The complete step is about 6 ms shorter, which is more
than the clear explains. The new 24 MB buffer in every step also cost host time, but the share of each
cause is not measured.

## Particles

The particles are bit-identical to revision `bee511c8`:

- paired workload of #199 with 100,000 and 1,000,000 particles, eight runs each;
- the measured bracket with 1,000,000 particles.

All 24 cases of #466 are bit-identical to their accepted run.

## Limits

- The status proves that no executed pass reported an error. It does not prove that every pass ran.
  [#530](https://github.com/Grodahn/flexpart-gpu/issues/530) owns that proof and comes before #511.
- One laptop and one adapter for the times.
- Production-path integration evidence, not a comparison with an original FLEXPART run. There is no
  parity claim.

## Receipts and reproduction

[`fixtures/benchmarks/transport-status-510-v1/`](../../fixtures/benchmarks/transport-status-510-v1/)
holds the traffic and step times, the pass times and the particle comparisons. The measured program is
revision `0493f697`. `repeat-466.json` names the next commit, which changes only test code.

```text
cargo test --lib transport_status_tests -- --nocapture --test-threads=1
python scripts/scale/m1_step_cost.py run <stage B> <m1-scale-run> <probe build of #472> <campaign> --revision <commit> --particles 1000000 --repetitions 2
python scripts/benchmarks/pass_times.py <campaign> <campaign> <new file>
python scripts/benchmarks/before_after.py <new directory> --before <old bench-canonical> --before-revision <commit> --after <bench-canonical> --after-revision <commit> --particles 1000000
python scripts/scale/m1_scale.py repeat <run> <accepted run of #466>
```
