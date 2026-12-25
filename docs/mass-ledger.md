# Forward mass ledger v1

Issue #38 owns the inventory identity, transfer ownership and observation
boundaries for forward FLEXPART-GPU point releases. The scientific authority is
FLEXPART 11.2, revision `d511c8cf8877a7fd1e57c48308706d0930687a62`. The
[reference crosswalk](../fixtures/mass-ledger/reference-v2.json) records immutable
Git blob identities and line anchors. The [run schema](../schemas/mass-ledger-v1.schema.json)
and [Rust audit](../src/validation/mass_ledger.rs) implement the stable-species
evidence contract. The production driver admits the stable release and horizontal-exit subset described below.

## Reservoirs and transfers

All inventories and transfers are in kilograms of the configured species, bound
to the immutable #10 species slot order. The run-wide sum also uses kilograms.
Each boundary has a transfer record and the independently observed airborne
stock after each phase, per species. Named sink and injection totals accumulate
from run start. The airborne stock is a snapshot of live particles.

| Quantity | Owner and semantics |
| --- | --- |
| Requested | Nominal configured mass for the entire run. This is a source diagnostic outside the conservation sum. Unscheduled or unspawned mass stays outside injected inventory. |
| Injected | Cumulative mass actually assigned to spawned particles after the mass-unit conversion and represented particle split. Injection credits airborne by the same amount. The audit does not infer injection from requested mass. Release scheduling and duplicate spawn checks belong to the source producer because the reference can apply species-specific time corrections. |
| Airborne | Mass carried by live particles. Pure transport, mixing, settling and reflecting boundaries preserve each species mass. |
| Wet | Airborne debit from scavenging, credited at the wet-deposition phase. Use the unadjusted transfer before output-grid decay corrections. |
| Dry | Airborne debit from dry deposition, credited once after transport. Use the post-primary-decay contribution from the coupled branch when decay is supported, before output-grid correction. |
| Decayed | Cumulative mass consumed by an admitted radioactive-decay operation. Zero in the v1 executable stable envelope. |
| Horizontal exit | Remaining airborne mass when a trajectory terminates at the model boundary, before the post-transport dry/decay pass. |
| Model exit | Remaining airborne mass on post-physics retirement for maximum age or minimum remaining mass. Age only, minimum mass only, and both predicates are mutually exclusive accounting reasons. |

`injected = airborne + wet + dry + decayed + horizontal exits + model exits`

Ordinary forward model-top placement and ground reflection are transport
actions. They do not debit airborne mass. Leaving an output grid does not
constitute a model exit. A stopped slot transfers its full remaining airborne
stock before deactivation, compaction or reuse. FLEXPART's
`terminate_particle` clears liveness and records an end time
(`particle_mod.f90:357–381`). The ledger requires a named credit at that
boundary so retained bytes in a dead slot cannot be counted as airborne or
credited on reuse. The pin sets `minmassfrac=0` (`par_mod.f90:178`). In the
stable profile a minimum-mass retirement carries zero residual mass. Any
positive residual caused by underflow or scale loss fails validation.

## Clock and operator order

In this table, *t* is the current synchronization boundary, and the outgoing
interval advances from *t* to *t + |LSYNCTIME|*. The terminal boundary executes
through sampling. Its closure has no outgoing interval.

