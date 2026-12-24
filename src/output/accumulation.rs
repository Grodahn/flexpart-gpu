//! Additive cohort accumulation contract for produced output fields (#170,
//! hardened by #484).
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
//! ```wgsl
//! fn add_quanta(cell: u32, low_add: u32, high_add: u32) {
//!     let previous_low = atomicAdd(&low[cell], low_add);
//!     let carry = select(0u, 1u, previous_low > 0xffffffffu - low_add);
//!     let add_high = high_add + carry;
//!     let carry_wrapped = add_high < carry;
//!     let previous_high = atomicAdd(&high[cell], add_high);
//!     let high_wrapped = previous_high > 0xffffffffu - add_high;
//!     if (carry_wrapped || high_wrapped) {
//!         atomicOr(&fault[cell], FAULT_OVERFLOW);
//!     }
//! }
//! ```
//!
//! Every wrap of the high word is reported by exactly one invocation, either
//! where the carry wraps `add_high` or where the atomic addition wraps, so for
//! any interleaving the words hold the exact sum modulo `2^64` and the fault bit
//! is set if and only if the exact sum reaches `2^64`. Between the two atomic
//! additions the words are torn, so a lane may only be read after every
//! contributing dispatch has completed.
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

use super::dyadic::Dyadic;
use super::schema::{PhysicalUnit, ProducedQuantity};

/// Version of the accumulation contract defined by this module.
///
/// A produced dataset records this version so a consumer can decide whether it
/// is able to interpret the stored quanta at all. Version 2 (#484) includes the
/// per-contribution rounding reserve in the per-cell bound and derives the
/// scale from it; the lane layout, the quantum and the decoded values are those
/// of version 1.
pub const ACCUMULATION_CONTRACT_VERSION: u32 = 2;

/// Superseded contract version that a reader still accepts.
///
/// Its per-cell bound is the rounded physical bound without a rounding reserve.
/// No new dataset may declare it.
pub const LEGACY_ACCUMULATION_CONTRACT_VERSION: u32 = 1;

/// Width of one accumulator lane [bit].
pub const ACCUMULATOR_WIDTH_BITS: u32 = 64;

/// Number of device words that carry one accumulator lane.
pub const ACCUMULATOR_LANE_WORDS: u32 = 2;

/// Width of the atomic integer available in WGSL [bit].
pub const DEVICE_ATOMIC_WIDTH_BITS: u32 = 32;

/// Largest per-cell quantum total an envelope may be admitted with.
///
/// This is `2^64 - 2048`, the largest binary64 value below the lane modulus. A
/// total up to it decodes to a value that is again inside the lane range,
/// whereas the totals just below `2^64` round up to the modulus and could not
/// be stored in a dataset.
pub const MAX_ADMITTED_CELL_QUANTA: u64 = u64::MAX - 2047;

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

/// Largest number of separately quantized contributions that one particle can
/// make to one lane, per produced quantity.
///
/// A lane is one quantity, species, window and cell. Each contribution is
/// rounded on its own, so this count, not the physical event count, bounds the
/// accumulated rounding error: a half-weighted endpoint sample is a full
/// contribution, and an event that a producer splits into several additions to
/// the same lane counts once per addition. Parts that reach different cells are
/// different lanes and count once in each.
///
/// `None` means that no bound has been derived, and an envelope that needs it is
/// refused. `Some(0)` states that the path is disabled in the run. Deposition
/// follows the model step, not the output sampling cadence, so its limits are
/// never inferred from the samples of a window.
///
/// The accumulator does not count contributions. An understated limit is
/// therefore not detectable from a lane, and the producer (#41) must prove each
/// declared value for its production path.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ParticleContributionLimits {
    /// Contributions to [`ProducedQuantity::AirborneMassResidenceTime`].
    pub airborne_residence: Option<u64>,
    /// Contributions to [`ProducedQuantity::AirborneMassInstant`].
    pub airborne_instant: Option<u64>,
    /// Contributions to [`ProducedQuantity::WetDepositionMass`] over the
    /// deposition interval of a window.
    pub wet_deposition: Option<u64>,
    /// Contributions to [`ProducedQuantity::DryDepositionMass`] over the
    /// deposition interval of a window.
    pub dry_deposition: Option<u64>,
}

