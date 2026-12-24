//! Exact binary rationals for the accumulation envelope (#484).
//!
//! The range and resolution decisions of the accumulation contract compare
//! products of binary64 inputs against integers near `2^64`, where binary64
//! itself resolves only 2048. Every finite binary64 value is an integer times a
//! power of two, so those comparisons can be made in integer arithmetic instead
//! of being rounded towards an admission.

/// Fraction bits stored in a binary64 value.
const BINARY64_FRACTION_BITS: u32 = 52;

/// Exponent of the least significant fraction bit of a subnormal binary64.
const BINARY64_SUBNORMAL_EXPONENT: i32 = -1074;

/// Widest factor whose product with another such factor still fits `u128`.
const PRODUCT_FACTOR_BITS: u32 = 64;

/// A positive value `mantissa * 2^exponent` with an odd mantissa.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(super) struct Dyadic {
    mantissa: u128,
    exponent: i32,
}

impl Dyadic {
    /// The exact value of a finite positive binary64, otherwise `None`.
    pub(super) fn from_positive(value: f64) -> Option<Self> {
        if !(value.is_finite() && value > 0.0) {
            return None;
        }
        let bits = value.to_bits();
        let fraction = bits & ((1 << BINARY64_FRACTION_BITS) - 1);
        // A positive value has a clear sign bit, so eleven exponent bits remain.
        #[allow(clippy::cast_possible_truncation)]
        let biased = (bits >> BINARY64_FRACTION_BITS) as i32;
        let (mantissa, exponent) = if biased == 0 {
            (fraction, BINARY64_SUBNORMAL_EXPONENT)
        } else {
            (
                fraction | (1 << BINARY64_FRACTION_BITS),
                BINARY64_SUBNORMAL_EXPONENT + biased - 1,
            )
        };
        Some(Self::normalized(u128::from(mantissa), exponent))
    }

    fn normalized(mantissa: u128, exponent: i32) -> Self {
        let shift = mantissa.trailing_zeros();
        Self {
            mantissa: mantissa >> shift,
            exponent: exponent + shift.cast_signed(),
        }
    }

    /// Product of two values, never above the exact one.
    ///
    /// The product is exact while both mantissas fit 64 bits, which covers any
    /// two binary64 inputs. A wider factor is truncated first, which lowers the
    /// result by less than `2^-63` relative.
    pub(super) fn product_lower_bound(self, other: Self) -> Self {
        let left = self.truncated();
        let right = other.truncated();
        Self::normalized(
            left.mantissa * right.mantissa,
            left.exponent + right.exponent,
        )
    }

    fn truncated(self) -> Self {
        let width = u128::BITS - self.mantissa.leading_zeros();
        let excess = width.saturating_sub(PRODUCT_FACTOR_BITS);
        Self {
            mantissa: self.mantissa >> excess,
            exponent: self.exponent + excess.cast_signed(),
        }
    }

    /// `floor(value * 2^bits)`, or `None` when it does not fit `u128`.
    pub(super) fn scaled_floor(self, bits: u32) -> Option<u128> {
        let shift = self.exponent + bits.cast_signed();
        let distance = shift.unsigned_abs();
        if shift < 0 {
            return Some(self.mantissa.checked_shr(distance).unwrap_or(0));
        }
        if distance > self.mantissa.leading_zeros() {
            return None;
        }
        self.mantissa.checked_shl(distance)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn dyadic(value: f64) -> Dyadic {
        Dyadic::from_positive(value).expect("a finite positive value")
    }

    #[test]
    fn test_dyadic_rejects_values_without_a_positive_magnitude() {
        for value in [0.0, -0.0, -1.0, f64::NAN, f64::INFINITY, f64::NEG_INFINITY] {
            assert_eq!(Dyadic::from_positive(value), None, "{value}");
        }
    }

    #[test]
    fn test_dyadic_scales_exactly_over_the_binary64_range() {
        assert_eq!(dyadic(3600.0).scaled_floor(52), Some(3600 << 52));
        assert_eq!(dyadic(0.75).scaled_floor(0), Some(0));
        assert_eq!(dyadic(0.75).scaled_floor(1), Some(1));
        assert_eq!(dyadic(0.75).scaled_floor(2), Some(3));
        // The smallest subnormal is one unit of 2^-1074.
        assert_eq!(dyadic(f64::from_bits(1)).scaled_floor(1074), Some(1));
        assert_eq!(dyadic(f64::from_bits(1)).scaled_floor(1073), Some(0));
        assert_eq!(dyadic(f64::MIN_POSITIVE).scaled_floor(1022), Some(1));
        assert_eq!(dyadic(f64::MAX).scaled_floor(0), None);
    }

    #[test]
    fn test_dyadic_shift_reports_overflow_at_the_u128_boundary() {
        assert_eq!(dyadic(1.0).scaled_floor(127), Some(1 << 127));
        assert_eq!(dyadic(1.0).scaled_floor(128), None);
        assert_eq!(dyadic(3.0).scaled_floor(126), Some(3 << 126));
        assert_eq!(dyadic(3.0).scaled_floor(127), None);
    }

    #[test]
    fn test_dyadic_product_is_exact_for_binary64_factors_and_never_above() {
        let factor = 1.0 + f64::EPSILON;
        // (1 + 2^-52)^2 = 1 + 2^-51 + 2^-104, which binary64 cannot hold.
        let square = dyadic(factor).product_lower_bound(dyadic(factor));
        assert_eq!(
            square.scaled_floor(104),
            Some((1 << 104) + (1 << 53) + 1),
            "the product of two binary64 values is exact"
        );
        // The 105-bit factor is truncated to its upper 64 bits, 1 + 2^-51.
        let cube = square.product_lower_bound(dyadic(1.0));
        assert_eq!(cube.scaled_floor(104), Some((1 << 104) + (1 << 53)));
    }
}
