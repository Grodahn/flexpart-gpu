//! #232 classification of ICON-EU GRIB2 component-sum precipitation (#240).
//!
//! Normative decision: `fixtures/meteorology/icon-eu-precipitation-232/decision-v1.json` and
//! `docs/research/icon-eu-precipitation-232.md`. The predicates follow `classify_field` and
//! `classify_pair` of `scripts/provider/icon_eu_precipitation_decision.py` check for check, with
//! the same binary64 evaluation of the bound. FLEXPART 11.2 has no ICON reader, so no routine
//! of the original corresponds to this file.
//!
//! LSP is `RAIN_GSP + SNOW_GSP` and CP is `RAIN_CON + SNOW_CON`, `c = f32(Y_rain + Y_snow)`:
//!
//! ```text
//! d = c_cur - c_prev,   q = 2^E  (0 for a constant run-start field)
//! B = sum over components with differing (R, E, D) of (q_prev + q_cur)
//!     + ulp_f32(c_prev)/2 + ulp_f32(c_cur)/2                          [kg/m2]
//! admit iff d < 0, at least one component's (R, E, D) differs, and -d < B (strict)
//! ```
//!
//! Unlike #216, the record is also judged without a decrease: an observation outside the
//! decided class (for example with a violated `TOT_PREC` closure) is never an admissible input.

use super::{
    fraction, AdmittedPackingBound, Natural, PackingDecreaseCode as Code,
    PackingDecreaseVerdict as Verdict,
};
use crate::meteorology::{FieldId, Grib2ComponentProvenance, IconEuComponentSum};

/// Schema and version of the frozen #232 decision this classifier implements.
pub const ICON_EU_PRECIPITATION_DECISION: &str = "flexpart-gpu.icon-eu-precipitation-decision/v1";

const CCSDS_ENCODING: &str = "grib2_template_5_42_ccsds";
/// WMO amount unit of an accumulated rate parameter (code table 4.10 note 92).
const AMOUNT_UNIT: &str = "kg m-2";
/// Largest packed width with two-decoder evidence.
const MAX_ADMITTED_BITS: u32 = 16;
/// Largest exponent span that keeps the binary64 component sum exact.
const MAX_COMPONENT_EXPONENT_SPAN: u32 = f64::MANTISSA_DIGITS - MAX_ADMITTED_BITS;
const SECONDS_PER_MINUTE: i64 = 60;

/// WMO code table 4.2-0-1 numbers of the ICON-EU components.
const RAIN_GSP: u32 = 77;
const SNOW_GSP: u32 = 56;
const RAIN_CON: u32 = 76;
const SNOW_CON: u32 = 55;

/// Dyadic scale that holds every finite binary64 value exactly.
const F64_DYADIC_SCALE: i64 = 1_074;
const F64_FRACTION_BITS: u32 = 52;

type Rejection = (Verdict, Code);

/// One observation of a #232 pair. `None` marks absent values, metadata or records.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct IconEuObservation<'a> {
    /// Canonical accumulated value in kg/m2, before any narrowing.
    pub canonical_value: Option<f64>,
    /// Observation valid time.
    pub valid_time_epoch_seconds: Option<i64>,
    /// Declared accumulation reset.
    pub reset_epoch_seconds: Option<i64>,
    /// Component records and closure result.
    pub source: Option<&'a IconEuComponentSum>,
}

/// Verdict, code and the bound, if the rule reached its evaluation.
#[derive(Debug, Clone, PartialEq)]
pub struct IconEuClassification {
    /// #232 verdict.
    pub verdict: Verdict,
    /// #232 code.
    pub code: Code,
    /// `d` and `B` of a decrease that was compared with the bound, admitted or not.
    pub evaluated: Option<AdmittedPackingBound>,
}

impl IconEuClassification {
    const fn decided((verdict, code): Rejection) -> Self {
        Self {
            verdict,
            code,
            evaluated: None,
        }
    }
}

/// Admission of one canonical observation (#232 `classify_field` and its value checks).
///
/// # Errors
///
/// Returns the frozen verdict and code of the first violated check.
pub fn classify_icon_eu_observation(
    field_id: FieldId,
    observation: &IconEuObservation<'_>,
) -> Result<(), Rejection> {
    components_of(field_id)?;
    canonical_level(observation)?;
    admitted_components(field_id, observation).map(|_| ())
}

