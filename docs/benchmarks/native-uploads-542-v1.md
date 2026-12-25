# Releasing the native uploads after the wind preparation (#542)

The device no longer keeps the uploaded native winds once U, V and W are prepared. An adopted bracket of
stage B now holds 32.6 MB on the device instead of 97.5 MB (calculated), and the sampled device memory peak
of a run falls from 477 to 348 MiB. All final particles are bit-identical.

"Before" is revision `9ef0a78`, which is `main` after #541 and #546. "Now" is `0fbbc7b`; the receipt names its
successor `6eab2e4`, which has the same Rust sources. The bitwise comparisons with #466 and #446 and the device
tests ran on `ea853f3`, which also contains #547. All numbers are from
one NVIDIA MX150 with Vulkan. The workload is stage B of #466: 24 h of real ERA5 winds on 121 x 81 columns,
1,000,000 particles, 96 steps.

## What changed

The preparation reads two uploads of each analysis: 16 bytes for U/V and 8 bytes for W per column and level.
The prepared U, V and W need 12 bytes. The prepared owners kept both uploads as long as the winds, although no
time step reads them.

[`PreparedSharedHeightW::release_native_uploads`](../../src/gpu/shared_height_w.rs) now ends their life:

1. It reads the status of every U/V column and of every W column from the device.
2. Only if each one is complete, it gives up both buffers. The W pass writes "complete" only if the common
   heights and the U/V columns that it needs are complete too.
3. Any later preparation from this source gives the error `NativeUploadReleased`. Nothing is uploaded again.

- **No new wait.** `m1-scale-run` already read exactly these two statuses when it loaded an analysis. No time
  step waits, reads or checks anything more than before.
- **Other callers decide for themselves.** Without the call, the uploads live as long as the prepared winds.
  The paired benchmark `bench-canonical` does not call it, so its memory is unchanged.
- **No other consumer.** Only the two preparations bind these buffers. The transport sampler, the scalar query
  routes and the check of the prepared winds use the prepared buffers.
- Buffer layout, shaders, dispatches, hashes and identities are unchanged.

## Device memory

| Two analyses at stage B, calculated | Before | Now |
| --- | ---: | ---: |
| Prepared U, V, W and their column status | 32.6 MB | 32.6 MB |
| Native uploads | 64.9 MB | 0 |
| **Kept during transport** | **97.5 MB** | **32.6 MB** |
| Short maximum while an analysis is loaded | 97.5 MB | 65.1 MB |

| Three complete runs per revision | Before | Now |
| --- | ---: | ---: |
| GPU dedicated, sampled peak | 477, 477 and 412 MiB | 348 MiB in all runs |
| GPU shared, sampled peak | 277 to 278 MiB | 278 MiB in all runs |
| Host working set, exact peak | 863 MB in all runs | 863 to 864 MB |
| Host commit, exact peak | 1,442 to 1,443 MB | 1,374 to 1,413 MB |

- The sampled peak falls by 129 MiB, about twice the 62 MiB that are released for two analyses. The peak also
  contains the reserve of the allocator and buffers whose release the device has not processed yet. Their
  shares were not measured.
- **A run still creates the same buffers.** The two lists of requested buffers are equal. Only their life is
  shorter, which the test of the release counts.
- On the Europe grid of 701 x 421 columns the calculation gives 0.98 GB instead of 2.94 GB. No such run was made.

## Run time

Medians of three runs per revision, in seconds, in alternating order on a quiet host (CPU load at most 16 %).

| | Before | Now |
| --- | ---: | ---: |
| Model run time | 11.81 (11.79 to 11.99) | 11.34 (11.28 to 11.48) |
| Meteorology, all parts | 8.21 | 8.20 |
| Of it: device wait and status, 9 analyses | 0.104 | 0.110 |
| Of it: adoption of the brackets | 0.357 | 0.393 |
| Transport | 3.56 (3.55 to 3.56) | 3.07 (3.06 to 3.08) |

- **Loading does not get faster or slower.** The status is read as before.
- **The transport is about 0.48 s faster in all runs, and the reason is not known.** The time step has the same shaders,
  dispatches and buffers. Less used device memory may help this adapter with 2 GB, but that was not tested. Do not
  expect the same gain on other devices.
- The adoption of the 8 brackets takes about 0.035 s longer in all runs. This was not examined either.
- A first timing was discarded, because builds of other work loaded the CPU fully during some runs. Its values are in
  the receipt. The memory runs, the checkpoint runs and the buffer lists come from that first campaign, after the load.

## The results are the same

| Check | Result |
| --- | --- |
| Final particles, 1,000,000 records, one run per revision | bit-identical, SHA-256 `77cd286b…35fb`, also equal to #541 |
| 24 science cases of #466 and one repetition | bit-identical: positions, fates, ledgers, heights and prepared winds |
| M1 device observation, five cases of #446 | 81,796 compared values, 0 differ. This is no registered result |
| Preparation that was not submitted, or that failed on the device | Refused, nothing is released, another preparation is still possible |
| Complete preparation | Exactly two buffers fewer on the device. Winds, metadata and reuse checks are the same |
| Preparation from a released source | `NativeUploadReleased` for the target, U/V and W |

The last three rows are one test in [`shared_height_w_gpu`](../../tests/shared_height_w_gpu.rs), on the MX150 and
on a software adapter. Without the status check it fails.

## Remaining temporary peaks

- **While an analysis is loaded**, its uploads and prepared winds exist together: 48.7 MB at stage B, next to the
  16.3 MB of the analysis that stays.
- **Each upload also passes through a staging buffer** of the same size until the submission.
- The host still builds the lanes in memory before the upload (32.5 MB for one analysis).
- **The size limit of one storage buffer** still applies during the preparation. The U/V upload is the largest
  buffer of the meteorology.

## Limits

- One laptop, one adapter and one workload. The final particles were written once per revision.
- The sampled GPU peak can miss a short maximum, as the value of 412 MiB shows.
- No comparison with an original FLEXPART run and no parity claim.
- **M1 needs a successor binding.** `gpu/shared_height.rs`, `gpu/shared_height_w.rs` and `gpu/meteorology.rs` are
  bound sources of the
  [M1 registration](../research/m1-trajectory-registration-292.md#bound-sources-that-changed-after-the-execution)
  and changed. The registration is not edited. No registered M1 case can run until a new binding is accepted.
  This was already so before #542.

## Receipts and reproduction

[`receipt.json`](../../fixtures/scale/native-uploads-542-v1/receipt.json) holds the times, memory samples, buffer
lists, particle hashes and the host load. Raw reports are in `Target/issue-542`.

```text
cargo test --test shared_height_w_gpu -- --test-threads=1
python scripts/scale/m1_scale.py stage fixtures/scale/m1-scale-b-v1.json <prepared> <m1-scale-run> <stage>
python scripts/scale/m1_scale.py candidate <stage>
python scripts/scale/m1_scale.py repeat <stage> <run of #466>
python scripts/scale/m1_scale_performance.py <stage> <new directory> --before <stage before> --engines candidate before --particles 1000000 --scopes ledger
python scripts/scale/m1_scale_performance.py <stage> <new directory> --before <stage before> --engines candidate before --particles 1000000 --scopes checkpoints --repetitions 1 --no-warmup
python scripts/benchmarks/process_memory.py <new file> -- <m1-scale-run> performance <workload> <prepared> <new directory> ledger 1000000
python scripts/benchmarks/buffer_allocations.py <campaign of m1_step_cost.py> <new file>
python scripts/corpus/m1_regression.py <accepted #446 run> <new directory>
```
