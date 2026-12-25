# One particle population, and a failed step ends the run (#511)

The forward driver changes its particles in place. The two complete copies and the publication pass of
each step are gone. The particles are bit-identical, and a step with 1,000,000 particles needs 22.5 ms of
device time instead of 60.7 ms. The rules are in the
[GPU contract](../GPU_CONTRACT.md#a-failed-forward-step-ends-the-run) and in the
[mass ledger](../mass-ledger.md#retired-slots-on-one-population).

"Before" is revision `e6d1233` (with #505, #509, #510 and #486), "now" is `4d206c9b` (with #530). All
numbers are from one NVIDIA MX150 with Vulkan.

## What changed

| | Before | Now |
| --- | --- | --- |
| Particle populations on the device | 3 | 1 |
| Complete copies in each step | 2 | none |
| Publication pass | Copies every accepted particle | none |
| Failed step | Last accepted particles stay | Particles are unusable; no interface returns them |
| Run after a failed step | Refused | Refused, and submitted steps end every trajectory |
| Lost particle or missing exit reason | Comparison of three populations | [Retirement record](../mass-ledger.md#retired-slots-on-one-population) of the slot |
| Reference for the exits | Observed stock | Booked stock |
| Pass that did not run | Not detected | Refused with code 5 (#530) |

The backward driver keeps its private copy and its guarded commit. The physics, the tolerance of `1e-4`
and the particle layout are unchanged. The predictor state stays, because the algorithm needs it.

## The particles are the same

| Comparison | Result |
| --- | --- |
| Paired workload of #199, 100,000 and 1,000,000 particles, eight runs each | bit-identical |
| M1-SCALE stage B of #466, 1,000,000 particles, first bracket | bit-identical |
| 24 deterministic cases of #466, two runs, with their mass ledgers | bit-identical, 2,304 particle steps |
| Five device observations of #446, every recorded value of 52 steps | 81,796 values, 0 differ. This is no registered result |

The released stock, the exits and the closing stock of the ledger are also bit-identical in the 24 cases.

The ledger accepts correct steps in which no particle, 1, 10, 10 % or all particles leave, with and without
a release in the same step. Its sums agree exactly with a host sum over the downloaded particles. This ran
with 100,000 and 1,000,000 particles of equal and of different masses.

## A failed run gives no result

The faults run in the production driver. "Later" means the steps after the fault, which are complete.

| Fault | Result |
| --- | --- |
| Fatal transport status in a wind sample or in the corrector | Refused, code 1; later steps have no live particle |
| Negative, infinite or not-a-number mass in one slot | Refused, code 2, names the slot |
| Mass of one particle changed by the smallest `f32` step, no exit in this step | Refused, code 2, names the slot |
| Exit without a reason, exit credit for a live particle | Refused, code 2, names the slot |
| Particle lost in a release step or in an exit step | Refused, code 2, names the slot |
| Retired particle live again, record of another step, release into a used slot | Refused, code 2 or 3 |
| Exit credit or release booked never or twice | Refused, code 3 |
| Each of eight passes left out, or without its last workgroup | Refused, code 5, names the pass |
| Failure after accepted steps that already wrote a file | The file keeps the suffix `.unconfirmed` |
| Lost device | Error or panic of `wgpu`, never a complete run |

After each refusal the driver returns no particle, release, concentration or ledger value, and it accepts
no further step.

**The real program.** `m1-scale-run` calculated the first bracket and wrote its checkpoints. The winds of
the next analysis were damaged with not-a-number or with 3.4e38 m/s. The program ended with exit code 1.
Its folder held only `particles.bin.unconfirmed` and no report. The host already refuses these winds. The
refusals by the device are tested in the driver, not in this program.

**Stricter than before.** An equal error of all sums of 6.1e-5 was accepted and is now refused in the
first step. The same error of the exit credit alone is refused in the next step without an exit.

## Adapters

| Adapter | Tests |
| --- | --- |
| Vulkan, MX150 | Complete test suite; driver tests also with host validation and with compaction |
| DX12, MX150 | Terminal failures, run status, booking faults, incomplete passes |
| WARP (software) | Terminal failures, run status |

## Cost of one step

M1-SCALE stage B, first bracket, warm steps. Median and range of two processes for each value.

| | Before | Now |
| --- | ---: | ---: |
| Device time, 100,000 particles | 8.7 ms (8.5 to 8.9) | 2.8 ms (2.8 to 2.9) |
| Device time, 1,000,000 particles | 60.7 ms (60.4 to 61.1) | 22.5 ms (22.4 to 22.6) |
| Step and ledger readback, 100,000 particles | 15.3 ms (15.1 to 15.5) | 9.3 ms (9.1 to 9.5) |
| Step and ledger readback, 1,000,000 particles | 75.3 ms (75.2 to 75.4) | 35.5 ms (35.1 to 35.9) |
| Dispatches | 11 | 10 |
| Copies of the population | 2 | 0 |
| Copied bytes, 1,000,000 particles | 192,001,568 | 1,568 |
| Clear commands | 1 | 0 |
| Submissions | 2 | 2 |
| Host waits | 2 | 2 |

The second submission and one wait belong to the ledger readback, which this measurement makes in every
step. The driver itself does not need it.

| Pass, 1,000,000 particles | Before | Now |
| --- | ---: | ---: |
| Copies before the first pass | 9.22 ms | none |
| Particle query | 4.50 ms | 4.62 ms |
| Wind samples, both stages | 3.67 ms | 3.83 ms |
| Predictor | 6.15 ms | 6.45 ms |
| Corrector | 9.18 ms | 4.66 ms |
| Guard | 0.39 ms | 0.45 ms |
| Partial mass sums | 5.84 ms | 2.00 ms |
| Combined mass sums | 0.15 ms | 0.12 ms |
| Mass audit | 0.22 ms | 0.21 ms |
| Publication | 21.24 ms | none |

The copies and the publication cost 30.5 ms, and the step is 38.2 ms shorter. The corrector writes only the
changed words, and the sums read one population instead of three. The query, the sample, the predictor and
the guard are 3 to 15 % slower. Each now counts its workgroups. The share of this counter was not measured
apart.

| Paired workload of #199, 12 steps | Before | Now |
| --- | ---: | ---: |
| 100,000 particles, complete model time | 0.281 s (0.276 to 0.284) | 0.208 s (0.207 to 0.210) |
| 1,000,000 particles, complete model time | 1.552 s (1.538 to 1.584) | 1.177 s (1.167 to 1.197) |

## Device memory at 1,000,000 particles

| | Before | Now |
| --- | ---: | ---: |
| Particle populations | 288 MB | 96 MB |
| Scratch of one transport step | 108 MB | 104 MB |
| Run status and retirement records | 24 MB | 28 MB |
| Partial mass sums | 3.3 MB | 2.5 MB |
| Deposition arrays, not used in this mode | 68 MB | 68 MB |
| Release batch and its sampling, during the release step | 144 MB | 144 MB |

The retirement records replace the stop words, which each step allocated new (4 MB). A test compares the
allocated device memory with the list of all buffers for each particle. A second population would fail it.

## Limits

- One laptop and one adapter for the times. The speedup of the prototypes in #487 was no target.
- The particle layout is unchanged and belongs to
  [#162](https://github.com/Grodahn/flexpart-gpu/issues/162).
- The turbulence passes, compaction and the backward sampling have no completion counter.
- If the ledger refuses the last boundary, the device buffer still holds live flags. The driver does not
  return them.
- A changed mass in a step with an exit is refused at the latest in the next step without an exit, because
  the tolerance refers to the exit.
- Production-path integration evidence, no comparison with an original FLEXPART run and no parity claim.

## Receipts and reproduction

[`fixtures/benchmarks/terminal-errors-511-v1/`](../../fixtures/benchmarks/terminal-errors-511-v1/) holds
the times, the traffic and memory, the particle comparisons and the verdicts of the fault tests.

```text
cargo test --lib terminal_failure_tests -- --nocapture --test-threads=1
cargo test --lib pass_completion_tests -- --nocapture --test-threads=1
FLEXPART_GPU_LEDGER_PARTICLES=1000000 cargo test --lib test_forward_mass_ledger_production -- --nocapture --test-threads=1
python scripts/scale/m1_step_cost.py run <stage B> <m1-scale-run> <probe build of #472> <campaign> --revision <commit> --particles 100000 1000000 --repetitions 2
python scripts/benchmarks/pass_times.py <campaign> <new file>
python scripts/benchmarks/before_after.py <new directory> --before <old bench-canonical> --before-revision <commit> --after <bench-canonical> --after-revision <commit> --particles 1000000
python scripts/scale/m1_scale.py repeat <run> <accepted run of #466>
python scripts/corpus/m1_regression.py <accepted run of #446> <new directory>
```