/// Classify one same-run pair with the frozen #232 predicate and rejection order.
#[must_use]
pub fn classify_icon_eu_pair(
    field_id: FieldId,
    previous: &IconEuObservation<'_>,
    current: &IconEuObservation<'_>,
) -> IconEuClassification {
    evaluate_pair(field_id, previous, current).unwrap_or_else(IconEuClassification::decided)
}

fn evaluate_pair(
    field_id: FieldId,
    previous: &IconEuObservation<'_>,
    current: &IconEuObservation<'_>,
) -> Result<IconEuClassification, Rejection> {
    components_of(field_id)?;
    let sides = [previous, current];
    let [c_prev, c_cur] = canonical_levels(sides)?;
    check_pair_times(sides)?;
    let before = admitted_components(field_id, previous)?;
    let after = admitted_components(field_id, current)?;
    if c_cur >= c_prev {
        return Ok(IconEuClassification::decided((
            Verdict::OutsideRule,
            Code::OrdinarySameRunInterval,
        )));
    }
    let source = source_bound(before, after);
    if source == 0.0 {
        return Err((Verdict::Reject, Code::IdenticalPackingParameters));
    }
    let bound = source + (ulp_f32(c_prev) / 2.0 + ulp_f32(c_cur) / 2.0);
    // An exponent beyond binary64 has no evaluable bound, so nothing can be admitted.
    if !bound.is_finite() {
        return Err((Verdict::Unresolved, Code::UnsupportedPacking));
    }
    let difference = f64::from(c_cur) - f64::from(c_prev);
    let (verdict, code) = if -difference < bound {
        (Verdict::AdmitBounded, Code::QuantizationCompatibleDecrease)
    } else {
        (Verdict::Reject, Code::DecreaseExceedsQuantizationBound)
    };
    Ok(IconEuClassification {
        verdict,
        code,
        evaluated: Some(AdmittedPackingBound {
            signed_difference_kg_per_square_meter: difference,
            signed_difference_exact: format!("-{}", f64_fraction(-difference)),
            bound_kg_per_square_meter: bound,
            bound_exact: f64_fraction(bound),
        }),
    })
}

/// Sorted parameter numbers of the rain and snow component of a canonical field.
fn components_of(field_id: FieldId) -> Result<[u32; 2], Rejection> {
    match field_id {
        FieldId::LargeScalePrecipitation => Ok([SNOW_GSP, RAIN_GSP]),
        FieldId::ConvectivePrecipitation => Ok([SNOW_CON, RAIN_CON]),
        _ => Err((Verdict::Reject, Code::UnsupportedField)),
    }
}

fn canonical_level(observation: &IconEuObservation<'_>) -> Result<f32, Rejection> {
    canonical_levels([observation]).map(|[level]| level)
}

