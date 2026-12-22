//! The binary32 logarithm of the pinned FLEXPART 11.2 environment.
//!
//! Rust leaves the precision of `f32::ln` to the platform. The height integration
//! needs the words of the original instead, because one ULP of a logarithm shifts
//! every height above that layer (#313, #424).
//!
//! Derived from `math/logf.c` and `math/logf_data.c` of ARM optimized-routines
//! v24.05, from which the `logf` of glibc 2.43 originates.
//! Copyright (c) 2017-2023, Arm Limited. SPDX-License-Identifier: MIT
//! (full notice in `NOTICE.md`).

/// Bit pattern of the lower end of the reduced interval, about 0.7.
const REDUCED_INTERVAL_START: u32 = 0x3F33_0000;
const EXPONENT_MASK: u32 = 0xFF80_0000;
const MANTISSA_BITS: u32 = 23;
const TABLE_BITS: u32 = 4;
const TABLE_INTERVALS: usize = 1 << TABLE_BITS;

/// Binary64 bits of `1/c` and `ln(c)` for a point `c` near the center of each interval.
const INVERSE_AND_LOG_BITS: [(u64, u64); TABLE_INTERVALS] = [
    (0x3FF6_61EC_79F8_F3BE, 0xBFD5_7BF7_808C_AADE),
    (0x3FF5_71ED_4AAF_883D, 0xBFD2_BEF0_A7C0_6DDB),
    (0x3FF4_9539_F0F0_10B0, 0xBFD0_1EAE_7F51_3A67),
    (0x3FF3_C995_B0B8_0385, 0xBFCB_31D8_A682_24E9),
    (0x3FF3_0D19_0C88_64A5, 0xBFC6_574F_0AC0_7758),
    (0x3FF2_5E22_7B0B_8EA0, 0xBFC1_AA2B_C79C_8100),
    (0x3FF1_BB4A_4A1A_343F, 0xBFBA_4E76_CE8C_0E5E),
    (0x3FF1_2358_F08A_E5BA, 0xBFB1_973C_5A61_1CCC),
    (0x3FF0_953F_4199_00A7, 0xBFA2_52F4_38E1_0C1E),
    (0x3FF0_0000_0000_0000, 0x0000_0000_0000_0000),
    (0x3FEE_608C_FD9A_47AC, 0x3FAA_A5AA_5DF2_5984),
    (0x3FEC_A4B3_1F02_6AA0, 0x3FBC_5E53_AA36_2EB4),
    (0x3FEB_2036_576A_FCE6, 0x3FC5_26E5_7720_DB08),
    (0x3FE9_C2D1_63A1_AA2D, 0x3FCB_C286_0D22_4770),
    (0x3FE8_86E6_0378_41ED, 0x3FD1_058B_C8A0_7EE1),
    (0x3FE7_67DC_F553_4862, 0x3FD4_0430_57B6_EE09),
];

/// Coefficients of `r^4`, `r^3` and `r^2` in the polynomial for `ln(1 + r)`.
const QUARTIC: f64 = -0.250_893_422_142_371_54;
const CUBIC: f64 = 0.333_456_765_744_066;
const QUADRATIC: f64 = -0.499_999_748_580_210_3;

/// Natural logarithm with the exact result words of the pinned `logf`.
///
/// Covers the positive normal numbers, which include every ratio of valid
/// pressures or temperatures. Any other argument returns NaN, so that the height
/// check of the caller rejects the column.
///
/// Plain binary64 operations only: a fused multiply-add or a platform `ln` could
/// change the result between targets.
pub(super) fn pinned_logf(value: f32) -> f32 {
    if !value.is_normal() || value.is_sign_negative() {
        return f32::NAN;
    }
    // value = reduced * 2^exponent; the table index is the leading part of the offset.
    let bits = value.to_bits();
    let offset = bits.wrapping_sub(REDUCED_INTERVAL_START);
    let interval = (offset >> (MANTISSA_BITS - TABLE_BITS)) as usize % TABLE_INTERVALS;
    let exponent = offset.cast_signed() >> MANTISSA_BITS;
    let reduced = f32::from_bits(bits.wrapping_sub(offset & EXPONENT_MASK));

    let (inverse_bits, log_bits) = INVERSE_AND_LOG_BITS[interval];
    let r = f64::from(reduced) * f64::from_bits(inverse_bits) - 1.0;
    let base = f64::from_bits(log_bits) + f64::from(exponent) * std::f64::consts::LN_2;
    let r_squared = r * r;
    let tail = QUARTIC * r_squared + (CUBIC * r + QUADRATIC);
    // The final rounding to binary32 is the purpose of this function.
    #[allow(clippy::cast_possible_truncation)]
    let rounded = (tail * r_squared + (base + r)) as f32;
    rounded
}

#[cfg(test)]
#[path = "tests/pinned_logf.rs"]
mod tests;
