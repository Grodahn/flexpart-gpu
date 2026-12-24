# Additive cohort accumulation contract v1 (#170)

Issue #170 owns the numerical and scientific contract under which independently
executed particle cohorts assemble into one simulation result. The contract is
the [accumulation module](../src/output/accumulation.rs), its reference in the
[produced-output schema](../src/output/schema.rs), the
[JSON Schema](../schemas/scientific-output-v1.schema.json) and the committed
[cohort fixture](../fixtures/output/one-cell-cohort-fixed-point-v1.json).

This is a pure host-side contract: it defines representation, additivity,
overflow and readback semantics and provides their executable reference. It runs
no kernel. The evidence level is analytical/unit-level. It is not a parity claim
and not production-path evidence.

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
let previous      = atomicAdd(&low[cell], low_word(quanta));
let carry         = select(0u, 1u, previous > 0xffffffffu - low_word(quanta));
let add_high      = high_word(quanta) + carry;
let previous_high = atomicAdd(&high[cell], add_high);
if (previous_high > 0xffffffffu - add_high) { atomicOr(&fault[cell], FAULT_OVERFLOW); }
```

`DeviceAccumulatorLane` is the host-side normative model of exactly that
sequence, including its fault semantics.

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

Let `B` be the worst-case physical content of one cell and window, `N` the
number of logical particles of the complete population, `n` the number of
samples per window, `eps` the required relative accuracy and `S = 2^bits` the
quanta per unit.

* **Range**: `B * S <= 2^64 - 1`, so `bits <= floor(log2((2^64 - 1) / B))`.
* **Resolution**: every one of the at most `N * n` quantization events rounds by
  at most half a quantum, so the assembled absolute error is bounded by
  `0.5 * N * n / S`, and `0.5 * N * n / S <= eps * B` gives
  `bits >= log2(N * n / (2 * eps * B))`.

`AccumulationEnvelope::admit` selects the **largest** admissible exponent. A
range failure is detected and fails closed, whereas a quantum that is too coarse
loses mass silently, so the spare bits are spent on resolution.

`B` does not grow with the particle count. Every particle carries a share of the
released inventory, so the bound is reached when the whole inventory of one
species occupies one cell: `B = inventory` for a `kg` lane and
`B = inventory * window` for a `kg s` lane. The simulated period enters through
the inventory and the number of windows, not through the per-cell bound. The
particle count enters only the resolution requirement.

## Stress envelopes

Europe-wide runs of the #163 milestone, 14 to 21 days, a 3 h averaging window
sampled every 900 s (13 samples including both half-weighted endpoints), one
species of 1 kg released inventory and a required relative accuracy of `1e-9`:

| Logical particles | Lane | Quantization events | Admitted scale | Quantum | Error bound | Accuracy budget |
| --- | --- | --- | --- | --- | --- | --- |
| 10 000 000 | kg s | 1.3e8 | `2^50` | 8.9e-16 kg s | 5.8e-8 kg s | 1.1e-5 kg s |
| 50 000 000 | kg s | 6.5e8 | `2^50` | 8.9e-16 kg s | 2.9e-7 kg s | 1.1e-5 kg s |
| 100 000 000 | kg s | 1.3e9 | `2^50` | 8.9e-16 kg s | 5.8e-7 kg s | 1.1e-5 kg s |
| 100 000 000 | kg | 1.3e9 | `2^63` | 1.1e-19 kg | 7.0e-11 kg | 1.0e-9 kg |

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
| Cohort merged twice | rejected, so no cohort is double counted |
| Cohort format differs from the population | rejected |
| Assembled total beyond the declared bound | rejected: the envelope was wrong |
| Stored value is not a quantum multiple | the dataset is rejected |
| Stored value beyond the declared per-cell bound | the dataset is rejected |

There is no saturation and no silent wraparound anywhere on this path.

Quantum exactness is a **necessary** condition, not a complete one: far above the
quantum, every binary64 neighbour of a value is itself a multiple of the quantum.
The check bites below one unit of the lane, where it proves that a stored
additive field really is a decoded quantum total, and it always catches a
declared scale that contradicts the stored field.

## Readback and conversion

The quantum total is the normative result. Cohort lanes are merged in `u128`,
which cannot overflow for any envelope a 64-bit lane admits, so the merge itself
adds no failure mode. `FixedPointFormat::decode` converts an assembled total to
binary64; the conversion is correctly rounded and carries at most half an ulp,
which beyond `2^53` quanta is the dominant error of the decoded value — not of
the accumulation. Normalization is applied once, to the assembled value.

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

## Handoff to #163 and #159

The scheduler of #163 owns how many particles are resident, how cohorts are cut
and in which order they run. This contract gives it:

* `CohortAccumulator` — bounded device-side lanes for one cohort, addressed by
  quantity, species mass slot, output window and cell;
* `PopulationAccumulator` — the merge target, with an explicit per-cell bound and
  exact `u128` addition;
* the guarantee that **any** resident particle count, cohort count or completion
  order yields the same scientific result, so the scheduler may size cohorts for
  throughput; the throughput-optimal cohort size may well be smaller than the
  largest one that fits VRAM, and nothing in the scientific result depends on
  that choice;
* fail-closed admission, so a population the representation cannot serve is
  rejected at planning time rather than discovered as lost mass.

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
| Usable by #159 and #163 without inventing semantics | the handoff above | the fixture and the module API |

## Reproduce

```
cargo test --test output_accumulation
cargo test --lib output::accumulation
cargo test --test scientific_output
python -I scripts/output/one_cell_fixtures.py verify
```
