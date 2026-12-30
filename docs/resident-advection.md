# Canonical production advection (#112 / #197)

The default `ForwardTimeLoopDriver::run_timestep` and
`BackwardTimeLoopDriver::run_timestep` require `MetTimeBracket::canonical`.
Prepare that owner through the shared-vector driver preparation method and retained
`CanonicalMeteorologySlot`, clone the returned resource Arc, drop the temporary
driver borrow, and lend the owner to the timestep. The source retains #184 U/V, #188 corrected interface W, the run-owned shared
AGL target and their exact #190/#30 identities. No source is reconstructed
from legacy wind fields. The canonical grid must match the particle coordinate
grid. Current and signed advanced times must both satisfy #89 coverage.

## Production sequence and atomicity

Both actual driver encoders use `gpu::advection_resident`:

`qualification of the prepared sources, once per bracket -> scientific particles -> current #171 queries -> one U/V/W sample pass ->
private boundary-adjusted predictor queries -> advanced-time U/V/W sample pass -> corrected
particles -> status eligibility -> existing downstream physics -> mass audit (forward) -> compaction`.

The forward driver corrects its one particle population in place, and a failed step ends the run (#511,
[contract](GPU_CONTRACT.md#a-failed-forward-step-ends-the-run)). The backward driver copies the particles
first, works on the copy and publishes it with a guarded commit.

All queries, values, coordinates and Petterssen arithmetic remain on-device.
Predictors read scientific particles without mutating them. Signed cells and
fractions are displaced separately; height remains metres AGL. Every stored
fraction is in `[0, 1)`: one that rounds to 1.0 is the start of the next cell
(#538, `split_local` in both kernels). Horizontal
velocity includes the existing turbulent U/V in both stages; W remains the
mean vertical wind, with the existing Langevin vertical transport downstream.
Backward advection uses negative dt; backward turbulence/deposition/decay retain
the existing positive magnitude. Existing operator order and owning submission
are preserved. The consumer shaders perform no field interpolation.

One kernel, [`shared_height_wind_sample.wgsl`](../src/shaders/shared_height_wind_sample.wgsl),
samples U, V and W of one stage (#471). It finds the two bracketing levels once per
particle and reads only those, as `interpol_wind_meter` of FLEXPART 11.2 does. The
expressions are those of #87/#88/#89, and a device test requires the bits of the scalar
#171 route. The only sampling scratch is the 32-byte query lane of each particle; it does
not depend on the number of levels. See the [analysis and measurements](benchmarks/transport-sampling-471.md).

The kernel writes the values of each component into its own region of a buffer that the steps of a forward run reuse (#548), and the
status into its own region of a buffer that belongs to the run. The fatal words of the status are
never cleared (#510): no later stage and no later step can erase a failure. A clean status does not
show that a pass ran ([contract](GPU_CONTRACT.md#failure-status-and-proof-of-execution)). The first step of an adopted bracket scans every column and level of both analyses
once ([kernel](../src/shaders/shared_height_wind_qualification.wgsl), #476). The scan counts the
proven columns in a device buffer that belongs to this bracket, and every step compares that
count with the complete number. A verdict that was never written, an incomplete one and a failed
column all give a smaller count, so the step is rejected, also for a failure outside every
stencil. The host only decides whether a scan is encoded again, never whether a source is valid.
A preparation that is submitted after the first step of its bracket leaves the bracket rejected.
See the [measurements](benchmarks/wind-qualification-476-v1.md).

### Cell index order (#618)

`ForwardTimeLoopConfig::transport_sampling_order` tells the driver in which order the sampler visits the slots. The declared runner
[decides it](#which-run-has-it); every other caller has the direct order, one slot after the other. With `CellIndex`, three kernels build
a permutation of all slots in every step: count the slots of each grid cell, form the prefix sums, write the slot numbers. The predictor and
the corrector sample use this order. They read and publish by the original slot, so no particle moves and no
result depends on the order. All passes are in the encoder of the step, without a submission, wait or readback
between them. The [indexed entry point](../src/shaders/shared_height_wind_sample_indexed.wgsl) shares the module
of the direct sampler, so there is one implementation of the sample.

- **Admission.** Only deterministic forward transport of one release on the stage B grid (121 x 81 columns, 138
  heights, steps of 900 s), with at most 1,000,000 particles and 96 intervals, because equal results are proven there.
  [`sampling_order.rs`](../src/simulation/timeloop/sampling_order.rs) owns the list. A driver or plan with the order outside of it is refused
  by name before a device is opened, the heights before the first step is encoded. There is no fallback to the direct order.
- **Failure and proof of execution.** The histogram and the scatter count their slots on the device. The indexed
  sampler compares both numbers with the capacity and raises the fatal words of its stage if they differ. So a
  missing pass or workgroup, or the order of an earlier step, rejects the run. Nothing is repeated with the direct order.
- **Memory.** The driver owns 4 bytes per slot and about 40 KB, which the [plan](cohort-planning.md#resources) lists.
  The sampler needs 12 storage bindings instead of 11.

#### Which run has it

A [declared simulation](dataset-simulations.md) has no key for the order. `plan_with_order` of the runner decides once, before any allocation:

1. Plan the run with the direct order. This fixes the partition.
2. Compare the facts of the run with the [measured run](benchmarks/cell-index-order-618.md#result-on-the-consolidated-program), `TransportRunFacts` in the same file.
3. If all agree, plan again with the buffers of the order. If the run still has one cohort, it has the cell index order. Otherwise it is direct.

| Fact | Qualified value |
| --- | --- |
| Adapter | GeForce MX150 by its PCI vendor and device, Vulkan |
| Grid, heights, step | stage B, 138, 900 s |
| Population, intervals | 1,000,000 and 96 |
| Release | uniform box, 9.5 W to 19.5 E, 40.5 N to 59.5 N, 50 to 9000 m above ground, all at the start |
| Partition | one cohort |

- **Equalities, no thresholds.** The gain falls with the number of living particles and turns into a loss in the last weather bracket. It is not known where the limit is for another population, period or
  release, so none is assumed. **Everything else is direct**, also Europe, a point release and other adapters. That is why the direct order stays.
- **Several batches are direct.** The transport was 14.6 % faster in three batches too, but the process only 4.5 %, below the registered 5 %.
- **Not a condition:** sampling seed, mass, and the weather itself. No result depends on the order. Another weather can change the gain. The driver version is not a condition either; it is 582.42 in the evidence.
- `plan.json` and the receipt have the effective order and the first condition that was not met.

The verdict lasts because only the preparation writes these buffers. The public accessors `u()`,
`v()`, `w()`, `status()` and `heights()` lend raw handles that a caller could bind for writing.
After such a loan the bracket is scanned in every step again. Use `read_winds`, `read_wind`,
`read_status` and `read_heights` to inspect prepared values without this cost. A lane reports
a nonfinite corner (reason 8) only for the two levels that it reads. After all samples and corrected
arithmetic finish across all workgroups, a separate eligibility pass makes every lane inactive on any
fatal status. Downstream particle physics therefore receives no eligible state
from a failed step. In the backward driver the final guarded raw-word publication then leaves *every*
original particle byte untouched, including inactive tails and padding. The forward driver restores
nothing: its population has no live particle, and no interface returns it.
A failed compacted state is never accepted by the host count consumer. The failure also refuses every later step of the run,
without a host readback. A retry needs a new driver.

Forward status is observed at the previous-step synchronization before another
release or sort can mutate particles, and at explicit
per-step/output/finalization host checkpoints. Backward checks it before particle
readback/source attribution. Deferred forward output checks status before output
acceptance. No particle query or sampled wind travels GPU -> CPU -> GPU.

## Migration inventory

| Call path / fields | Source and disposition | Owner / limits |
| --- | --- | --- |
| Forward `run_timestep` -> `submit_operators`, fused and validation modes, with/without compaction: U/V/W | **Migrated** to #190 complete prepared-vector owners and resident Petterssen; no production dual-wind upload | #197; complete same-source/same-target prepared U/V/W only |
| Backward `run_timestep`: U/V/W | **Migrated**, negative advection dt; required real-driver evidence | #112; existing backward source-attribution checkpoint |
| Default `run_to_end` in either driver | **Migrated** through the canonical timestep; inclusive last step also requires advanced-time coverage | #112 / #89 |
| `etex-run` real-file production caller | **Blocked**: legacy inputs supply no validated canonical bracket; default API rejects explicitly | #32; no legacy fallback |
| `run_legacy_diagnostic_timestep` / `run_legacy_diagnostic_to_end`, existing synthetic corpus/ETEX scaffold, Fortran diagnostics and timestep benchmarks | **Diagnostic only**, explicitly named APIs retaining buffer/texture dual-wind behavior; canonical owners are rejected | #117 owns broader cleanup; these checks are not migrated production evidence |
| Standalone `gpu::advection` single/dual buffer/texture helpers | **Not applicable** to migrated drivers; retained standalone diagnostics | #117; no calls from canonical operator branch |
| PBL, deposition and convection meteorology consumers | **Not migrated** by this change; their existing operators/forcing remain | #113–#115 |

The default API cannot execute a legacy-only bracket successfully. Explicit
legacy diagnostics cannot accept canonical fields. Host-query `prepare_sample`
is absent from canonical transport. Legacy wind in a canonical `MetTimeBracket`
is ignored by advection; its existing surface fields remain the PBL input.


## Deterministic forward mode v1 (#273)

Select `ForwardTimeLoopMode::DeterministicAdvectionOnly` with
`ForwardTimeLoopDriver::new_with_mode`. Supply one canonical `ReleaseSpec`,
one stable passive gas, and its matching run-owned `TransportSettlingConfig`.
Set `collect_deposition_probabilities_each_step` to false. Host spatial sorting
and the legacy diagnostic timestep are rejected. The ordinary `new` constructor
selects `Standard` and uses the existing forward configuration defaults.

Prepare the #190 owners with `prepare_canonical_meteorology` and keep the
`CanonicalMeteorologySlot` across source changes. Pass the borrowed
`CanonicalMeteorologyResources` directly to `run_timestep`:

```rust,ignore
let prepared = driver.prepare_canonical_meteorology(bracket, &mut slot)?;
let meteorology = std::sync::Arc::clone(prepared.resources());
drop(prepared);
driver.run_timestep(meteorology.as_ref(), &ForwardStepForcing::default()).await?;
```

The canonical-only input needs no legacy wind or PBL surfaces. Current and
predicted times come from the canonical bracket under #89. The preceding
snippet uses the empty one-species per-step forcing shape. A wrong species
count, missing forcing lane, nonzero or nonfinite density gradient or decay
value, per-particle or nonzero deposition forcing, and an explicit settling
request all fail preflight. Prepared interfaces, context, grid, run target,
and time coverage use the canonical validation paths. Missing normalized W
cannot be replaced by a center-W diagnostic or a default.

| Operator or lifecycle step | Standard forward | Deterministic forward |
| --- | --- | --- |
| Source staging | Canonical schedule and deterministic stratified release; legacy diagnostics have their own upload path | Same canonical schedule, represented kg, species and source identity; exactly one source |
| Surface/PBL diagnostics | Surface preparation plus GPU PBL dispatch; explicit CPU PBL diagnostic override exists | Surface interpolation, PBL preparation/upload and PBL dispatch are disabled |
| Petterssen | Current U/V/W → boundary-adjusted predictor queries → advanced U/V/W → corrected GPU update | Same two sample passes and the same GPU operators |
| Transport boundaries | Regional horizontal exit, lower AGL bound and the shared-height upper action at predictor and corrector; atomic sample guard | Same transport and status actions. The terminal boundary only places a due release and audits |
| Hanna/Langevin/other stochastic movement | Fused Hanna/Langevin, or separate Hanna then Langevin in validation mode. The same Langevin path owns PBL reflection and random draws | All such dispatches disabled in both configurations. Fresh canonical releases have zero turbulent velocity, which stays zero, and the Philox counter does not advance |
| Standalone CBL, convection, separate RNG operators | Standalone GPU APIs, with no call or process selector in this forward driver | Unavailable. The mode cannot represent a request for those operators |
| Dry deposition → wet deposition → radioactive decay | Conditional encoders are reachable in the legacy diagnostic path. Production rejects active loss forcing or species under the stable ledger contract | Process encoders are disabled by mode, and the driver owns no deposition buffers, pipelines or host scratch. Active forcing, an incompatible carrier/species, and deposition output requests are rejected |
| Sedimentation and sticky particle stop | The carrier route preserves the original derived flag for supported zero-velocity gas. Positive-density settling velocity is unsupported. Sticky backward settling-top stop is outside forward; regional horizontal exits are still scientific terminations | Same stable gas and horizontal exit contract; explicit settling override and aerosol carrier rejected |
| Ledger, compaction | Production audits represented releases, live mass and explicit exits on device, then optionally compacts | Same. An unsupported loss or retirement ends the run |
| Output | Configured particle sync, diagnostic deposition probabilities and explicit concentration gridding | Existing optional particle sync and explicit gridding. Deposition probabilities are unavailable. Optional compaction retains its existing count readback |

On a transport step, the release into its reserved slots precedes resident Petterssen.
The mode then audits mass and exits and optionally compacts
through the existing step encoder and queue submission. A refused step ends the run.
A deferred failure is surfaced at the
existing observation or finalization boundary. No intermediate wind, query or
particle readback is needed to continue the scientific operators. Driver
construction still allocates the existing GPU resources.

Set `x_displacement_scaling` to
`ForwardXDisplacementScaling::StageLocalLatitude` to apply the original
regional `update_xy` X metric at each stage's own latitude (#286). The
selection requires canonical sources and a non-periodic lon/lat grid inside the
poles. The standard mode admits it too and converts the turbulent displacement
with it ([#743](research/turbulent-x-scaling-743.md)). The legacy diagnostic route refuses it. The [#286 report](https://github.com/Grodahn/flexpart-gpu/blob/9634d1b08de0d4544953db4d21bc9520ac7339a1/docs/research/m1-petterssen-x-286.md) gives the
resident predictor handoff and the failure contract; the
[11.2 rebaseline](research/m1-rebaseline-11.2-325.md) gives the original comparison. The default keeps the run-owned fixed X scale.

The issue-owned test exercises the actual forward entry with time-varying
synthetic U, nonzero V and normalized upward W. It observes an adjusted
predictor, the corrected trajectory, horizontal exit, a nontrivial inactive
tail, the terminal boundary, and a fatal predicted-W query. The test records the
executed encoder call sites, six sample statuses and current/predicted results.
Two fresh runs must match in scientific output and ledger values. The test also
asserts preflight rejection of incompatible forcing, species, sources and
meteorological inputs.

Run the existing required software-WGSL production suite or the focused test.
On a hardware runner set `FLEXPART_273_REQUIRE_HARDWARE=1` and select the locally
supported wgpu backend. Adapter acquisition and classification must succeed.

```text
cargo test --lib deterministic_forward -- --nocapture --test-threads=1
```

The focused test retains its versioned `deterministic-forward-273-*.json`
inputs and per-configuration evidence under
`target/ci-gate/resident-advection-production/`. This test covers operator
selection and regression on a canonical synthetic source. #270 owns real ERA5
provider integration. The paired real-data verdict against the pinned FLEXPART
11.2 is in the [M1 acceptance](research/m1-acceptance-263.md) (#263).

## Supported boundary and unresolved inputs

Transport retains existing horizontal and lower-AGL handling. The run-owned
`SharedHeightTransportBoundary` retains #184's target; predictor/corrector shaders
read its device endpoint and status directly. `nxmax` is the validated regional
mother-grid `nxfield`. At `z >= top`, ordinary particles receive the original f32
`top - 100*(nxmax/3.e5)` placement. Correction adds half the wind difference to the
already adjusted predictor; a second upper action follows. Native tops can differ
across columns and times after complete #190 preparation. A nonfinite endpoint or
an f32 margin unable to place strictly below it fails the whole step.

The finite proof and reproduction commands are in [transport-top adoption](transport-top.md).
The real-driver test records the private **advection-stage** result before the
unchanged downstream turbulence; it does not claim whole-timestep trajectory parity.
Canonical production requires explicit run-owned species/carrier options; missing
ownership fails before release. The original flag is derived once from the
normalized release inventory, independently of velocity. Enabled gas carriers
(density <= 0) use the zero-velocity route. Positive-density velocity production
remains rejected pending #35/#37. The compatibility per-step settling request
continues to reject instead of overriding the derived run flag.

## Settling stop ownership (#214)

The [original #203 lifecycle](research/settling-stop-203.md) is integrated through
both real Petterssen drivers. [Transport-top details](transport-top.md#settling-stop-integration-214)
document the exact supported envelope, original flag derivation, receptor bindings
and evidence. A step-private GPU word carries OR-only predictor bit 0 and
corrector bit 1. The backward inclusive predicate retains height and permits
correction, including inward correction after a predictor stop. Forward never
acquires this stop rule. The guard clears `FLAG_ACTIVE` before downstream physics;
the backward commit publishes corrected state and unchanged mass on success only. Persistence
across timesteps is in the inactive particle, while every new backward step clears its
private stop words. A forward run keeps them as
[retirement records](mass-ledger.md#retired-slots-on-one-population). Source collections exclude stopped
particles. A fatal backward query
blocks publication of the complete batch, including stopped peers and tail bytes.
No particle ABI, resident query or raw-word commit layout changes.

Production requires the complete typed vector; the older #173 center-W handoff
is diagnostic-only. Unready target/U/V/W dependencies reject the entire vector,
including faults outside the current stencil. PBL/deposition/convection and
operational provider decoding retain their existing owners. No tolerances or
oracle definitions change, and no full FLEXPART parity is claimed.

## Verification and retained evidence

`cargo test --lib gpu::meteorology::advection_production_tests -- --nocapture --test-threads=1`
requires actual WGSL execution through both real production drivers. It covers
constant/spatially varying U, distinct positions/times, signed backward motion,
active prefixes 1/3/130, predictor-only V/W and initial-U query-lane corruption,
cross-workgroup rejection of the whole step with one failing lane among otherwise valid
lanes, nontrivial inactive tails, interior-time
forward sampling, deferred failure rejection before a subsequent release/output,
and admission of differing native member heights. Deliberately
contradictory legacy wind proves it is not sampled by the canonical branch.
Run it separately with `FLEXPART_GPU_VALIDATION=1` and
`FLEXPART_GPU_COMPACTION=1`; CI retains all configurations. The atomicity test runs 18
regular scenarios (the nine forward ones in those two configurations), or all 48 with `FLEXPART_GPU_EXHAUSTIVE_TESTS=1`
([scope and commands](ci-gates.md#8-regular-and-exhaustive-test-scope)).

`target/ci-gate/resident-advection-production/` retains exact canonical/native
input encodings and derived runtimes, source hashes, adapter identity,
field/time/geometry metadata, final device-written stage queries/sampled values,
all status words, shader hashes and the candidate revision. Query/value downloads
are test-only final evidence after the owning production submission, never inputs
to the transport calculation. Existing #87/#88/#89 oracle gates and #173/#171
integration tests remain authoritative for the reused sampler. New displacement
checks are analytical production integration evidence, using the existing #88
finite comparison policy at unit timestep/scale. The [#197 genuine replay and preparation failure matrix](shared-advection.md)
adds complete-vector production proof and both software/hardware evidence.
The existing paired ADV-ANA-001
runner retains its legacy diagnostic candidate and
`DIAGNOSTIC_NO_PARITY_VERDICT`; it does not establish canonical production parity.
