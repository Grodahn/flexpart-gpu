# Host readback of the transport benchmark runner (#549)

`m1-scale-run` read more from the device than its output needs. With particle output it read all
particles after each of the 96 steps, but it writes only every second time. Three new outputs omit these
readbacks. **The device work and all results are the same, so nothing here makes the GPU arithmetic
faster.** No concentration output was measured, and there is no comparison with the original.

**State: FINAL.** All numbers are from revision `c0207f4`, which contains #530, #538, #541, #542, #546, #548 and
#553.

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
| `ledger` | 2.5 (2.5 to 2.5) | 2.4 | 0.0 | 2.19 | 8.1 (8.0 to 8.1) |
| `checkpoints` | 24.7 (24.3 to 25.0) | 18.2 | 6.5 | 3.71 | 30.4 (29.9 to 30.7) |
| `checkpoints-when-due` | 17.5 (17.1 to 19.0) | 10.6 | 6.8 | 2.37 | 23.2 (23.0 to 25.5) |
| `resident-checkpoints` | 17.0 (17.0 to 18.8) | 10.3 | 6.7 | 2.23 | 23.1 (22.9 to 25.1) |
| `resident-final` | 2.6 (2.6 to 2.6) | 2.4 | 0.1 | 2.19 | 8.7 (8.3 to 10.1) |

**Effect of the readback policy** (runner and output work only):

- **Reading the particles only for a file saves 7.2 s** of the 24.7 s without weather. The closest pair of
  runs still differs by 5.3 s. The run reads 4.6 instead of 9.3 GB.
- **Leaving the ledger on the device saves nothing that this measurement can show.** With files, 17.0 s and
  17.5 s are within the range of the runs. Without files, the steps of `resident-final` are 0.2 s shorter, but
  reading and writing the final particles takes 0.4 s. Most of the 2.3 s that the ledger readback of `ledger`
  takes are the wait for the step. Without it, the next step waits instead.

**Effect on the GPU arithmetic: none.** Four outputs have a device time of 2.2 to 2.4 s. The 3.71 s of
`checkpoints` come mostly from a lower clock: the adapter left its highest performance state in that process and
ran at about 770 MHz instead of 1,690 MHz. A repetition of the probe stayed in the highest state and gave 2.59 s, with a median
step of 23.1 ms against 22.3 to 22.8 ms in the other outputs. This output leaves the adapter idle for a long
time between steps, but the reason for the change was not examined. Such phases also occurred in two of
the three timed `checkpoints` runs, which were at most 0.7 s slower than the third.

**Do not compare the complete model times of `ledger` and `resident-final`.** The preparation of the weather
took 5.6 to 5.7 s in the `ledger` runs and 5.7 to 7.5 s in the
`resident-final` runs. No policy touches it. The cause was not examined.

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
  device times are single samples and depend on the clock of the adapter.
- Production-path integration evidence. No production source was changed.

## Receipts and reproduction

[`fixtures/benchmarks/readback-policies-549-v1/`](../../fixtures/benchmarks/readback-policies-549-v1/) holds
the comparison, the clock of the adapter in the probe processes and the failed programs. The probe build is described in
[#472](m1-step-cost-472-v1.md#reproduction).

```text
cargo test --bin m1-scale-run
cargo test --lib terminal_failure_tests -- --nocapture --test-threads=1
python scripts/scale/test_m1_scale_readback.py
python scripts/scale/m1_scale.py stage fixtures/scale/m1-scale-b-v1.json <prepared> <m1-scale-run> <stage>
python scripts/scale/m1_scale_readback.py failure <stage> <new directory> <new file>
python scripts/scale/m1_scale_readback.py run <stage> <probe build of #472> <campaign>
python scripts/scale/m1_scale_readback.py report <campaign> <new file> --status FINAL
```

A timed `run` needs mains power. `run --repetitions 0` skips the timed processes. The counts do not depend on the load of the machine.
