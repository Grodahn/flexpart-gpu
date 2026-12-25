# Host readback of the transport benchmark runner (#549)

`m1-scale-run` read more from the device than its output needs. With particle output it read all
particles after each of the 96 steps, but it writes only every second time. Three new outputs omit these
readbacks. **The device work and all results are the same, so nothing here makes the GPU arithmetic
faster.** No concentration output was measured, and there is no comparison with the original.

**State: PRELIMINARY.** These numbers are from commit `9544722`. The final comparison is to be measured on `main` with
#538, #541, #542, #546 and #548. On that revision (`c0207f4`) all files, the final balance and the numbers of
readbacks and waits are the same as here. Its times are still missing: the first attempt ran on battery, where
the host parts took twice as long, and was discarded.

## The outputs

| Output of `performance` | Mass ledger | Particles leave the device | Particle files | |
| --- | --- | --- | --- | --- |
| `ledger` | every step | never | none | V1 and V2, unchanged |
| `checkpoints` | every step | every step | every 30 min | V1 and V2, unchanged |
| `checkpoints-when-due` | every step | when a file is due | every 30 min | new |
| `resident-checkpoints` | end of the run | when a file is due | every 30 min | new |
| `resident-final` | end of the run | end of the run | final particles | new |

**Fastest output with the complete evidence: `checkpoints-when-due`.** It keeps the ledger of every step.
The two `resident` outputs verify the run and its end, but have no ledger record of each step, and they are not
measurably faster. A run without particle files loses nothing with the existing output `ledger`.

## What the host reads

Counted by the `wgpu` probe of #472 in one complete run of each output. The numbers contain the 19 small
readbacks of the weather preparation, which are the same in all runs.

| Output | Readbacks | Megabytes | Host waits |
| --- | ---: | ---: | ---: |
| `ledger` | 117 | 0.9 | 214 |
| `checkpoints` | 312 | 9,312.9 | 409 |
| `checkpoints-when-due` | 214 | 4,608.9 | 311 |
| `resident-checkpoints` | 119 | 4,608.7 | 216 |
| `resident-final` | 25 | 96.7 | 122 |

- Every step still waits once for the step before. That wait is in the forward driver and not in the
  runner, so no output can omit it. #309 owns it.
- All five outputs have the same final balance, and the four with files the same final particles. They are
  also the final particles of [V2](integrated-transport-v2.md). All 48 files of the three outputs that
  write every 30 minutes are equal.

## Time

Seconds for 24 h with 1,000,000 particles. Median and range of three processes of each output in
alternating order. The device time is one process with the probe and is contained in the steps.

| Output | Model time without weather | Steps and readbacks | Converting, hashing and writing files | Device time | Complete model time |
| --- | ---: | ---: | ---: | ---: | ---: |
| `ledger` | 3.7 (3.7 to 3.8) | 3.6 | 0.0 | 2.20 | 17.6 (14.1 to 18.3) |
| `checkpoints` | 28.0 (26.5 to 28.4) | 20.6 | 7.0 | 2.29 | 39.6 (37.6 to 40.5) |
| `checkpoints-when-due` | 18.4 (18.3 to 18.7) | 11.3 | 6.9 | 2.20 | 29.5 (29.3 to 29.6) |
| `resident-checkpoints` | 18.4 (17.9 to 18.4) | 11.2 | 6.9 | 2.19 | 29.1 (28.9 to 29.5) |
| `resident-final` | 3.6 (3.6 to 3.7) | 3.4 | 0.1 | 2.21 | 14.6 (14.6 to 14.8) |

**Effect of the readback policy** (runner and output work only):

- **Reading the particles only for a file saves 9.5 s** of the 28.0 s without weather. The run reads 4.6
  instead of 9.3 GB.
- **Leaving the ledger on the device saves nothing that this measurement can show.** With files the two
  outputs need the same 18.4 s. Without files they differ by 0.1 s, about the range of the runs, although
  `resident-final` also writes the final particles. The 3.1 s that the ledger readback of `ledger` takes are the wait
  for the step. Without it, the next step waits instead.

**Effect on the GPU arithmetic: none.** The device time is 2.2 to 2.3 s for every output, and the median step 22.4 ms.

**Do not compare the complete model times of `ledger` and `resident-final`.** The preparation of the weather
took 10.4 to 14.5 s in the `ledger` runs and 11.0 to 11.1 s in the
`resident-final` runs. No policy touches it. The
cause was not examined.

## What a resident run proves

| Evidence | `ledger`, `checkpoints`, `checkpoints-when-due` | `resident-checkpoints`, `resident-final` |
| --- | --- | --- |
| The device audits every step, and the first refusal stays | yes | yes |
| Every counted pass ran completely, over the whole run (#530) | yes | yes |
| Verdict read by the host | every step | at each particle readback and at the end |
| Cumulative balance at the end | yes | yes, also compared with the declared release and the final particles |
| Ledger observations of every step, #38 audit on the host | yes | **no** |

A resident run therefore has the ledger state `END_VERIFIED_STEPS_NOT_RECORDED` and names the missing part.
It is no `PASS` of the #38 audit.

**Why the record cannot be complete.** The device keeps the observations of the latest step only, and the
next step overwrites them. No public interface can copy them before that. A history of all 97 boundaries
would need about 152 kB, so memory is no obstacle, but it needs a change of the driver.
[#550](https://github.com/Grodahn/flexpart-gpu/issues/550) describes it.

## Failures after the first files

An omitted readback delays the news of a failure. It does not hide it:

| Failure | Level | Result |
| --- | --- | --- |
| Wrong mass or a missing pass after an accepted output, in the step of the next output, or a wrong mass at the end | driver test, with and without the ledger of every step | the first failed step is named, no file is confirmed, no result is returned |
| An analysis with invalid winds after 12 steps | complete program, all five outputs | exit code 1, no report, files keep the suffix `.unconfirmed` |
| The device refuses step 13 (the fault of #538), at commit `9544722` | complete program, all five outputs | the same |

In the last case `resident-final` submitted 83 more steps before it read the verdict. It still reported
step 13. #538 has repaired this fault, so the case cannot be repeated on the current `main`. The driver tests do
not depend on it.

## Limits

- One laptop, one adapter (NVIDIA MX150, Vulkan), one workload: stage B of #466, 24 h, 1,000,000 particles.
- No particle leaves the domain in this workload.
- The probe of #472 counts readbacks and waits in one process of each output. The counts are exact. Its
  device times are single samples.
- Production-path integration evidence. No production source was changed.

## Receipts and reproduction

[`fixtures/benchmarks/readback-policies-549-v1/`](../../fixtures/benchmarks/readback-policies-549-v1/) holds
the comparison and the failed programs. The probe build is described in
[#472](m1-step-cost-472-v1.md#reproduction).

```text
cargo test --bin m1-scale-run
cargo test --lib terminal_failure_tests -- --nocapture --test-threads=1
python scripts/scale/test_m1_scale_readback.py
python scripts/scale/m1_scale.py stage fixtures/scale/m1-scale-b-v1.json <prepared> <m1-scale-run> <stage>
python scripts/scale/m1_scale_readback.py failure <stage> <new directory> <new file>
python scripts/scale/m1_scale_readback.py run <stage> <probe build of #472> <campaign>
python scripts/scale/m1_scale_readback.py report <campaign> <new file> --status PRELIMINARY
```

A timed `run` needs mains power. `run --repetitions 0` skips the timed processes. The counts do not depend on the load of the machine.