impl ParticleContributionLimits {
    /// Airborne limits of the half-weighted sample quadrature.
    ///
    /// An averaging window holds `averaging / sampling + 1` samples because both
    /// endpoints are sampled (`output_mod.f90:508-514`), one more than its
    /// weight total. The closing snapshot is a single sample. The deposition
    /// limits stay undeclared.
    ///
    /// # Errors
    ///
    /// Rejects a zero duration or count and a window that is not a whole number
    /// of sampling intervals.
    pub fn airborne_quadrature(
        averaging_window_s: u32,
        sampling_interval_s: u32,
        contributions_per_sample: u32,
    ) -> Result<Self, AccumulationError> {
        if averaging_window_s == 0
            || sampling_interval_s == 0
            || contributions_per_sample == 0
            || !averaging_window_s.is_multiple_of(sampling_interval_s)
        {
            return Err(AccumulationError::DegenerateEnvelope {
                message:
                    "the averaging window must be a positive multiple of the sampling interval",
            });
        }
        let samples = u64::from(averaging_window_s / sampling_interval_s) + 1;
        let per_sample = u64::from(contributions_per_sample);
        Ok(Self {
            airborne_residence: Some(samples * per_sample),
            airborne_instant: Some(per_sample),
            wet_deposition: None,
            dry_deposition: None,
        })
    }

    /// Largest limit among the quantities that share one lane unit.
    ///
    /// All `kg` quantities use one format and one per-cell bound, so the bound
    /// must hold for the quantity with the most contributions.
    fn largest(&self, unit: AccumulatedUnit) -> Result<u64, AccumulationError> {
        let declared: &[(ProducedQuantity, Option<u64>)] = match unit {
            AccumulatedUnit::KilogramSecond => &[(
                ProducedQuantity::AirborneMassResidenceTime,
                self.airborne_residence,
            )],
            AccumulatedUnit::Kilogram => &[
                (ProducedQuantity::AirborneMassInstant, self.airborne_instant),
                (ProducedQuantity::WetDepositionMass, self.wet_deposition),
                (ProducedQuantity::DryDepositionMass, self.dry_deposition),
            ],
        };
        let mut largest = 0;
        for (quantity, limit) in declared {
            let limit = limit.ok_or(AccumulationError::UndeclaredContributions {
                quantity: *quantity,
            })?;
            largest = largest.max(limit);
        }
        Ok(largest)
    }
}

/// Supported population envelope for one species.
///
/// The physical content of a single cell and window does **not** follow from
/// the particle count: it is bounded by the released inventory, because every
/// particle carries a share of that inventory and the bound is reached when the
/// whole inventory occupies one cell. The particle count enters through the
/// number of rounded contributions, which adds to the quantum bound and limits
/// the resolution.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AccumulationEnvelope {
    /// Upper bound of the released inventory of one species [kg].
    ///
    /// It bounds the exact sum of the masses the producer offers to one lane,
    /// not only the nominal release. A producer whose shares or weights are
    /// rounded, such as a binary32 kernel, must include that excess here.
    pub species_inventory_kg: f64,
    /// Longest averaging window of the run [s].
    pub longest_window_s: f64,
    /// Number of logical particles of the complete population, over all
    /// cohorts.
    pub logical_particle_count: u64,
    /// Contributions one particle can make to one lane.
    pub contributions_per_particle: ParticleContributionLimits,
    /// Relative accuracy required of an assembled field, measured against the
    /// worst-case cell content.
    ///
    /// It is not a relative accuracy of every cell: a weakly occupied cell has
    /// the same absolute error per contribution and a larger relative one.
    pub relative_accuracy: f64,
}

