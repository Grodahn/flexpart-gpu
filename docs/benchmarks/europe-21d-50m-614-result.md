# Europe, 21 days, 50 million particles: result (#614)

**Verdict: accepted.** Run 2 on 2026-12-30 finished in **10,284.6 s (2 h 51 min)** on the NVIDIA GeForce MX150. All 2,017 ledger boundaries close, and the evaluation gives `PASS`.
**The load was not sustained:** only 21.6 % of the dispatched particle-steps were active, and the limit is 50 %. The run proves duration and stability, but no sustained load of 50 million particles.

This is one deterministic engineering run on one laptop. It is no parity claim, no forecast and no acceptance of #116.

## Identity

| Item | Value |
| --- | --- |
| Execution | [`mx150-admitted-input-v2`](../../fixtures/scale/europe-21d-50m-614-execution-v2.json), SHA-256 `a1352eab...`, on `main` before the start |
| Program | `f30268d8...`, built from `d9c6e20a`; the frozen file still has this hash |
| Adapter | NVIDIA GeForce MX150, Vulkan, driver 582.42, `hardware_gpu`, no software fallback requested |
| Dataset | `europe-21d`, SHA-256 `2fb54718...`; every file was verified directly before the run |
| Plan | equal to the bound plan: 23 batches of up to 2,269,112 particles |
| Receipt, ledger | `039e3725...`, `13bcca53...` |

The hashes of the receipt, samples and log agree with `outcome.json`. The snapshot identities of all 3,887 prepared analyses equal the [admission receipt](../../fixtures/scale/europe-21d-50m-614-run-2-v1/admission.json). The 11 known cells with negative humidity were set to zero, as FLEXPART 11.2 does.

## Acceptance of #614

