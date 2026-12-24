//! Additive cohort accumulation contract for produced output fields (#170).
//!
//! A simulation may be executed as several particle cohorts, because the
//! resident particle population is bounded by device memory (#163) while the
//! logical population is not. This module defines the numerical contract under
//! which independently executed cohorts assemble into one scientific result:
//! which [`ProducedQuantity`] values add at field level, how a per-sample
//! physical contribution becomes an exact integer quantum, how wide the
//! accumulator must be for a declared population, how overflow is detected, and
//! how the assembled quanta are converted back to physical values.
//!
//! # Invariant
//!
//! Partitioning a logical population changes neither particle identity, mass
//! partitioning, species, release times nor output-window semantics
//! (#168, #169, #27, #40). A cohort is a subset of the same release, never a
//! separately normalized run: no cohort is scaled to the full released
//! inventory, and no cohort-local normalization is applied before the
//! population is assembled.
//!
//! Consequently, for the same logical particles and the same sampling
//! decisions, the assembled quantum total of an additive field is **identical**
//! for a monolithic accumulation, two cohorts, many uneven cohorts, and any
//! completion order. This holds because
//!
//! 1. quantization happens once per particle sample, before any accumulation,
//!    so a cohort boundary never introduces a rounding step of its own;
//! 2. the accumulation itself is exact integer addition, which is associative
//!    and commutative.
//!
//! Quantizing cohort subtotals instead would break the invariant: the result
//! would then depend on how the population was cut. The contract therefore
//! fixes the quantization point, not only the accumulator width.
//!
//! # Representation
//!
//! WGSL exposes 32-bit atomics only, so one accumulator lane is a pair of
//! `atomic<u32>` words plus a fault word:
//!
//! ```text
//! let previous = atomicAdd(&low[cell], low_words(quanta));
//! let carry    = select(0u, 1u, previous > 0xffffffffu - low_words(quanta));
//! let add_high = high_words(quanta) + carry;
//! let previous_high = atomicAdd(&high[cell], add_high);
//! if (previous_high > 0xffffffffu - add_high) { atomicOr(&fault[cell], FAULT_OVERFLOW); }
//! ```
//!
//! [`DeviceAccumulatorLane`] is the host-side normative model of exactly that
//! sequence, including its fault semantics. The lane is unsigned: every
//! additive produced quantity is a non-negative extensive quantity, and a
//! negative or non-finite contribution is a producer defect that must be
//! rejected, not represented.
//!
//! # Scope
//!
//! This module is the contract and its executable reference, not the production
//! kernel. #41 owns the production gridding and period averaging and must honor
//! this contract instead of choosing its own width, scale or overflow behavior;
//! #159 owns persistent gridding buffers and #163 the cohort scheduler. The
//! existing `u32` mass atomic of `src/gpu/gridding.rs`, which saturates at
//! `0xffffffff`, does not satisfy this contract and is superseded by it.

use std::collections::{BTreeMap, BTreeSet};

use serde::{Deserialize, Serialize};
use thiserror::Error;

use super::schema::{PhysicalUnit, ProducedQuantity};

/// Version of the accumulation contract defined by this module.
///
/// A produced dataset records this version so a consumer can decide whether it
/// is able to interpret the stored quanta at all.
pub const ACCUMULATION_CONTRACT_VERSION: u32 = 1;

/// Width of one accumulator lane [bit].
pub const ACCUMULATOR_WIDTH_BITS: u32 = 64;

/// Number of device words that carry one accumulator lane.
pub const ACCUMULATOR_LANE_WORDS: u32 = 2;

/// Width of the atomic integer available in WGSL [bit].
pub const DEVICE_ATOMIC_WIDTH_BITS: u32 = 32;

/// Largest binary scale exponent a lane can carry.
///
/// At `2^-63` of the unit a full lane still holds two units, so the scale is
/// usable; a finer one would leave less than one unit of range and is refused.
pub const MAX_SCALE_EXPONENT_BITS: u32 = 63;

/// No fault was observed on a lane.
pub const FAULT_NONE: u32 = 0;

/// The lane exceeded its 64-bit range.
pub const FAULT_OVERFLOW: u32 = 1 << 0;

/// A contribution exceeded the representable range before accumulation.
pub const FAULT_RANGE: u32 = 1 << 1;

/// A negative contribution was offered to an unsigned extensive accumulator.
pub const FAULT_NEGATIVE: u32 = 1 << 2;

/// A non-finite contribution was offered.
pub const FAULT_NONFINITE: u32 = 1 << 3;

/// Role of a produced quantity in cross-cohort accumulation.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AccumulationRole {
    /// An extensive quantity that cohorts accumulate directly as exact integer
    /// quanta. Cohort sums are exact and order independent.
    AdditiveQuanta,
    /// A field normalized by cell volume, cell area or window duration. It is
    /// linear in its additive source and therefore mathematically additive, but
    /// it is derived **once** from the assembled population total so that no
    /// cohort-dependent division or rounding enters the published field.
    NormalizedAfterAssembly,
}

/// Physical unit of an accumulator lane.
///
/// Only the two raw extensive units of the #40 contract are accumulated.
/// Normalized units are never accumulated, so they have no lane.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AccumulatedUnit {
    /// Mass [kg]: deposited mass and the airborne mass snapshot.
    Kilogram,
    /// Airborne mass residence-time integral [kg s].
    KilogramSecond,
}

impl AccumulatedUnit {
    /// The produced unit this lane stores.
    #[must_use]
    pub const fn physical_unit(self) -> PhysicalUnit {
        match self {
            AccumulatedUnit::Kilogram => PhysicalUnit::Kilogram,
            AccumulatedUnit::KilogramSecond => PhysicalUnit::KilogramSecond,
        }
    }

    /// The lane unit of a produced unit, if that unit is accumulated at all.
    #[must_use]
    pub const fn from_physical_unit(unit: PhysicalUnit) -> Option<Self> {
        match unit {
            PhysicalUnit::Kilogram => Some(AccumulatedUnit::Kilogram),
            PhysicalUnit::KilogramSecond => Some(AccumulatedUnit::KilogramSecond),
            PhysicalUnit::KilogramPerCubicMeter | PhysicalUnit::KilogramPerSquareMeter => None,
        }
    }
}