| Order at *t* | Pinned source and accounting boundary |
| --- | --- |
| 1. Wet deposition | `timemanager_mod.f90:213–245` reads meteorology and calls wet deposition at nonzero model time if particles exist. `wetdepo_mod.f90:100–145` visits the already alive cohort. Existing particles are debited using the full absolute sampling interval passed by the time manager. Newly released particles do not participate in this call. |
| 2. Release and forward convection | `timemanager_mod.f90:291–370`, ordinary `releaseparticles(itime)` branch, then enabled forward convection. `initialise_mod.f90:249–281` assigns the particle species mass and initializes mass conversion. The release producer owns the actual credit. |
| 3. Deposited output adjustment and sampling | `timemanager_mod.f90:372–418` applies the scheduled deposited-field decay at `loutnext` before `output_conc`. The sample observes the post-wet, post-release state and effects from the previous interval. `output_mod.f90:500–516` gates this sample and gives the averaging endpoints half weight. The time manager exits at the final boundary before starting transport. |
| 4. Transport and horizontal exits | `timemanager_mod.f90:480–541` advances trajectories and terminates model-boundary exits before the post-transport physics pass. `advance_mod.f90:279–284,639–646,857–895` distinguishes horizontal stops from ordinary forward top placement and builds dry probability during transport before ground reflection. |
| 5. Dry removal and airborne decay | `timemanager_mod.f90:562–596` works on survivors. With dry deposition, `drydepo_mod.f90:324–350` uses a coupled split after discounting both branches by the same full-sync decay factor. Without dry deposition it applies that factor to airborne mass alone. |
| 6. Model retirement and closure | `timemanager_mod.f90:598–617,636–661` tests maximum remaining mass fraction and maximum age, then terminates. Record the remaining mass once, then finalize the ledger boundary before compaction or slot reuse. |

The three model-retirement reasons in the record are consecutive accounting
entries after the combined retirement decision. They do not prescribe three
separate sweeps or change the underlying Fortran predicates.

For incoming airborne mass *A*, dry removal probability *p* and one-interval
survival factor *d*, the dry branch gives dry credit *A p d*, surviving airborne
*A (1 − p) d* and primary decay credit *A (1 − d)* in real arithmetic. Wet uses
the unadjusted credit before airborne decay of the remaining cohort. The pin
accumulates unadjusted `wetdeposit` and already-discounted `drydeposit` per
particle and separately adjusts the deposition passed to output grids.
`wetdepo_mod.f90:145–174`, `drydepo_mod.f90:342–350` and
`unc_mod.f90:200–251` use different time references for those projections.
The time manager and wet routine also differ in the strictness of their
`loutnext` comparisons for `ldeltat`. #39 owns the decision and oracle proof
for aging deposited physical stock, the conversion to the output reference
time and attribution of the corresponding decay credit. The projection can
increase a gridded deposit to express it at an earlier reference time. It
must never increase the physical ledger or debit airborne again.

## Validation and GPU ownership

- Input, observed, and stored masses must be finite and nonnegative. A transfer
  cannot exceed available stock. Checkpoints and skipped operators preserve mass
  exactly. Missing phases, unknown exit reasons, inactive slot reads as live
  stock, and negative or invalid arithmetic are fatal. A zero-mass source must
  contribute zero mass.
- Per phase the audit compares the observed airborne change with the
  independently reported transfer, using the transfer as the relative
  denominator. Unresolvable transfers fail validation. Per boundary, each
  species and the total must close relative to actual cumulative injection.
  The ceiling is the issue's `1e-4`, with zero absolute tolerance and exact
  comparison for zero reference, complete debit or no-op. No operator may put
  the residual in a sink, clamp a negative result, or renormalize masses to
  attain closure.
- The device producer owns exactly one debit/credit pair per active particle,
  species and phase. Snapshot and credit must originate independently of the
  closure equation. Physical ledger and gridding consumers use the same transfer
  payload, including species, event time and location where applicable. Aliases
  such as probabilities or gridded deposits cannot supply a missing credit.
- The production owner must keep the particle stock and pending ledger credits
  on the same device through dependent passes and release results of both only under
  the same eligibility decision. Per-particle **status**, distinct from mass, identifies
  unknown retirements, nonfinite/negative lanes and accumulation failures.
  Reject failed runs at validation/output boundaries before exposing usable
  scientific artifacts. A canonical reducer must fix association or provide a
  bounded representation and deterministic arbitration, using step, phase,
  particle slot and species slot to report a reproducible first fault. A host
  readback belongs at explicit validation/output, per the [GPU contract](GPU_CONTRACT.md).
  The Rust audit operates at that boundary and cannot certify device execution.

## Production crosswalk and handoffs