| Criterion | Result | Evidence |
| --- | --- | --- |
| 21 days with 50 million particles finish on hardware Vulkan | **Met** | State `COMPLETE`, exit code 0, 23 of 23 batches, 3,864 of 3,864 weather brackets |
| All ledger boundaries close | **Met** | 2,017 of 2,017. Living and exited particles add up to 50,000,000 at each one, without a tolerance |
| No partial success, no CPU fallback, no lost or doubled work | **Met** | The cohorts cover each particle once; the adapter is the one in the table above |
| No unplanned growth of memory | **Met** under the registered rule | [Memory](#memory), with one limit of the rule |
| Comparison with #613, attributed deviations, limits and bottlenecks | **Met** | [Comparison](#comparison-with-613), [costs](#where-the-time-goes) |
| Versioned workload, receipt, report, exclusive timing | **Met**, with a remark | Lock held, no compiler or Docker client in 637 samples. [Other light work](#limits-of-this-result) ran on the computer |
| A failure leaves a diagnosis and follow-ups | **Met** | [Run 1](#run-1) |
| *Interpretation rule:* the load was sustained | **Not met** | 21.6 % active, limit 50 %. #614 asks for a report and a separate stress case in this situation: [#666](https://github.com/Grodahn/flexpart-gpu/issues/666) |

## Particles

| End of day | 0 | 1 | 2 | 3 | 4 | 5 | 7 | 10 | 14 | 21 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Living, million | 50.00 | 46.48 | 34.11 | 26.63 | 21.51 | 16.98 | 9.54 | 4.53 | 1.55 | 0.21 |

- 49,787,326 particles leave over the sides, and 212,674 stay. The first ones leave in the step that starts after 8.25 h.
- At least half of the particles live during the first 78.75 h. After that the load is below the limit.
- Mass: 5,000,000.07 kg released = 21,267.40 kg in the air + 4,978,732.67 kg exited. The 0.07 kg come from the 32-bit mass of 0.1 kg for each particle. No other sink has mass.

## Work and throughput

| | Value |
| --- | ---: |
| Dispatched particle-steps | 100,800,000,000 |
| Active particle-steps | 21,732,074,331 (21.6 %) |
| Active particle-steps for each transport second | 4.88 million |
| Dispatched particle-steps for each transport second | 22.6 million |
| Active particle-steps for each second of the process | 2.11 million |
| Transport for each active / dispatched particle-step | 205 / 44 ns |

The low cost of a dispatched step comes from empty slots and not from faster code. For an active particle the cost rises from 149 ns on day 1 to 3,421 ns on day 21, because the empty slots still cost time.

## Where the time goes

| Part of the model time, 10,283.7 s | Seconds | Share | Owner of the follow-up |
| --- | ---: | ---: | --- |
| Transport waits for the host preparation (lookahead) | 3,512 | 34 % | [#167](https://github.com/Grodahn/flexpart-gpu/issues/167), [#810](https://github.com/Grodahn/flexpart-gpu/issues/810) |
| Upload of the weather, encoding, submission | 1,798 | 17 % | #167 |
| Wait for the weather preparation on the device | 245 | 2 % | #167 |
| Transport that grows with the living particles, calculated | 2,836 | 28 % | [#818](https://github.com/Grodahn/flexpart-gpu/issues/818) |
| Transport that does not depend on them, calculated | 1,607 | 16 % | [#161](https://github.com/Grodahn/flexpart-gpu/issues/161) |
| Adoption of brackets, allocation, other | 276 | 3 % | none |

Together the weather stops the transport for 5,559 s (54 %). Transport with ledger readback takes 4,452 s (43 %). Both exceed the registered 20 % for a bottleneck. The small remainder is rounding and the rest of the weather stage.

**Weather:**

- 169 analyses in 23 batches are 3,887 preparations on the device. 3,718 of them repeat an earlier one.
- The host cache holds 29 analyses and hits 638 times. This leaves 3,249 host preparations, 16 % fewer.
- One host preparation takes 1.95 s: read, verify and decode 1.23 s, identity 0.37 s, geometry 0.35 s.
- The lookahead started and delivered 3,247 analyses, and none was cancelled. Its worker ran for 6,334 s. The transport hid 2,822 s (45 %) of this.
- **A deeper queue alone cannot remove the wait.** On day 5 a bracket of a full batch has 1.8 s of transport on average, on day 21 only 0.45 s. From then on the preparation is slower than its consumer. Fewer or cheaper host preparations can help, for example the persistent cache of #167.

**Transport:** a line through the 2,015 intervals after the first gives 0.80 s for each interval and 130 ns for each living particle (correlation 0.9998). This split is a calculation, not a measurement of single passes. Most of the constant part grows with the slots: in the last five days a full batch needs 38.5 ms for a step, and the last batch with 79,536 slots 3.5 ms. The receipt does not separate the wind sampling.

**Upper limits, no forecasts:** #167 can save at most the 3,512 s of waiting plus a part of the upload. This run does not say how much #818 or #161 can save. #810 owns the slower preparation of phase F.

## Comparison with #613

**The first 48 hours have the same work.** The numbers of living and leaving particles are equal at all 192 intervals. The ledger entries of the first 192 boundaries are equal too, although #613 used 29 batches and this run 23.

| Transport, first 48 h | Seconds |
| --- | ---: |
| #613, two processes | 1,298.8 and 1,295.9 |
| Run 2 of #614, one process | 1,291.0 |

The difference is 0.5 %. **There is no performance finding:** the rules need two processes on each side, separate ranges and at least 10 %.

The whole runs have different loads (90 % and 22 % active), so their unit costs are no performance comparison. They explain the scaling:

| | #613, 48 h | #614, 21 days | Factor |
| --- | ---: | ---: | ---: |
| Dispatched particle-steps | 9.6 billion | 100.8 billion | 10.5 |
| Active particle-steps | 8.60 billion | 21.73 billion | 2.5 |
| Transport | 1,299 s | 4,452 s | 3.4 |
| Device / host preparations | 493 / 493 | 3,887 / 3,249 | 7.9 / 6.6 |
| Transport stops for the weather | 1,140 s | 5,559 s | 4.9 |
| Process | 2,474 s | 10,285 s | 4.2 |

- The process grows less than the period, because most particles leave, 23 batches replace 29, the host cache saves 638 preparations, and the lookahead hides a part of the others.
- The run is shorter than the lower estimate (12,273 s), because the estimate contained neither cache nor overlap.
- A host preparation took 1.95 s, in #613 1.80 and 1.82 s. The direction is that of #810. One process with another program and with transport beside the preparation does not show a cause.

## Memory

| | Bytes | Kind |
| --- | ---: | --- |
| Plan, device | 1,717,986,900 | requested, calculated |
| Allocator, in use / reserved | 739,074,480 / 1,291,845,632 | largest of 3,864 samples, one for each bracket |
| Process, dedicated / shared device memory | 1,617,453,056 / 302,030,848 | largest of 637 samples, one every 16 s |
| Plan, host | 10,763,362,366 | calculated |
| Process, working set | 9,708,339,200 | exact peak |
| Free memory of the computer | 9,882,963,968 | smallest sample |

| Median of each third of the run | First | Second | Third |
| --- | ---: | ---: | ---: |
| Dedicated device memory, MB | 968.9 | 968.9 | 968.9 |
| Working set, MB | 9,221 | 4,839 | 4,611 |

- The state is `STEADY`: neither value grew by more than 10 %.
- **Limit of the rule:** the working set fell from 9.4 to about 5 GB during batches 7 to 10, while the host cache still held 8.36 GB. So part of the cache was no longer resident. Probably Windows trimmed it. The samples contain no committed memory, so growth outside of the working set would not be visible. The counters of the runner show none: the cache stayed at its 29 entries and the lookahead at one.
- The short peak of dedicated memory was seen in batch 10. Shorter ones can be missed.

## Graphics card

| 637 samples | Smallest | Median | Largest |
| --- | ---: | ---: | ---: |
| Temperature, °C | 53 | 67 | 73 |
| Clock, MHz | 772 | 1,695 | 1,721 |
| Utilisation, % | 0 | 24 | 100 |

The mean utilisation is 44 %. 242 samples show at least 90 %, and 254 show 0 %. This agrees with a transport that waits for the weather. The clock was below 1,683 MHz only before the first bracket and in the last batch, which has almost no work for the card. The transport of a full batch took 198.6 to 202.5 s, so no slowdown over time is visible.

## Run 1

Run 1 stays `FAILED`. Program `6264393b...` stopped after 254 s and 81 of 3,864 brackets, because it rejected an analysis with negative humidity. It is no result and is not part of any number above.

- [Investigation](../research/era5-input-domain-614.md): three of 171 analyses have 11 such cells. FLEXPART 11.2 sets them to zero.
- #812 added this rule and #813 the audit of all analyses before a start. The [execution of run 1](../../fixtures/scale/europe-21d-50m-614-execution-v1.json) is unchanged and cannot start again.

## Limits of this result

- One process, one laptop, one period, one release. There is no range and no statistics.
- The time gate of [phase F](m2-phase-f-integration-v1.md) stays **FAIL** (+11.08 % and +7.69 %, limit 5 %). The maintainer's exception allowed the launch. This run neither repeats nor repairs that measurement.
- Between 13:10 and 13:17 UTC, during batch 17, other sessions used Git in worktrees on this computer, and again around 13:52. The monitor sees only Cargo, rustc, linkers and Docker. Batches 15 and 17 took about 45 and 65 s longer than the median, all of it in the weather part. The cause is not known.
- It is not known whether the operating system had the weather files in memory.
- No turbulence, deposition or concentration output.

## Evidence

[`fixtures/scale/europe-21d-50m-614-result-v1`](../../fixtures/scale/europe-21d-50m-614-result-v1/):

| File | Content |
| --- | --- |
| `runs.zip` | The complete folders of run 1 and run 2: outcome, receipt or failure report, ledger, plan, samples, logs |
| `report.json` | Evaluation of run 2 by `europe_scale.py`. A test repeats it from `runs.zip` |

```powershell
python scripts/scale/europe_scale.py --execution fixtures/scale/europe-21d-50m-614-execution-v2.json report report.json "$env:FLEXPART_DATA_ROOT/Target/issue-614/run-2"
```