impl ProducedQuantity {
    /// How this quantity behaves under cohort partitioning.
    ///
    /// Raw extensive quantities accumulate; normalized fields are derived from
    /// the assembled raw field. Downstream non-linear quantities such as dose,
    /// risk class or route cost are not produced output at all and therefore
    /// have no role here: they may only be evaluated on a complete field.
    #[must_use]
    pub const fn accumulation_role(self) -> AccumulationRole {
        match self {
            ProducedQuantity::AirborneMassResidenceTime
            | ProducedQuantity::AirborneMassInstant
            | ProducedQuantity::WetDepositionMass
            | ProducedQuantity::DryDepositionMass => AccumulationRole::AdditiveQuanta,
            ProducedQuantity::AirborneMassConcentration
            | ProducedQuantity::WetDepositionAreaDensity
            | ProducedQuantity::DryDepositionAreaDensity => {
                AccumulationRole::NormalizedAfterAssembly
            }
        }
    }

    /// Lane unit this quantity is accumulated in, directly or through its
    /// additive source.
    #[must_use]
    pub const fn accumulated_unit(self) -> AccumulatedUnit {
        match self {
            ProducedQuantity::AirborneMassResidenceTime
            | ProducedQuantity::AirborneMassConcentration => AccumulatedUnit::KilogramSecond,
            ProducedQuantity::AirborneMassInstant
            | ProducedQuantity::WetDepositionMass
            | ProducedQuantity::WetDepositionAreaDensity
            | ProducedQuantity::DryDepositionMass
            | ProducedQuantity::DryDepositionAreaDensity => AccumulatedUnit::Kilogram,
        }
    }
}

/// Fixed-point format of one accumulator lane.
///
/// One quantum is `2^-scale_exponent_bits` of [`AccumulatedUnit`]. A binary
/// scale keeps the scaling step itself exact in binary64: multiplying by a
/// power of two changes only the exponent, so the single rounding of
/// [`FixedPointFormat::quantize`] is the complete quantization error.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct FixedPointFormat {
    unit: AccumulatedUnit,
    scale_exponent_bits: u32,
}

impl FixedPointFormat {
    /// Build a format from its lane unit and binary scale exponent.
    ///
    /// # Errors
    ///
    /// Rejects an exponent above [`MAX_SCALE_EXPONENT_BITS`], which would leave
    /// no usable range.
    pub fn new(unit: AccumulatedUnit, scale_exponent_bits: u32) -> Result<Self, AccumulationError> {
        if scale_exponent_bits > MAX_SCALE_EXPONENT_BITS {
            return Err(AccumulationError::ScaleExponent {
                bits: scale_exponent_bits,
            });
        }
        Ok(Self {
            unit,
            scale_exponent_bits,
        })
    }

    /// Lane unit.
    #[must_use]
    pub const fn unit(&self) -> AccumulatedUnit {
        self.unit
    }

    /// Binary scale exponent: quanta per unit is `2^bits`.
    #[must_use]
    pub const fn scale_exponent_bits(&self) -> u32 {
        self.scale_exponent_bits
    }

    /// Quanta per unit, `2^bits`.
    #[must_use]
    pub fn quanta_per_unit(&self) -> f64 {
        exp2(self.scale_exponent_bits)
    }

    /// Physical value of one quantum, `2^-bits` of the unit.
    #[must_use]
    pub fn quantum(&self) -> f64 {
        1.0 / self.quanta_per_unit()
    }

    /// Largest physical value a full lane can hold.
    #[must_use]
    pub fn max_representable(&self) -> f64 {
        MAX_LANE_QUANTA_F64 * self.quantum()
    }

    /// Quantize one per-sample physical contribution.
    ///
    /// This is the only rounding step of the whole accumulation path, and it
    /// must be applied to the individual sample contribution, never to a cohort
    /// subtotal.
    ///
    /// # Errors
    ///
    /// Rejects non-finite, negative and out-of-range contributions instead of
    /// clamping them.
    pub fn quantize(&self, value: f64) -> Result<u64, AccumulationError> {
        if !value.is_finite() {
            return Err(AccumulationError::NonFinite { value });
        }
        if value < 0.0 {
            return Err(AccumulationError::Negative { value });
        }
        let scaled = (value * self.quanta_per_unit()).round();
        if scaled >= LANE_MODULUS_F64 {
            return Err(AccumulationError::RangeExceeded {
                value,
                max: self.max_representable(),
            });
        }
        // The guard above proves 0 <= scaled < 2^64, and `round` leaves no
        // fractional part, so the conversion is exact.
        #[allow(clippy::cast_possible_truncation, clippy::cast_sign_loss)]
        Ok(scaled as u64)
    }

    /// Convert an assembled quantum total back to a physical value.
    ///
    /// The quantum total is the normative result. Its binary64 image is
    /// correctly rounded and therefore carries at most half an ulp; beyond
    /// `2^53` quanta that rounding, not the accumulation, is the dominant
    /// error of the decoded value.
    #[must_use]
    pub fn decode(&self, quanta: u128) -> f64 {
        // A quantum total is a magnitude, never an index; the documented
        // rounding above is the contract.
        #[allow(clippy::cast_precision_loss)]
        let magnitude = quanta as f64;
        magnitude * self.quantum()
    }

    /// Whether a stored physical value is an exact multiple of one quantum.
    ///
    /// Produced additive fields are decoded quantum totals, so a value that is
    /// not a representable multiple cannot have come from this accumulator.
    #[must_use]
    pub fn is_exact_multiple(&self, value: f64) -> bool {
        match self.quantize(value) {
            Ok(quanta) => (self.decode(u128::from(quanta)) - value).abs() == 0.0,
            Err(_) => false,
        }
    }
}

/// Supported population envelope for one species and accumulator lane.
///
/// The worst-case content of a single cell and window does **not** follow from
/// the particle count: it is bounded by the released inventory, because every
/// particle carries a share of that inventory and the bound is reached when the
/// whole inventory occupies one cell. The particle count enters the *resolution*
/// requirement instead, through the number of quantization events.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AccumulationEnvelope {
    /// Total released inventory of one species over the simulation [kg].
    pub species_inventory_kg: f64,
    /// Longest averaging window of the run [s].
    pub longest_window_s: f64,
    /// Number of logical particles of the complete population, over all
    /// cohorts.
    pub logical_particle_count: u64,
    /// Samples contributing to one window, FLEXPART `LOUTAVER/LOUTSAMPLE`.
    pub samples_per_window: u32,
    /// Relative accuracy required of an assembled field, measured against the
    /// worst-case cell content.
    pub relative_accuracy: f64,
}

