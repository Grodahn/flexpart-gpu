# A mass audit that did not run (#530)

**The suspected gap existed and is closed.** The completion counters prove the eight passes before the mass audit,
but nothing proved the audit of an earlier step. A run with an unaudited step in the middle was accepted, and its
output got its final name.

## Cause

The host reads the ledger only at the end of a run. It checks that the last step was accepted. The audit itself did
not check the step before. A release or an exit in the unaudited step shows up later as a wrong balance. A step
without both leaves no trace, and neither does an invalid state that the next step no longer has.

The audit now accepts a step only directly after the accepted step before it, and step 0 only on a new ledger. It
reads two words of the existing ledger state. There is no new buffer, dispatch or host wait. A gap is refused with
code 5 and lane 8, in the first step after it. The refusal is permanent, like every other one.

## Fault tests

Five steps with 1,000 particles, released in step 0, without exits and without a host readback before the end.
NVIDIA MX150 with Vulkan.

| Case | Before | Now |
| --- | --- | --- |
| Complete run | Accepted | Accepted |
| No audit in the last step | Refused by the host: no verdict | The same |
| No audit in step 0, which has the release | Code 3 in step 1 | Code 5, lane 8 in step 1 |
| **No audit in step 1** | **Accepted, output published** | Code 5, lane 8 in step 2 |
| Mass of -1 kg in step 1 only, audited | Code 2 in step 1 | The same |
| **Mass of -1 kg in step 1 only, no audit in step 1** | **Accepted, output published** | Code 5, lane 8 in step 2 |

After each refusal the output keeps its provisional name, and the driver returns no particles, releases,
concentrations or ledger values. The test is `test_pass_completion_refuses_a_mass_audit_that_did_not_run` in
[`pass_completion_tests.rs`](../../src/gpu/meteorology/pass_completion_tests.rs).

The production code always records the audit, so no known run was affected.

## Cost and identity

Stage B of #466: 24 h, 1,000,000 particles, 96 steps, median of three alternating processes with minimum and maximum.

| | Before (`bdef77e`) | Now (`086b4ff`) |
| --- | ---: | ---: |
| Warm step, median of a run | 23.3 ms (23.3 to 23.6) | 23.3 ms (23.2 to 23.3) |
| Sum of the 95 warm steps | 2.23 s (2.22 to 2.25) | 2.23 s (2.22 to 2.23) |
| First step, with driver start-up | 180 ms (175 to 292) | 273 ms (223 to 384) |
| Model time | 8.27 s (8.13 to 8.66) | 8.80 s (8.72 to 9.51) |

The warm steps show no cost. The first step and the model time are higher in these three runs. They contain the start
of the driver and the preparation of the weather on the host, which this change does not touch, and their ranges are
wide. The cause of the difference was not measured.

The final 1,000,000 particles are bit-identical, SHA-256 `77cd286b…35fb`, and so is the ledger.

## Limits

- One adapter. Production-path integration evidence, no comparison with FLEXPART and no parity claim.
- Turbulence, compaction and the sampling of the backward driver still have no counter
  ([contract](../GPU_CONTRACT.md#failure-status-and-proof-of-execution)).

[Receipts](../../fixtures/benchmarks/missing-audit-530-v1/): `verdicts-before.json` comes from the new test on the
shader of `bdef77e`, `verdicts-after.json` and `day.json` from `086b4ff`.

```text
cargo test --lib pass_completion_tests -- --test-threads=1
python scripts/scale/m1_scale_performance.py <stage> <new directory> --before <stage before> --engines candidate before --particles 1000000 --scopes ledger
```
