# Additive cohort accumulation contract v2 (#170, #484)

Issue #170 owns the numerical and scientific contract under which independently
executed particle cohorts assemble into one simulation result. The contract is
the [accumulation module](../src/output/accumulation.rs), its reference in the
[produced-output schema](../src/output/schema.rs), the
[JSON Schema](../schemas/scientific-output-v1.schema.json) and the committed
[cohort fixture](../fixtures/output/one-cell-cohort-fixed-point-v2.json).

This is a pure host-side contract: it defines representation, additivity,
overflow and readback semantics and provides their executable reference. It runs
no kernel. The evidence level is analytical/unit-level. It is not a parity claim
and not production-path evidence.

Issue #484 hardened three boundaries of version 1 and raised the contract
version; [Contract versions](#contract-versions) states what changed and what
did not.

## Layering

`#40 produced dataset meaning -> #170 partition and overflow contract ->
#41 production gridding and period averaging -> #159 persistent buffers ->
#163 cohort scheduling`

#41 remains the production implementation of conservative airborne and
deposition gridding. It must honor the width, scale, quantization point and
overflow behavior defined here instead of choosing its own. The current `u32`
mass atomic of [`src/gpu/gridding.rs`](../src/gpu/gridding.rs), which quantizes
with a decimal `mass_scale` of `1e6` and saturates at `0xffffffff`, satisfies
neither the range nor the fail-closed requirement and is superseded by this
contract.

## Cohort invariant

Partitioning a logical population changes neither particle identity, mass
partitioning, species, release times nor output-window semantics (#168, #169,
#27, #40). A cohort is a subset of one release, never a separate run: **no
cohort is normalized to the full released inventory**, and no cohort-local
normalization is applied before the population is assembled.

For the same logical particles and the same sampling decisions, the assembled
quantum total of an additive field is therefore identical for

* one monolithic accumulation,
* two equal cohorts,
* several uneven cohorts,
* one cohort per particle,
* any cohort completion or merge order.

Two properties make that exact:

1. **The quantization point is the individual particle sample**, before any
   accumulation. A cohort boundary therefore introduces no rounding step of its
   own.
2. **The accumulation is integer addition**, which is associative and
   commutative.

Quantizing cohort subtotals instead would make the result depend on the cut.
`test_quantizing_cohort_subtotals_breaks_the_invariant` shows the counterexample:
four contributions of 0.3 kg at a quantum of 0.25 kg give four quanta per
sample, five quanta as one subtotal and four as two subtotals. The contract
therefore fixes the quantization point, not only the accumulator width.

## Additivity classification

| Quantity | Role | Lane unit |
| --- | --- | --- |
| `airborne_mass_residence_time` | additive quanta | kg s |
| `airborne_mass_instant` | additive quanta | kg |
| `wet_deposition_mass` | additive quanta | kg |
| `dry_deposition_mass` | additive quanta | kg |
| `airborne_mass_concentration` | normalized after assembly | kg s |
| `wet_deposition_area_density` | normalized after assembly | kg |
| `dry_deposition_area_density` | normalized after assembly | kg |

A normalized field is linear in its additive source and in that sense additive
too, but it is derived **once** from the assembled population total, so that no
cohort-dependent division or rounding enters a published field. The normalizing
divisor is the geometric and temporal reference of #40: cell volume times window
duration for concentration, horizontal cell area for a deposition density.

Downstream non-linear quantities — dose, risk classification, route cost or any
other decision logic — are not produced output and have no role here. They may
only be evaluated on a complete physical field, never per cohort.

Wet and dry deposition keep separate lanes and separate quantities, so they sum
correctly across cohorts while remaining separately attributable. Species lanes
are addressed by the #10 particle mass slot, so two species can neither alias nor
overflow into each other.

## Representation

WGSL exposes 32-bit atomics only. One accumulator lane is therefore a pair of
`atomic<u32>` words plus a fault word, giving an exact unsigned 64-bit quantum
counter:

```wgsl
fn add_quanta(cell: u32, low_add: u32, high_add: u32) {
    let previous_low = atomicAdd(&low[cell], low_add);
    let carry = select(0u, 1u, previous_low > 0xffffffffu - low_add);
    let add_high = high_add + carry;
    let carry_wrapped = add_high < carry;
    let previous_high = atomicAdd(&high[cell], add_high);
    let high_wrapped = previous_high > 0xffffffffu - add_high;
    if (carry_wrapped || high_wrapped) {
        atomicOr(&fault[cell], FAULT_OVERFLOW);
    }
}
```

`low_add` and `high_add` are the two words of one quantized contribution.
`DeviceAccumulatorLane` is the host-side normative model of exactly that
sequence, one method per atomic step.

The high addend can wrap before the atomic addition sees it: with one quantum in
the lane and `2^64 - 1` incoming quanta, `high_add + carry` is
`0xffffffff + 1 = 0`. Adding zero cannot report an overflow, so `carry_wrapped`
is tested on its own. The two conditions exclude each other, because a wrapped
addend is zero.

**Equivalence to exact addition.** Atomic additions to one word are totally
ordered, so the carries of all invocations sum to the number of wraps of the low
word. Every wrap of the high word is reported by exactly one invocation, through
`carry_wrapped` or `high_wrapped`. For any set of contributions and any
interleaving, therefore

`exact sum = low + 2^32 * high + 2^64 * (number of reports)`.

The final words and the fault state do not depend on the execution order, and
`FAULT_OVERFLOW` is set if and only if the exact sum reaches `2^64`. Which
invocation raises the fault is the only thing that varies.
`test_every_interleaving_of_concurrent_contributors_is_exact` runs every
interleaving of three contributors for all combinations of ten boundary values.

Three rules complete the protocol:

* The fault word is only ever set with `atomicOr`. It is cleared together with
  both value words when the lane is reset for a new window, never in between, so
  later valid contributions cannot hide an earlier fault.
* A lane is read only at a completed accumulation boundary: after every dispatch
  that contributes to it, and after the barrier or copy that makes its writes
  visible. Between the two atomic additions the words are torn. The low word has
  wrapped, the high word has not followed, and no fault says so.
* The fault word is read together with the value words, and a nonzero fault
  rejects the lane.

| Property | Value |
| --- | --- |
| Accumulator width | 64 bit, as two 32-bit device words |
| Signedness | unsigned; every additive produced quantity is a non-negative extensive quantity |
| Quantum | `2^-scale_exponent_bits` of the lane unit |
| Scale | binary, so the scaling step itself is exact in binary64 |
| Lane units | `kg` and `kg s`; a dataset may carry one lane per unit |
| Fault word | `FAULT_OVERFLOW`, `FAULT_RANGE`, `FAULT_NEGATIVE`, `FAULT_NONFINITE` |

A binary scale matters: multiplying by a power of two changes only the binary64
exponent, so the single rounding of `quantize` is the complete quantization
error. A decimal scale such as the `1e6` in use today adds a representation
error to every contribution.

## Range, resolution and the admitted scale

Let `B` be the worst-case physical content of one cell and window, `E` the
largest number of separately quantized contributions to one lane, `eps` the
required relative accuracy and `S = 2^bits` the quanta per unit.

* **Integer bound**: every contribution `x` is rounded before it is added, and
  `round(x * S) <= x * S + 1/2`. The sum is an integer, so it is at most
  `Q = floor(B * S + E / 2)`. The rounded physical bound `round(B * S)` is not an
  upper bound: 0.3 + 0.3 + 0.3 + 0.1 kg at two quanta per kilogram are three
  quanta, while 1 kg is two. `Q` is attained, by four contributions of 0.25 kg,
  so no smaller bound would be conservative.
* **Range**: `Q <= 2^64 - 2048`. The limit stays below `2^64 - 1` because the
  totals just below `2^64` round up to `2^64` in binary64 and could not be stored
  in a dataset and read back.
* **Resolution**: the contributions round by at most half a quantum each, so the
  absolute error is at most `E / (2 * S)`, and `E / (2 * S) <= eps * B` is
  required.

`AccumulationEnvelope::admit` selects the **largest** admissible exponent, and
`max_cell_quanta` returns `Q` as the bound the merge enforces. A range failure is
detected and fails closed, whereas a quantum that is too coarse loses mass
silently, so the spare bits are spent on resolution.

An envelope whose resolution needs more than its range allows is refused with
`InfeasibleEnvelope`. The reported minimum is the real requirement and may exceed
the 63-bit scale limit. This matters for small inventories: 1 g with 1.3e9
contributions at `eps = 1e-9` needs `2^70` quanta per kilogram and is refused.
Such a run needs fewer contributions, a weaker accuracy claim or an extension of
the scale limit by its own issue; the accuracy is never relaxed implicitly.

All of these comparisons are exact. A binary64 value is an integer times a power
of two, so `Q` is computed in integer arithmetic from the exact product of
inventory and window. The accuracy budget `eps * B` is exact up to a 64-bit
mantissa of `B`; a wider one is truncated, which can only demand a finer scale.
Zero, negative, infinite and NaN inputs are refused.

`B` does not grow with the particle count. Every particle carries a share of the
released inventory, so the bound is reached when the whole inventory of one
species occupies one cell: `B = inventory` for a `kg` lane and
`B = inventory * window` for a `kg s` lane. The simulated period enters through
the inventory and the number of windows, not through the per-cell bound.

`B` must bound the exact sum of the values that are **offered** for
quantization. The reserve `E / 2` covers quantization only. Ten million binary32
shares of 1 kg already sum to more than 1 kg by far more than the reserve, so a
producer that evaluates mass shares, weights or their product in binary32 must
include that excess in `species_inventory_kg`. Omitting it fails closed: a full
cell is then rejected.
`test_binary32_shares_need_an_inventory_bound_that_includes_their_excess`
demonstrates both outcomes.

### What the accuracy refers to

`eps` is relative to the worst-case cell content `B`, not to the content of each
cell. The absolute bound `E / (2 * S)` holds in every cell. A cell with content
`c` that received `k` contributions has a relative error of at most
`k / (2 * S * c)`, which is of order one when `c` is near one quantum. A claim
about individual, weakly occupied cells needs its own analysis.

## Number of contributions

`E` is the logical particle count times the largest number of contributions one
particle can make to one lane. `ParticleContributionLimits` declares that number
for each additive quantity. The three `kg` quantities share one format and one
bound, so their largest limit applies.

What counts is every separately quantized addition to one quantity, species,
window and cell:

| Source | Limit per particle and lane |
| --- | --- |
| Regular and endpoint airborne samples | `LOUTAVER / LOUTSAMPLE + 1`. Both endpoints are sampled, and a half-weighted sample is rounded like any other, so the count is one more than the weight total `outnum`. |
| Closing airborne snapshot | One. |
| Wet deposition | Wet-removal events in the deposition interval, which is the complete output interval and not the averaging window. |
| Dry deposition | Dry-removal events in the deposition interval, counted on their own. |
| Substeps and split contributions | Each addition to the same lane counts. Parts that reach different cells are different lanes and count once in each. |

Deposition follows the model step, not the output sampling cadence, and its
limits are never inferred from the samples of a window. `None` means that no
bound has been derived; an envelope that needs it is refused with
`UndeclaredContributions`. `Some(0)` declares the path disabled in the run.

The pinned FLEXPART 11.2 source gives the reference cadence. Both removal
operators act once per synchronization step (`timemanager_mod.f90:187,244,589`),
dry-removal probabilities of the substeps are combined before the single mass
loss (`drydepo_mod.f90:342,860`), and the uniform kernel spreads one event over
up to four **different** cells (`drydepo_mod.f90:396-399`). One particle
therefore contributes at most `LOUTSTEP / LSYNCTIME` times per path to one cell.

That describes the reference, not the production path of this project, which does
not exist yet. The limits of that path are a **prerequisite of #41**: it must
derive each one from its own kernels and control flow. An understated limit
cannot be detected from a lane, because the lane does not count its additions.

## Stress envelopes

Europe-wide runs of the #163 milestone, 14 to 21 days, a 3 h averaging window
sampled every 900 s (13 samples including both half-weighted endpoints), one
species of 1 kg released inventory and a required relative accuracy of `1e-9`.
The `kg` lane assumes twelve events per deposition path, one for each 900 s of a
3 h output interval. That count is a parameter of this table, not a derived
property of the production path.

| Logical particles | Lane | Contributions `E` | Reserve `E / 2` [quanta] | Admitted scale | Required scale | Quantum | Error bound | Accuracy budget |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 10 000 000 | kg s | 1.3e8 | 6.5e7 | `2^50` | `2^43` | 8.9e-16 kg s | 5.8e-8 kg s | 1.1e-5 kg s |
| 50 000 000 | kg s | 6.5e8 | 3.3e8 | `2^50` | `2^45` | 8.9e-16 kg s | 2.9e-7 kg s | 1.1e-5 kg s |
| 100 000 000 | kg s | 1.3e9 | 6.5e8 | `2^50` | `2^46` | 8.9e-16 kg s | 5.8e-7 kg s | 1.1e-5 kg s |
| 10 000 000 | kg | 1.2e8 | 6.0e7 | `2^63` | `2^56` | 1.1e-19 kg | 6.5e-12 kg | 1.0e-9 kg |
| 50 000 000 | kg | 6.0e8 | 3.0e8 | `2^63` | `2^59` | 1.1e-19 kg | 3.3e-11 kg | 1.0e-9 kg |
| 100 000 000 | kg | 1.2e9 | 6.0e8 | `2^63` | `2^60` | 1.1e-19 kg | 6.5e-11 kg | 1.0e-9 kg |

These are mathematical envelopes; no simulation of that size was run.
`test_large_populations_assemble_independently_of_the_cohort_cut` assembles them
analytically for one, two and four cohorts of unequal size, in both merge orders,
for two species, two windows and both deposition paths.

`test_scalable_transport_populations_are_admissible_at_the_declared_accuracy`
derives these from the contract rather than restating them, and also proves that
an envelope which cannot satisfy both requirements is rejected with
`InfeasibleEnvelope` instead of being served by a quantum that loses mass.

For comparison, the superseded `u32` accumulator at `mass_scale = 1e6` holds
`4.29e3 kg s` at a resolution of `1e-6`; one cell of the 1 kg / 3 h envelope
alone needs `1.08e4 kg s`, so the present representation fails the range
requirement before any cohort question arises.

## Fail-closed behavior

| Condition | Behavior |
| --- | --- |
| Contribution not finite | refused, `FAULT_NONFINITE` |
| Negative contribution | refused, `FAULT_NEGATIVE` |
| Contribution beyond the lane range | refused, `FAULT_RANGE` |
| Lane exceeds 64 bit | `FAULT_OVERFLOW`; the words keep their wrapped value, and the fault word makes the cell unusable |
| Faulted lane read or merged | rejected; a faulted cell never reaches a published field |
| Rejected merge, for any reason | the totals and the merged cohort indices are unchanged |
| Cohort merged twice | rejected, so no cohort is double counted |
| Cohort format differs from the population | rejected |
| Assembled total beyond the declared bound | rejected: the envelope was wrong |
| Contribution limit of a covered quantity undeclared | the envelope is refused |
| Accuracy finer than the range or the scale limit allows | the envelope is refused |
| Stored value is not a quantum multiple | the dataset is rejected |
| Stored value beyond the declared per-cell bound | the dataset is rejected |

There is no saturation and no silent wraparound anywhere on this path.

Quantum exactness is a **necessary** condition, not a complete one: far above the
quantum, every binary64 neighbour of a value is itself a multiple of the quantum.
The check bites below one unit of the lane, where it proves that a stored
additive field really is a decoded quantum total, and it always catches a
declared scale that contradicts the stored field.

### Transactional merge

`PopulationAccumulator::merge` checks the complete cohort before it changes
anything: format, cohort index, every fault word and every resulting total. Only
then are all lanes added and the index recorded. A defective cohort therefore
leaves neither a partial sum nor a consumed index, and a corrected cohort is
accepted under the same index. The check reads the existing totals in place, so
it needs no copy of the assembled field. Its cost is a second pass over the
lanes of the incoming cohort.

A rejected cohort is missing from the totals until it is merged. Whether the
population is complete is known to the scheduler, not to the accumulator, so the
scheduler must compare `merged_cohort_count` with the planned number before it
publishes a field.

## Readback and conversion

The quantum total is the normative result. Cohort lanes are merged in `u128`,
which cannot overflow for any envelope a 64-bit lane admits, so the merge itself
adds no failure mode. `FixedPointFormat::decode` converts an assembled total to
binary64; the conversion is correctly rounded and carries at most half an ulp,
which beyond `2^53` quanta is the dominant error of the decoded value — not of
the accumulation. A decoded field therefore cannot return all 64 bits of a total,
and a comparison that needs exactness must use the quanta. Normalization is
applied once, to the assembled value.

## Floating-point policy

No cross-cohort accumulation is performed in floating point. The only floating
steps are the final decode and the single normalization, each one rounding.

`test_float_accumulation_order_sensitivity_motivates_the_integer_lane` measures
why: 4096 contributions summed in binary32 forward and backward already
disagree, and the forward sum differs from the exact value by more than `1e-8`
relative, while the integer lane returns the identical total in both orders.

Where a comparison against a monolithic reference is computed in binary64, the
bound is the quantization bound of the envelope plus the standard binary64
summation bound `n * u * sum|x|` of the reference sum itself, which usually
dominates. That bound is declared before the comparison and is not widened
afterwards.

## Dataset metadata

A produced dataset whose additive fields are decoded quantum totals declares
`representation: {"device_fixed_point_q64_v1": {...}}` with the contract
version, the accumulator width, the words per lane, the device atomic width, the
signedness, the number of merged cohorts and one entry per lane unit with its
binary scale and per-cell bound. A consumer that does not know the variant must
reject the dataset; a consumer that does can convert every stored value back to
quanta. `physical_binary64_v1` remains the representation of analytic datasets
and of any producer that assembles in host binary64; it carries no accumulator
contract, so a consumer must not assume quantum multiples there.

## Contract versions

| | Version 1 (#170) | Version 2 (#484) |
| --- | --- | --- |
| Lane layout, quantum, rounding point, decoded values | unchanged | unchanged |
| `max_cell_quanta` | `round(B * S)` | `floor(B * S + E / 2)` |
| Scale selection | from `B` alone | from `B` and the rounding reserve |
| Accuracy beyond the 63-bit scale | capped and admitted | refused |
| Contributions | one sample count for every quantity | one declared limit per quantity |
| Device sequence | wrap of `high_add + carry` undetected | detected |

Producers write version 2. A reader accepts both, because a version 1 dataset
decodes identically; its declared bound only lacks the reserve. No production
path ever wrote version 1. Its one committed dataset,
[`one-cell-cohort-fixed-point-v1.json`](../fixtures/output/one-cell-cohort-fixed-point-v1.json),
stays unchanged as the evidence of #170, and
[`one-cell-cohort-fixed-point-v2.json`](../fixtures/output/one-cell-cohort-fixed-point-v2.json)
holds the same analytic case with version 2 bounds. The document schema version
is unchanged, because the contract version travels inside the representation. A
reader that knows only version 1 rejects version 2.

## Handoff to #41

This contract is proven on the host only. #41 still has to prove, on its
production path and on a real device:

1. **Contribution limits.** Derive each `ParticleContributionLimits` value from
   the actual kernels, time steps, substeps and split contributions, for the
   deposition interval of #40. Until a deposition limit is derived it stays
   `None`, and the `kg` lane cannot be admitted. A diagnostic contribution
   counter in the qualification run can support the derivation.
2. **Quantization with binary32 operands.** The reference
   `FixedPointFormat::quantize` takes binary64. For the same binary32 value `x`,
   the WGSL quantization must return exactly the quanta of
   `quantize(f64::from(x))`. Known traps: WGSL `round` resolves ties to even
   while the reference rounds them away from zero; `u32()` of a value beyond the
   range saturates, so the two words must be split first; infinities and NaN may
   be assumed absent by the compiler, so they are detected on the bit pattern.
3. **Offered mass.** Bound the binary32 rounding of mass share, weight and
   interval, and include it in `species_inventory_kg`. This error is separate
   from the quantization error of the table above and is part of the total error
   of a cell.
4. **Atomic execution.** Prove the two-word sequence under real contention, with
   overflow and with a persistent fault, and read lanes only at completed
   boundaries.

## Handoff to #163 and #159

The scheduler of #163 owns how many particles are resident, how cohorts are cut
and in which order they run. This contract gives it:

* `CohortAccumulator` — bounded device-side lanes for one cohort, addressed by
  quantity, species mass slot, output window and cell;
* `PopulationAccumulator` — the merge target, with an explicit per-cell bound,
  exact `u128` addition and a transactional merge, so a failed cohort can be run
  again under its own index;
* the guarantee that **any** resident particle count, cohort count or completion
  order yields the same scientific result, so the scheduler may size cohorts for
  throughput; the throughput-optimal cohort size may well be smaller than the
  largest one that fits VRAM, and nothing in the scientific result depends on
  that choice;
* fail-closed admission, so a population the representation cannot serve is
  rejected at planning time rather than discovered as lost mass.

What it leaves to #163:

* the envelope describes the **complete** logical population. A bound derived
  from one cohort is too small for the assembled field;
* completeness: a field is published only when every planned cohort is merged;
* bounded output memory: a lane takes three device words, 12 bytes, for each
  quantity, species, window and cell. This fixed state belongs in the VRAM
  budget, and lanes that do not fit must be read out at window boundaries. The
  host total takes 16 bytes per touched lane plus its key.

#159 may make the lanes persistent and encoder-integrated, and #160 may pipeline
readback, only without changing the quantization point, the merge arithmetic or
the fault semantics. Asynchronous completion order is already covered by the
order independence proven here.

The hierarchical shape this implies — bounded 64-bit device lanes per cohort, an
explicit transfer at output boundaries, exact `u128` merge on the host and a
single controlled normalization — is an architecture hypothesis for #163 and
#159, not a demand for immediate production implementation.

## Acceptance mapping

| Requirement | Surface | Check |
| --- | --- | --- |
| #40 quantities classified | `ProducedQuantity::accumulation_role` | `test_accumulation_roles_separate_raw_sums_from_normalized_fields` |
| Documented scale, width, range, full-population overflow analysis | `FixedPointFormat`, `AccumulationEnvelope`, this document | `test_scalable_transport_populations_are_admissible_at_the_declared_accuracy` |
| Overflow detected, no wraparound or saturation | `DeviceAccumulatorLane` | `test_explicit_overflow_is_reported_without_saturation_or_wraparound` |
| Stress case approaching the bound, plus explicit overflow | `PopulationAccumulator` | `test_one_cell_may_hold_the_whole_inventory_up_to_the_declared_bound` |
| Monolithic vs 2 vs uneven cohorts | `CohortAccumulator`, `PopulationAccumulator` | `test_cohort_partitions_and_orders_assemble_identical_quanta` |
| Wet and dry separately attributable | `ProducedQuantity::removal_path` | `test_wet_and_dry_deposition_remain_separately_attributable` |
| Species lanes independent | `AccumulationKey::mass_slot` | `test_species_lanes_stay_independent_across_cohorts` |
| Window semantics invariant | `AccumulationKey::window_index` | `test_output_windows_stay_separate_under_cohort_partitioning` |
| Float order sensitivity measured and policy documented | this document | `test_float_accumulation_order_sensitivity_motivates_the_integer_lane` |
| Metadata records the accumulator contract | `ValueRepresentation::DeviceFixedPointQ64V1` | `test_cohort_fixture_declares_the_admitted_accumulator_contract`, `test_stored_values_that_contradict_the_accumulator_contract_fail_closed` |
| Two-word addition equals exact addition for every interleaving (#484) | `DeviceAccumulatorLane` | `test_every_interleaving_of_concurrent_contributors_is_exact`, `test_superseded_word_sequence_misses_the_wrap_of_the_carry`, `test_documented_wgsl_sequence_is_one_valid_text` |
| A rejected cohort leaves no trace and can be retried (#484) | `PopulationAccumulator::merge` | `test_faulted_late_lane_leaves_no_earlier_lane_merged`, `test_late_envelope_excess_leaves_no_earlier_lane_merged` |
| Bound and scale include the rounding reserve (#484) | `AccumulationEnvelope` | `test_legitimate_rounded_contributions_fit_the_conservative_bound`, `test_scale_admission_reserves_room_for_the_rounding` |
| Infeasible accuracy is refused (#484) | `AccumulationEnvelope::admit` | `test_accuracy_beyond_the_finest_scale_is_refused_not_capped` |
| Contribution limits are declared per quantity (#484) | `ParticleContributionLimits` | `test_deposition_contributions_must_be_declared_and_are_not_samples` |
| Usable by #159 and #163 without inventing semantics | the handoff above | the fixture and the module API |

## Reproduce

```
cargo test --test output_accumulation
cargo test --test output_accumulation_hardening
cargo test --lib output::accumulation
cargo test --lib output::dyadic
cargo test --test scientific_output
python -I scripts/output/one_cell_fixtures.py verify
```
