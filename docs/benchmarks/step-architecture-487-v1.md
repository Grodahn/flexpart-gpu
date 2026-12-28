# Step architecture of the forward path (#487)

Analysis of 2026-12-24 for #487: which intra-step safety mechanisms of the forward production
step are necessary, which follow from program structure instead, and what the current structure
costs. Measured on one laptop with the probe `src/bin/step-architecture-probe.rs`, outside the
production path, at revision `564aedf2dd7f51fa249394203608de3a40214aa2`.

**This document changes no production code and no scientific contract.** It is the evidence and
the recommendation for the decisions #487 asks for. Every productive change named here needs an
explicit architecture decision and release by the maintainer. Nothing here is a parity claim, an
operational guarantee or a new scientific acceptance. The historical M1 acceptance and every
registered evidence record stay unchanged.

The scientific reference is the pinned FLEXPART 11.2 at
`d511c8cf8877a7fd1e57c48308706d0930687a62`; every citation below was read from that commit.

## 1. What the step does today

One accepted forward step of `ForwardTimeLoopDriver` encodes, in one command buffer and one
submission ([operators.rs:80-200](../../src/simulation/timeloop/forward/operators.rs)):

1. clear the six-stage transport status, `6 * (capacity + 1) + 1` words, and the stop words,
   `capacity` words ([advection_resident.rs:533-534](../../src/gpu/advection_resident.rs));
2. copy the complete accepted population into the release snapshot, unconditionally, before any
   release payload exists ([ledger.rs:154-160](../../src/simulation/timeloop/forward/ledger.rs));
