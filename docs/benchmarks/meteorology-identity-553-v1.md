# Binary identity of canonical meteorology (#553)

New snapshots and native vertical motion are named by SHA-256 of a [versioned binary encoding](../meteorology-content-identity.md) instead of their JSON text. **A 24 h run with 1,000,000 particles takes 8.5 s instead of 11.5 s, and all particles are bit-identical.** Old evidence keeps its JSON identities. This is no parity claim.

## Stage B with 1,000,000 particles

[`M1-SCALE-B-466-v1`](../../fixtures/scale/m1-scale-b-v1.json), 24 h, nine analyses of 121 x 81 x 138. Vulkan, NVIDIA MX150, 3 processes each in alternating order, 30 s pause before each run. No other build or GPU run on the machine. Median with minimum and maximum:

| | Before | After |
| --- | ---: | ---: |
| Model time | 11.52 s (11.21 to 12.50) | 8.48 s (8.36 to 10.54) |
| Snapshot identity | 3.22 s (3.02 to 3.56) | 0.88 s (0.86 to 1.26) |
| Geometry, contains the motion identity | 1.96 s (1.90 to 2.21) | 1.24 s (1.22 to 1.75) |
| Transport | 3.10 s (3.03 to 3.12) | 3.12 s (3.10 to 3.13) |
| Peak working set | 863 MB | 863 MB |

- **The gain is measured, not projected.** The slowest run after the change is faster than the fastest one before.
- It comes from the two identities alone: 2.3 s for the snapshots and 0.7 s in the geometry.
- The first run after the change is slower in all host parts (10.54 s), also in unchanged ones. It is kept.
- Particles after 24 h have the same hash before and after, and the same as in [#547](snapshot-identity-547-v1.md). The mass ledger is the same in all eight runs.

## The identities alone

Host only, the same nine analyses, 3 passes, all variants next to each other. Sum of nine analyses:

| | JSON in one buffer | JSON streamed (`canonical-json-v1`) | Binary (`canonical-binary-v1`) |
| --- | ---: | ---: | ---: |
| Snapshots | 3.12 s | 2.92 s (2.91 to 2.93) | 0.95 s (0.95 to 0.98) |
| Vertical motion | 0.95 s | 0.87 s (0.87 to 0.88) | 0.24 s (0.24 to 0.24) |
| Memory requested for one snapshot | 134 MB | 66 KB | 66 KB |
| Highest additional memory | 67 MB | 66 KB | 66 KB |

- The binary identity was faster in all 27 pairs, for the snapshots and for the motion.
- The middle column is also the cost to verify a historical identity. A simulation never pays it.
- The memory does not change against the state before this change, because #547 already removed the buffer.

## Checks

| Requirement | Check | Result |
| --- | --- | --- |
| Frozen format | five vectors, from the Rust encoder and an [independent encoder](../../scripts/meteorology_identity.py) | equal |
| Complete coverage | every serialized leaf changed, one bit of a value, signs of zero, array borders | each change gives another digest |
| Old identities | recorded digests of real fixtures; the five vectors under both schemes | equal |
| Real inputs of the accepted run | [M1 regression](../../scripts/corpus/m1_regression.py): each new identity is related to the accepted JSON digest of the same content | equal |
| Same results | the five device observations of #446, 81,796 values | bit-identical |
| Same results | stage B, 24 h, 1,000,000 particles, particles and ledger | bit-identical |
| Other schemes | missing, unknown, historical or wrong scheme, digest of other content, malformed digest | rejected |
| #53 and #108 | code inspected, existing tests run | no snapshot or motion identity in their contracts, no change |

## Limits

- One laptop and one grid. The processor has no SHA instructions; with them the gain is smaller.
- Both programs contain #541 and #542. Their gains are not part of these numbers.
- The registration of M1 stays blocked for new runs and needs a [successor](../meteorology-content-identity.md#registration-of-m1).

## Receipts and reproduction

[`receipt.json`](../../fixtures/scale/meteorology-identity-553-v1/receipt.json) holds all runs, hashes, programs and revisions, and both identities of the nine analyses. Raw reports are in `Target/issue-553` under `FLEXPART_DATA_ROOT`.

```text
cargo test --lib content_identity
python scripts/test_meteorology_identity.py
FLEXPART_GPU_547_PREPARED=<prepared> FLEXPART_GPU_547_OUTPUT=<new file> cargo test --release --bin m1-scale-run -- --ignored --exact identity_cost::measure_stage_b_identity_cost
python scripts/scale/m1_scale_performance.py <stage> <new directory> --engines candidate --particles 1000000 --scopes ledger --repetitions 1 --no-warmup
python scripts/corpus/m1_regression.py <Target/issue-446/run-2> <new directory>
```
