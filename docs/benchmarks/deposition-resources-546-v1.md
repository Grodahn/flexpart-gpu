# Deposition resources only for enabled operators (#546)

A deterministic forward run no longer owns resources for dry and wet deposition. With 1,000,000 particles
the program asks for 68,000,000 bytes less device memory. The final particles and the ledger are identical.

"Before" is revision `4c20892`, "now" is `986c1822`. All numbers are from one NVIDIA MX150 with Vulkan.
The workload is stage B of #466: 24 h of real ERA5 winds, 1,000,000 particles, 96 steps.

## What changed

`ForwardTimeLoopConfig::deposition` names the deposition operators of a run. The driver holds each operator
as an `Option` with its buffers, pipeline and host scratch
([module](../../src/simulation/timeloop/forward/deposition.rs)).

| | Resources | Dispatch | Forcing for this operator |
| --- | --- | --- | --- |
| Disabled | none, for the whole run | never | Refused before the step changes anything |
| Enabled, forcing is zero in this step | all, for the full capacity | skipped, as before | Accepted |
| Enabled, forcing is active | all, for the full capacity | runs, as before | Accepted |

- An enabled operator gets its resources in the constructor and keeps them until the run ends. No step
  allocates or frees them.
- Deterministic runs always disable both. The canonical production route refuses active deposition, as before.
- A species with an active process whose operator is disabled is refused when the driver is built.
- **The default of the standard mode enables both**, because its callers may supply forcing in any step. Such a
  run still needs 68 bytes for each particle, unless its configuration disables an operator.
- Shaders, formulas and the particle layout are unchanged. Meteorology is not part of this change (#157).

## Requested device memory

Calculated from the recorded allocations, 1,000,000 particles:

| Buffer | Before | Now |
| --- | ---: | ---: |
| `dry_dep_velocity` | 16,000,000 B | none |
| `dry_dep_probability` | 16,000,000 B | none |
| `wet_dep_scavenging_coefficient_s_inv` | 16,000,000 B | none |
| `wet_dep_probability` | 16,000,000 B | none |
| `wet_dep_precipitating_fraction` | 4,000,000 B | none |
| **Sum** | **68,000,000 B** | **0 B** |

The two lists of buffers from 64 KiB have no other difference, and the buffers that each warm step creates are
the same (104,002,016 B). The list "before" is the one of the
[integrated benchmark V2](integrated-transport-v2.md). Its revision `dce13da` differs from `4c20892` only in two
programs, not in the library.

## Observed memory

One complete run for each value, three runs per revision:

| | Before | Now |
| --- | ---: | ---: |
| GPU dedicated, sampled peak | 607 MiB in all runs | 543 MiB in all runs |
| GPU shared, sampled peak | 278 MiB in all runs | 278 MiB in all runs |
| Host working set, exact peak of the timed runs | 1,060 MB | 1,060 MB |
| Host commit, exact peak of the timed runs | 1,656 MB | 1,709 MB |

**The commit peak is 53 MB higher, although the program asks for less.** Two more runs per revision recorded
the commit over time:

| | Before | Now |
| --- | ---: | ---: |
| Mean over the run | 1,193 and 1,216 MB | 1,136 and 1,152 MB |
| Median of the second half | 1,302 and 1,303 MB | 1,223 and 1,235 MB |
| Time above 1,600 MB | 0.15 s | 0.09 and 0.10 s |

The commit is lower for most of the run. The peak belongs to the release of the particles. There the commit now
grows by about 270 to 320 MB in one jump, before in several smaller ones. This fits an allocator that reserves
memory in blocks of growing size, but the blocks were not recorded.

On the host, the constructor no longer fills temporary zero arrays (up to 20 bytes for each particle at one
time) and no longer reserves scratch (12 bytes for each particle). These two numbers are calculated. The peak of
the working set does not show them, because it occurs later.

## Run time

Three runs per revision in alternating order, without particle output. Median and range:

| | Before | Now |
| --- | ---: | ---: |
| Model time | 14.47 s (14.23 to 14.49) | 14.06 s (13.98 to 14.92) |
| Transport with ledger readback | 3.55 s (3.54 to 3.57) | 3.58 s (3.57 to 3.63) |
| Warm step, median of a run | 34.73 ms (34.71 to 34.82) | 34.94 ms (34.86 to 34.95) |
| First step | 76 ms (76 to 97) | 83 ms (83 to 141) |

This is no speedup. The model time differs by less than its range. The warm step is 0.2 ms (0.6 %) longer in all
three runs. The driver encodes the same passes with the same buffers, and the cause was not measured.

## The results are the same

| Check | Result |
| --- | --- |
| Final particles, 1,000,000 records, one run per revision | bit-identical, SHA-256 `77cd286b…35fb`, also equal to V2 |
| Ledger of all runs | 1,000,000 kg released and airborne, every other term 0 |
| Enabled operators: neither, dry, wet, both | Device counts of buffers and pipelines, equal particles with zero forcing |
| Forcing for a disabled operator | Refused, no particle or time changed, the next valid step runs |

## Limits

- One laptop, one adapter and one workload. The final particles were written once per revision.
- The sampled GPU peak can miss a short maximum. It contains allocator reserve.
- No comparison with an original FLEXPART run and no parity claim. The original was not run again.
- **M1 needs a successor binding.** `forward/operators.rs` is a bound source of the
  [M1 registration](../research/m1-trajectory-registration-292.md#bound-sources-that-changed-after-the-execution)
  and changed. The registration is not edited. Until a new binding is accepted, no registered M1 case can run
  with this code. This was already so before #546, because of earlier changes.

## Receipts and reproduction

[`fixtures/benchmarks/deposition-resources-546-v1/`](../../fixtures/benchmarks/deposition-resources-546-v1/)
holds the times, the ledger values, the particle hashes, the memory samples and the buffer list.

```text
python scripts/scale/m1_scale.py stage fixtures/scale/m1-scale-b-v1.json <prepared> <m1-scale-run> <stage>
python scripts/scale/m1_scale_performance.py <stage> <new directory> --before <stage before> --engines candidate before --particles 1000000 --scopes ledger
python scripts/scale/m1_scale_performance.py <stage> <new directory> --before <stage before> --engines candidate before --particles 1000000 --scopes checkpoints --repetitions 1 --no-warmup
python scripts/benchmarks/process_memory.py <new file> -- <m1-scale-run> performance <workload> <prepared> <new directory> ledger 1000000
python scripts/benchmarks/buffer_allocations.py <campaign of m1_step_cost.py> <new file>
cargo test --test forward_timeloop deposition_ -- --nocapture
cargo test --lib deterministic_forward_tests
```