impl AccumulationEnvelope {
    /// Worst-case physical content of one cell and window in a lane unit.
    ///
    /// For [`AccumulatedUnit::Kilogram`] the bound is the released inventory:
    /// deposited mass and airborne mass are both shares of it. For
    /// [`AccumulatedUnit::KilogramSecond`] the bound is the inventory held in
    /// one cell for the whole window.
    #[must_use]
    pub fn worst_case_cell_value(&self, unit: AccumulatedUnit) -> f64 {
        match unit {
            AccumulatedUnit::Kilogram => self.species_inventory_kg,
            AccumulatedUnit::KilogramSecond => self.species_inventory_kg * self.longest_window_s,
        }
    }

    /// Number of quantization events that can contribute to one cell and
    /// window: every logical particle, at every sample of the window.
    #[must_use]
    pub fn quantization_events(&self) -> u128 {
        u128::from(self.logical_particle_count) * u128::from(self.samples_per_window)
    }

    /// Absolute error bound of the assembled field from quantization alone.
    ///
    /// Every event rounds by at most half a quantum, and the bound assumes the
    /// worst case that all of them round in the same direction.
    #[must_use]
    pub fn quantization_error_bound(&self, format: &FixedPointFormat) -> f64 {
        // The event count of a supported population is far below 2^53.
        #[allow(clippy::cast_precision_loss)]
        let events = self.quantization_events() as f64;
        0.5 * events * format.quantum()
    }

    /// Largest quantum total the declared envelope can produce in one cell.
    ///
    /// # Errors
    ///
    /// Rejects an envelope whose worst case does not fit a lane.
    pub fn max_cell_quanta(&self, format: &FixedPointFormat) -> Result<u64, AccumulationError> {
        format.quantize(self.worst_case_cell_value(format.unit()))
    }

    /// Smallest binary scale that still meets [`Self::relative_accuracy`].
    ///
    /// The requirement is `0.5 * events * 2^-bits <= accuracy * bound`, so
    /// `bits >= log2(events / (2 * accuracy * bound))`.
    ///
    /// # Errors
    ///
    /// Rejects a degenerate envelope: a non-positive inventory, window,
    /// accuracy or sample count.
    pub fn minimum_scale_exponent_bits(
        &self,
        unit: AccumulatedUnit,
    ) -> Result<u32, AccumulationError> {
        let bound = self.checked_bound(unit)?;
        // The event count of a supported population is far below 2^53.
        #[allow(clippy::cast_precision_loss)]
        let events = self.quantization_events() as f64;
        let required = events / (2.0 * self.relative_accuracy * bound);
        if !required.is_finite() {
            return Err(AccumulationError::DegenerateEnvelope {
                message: "the resolution requirement is not finite",
            });
        }
        Ok(ceil_log2(required))
    }

    /// Largest binary scale whose worst case still fits one lane.
    ///
    /// The requirement is `bound * 2^bits <= 2^64 - 1`.
    ///
    /// # Errors
    ///
    /// Rejects a degenerate envelope, and an inventory so large that not even a
    /// quantum of one unit fits the lane.
    pub fn maximum_scale_exponent_bits(
        &self,
        unit: AccumulatedUnit,
    ) -> Result<u32, AccumulationError> {
        let bound = self.checked_bound(unit)?;
        let available = MAX_LANE_QUANTA_F64 / bound;
        if available < 1.0 {
            return Err(AccumulationError::DegenerateEnvelope {
                message: "the worst case of one cell does not fit a 64-bit lane",
            });
        }
        Ok(floor_log2(available))
    }

    /// Select the format of this envelope: the finest scale that still fits.
    ///
    /// Choosing the maximum admissible scale maximizes resolution inside the
    /// proven range, so the quantization error bound is as small as the
    /// representation allows.
    ///
    /// # Errors
    ///
    /// Rejects an envelope whose range and resolution requirements cannot be
    /// met at the same time. That is a scientific decision, not a rounding
    /// detail: the population, the window or the accuracy claim must change,
    /// and the accumulator must not silently lose mass instead.
    pub fn admit(&self, unit: AccumulatedUnit) -> Result<FixedPointFormat, AccumulationError> {
        let minimum = self.minimum_scale_exponent_bits(unit)?;
        let maximum = self.maximum_scale_exponent_bits(unit)?;
        if minimum > maximum {
            return Err(AccumulationError::InfeasibleEnvelope { minimum, maximum });
        }
        FixedPointFormat::new(unit, maximum)
    }

    /// Check a format that was chosen elsewhere against this envelope.
    ///
    /// # Errors
    ///
    /// Rejects a format that cannot represent the worst case, or whose quantum
    /// is too coarse for the declared accuracy.
    pub fn admit_format(&self, format: &FixedPointFormat) -> Result<(), AccumulationError> {
        let minimum = self.minimum_scale_exponent_bits(format.unit())?;
        let maximum = self.maximum_scale_exponent_bits(format.unit())?;
        let bits = format.scale_exponent_bits();
        if bits < minimum || bits > maximum {
            return Err(AccumulationError::FormatOutsideEnvelope {
                bits,
                minimum,
                maximum,
            });
        }
        Ok(())
    }

    fn checked_bound(&self, unit: AccumulatedUnit) -> Result<f64, AccumulationError> {
        let degenerate = |message: &'static str| AccumulationError::DegenerateEnvelope { message };
        if !(self.species_inventory_kg.is_finite() && self.species_inventory_kg > 0.0) {
            return Err(degenerate("the released inventory must be positive"));
        }
        if !(self.longest_window_s.is_finite() && self.longest_window_s > 0.0) {
            return Err(degenerate("the longest window must be positive"));
        }
        if !(self.relative_accuracy.is_finite()
            && self.relative_accuracy > 0.0
            && self.relative_accuracy < 1.0)
        {
            return Err(degenerate("the relative accuracy must lie in (0, 1)"));
        }
        if self.logical_particle_count == 0 || self.samples_per_window == 0 {
            return Err(degenerate(
                "the population and the sample count must be positive",
            ));
        }
        Ok(self.worst_case_cell_value(unit))
    }
}

