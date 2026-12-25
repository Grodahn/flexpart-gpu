# Resident cohort scheduler: interface analysis (#577)

**Status: design, not implemented.** This analysis reads `main` at `87fef2c5`. The scheduler waits for
the planner of #575. No test below has run yet, and nothing here claims that a partitioned run matches a
single-cohort run. #577 is a precursor of #163 and does not complete it.

## Decision

One cohort is one [`ForwardTimeLoopDriver`](../src/simulation/timeloop/forward.rs) that owns a
contiguous range of logical indices. The [GPU contract](GPU_CONTRACT.md#error-and-fallback-policy)
already says that each cohort is a run for the transport status. A scheduler above the drivers owns the
common admission, the order of the steps, the merged ledger and the publication. No kernel, binding,
particle format or transport operator changes.

`m1-scale-run science` already advances several drivers on one context through one shared bracket slot.
Those drivers are separate runs with their own releases. The scheduler adds the common population.

## What already fits

| Property | Why it does not depend on the partition |
| --- | --- |
| Identity, ordinal, member, mass bits, nominal time | `CanonicalReleaseSchedule::prepare` takes all of them from `ReleaseAllocation::logical_particle` with the global index |
| Stratified and seeded positions | The strata follow the complete `particle_count`, the bin follows the global member index, and the Philox offset follows the global logical index |
| Random counters of a step | `LogicalParticlePopulation` holds the size of the complete population, not the capacity |
| Transport of one particle | No operator of the deterministic mode reads another particle |
| Shared weather | `CanonicalMeteorologySlot` returns the same resources to every driver on the same context. The scan of the prepared winds is part of the first submitted step. Later cohorts read its verdict in queue order. |
| Bracket lifetime | Each caller holds an `Arc` of the resources, and `wgpu` keeps buffers of submitted work alive |

## Required changes

| File | Change |
| --- | --- |
| [`release/injection.rs`](../src/release/injection.rs) | A schedule for a range. It shares the admission and the geometries by `Arc`. In each release, `emitted` starts at the range start, and the search ends at the range end. It has no legacy scheduler. |
| [`forward.rs`](../src/simulation/timeloop/forward.rs) | A crate-internal constructor that takes this schedule. The capacity check then uses the range length instead of the complete population. The public constructors keep their check. |
| [`forward/ledger.rs`](../src/simulation/timeloop/forward/ledger.rs) | Access to the exact digits of one boundary, and their addition |
| [`forward/output.rs`](../src/simulation/timeloop/forward/output.rs) | Confirmation of a `ProvisionalOutput` by the complete cohort run instead of one driver |
| New `simulation/timeloop/cohorts.rs` | Scheduler, resident batch and result |

The M1 registration binds `forward/operators.rs`, `timeloop/meteorology.rs`, `release/mod.rs` and the
ledger kernel. None of them has to change.

Admission runs once, for fresh and for persisted allocations. The existing #308 verification therefore
stays complete, and a cohort cannot verify or allocate on its own.

## Interface

```rust,ignore
let mut run = CohortRun::admit(context, config, releases, species, grid, mode, allocation, plan)?;
while let Some(mut batch) = run.next_batch()? {
    while batch.has_remaining_steps() {
        let prepared = batch.prepare_canonical_meteorology(bracket, &mut slot)?;
        batch.run_timestep(resources, &forcing).await?; // all cohorts, then the merged ledger
    }
    run.complete(batch).await?;
}
let result = run.finish()?; // the only source of confirmed results
```

The batch has the same two calls as the driver, so the caller keeps its weather loop. This needs no
callback, no second loader and no cache. One cohort, several resident cohorts and sequential batches
differ only in the plan.

- **Order.** Every cohort finishes the submission of step *n* before any cohort starts step *n + 1*.
- **Replacing a bracket.** The batch accepts a new bracket only when all its cohorts are at the same time.
- **Recycling.** `complete` confirms every cohort, drops the drivers and waits for the device. Only then
  may the next batch allocate. Without this wait the old buffers can still count against the budget.
- **Weather preparations.** Without a cache, each batch prepares every analysis again. The result
  reports the count. Within a batch it does not grow with the number of cohorts.

## Ledger

The device ledger stores each sum as 13 exact digits of 24 bits. The scheduler adds these digits per
boundary and converts to kilograms once, at the end. Adding the binary64 kilograms of the cohorts would
make the last bits depend on the partition. The format has room for the complete population: 2^31
masses below 2^128 kg, in units of 2^-149 kg, need fewer than 308 of the 312 bits.

The host keeps one merged record per boundary and the set of cohorts in it. `MassLedger::audit` then
checks the merged run against the requested inventory with the existing tolerance. Each cohort also keeps
its own device audit. The host reads 1,568 bytes per cohort and step, and no particles.

## Failure

The first error of any cohort ends the complete run. The scheduler then calls the failure path of every
resident driver, drops the results of completed batches and refuses all later calls. `finish` requires
every planned range exactly once, every boundary from every cohort, and an accepted merged audit.
Results of a completed batch stay unconfirmed until then. Dropping the run publishes nothing.

A device that refuses an allocation must give an error, not a smaller population. Some buffers of the
driver, such as the particle buffer, are created outside an error scope today, and `wgpu` then panics.
The scheduler must put the construction of a cohort into an out-of-memory scope.

## Memory of one cohort

Calculated from the code for the deterministic mode without compaction:

| Resource | Bytes per slot | Lifetime |
| --- | ---: | --- |
| Particle record | 96 | cohort |
| Transport status | 24 | cohort |
| Retirement record | 4 | cohort |
| Transport scratch: queries 32, winds 24, predictor 48 | 104 | first transport step to end |
| Partial sums of the ledger | about 2.5 | cohort |
| Release payload 96, sampling geometry 48 | 144 | release step; the payload until the next step |
| **Peak for one instantaneous release** | **about 374** | |

This agrees with the [V2 report](benchmarks/integrated-transport-v2.md): 442 bytes, of which 68 were for
deposition fields that the deterministic mode no longer allocates. The host also keeps one 96-byte record
per slot. Upload staging and allocator reserve are not included.

- **Shared in a batch:** device, prepared weather, wind verdict, admission and release geometries.
- **Replicated per cohort:** everything in the table, all pipelines, and the small PBL and surface
  buffers, which the driver allocates also in the deterministic mode.
- **Retained for a whole run:** each driver keeps the prepared U/V of its first analysis as run target.
  A batch shares it, but the planner must count it in addition to the current bracket.
- **Possible later saving:** cohorts of equal capacity could share the scratch, because no value passes
  between steps. The owner word of the predictor names the lane and the step, not the cohort, so this
  needs its own proof.

## Cost to expect

`wait_for_pending_submission` waits for the complete queue. With several cohorts, each one waits for the
submission of the cohort before it, so the host no longer prepares a step while the device works. This
affects time, not results.

## Needed from the planner (#575)

1. Ordered, contiguous, nonempty ranges of logical indices that cover the population once.
2. The capacity of each cohort, equal to the length of its range, and the cohorts of each batch.
3. Its byte estimates and the limiting resource, for the comparison with the hardware run.

The scheduler checks the cover on the ranges again. The existing `verify_cohort_cover` needs a list of
all indices and is not suitable for large populations.

## Open decision: several sources

`DeterministicAdvectionOnly` accepts exactly one release, and an existing test requires the refusal of
two. #577 asks for overlapping sources "as supported by existing contract". Two ways are possible:

- **Keep the rule (recommended).** Host tests compare the release words of partitioned and complete
  schedules for several overlapping sources. Device runs use one source. The scheduler refuses more.
- **Lift the rule.** This changes the contract of #273 and needs its own issue and evidence.

## Planned checks

| Claim | Check | Level |
| --- | --- | --- |
| Partitioned templates equal the complete ones | Point, box, seeded, off-tick and several overlapping sources; many cuts | host |
| Final particles are equal bit by bit, ordered by logical index | One cohort, several resident, sequential batches, partial last cohort, exits | production path, software WGSL |
| Every merged boundary is equal digit by digit | Same runs | production path, software WGSL |
| One preparation per analysis and batch | Counters of preparation and wind scans | production path, software WGSL |
| No publication after a failure | Fault in a middle and in the last cohort; missing cohort; repeated or wrong range | production path, software WGSL |
| Persisted allocation | Valid receipt runs partitioned; missing or changed evidence is refused | production path, software WGSL |
| Memory and transport of 1,000,000 particles over 24 h | Stage B of #466, capped to a few cohorts, against one cohort | local hardware |

`m1-scale-run` gets a separate output for the cohort run, after #574 has merged its change to the
same file. Earlier modes and receipts stay as they are.
