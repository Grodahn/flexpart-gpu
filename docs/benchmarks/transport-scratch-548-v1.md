# Reused intermediate buffers of the forward transport (#548)

The forward run now keeps the large intermediate buffers of the transport and no longer allocates them in
every step. With 1,000,000 particles a step takes 23.5 ms instead of 35.1 ms. The final particles and the ledger
are identical.

"Before" is revision `4c20892`, "now" is `098826f`. All numbers are from one NVIDIA MX150 with Vulkan. The workload
is stage B of #466: 24 h of real ERA5 winds, 1,000,000 particles, 96 steps. Values are the median of three
processes with minimum and maximum.

## Result

| 24 h, unmodified program | Before | Now |
| --- | ---: | ---: |
| **Model time** | 14.53 s (13.73 to 14.60) | 13.42 s (13.32 to 13.44) |
| **Transport with ledger readback** | 3.60 s (3.56 to 3.62) | 2.46 s (2.45 to 2.46) |
| Warm step, median of a run | 35.1 ms (35.0 to 35.3) | 23.5 ms (23.4 to 23.6) |
| of it: host work up to the submission | 3.5 ms (3.5 to 3.7) | 0.5 ms (0.5 to 0.5) |

The transport is 32 % shorter and the model time 8 %, because host meteorology takes most of the run. Two equal programs
differed by 0.8 % in the transport time.

### One step

Warm steps of the first 3 h, build with timestamps. Host wait and device time overlap.

| Milliseconds | Before | Now |
| --- | ---: | ---: |
| Step | 35.3 (34.5 to 35.8) | 23.2 (23.1 to 23.6) |
| Device time | 22.4 (22.3 to 22.4) | 22.4 (22.2 to 22.8) |
| **Host wait beyond the device time** | 9.0 (8.9 to 9.3) | 0.2 (0.1 to 0.2) |
| **Buffers on the host** | 3.0 (2.9 to 3.6) | 0.04 (0.04 to 0.05) |
| Bind groups on the host | 0.07 | 0.09 |
| Command encoding on the host | 0.18 | 0.22 |
| Buffers created | 9 | 6 |
| Bytes created | 104,002,016 | 2,016 |
| Host waits, submissions | 2, 2 | 2, 2 |

The same build without timestamps spends more time on buffers: 4.1 ms before and 1.1 ms now. The reason was not measured.

## Are allocation and host wait connected?

**Yes. Almost the whole additional wait disappears when the large buffers are no longer new in every step.** The
passes, the submissions, the number of waits and the device time are the same.

`wgpu` fills a new storage buffer with zeros before its first use. It does this outside of the timed passes. To see
how much of the wait this explains, a third program reuses the buffers but fills them with zeros in every step.
It is a diagnosis and no product:

| Milliseconds | Before | Reused and filled | Now |
| --- | ---: | ---: | ---: |
| Step | 35.3 | 26.0 | 23.2 |
| Device time | 22.4 | 25.1 | 22.4 |
| of it: the fill | | 2.4 | |
| Host wait beyond the device time | 9.0 | 0.3 | 0.2 |

The fill needs 2.4 ms, so it can explain about a quarter of the 9.0 ms. The rest also belongs to new buffers, but
its cause was not measured. The driver or the operating system may have to provide the new memory first.

## What is reused and what is not

| Resource per step | Bytes for each particle | Now | Reason |
| --- | ---: | --- | --- |
| Query lanes | 32 | reused | Each stage writes all lanes before the sampling reads them |
| Six sampled winds | 24 | reused | Each stage writes its three regions before they are read |
| Predictor state | 48 | reused | The predictor writes all regions before the corrector reads them |
| Control uniforms, 6 buffers | 2,016 bytes in total | new in each step | See below |
| Bind groups, 10 | none | new in each step | They contain the control uniforms |
| Status, retirement records, particles, ledger | | unchanged | They already belong to the run |

- **No buffer needs a clear.** Every step writes each reused buffer completely, for the full capacity.
- **The control uniforms stay new.** `queue.write_buffer` takes effect before the whole submission. If several steps
  share one submission, it would change the parameters of a step that has not run. Together, the uniforms and bind groups cost
  at most about 0.1 ms of a step. Avoiding that needs one parameter slot for each pending step, which belongs to #156.
- The first transport step allocates the buffers for the capacity of the run. Buffers of another capacity or
  device are refused.
