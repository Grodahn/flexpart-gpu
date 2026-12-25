# Accuracy and cost of the forward mass ledger (#505)

The [forward mass ledger](../mass-ledger.md#exact-mass-sums) now adds the stored masses exactly. It
accepts all 28 correct steps of this test. The previous ledger refused 17 of them. Clauses and
tolerance are the same.

## Why more accurate `f32` sums are not enough

The closure clause allows `1e-4` of the transfer. One particle of 0.1 kg therefore allows 1e-5 kg.

| Population | Inventory | Distance between neighbouring `f32` values | Allowed for one exit |
| ---: | ---: | ---: | ---: |
| 100,000 | 10,000 kg | 9.8e-4 kg | 1e-5 kg |
| 1,000,000 | 100,000 kg | 7.8e-3 kg | 1e-5 kg |

The difference of two inventories loses the transfer even if both are correctly rounded. The sums
stay exact integers up to and including that difference.

## Accuracy

Each case is one step of the production driver on an NVIDIA MX150 (Vulkan). The reference adds the
stored masses of the downloaded particles in integer arithmetic. The acceptance bound of #505 is
1 % of the allowance of the smallest transfer. The table gives the largest error in units of the
allowance, so the bound is 0.01.

| Exits | Extra release into the population | Before, 100,000 | Before, 1,000,000 | Now, both sizes |
| ---: | --- | --- | --- | ---: |
| 0 | no | 0.02 / 0.06 | 1.5 / 0.76 | 0 |
| 0 | 0.1 kg | refused / refused | refused / refused | 0 |
| 1 | no | refused / refused | refused / refused | 0 |
| 10 | no | 213 / refused | 150,015 / refused | 0 |
| 10 | 0.1 kg | refused / refused | refused / refused | 0 |
| 10,000 | no | 0.61 / refused | refused / refused | 0 |
| all | no | 0.02 / 0.02 | 1.5 / 1.5 | 0 |

The first value is for equal masses and one species, the second for different masses and two
species. A refusal is code 3 in step 1. No accepted case of the previous ledger met the bound.

The same cases with 100,000 particles pass on Vulkan and DX12 on the NVIDIA adapter and on WARP, and
with host validation or compaction enabled. The cases with 1,000,000 particles ran on Vulkan only.

Faults still reject the step: cleared stop events, negative masses, a credit for a live particle, and
a closing inventory that is off by more than the allowance. If several slots fail, the lowest one is
reported. A closing inventory within the allowance is still accepted, so the tolerance has its old
meaning.

## Particles

The particles are bit-identical to revision `b92e862f`:

- paired workload of #199 with 100,000 and 1,000,000 particles, eight runs each;
- M1-SCALE stage B of #466, all 24 cases against the accepted run.

## Device time

Medians of four processes from timestamps around each pass, on the first bracket of M1-SCALE stage B.

| Particles | Audit before | Audit now | Partial sums | Combined sums | Closure | Complete command buffer before | now |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1,000 | 0.04 ms | 0.58 ms | 0.04 ms | 0.02 ms | 0.47 ms | 0.18 ms | 0.83 ms |
| 100,000 | 1.71 ms | 1.15 ms | 0.76 ms | 0.12 ms | 0.24 ms | 9.35 ms | 8.68 ms |
| 1,000,000 | 16.64 ms | 6.67 ms | 6.22 ms | 0.18 ms | 0.24 ms | 73.11 ms | 63.60 ms |

The audit columns include the copies and barriers between the passes. The closure pass does not depend
on the population, so the audit of small populations is slower than before. At 1,000 particles the GPU
runs at a low clock, which roughly doubles that pass.

## Complete step

Time of the step call and the ledger readback, on the same bracket with unmodified programs. Each value
is the median of five processes, with the range in brackets. The programs alternate.

| Particles | Before | Now |
| ---: | ---: | ---: |
| 1,000 | 1.52 ms (1.35 to 2.02) | 1.72 ms (1.43 to 2.15) |
| 100,000 | 17.6 ms (16.4 to 23.7) | 16.6 ms (16.4 to 21.9) |
| 1,000,000 | 88.3 ms (86.1 to 90.4) | 81.9 ms (80.4 to 82.3) |

Only the 7 % at 1,000,000 particles are outside the spread. A first series is not used, because other
work kept the processor busy. This one started a process only on a quiet machine and repeated runs with
more than 25 % processor load (four of 34).
The device times above come from the first series. Their spread is small, except at 1,000 particles.

## Scratch memory

One partial sum has 1,044 bytes. The buffer holds one per 256 slots and one per inner node:
411,336 bytes at 100,000 particles and 4,096,656 bytes at 1,000,000 particles, about 4.1 bytes per
slot. The previous audit used workgroup memory only.

## Limits

- One adapter and one laptop. The laptop GPU changes its clock.
- The ledger still checks every particle in every step. #509, #510 and #511 own changes to that.
- Production-path integration evidence. The reference is exact arithmetic over the stored masses, not
  an original FLEXPART run, and there is no parity claim.
- Wet and dry deposition, decay and retirement still have no producer in this path.

## Receipts and reproduction

[`fixtures/benchmarks/mass-ledger-505-v1/`](../../fixtures/benchmarks/mass-ledger-505-v1/) holds both
accuracy runs, the pass times, the step times and the two particle comparisons. `accuracy-before` ran
the test of this change on the ledger of `b92e862f`.

```text
cargo test --lib test_forward_mass_ledger_production -- --nocapture --test-threads=1
FLEXPART_GPU_LEDGER_PARTICLES=1000000 cargo test --lib test_forward_mass_ledger_production_resolves -- --nocapture --test-threads=1
python scripts/benchmarks/before_after.py <new directory> --before <old bench-canonical> --before-revision <commit> --after <bench-canonical> --after-revision <commit> --particles 1000000
python scripts/scale/m1_step_cost.py run <stage B> <m1-scale-run> <probe build of #472> <campaign> --revision <commit> --particles 1000 100000 1000000 --repetitions 2
python scripts/benchmarks/pass_times.py <campaign> <campaign> <new file>
python scripts/scale/m1_scale.py repeat <run> <accepted run of #466>
```
