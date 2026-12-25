# Adopting a bracket without copies and empty planes (#541)

An adopted weather bracket no longer copies its two analyses and creates no device buffer of its own. A 24 h
run with 1,000,000 particles takes **12.27 s instead of 14.80 s**, its host memory peak falls by 197 MB, and
the program asks for 32.5 MB less device memory per bracket. All final particles are bit-identical.

"Before" is revision `4c20892`, "now" is `d21c8f2`. All numbers are from one NVIDIA MX150 with Vulkan. The
workload is stage B of #466: 24 h of real ERA5 winds on 121 x 81 columns, 9 analyses, 8 brackets, 96 steps.

## What changed

An adopted bracket has three fields (U, V, W) for two analyses. Each of these six members kept:

| Resource of one member | Read by | Now |
| --- | --- | --- |
| Copy of the complete snapshot | only its horizontal grid was read | The grid |
| Copy of one field with its values | nothing | Metadata without values |
| Zero-filled values for each level | nothing | None |
| One zero-filled device buffer for each level (138) | only the scalar query routes, as target of a copy | None at adoption |

- The transport sampler binds the prepared U, V and W directly. It never read any of these resources.
- **The scalar query routes still work.** `prepare_sample` and `prepare_resident` serve diagnostics and tests.
  They create their planes when they prepare a sample, and copy the prepared winds into them as before.
- Every check of identity, time, geometry, motion and resources stays.
- The native route (`CanonicalGpuField::upload`) keeps its level planes, because its kernels sample them. It
  also no longer keeps the unread snapshot copy.
- Shaders, dispatches and the prepared buffers are unchanged.

## Requested memory

Counted by the program or by `wgpu`:

| One adopted bracket | Before | Now |
| --- | ---: | ---: |
| Device buffers at stage B | 828, together 32,460,912 B | 0 |
| Host bytes kept, test grid 10 x 10 x 12 | 321,616 B | 12,778 B |
| Host bytes kept, test grid 24 x 18 x 48 | 3,444,888 B | 12,778 B |

The test [`bracket_adoption_memory`](../../tests/bracket_adoption_memory.rs) counts the last two rows. The kept
bytes no longer depend on the grid. Before, stage B kept 195.0 MB on the host for each bracket (calculated by
the [memory model](../research/m2-operational-meteorology.md#d-data-volume-and-memory), 196 MB measured in
[#473](bracket-adoption-473-v1.md)). The two lists of device buffers from 64 KiB have no other difference. The
list "before" is the one of the [integrated benchmark V2](integrated-transport-v2.md). Its revision `dce13da`
differs from `4c20892` only in two programs and a test, not in the library.

## Observed memory

Three complete runs per revision, median and range:

| | Before | Now |
| --- | ---: | ---: |
| Host working set, exact peak | 1,060.6 MB (1,060.3 to 1,060.7) | 863.3 MB (863.3 to 863.5) |
| Host commit, exact peak | 1,656 MB (1,656 to 1,656) | 1,392 MB (1,392 to 1,392) |
| GPU dedicated, sampled peak | 607 MiB (607 to 681) | 541 MiB in all runs |
| GPU shared, sampled peak | 278 MiB in all runs | 278 MiB in all runs |

The sampled GPU peak falls by 66 MiB, about twice the requested size of one bracket. The buffers of the old
bracket can outlive its owner until the device is polled again, so two sets may have been alive for a short
time. This was not measured.

## Run time

Three runs per revision in alternating order, without particle output. Median and range:

| | Before | Now |
| --- | ---: | ---: |
| Model time | 14.80 s (14.70 to 15.08) | 12.27 s (12.20 to 12.50) |
| Adoption of all 8 brackets | 2.02 s (1.95 to 2.08) | 0.36 s (0.35 to 0.36) |
| Other meteorology: read, hash, geometry, upload, status | 9.01 s (8.85 to 9.37) | 8.35 s (8.24 to 8.51) |
| Transport with ledger readback | 3.61 s (3.58 to 3.61) | 3.55 s (3.52 to 3.58) |
| Warm step, median of a run | 35.4 ms (35.1 to 35.6) | 35.5 ms (35.2 to 35.6) |

- One adoption takes 45 ms instead of 252 ms. The remaining time was not divided further.
- The other meteorology is also 0.7 s shorter in the median. This change does not touch that code. Less memory
  traffic is a possible cause, but it was not examined.
- One run per revision with particle output took 38.3 s now and 36.6 s before. Its transport was slower now
  (20.8 s against 19.2 s). These single runs only compare the particles. They are no timing result.

## The results are the same

| Check | Result |
| --- | --- |
| Final particles, 1,000,000 records, one run per revision | bit-identical, SHA-256 `77cd286b…35fb`, also equal to V2 |
| 24 science cases of #466 and one repetition | bit-identical: positions, fates, ledgers, heights and prepared winds |
| M1 device observation, five cases of #446 | 81,796 compared values, 0 differ. This is no registered result |
| Rejections of changed, exchanged or stale data (#473, #476) | existing tests, unchanged, pass |

The science cases ran on `d21c8f2` and the M1 cases on `384c318`, which has the same library. The tests ran on
a software adapter. All of them precede the merge with #546, which changes no meteorology file.

## Remaining temporary peaks

- **Loading an analysis** still needs the largest temporary host memory: the decoded values, the text for the
  one identity hash (59.6 MB, #473) and the lanes for the uploads (21.6 MB and 10.8 MB).
- **The native uploads** stay on the device as long as the prepared winds: 64.9 MB for two analyses, twice the
  prepared winds themselves. #542 owns them.
- **A diagnostic sample of a prepared bracket** now creates its level planes each time. That costs 10.8 MB for
  each field at stage B, only during the sample (calculated).
- The release of the particles is outside this change (#548).

## Limits

- One laptop, one adapter and one workload. The final particles were written once per revision.
- The sampled GPU peak can miss a short maximum. It contains allocator reserve.
- No comparison with an original FLEXPART run and no parity claim.
- **M1 needs a successor binding.** `gpu/meteorology.rs`, `shared_uv.rs`, `shared_w.rs` and `resident.rs` are
  bound sources of the
  [M1 registration](../research/m1-trajectory-registration-292.md#bound-sources-that-changed-after-the-execution)
  and changed. The registration is not edited. No registered M1 case can run until a new binding is accepted.
  This was already so before #541.

## Receipts and reproduction

[`receipt.json`](../../fixtures/scale/bracket-resources-541-v1/receipt.json) holds the times, memory samples,
buffer lists, particle hashes and the host load. Raw reports are in `Target/issue-541`.

```text
cargo test --test bracket_adoption_memory -- --nocapture
python scripts/scale/m1_scale.py stage fixtures/scale/m1-scale-b-v1.json <prepared> <m1-scale-run> <stage>
python scripts/scale/m1_scale.py candidate <stage>
python scripts/scale/m1_scale.py repeat <stage> <run of #466>
python scripts/scale/m1_scale_performance.py <stage> <new directory> --before <stage before> --engines candidate before --particles 1000000 --scopes ledger
python scripts/scale/m1_scale_performance.py <stage> <new directory> --before <stage before> --engines candidate before --particles 1000000 --scopes checkpoints --repetitions 1 --no-warmup
python scripts/benchmarks/process_memory.py <new file> -- <m1-scale-run> performance <workload> <prepared> <new directory> ledger 1000000
python scripts/benchmarks/buffer_allocations.py <campaign of m1_step_cost.py> <new file>
python scripts/corpus/m1_regression.py <accepted #446 run> <new directory>
```