- **The backward driver still allocates new ones.** It does not check the completion counters, so it could not
  recognize values of an earlier step.

## Safety

The mechanisms of #510, #511 and #530 are unchanged. One was extended: a reused predictor state can come from an earlier step,
so its owner word now names the lane and the step.

| Case | Test in [`transport_scratch_tests.rs`](../../src/gpu/meteorology/transport_scratch_tests.rs) |
| --- | --- |
| Reused, poisoned and new buffers over two weather brackets and several releases | Equal bits of particles and ledger |
| Capacity of 8 and 66 particles | Equal bits |
| Several steps in one submission, without a host readback | Equal bits |
| Predictor state of an earlier step in the stage-local X mode | Fatal status, nothing published |
| Sampling pass left out in the second step | Code 5, names the pass, nothing published, later steps refused |
| Buffers of another capacity or device | Refused before the step |

Final particles after 24 h, 1,000,000 records, one run per revision: bit-identical, SHA-256 `77cd286b…35fb`. This is also the
value of the [integrated benchmark V2](integrated-transport-v2.md). The ledger is equal: 1,000,000 kg released and airborne.

## Memory

| | Before | Now |
| --- | ---: | ---: |
| GPU dedicated, sampled peak | 607 MiB in all runs | 607, 607 and 681 MiB |
| GPU shared, sampled peak | 278 MiB | 278 MiB |
| Host working set, exact peak | 1,060 MB | 1,060 MB |
| Host commit, exact peak | 1,656 MB | 1,656 MB |

The buffers are allocated once, so memory does not grow with the steps. The peak does not shrink either, because
the buffers were alive during a step before. The value of 681 MiB is one sample. The old program also reached a
similar one (678 MiB) in one of its other runs, so it is not attributed to this change.

## Results after the merge

The branch was compared again after the merge with these changes, at revision `56355ba`:

| Check | Result |
| --- | --- |
| Final 1,000,000 particles of stage B | bit-identical, SHA-256 `77cd286b…35fb` |
| 24 science cases of #466 | bit-identical, all values except wall times |
| Seeds 1, 3 and 10 of the spread release of #538 | bit-identical with the revision of #538 in each of the 96 steps |
| M1 device observation, five cases of #446 | 81,796 compared values, 0 differ. This is no registered result |

In the M1 comparison the owner word is translated: the accepted run wrote the lane, now it is the lane and the
step. The tool accepts only this value. All other values are compared unchanged.

## Limits

- One laptop, one adapter, one workload and one particle count.
- **All particles start in one point.** The device step of a spread population is about six times as long
  ([#538](cell-fraction-538-v1.md#cost)), so the same saving is a much smaller share there. It was not measured.
- "Before" and "now" do not contain #538, #541, #542, #546, #547 and #553, which were merged later. The times were not
  measured again with them. The particles were: see [Results after the merge](#results-after-the-merge).
- The first campaign was discarded: its program "now" was by mistake the same file as "before". It only
  gives the spread of two equal programs. The runner now refuses equal programs.
- The user paused the step campaign for 35 minutes after 14 of its 18 runs. No run was disturbed by another program.
- No comparison with an original FLEXPART run and no parity claim.
- **M1 needs a successor binding.** Two counted kernels, `advection_resident.rs` and `forward/operators.rs` are bound sources of the
  [M1 registration](../research/m1-trajectory-registration-292.md#bound-sources-that-changed-after-the-execution)
  and changed. The registration is not edited. No registered M1 case can run until a new binding is
  accepted. This was already so before #548.

## Receipts and reproduction

[`fixtures/benchmarks/transport-scratch-548-v1/`](../../fixtures/benchmarks/transport-scratch-548-v1/) holds the revisions,
program hashes, all attempts, step costs, times, memory samples, ledgers and particle hashes. The build with the `wgpu`
probe is described in the [report of #472](m1-step-cost-472-v1.md).

```text
python scripts/scale/m1_step_cost.py run <stage> <m1-scale-run> <m1-scale-run with probe> <new directory> --revision <revision>
python scripts/scale/m1_scale_performance.py <stage> <new directory> --before <stage before> --engines candidate before --particles 1000000 --scopes ledger
python scripts/benchmarks/process_memory.py <new file> -- <m1-scale-run> performance <workload> <prepared> <new directory> ledger 1000000
cargo test --lib transport_scratch -- --test-threads=1
```

Use one target directory for each checkout. With a shared one, Cargo can take the program of the other checkout for current.
