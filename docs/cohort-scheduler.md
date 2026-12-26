# Resident cohort scheduler (#577)

`simulation::cohorts::CohortRun` runs one logical population in parts that fit into the device memory. The
[plan of #575](cohort-planning.md) decides the parts. The result does not depend on them. This is a
precursor of #163 and does not complete it.

**Status:** implemented and tested on software WGSL (PR #591). Focused cohort admission tests now also pass on the MX150/Vulkan and the Windows software DX12 adapter (PR #598). The full Stage B [hardware campaign](#open-hardware-run) has no retained acceptance receipt in the repository yet.

The split into particle subsets that run independently follows Li et al. (2026),
<https://doi.org/10.3390/atmos17060573>. No code, data or performance number is taken from it. FLEXPART 11.2
has no cohorts, so there is no reference routine. The reference is the ordinary driver.

## Architecture

One cohort is one [`ForwardTimeLoopDriver`](../src/simulation/timeloop/forward.rs) that owns a contiguous
range of logical indices. The [GPU contract](GPU_CONTRACT.md#failure-status-and-proof-of-execution) already
treats each cohort as a run of its own. No kernel, binding, particle format or transport operator changed.

| Part | Owner |
| --- | --- |
| Order of the steps, merged ledger, failure, result | [`timeloop/cohorts.rs`](../src/simulation/timeloop/cohorts.rs) |
| Release schedule for a range of the admitted population | [`release/injection.rs`](../src/release/injection.rs) |
| Exact sum of the ledgers of one boundary | [`forward/ledger.rs`](../src/simulation/timeloop/forward/ledger.rs) |
| Cohorts and batches | [`timeloop/cohort_plan.rs`](../src/simulation/timeloop/cohort_plan.rs) |

```rust,ignore
let mut run = CohortRun::admit(context, setup, ReleaseAllocationInput::Fresh, plan)?;
while let Some(mut batch) = run.next_batch().await? {
    while let Some(bracket) = weather.next_bracket().await? {
        let mut slot = CanonicalMeteorologySlot::default();
        let resources = batch.prepare_canonical_meteorology(&bracket.canonical()?, &mut slot)?;
        // for each step of the bracket:
        batch.run_timestep(&resources, &forcing).await?;
    }
    weather.require_complete()?;
    run.complete(batch).await?;
    if run.has_remaining_batches() {
        weather.restart()?;
    }
}
let result = run.finish()?; // the only source of a result
```

One cohort, several resident cohorts and sequential batches differ only in the plan. The caller keeps its
weather loop. Every cohort finishes the submission of a step before any cohort starts the next step.

## Invariants

- **One admission.** `CohortRun::admit` admits the complete population once, fresh or persisted. All cohorts
  share this admission. The #308 verification stays complete, and no cohort allocates or normalizes mass.
- **Global identity.** Index, release ordinal, member, mass bits, nominal time, stratum and random address
  follow from the global logical index and the complete particle count. The slot number is never used.
- **Complete cover.** The fields of a plan are public. `admit` therefore checks on the ranges that the cohorts
  cover every particle once, and that grid and device limits fit.
- **No reduced population.** If the device refuses a buffer of a cohort, the run fails.
- **No particle transfer per step.** The host reads 1,568 ledger bytes per cohort and step. With
  `CohortOutput::FinalParticles` it reads each cohort once, at the end of its horizon.

## Ledger

The device ledger stores each sum as 13 exact digits of 24 bits. The scheduler adds these digits per
boundary and converts to kilograms once. A sum of the binary64 kilograms of the cohorts would make the last
bits depend on the partition. The format has room for 2^31 masses.

`finish` compares the injected digits with the admitted particle masses, without a tolerance. Then
`MassLedger::audit` checks all boundaries of the complete run with its existing tolerance. The device audit
of each cohort is unchanged.

## Failure

The first error of any cohort ends the complete run, also after completed batches. A call whose future is
dropped counts as an error. The following have no result either: a missing batch or boundary, a batch of
another run, a cohort that did not release all members, and final particles with another identity, source or
mass. `CohortRunResult` exists only after `finish`, so a caller cannot publish an unconfirmed part.

## Weather

The scheduler has no weather cache and no loader. It works with [`WeatherStream`](native-weather-loader.md).

| Resource | Within a batch | Between batches |
| --- | --- | --- |
| Prepared winds and their check on the device | shared, adopted once per bracket | prepared again |
| Common heights | shared | kept by the stream |
| Admission, release geometry | shared | shared |
| Particles, transport status and scratch, ledger, retirement records, pipelines, PBL fields | one set per cohort | freed before the next batch |

A run prepares *analyses x batches* analyses. The number of cohorts in a batch does not matter. Because all
cohorts of a batch stand at the same boundary, a bracket is replaced only when none of them needs it.

## Memory

The [plan](cohort-planning.md#resources) lists every buffer. `complete` drops the drivers and waits for the
device, so that the next batch does not add to the old one. On the host, the final particles of all completed
cohorts need 96 bytes per logical particle. The plan does not contain them; declare them in
`HostMemory::declared_fixed_bytes`, or use `CohortOutput::LedgerOnly`.

## Unsupported

`admit` refuses:

- every mode except `DeterministicAdvectionOnly`, and with it turbulence, deposition and settling;
- compaction, separated turbulence kernels, spatial sort, deposition probabilities and a host
  synchronization in every step;
- more than one release. The mode has this rule since #273. The maintainer decided on 2026-12-25 to keep it.
  The release schedule itself is tested with several overlapping sources.

Not present: concentration or deposition output, provisional particle files during a run, several devices, and parallel
execution of cohorts. Each cohort also waits for the submission of the one before it. This costs time only.

## Evidence

| Claim | Check | Level |
| --- | --- | --- |
| The parts of a schedule release exactly the words of the complete one | [`cohort_tests.rs`](../src/release/cohort_tests.rs): point, box, seeded box and an instant between two steps, overlapping, two species, every cohort size from 1 to 32 | host |
| Final particles are equal bit by bit, and all ledger boundaries are equal | [`cohort_run_tests.rs`](../src/gpu/meteorology/cohort_run_tests.rs): four releases in five partitions against the ordinary driver, with exits and partial last cohorts | production path, software WGSL |
| Three analyses and two adoptions per batch | same runs | production path, software WGSL |
| No result after a fault in a middle or last cohort, in the first or a later batch, or without all cohorts | same file | production path, software WGSL |
| A persisted allocation needs its receipt and exact bytes | same file | production path, software WGSL |
| Hardware cohort admission/refusal tests | [PR #598](https://github.com/Grodahn/flexpart-gpu/pull/598): five tests on MX150/Vulkan, five on Microsoft Basic Render Driver/DX12 | hardware functional / software WGSL, respectively |
| 1,000,000 particles over 24 h | [below](#open-hardware-run) | **receipt pending** |

## Open hardware run

PR #591 left the hardware campaign open. PR #598 subsequently corrected a negative test that assigned
`u64::MAX` to `max_buffer_size`, which the MX150 already reported. Admission intentionally accepts
conservative (smaller) limits; the corrected test raises the reported dispatch limit instead, and still
checks an excessive buffer size when representable. All five focused tests passed on the MX150/Vulkan
(driver 582.42) and five on the Microsoft Basic Render Driver/DX12 (software), as recorded in #598.
This is functional evidence, not the Stage B performance or memory receipt.

The maintainer reported completion of #577 on 2026-12-26; the complete campaign receipt is not yet
available in the repository for verification. #577 remains open until the receipt establishes the
requested partitions, final particle hash, complete ledger equality, preparation counts, measured times
and sampled versus planned memory. Retain the exact pre-migration wgpu 24 executable and revision for
W2 (#600); do not infer acceptance from the focused tests alone. The following reproduction uses the
retained #466 data and downloads nothing. The population is the spread release of
[V3](benchmarks/integrated-transport-v3.md), so its expected final particle hash is known.

Requirements: Windows with Vulkan, `FLEXPART_DATA_ROOT`, external power, no other GPU program, and the
shared directory `Target/gpu-measurement.lock` held for the whole campaign. Coordinate the time with #570.

```text
cargo build --release --locked --bin m1-scale-run
python scripts/scale/m1_scale.py stage fixtures/scale/m1-scale-b-spread-v1.json <prepared> target/release/m1-scale-run.exe <stage>
python scripts/scale/m1_scale_cohorts.py run <stage> <campaign>
python scripts/scale/m1_scale_cohorts.py report <campaign> <new file> --particles-sha256 d29ff2eac946c15b8f95125a40749049faa21b61ae06384b6a546774132292c3
```

The campaign has 13 processes: one excluded warm-up, three timed processes for each arm and one memory
sample for each arm. The arms are one cohort of 1,000,000, three resident cohorts (400,000, 400,000,
200,000) and the same three one after the other. `report` fails unless

- all final particles and ledgers are equal, and the particles have the hash of V3;
- each arm ran the requested partition with 9 weather preparations per batch.

It gives times, weather and transport parts, and the sampled device memory next to the planned peak. A
person has to judge the memory: the sampler can miss a short peak and sees allocator blocks
([limits of the plan](cohort-planning.md#what-the-reserve-must-cover)). The transfers per step follow from
the code, 1,568 bytes per cohort; the probe of #472 can count them.

## Handoff

- **#572 (weather cache).** Sequential batches prepare every analysis again. A cache behind
  `WeatherSource`, or prepared analyses that survive `WeatherStream::restart`, removes this without a change
  of the scheduler. `CompletedBatch::adopted_brackets` and the records of the stream count the effect. A cache on the
  device must appear in `MeteorologyResidency`.
- **#163 (complete cohorts).** Open there: full physics, several releases, gridded output through the
  [accumulation contract](output-accumulation.md#handoff-to-163-and-159), checkpoints, a reserve that is
  measured on the target device, and overlapped execution. Operators that read other particles need a new
  proof that the partition does not matter.
- **Possible saving.** Cohorts of equal size could share the transport scratch. The owner word of the
  predictor names lane and step but not the cohort, so this needs its own proof.