/// One 64-bit accumulator lane as two device words plus a fault word.
///
/// The lane is the host-side normative model of the WGSL sequence documented at
/// the module level: the same carry arithmetic, the same fault bits, and no
/// saturation. A faulted lane never yields a value.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct DeviceAccumulatorLane {
    low: u32,
    high: u32,
    fault: u32,
}

impl DeviceAccumulatorLane {
    /// An empty, unfaulted lane.
    #[must_use]
    pub const fn new() -> Self {
        Self {
            low: 0,
            high: 0,
            fault: FAULT_NONE,
        }
    }

    /// Low device word.
    #[must_use]
    pub const fn low_word(&self) -> u32 {
        self.low
    }

    /// High device word.
    #[must_use]
    pub const fn high_word(&self) -> u32 {
        self.high
    }

    /// Fault word; zero means the lane is usable.
    #[must_use]
    pub const fn fault(&self) -> u32 {
        self.fault
    }

    /// Whether any fault bit is set.
    #[must_use]
    pub const fn is_faulted(&self) -> bool {
        self.fault != FAULT_NONE
    }

    /// Current quantum total of the lane, ignoring its fault state.
    #[must_use]
    pub const fn raw_quanta(&self) -> u64 {
        ((self.high as u64) << 32) | self.low as u64
    }

    /// Quantum total of an unfaulted lane.
    ///
    /// # Errors
    ///
    /// A faulted lane is rejected: its content is not a scientific result.
    pub fn quanta(&self) -> Result<u64, AccumulationError> {
        if self.is_faulted() {
            return Err(AccumulationError::FaultedLane { fault: self.fault });
        }
        Ok(self.raw_quanta())
    }

    /// Add one quantized contribution through the two-word carry sequence.
    ///
    /// # Errors
    ///
    /// On overflow the lane is marked [`FAULT_OVERFLOW`] and the error is
    /// returned. The words keep their wrapped value, exactly as the device
    /// leaves them, because the fault word, not the content, is what makes the
    /// cell unusable. There is no saturation and no silent wraparound.
    pub fn add_quanta(&mut self, quanta: u64) -> Result<(), AccumulationError> {
        #[allow(clippy::cast_possible_truncation)]
        let low_add = quanta as u32;
        #[allow(clippy::cast_possible_truncation)]
        let high_add = (quanta >> 32) as u32;
        let (low, low_carried) = self.low.overflowing_add(low_add);
        self.low = low;
        let carry = u32::from(low_carried);
        let (high, high_carried) = self.high.overflowing_add(high_add);
        let (high, carry_carried) = high.overflowing_add(carry);
        self.high = high;
        if high_carried || carry_carried {
            self.fault |= FAULT_OVERFLOW;
            return Err(AccumulationError::LaneOverflow { quanta });
        }
        Ok(())
    }

    /// Record a rejected contribution on the lane.
    ///
    /// The device cannot propagate a `Result`, so a contribution it refuses is
    /// recorded in the fault word and surfaces at readback.
    pub fn record_fault(&mut self, fault: u32) {
        self.fault |= fault;
    }
}

/// Identity of one accumulator lane.
///
/// The key carries the species mass slot rather than the species id so that a
/// lane maps directly onto a device buffer offset, and so that species lanes
/// are provably disjoint: two species can neither alias nor overflow into each
/// other.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AccumulationKey {
    /// Produced quantity of the lane; it must be additive.
    pub quantity: ProducedQuantity,
    /// Zero-based particle mass lane of the species (#10).
    pub mass_slot: u8,
    /// Output window this lane belongs to.
    pub window_index: u32,
    /// Flattened output-grid cell index.
    pub cell_index: u32,
}

/// Accumulator of one cohort, as the device holds it.
#[derive(Debug, Clone, PartialEq)]
pub struct CohortAccumulator {
    cohort_index: u32,
    format: FixedPointFormat,
    lanes: BTreeMap<AccumulationKey, DeviceAccumulatorLane>,
}

impl CohortAccumulator {
    /// An empty accumulator for one cohort of the population.
    #[must_use]
    pub fn new(cohort_index: u32, format: FixedPointFormat) -> Self {
        Self {
            cohort_index,
            format,
            lanes: BTreeMap::new(),
        }
    }

    /// Position of this cohort in the partition.
    #[must_use]
    pub const fn cohort_index(&self) -> u32 {
        self.cohort_index
    }

    /// Fixed-point format of every lane.
    #[must_use]
    pub const fn format(&self) -> &FixedPointFormat {
        &self.format
    }

    /// Lanes in key order.
    pub fn lanes(&self) -> impl Iterator<Item = (&AccumulationKey, &DeviceAccumulatorLane)> + '_ {
        self.lanes.iter()
    }

    /// One lane, if it was touched.
    #[must_use]
    pub fn lane(&self, key: &AccumulationKey) -> Option<&DeviceAccumulatorLane> {
        self.lanes.get(key)
    }

    /// Union of all fault words.
    #[must_use]
    pub fn fault_mask(&self) -> u32 {
        self.lanes
            .values()
            .fold(FAULT_NONE, |mask, lane| mask | lane.fault())
    }

    /// Accumulate one per-sample physical contribution.
    ///
    /// The contribution is quantized first and accumulated afterwards, which is
    /// what makes the assembled total independent of the cohort partition.
    ///
    /// # Errors
    ///
    /// Rejects a non-additive quantity, a quantity whose lane unit differs from
    /// the format, and any contribution the format refuses. A refused
    /// contribution is recorded in the lane's fault word, so a producer that
    /// ignores the error still cannot publish the cell.
    pub fn add_sample(
        &mut self,
        key: AccumulationKey,
        value: f64,
    ) -> Result<(), AccumulationError> {
        self.check_key(&key)?;
        let quanta = match self.format.quantize(value) {
            Ok(quanta) => quanta,
            Err(error) => {
                self.lanes
                    .entry(key)
                    .or_default()
                    .record_fault(error.fault_bit());
                return Err(error);
            }
        };
        self.lanes.entry(key).or_default().add_quanta(quanta)
    }

    /// Accumulate an already quantized contribution.
    ///
    /// # Errors
    ///
    /// As [`CohortAccumulator::add_sample`], without the quantization step.
    pub fn add_quanta(
        &mut self,
        key: AccumulationKey,
        quanta: u64,
    ) -> Result<(), AccumulationError> {
        self.check_key(&key)?;
        self.lanes.entry(key).or_default().add_quanta(quanta)
    }

    fn check_key(&self, key: &AccumulationKey) -> Result<(), AccumulationError> {
        if key.quantity.accumulation_role() != AccumulationRole::AdditiveQuanta {
            return Err(AccumulationError::NonAdditive {
                quantity: key.quantity,
            });
        }
        if key.quantity.accumulated_unit() != self.format.unit() {
            return Err(AccumulationError::UnitMismatch {
                quantity: key.quantity,
                unit: self.format.unit(),
            });
        }
        Ok(())
    }
}