/// Each check runs over all sides before the next one, as in the reference predicate.
#[allow(clippy::cast_possible_truncation, clippy::float_cmp)] // exact identity check
fn canonical_levels<const N: usize>(
    sides: [&IconEuObservation<'_>; N],
) -> Result<[f32; N], Rejection> {
    if sides.iter().any(|side| side.canonical_value.is_none()) {
        return Err((Verdict::Reject, Code::MissingValue));
    }
    let values = sides.map(|side| side.canonical_value.unwrap_or(f64::NAN));
    if values.iter().any(|value| !value.is_finite()) {
        return Err((Verdict::Reject, Code::NonFiniteValue));
    }
    if values.iter().any(|v| f64::from(*v as f32) != *v) {
        return Err((Verdict::Reject, Code::NonF32CanonicalValue));
    }
    if values.iter().any(|value| *value < 0.0) {
        return Err((Verdict::Reject, Code::NegativeAccumulatedAmount));
    }
    Ok(values.map(|value| value as f32))
}

fn check_pair_times([previous, current]: [&IconEuObservation<'_>; 2]) -> Result<(), Rejection> {
    let (Some(valid_prev), Some(valid_cur), Some(reset_prev), Some(reset_cur)) = (
        previous.valid_time_epoch_seconds,
        current.valid_time_epoch_seconds,
        previous.reset_epoch_seconds,
        current.reset_epoch_seconds,
    ) else {
        return Err((Verdict::Reject, Code::MissingTimeMetadata));
    };
    if valid_cur <= valid_prev {
        return Err((Verdict::Reject, Code::NonIncreasingValidTime));
    }
    if reset_prev != reset_cur {
        return Err((Verdict::Reject, Code::ResetMismatch));
    }
    Ok(())
}

/// The component records of an admitted observation.
fn admitted_components<'a>(
    field_id: FieldId,
    observation: &IconEuObservation<'a>,
) -> Result<&'a [Grib2ComponentProvenance], Rejection> {
    let expected = components_of(field_id)?;
    let source = observation
        .source
        .filter(|source| !source.components.is_empty())
        .ok_or((Verdict::Unresolved, Code::MissingPackingProvenance))?;
    let records = source.components.as_slice();
    let mut found: Vec<_> = records
        .iter()
        .map(|r| (r.discipline, r.parameter_category, r.parameter_number))
        .collect();
    found.sort_unstable();
    if found != expected.map(|number| (0, 1, number)) {
        return Err((Verdict::Reject, Code::ComponentSetMismatch));
    }
    if records[0].message_sha256 == records[1].message_sha256 {
        return Err((Verdict::Reject, Code::PackingProvenanceMismatch));
    }
    if !records.iter().all(is_icon_eu_source) {
        return Err((Verdict::Unresolved, Code::UnsupportedSourceClass));
    }
    if !records.iter().all(is_admitted_packing) || !has_exact_sum(records) {
        return Err((Verdict::Unresolved, Code::UnsupportedPacking));
    }
    if records.iter().any(|r| r.source_unit != AMOUNT_UNIT) {
        return Err((Verdict::Unresolved, Code::UnsupportedConversion));
    }
    if !records.iter().all(is_accumulation_from_run_start) {
        return Err((Verdict::Reject, Code::StatisticalProcessingMismatch));
    }
    check_run_identity(records, observation)?;
    match source.closure_verified {
        None => Err((Verdict::Unresolved, Code::MissingClosureReference)),
        Some(false) => Err((Verdict::Reject, Code::ComponentClosureViolation)),
        Some(true) => Ok(records),
    }
}

/// #230 octet identity of the DWD ICON-EU forecast and its regular grid (micro-degrees).
fn is_icon_eu_source(record: &Grib2ComponentProvenance) -> bool {
    record.centre == 78
        && record.type_of_generating_process == 2
        && record.generating_process_identifier == 2
        && record.grid_definition_template_number == 0
        && record.shape_of_the_earth == 6
        && (record.ni, record.nj) == (1_377, 657)
        && record.latitude_of_first_grid_point == 29_500_000
        && record.longitude_of_first_grid_point == 336_500_000
        && record.latitude_of_last_grid_point == 70_500_000
        && record.longitude_of_last_grid_point == 62_500_000
        && record.i_direction_increment == 62_500
        && record.j_direction_increment == 62_500
        && record.scanning_mode == 64
}

fn is_admitted_packing(record: &Grib2ComponentProvenance) -> bool {
    let is_positive_zero = record.reference_value.to_bits() == 0;
    record.encoding == CCSDS_ENCODING
        && !record.bitmap_present
        && record.decimal_scale_factor == 0
        && is_positive_zero
        && match record.bits_per_value {
            0 => record.length_of_time_range == 0,
            bits => bits <= MAX_ADMITTED_BITS,
        }
}

fn has_exact_sum(records: &[Grib2ComponentProvenance]) -> bool {
    let exponents = || {
        records
            .iter()
            .filter(|r| r.bits_per_value > 0)
            .map(|r| r.binary_scale_factor)
    };
    match (exponents().max(), exponents().min()) {
        (Some(high), Some(low)) => high.abs_diff(low) <= MAX_COMPONENT_EXPONENT_SPAN,
        _ => true,
    }
}

/// PDT 4.8, accumulation, one range from forecast time 0, all units minutes.
fn is_accumulation_from_run_start(record: &Grib2ComponentProvenance) -> bool {
    record.product_definition_template_number == 8
        && record.type_of_statistical_processing == 1
        && record.number_of_time_ranges == 1
        && record.type_of_time_increment == 2
        && record.indicator_of_unit_of_time_range == 0
        && record.indicator_of_unit_for_time_range == 0
        && record.forecast_time == 0
}

