# Cohort and memory planning (#575)

`simulation::cohort_plan::CohortPlan::new` splits a logical particle population into cohorts and
resident batches before any population buffer exists. It is a pure calculation. It opens no device,
does not schedule and changes no driver. The [cohort scheduler](cohort-scheduler.md) (#577) executes the
plan. The complete cohort contract belongs to #163.

The split into particle subsets that run independently follows Li et al. (2026),
<https://doi.org/10.3390/atmos17060573>. No code, data or performance number is taken from it.

**The result is an estimate from requested buffer sizes, not a measured peak.**

## Selection

1. `cohort_capacity` is the largest number of slots for which one cohort respects every limit.
2. `resident_full_cohorts` is the largest number of such cohorts that fit into both budgets.
3. Batches run one after the other. The smaller last cohort joins the last batch if it fits.

All sizes grow with the capacity, so a binary search finds the maximum. All arithmetic is checked.
A request that does not admit one particle is an error. The population is never reduced.

`cohort(i)` and `batch(i)` return ranges. No list of particles or cohorts is built.

## Limits

| Limit | Applies to | Value |
| --- | --- | --- |
| Buffer allocation | each storage and staging buffer | min(2,000,000,000 bytes, `max_buffer_size`) - margin |
| Storage binding | each storage buffer | min(2,000,000,000 bytes, `max_buffer_size`, `max_storage_buffer_binding_size`) - margin |
| Device budget | sum of a resident batch | configured bytes - reserve |
| Host budget, optional | sum of a resident batch and the declared bytes | configured bytes - reserve |
| Dispatch | workgroups over all slots, with the spill into Y | `max_compute_workgroups_per_dimension` |
| Bindings | transport wind sampler | 11 storage buffers per stage, 12 with the cell index order |
| Logical population | complete population | 2^31 (#168) |
| Steps | transport intervals | `RetirementRecords::MAX_STEPS` - 1 |

2,000,000,000 bytes is a decimal policy ceiling, not 2 GiB and not a device guarantee. The
per-buffer margin and the aggregate reserve are separate inputs. With 96-byte particles alone, the
ceiling gives 20,833,333 slots, or 19,791,666 with the recommended margin of 5 %.

Pass `ctx.device.limits()`, not the limits of the adapter: `GpuContext` raises only some of them.
Free device memory cannot be read portably, so the device budget is an explicit input.

`capacity_limit` and `residency_limit` name the first limit that the next larger choice breaks, with
the required and the available amount.

## Resources

The [inventory](../src/simulation/timeloop/cohort_plan/inventory.rs) owns this list. C is the cohort
capacity, N the number of columns, L the number of common heights including the ground.

| Resource | Bytes | Lifetime |
| --- | --- | --- |
| **Each cohort, device** | | |
| `particles` | 96 C | run |
| `transport_status` | 24 C + 60 | run |
| `retirement_records` | 4 C | run |
| `mass_partial_sums` | 628 per node of a tree with fan-in 256, about 2.46 C | run |
| `transport_queries`, `transport_winds`, `transport_predictor_state` | 32 C, 24 C, 48 C | run, from the first transport step |
| `cell_index_slot_order`, `cell_index_cursors`, `cell_index_control` | 4 C + 8, 4 (N + 258), 16 | run, only with the [cell index order](resident-advection.md#cell-index-order-618) |
| `turbulence_queries`, `turbulence_lane_status`, `turbulence_pbl_samples`, `turbulence_density_samples`, `turbulence_start_winds`, `turbulence_start_wind_status` | 32 C, 4 C + 4, 16 C, 8 C, 12 C, 12 C + 16 | run, from the first transport step, only [with turbulence](#one-cohort-with-turbulence) |
| `turbulence_control` | constant allowance | run, only with turbulence |
| `observer_queries`, `observer_lane_status`, `observer_density_samples`, `observer_winds`, `observer_wind_status` | 32 K, 4 K + 4, 8 K, 12 K, 12 K + 16, with K = C + fixed heights | run, only with the [input observer](research/candidate-export-520.md) of `corpus-run` |
| `observer_control`, `observer_lane_readback`, `observer_field_readback` | constant allowance, 32 K staging, 4 N L staging | run, only with the input observer |
| `release_templates` | 96 C | run: the driver keeps the payload of the latest step |
| `pbl_surface_input`, 14 `pbl_fields` | 48 N, 4 N each | run, also without a PBL operator |
| `ledger_and_step_control` | constant allowance | run |
| `release_sampling` | 48 C | release |
| **Each cohort, staging** | | |
| `particles_upload`, 14 `pbl_fields_upload` | 96 C, 4 N each | construction |
| `release_templates_upload`, `release_sampling_upload` | 96 C, 48 C | release |
| `particle_readback` | 96 C | explicit particle output |
| **Weather, device** | | |
| `prepared_winds` | 3 x 4 N L per analysis | run |
| `wind_column_status` | 2 x 4 N per analysis | run |
| `cached_winds`, `cached_column_status` | as above, for each analysis that a [cache](weather-cache.md#plan) keeps in addition | run |
| `target_heights`, `preparation_control` | 4 L, constant allowance | run |
| `native_uv_retained`, `native_w_retained` | 16 N L, 8 N L per analysis | run, only without `release_native_uploads` |
| `native_density_*` | 8 (N + 1) L upload and equal staging per loading analysis | only with [air density](canonical-timeloop-meteorology.md#air-density-and-its-gradient-625), which also adds two volumes to the `*_winds` rows and one status |
| `derived_pbl_grids`, `cached_pbl_grids` | 8 x 4 N per analysis | run, only with the [PBL derivation](canonical-timeloop-meteorology.md#surface-input-of-the-pbl-diagnosis-113) |
| `pbl_derivation_output`, `pbl_grids_staging`, `pbl_selection_readback`, `native_surface_*` | 32 N and equal staging, 4 N, 16 N upload and equal staging per loading analysis | preparation, only with the PBL derivation. It also needs the `native_density_*` rows, once for both requests |
| `tropopause_fields`, `cached_tropopause_fields`, `tropopause_status_readback` | 2 x 4 N per analysis, 4 N per loading analysis | run and preparation, only with the [tropopause](research/tropopause-height-651.md#in-the-weather-stream). It also needs the `native_density_*` rows, once for all requests |
| `loading_*` | one more analysis | run |
| `native_*_upload`, `native_*_staging`, `column_status_readback` | 24 N L uploads and equal staging, 8 N per loading analysis | preparation |
| **Host** | | |
| `host_particle_store` | 104 C | run |
| `host_release_batch` | 152 C | release |
| `host_particle_readback` | 192 C | explicit particle output |
| `host_native_*_lanes` | 24 N L | preparation |
| `host_cached_analyses` | host budget of the cache | run |

The peak of a cohort is `run + max(construction + release, particle output)`. The two transients exclude
each other, because a readback first waits for the submitted steps. The peak of a batch adds the transients
of all its cohorts: `wgpu` frees them only after a submission and a poll. Loading the next analysis can
coincide with everything, unless the request states `with_preparation_between_steps()`. The device peak
is then the larger of the preparation and the transport phase. The batch loop of `m1-scale-run` always states it. [Lifetime of every label, proof,
counterexamples and effect](cohort-resource-lifetimes.md)

Staging counts against both budgets, because `wgpu` does not say which heap it uses. Canonical
snapshots and vertical geometry depend on the provider. The caller passes their size as
`HostMemory::declared_fixed_bytes`.

### Shared or replicated weather

`MeteorologyOwnership::SharedBracket` is valid only if all resident drivers are opened with
`ForwardTimeLoopDriver::new_on_context` on one `GpuContext` and adopt each bracket through one
`CanonicalMeteorologySlot`. `m1-scale-run` already does this for several drivers.
`ForwardTimeLoopDriver::new` opens its own context and needs `ReplicatedPerCohort`. Nothing else is
shared: every driver owns its scratch, ledger, records and PBL fields.

### What the reserve must cover

- Allocator blocks. `wgpu` 31 gives a buffer the size that the driver asks for, but takes device memory
  in blocks of 128 MiB and later 256 MiB. A buffer larger than the next block gets one of its own.
  Buffers of more than half a block cannot share one, so the rest of each block stays unused.
- Pipelines, descriptors, command buffers and the driver itself.
- Memory of other processes on the same device.

The planner has no default reserve. The value belongs to a measurement on the target device (#163).

## Supported runs

Deterministic forward advection is covered (`CohortRunFeatures::DETERMINISTIC`), and one cohort with
turbulence (`CohortRunFeatures::STANDARD`). Compaction, separated turbulence kernels, spatial sort,
dry and wet deposition, deposition probabilities and concentration output are refused by name.
`CohortRunFeatures::of_run` derives the features from the
configuration and the environment switches that the driver reads. `sampling_order` selects the cell index
order of the transport sampler. It is planned only for the stage B grid, and a plan with the other order does not
admit the run.

### One cohort with turbulence

The plan of a run with turbulence (#113 P7) has all rows of the deterministic plan for the same weather and the seven
`turbulence_*` rows: 84 C + 20 bytes for the lanes and an allowance of 1,024 bytes. The first step allocates them. The plan
counts them from the start, so a run that fits cannot fail there.

| Request | Answer |
| --- | --- |
| no `with_pbl_surface()` | refused: the grids at the analyses are the input of the turbulence. This request includes the tropopause, which a particle above the mixing height needs (#643) |
| no `with_air_density()` | refused: each particle needs its density pair (#625) |
| a population that needs a second cohort | refused with the limit, `CohortPlanError::SeveralCohorts` |
| `with_preparation_between_steps()` | refused: a single driver returns with its step in flight |
| cell index order | refused, as by the driver |

`CohortRun` still runs deterministic advection only. A plan with turbulence is no permission to run it in cohorts.
A step with [native weather alone](standard-runs.md) has no host fields. A caller that also passes a legacy bracket declares
its size in `HostMemory::declared_fixed_bytes`.

**The plan counts memory. It does not say that turbulence is scientifically complete.** The assumptions in the report say the same.

## Example: stage B of #466

121 x 81 columns, 137 model levels, one shared bracket. For 1,000,000 particles in one cohort:

| Estimate | Bytes |
| --- | ---: |
| Shared weather, including one analysis that loads | 113,931,472 |
| Cohort, resident | 327,495,060 |
| Cohort, peak in the release step | 616,043,916 |
| Batch peak, device | 729,975,388 |
| Batch peak, host, without snapshots and geometry | 561,549,088 |

Sizes of the single buffers equal the [recorded requests of #542](../fixtures/scale/native-uploads-542-v1/receipt.json)
for all 13 compared labels. The scratch sizes equal the 48, 32 and 24 bytes per particle of
[#548](benchmarks/transport-scratch-548-v1.md). The sampled peak in the receipt of #542 is 348 MiB
dedicated and 278 MiB shared, 626 MiB together. The estimate is 696 MiB. The two numbers are not the
same quantity: the sampler can miss a short maximum and sees allocator blocks, the estimate adds
phases that need not coincide, and the receipt is older than #548.

For 100,000,000 particles, a margin of 5 % per buffer, buffer limits of 2^31 - 1 bytes and an example
reserve of 20 %:

| Device budget | Capacity | Cohorts | Resident | Batches | Batch peak, bytes | Capacity limited by |
| ---: | ---: | ---: | ---: | ---: | ---: | --- |
| 2 GiB | 2,607,928 | 39 | 1 | 39 | 1,717,986,864 | device budget |
| 8 GiB | 10,995,680 | 10 | 1 | 10 | 6,871,947,264 | device budget |
| 24 GiB | 19,791,666 | 6 | 2 | 5 | 12,918,402,504 | binding of `particles` |

These rows are calculations. No such run has been executed. [Plans for the Europe workloads](benchmarks/memory-class-plans-664.md) (#664)
compare more memory classes, both device plans and the weather caches.

## Check against the driver

[`tests/cohort_plan_gpu.rs`](../tests/cohort_plan_gpu.rs) runs two production drivers on one context
with one shared bracket and compares the plan with the buffer memory that the device counts: during
the preparation, with and without native uploads, in the release step and when resident. The counted
bytes must fit the plan after accounting for the device's reported allocation granularity for storage
and staging buffers. On DX12 the test accounts for the individual control allocations listed as a
group in the inventory. It checks the adopted bracket's one-word qualification buffer separately
from both cohorts. The test still checks the 3 % lower bound against the raw plan estimate. This
accounting applies to the test's HAL counters. The planner uses the request sizes, caps and budgets
defined above.

For turbulence it runs one driver of each mode on the same weather, with 43,680 and 20,000 particles, through release,
warm and closing step. The difference between both drivers must be exactly the lanes, the permit and the verdict. The
next analysis is then prepared beside the driver.

Results in bytes. Allocated is what the device counts for one driver, its bracket not included. The rows at 93a1b59e have the
start wind (#757) and the density pair (#625), those at 86e00dc9 only the density pair, the older ones neither.

| Adapter, revision | Particles | Release step, plan / allocated | Resident, plan / allocated | More than without turbulence |
| --- | ---: | ---: | ---: | ---: |
| MX150, Vulkan, 582.42, 93a1b59e | 43,680 | 33,143,264 / 33,137,648 | 19,645,920 / 19,635,440 | 3,669,184 |
| MX150, Vulkan, 582.42, 93a1b59e | 20,000 | 16,604,208 / 16,598,592 | 9,926,704 / 9,916,224 | 1,680,064 |
| WARP, DX12, 93a1b59e | 43,680 | 33,143,264 / 35,848,192 | 19,645,920 / 20,185,088 | 3,932,160 |
| WARP, DX12, 93a1b59e | 20,000 | 16,604,208 / 19,660,800 | 9,926,704 / 10,682,368 | 1,966,080 |
| MX150, Vulkan, 582.42, 86e00dc9 | 43,680 | 32,094,928 / 32,089,008 | 18,597,584 / 18,587,104 | 2,620,848 |
| MX150, Vulkan, 582.42, 86e00dc9 | 20,000 | 16,124,192 / 16,118,272 | 9,446,688 / 9,436,208 | 1,200,048 |
| MX150, Vulkan, 582.42, 08a14723 | 43,680 | 31,745,488 / 31,739,280 | 18,248,144 / 18,237,664 | 2,271,408 |
| MX150, Vulkan, 582.42, 08a14723 | 20,000 | 15,964,192 / 15,957,984 | 9,286,688 / 9,276,208 | 1,040,048 |
| WARP, DX12, 499943d4 | 43,680 | 31,745,488 / 34,144,256 | 18,248,144 / 18,743,296 | 2,490,368 |
| WARP, DX12, 499943d4 | 20,000 | 15,964,192 / 18,677,760 | 9,286,688 / 9,961,472 | 1,245,184 |

The last column is allocated memory of the resident state. The driver requests 84 C + 32 bytes: 3,669,152 and 1,680,032. Before the
start wind it was 60 C + 16 bytes, before the density pair 52 C + 16 bytes. The MX150 rounds each buffer to 16 bytes, WARP to blocks of 64 KiB. This is why WARP
allocates more than the plan, within the rounding that the test accounts for. 499943d4 differs from 08a14723 only in a host test.

It does not cover the particle readback, the host estimate or the driver memory of a hardware device.

## Handoff to #577

The [cohort scheduler](cohort-scheduler.md) executes the plan. For each `batch(i)` it creates one driver
per `cohort(j)` with exactly the length of that range as capacity, runs the complete horizon, drops the
drivers and waits for the device before the next batch. All drivers of a batch share one bracket. The
Philox layout keeps the complete population ([logical identity](logical-particle-identity.md)).

If the run returns the final particles, the host also keeps 96 bytes per logical particle of all completed
cohorts. The plan does not contain them. Pass them in `HostMemory::declared_fixed_bytes`.

`MeteorologyResidency::with_weather_cache` adds the [weather cache](weather-cache.md#plan) of #572. A lookahead (#573)
raises `resident_analyses` or `loading_analyses`. The planner does not choose between more analyses and more cohorts.
On the host the [host plan](weather-host-plan.md) admits lookahead and host cache beside the partition of this planner.