/// Assembled accumulator of the complete logical population.
///
/// Cohort lanes are merged in `u128`, which cannot overflow for any envelope a
/// 64-bit lane admits, so the merge itself adds no failure mode. The declared
/// envelope bound is still enforced: a total beyond it means the envelope was
/// wrong, and the dataset is rejected rather than published.
#[derive(Debug, Clone, PartialEq)]
pub struct PopulationAccumulator {
    format: FixedPointFormat,
    max_cell_quanta: u64,
    merged_cohorts: BTreeSet<u32>,
    totals: BTreeMap<AccumulationKey, u128>,
}

impl PopulationAccumulator {
    /// An empty population accumulator with an explicit per-cell bound.
    #[must_use]
    pub fn new(format: FixedPointFormat, max_cell_quanta: u64) -> Self {
        Self {
            format,
            max_cell_quanta,
            merged_cohorts: BTreeSet::new(),
            totals: BTreeMap::new(),
        }
    }

    /// Derive format and bound from a declared envelope.
    ///
    /// # Errors
    ///
    /// Rejects an envelope that no 64-bit lane can serve at the declared
    /// accuracy.
    pub fn from_envelope(
        envelope: &AccumulationEnvelope,
        unit: AccumulatedUnit,
    ) -> Result<Self, AccumulationError> {
        let format = envelope.admit(unit)?;
        let max_cell_quanta = envelope.max_cell_quanta(&format)?;
        Ok(Self::new(format, max_cell_quanta))
    }

    /// Fixed-point format of the assembled totals.
    #[must_use]
    pub const fn format(&self) -> &FixedPointFormat {
        &self.format
    }

    /// Largest quantum total one cell may reach under the declared envelope.
    #[must_use]
    pub const fn max_cell_quanta(&self) -> u64 {
        self.max_cell_quanta
    }

    /// Number of merged cohorts.
    #[must_use]
    pub fn merged_cohort_count(&self) -> usize {
        self.merged_cohorts.len()
    }

    /// Assembled totals in key order.
    pub fn totals(&self) -> impl Iterator<Item = (&AccumulationKey, &u128)> + '_ {
        self.totals.iter()
    }

    /// Assembled quantum total of one lane; an untouched lane is zero.
    #[must_use]
    pub fn total_quanta(&self, key: &AccumulationKey) -> u128 {
        self.totals.get(key).copied().unwrap_or_default()
    }

    /// Assembled physical value of one lane in the lane unit.
    #[must_use]
    pub fn physical(&self, key: &AccumulationKey) -> f64 {
        self.format.decode(self.total_quanta(key))
    }

    /// Normalize an assembled lane once, after the population is complete.
    ///
    /// The divisor is the product of the geometric and temporal normalization
    /// of #40: cell volume and window duration for concentration, cell area for
    /// a deposition density. Normalizing here, and only here, keeps the
    /// published field independent of the cohort partition.
    ///
    /// # Errors
    ///
    /// Rejects a non-positive or non-finite divisor.
    pub fn normalized(
        &self,
        key: &AccumulationKey,
        divisor: f64,
    ) -> Result<f64, AccumulationError> {
        if !(divisor.is_finite() && divisor > 0.0) {
            return Err(AccumulationError::Normalization { divisor });
        }
        Ok(self.physical(key) / divisor)
    }

    /// Merge one cohort's lanes into the population.
    ///
    /// # Errors
    ///
    /// Rejects a format mismatch, a cohort that was merged before, a faulted
    /// lane, and a total beyond the declared envelope. Every one of these is a
    /// fail-closed rejection: no partial result is published.
    pub fn merge(&mut self, cohort: &CohortAccumulator) -> Result<(), AccumulationError> {
        if cohort.format() != &self.format {
            return Err(AccumulationError::FormatMismatch {
                expected: self.format,
                found: *cohort.format(),
            });
        }
        if !self.merged_cohorts.insert(cohort.cohort_index()) {
            return Err(AccumulationError::DuplicateCohort {
                cohort_index: cohort.cohort_index(),
            });
        }
        for (key, lane) in cohort.lanes() {
            let quanta = u128::from(lane.quanta()?);
            let total = self.totals.entry(*key).or_default();
            *total += quanta;
            if *total > u128::from(self.max_cell_quanta) {
                return Err(AccumulationError::EnvelopeExceeded {
                    quanta: *total,
                    max: self.max_cell_quanta,
                });
            }
        }
        Ok(())
    }
}

/// One accumulator lane of a produced dataset, as its metadata declares it.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AccumulationLaneRef {
    /// Lane unit; one dataset may carry a `kg` and a `kg s` lane at once.
    pub unit: AccumulatedUnit,
    /// Binary scale exponent of one quantum of this lane.
    pub scale_exponent_bits: u32,
    /// Largest quantum total the declared envelope admits per cell.
    pub max_cell_quanta: u64,
}

impl AccumulationLaneRef {
    /// Describe the lane of an assembled population accumulator.
    #[must_use]
    pub fn of(population: &PopulationAccumulator) -> Self {
        Self {
            unit: population.format().unit(),
            scale_exponent_bits: population.format().scale_exponent_bits(),
            max_cell_quanta: population.max_cell_quanta(),
        }
    }

