# Cost of the snapshot identity (#547)

> **Later change:** #553 made the binary form the identity of new data. Its [format](../meteorology-content-identity.md) and [measurement](meteorology-identity-553-v1.md) have their own documents. This report shows the state of #547; its commands need that revision.

The identity text now goes to SHA-256 in blocks of 64 KiB instead of one buffer of 64 MiB. **All hashes stay the same, the buffer is gone, and hashing is about 8 % faster.** A binary form would be about 3 times faster but gives other hashes. It stays a research candidate, and [#553](https://github.com/Grodahn/flexpart-gpu/issues/553) asks for the decision. This is no parity claim.

## Where the time goes

`sha256_serialized` has two callers in a stage B run, each once per analysis:

| Caller | Data of 9 analyses | JSON text | Recorded as |
| --- | --- | ---: | --- |
| `IdentifiedSnapshot::new` | complete snapshot | 536 MB | `snapshot_identity_s` |
| `normalize_vertical_motion` | native vertical motion | 153 MB | hidden in `geometry_ms` |

The second one was not named before. It adds about a third to the known 3.3 s.

## The three variants

Host only, no GPU. The nine analyses of [`M1-SCALE-B-466-v1`](../../fixtures/scale/m1-scale-b-v1.json), 3 passes, all variants next to each other for each analysis. Sum of nine analyses, median with minimum and maximum:

| | A: JSON, then SHA-256 | B: the same JSON, streamed | C: binary, SHA-256 |
| --- | ---: | ---: | ---: |
| Snapshots | 3.63 s (3.57 to 3.82) | 3.34 s (3.29 to 3.57) | 1.12 s (1.08 to 1.14) |
| Vertical motion | 1.20 s (1.05 to 1.21) | 1.05 s (1.03 to 1.08) | 0.28 s (0.28 to 0.29) |
| Bytes hashed | 689 MB | 689 MB | 244 MB |
| Memory requested for one snapshot | 134 MB | 66 KB | 66 KB |
| Highest additional memory, without the moves of the growing buffer | 67 MB | 66 KB | 66 KB |
| Same hashes as before | yes | yes | no |

B was faster than A in 22 of 27 pairs for the snapshots and in 23 of 27 for the motion. Without a buffer, B is not faster than A (3.76 s), because each number is then a digest update of its own.

Parts of A for the nine snapshots:

| Part | Time | Share |
| --- | ---: | ---: |
| SHA-256 of the text | 2.23 s | 61 % |
| Writing the JSON text | 1.18 s | 32 % |
| Growing the buffer (difference to a reused buffer) | 0.26 s | 7 % |

The identity contains no validation. `Snapshot::validate` is a separate step of 6.7 ms for one snapshot.

**Streaming saves only the buffer.** The text and its digest remain, so no form of B can come near C.

## Decision

- **B is in production**, in `sha256_serialized` of `src/meteorology/vertical/provenance.rs`. An encoding error still gives `ProvenanceSerialization` and no hash.
- **C is not in production.** Its encoder (`src/bin/m1-scale-run/canonical_binary.rs`, now [here](../../src/meteorology/content_identity/binary.rs)) exists in test builds only. It would save about 3.0 s of a 24 h run.
- **`snapshot_hash` in `gpu/meteorology.rs` is unchanged.** It serves the diagnostic upload of native fields and does not run in stage B. The M1 registration binds that file. A test keeps both functions equal.
- No bound source changed, so no new binding is needed.

For the cache of #167: today a warm run still has to hash 689 MB of text. #553 proposes the binary form as its key, while receipts keep the recorded identity.

### Format of C

Version 1 walks the same serde data as the JSON, so it covers the same fields by name: schema, grid, vertical coordinate, units, signs, staggering, times and values. The encoder describes prefix, type tags and lengths.

- Floats have their raw bits. `0.0` and `-0.0` differ, as in JSON.
- JSON writes NaN and both infinities as `null`; C keeps them apart. Validation rejects such snapshots in both cases.
- Mixed sequences and types outside the contract are errors.

## Stage B with 1,000,000 particles

24 h on Vulkan, NVIDIA MX150, 3 processes each in alternating order, 30 s pause before each run:

| | Before | After |
| --- | ---: | ---: |
| Snapshot identity | 3.77 s (3.77 to 4.04) | 3.48 s (3.46 to 4.56) |
| Geometry, contains the motion hash | 2.23 s (2.23 to 2.30) | 2.15 s (2.09 to 2.90) |
| Model time | 14.9 s (14.7 to 15.2) | 14.7 s (14.7 to 18.4) |
| Peak working set | 1,061 MB | 1,060 MB |

- **All particles are bit-identical** after 24 h, before, after and in the retained runs of #535.
- **The gain in model time is not proven.** 0.2 s is within the spread. The proof is the host measurement.
- **The peak of the run does not fall.** It occurs outside the hash.
- One run after the change is much slower (18.4 s). The processor ran at 124 % of its base clock instead of about 160 %, and all host parts slowed down. It is kept.
- A first series without pauses is in the receipt but not evaluated. Both programs slowed down from 16 to 26 s, also in unchanged parts.

## Checks

| Requirement | Check | Result |
| --- | --- | --- |
| Same hashes | two recorded fixture hashes, special values, texts around the block border | equal |
| Same hashes on real data | nine analyses, snapshot and motion, A against B and the production function | equal |
| Same error | encoding that fails after more than one block | `ProvenanceSerialization`, no hash |
| Changed data are rejected | existing tests of #473 and #486, one value, level, time, grid, field, order | pass |
| C covers the same data | every serialized leaf of two fixtures changed, one bit of a value, moved array borders | each change gives another hash |
| C is described completely | separate program that follows only the description | same pinned hash |

## Limits

- One laptop and one grid. The processor has no SHA instructions; with them the digest is cheaper and the gain of C differs.
- Not examined: other hash functions, several threads.

## Receipts and reproduction

[`receipt.json`](../../fixtures/scale/snapshot-identity-547-v1/receipt.json) holds all times, hashes, programs and revisions. Raw reports are in `Target/issue-547` under `FLEXPART_DATA_ROOT`.

```text
cargo test --lib provenance::tests
cargo test --bin m1-scale-run identity_cost
FLEXPART_GPU_547_PREPARED=<prepared> FLEXPART_GPU_547_OUTPUT=<new file> cargo test --release --bin m1-scale-run -- --ignored --exact identity_cost::measure_stage_b_identity_cost
python scripts/scale/m1_scale_performance.py <stage> <new directory> --engines candidate --particles 1000000 --scopes ledger --repetitions 1 --no-warmup
```
