# Booked transfers against the observed stock (#509)

The [forward mass ledger](../mass-ledger.md#independent-inventory) no longer compares its sum with its
own previous sum. The expected stock now follows from booked transfers. Systematic errors that the
previous ledger accepted in every step are refused in the first one.

## The counterexample

Each row is a run of the production driver with 100,000 particles of different masses, two species and
10 exits in step 1. The fault changes only the device sums, not the particles. The allowance is `1e-4`.

| Fault in the device sums | Previous ledger (`5655e82`) | Now |
| --- | --- | --- |
| All sums 0.98e-3 too small, every step | **accepted in every step** | refused in step 0 |
| All sums 0.98e-3 too large, every step | **accepted in every step** | refused in step 0 |
| All sums lack the same 100 slots, every step | **accepted in every step** | refused in step 0 |
| All sums 0.98e-3 too small, release step only | step 0 accepted, refused in step 1 | refused in step 0 |
| All sums 0.98e-3 too small, exit step only | refused in step 1 | refused in step 1 |
| All sums 0.61e-4 too small, every step | accepted | accepted: within the tolerance |

The previous ledger took the injected mass from the same device sums as the stock. An equal error of all
sums therefore closed every balance.

## Other faults

100,000 particles. Each fault affects one step. Every refused step left the stored particles unchanged.

| Fault | Result |
| --- | --- |
| Release of the whole population booked never or twice | refused, code 3 |
| Release of 0.1 kg into the whole population booked never or twice | refused, code 3 |
| Exit credit of one particle missing or doubled in the sum | refused, code 3 |
| Exit without classification, exit credit for a live particle | refused, code 2 |
| Negative, infinite or not-a-number mass in one slot | refused, code 2, names the slot |
| Mass of one particle changed by the smallest `f32` step | refused, code 2, names the slot |
| Particle lost in the release step or in the exit step | refused, code 2, names the slot |
| Retired particle live again | refused, code 2, names the slot |

The previous ledger also refused the faults with code 2, because it compared the slots in the same way.
It had no separate booking, so the first two rows do not apply to it.

## Correct runs

- **Large populations:** all 28 correct steps of #505 are accepted with the error zero, with 100,000 and
  1,000,000 particles.
- **Long run:** 240 steps with 47 released particles each and two species. 10,492 particles left in 239
  different steps. In every step, booked injection equals stock plus exits in every digit.

## Particles and time

The particles are bit-identical to the revision before this change, in eight runs each of the paired
workload of #199 with 100,000 and 1,000,000 particles. All 24 cases of #466 are bit-identical to their
accepted run.

Medians of three runs on the NVIDIA MX150, with the range in brackets:

| Particles | Model time before | now |
| ---: | ---: | ---: |
| 100,000 | 0.286 s (0.282 to 0.287) | 0.292 s (0.274 to 0.304) |
| 1,000,000 | 1.547 s (1.546 to 1.590) | 1.607 s (1.563 to 1.616) |

The ranges overlap, so this shows no change of the cost. The model time includes the release of the whole
population. One partial sum shrinks from 1,044 to 836 bytes, because the released mass is no longer a
device sum.

## Limits

- An error within the tolerance is accepted, as before.
- The exit credit and the stock come from the same reduction. The booked injection makes a common error
  visible, but the exit credit alone has no second source.
- The slot comparison still needs the populations before and after the transport. The
  [invariant for one population](../mass-ledger.md#retired-slots-on-one-population) is defined, not
  implemented. #511 owns it.
- With 1,000,000 particles the last workgroup holds only 64 slots, so the case of the missing slots runs
  with 100,000 only.
- Production-path integration evidence with exact arithmetic as the reference. No parity claim.

## Receipts and reproduction

[`fixtures/benchmarks/mass-ledger-509-v1/`](../../fixtures/benchmarks/mass-ledger-509-v1/) holds the
verdicts of both ledgers, the long run and the particle comparisons. `before` ran the tests of this
change on the ledger of `5655e82`, with the same injected faults. "Before" in the timing is `0493f697`
(#510). The changes in between do not affect that program's particles or its audit.

```text
cargo test --lib test_forward_mass_ledger_production -- --nocapture --test-threads=1
FLEXPART_GPU_LEDGER_PARTICLES=1000000 cargo test --lib test_forward_mass_ledger_production -- --nocapture --test-threads=1
python scripts/benchmarks/before_after.py <new directory> --before <old bench-canonical> --before-revision <commit> --after <bench-canonical> --after-revision <commit> --particles 1000000
python scripts/scale/m1_scale.py repeat <run> <accepted run of #466>
```