    /// The fixed-point format of this lane.
    ///
    /// # Errors
    ///
    /// Rejects a scale this implementation cannot honor and an empty bound.
    pub fn format(&self) -> Result<FixedPointFormat, AccumulationError> {
        if self.max_cell_quanta == 0 {
            return Err(AccumulationError::DegenerateEnvelope {
                message: "a declared lane needs a positive per-cell bound",
            });
        }
        FixedPointFormat::new(self.unit, self.scale_exponent_bits)
    }

    /// Largest physical value this lane may carry.
    ///
    /// # Errors
    ///
    /// As [`AccumulationLaneRef::format`].
    pub fn max_value(&self) -> Result<f64, AccumulationError> {
        Ok(self.format()?.decode(u128::from(self.max_cell_quanta)))
    }
}

/// Machine-readable accumulator contract recorded in a produced dataset.
///
/// A consumer needs every field below to interpret a stored value: without the
/// scale of its lane it cannot tell quanta from physical units, and without the
/// contract version it cannot tell whether its own reader matches the producer.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AccumulationContractRef {
    /// Version of this contract; see [`ACCUMULATION_CONTRACT_VERSION`].
    pub contract_version: u32,
    /// Accumulator width [bit]; see [`ACCUMULATOR_WIDTH_BITS`].
    pub width_bits: u32,
    /// Device words per lane; see [`ACCUMULATOR_LANE_WORDS`].
    pub lane_words: u32,
    /// Width of the device atomic the lane is built from.
    pub device_atomic_width_bits: u32,
    /// Whether the accumulator is signed; additive output quantities are not.
    pub signed: bool,
    /// Number of cohorts whose lanes were merged into this dataset.
    pub merged_cohort_count: u32,
    /// One entry per accumulated unit the dataset stores.
    pub lanes: Vec<AccumulationLaneRef>,
}

impl AccumulationContractRef {
    /// Describe a dataset assembled from the given lanes.
    #[must_use]
    pub fn new(merged_cohort_count: u32, lanes: Vec<AccumulationLaneRef>) -> Self {
        Self {
            contract_version: ACCUMULATION_CONTRACT_VERSION,
            width_bits: ACCUMULATOR_WIDTH_BITS,
            lane_words: ACCUMULATOR_LANE_WORDS,
            device_atomic_width_bits: DEVICE_ATOMIC_WIDTH_BITS,
            signed: false,
            merged_cohort_count,
            lanes,
        }
    }

    /// The declared lane of one unit, if the dataset carries it.
    #[must_use]
    pub fn lane(&self, unit: AccumulatedUnit) -> Option<&AccumulationLaneRef> {
        self.lanes.iter().find(|lane| lane.unit == unit)
    }

    /// Check the parts of the contract that do not depend on the stored fields.
    ///
    /// # Errors
    ///
    /// Rejects a reference whose width, lane layout, signedness or contract
    /// version this implementation cannot honor, a dataset without a cohort or
    /// a lane, a repeated lane unit, and an unusable lane scale.
    pub fn validate(&self) -> Result<(), AccumulationError> {
        if self.contract_version != ACCUMULATION_CONTRACT_VERSION {
            return Err(AccumulationError::ContractVersion {
                version: self.contract_version,
            });
        }
        if self.width_bits != ACCUMULATOR_WIDTH_BITS
            || self.lane_words != ACCUMULATOR_LANE_WORDS
            || self.device_atomic_width_bits != DEVICE_ATOMIC_WIDTH_BITS
            || self.signed
        {
            return Err(AccumulationError::LaneLayout {
                width_bits: self.width_bits,
                lane_words: self.lane_words,
                device_atomic_width_bits: self.device_atomic_width_bits,
                signed: self.signed,
            });
        }
        if self.merged_cohort_count == 0 || self.lanes.is_empty() {
            return Err(AccumulationError::DegenerateEnvelope {
                message: "a dataset needs at least one cohort and one declared lane",
            });
        }
        let mut units = BTreeSet::new();
        for lane in &self.lanes {
            if !units.insert(lane.unit) {
                return Err(AccumulationError::DuplicateLane { unit: lane.unit });
            }
            lane.format()?;
        }
        Ok(())
    }
}