impl AccumulationEnvelope {
    /// Worst-case physical content of one cell and window in a lane unit.
    ///
    /// For [`AccumulatedUnit::Kilogram`] the bound is the released inventory:
    /// deposited mass and airborne mass are both shares of it. For
    /// [`AccumulatedUnit::KilogramSecond`] the bound is the inventory held in
    /// one cell for the whole window. The value is the nearest binary64 for
    /// reporting; admission uses the exact product.
    #[must_use]
    pub fn worst_case_cell_value(&self, unit: AccumulatedUnit) -> f64 {
        match unit {
            AccumulatedUnit::Kilogram => self.species_inventory_kg,
            AccumulatedUnit::KilogramSecond => self.species_inventory_kg * self.longest_window_s,
        }
    }

    /// Largest number of rounded contributions that one lane can receive.
    ///
    /// # Errors
    ///
    /// Rejects a quantity of this unit whose contribution limit is undeclared,
    /// and an envelope without any contribution.
    pub fn quantization_events(&self, unit: AccumulatedUnit) -> Result<u128, AccumulationError> {
        let events = u128::from(self.logical_particle_count)
            * u128::from(self.contributions_per_particle.largest(unit)?);
        if events == 0 {
            return Err(AccumulationError::DegenerateEnvelope {
                message: "the population and its contributions must be positive",
            });
        }
        Ok(events)
    }

    /// Absolute error bound of an assembled lane from quantization alone.
    ///
    /// Every contribution rounds by at most half a quantum, and the bound
    /// assumes the worst case that all of them round in the same direction. It
    /// applies to every cell, however small its content is.
    ///
    /// # Errors
    ///
    /// As [`Self::quantization_events`].
    pub fn quantization_error_bound(
        &self,
        format: &FixedPointFormat,
    ) -> Result<f64, AccumulationError> {
        let events = self.quantization_events(format.unit())?;
        // The nearest binary64 may lie below the exact count; an upper bound may
        // not. The value is a magnitude, so converting back only compares it.
        #[allow(
            clippy::cast_precision_loss,
            clippy::cast_possible_truncation,
            clippy::cast_sign_loss
        )]
        let count = {
            let nearest = events as f64;
            if (nearest as u128) < events {
                nearest.next_up()
            } else {
                nearest
            }
        };
        Ok(0.5 * count * format.quantum())
    }

    /// Largest quantum total the declared envelope can produce in one cell.
    ///
    /// With `B` the physical bound, `S` the quanta per unit and `E` the number
    /// of contributions, `round(x * S) <= x * S + 1/2` for every contribution,
    /// so their sum is an integer of at most `floor(B * S + E / 2)`. That value
    /// is computed in exact integer arithmetic. The rounded physical bound
    /// `round(B * S)` is not an upper bound.
    ///
    /// # Errors
    ///
    /// Rejects a degenerate envelope, and one whose bound exceeds
    /// [`MAX_ADMITTED_CELL_QUANTA`].
    pub fn max_cell_quanta(&self, format: &FixedPointFormat) -> Result<u64, AccumulationError> {
        let bound = self.checked_bound(format.unit())?;
        let events = self.quantization_events(format.unit())?;
        admitted_cell_quanta(bound, events, format.scale_exponent_bits()).ok_or_else(|| {
            AccumulationError::RangeExceeded {
                value: self.worst_case_cell_value(format.unit()),
                max: format.max_representable(),
            }
        })
    }

    /// Smallest binary scale that still meets [`Self::relative_accuracy`].
    ///
    /// The requirement is `E / 2 * 2^-bits <= accuracy * B`. The result is the
    /// actual requirement and may exceed [`MAX_SCALE_EXPONENT_BITS`], in which
    /// case no format can serve the envelope. The budget is evaluated without
    /// ever rounding it up, so the scale is never too coarse.
    ///
    /// # Errors
    ///
    /// Rejects a degenerate envelope: a non-positive inventory, window,
    /// accuracy, population or contribution count, and an undeclared one.
    pub fn minimum_scale_exponent_bits(
        &self,
        unit: AccumulatedUnit,
    ) -> Result<u32, AccumulationError> {
        let bound = self.checked_bound(unit)?;
        let events = self.quantization_events(unit)?;
        let accuracy = Dyadic::from_positive(self.relative_accuracy)
            .filter(|_| self.relative_accuracy < 1.0)
            .ok_or(AccumulationError::DegenerateEnvelope {
                message: "the relative accuracy must lie in (0, 1)",
            })?;
        let budget = bound.product_lower_bound(accuracy);
        let mut bits = 0;
        // `E <= floor(2 * budget * 2^bits)` is the requirement for an integer
        // `E`; a budget beyond `u128` exceeds every count. The budget is
        // positive and doubles with each step, so the search ends.
        while budget
            .scaled_floor(bits + 1)
            .is_some_and(|affordable| affordable < events)
        {
            bits += 1;
        }
        Ok(bits)
    }

    /// Largest binary scale whose worst case still fits one lane.
    ///
    /// The requirement is `floor(B * 2^bits + E / 2)` of at most
    /// [`MAX_ADMITTED_CELL_QUANTA`], see [`Self::max_cell_quanta`].
    ///
    /// # Errors
    ///
    /// Rejects a degenerate envelope, and one so large that not even a quantum
    /// of one unit fits the lane.
    pub fn maximum_scale_exponent_bits(
        &self,
        unit: AccumulatedUnit,
    ) -> Result<u32, AccumulationError> {
        let bound = self.checked_bound(unit)?;
        let events = self.quantization_events(unit)?;
        (0..=MAX_SCALE_EXPONENT_BITS)
            .rev()
            .find(|bits| admitted_cell_quanta(bound, events, *bits).is_some())
            .ok_or(AccumulationError::DegenerateEnvelope {
                message: "the worst case of one cell does not fit a 64-bit lane",
            })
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

    /// Exact physical bound of one cell in a lane unit.
    fn checked_bound(&self, unit: AccumulatedUnit) -> Result<Dyadic, AccumulationError> {
        let inventory = Dyadic::from_positive(self.species_inventory_kg).ok_or(
            AccumulationError::DegenerateEnvelope {
                message: "the released inventory must be positive",
            },
        )?;
        let window = Dyadic::from_positive(self.longest_window_s).ok_or(
            AccumulationError::DegenerateEnvelope {
                message: "the longest window must be positive",
            },
        )?;
        Ok(match unit {
            AccumulatedUnit::Kilogram => inventory,
            // Exact, because both factors are binary64 values.
            AccumulatedUnit::KilogramSecond => inventory.product_lower_bound(window),
        })
    }
}