| Owner | Required handoff |
| --- | --- |
| #34 | Emit one wet debit and unadjusted credit before injecting the new cohort. Obtain rates for the pre-release particle state from the canonical producer. Carry event coordinates/time separately to the spatial consumer. FLEXPART zeros rest mass at or below `tiny(0.0)` after crediting the wet amount. Positive residual lost there requires its own oracle-backed attribution or a fail-closed envelope. |
| #37 | Preserve dry probability formation during the transport substeps. The survivor's dry credit and spatial input share a producer. Ground reflection and settling motion do not create credits in addition to dry removal. |
| #39 | Implement and verify the coupled airborne/dry split and deposited-stock lifetime under the pinned output clock. Preserve separate physical and projected ledgers. Daughter ingrowth, chemical loss, non-kg forward unit routes and backward receptor attribution are outside v1. |
| #41 | Read the validated air stock at the scheduled sample boundary and consume the deposition events plus explicit output clock and coverage. Reconcile output against the corresponding ledger window and domain coverage. Keep top-level and nested gridding projections from double counting the same transfer. |

### Stable production integration

The [forward coordinator](../src/simulation/timeloop/forward/timestep.rs) places a release in its
reserved slots, books its mass and advances the outgoing interval only before the
terminal boundary. The regional Petterssen
predictor and corrector produce an explicit horizontal stop before downstream
physics. The pin terminates a predictor exit before the second wind lookup.
The east edge is exclusive and the north edge is inclusive
(`advance_mod.f90:857–867`). The exit retains its remaining mass until the
device audit assigns it once, before optional compaction. Canonical periodic
longitude wraps using the canonical grid period. A polar crossing on that
route fails closed pending a transport proof for the reference polar action.