/// Both components end at the observation time and start at the declared reset.
fn check_run_identity(
    records: &[Grib2ComponentProvenance],
    observation: &IconEuObservation<'_>,
) -> Result<(), Rejection> {
    let consistent = records.iter().all(|record| {
        let reference = record.forecast_reference_epoch_seconds;
        let length = SECONDS_PER_MINUTE * i64::from(record.length_of_time_range);
        reference.checked_add(length).is_some_and(|valid_time| {
            observation.reset_epoch_seconds == Some(reference)
                && record.end_of_interval_epoch_seconds == valid_time
                && observation.valid_time_epoch_seconds == Some(valid_time)
        })
    });
    if consistent {
        Ok(())
    } else {
        Err((Verdict::Reject, Code::RunIdentityMismatch))
    }
}

/// Sum of `q_prev + q_cur` over the components whose `(R, E, D)` differ. Both admitted sides
/// hold the same two parameters with `R = +0.0` and `D = 0`, so only `E` can differ.
fn source_bound(before: &[Grib2ComponentProvenance], after: &[Grib2ComponentProvenance]) -> f64 {
    before
        .iter()
        .flat_map(|b| after.iter().map(move |a| (b, a)))
        .filter(|(b, a)| {
            a.parameter_number == b.parameter_number
                && a.binary_scale_factor != b.binary_scale_factor
        })
        .map(|(b, a)| quantum(b) + quantum(a))
        .sum()
}

/// Level spacing `2^E` in kg/m2 for `D = 0`; a constant run-start field is exact.
fn quantum(record: &Grib2ComponentProvenance) -> f64 {
    if record.bits_per_value == 0 {
        0.0
    } else {
        power_of_two(record.binary_scale_factor)
    }
}

/// Exact `2^exponent`, with 0 below and infinity above the binary64 range.
fn power_of_two(exponent: i32) -> f64 {
    match exponent {
        ..=-1_075 => 0.0,
        -1_074..=-1_023 => f64::from_bits(1 << (exponent + 1_074)),
        -1_022..=1_023 => 2.0_f64.powi(exponent),
        _ => f64::INFINITY,
    }
}

/// Spacing from a non-negative `f32` value to the next larger one.
fn ulp_f32(value: f32) -> f64 {
    f64::from(f32::from_bits(value.to_bits() + 1)) - f64::from(value)
}

/// A finite non-negative binary64 value as a reduced fraction.
fn f64_fraction(value: f64) -> String {
    if value == 0.0 {
        return "0".to_string();
    }
    let bits = value.to_bits();
    let biased = i64::try_from(bits >> F64_FRACTION_BITS).expect("eleven exponent bits");
    let stored = bits & ((1 << F64_FRACTION_BITS) - 1);
    let (mantissa, shift) = if biased == 0 {
        (stored, 0)
    } else {
        (stored | (1 << F64_FRACTION_BITS), biased - 1)
    };
    fraction(&Natural::shifted(mantissa, shift), F64_DYADIC_SCALE)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    #[allow(clippy::float_cmp)] // exact powers of two
    fn test_icon_eu_power_of_two_is_exact_at_the_range_borders() {
        assert_eq!(power_of_two(-1_074), f64::from_bits(1));
        assert_eq!(power_of_two(-1_023), f64::MIN_POSITIVE / 2.0);
        assert_eq!(power_of_two(-1_022), f64::MIN_POSITIVE);
        assert_eq!(power_of_two(-14), 1.0 / 16_384.0);
        assert_eq!(power_of_two(-1_075), 0.0);
        assert!(power_of_two(1_024).is_infinite());
    }

    #[test]
    fn test_icon_eu_fraction_names_the_binary64_value() {
        assert_eq!(f64_fraction(0.0), "0");
        assert_eq!(f64_fraction(3.0), "3");
        assert_eq!(f64_fraction(0.75), "3/4");
        assert_eq!(f64_fraction(2.0_f64.powi(-36)), "1/68719476736");
    }
}
