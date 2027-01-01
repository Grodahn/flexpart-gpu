# Adaptive and fixed turbulence timesteps (#630)

The observed comparison below describes the R1 configurations. [#684](../corpus-pbl-retirement.md) records their immutable inputs and sources. R2 requires its own scientific admission.

**Decision D, BLOCKED.** The pinned original exercised all three Gaussian Hanna
regimes. The as-named stable and unstable fixtures exercised the opposite
regimes, and each original diagnosed a mixing height of 4,500 m.
The [#52 input audit](../../fixtures/turbulence/timestep-630-v1/input-audit.json)
still reports `INPUT_EQUIVALENCE_NOT_DEMONSTRATED` for all three successor
cases. Candidate scientific differences, uncertainty intervals and convergence
therefore remain unknown. The [registered campaign](turbulence-timestep-630-registration.md)
was committed at `6626edaa` before execution. The research uses the #500-corrected
main at `dda921cb`.

The [#825 offline grouping study](execution-grouping-825.md) uses these
archived traces to estimate lane padding under different execution orders.

## What the original does

FLEXPART 11.2 at `d511c8cf8877a7fd1e57c48308706d0930687a62`, built with
`eta=no` and the locked [reference environment](../reference-environment.md).

### Options and initialization

- `readoptions_mod.f90:547–549,624–653,790–795,1182` defaults to 900 s and
  IFINE 4. With CBL off it clamps IFINE to at least 1, enables `turbswitch`
  at input CTL >= 0.1, and sets IFINE to 1 below that threshold. It stores
  `fine = 1/real(ifine)` and the reciprocal of input CTL. The reciprocal's
  positive sign selects method 1 with `mintime = minstep` (1 s,
  `par_mod.f90:124`). The nonadaptive method takes a full synchronization
  interval in the PBL. A backward run negates `lsynctime`. The CBL branch
  separately forces `turbswitch`, caps synchronization at `maxtl`, raises
  CTL to at least 5, and changes IFINE to `int(50/CTL)+1` when their product
  is below 50. Its physical qualification belongs to #63.
- `timemanager_mod.f90:471–478` initializes at release time or at model time
  zero. In the PBL, `initialise_mod.f90:699–813` samples the initial wind and
  profile, initializes the reflection sign to +1, chooses a random table
  position with `ran3` and reads three Gaussian entries. The initial vertical
  state stores w/σw with `turbswitch` and CBL off. The first proposed step
  uses the initial profile and velocity, including an extra 600 s bound
  **inside** the minimum, before multiplying by 1/CTL. At CTL 5 this gives
  a 120 s upper bound for the initial proposal. Above the PBL, initialization
  uses the full synchronization magnitude (`initialise_mod.f90:844`).

### Three time levels

| Time level | Pinned routine | Work that happens at this level |
| --- | --- | --- |
| Synchronization and output | `timemanager_mod.f90:187–244,372–418,513–519`, `advance_mod.f90:158–233,238–334` | Select weather for the current model time, handle releases and scheduled output, and advance active particles to the next signed boundary. Sample the horizontal location, time weights and mixing height at entry to `advance`. Apply accumulated horizontal displacement and any eligible Petterssen correction after local integration. Weather analyses in these fixtures are 10,800 s apart. Output samples are 300 s apart with 1,800 s averaging and output intervals. |
| Local integration | `advance_mod.f90:498–656`, `interpol_mod.f90:683–924` | Clip the carried proposal to the remaining synchronization time. At the first pass prepare PBL profile inputs and horizontal/temporal level samples. At later passes find the levels for the new height and fill missing levels using the same horizontal and temporal weights. Every pass samples U/V/W and separately interpolates density and its gradient in height. Turbulence samples the full Hanna profile and updates horizontal turbulence once. After turbulence, calculate the next proposal, accumulate horizontal displacements and apply the grid-scale vertical wind for the used step. |
| Langevin turbulence | `turbulence_mod.f90:52–185,265–384,539–612` | Run IFINE inner updates at `dt*fine`. Hold the step-entry `dtf/tlw` and the local density quotient. Advance normalized vertical velocity and the height, perform the original wrap/reflection, and call `hanna_short` between updates. The call uses the height from before the displacement that just finished. It refreshes σw, tlw and dσw/dz without refreshing meteorology. |

With CTL >= 0.1 and CBL off the next proposal after the last inner update is

```text
speed  = abs(w_normalized * sigw)
bound  = min(tlw, h / max(2 * speed, 1e-5), 0.5 / abs(dsigwdz))
next_s = max(1, INT(bound * (1 / input_CTL)))
used_s = min(carried_next_s, abs(lsynctime - itimec + itime))
```

`INT` truncates toward zero after binary32 evaluation. `tlw` is at least 30 s
in both Hanna routines, and an exact zero gradient is replaced with
`1e-10 s⁻¹`. The `1e-5 m/s` speed denominator floor avoids a zero divisor.
The velocity is the just-updated turbulent state. The σw, tlw and gradient
are the most recently calculated profile, which can lag the final particle
height. The formula precedes the grid-scale vertical displacement and uses
neither the mean vertical wind nor the settling velocity. At CTL below 0.1
in method 1, the analogous bound uses physical turbulent w and omits the
gradient term. The 600 s initial cap is absent after the first local update.
The signed synchronization endpoint caps the actual step, including the first
step of the next interval. A newly proposed `idt` survives the end of the PBL
loop. `itimec` advances by `ldirect*used_s`, while the stochastic update uses
positive duration. Grid-scale displacement uses signed time. These backward
rules are source-traced.

Horizontal geometry and time stay at the outer boundary through the PBL
loop. The first call prepares the PBL inputs including ust, wst and ol.
Later local iterations can require additional horizontal and temporal values
for newly touched levels. The vertical sampler divides density gradient by
density at the particle after both interpolations (#625). Ground reflection
can also occur after mean-wind displacement. If that displacement leaves
the mixing layer before the synchronization endpoint,
`adv_above_pbl` takes the entire remaining duration and overwrites `idt`.
The conditional outer Petterssen correction tests the **current stored**
`idt == abs(lsynctime)`, the endpoint wind availability and same grid. A
scheduler needs to preserve this gate and the carry separately from the
actual duration it has just integrated.

### Random-number consumption

`advance_mod.f90:158–160` starts each particle/interval with a table index from
the thread's `ran3` stream. In `turbulence_mod.f90:59–85,91–145,181–184`, each
local Gaussian PBL call reads two horizontal values, advances the cursor by
two, then reads IFINE vertical values at offsets 1 through IFINE. The vertical
loop exits with index IFINE+1, so it advances the cursor by IFINE+1, including
the unused location before the first vertical read. Both draw groups have
their own wrap check. Reflection changes the velocity sign state and height
without another Gaussian draw in CBL 0. Above-PBL and optional mesoscale draws
have separate paths. The original table cursors and initialization draws
depend on schedule and original execution order. Shared nominal seed labels
cannot establish pairable trajectories across these candidate schedules.

## Original observations

The [observer](../../scripts/turbulence/observe_timestep.py) logs the pinned
model's original decisions and operands without replacing any update or
sampling routine. The original sources and validated build objects remain
read-only. A pristine control and two observer executions per fixture
reproduce the archived native concentration grids byte for byte. The two
observer runs per fixture have byte-identical traces. The
[receipt and histograms](../../fixtures/turbulence/timestep-630-v1/summary.json)
record executable, source, image, inputs and trace hashes.

The two swapped regimes follow the input flux sign through the source.
The synthetic generator writes the case flux directly into parameter 146
(`generate_synthetic_grib.py:222–223`). The original reads the signed value
(`windfields_mod.f90:2175–2183`), and its `obukhov` uses that sign in
`thetastar` and ol (`getfields_mod.f90:1434–1457`). In the ECMWF path,
`calcpar` derives mixing height using Richardson and applies the 4,500 m
maximum (`getfields_mod.f90:1016–1050`). The candidate surface declarations
carry the opposite regime interpretation and prescribed 500, 1,500 and
2,000 m heights for the as-named stable, neutral and unstable cases. This
is evidence for the #151 fixture and input audit, with ownership for the
meteorology handoff in #113.

| Corpus fixture | Realized Hanna regime | Observed ol (m, rounded) | Local steps | Min / P5 / P25 / P50 / P75 / P95 / P99 / max (s) |
| --- | --- | ---: | ---: | --- |
| PBL-STABLE-004 | Unstable | −138.28 | 203,756 | 1 / 6 / 6 / 6 / 15 / 78 / 109 / 229 |
| PBL-NEUTRAL-005 | Neutral | 9,999.00 | 49,841 | 1 / 15 / 34 / 39 / 41 / 45 / 48 / 54 |
| PBL-UNSTABLE-006 | Stable | +18.44 | 367,618 | 1 / 6 / 6 / 6 / 11 / 24 / 40 / 112 |

| Realized Hanna regime | tlw-selected actual steps | Clipped by remainder | Gradient-selected actual steps | Substeps per particle/interval, min / P5 / P25 / P50 / P75 / P95 / P99 / max |
| --- | ---: | ---: | ---: | --- |
| Unstable | 193,392 | 10,363 | 1 | 8 / 12 / 16 / 28 / 120 / 200 / 200 / 200 |
| Neutral | 43,967 | 5,874 | 0 | 24 / 28 / 32 / 32 / 36 / 40 / 52 / 200 |
| Stable | 358,556 | 9,062 | 0 | 12 / 32 / 64 / 120 / 192 / 200 / 200 / 200 |

All 2,500 particles completed all 12 synchronization intervals, totaling
9,000,000 particle-seconds and 2,484,860 PBL substeps. No step proposal
activated the 1 s floor. The observed 1 s steps were clipped to the
1 s remaining before the synchronization boundary. Two unstable proposals were
gradient-limited, and one led to an unclipped next step. No proposal was
limited by the height/velocity or the initial 600 s term. The first and
carried proposals, the remainder, and fractional IFINE durations were audited
against the observed clock. Above-PBL duration was zero in these runs.
The inner loop reported 1,850 ground and two mixing-height reflections in
the realized unstable case, three ground reflections in neutral and 2,979
ground reflections in stable. These are counts of interactions, without a
boundary-accuracy verdict.

## GPU work estimates

Fixed schedules below assume uniform live lanes, aligned 300 s outer intervals
and 12 intervals per hour. The work estimates count vertical updates and local
profile starts. They exclude transport, launch, cache and ledger timings.

| Arm | Local starts per particle/hour | Vertical updates per particle/hour |
| --- | ---: | ---: |
| Baseline 300/4 | 12 | 48 |
| A 300/10 | 12 | 120 |
| B 300/20 | 12 | 240 |
| C 60/4 | 60 | 240 |
| D 20/4 | 180 | 720 |
| H300 150/4 | 24 | 96 |
| H60 30/4 | 120 | 480 |
| H20 10/4 | 360 | 1,440 |
| M60 30/2 | 120 | 240 |

B and C have the same nominal 15 s substep and vertical update count. C
starts five times as many full local profiles and density samples as B. The
original also refreshes horizontal turbulence and vertically sampled mean
wind with each local call. B and C therefore probe the effect of this
different cadence provided the outer schedule is shared.

| Original regime | Mean local starts per particle/hour | Mean vertical updates per particle/hour | Top 1% share of hourly work | Padded useful lane fraction, widths 32 / 64 |
| --- | ---: | ---: | ---: | ---: |
| Unstable | 203.8 | 815.0 | 2.85% | 34.0% / 33.3% |
| Neutral | 99.7 | 398.7 | 1.82% | 68.5% / 59.5% |
| Stable | 367.6 | 1,470.5 | 1.62% | 59.9% / 59.8% |

The top 1% of particle-intervals accounts for 2.94%, 2.13% and 1.63% of
substeps in unstable, neutral and stable order. Excess padded work can
therefore extend across many workgroups without an extreme fleet-wide
concentration of work. For a lane loop with these exact slot orders, the
per-group proxy is width times maximum substeps across the group's particles.
Width 32 is a lane grouping assumption and width 64 is a workgroup sensitivity
check. This model includes tail padding, excludes branch instructions and
cache effects, and has no MX150 timing interpretation. Equal fixed inner
counts eliminate schedule-driven variation between live lanes within a step.
Boundary branches and retirement can still diverge.

For CTL 5 and IFINE 4, the admitted integer clock bounds the original to
300 local calls and 1,200 inner updates per particle/300 s interval
(14,400 updates per hour). The observed maximum was 200 inner updates in
an interval. A device path can derive its finite iteration cap from the
synchronization duration, minimum progress and validated IFINE, and refuse
invalid remaining time, non-progress, counter overflow and unfinished lanes
at the normal device transaction boundary. A near-zero quantum on a
quantized path requires its own bound. No device performance was measured.

## Architecture decision matrix

| Arm or family | Scientific deviation, uncertainty and convergence | GPU work and state | Complexity and scaling |
| --- | --- | --- | --- |
| Baseline, A, B | BLOCKED. Same 300 s outer/local cadence with three inner durations. No admissible spread, mean, quantile or well-mixed comparison. | 48, 120 or 240 updates/hour. Uniform control. Schedule constants fit in run-level configuration. A and B require a diagnostic draw path that delivers a fresh normal per substep. | Least scheduling change. A/B expose the four-substep profile and draw limit. |
| C, D and H300/H60/H20/M60 | BLOCKED. The registered comparison and halving pairs still need common inputs, initialization and local/outer semantics. Supported physical range remains unqualified. | 96–1,440 updates/hour across the family. Uniform schedule. Extra local samples may be served by the same outer weather bracket. A fixed local loop can keep its clock private per lane. | A short fixed clock simplifies scheduling and load balance. It needs a real local interval inside the production outer step for a controlled comparison. |
| Original-equivalent adaptive | Original work distribution established for three fixtures. No candidate scientific deviation, uncertainty or convergence established. CBL, backward execution and PBL exits are outside these measurements. | 399–1,470 observed mean updates/hour, with schedule-driven padding. In-kernel clock and profile scratch can be private. A multi-dispatch design needs a resident carry word, at least 4 bytes/slot for one u32, plus any continuation state it chooses to persist. | Needs explicit integer progress, carry, signed clock, weather/height refresh, boundary and correction composition. Keep weather uploads at bracket changes and status/completion in the shared GPU runtime. |
| Quantized adaptive, exploratory | BLOCKED. No class rule, evidence of scientific suitability or convergence. | Finite class count bounds scheduling effort once classes and remainders are declared. Device grouping adds index storage (one u32 is 4 MB per million slots), plus histogram/scatter state and synchronization. | Class order may harm spatial locality. Qualify stochastic equivalence first and measure complete scheduling and memory cost second. |

The current fused shader computes a Philox block stride from the requested
vertical substep count, but uses two materialized blocks and four vertical
Gaussian values. Raising the manifest cap would leave the draw problem
unresolved. Logical RNG identity must remain stable under ordering and
partition changes. For an adaptive design, reserve disjoint addresses for
logical ID, outer interval, local ordinal and component/substep with bounded
ranges, then prove no collisions or changes under cohort splits and
permutations. The design and tests belong to a future RNG contract.

Weather cache entries can serve multiple local passes with the same bracket.
Original-style reuse keeps fixed horizontal weights for the outer interval,
resamples in height at each local step and obtains new level samples on
demand. A smaller host timestep can instead redo whole-domain and outer
operator work. Per-lane weather access and any persistent state must count
against the memory plan for the 2 GB MX150. Register pressure, allocator
rounding and cache traffic need end-to-end hardware evidence. #589 measured
a 17.3% deterministic Stage B improvement from spatial ordering with
about 4 MB of requested scratch and a 256 MiB higher Vulkan allocator
reservation. Its result varies by weather bracket and does not predict
class grouping cost. #618 owns the separate deterministic integration.
Keep any later class ordering opt-in and measure logical-ID equality,
spatial locality, net time and peak VRAM together. See
[the #589 report](../benchmarks/wind-sampling-589.md) and
[#618](https://github.com/Grodahn/flexpart-gpu/issues/618).

## Handoff and completion conditions

1. **Qualify inputs and initialization.** #151 can use the observed signs,
   4,500 m PBL diagnosis and the five unresolved #52 fields as concrete
   acceptance checks. The unchanged successor inputs are preserved. The
   normalized paired inputs must demonstrate the same executed Hanna regime,
   AGL geometry, sampled local profiles and declared release state.
   [#635](https://github.com/Grodahn/flexpart-gpu/issues/635) owns the
   independent qualification of the common turbulent release state. It is
   done for nine profile and height inputs
   ([handoff](common-release-state-635.md)), not for the corpus releases.
   #62 and #63 own production boundary and CBL semantics, and #625 owns the
   per-particle density handoff.
2. **Finish this research comparison.** The validation-only path for
   the distinct local and outer clocks, a scoped stochastic realization
   policy, and particle observations at the common boundaries is done, with an
   event trace that proves local/outer cadence and fresh draws even above
   four substeps ([diagnostic route](timestep-route-630.md)). Still to do: run the registered matrix through #48 after admission
   and retain original/candidate artifacts and #58/#59 results. #64 owns the
   strict halving and distributional margins. No vertical metric, well-mixed
   result or architectural winner follows from the original timing counts.
3. **Propose production packages once resolved.** First qualify the selected
   local scheduler and its clock/carry against the original event evidence
   and fixed/refinement contracts. Then adopt its bounded logical RNG
   addressing with per-ID reorder/cohort controls. Finally compose local
   weather and density refresh with production operators and prove the
   admitted path executes on-device or fails closed. Each package has its
   own check and provenance. Quantized classes would require a separate
   scientific decision before integration or scaling under #154.

Issue #630 remains open for its existing controlled-comparison obligation.
Related owners are [#151](https://github.com/Grodahn/flexpart-gpu/issues/151),
[#62](https://github.com/Grodahn/flexpart-gpu/issues/62),
[#63](https://github.com/Grodahn/flexpart-gpu/issues/63),
[#625](https://github.com/Grodahn/flexpart-gpu/issues/625),
[#64](https://github.com/Grodahn/flexpart-gpu/issues/64) and
[#154](https://github.com/Grodahn/flexpart-gpu/issues/154).

## Reproduce

Use the existing pinned original build, cached weather and archived pristine
predecessor runs under `FLEXPART_DATA_ROOT`. The three archive directories
are supplied in case order. Replacement archives must pass the same hash,
build and native-output checks. The command creates a new output directory.

```sh
python scripts/turbulence/observe_timestep.py --output target/630-oracle-final \
  --archives run.JgAxzLUZ run.ARYcAbdu run.xXapbbbV
python scripts/turbulence/summarize_timestep.py target/630-oracle-final
python scripts/turbulence/test_summarize_timestep.py
python scripts/corpus/audit_corpus_inputs.py --reference-successor PBL-STABLE-004-FP112
python scripts/corpus/audit_corpus_inputs.py --reference-successor PBL-NEUTRAL-005-FP112
python scripts/corpus/audit_corpus_inputs.py --reference-successor PBL-UNSTABLE-006-FP112
```

The analyzer verifies each original trace and its repeat, proves complete
per-particle synchronization coverage and derives criterion and lane-work
counts from the logged source operands. Full logs and native outputs remain
under the output directory. Analytical padding, including the group widths,
is documented in the registration.

The ZIP archives contain every observer row from the retained original runs.
Each extracted trace has the SHA-256 recorded in the
[summary](../../fixtures/turbulence/timestep-630-v1/summary.json), which also
binds the independently reproduced trace with identical bytes.

| Corpus fixture | Original trace archive |
| --- | --- |
| PBL-STABLE-004 | [PBL-STABLE-004-original-trace.zip](../../fixtures/turbulence/timestep-630-v1/PBL-STABLE-004-original-trace.zip) |
| PBL-NEUTRAL-005 | [PBL-NEUTRAL-005-original-trace.zip](../../fixtures/turbulence/timestep-630-v1/PBL-NEUTRAL-005-original-trace.zip) |
| PBL-UNSTABLE-006 | [PBL-UNSTABLE-006-original-trace.zip](../../fixtures/turbulence/timestep-630-v1/PBL-UNSTABLE-006-original-trace.zip) |