/// `floor(bound * 2^bits + events / 2)`, if a lane may be admitted with it.
fn admitted_cell_quanta(bound: Dyadic, events: u128, bits: u32) -> Option<u64> {
    // Halving the integer `floor(2 * B * S) + E` gives the same floor as halving
    // the exact sum, because `E` is an integer.
    let doubled = bound.scaled_floor(bits + 1)?.checked_add(events)?;
    u64::try_from(doubled / 2)
        .ok()
        .filter(|quanta| *quanta <= MAX_ADMITTED_CELL_QUANTA)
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
        let (low_add, high_add) = device_words(quanta);
        let carry = self.atomic_add_low(low_add);
        if self.atomic_add_high(high_add, carry) {
            self.record_fault(FAULT_OVERFLOW);
            return Err(AccumulationError::LaneOverflow { quanta });
        }
        Ok(())
    }

    /// First atomic step of the device sequence; returns the carry.
    fn atomic_add_low(&mut self, low_add: u32) -> u32 {
        let previous_low = self.low;
        self.low = previous_low.wrapping_add(low_add);
        u32::from(previous_low > u32::MAX - low_add)
    }

    /// Second atomic step of the device sequence; returns whether it overflowed.
    ///
    /// `high_add + carry` wraps to zero for a full high word, and the atomic
    /// addition of zero cannot report that, so the wrap is tested on its own.
    fn atomic_add_high(&mut self, high_add: u32, carry: u32) -> bool {
        let add_high = high_add.wrapping_add(carry);
        let carry_wrapped = add_high < carry;
        let previous_high = self.high;
        self.high = previous_high.wrapping_add(add_high);
        let high_wrapped = previous_high > u32::MAX - add_high;
        carry_wrapped || high_wrapped
    }

    /// Record a rejected contribution on the lane.
    ///
    /// The device cannot propagate a `Result`, so a contribution it refuses is
    /// recorded in the fault word and surfaces at readback.
    pub fn record_fault(&mut self, fault: u32) {
        self.fault |= fault;
    }
}