/// Rejection of an accumulation contract, a contribution or a merge.
#[derive(Debug, Clone, Copy, PartialEq, Error)]
pub enum AccumulationError {
    /// The binary scale exponent leaves no usable range.
    #[error("scale exponent {bits} exceeds the 63-bit lane limit")]
    ScaleExponent {
        /// Declared exponent.
        bits: u32,
    },
    /// A contribution was not a finite number.
    #[error("non-finite contribution {value}")]
    NonFinite {
        /// Offered contribution.
        value: f64,
    },
    /// A negative contribution was offered to an unsigned extensive lane.
    #[error("negative contribution {value} to an unsigned accumulator")]
    Negative {
        /// Offered contribution.
        value: f64,
    },
    /// A single contribution already exceeds the lane range.
    #[error("contribution {value} exceeds the representable maximum {max}")]
    RangeExceeded {
        /// Offered contribution.
        value: f64,
        /// Largest representable physical value.
        max: f64,
    },
    /// A lane exceeded its 64-bit range.
    #[error("lane overflow while adding {quanta} quanta")]
    LaneOverflow {
        /// Contribution that overflowed the lane.
        quanta: u64,
    },
    /// A faulted lane was read.
    #[error("faulted accumulator lane (fault word {fault:#010x})")]
    FaultedLane {
        /// Union of the lane's fault bits.
        fault: u32,
    },
    /// A cohort used a different fixed-point format.
    #[error("cohort format {found:?} differs from the population format {expected:?}")]
    FormatMismatch {
        /// Format of the population accumulator.
        expected: FixedPointFormat,
        /// Format of the merged cohort.
        found: FixedPointFormat,
    },
    /// The same cohort was merged twice.
    #[error("cohort {cohort_index} was merged before")]
    DuplicateCohort {
        /// Position of the cohort in the partition.
        cohort_index: u32,
    },
    /// An assembled total exceeds the declared envelope.
    #[error("assembled total {quanta} quanta exceeds the declared bound {max}")]
    EnvelopeExceeded {
        /// Assembled total.
        quanta: u128,
        /// Declared per-cell bound.
        max: u64,
    },
    /// The envelope cannot be served at the declared accuracy.
    #[error(
        "no scale serves the envelope: resolution needs {minimum} bits, range allows {maximum}"
    )]
    InfeasibleEnvelope {
        /// Smallest exponent the accuracy requires.
        minimum: u32,
        /// Largest exponent the range allows.
        maximum: u32,
    },
    /// A declared format lies outside the envelope it claims to serve.
    #[error("scale {bits} lies outside the admissible range [{minimum}, {maximum}]")]
    FormatOutsideEnvelope {
        /// Declared exponent.
        bits: u32,
        /// Smallest admissible exponent.
        minimum: u32,
        /// Largest admissible exponent.
        maximum: u32,
    },
    /// The envelope itself is not a physical configuration.
    #[error("degenerate accumulation envelope: {message}")]
    DegenerateEnvelope {
        /// What is missing or non-physical.
        message: &'static str,
    },
    /// A non-additive quantity was offered to an accumulator.
    #[error("{quantity:?} is normalized after assembly and must not be accumulated")]
    NonAdditive {
        /// Offered quantity.
        quantity: ProducedQuantity,
    },
    /// A quantity's lane unit differs from the accumulator's.
    #[error("{quantity:?} is not accumulated in {unit:?}")]
    UnitMismatch {
        /// Offered quantity.
        quantity: ProducedQuantity,
        /// Lane unit of the accumulator.
        unit: AccumulatedUnit,
    },
    /// A normalization divisor was not positive and finite.
    #[error("normalization divisor {divisor} must be positive and finite")]
    Normalization {
        /// Offered divisor.
        divisor: f64,
    },
    /// The dataset declares an accumulator contract version that is not this
    /// one.
    #[error("unsupported accumulation contract version {version}")]
    ContractVersion {
        /// Declared version.
        version: u32,
    },
    /// The dataset declares the same lane unit twice.
    #[error("the accumulation contract declares the {unit:?} lane twice")]
    DuplicateLane {
        /// Repeated lane unit.
        unit: AccumulatedUnit,
    },
    /// The declared lane layout is not the one this contract defines.
    #[error(
        "lane layout {width_bits} bits in {lane_words} words of {device_atomic_width_bits} bits \
         (signed {signed}) is not the contract layout"
    )]
    LaneLayout {
        /// Declared accumulator width.
        width_bits: u32,
        /// Declared words per lane.
        lane_words: u32,
        /// Declared device atomic width.
        device_atomic_width_bits: u32,
        /// Declared signedness.
        signed: bool,
    },
}

impl AccumulationError {
    /// Fault bit a device records for a contribution it refuses.
    #[must_use]
    pub const fn fault_bit(&self) -> u32 {
        match self {
            AccumulationError::NonFinite { .. } => FAULT_NONFINITE,
            AccumulationError::Negative { .. } => FAULT_NEGATIVE,
            AccumulationError::RangeExceeded { .. } => FAULT_RANGE,
            AccumulationError::LaneOverflow { .. } => FAULT_OVERFLOW,
            _ => FAULT_NONE,
        }
    }
}

/// `2^64`, the lane modulus, as the smallest binary64 above the lane range.
const LANE_MODULUS_F64: f64 = 18_446_744_073_709_551_616.0;

/// `2^64 - 1` quanta, the largest lane content, rounded up in binary64.
///
/// Binary64 cannot represent `2^64 - 1`, so the nearest value is the modulus
/// itself. Range decisions below therefore use the exact integer where the
/// distinction matters and this value only to derive an exponent.
const MAX_LANE_QUANTA_F64: f64 = LANE_MODULUS_F64 - 2048.0;

/// `2^exponent` as a binary64 value.
fn exp2(exponent: u32) -> f64 {
    // The exponent is bounded by MAX_SCALE_EXPONENT_BITS, far inside binary64.
    #[allow(clippy::cast_possible_wrap, clippy::cast_possible_truncation)]
    f64::powi(2.0, exponent as i32)
}

/// Smallest `bits` with `2^bits >= value`, for a positive finite `value`.
fn ceil_log2(value: f64) -> u32 {
    if value <= 1.0 {
        return 0;
    }
    let mut bits = 0;
    while exp2(bits) < value && bits < MAX_SCALE_EXPONENT_BITS {
        bits += 1;
    }
    bits
}

/// Largest `bits` with `2^bits <= value`, for a `value` of at least one.
fn floor_log2(value: f64) -> u32 {
    let mut bits = 0;
    while bits < MAX_SCALE_EXPONENT_BITS && exp2(bits + 1) <= value {
        bits += 1;
    }
    bits
}

#[cfg(test)]
mod tests {
    use super::*;

    fn kilogram_second_format() -> FixedPointFormat {
        FixedPointFormat::new(AccumulatedUnit::KilogramSecond, 20)
            .expect("20 bits is a valid scale")
    }

    fn residence_key(cell_index: u32) -> AccumulationKey {
        AccumulationKey {
            quantity: ProducedQuantity::AirborneMassResidenceTime,
            mass_slot: 0,
            window_index: 0,
            cell_index,
        }
    }

    #[test]
    fn test_accumulation_roles_separate_raw_sums_from_normalized_fields() {
        for quantity in [
            ProducedQuantity::AirborneMassResidenceTime,
            ProducedQuantity::AirborneMassInstant,
            ProducedQuantity::WetDepositionMass,
            ProducedQuantity::DryDepositionMass,
        ] {
            assert_eq!(
                quantity.accumulation_role(),
                AccumulationRole::AdditiveQuanta,
                "{quantity:?} is a raw extensive sum"
            );
            assert_eq!(
                quantity.accumulated_unit().physical_unit(),
                quantity.unit(),
                "{quantity:?} is stored in its own lane unit"
            );
        }
        for quantity in [
            ProducedQuantity::AirborneMassConcentration,
            ProducedQuantity::WetDepositionAreaDensity,
            ProducedQuantity::DryDepositionAreaDensity,
        ] {
            assert_eq!(
                quantity.accumulation_role(),
                AccumulationRole::NormalizedAfterAssembly,
                "{quantity:?} is derived after assembly"
            );
            assert_eq!(
                AccumulatedUnit::from_physical_unit(quantity.unit()),
                None,
                "{quantity:?} has no lane of its own"
            );
        }
    }

