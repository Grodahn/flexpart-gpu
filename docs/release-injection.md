# Verified forward release injection (#27)

The canonical `ForwardTimeLoopDriver` constructors admit one complete ordered
logical population before opening a device or publishing particle slots.
`new` / `new_with_mode` / `new_on_context` select fresh #169 allocation.
`new_with_allocation` selects `ReleaseAllocationInput::Fresh` or `Persisted`
from `flexpart_gpu::release_injection`. Persisted admission requires the trusted
#108 `ReleaseAllocationReceipt`, independently selected producer run and key,
and selected execution ID. The original bytes and authoritative ordered
`ReleaseSpec` and complete slot-ordered `SpeciesConfig` inputs are passed to
`VerifiedReleaseAllocation::verify`. Mismatches return typed
`ReleaseInjectionError` through `TimeLoopError`. There is no persisted-to-fresh
fallback. See [the #308 contract](release-allocation.md#verified-consumption-308).

## Production release boundary

The existing canonical forward scheduler materializes due members from
`ReleaseAllocation::logical_particle`. A member is eligible at its nominal
integer UTC instant and is injected at the first synchronization boundary at
or after that instant. An off-tick release end is valid if it fits within the
configured run. The terminal boundary may release the last members. This
consumes #169's represented per-species binary32 mass bits, logical index and
release ordinal directly. The runtime population bound is #168's 2^31 members;
resident capacity must hold all members of the run. A cohort of the
[cohort scheduler](cohort-scheduler.md) is a run whose members are a contiguous
part of the admitted population; its capacity is exactly that part.

Host preparation normalizes lower and upper geographic source bounds into
cell-relative grid coordinates and validates representable AGL geometry. It
supplies exact mass and identity words to the device. `release_init.wgsl`
samples the position on the existing context and command encoder, before the
existing release snapshot, transport operators and ledger publication. Point
coordinates and lane mass bits are preserved exactly. Unseeded geometry uses
the existing stratified member-bin layout; explicit source seeds select three
uniform Philox lanes for longitude, latitude and AGL height. The release
Philox counter is the #168 release process base plus the immutable logical
index. The explicit `u64` seed is XORed into the two candidate key words (low
and high halves). The original candidate turbulence key and stride are
unchanged. Terrain-dependent conversion and paired FLEXPART distribution
validation belong to #28. Unsupported geometry, range, activity and species
bindings fail admission.

A lower corner at most 2^-25 of a cell below a cell edge has a fraction that binary32 rounds to
1.0. It is stored as fraction 0 of the next cell, which is the edge itself (#565). The domain check
uses the f64 coordinate before that. **One conflict remains:** a corner that close to the east or
north end of the grid is inside the half-open domain, but its only binary32 place is the excluded
edge. Canonical admission refuses it, as before. The historical host scheduler stores that edge.
Changing either needs a separate decision.

The explicitly named historical diagnostic path accepts fresh unseeded sources
whose release ends are synchronization ticks. The existing diagnostic source
scheduler and particle ABI files remain byte-identical to their M1-bound
versions. Persisted and explicitly seeded sources require canonical GPU
injection.

## Device evidence and provenance

`admitted_release_allocation()` exposes the immutable allocation, compact
ordered source JSON, compact complete species JSON, exact allocation artifact
bytes and (for persisted input) the prior receipt and execution identity.
`download_last_release()` is an explicit validation/output readback of the
actual most recent device release snapshot, after the ledger has accepted the
boundary. Accumulate snapshots across all boundaries and pass them to
`AdmittedReleaseAllocation::injection_summary` with the run's candidate Philox
identity and adapter. The summary checks unique complete logical identities,
release ordinals, exact lane bits and nominal-time eligibility, then checks
per-release/per-species and coupled inventory within 1e-5 GPU relative error.
Swapped species lanes, release masses or ordinals fail although the aggregate
count and mass still agree. After a timed-out device wait (#459) the readback
is refused like every later step.
The #169 analytical allocation remains within 1e-6 CPU relative error.

The release integration test writes per-execution `release-specs.json`,
`species-table.json`, `allocation.json`, `injection-summary.json`, case inputs
meteorology and the validated repository `GpuCalculationEvidence` record to a unique `target/ci-gate/release-injection/run-*` directory.
It uses the existing #108 synthetic verified producer for receipt admission.
`scripts/provenance/release_injection_evidence.py` registers these exact bytes
through the #53 writer. Fresh allocation is an output; persisted allocation and
its selected prior run/receipt are inputs. It records the candidate executable
hash, revision, seed/addressing, adapter and output summary, and verifies all
registered artifact bytes. Since this scoped analytical integration has no
paired FLEXPART execution, the GPU record has an unevaluated paired comparison
field and the analytical inventory verdict is in the injection summary. The
injection manifest retains the existing #53
`PARTIAL` attribution with explicit gaps. The separately selected upstream
receipt is fully verified. A candidate-only injection manifest is not a trusted
producer receipt for later persisted admission under the current #108 contract.

Run the focused checks:

```text
cargo test --test release_allocation
cargo test --test config_contract release_spec
cargo test --test forward_timeloop test_forward_timeloop_verified_release_injection_production -- --nocapture
```

The production test uses two overlapping finite-duration releases and an
instantaneous source, two mass slots, a small nonzero inventory, explicit seeds
and off-tick nominal instants. It compares fresh and persisted device particle
words exactly, verifies the seeded draws and allocation mass bits, and rejects
missing/wrong receipts, modified bytes, recomputed allocation substitutions and
unsupported source inputs before construction. The software-WGSL CI retains the
same device evidence.

## Accepted M1 evidence

No source that the M1 registration binds changes, and the archived M1 evidence
stays pinned to its executed revision. The canonical path no longer takes its
placement from the bound `src/release/mod.rs`: it uses `src/release/injection.rs`
and `release_init.wgsl`, which that registration does not list. The release words
in the registered identity are the host templates. The device pass leaves the
position of a point release unchanged, so the M1 releases keep their exact words.
A new registered M1 execution must also bind these two sources. A regression run
is no such execution.