3. copy the release snapshot into the transport snapshot;
4. sample, predict, correct and guard the transport, writing whole particle records into the
   transport snapshot ([advection_corrector.wgsl](https://github.com/Grodahn/flexpart-gpu/blob/564aedf2dd7f51fa249394203608de3a40214aa2/src/shaders/advection_corrector.wgsl));
5. audit the mass over three populations in one workgroup of 64 invocations
   ([forward_mass_ledger.wgsl][campaign-ledger]);
6. publish by copying the transport snapshot back into the accepted population, 24 words per
   invocation ([forward_mass_commit.wgsl][campaign-publication]).

So a step writes every particle record four times: two device copies, the transport write and the
publication. The verdict that gates the publication is read on the device from the sticky ledger
status; the host reads it only when profiling, compaction, store synchronisation or deposition
probabilities are active ([timestep.rs:404-413](../../src/simulation/timeloop/forward/timestep.rs)),
so the transaction already costs no mandatory host wait per step.

## 2. What FLEXPART 11.2 does

| Question | Original 11.2 | Evidence |
| --- | --- | --- |
| Full particle state saved before a step? | No. Particle state is mutated in place. | `advance_mod.f90:279-299`, `update_xy` |
| Per-step rollback? | None. A step cannot be undone. | no restore path in `advance_mod.f90` |
| Algorithmic intermediates? | Only the previous wind components of the Petterssen corrector. | `advance_mod.f90:692-702` |
| Mass audit during the calculation? | Not in point-release runs. The population sum is taken only for domain-filling runs with LCM output. | `timemanager_mod.f90:724` |
| How is mass accounted? | Explicit debit and credit at the place of the transfer. | `drydepo_mod.f90:324-352`, `wetdepo_mod.f90:138-161` |
| Index safety? | Grid indices are clamped, not checked afterwards. | `interpol_mod.f90:144-149` |
| Bounds checking in the released build? | No. The array-bounds and trap flags are in the commented `DBGFLAGS`. | `makefile` |
| Identity integrity? | The only runtime integrity aborts are slot reuse checks. | `particle_mod.f90:232`, `particle_mod.f90:333` |
| Termination of a trajectory? | Flagged in the parallel loop, executed after it. | `timemanager_mod.f90:518,536`, `particle_mod.f90:360-384` |
| NaN in the turbulent velocity? | An ordinary numerical event: re-initialised and counted. | `turbulence_mod.f90:111-131` |
| What is fatal? | Missing meteorology, failed allocation, convection reaching the top level, a failed Richardson computation. The whole run stops. | `timemanager_mod.f90:217-218`, `getfields_mod.f90:152-154,325`, `conv_mod.f90:2019`, `unc_mod.f90:66,72` |
| Recovery? | Interval checkpoints with three rotating files, no per-step state. | `restart_mod.f90:45-47,339` |
| Output on a fatal stop? | Written incrementally; a stop leaves partial files with no invalidation marker. | `output_mod.f90:508-513` |

The original therefore buys its correctness from program structure and operator order, and not
from repeated verification: no copy of the population, no rollback, no per-step balance, no index
checks after the fact. Its only transactional element is the deferred termination inside one
timestep, and its only recovery is a coarse checkpoint.

## 3. Measured cost of the current structure

The probe measures one warm step of five structures. The audit and the publication of the
transactional variants are the production shaders, included verbatim, so their cost is the
production cost; the transport is a stand-in with identical arithmetic in every variant. Device
time in milliseconds, median over three independent processes of the median of eleven warm steps
each, NVIDIA GeForce MX150, Vulkan, driver 582.42.

| Variant | What it is | 100,000 | 1,000,000 |
| --- | --- | ---: | ---: |
| A | current production structure | 9.94 | 67.16 |
| A′ | A with a coalesced publication | 6.65 | 50.33 |
| D | A with a hierarchical audit reduction | 8.66 | 53.08 |
| B | no rollback: in-place transport, two parallel stock observations | 2.56 | 18.63 |
| C | no rollback, fused exit credit, selective writes, sticky status | 0.67 | 5.66 |

Each neighbouring pair differs by one mechanism:

| Change | Isolates | Saved at 100,000 | Saved at 1,000,000 |
| --- | --- | ---: | ---: |
| A → A′ | the shape of the publication kernel | 3.29 ms (1.50×) | 16.83 ms (1.33×) |
| A → D | the shape of the audit reduction | 1.29 ms (1.15×) | 14.08 ms (1.27×) |
| D → B | the two snapshot copies and the publication | 6.10 ms (3.39×) | 34.46 ms (2.85×) |
| B → C | fused credit, selective write, sticky status | 1.89 ms (3.83×) | 12.97 ms (3.29×) |
| A → C | the complete step architecture | 9.28 ms (14.89×) | 61.51 ms (11.87×) |

Per pass at 1,000,000 particles: the two copies 9.13 ms, the publication 21.93 ms against 5.13 ms
coalesced, the audit 16.84 ms against 3.33 ms for the two hierarchical reductions, the status and
stop clears 0.66 ms against 0.09 ms for the stop words alone. The transport write itself costs
18.62 ms as a paired full-record write, 14.60 ms in place, and 3.86 ms when it writes only the
seven words it owns and credits its own exits.

These pass times agree with the published baseline of the production path
([integrated-transport-v1](integrated-transport-v1.md)) within 2 %: audit 16.84 against 16.7 ms,
publication 21.93 against 21.6 ms, copies 9.13 against 9.8 ms at 1,000,000 particles, and 1.68
against 1.7 ms, 3.85 against 3.9 ms, 0.92 against 1.0 ms at 100,000. The savings of the ladder are
therefore savings of the production step, not of a toy.

Memory, same adapter, 1,000,000 particles:

| | A | C |
| --- | ---: | ---: |
| device bytes of the step's own resources | 301.4 MiB | 118.3 MiB |
| sampled GPU dedicated peak of the process | 352 MiB | not sampled |
| peak host working set | 890.7 MB | 602.2 MB |
| peak host commit | 1255.5 MB | 775.3 MB |
| full-population device copies per step | 2 | 0 |
| complete record writes per particle and step | 4 | 7/24 |

The device bytes are exact allocation sizes; the difference of 183 MiB is the two snapshot
populations. The GPU counters are sampled, and the terminal process ends before the sampler
produces a line, so only the host peaks are a measured pair.

## 4. Scientific equivalence and fault behaviour

- **Particles.** At both population sizes every variant computes a bit-identical accepted
  population: 0 differing words out of 2.4 million and 24 million. The deterministic path is
  unchanged by any of the structures.
- **Faults.** Six injected faults were applied to every variant at a share the current audit
  accepts: a fatal transport status word, a negative mass in a live slot, a mass that is not a
  number, a cleared exit classification, a live slot marked as retired, and a live particle that
  disappears without a classification. In 30 of 30 cases the step was refused and nothing was
  published, for the transaction and for the terminal structures alike. The verdict of the same
  configuration without a fault is recorded next to each row, so a refusal is only counted as
  detection where the clean step is accepted.
- **What the terminal structures give up.** A transaction leaves the accepted population
  untouched when it refuses; a terminal step has already mutated it. That is the explicit trade
  of #487: the last valid full particle state is not reconstructable, the simulation is invalid,
  and no successful scientific result may be published from it.
- **What no structure detects.** Two faults are accepted by every variant, with no device error.
  A store far outside the particle buffer is discarded by WGSL robust access and leaves no trace,
  so no retroactive particle scan can find it; out-of-range access must be excluded by
  construction. A transport pass that is never dispatched is accepted by every balance, because a
  step that computes nothing conserves mass exactly and leaves every status word zero: all seven
  words of the transport status are failure flags, so a dispatch that did not run is
  indistinguishable from one that succeeded. **No mass audit is evidence that the transport ran.**
  Device execution has to be proven the way `docs/GPU_CONTRACT.md` requires it, by timestamps or
  pipeline statistics, not by a conserved balance.
- **Where a stock reconciliation alone is weaker than the audit.** The lost particle is detected by
  the three-population transition check of the audit without any tolerance, while a pure stock
  reconciliation sees it only if the lost mass exceeds `1e-4` of the credited transfer. The
  prototype therefore carries a per-slot rule that works on one population: a slot that holds mass
  and is not alive must carry the classification that retired it. With that rule every variant
  detects the lost particle per slot and without a tolerance. The rule is exact as long as the stop
  word covers the step that retired the slot; in production, where the stop words are cleared
  every step, it needs either a step-tagged stop word that survives the step or an explicit debit
  that zeroes the mass of a retired slot. That choice belongs to the #38 contract and is named in
  section 8.

## 5. The balance tests are the real finding

> #505 has closed this finding with exact sums ([report](mass-ledger-accuracy-505-v1.md)). This
> section describes the [audit at the campaign revision][campaign-ledger]. The later
> [frozen copy](https://github.com/Grodahn/flexpart-gpu/blob/0b7e9550815c36ca9c6f58966bb6e3cb1f755052/src/bin/step-architecture-probe/forward_mass_ledger_487.wgsl)
> has the same shader bytes.

The #38 closure test compares a credited transfer with the difference of two stock reductions and
allows `1e-4` of the transfer ([forward_mass_ledger.wgsl:148-152](https://github.com/Grodahn/flexpart-gpu/blob/564aedf2dd7f51fa249394203608de3a40214aa2/src/shaders/forward_mass_ledger.wgsl#L148-L152)).
The probe quantifies what that test can resolve. A probe-local recompilation of the same shader
attributes a refusal to the clause that decides it.

| Population | exact stock | stock as the production reduction reports it | relative error |
| ---: | ---: | ---: | ---: |
| 100,000 | 10,000.000 kg | 10,000.021 kg | +2.1e-6 |
| 1,000,000 | 100,000.000 kg | 99,985.000 kg | **−1.5e-4** |

The audit lets each of 64 lanes accumulate `capacity / 64` records in series, so its reduction
error grows with the population. At 1,000,000 particles it is larger than the relative tolerance
of the closure test itself. The hierarchical reduction of the prototype, where a lane adds 64
records before the tree takes over, observes the same population with a relative error of −6.4e-7,
a factor of 234 better.

Whether a **correct** step is accepted therefore depends on the population size and on how much
mass leaves the domain:

| exiting share of the airborne stock | A at 100,000 | C at 100,000 | A at 1,000,000 | C at 1,000,000 |
| ---: | --- | --- | --- | --- |
| 10 % | accepted | accepted | **refused** | accepted |
| 1 % | accepted | accepted | **refused** | accepted |
| 0.1 % | accepted | accepted | **refused** | accepted |
| 0.01 % | accepted | accepted | accepted | accepted |
| 0.001 % | **refused** | **refused** | accepted | accepted |

Every refusal is the same clause, `closes(exit, sample − airborne, exit)`, attributed by the
probe's recompilation of the production shader. Its residual against its allowance:

| exiting share | residual at 100,000 | allowed | residual at 1,000,000 | allowed |
| ---: | ---: | ---: | ---: | ---: |
| 10 % | +0.051 kg | 0.100 kg | **−2.753 kg** | 1.000 kg |
| 1 % | +0.0059 kg | 0.010 kg | **−0.236 kg** | 0.100 kg |
| 0.1 % | 0.000 kg | 0.001 kg | **−0.0235 kg** | 0.010 kg |
| 0.01 % | 0.000 kg | 0.0001 kg | 0.000 kg | 0.001 kg |
| 0.001 % | **−0.00039 kg** | 0.00001 kg | 0.000 kg | 0.0001 kg |

The residual is not a property of the step, which is correct by construction in every row; it is
the difference between two f32 reductions of nearly the same set of records. At 1,000,000
particles it is about 2.4 times the allowance for every share down to a tenth of a percent, and
it collapses to zero only where so few records differ that both reductions round identically.

Three consequences, in the order of their weight:

1. **The current audit refuses correct steps at production population sizes.** At 1,000,000
   particles it refuses every step in which a tenth of a percent or more of the airborne mass
   leaves the domain, and at 100,000 particles it refuses a step in which a single particle
   leaves it (residual −0.00039 kg against an allowance of 0.00001 kg). The refusal is sticky and
   fails the run closed, so this is a production risk, not a cosmetic one. No registered evidence
   contradicts it: the focused device check releases one particle per release
   (`test_forward_mass_ledger_production`), where the sums are exact, and the published
   1,000,000-particle benchmark measures a step in which nothing leaves the domain.
2. **The carried airborne reservoir cannot observe this.** `ledger.airborne` is set from the
   audit's own previous reduction, so a systematic reduction bias cancels in the clause that
   compares them and is invisible. The absolute inventory of a long run drifts with the reduction
   error, 1.5e-4 relative at 1,000,000 particles, while the balance keeps closing.
3. **The tolerance is not the problem and must not be touched.** The transfer-scaled `1e-4` is the
   accepted contract. What must change is the structure of the reduction, which makes the observed
   residual 24 to 234 times smaller at the same tolerance: at a 10 % share and 100,000 particles
   the production audit uses 51 % of its allowance and the hierarchical reduction 2.1 %.

The probe gives every particle the same mass, which is the friendliest case for a reduction;
production masses vary. The effect is a property of the compiled reduction on this adapter, and
the compensated accumulator of the shader does not measurably survive it.

## 6. Inventory of the safety mechanisms

For every mechanism: **F** the fault it addresses, **O** whether 11.2 checks it, **C** whether the
fault is specific to this implementation, **X** whether it can be excluded by construction, **S**
whether it is needed in every timestep, **U** whether it can be fused into an existing
computation, **A** whether one check at resource admission suffices, **B** whether a check at a
scientific output boundary suffices, **D** whether it belongs in debugging only, **M** its
measured cost at 1,000,000 particles.

### 6.1 Release snapshot copy, full population

F a release that corrupts slots it does not own, and loss of the pre-step state for a rollback.
O no equivalent; 11.2 spawns into a slot in place and aborts on reuse. C yes, it exists only to
make the step transactional. X the slot range a release owns is known on the host before the
step; a release that writes only its own slots cannot corrupt others. S no: the copy runs even on
steps without any release. U no, it is a pure copy. A no. B no. D no. M 4.56 ms, and 91.6 MiB of
resident device memory. **Verdict: drop. It is the clearest unnecessary work in the step.**

### 6.2 Transport snapshot copy, full population

F loss of the pre-step state for a rollback. O no equivalent. C yes. X yes: the transport writes
every word it owns, so it needs no initialised destination; in place it needs no destination at
all. S no. U no. A no. B no. D no. M 4.56 ms and 91.6 MiB. **Verdict: drop with the rollback.**

### 6.3 Publication pass

F publishing the result of a refused step. O no equivalent; 11.2 has no publication step. C yes.
X partly: the gate itself is necessary as long as the result lives in a second population; with an
in-place step there is nothing to publish and the gate moves to the output boundary. S yes while
the transaction exists. U no. A no. B yes, this is exactly what a terminal architecture does:
refuse the release of results instead of refusing the adoption of state. D no. M 21.75 ms, of
which 16.6 ms is the kernel shape alone: 24 consecutive words per invocation give a 96-byte
stride between neighbouring threads, and one word per invocation costs 5.16 ms for the same
bytes. **Verdict: drop with the rollback; if the transaction is kept, coalesce the kernel.**

### 6.4 Per-step clear of the six-stage transport status

F reading a stale status of an earlier step. O no equivalent; `nstop` is reset per particle and
per step (`advance_mod.f90:141`). C yes. X yes, by making the status sticky for the whole run: a
fatal transport failure is never recovered from, so a status that is only ever set needs no
clearing. S no, under that reading. U no. A yes, one clear at admission. B no. D no. M 0.55 ms
and 24 MiB of traffic per step. **Verdict: replace by a sticky run-level fault state.**

### 6.5 Per-step clear of the stop words

F crediting an exit of an earlier step twice. O no equivalent. C yes, the stop word is this
implementation's producer-consumer handover. X no, not while an independent observer derives the
exit credit from the stop words: the classification is per step and must not survive it. S yes.
U partly, a transport that credits its own exits needs the word only for the independent
observation. A no. B no. D no. M 0.09 ms. **Verdict: keep. It is cheap and it carries the
independence of the second observation.**

### 6.6 Predictor state regions, 12 words per particle

F none. This is the Petterssen intermediate state. O yes, 11.2 keeps the same intermediates
(`advance_mod.f90:692-702`). C no. X no, it is algorithmically necessary. S yes. U already fused.
A no. B no. D no. M part of the transport. **Verdict: keep unchanged. This is not a backup.**

### 6.7 Full mass audit over three populations, one workgroup

F a transport that changes mass, a lost or duplicated exit credit, an invalid mass, an
inconsistent release. O no: 11.2 sums the population only for domain-filling runs with LCM output
(`timemanager_mod.f90:724`) and otherwise relies on explicit debit and credit at the transfer.
C the fault classes are real for a GPU producer, but three of the four are about the handover
between producer and consumer, not about advection changing mass. X partly: a transport kernel
that is denied write access to the mass words cannot change mass, which removes the question the
audit answers most often. S the independent stock observation, yes, once per step; the three-
population transition check, no. U yes, the credit side fuses into the producer of the event, as
11.2 does at the place of the transfer. A no. B the closing balance belongs there, the per-step
observation does not. D the three-population transition check does. M 16.90 ms, against 1.71 ms
for one hierarchical observation and 3.36 ms for two. **Verdict: keep one independent stock
observation per step, parallelise it hierarchically, fuse the credit into the producer, and move
the three-population transition check into validation mode.** The reduction shape is not an
optimisation but a correctness requirement, see section 5.

### 6.8 Per-slot transition predicates in the audit

F a stop word without a retired slot, a release into a live slot, a retired slot that stays alive,
an exit without a prior live state, and a live particle that disappears without a classification.
O the slot-reuse aborts of `particle_mod.f90:232,333` cover the identity part. C yes. X the
release part yes, by construction of the slot allocation of #168 and #169; the exit part no, it is
the consistency of the producer handover. S yes for the exit part, cheaply, inside the observation
that already reads the slot. U yes, it is a handful of comparisons inside a loop that already
loads the record. A no. B no, the lost particle is exactly the fault a closing balance can miss:
without a per-slot rule it is detectable only above the closure tolerance. D the predicates that
need two populations do, as long as the allocation invariants hold. M included in the reduction,
below the timer's resolution. **Verdict: fuse into the stock observation, with the per-slot rule
that a slot holding mass must carry the classification that retired it; move only the predicates
that need a second population into validation mode.**

### 6.9 Mass validity checks, NaN, negative, species range

F a mass that is not a number, is negative, or appears in a species lane that does not exist.
O no. 11.2 treats a NaN in the turbulent velocity as an ordinary event and re-initialises it
(`turbulence_mod.f90:111-131`); it has no mass validity check in the loop. C yes. X no: f32
arithmetic in a kernel can produce a NaN that no structure forbids. S yes, and it costs nothing
where the record is already loaded. U yes, already fused into the reduction. A no. B a NaN reaches
the output unnoticed if it is not caught before. D no. M none measurable. **Verdict: keep, fused
into the stock observation. This is the cheapest and most valuable of the runtime checks.**

### 6.10 Sticky ledger status and the publication gate

F publishing a result from a step that was refused, and continuing after a refusal. O 11.2 stops
the whole run (`error stop`) and has no comparable gate. C yes. X no, a persistent fault state is
exactly the constructive mechanism #487 asks for. S yes, as a device-side word. U yes, the gate is
one comparison in the kernel that is already running. A no. B yes, the gate on scientific results
belongs at the output boundary. D no. M one word read. **Verdict: keep, and extend from "do not
adopt this state" to "do not publish any result of this simulation".**

### 6.11 Host readback of the ledger verdict

F a rejected step whose results would reach the host. O no equivalent. C yes. X no, the host must
learn about the fault eventually. S no, and today it is not per step: it happens with profiling,
compaction, store synchronisation or deposition probabilities
([timestep.rs:404-413](../../src/simulation/timeloop/forward/timestep.rs)). U no. A no. B yes,
this is the right place and it is already used that way. D no. M one readback at the boundaries
that already wait. **Verdict: keep as is. No additional host wait per timestep.**

### 6.12 Compaction readback

F compacting with a stale active count. O no equivalent; 11.2 rebuilds its index lists
synchronously in the same loop (`rewrite_ialive`). C yes. X no. S no, compaction is not every
step. U no. A no. B no. D no. M a host wait at the compaction boundary, outside this measurement.
**Verdict: out of scope of #487; it belongs to the host-wait work of #309.**

### 6.13 Resident transport guard pass and its status

F a sample outside the grid, a failed vertical query, a corrector that did not run. O 11.2 clamps
indices instead (`interpol_mod.f90:144-149`) and aborts the run for unusable fields
(`getfields_mod.f90:152-154`). C yes, the guard reports per stage what the original either clamps
or aborts on. X the index part yes, by clamping as the original does; the stage part no, it is the
report of the device producer. S yes. U yes, it is already inside the transport passes. A no.
B no. D no. M included in the transport. **Verdict: keep. The status words are the fault channel
of the device producer, and a sticky run-level state is their natural home.**

### 6.14 Barrier discipline, `workgroupUniformLoad` (#348)

F a divergent early return before a barrier, which crashes or miscomputes on WARP. O not
applicable. C yes, it is a property of the execution model. X no, it is a coding rule, not a
runtime check. S not applicable. U not applicable. A no. B no. D no. M none. **Verdict: keep the
rule. Every new reduction in the prototypes follows it.**

### 6.15 Bounds guards in the kernels

F an out-of-range read or write. O none in the released build (`makefile`). C yes. X yes, and this
is the one place where construction must do the work: an out-of-range store is silently discarded
and no audit can see it, as section 4 shows. Dispatch sizes, typed resources, restricted write
permissions and statically bounded indices are the only defence. S the local `slot < capacity`
guard, yes. U yes. A the resource sizes, yes, once at admission. B no. D no. M none measurable.
**Verdict: keep the local guards, add the constructive measures, and never replace them with a
retroactive scan.**

### 6.16 Timed-out wait latch and device loss

F a `poll(Wait)` that returns after 60 s reporting work as complete, and a lost device.
O not applicable. C yes. X no. S no, it guards the waits that exist. U no. A no. B yes. D no.
M none. **Verdict: keep. It is the only mechanism that can tell an unfinished submission from a
finished one.**

## 7. Decision

**Drop entirely**

- the unconditional release snapshot copy (6.1);
- the transport snapshot copy (6.2);
- the publication pass (6.3);
- the per-step clear of the transport status (6.4).

At 1,000,000 particles these four are 31.6 ms of the 67.2 ms step and 183 MiB of device memory:
9.13 ms of copies, 21.93 ms of publication and 0.57 ms of the status clear.

**Replace by program structure**

- the rollback by a persistent fatal state at simulation and cohort level, which blocks dependent
  work and the publication of results instead of restoring state (6.10, 6.13);
- the per-step status clear by a sticky run-level fault state (6.4);
- the write-access question of the audit by denying the transport kernel write access to the mass
  words, which depends on the particle layout of #162 (6.7);
- out-of-range protection by dispatch sizing, typed resources, restricted write permissions and
  bounded indices, never by a scan (6.15).

**Fuse into computations that already run**

- the exit credit into the producer of the exit event, as 11.2 credits at the place of the
  transfer (6.7);
- the mass validity checks and the per-slot consistency predicates into the stock observation
  (6.8, 6.9);
- the publication gate into the kernel that writes results (6.10).

**Keep running every step**

- one independent observation of the airborne stock per step, hierarchically reduced (6.7);
- the stop words and their per-step clear (6.5);
- the transport guard and its status words (6.13);
- the local bounds guards, the barrier discipline and the wait latch (6.14, 6.15, 6.16).

**Debugging and validation only**

- the three-population transition check of the audit (6.8);
- any comparison of complete particle populations. It must never become a runtime detector of GPU
  execution faults.

**Extra guarantees the candidate needs over 11.2**

Three, and only three: a fault channel for a device producer that cannot abort a dispatch
(`return` ends one invocation, not the dispatch); a persistent fault state that is observed at
synchronisation boundaries that already exist, because a GPU step has no process to stop; and an
independent observation of the airborne stock, because the producer and the consumer of a transfer
are different kernels, which they are not in the original. Everything else in section 6 is either
an artefact of the transactional step or a rule of the execution model.

**What depends on #162**

Denying a transport kernel write access to the mass words needs mass to live in its own resource.
Writing only the seven words the transport owns needs a layout in which those words are
contiguous; measured, the selective write is worth 10.9 ms of the 14.8 ms in-place transport write
at 1,000,000 particles. Both are #162's contract, not #487's.

**What #163 needs from this**

The cohort question is a question of result release, not of particle state. A faulty cohort must
not enter the overall result, completed cohorts must not be recomputed, and a retry must not
accumulate twice. All three are satisfied by a per-cohort persistent fault state plus an isolable,
discardable partial output; none of them needs a per-step particle transaction. No cohort
scheduler is implemented here.

**Open risks and contract changes**

- The balance findings of section 5 are a production risk of the current path and are independent
  of the architecture decision. They need their own issue and their own proof, and they must be
  fixed by the structure of the reduction, not by the tolerance.
- Replacing the carried airborne reservoir by an independently observed stock is a change of the
  #38 contract: today the reservoir comes from the audit's own previous reduction, which makes a
  systematic reduction bias unobservable. The change makes the inventory more honest and needs the
  maintainer's release.
- A terminal step cannot restore the last valid particle state. #487 states that this is
  acceptable; it remains a real change in behaviour and must be stated in the GPU contract before
  any migration.
- Every number here is from one laptop adapter, one species, equal particle masses and a transport
  stand-in. The pass times agree with the published production baseline within 2 %, but the
  absolute figures are not a performance claim for any other machine.
- What was not measured: end-to-end model time of a complete run, steps that carry a release, the
  terminal output boundary, device loss, and stale or mismatched resources. The probe measures
  device time of one warm step, and simulates faults by writing into device memory between the
  passes; that is not the same as a hardware fault.
- The probe process faulted in the graphics driver in two of fourteen runs on this adapter, after
  its report had been written, while tearing down an instance whose resources still existed.
  Ordering the teardown removed the recurrence in the configuration that faulted; a sporadic
  driver fault cannot be proven absent. The campaign driver fails closed on the exit code, so a
  faulted process cannot become a result.

## 8. Proposed contract changes

None of these is applied here. Each needs the maintainer's release, and each belongs to the
follow-up issue named beside it.

| Document or contract | Proposed change | Why | Issue |
| --- | --- | --- | --- |
| `docs/mass-ledger.md`, #38 | State that the airborne reservoir carried between steps is an independently observed stock, not the audit's own previous reduction. | Today `ledger.airborne` is set from the audit's own reduction, so a systematic reduction bias cancels in the clause that compares them and the absolute inventory can drift unobserved (section 5). | #509 |
| `docs/mass-ledger.md`, #38 | State the reduction structure the audit's observation must use, with a bound on the observation error relative to the closure tolerance. | The tolerance stays at `1e-4` of the transfer; what must change is that the observation is accurate enough to resolve it (section 5). | #505 |
| `docs/mass-ledger.md`, #38 | Name the per-slot invariant that makes a lost particle detectable on one population: either a step-tagged stop word that survives the step, or an explicit debit that zeroes the mass of a retired slot after crediting it. | A terminal step has only one population to observe; without the invariant a lost particle is detectable only above the closure tolerance (section 4). | #509, #511 |
| `docs/GPU_CONTRACT.md` | State that a failed production step invalidates the simulation or cohort and that the last accepted particle state is not restorable, replacing the implicit expectation that a rejected step leaves the accepted population intact. | `docs/mass-ledger.md` currently states that rejected steps leave the last accepted particle and reservoir data intact. A terminal architecture cannot promise that, and #487 accepts the loss. | #511 |
| `docs/GPU_CONTRACT.md` | State that a clean status or a closing balance is not evidence of device execution, and point at the required execution evidence. | A transport pass that never ran is accepted by every balance and leaves every status word zero (section 4). | #510 |
| Output and accumulation contracts, #170/#484/#163 | State that the publication of scientific results, not the adoption of particle state, is the transaction boundary, and that a failed cohort's partial contributions are isolable, discardable and markable invalid. | The gate moves from "do not adopt this state" to "do not publish any result of this simulation or cohort" (section 6.10). | #511 |
| Tests | The focused device check of the ledger releases one particle per release, where f32 sums are exact. Add a population-scale case with retiring particles, so the resolution of the closure test is exercised. | The production-scale behaviour of section 5 is not covered by any existing check. | #505 |

## 9. Follow-up issues

Each of these is bounded, independently verifiable and carries its own stop rule. The order is
the recommended one; only the last needs the maintainer's release before implementation.

| Issue | Scope | Depends on |
| --- | --- | --- |
| [#505](https://github.com/Grodahn/flexpart-gpu/issues/505) | Make the #38 audit reduction resolve its own closure tolerance. Correctness, not performance: today the audit refuses correct steps. | — |
| [#506](https://github.com/Grodahn/flexpart-gpu/issues/506) | Coalesce the forward publication kernel. Pays off while the transaction exists; close it unchanged if #511 lands first. Obsolete: #511 removed the publication. | — |
| [#507](https://github.com/Grodahn/flexpart-gpu/issues/507) | Drop the release snapshot copy on steps without a release, and let the audit observe the accepted population as its own release snapshot for those steps. Obsolete: #511 removed the snapshots. | — |
| [#509](https://github.com/Grodahn/flexpart-gpu/issues/509) | Compare the #38 closure against an independently observed airborne stock instead of the audit's own previous reduction. Contract change. Done, see [mass-ledger-booking-509-v1](mass-ledger-booking-509-v1.md). | #505 |
| [#510](https://github.com/Grodahn/flexpart-gpu/issues/510) | Keep the transport status sticky instead of clearing it every step, and state in the GPU contract what a clean status does not prove. Done, see [transport-status-510-v1](transport-status-510-v1.md). | — |
| [#511](https://github.com/Grodahn/flexpart-gpu/issues/511) | Replace the per-step particle transaction by a terminal fatal state. Released by the maintainer and done, see [terminal-errors-511-v1](terminal-errors-511-v1.md). | #505, #509, #510 |

Deliberately not created: a cohort scheduler, which #163 owns, and any particle-layout or
mass-write-permission change, which #162 owns. #487 names both as dependencies of #511, not as
work of its own.

## 10. Receipts and reproduction

Receipts in [`fixtures/benchmarks/step-architecture-487-v1/`](../../fixtures/benchmarks/step-architecture-487-v1):
`campaign.json` with the aggregate and the enforced claims, `process-0.json` to `process-2.json`
with the three independent processes, `memory.json` with the host and GPU peaks. The campaign
directory with the process logs stays under `FLEXPART_DATA_ROOT` in
`Target/step-architecture-487-1`.

The current checkout audits the aggregate against the retained process reports offline:

```bash
python scripts/benchmarks/step_architecture.py fixtures/benchmarks/step-architecture-487-v1
python -m unittest scripts.benchmarks.test_step_architecture
```

#693 retired the live Cargo target. The original executable source, WGSL and
campaign launcher are in the campaign revision. Fetch it first if the local
checkout lacks that commit. Run the archival hardware recipe from the detached
worktree, using a fresh output directory:

```bash
git fetch --no-tags --depth=1 origin 564aedf2dd7f51fa249394203608de3a40214aa2
git worktree add --detach ../step-architecture-487 564aedf2dd7f51fa249394203608de3a40214aa2
cd ../step-architecture-487
```

```
cargo build --release --bin step-architecture-probe
python scripts/benchmarks/step_architecture.py <directory> --particles 100000 1000000 --processes 3
python scripts/benchmarks/process_memory.py <directory>/memory-A_transaction.json -- \
    <absolute path>/target/release/step-architecture-probe.exe <directory>/memory-A_transaction-report.json \
    --particles 1000000 --variants A_transaction
```

The driver fails closed: it refuses a campaign whose processes disagree about the revision, the
adapter or the passes they measured, whose variants do not compute identical particles, or in
which an injected fault left an accepted step.

The [M1 registration](../research/m1-trajectory-registration-292.md#reproduce) independently
binds the publication shader at `5fb4339e747f8b4e9a49ea1a287fe8f02c0fd861`
to SHA-256 `78618c391c4641916ae33086cd777f9f93418793d428f6193840a9989bf2a467`.

[campaign-ledger]: https://github.com/Grodahn/flexpart-gpu/blob/564aedf2dd7f51fa249394203608de3a40214aa2/src/shaders/forward_mass_ledger.wgsl
[campaign-publication]: https://github.com/Grodahn/flexpart-gpu/blob/564aedf2dd7f51fa249394203608de3a40214aa2/src/shaders/forward_mass_commit.wgsl