    #[test]
    fn test_quantization_rejects_negative_and_non_finite_contributions() {
        let format = kilogram_second_format();
        assert!(matches!(
            format.quantize(-1e-9),
            Err(AccumulationError::Negative { .. })
        ));
        assert!(matches!(
            format.quantize(f64::NAN),
            Err(AccumulationError::NonFinite { .. })
        ));
        assert!(matches!(
            format.quantize(f64::INFINITY),
            Err(AccumulationError::NonFinite { .. })
        ));
        assert!(matches!(
            format.quantize(format.max_representable() * 2.0),
            Err(AccumulationError::RangeExceeded { .. })
        ));
    }

    #[test]
    // Exact equality is the claim: a binary scale round-trips a dyadic value
    // without any rounding at all.
    #[allow(clippy::float_cmp)]
    fn test_binary_scaling_round_trips_exactly() {
        let format = kilogram_second_format();
        for value in [0.0, 0.5, 1.0, 1024.0, 3.814_697_265_625e-6] {
            let quanta = format.quantize(value).expect("representable");
            assert_eq!(format.decode(u128::from(quanta)), value);
            assert!(format.is_exact_multiple(value));
        }
        assert!(!format.is_exact_multiple(1.0 + format.quantum() / 2.0));
    }

    #[test]
    fn test_lane_overflow_faults_instead_of_wrapping_silently() {
        let mut lane = DeviceAccumulatorLane::new();
        lane.add_quanta(u64::MAX - 1).expect("fits the lane");
        assert_eq!(lane.quanta().expect("unfaulted"), u64::MAX - 1);
        let overflow = lane.add_quanta(2);
        assert!(matches!(
            overflow,
            Err(AccumulationError::LaneOverflow { quanta: 2 })
        ));
        assert_eq!(lane.fault(), FAULT_OVERFLOW);
        assert!(matches!(
            lane.quanta(),
            Err(AccumulationError::FaultedLane {
                fault: FAULT_OVERFLOW
            })
        ));
    }

    #[test]
    fn test_lane_carries_between_device_words() {
        let mut lane = DeviceAccumulatorLane::new();
        lane.add_quanta(u64::from(u32::MAX)).expect("fits");
        lane.add_quanta(1).expect("carries into the high word");
        assert_eq!(lane.low_word(), 0);
        assert_eq!(lane.high_word(), 1);
        assert_eq!(lane.raw_quanta(), 1u64 << 32);
    }

    #[test]
    fn test_non_additive_quantity_is_refused_by_the_accumulator() {
        let mut cohort = CohortAccumulator::new(0, kilogram_second_format());
        let key = AccumulationKey {
            quantity: ProducedQuantity::AirborneMassConcentration,
            mass_slot: 0,
            window_index: 0,
            cell_index: 0,
        };
        assert!(matches!(
            cohort.add_sample(key, 1.0),
            Err(AccumulationError::NonAdditive { .. })
        ));
        let wrong_unit = AccumulationKey {
            quantity: ProducedQuantity::WetDepositionMass,
            ..residence_key(0)
        };
        assert!(matches!(
            cohort.add_sample(wrong_unit, 1.0),
            Err(AccumulationError::UnitMismatch { .. })
        ));
    }

    #[test]
    fn test_merging_the_same_cohort_twice_is_refused() {
        let format = kilogram_second_format();
        let mut cohort = CohortAccumulator::new(3, format);
        cohort.add_sample(residence_key(0), 1.0).expect("accepted");
        let mut population = PopulationAccumulator::new(format, u64::MAX);
        population.merge(&cohort).expect("first merge");
        assert!(matches!(
            population.merge(&cohort),
            Err(AccumulationError::DuplicateCohort { cohort_index: 3 })
        ));
    }

    #[test]
    fn test_envelope_selects_a_feasible_scale_for_a_large_population() {
        let envelope = AccumulationEnvelope {
            species_inventory_kg: 1.0,
            longest_window_s: 10_800.0,
            logical_particle_count: 100_000_000,
            samples_per_window: 12,
            relative_accuracy: 1e-9,
        };
        let format = envelope
            .admit(AccumulatedUnit::KilogramSecond)
            .expect("the envelope is feasible");
        envelope.admit_format(&format).expect("its own format");
        assert!(format.max_representable() >= envelope.worst_case_cell_value(format.unit()));
        assert!(
            envelope.quantization_error_bound(&format)
                <= envelope.relative_accuracy
                    * envelope.worst_case_cell_value(AccumulatedUnit::KilogramSecond)
        );
    }

    #[test]
    fn test_degenerate_envelope_is_refused() {
        let envelope = AccumulationEnvelope {
            species_inventory_kg: 0.0,
            longest_window_s: 3600.0,
            logical_particle_count: 1,
            samples_per_window: 1,
            relative_accuracy: 1e-9,
        };
        assert!(matches!(
            envelope.admit(AccumulatedUnit::Kilogram),
            Err(AccumulationError::DegenerateEnvelope { .. })
        ));
    }

    #[test]
    fn test_contract_reference_round_trips_its_format() {
        let format = kilogram_second_format();
        let mut cohort = CohortAccumulator::new(0, format);
        cohort.add_sample(residence_key(0), 2.5).expect("accepted");
        let mut population = PopulationAccumulator::new(format, 1 << 40);
        population.merge(&cohort).expect("merged");
        let lane = AccumulationLaneRef::of(&population);
        let reference = AccumulationContractRef::new(1, vec![lane]);
        reference.validate().expect("a supported contract");
        assert_eq!(lane.format().expect("supported"), format);
        assert_eq!(reference.lane(AccumulatedUnit::KilogramSecond), Some(&lane));
        let mismatched = AccumulationContractRef {
            width_bits: 32,
            ..reference.clone()
        };
        assert!(matches!(
            mismatched.validate(),
            Err(AccumulationError::LaneLayout { .. })
        ));
        let repeated = AccumulationContractRef::new(1, vec![lane, lane]);
        assert!(matches!(
            repeated.validate(),
            Err(AccumulationError::DuplicateLane { .. })
        ));
    }
}