The [device ledger](../src/simulation/timeloop/forward/ledger.rs) validates the
release payload and the [state of every slot](#retired-slots-on-one-population) per particle and
species. It then checks phase and cumulative closure on
[exact mass sums](#exact-mass-sums) against the [booked transfers](#independent-inventory).

**A refused step ends the run (#511).** There is one particle population, and the step has already
changed it. The first failure is sticky across queued timesteps. It also raises the
[status of the run](GPU_CONTRACT.md#a-failed-forward-step-ends-the-run), so later steps release nothing
and end every trajectory. The cumulative reservoirs keep the values of the last accepted step, but no
interface returns them. The particle state of the last accepted step cannot be restored.

Finalization and the explicit `download_mass_ledger_step` and `download_mass_ledger_balance` APIs
observe the device verdict. Configured particle synchronization or the existing
optional compaction count are host checkpoints. The ordinary resident path
needs no ledger readback between timesteps and reserves new slots monotonically.

### Independent inventory

The balance has two sides, and neither may be derived from the other (#509).

| Side | Origin |
| --- | --- |
| Expected airborne stock | Booked injection minus credited exits, summed since the start of the run. |
| Observed airborne stock | Sum of the masses in live particle slots on the device, new in each step. |

**No observation is carried into a later step as an expected value.** The device state holds only the
booked transfers. The values of the last step that it also holds are for output, and no clause reads
them. The reported stock before a step is the observed closing stock of the step before. Until #509 the ledger stored the airborne sum of its own previous reduction and compared the next
reduction with it. An equal error of both cancelled.

*Injection credit.* The release producer books it on the host, from the admitted payload and before the
upload ([`book_release`](../src/simulation/timeloop/forward/ledger.rs)). The definition of the injected
mass is unchanged. The booking shares no code, memory or summation order with the device sums. The
device still checks that each released slot holds exactly the mass of its payload.

*Expected stock before the transport.* With one population, this stock is not observed. It is the booked
injection, including the release of this step, minus the exits credited in earlier steps.

*Exit debit.* The transport classifies a stopped particle. The audit credits the mass of each
classified slot once, in the same step. This sum comes from the same reduction as the stock, so on its
own it is not independent. The booked injection makes the error visible, as shown below.

| Clause per species | Allowed residual |
| --- | --- |
| Booked release = observed mass in the released slots | `1e-4` of the release |
| Credited exits = expected stock before the transport - observed closing stock | `1e-4` of the exits |
| Expected closing stock = observed closing stock | `1e-4` of the expected closing stock |
| Booked injection = observed stock + credited exits, since the start | `1e-4` of the injection |

The last clause also holds for the sum of all species. Clauses, tolerance, the exact rule for a zero
reference and the rejection codes are those of #38.

**The exit clause is stricter since #511.** Its reference, the transfer, and its tolerance are the same.
But it now compares with the booked stock instead of an observed one. So the complete difference between
observation and bookings counts, not only its change in this step. In a step without an exit, the
reference is zero and the stock must equal the bookings exactly. An error of all sums by 6.1e-5, which
#509 accepted, is therefore refused in the first step.

What this guarantees:

- **A correct step has the residual zero, after any number of steps.** Bookings and sums are exact
  integers, so no rounding accumulates.
- **A common error of the device sums does not cancel.** If every device sum is wrong by the same share
  *b*, the last clause has the residual *b* × injection, because stock and exits enter it with the same
  sign. More than `1e-4` is refused. The same holds if all sums lack the same particles. If only one step
  is affected, its release or exit clause refuses it.
- **Mass that is counted as an exit but stays airborne** leaves that sum unchanged. The slot check refuses
  it in the same step. Without the slot check, the expected stock would be too small in the next step.
- **Nothing is corrected.** A residual never becomes a transfer or a new expected value.

What it does not show:

- An error of an exit credit within the tolerance is accepted in that step. It stays in the balance, and
  the next step without an exit, at the latest the last boundary, refuses it.
- A wrong mass in the release payload is on both sides. The release producer owns that check.
- A closed balance is no proof that the transport ran
  ([rule](GPU_CONTRACT.md#failure-status-and-proof-of-execution)).

[Fault tests and the comparison with the previous ledger](benchmarks/mass-ledger-booking-509-v1.md).

### Retired slots on one population

Until #511 the audit compared each slot in three populations: before the release, before the transport
and after it. That found a lost particle without a tolerance. Now there is one population. The sums alone
would see a lost particle only in a step without an exit, or if its mass exceeds the tolerance. So
each slot must be valid on its own.

**Invariant.** *N* is the number of slots that releases have reserved so far. Each slot has one
retirement record. After every step:

| Slot | Live flag | Retirement record |
| --- | --- | --- |
| below *N*, airborne | set | empty |
| below *N*, retired | clear | step and reason of the retirement |
| from *N* on | clear | empty |

1. The transport writes the record, only for a live slot with an empty record. Nothing changes it later.
   Exception: a release into a used slot writes the reason 15, which no transport uses.
2. The exit credit of a step is the mass of exactly those slots whose record names this step.
3. A slot reserved by a release must be dead and have an empty record before the payload is written.
   Otherwise the slot keeps its content, and the audit refuses the step.
4. The stored mass of a retired slot stays unchanged. No later step reads it as stock or credit.

| Fault | Violated |
| --- | --- |
| A particle disappears without a classification | dead slot below *N* with an empty record |
| A retired particle becomes live again | live slot with a record |
| A live particle is credited as an exit | live slot with a record |
| An exit is credited twice | impossible after the first step: the record names one step |
| A release overwrites a used slot | rule 3 |

For every valid state before a step, this invariant accepts and refuses the same slot transitions as
the comparison of three populations. All combinations of the live flags, the record, the release and
the stop were enumerated in #509. Tests inject each fault into the driver
([slots](../src/gpu/meteorology/terminal_failure_tests.rs),
[bookings](../src/gpu/meteorology/mass_ledger_booking_tests.rs)).

**Form.** The [record](../src/gpu/retirement_records.rs) is `(step + 1) << 4 | reason`, and zero means
empty. The buffer belongs to the run. 28 bits hold 268,435,455 steps, and the driver refuses a longer
run. Compaction moves live particles to the front and frees the other slots. All records are therefore
emptied after the audit and before the next release. *N* is then the number of live particles.

**A changed mass in a live slot.** The record cannot show it. Two things exclude it:

- No transport or turbulence kernel assigns a mass word. A test reads the compiled form of each of these
  kernels and compares the written fields with a list.
- A wrong mass changes the closing stock. In a step without an exit, any difference is refused.

**A transport pass that did not run** leaves a live slot with an empty record, which is valid. The
[completion counters](GPU_CONTRACT.md#failure-status-and-proof-of-execution) show it (#530).

### Exact mass sums

The closure clauses compare a transfer with the difference of two inventories and allow `1e-4` of
the transfer. The required accuracy therefore follows from the transfer, not from the inventory.
At an inventory of 10,000 kg two neighbouring `f32` values are 9.8e-4 kg apart, but the exit of one
particle with 0.1 kg allows 1e-5 kg. No `f32` inventory can decide that step, not even a correctly
rounded one. Until #505 the ledger refused such correct steps
([measurements](benchmarks/mass-ledger-accuracy-505-v1.md)).

The ledger therefore adds the stored `f32` masses without rounding. A sum has 13 digits of 24 bits
in units of 2^-149 kg, the spacing of the smallest `f32`
([format](../src/shaders/exact_mass_sum.wgsl)). Integer addition has no preferred order, so the
result does not depend on lanes, workgroups or adapters.

| Pass | Work |
| --- | --- |
| [Partial sums](../src/shaders/forward_mass_partial.wgsl) | One workgroup checks 256 slots and adds their masses. It also keeps the lowest rejected slot. |
| [Combined sums](../src/shaders/forward_mass_combine.wgsl) | Each tree level adds up to 256 partial sums, so no digit can overflow. |
| [Closure](../src/shaders/forward_mass_ledger.wgsl) | One invocation compares the totals with the booked transfers. |

The clauses, the comparison `|residual| <= 1e-4 * transfer` and the exact rule for a zero transfer
are the same as before. The difference is formed exactly, and only the finished residual and its
allowance are rounded to `f32`. The booked transfers are exact too, so nothing accumulates over a run.
The host reads the digits and converts them to `f64`.

Two consequences for a reader of the ledger:

- A correct step has the residual zero. The tolerance now covers only a fault of the reduction or of
  a credit, and does not hide rounding.
- A small transfer into a large inventory is a valid step. The earlier device test expected a
  refusal of 1 kg released into 1e8 kg, because `f32` could not resolve it. The step is now accepted
  with an inventory of exactly 100,000,001 kg.

### Remaining production handoffs

- Wet loss needs #34's canonical pre-release producer and mass credit.
- Dry loss needs #37's transport-substep probability and survivor mass credit.
- Radioactive species need #39's coupled dry/primary split and deposited-stock
  lifetime. The stable v1 decay reservoir stays zero.
- Model retirement still needs production age and minimum-mass event ownership,
  including the combined reason and attribution of positive underflow residuals.
- The sample mass is available through the ledger before the outgoing interval.
  #41 owns consuming the corresponding particle and deposition state at that clock.
- A standard production run artifact collecting every v1 observation and the
  complete loss-enabled run matrix remain open. The explicit step API supplies
  v1 observations and the device test serializes complete stable replay records.

The canonical driver rejects requests for unavailable loss operators before
release. Its legacy diagnostic route continues to run the existing
caller-forced operators for their own diagnostics. The wet, dry and mixed
analytical fixtures retain the original proof for their accounting semantics.
Their production replay requires the above handoffs.

## Reproduce

Run `cargo test --test mass_ledger` for injection-only, wet-only, dry-only,
exit-only and coupled two-species analytical records plus invalid inputs. Run
`python scripts/check_mass_ledger_reference.py --checkout <pristine-flexpart>`
to check the frozen anchors directly against the Git object at the pin. The
source check establishes source identity, while the Rust tests establish the
analytical accounting behavior. Real-device production acceptance separately
requires operator-produced credits, per-species/total closure across timesteps,
and adapter and input evidence from the actual driver.

The focused device check is
`cargo test --lib test_forward_mass_ledger_production -- --nocapture --test-threads=1`.
It requires a WGSL adapter and writes
`target/ci-gate/forward-mass-ledger/report.json`. It replays the injection and
horizontal-exit fixtures through the production driver, exercises multiple
resident two-species intervals and checks that corrupted device transitions end the run. The same command runs the accuracy cases with 100,000 particles. They write
`scale-*.json` next to that report. The [booking tests](../src/gpu/meteorology/mass_ledger_booking_tests.rs)
write `systematic-*.json`, `bookings-*.json`, `entries-*.json` and `long-run.json`. The cases with 1,000,000 particles need a hardware adapter:
`FLEXPART_GPU_LEDGER_PARTICLES=1000000 cargo test --lib test_forward_mass_ledger_production -- --nocapture --test-threads=1`.