/// Low and high device word of a quantum count.
#[allow(clippy::cast_possible_truncation)]
const fn device_words(quanta: u64) -> (u32, u32) {
    (quanta as u32, (quanta >> 32) as u32)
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

    /// Merge one cohort's lanes into the population, completely or not at all.
    ///
    /// Every lane is checked before the first total changes, so a rejected
    /// cohort leaves the totals and the set of merged cohorts untouched and may
    /// be offered again once it is corrected. The check reads the existing
    /// totals in place; the assembled field is not copied.
    ///
    /// # Errors
    ///
    /// Rejects a format mismatch, a cohort that was merged before, a faulted
    /// lane, and a total beyond the declared envelope.
    pub fn merge(&mut self, cohort: &CohortAccumulator) -> Result<(), AccumulationError> {
        if cohort.format() != &self.format {
            return Err(AccumulationError::FormatMismatch {
                expected: self.format,
                found: *cohort.format(),
            });
        }
        if self.merged_cohorts.contains(&cohort.cohort_index()) {
            return Err(AccumulationError::DuplicateCohort {
                cohort_index: cohort.cohort_index(),
            });
        }
        for (key, lane) in cohort.lanes() {
            // Both terms are at most `u64::MAX`, so the sum cannot overflow.
            let quanta = self.total_quanta(key) + u128::from(lane.quanta()?);
            if quanta > u128::from(self.max_cell_quanta) {
                return Err(AccumulationError::EnvelopeExceeded {
                    quanta,
                    max: self.max_cell_quanta,
                });
            }
        }
        // Keys are unique within a cohort, so the checks above cover every
        // addition below and nothing can fail from here on.
        for (key, lane) in cohort.lanes() {
            *self.totals.entry(*key).or_default() += u128::from(lane.raw_quanta());
        }
        self.merged_cohorts.insert(cohort.cohort_index());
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
    /// Largest quantum total the declared envelope admits per cell, including
    /// the rounding reserve since contract version 2.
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
        if ![
            LEGACY_ACCUMULATION_CONTRACT_VERSION,
            ACCUMULATION_CONTRACT_VERSION,
        ]
        .contains(&self.contract_version)
        {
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
    /// The envelope does not bound the contributions of a quantity it covers.
    #[error("no contribution limit is declared for {quantity:?}")]
    UndeclaredContributions {
        /// Quantity without a declared limit.
        quantity: ProducedQuantity,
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

/// [`MAX_ADMITTED_CELL_QUANTA`] as a binary64 value, which is exact.
const MAX_LANE_QUANTA_F64: f64 = LANE_MODULUS_F64 - 2048.0;

/// `2^exponent` as a binary64 value.
fn exp2(exponent: u32) -> f64 {
    // The exponent is bounded by MAX_SCALE_EXPONENT_BITS, far inside binary64.
    #[allow(clippy::cast_possible_wrap, clippy::cast_possible_truncation)]
    f64::powi(2.0, exponent as i32)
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

    /// Quanta around every word and lane boundary.
    const BOUNDARY_QUANTA: [u64; 10] = [
        0,
        1,
        0xffff_ffff,
        0x1_0000_0000,
        0x1_0000_0001,
        1 << 63,
        0xffff_ffff_0000_0000,
        0xffff_ffff_0000_0001,
        u64::MAX - 1,
        u64::MAX,
    ];

    #[test]
    fn test_lane_words_and_fault_match_exact_addition_at_every_boundary() {
        for (existing, incoming, faulted) in [
            (u64::MAX - 1, 1, false),
            (u64::MAX, 1, true),
            (1, u64::MAX, true),
            // A carry without overflow.
            (0xffff_ffff, 1, false),
            // The high word overflows without a carry from the low word.
            (1 << 63, 1 << 63, true),
            (u64::MAX, u64::MAX, true),
            (u64::MAX, 0, false),
        ] {
            let mut lane = DeviceAccumulatorLane::new();
            lane.add_quanta(existing).expect("one addition fits");
            assert_eq!(
                lane.add_quanta(incoming).is_err(),
                faulted,
                "{existing} + {incoming}"
            );
            assert_eq!(lane.is_faulted(), faulted, "{existing} + {incoming}");
            assert_eq!(lane.raw_quanta(), existing.wrapping_add(incoming));
        }
    }

    #[test]
    fn test_superseded_word_sequence_misses_the_wrap_of_the_carry() {
        // Contract version 1 documented `add_high = high_word(quanta) + carry`
        // and tested only the atomic addition that followed. This is that
        // sequence, kept as the counterexample that motivated #484.
        let (low_add, high_add) = device_words(u64::MAX);
        let mut lane = DeviceAccumulatorLane::new();
        lane.add_quanta(1).expect("fits");
        let carry = lane.atomic_add_low(low_add);
        let add_high = high_add.wrapping_add(carry);
        let superseded_check = lane.high > u32::MAX - add_high;
        assert_eq!((carry, add_high), (1, 0), "the carry wraps the high addend");
        assert!(!superseded_check, "the superseded check sees no overflow");
        assert!(
            lane.atomic_add_high(high_add, carry),
            "the current sequence reports it"
        );
        assert_eq!(lane.raw_quanta(), 0, "the total itself has wrapped to zero");
    }

    /// Next atomic step of one invocation of the device sequence.
    #[derive(Clone, Copy)]
    enum DeviceStep {
        Low,
        High { carry: u32 },
        Fault,
        Done,
    }

    /// Run every schedule of the remaining atomic steps and check its outcome.
    ///
    /// Returns the number of complete schedules.
    fn check_every_interleaving(
        lane: DeviceAccumulatorLane,
        contributors: &[(u64, DeviceStep)],
        faults: u128,
        exact: u128,
    ) -> u32 {
        let mut schedules = 0;
        for (index, (quanta, step)) in contributors.iter().enumerate() {
            let (low_add, high_add) = device_words(*quanta);
            let mut lane = lane;
            let mut faults = faults;
            let next = match *step {
                DeviceStep::Low => DeviceStep::High {
                    carry: lane.atomic_add_low(low_add),
                },
                DeviceStep::High { carry } => {
                    if lane.atomic_add_high(high_add, carry) {
                        DeviceStep::Fault
                    } else {
                        DeviceStep::Done
                    }
                }
                DeviceStep::Fault => {
                    lane.record_fault(FAULT_OVERFLOW);
                    faults += 1;
                    DeviceStep::Done
                }
                DeviceStep::Done => continue,
            };
            let mut remaining = contributors.to_vec();
            remaining[index].1 = next;
            schedules += check_every_interleaving(lane, &remaining, faults, exact);
        }
        if schedules > 0 {
            return schedules;
        }
        assert_eq!(
            u128::from(lane.raw_quanta()) + (faults << 64),
            exact,
            "every wrap of the lane must be reported exactly once"
        );
        assert_eq!(lane.is_faulted(), exact > u128::from(u64::MAX));
        assert_eq!(lane.quanta().is_err(), lane.is_faulted());
        1
    }

    #[test]
    fn test_every_interleaving_of_concurrent_contributors_is_exact() {
        let start = |quanta: &[u64]| -> Vec<(u64, DeviceStep)> {
            quanta
                .iter()
                .map(|quanta| (*quanta, DeviceStep::Low))
                .collect()
        };
        let mut schedules = 0;
        for first in BOUNDARY_QUANTA {
            for second in BOUNDARY_QUANTA {
                for third in BOUNDARY_QUANTA {
                    let quanta = [first, second, third];
                    let exact = quanta.iter().copied().map(u128::from).sum();
                    schedules += check_every_interleaving(
                        DeviceAccumulatorLane::new(),
                        &start(&quanta),
                        0,
                        exact,
                    );
                }
            }
        }
        // Three contributors of two steps have 6!/2^3 = 90 schedules, and the
        // fault steps only add to that.
        assert!(schedules >= 90 * 1_000, "{schedules} schedules");
    }

    #[test]
    fn test_lane_is_torn_between_the_two_atomic_additions() {
        // This is why a lane may only be read at a completed boundary: the low
        // word has wrapped, the high word has not followed, and no fault says so.
        let mut lane = DeviceAccumulatorLane::new();
        lane.add_quanta(u64::from(u32::MAX)).expect("fits");
        let (low_add, high_add) = device_words(1);
        let carry = lane.atomic_add_low(low_add);
        assert_eq!(lane.quanta().expect("no fault is visible"), 0);
        assert!(!lane.atomic_add_high(high_add, carry));
        assert_eq!(lane.quanta().expect("complete"), 1 << 32);
    }

    #[test]
    fn test_lane_fault_persists_through_later_valid_contributions() {
        let mut lane = DeviceAccumulatorLane::new();
        lane.add_quanta(1).expect("fits");
        lane.add_quanta(u64::MAX).expect_err("overflows");
        for quanta in [0, 1, 1 << 40] {
            lane.add_quanta(quanta).expect("the addition itself fits");
            assert_eq!(lane.fault(), FAULT_OVERFLOW);
            assert!(matches!(
                lane.quanta(),
                Err(AccumulationError::FaultedLane { .. })
            ));
        }
    }

    /// Code lines of the first WGSL block of a document.
    fn wgsl_block(document: &str, comment_prefix: &str) -> Vec<String> {
        document
            .lines()
            .map(|line| line.strip_prefix(comment_prefix).unwrap_or(line))
            .map(|line| line.trim().to_string())
            .skip_while(|line| line != "```wgsl")
            .skip(1)
            .take_while(|line| line != "```")
            .collect()
    }

    #[test]
    fn test_documented_wgsl_sequence_is_one_valid_text() {
        let contract = wgsl_block(include_str!("../../docs/output-accumulation.md"), "");
        let module = wgsl_block(include_str!("accumulation.rs"), "//!");
        assert!(contract.len() > 5, "the contract documents the sequence");
        assert_eq!(contract, module, "both documents state the same sequence");

        let shader = format!(
            "const FAULT_OVERFLOW: u32 = {FAULT_OVERFLOW}u;\n\
             @group(0) @binding(0) var<storage, read_write> low: array<atomic<u32>>;\n\
             @group(0) @binding(1) var<storage, read_write> high: array<atomic<u32>>;\n\
             @group(0) @binding(2) var<storage, read_write> fault: array<atomic<u32>>;\n\
             {}\n\
             @compute @workgroup_size(1) fn main() {{ add_quanta(0u, 1u, 0u); }}\n",
            contract.join("\n")
        );
        // Syntax and types only: executing the sequence on a device is #41.
        let module = wgpu::naga::front::wgsl::parse_str(&shader).expect("valid WGSL syntax");
        wgpu::naga::valid::Validator::new(
            wgpu::naga::valid::ValidationFlags::all(),
            wgpu::naga::valid::Capabilities::empty(),
        )
        .validate(&module)
        .expect("valid WGSL");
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
            contributions_per_particle: ParticleContributionLimits::airborne_quadrature(
                10_800, 900, 1,
            )
            .expect("a whole number of samples"),
            relative_accuracy: 1e-9,
        };
        let format = envelope
            .admit(AccumulatedUnit::KilogramSecond)
            .expect("the envelope is feasible");
        envelope.admit_format(&format).expect("its own format");
        assert!(format.max_representable() >= envelope.worst_case_cell_value(format.unit()));
        assert!(
            envelope
                .quantization_error_bound(&format)
                .expect("the airborne limits are declared")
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
            contributions_per_particle: ParticleContributionLimits {
                airborne_instant: Some(1),
                wet_deposition: Some(1),
                dry_deposition: Some(1),
                ..ParticleContributionLimits::default()
            },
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
        assert_eq!(reference.contract_version, ACCUMULATION_CONTRACT_VERSION);
        for (contract_version, supported) in [(0, false), (1, true), (2, true), (3, false)] {
            let declared = AccumulationContractRef {
                contract_version,
                ..reference.clone()
            };
            assert_eq!(
                declared.validate().is_ok(),
                supported,
                "version {contract_version}"
            );
        }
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
