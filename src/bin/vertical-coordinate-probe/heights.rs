//! Host emulation of the height candidates: the same binary32 operations as the WGSL files.

/// Two storage words of one height; one-word formats leave the second word zero.
pub type Words = [u32; 2];

/// One representation of the height above ground.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Height {
    /// A: absolute binary32 height, the production format.
    Absolute,
    /// B: metre index and binary32 offset.
    MetreSplit,
    /// B with a conditional instead of an arithmetic carry.
    MetreSplitBranched,
    /// C: index of 1/128 m bands and binary32 offset.
    BinaryBandSplit,
    /// C: centimetre index and binary32 offset.
    CentimetreSplit,
    /// D: binary32 high and low part.
    Compensated,
    /// D with a barrier against reassociation by the shader compiler.
    CompensatedGuarded,
    /// F: signed 32-bit fixed point with 2^-14 m resolution.
    FixedPoint,
}

pub const ALL: [Height; 8] = [
    Height::Absolute,
    Height::MetreSplit,
    Height::MetreSplitBranched,
    Height::BinaryBandSplit,
    Height::CentimetreSplit,
    Height::Compensated,
    Height::CompensatedGuarded,
    Height::FixedPoint,
];

const BINARY_BANDS_PER_M: f32 = 128.0;
const CENTIMETRES_PER_M: f32 = 100.0;
const CENTIMETRE_M: f32 = 0.01;
const FIXED_UNITS_PER_M: f32 = 16384.0;

fn f(word: u32) -> f32 {
    f32::from_bits(word)
}

fn i(word: u32) -> i32 {
    word.cast_signed()
}

fn split(index: i32, offset: f32) -> Words {
    [index.cast_unsigned(), offset.to_bits()]
}

/// Nearest split of an exact height; an offset that rounds to a whole band moves the index.
fn encode_band(height_m: f64, bands_per_m: f64) -> Words {
    let bands = height_m * bands_per_m;
    let index = bands.floor();
    let offset = (bands - index) as f32;
    if offset >= 1.0 {
        split(index as i32 + 1, 0.0)
    } else {
        split(index as i32, offset)
    }
}

fn add_band(h: Words, dz: f32, bands_per_m: f32) -> Words {
    let bands = dz * bands_per_m;
    let whole = bands.trunc();
    let local = f(h[1]) + (bands - whole);
    let shift = local.floor();
    let offset = local - shift;
    let index = i(h[0]) + whole as i32 + shift as i32;
    if offset >= 1.0 {
        split(index + 1, 0.0)
    } else {
        split(index, offset)
    }
}

fn add_centimetre(h: Words, dz: f32) -> Words {
    let whole = (dz * CENTIMETRES_PER_M).trunc();
    let local = f(h[1]) + (dz - whole * CENTIMETRE_M);
    let shift = (local * CENTIMETRES_PER_M).floor();
    let mut offset = local - shift * CENTIMETRE_M;
    let mut index = i(h[0]) + whole as i32 + shift as i32;
    if offset < 0.0 {
        offset = 0.0;
    }
    if offset >= CENTIMETRE_M {
        offset = 0.0;
        index += 1;
    }
    split(index, offset)
}

fn add_compensated(h: Words, dz: f32) -> Words {
    let high = f(h[0]);
    let sum = high + dz;
    let part = sum - high;
    let error = (high - (sum - part)) + (dz - part);
    let low = f(h[1]) + error;
    let new_high = sum + low;
    [new_high.to_bits(), (low - (new_high - sum)).to_bits()]
}

impl Height {
    pub fn name(self) -> &'static str {
        match self {
            Self::Absolute => "A_absolute_f32",
            Self::MetreSplit => "B_metre_split",
            Self::MetreSplitBranched => "B_metre_split_branched",
            Self::BinaryBandSplit => "C_binary_band_split",
            Self::CentimetreSplit => "C_centimetre_split",
            Self::Compensated => "D_compensated",
            Self::CompensatedGuarded => "D_compensated_guarded",
            Self::FixedPoint => "F_fixed_point",
        }
    }

    pub fn wgsl(self) -> &'static str {
        match self {
            Self::Absolute => include_str!("a_absolute_f32.wgsl"),
            Self::MetreSplit => include_str!("b_metre_split.wgsl"),
            Self::MetreSplitBranched => include_str!("b_metre_split_branched.wgsl"),
            Self::BinaryBandSplit => include_str!("c_binary_band_split.wgsl"),
            Self::CentimetreSplit => include_str!("c_centimetre_split.wgsl"),
            Self::Compensated => include_str!("d_compensated.wgsl"),
            Self::CompensatedGuarded => include_str!("d_compensated_guarded.wgsl"),
            Self::FixedPoint => include_str!("f_fixed_point.wgsl"),
        }
    }

    /// Storage words that the format needs in the particle record.
    pub fn words(self) -> u32 {
        match self {
            Self::Absolute | Self::FixedPoint => 1,
            _ => 2,
        }
    }

    /// Nearest stored value of an exact height [m].
    pub fn encode(self, height_m: f64) -> Words {
        match self {
            Self::Absolute => [(height_m as f32).to_bits(), 0],
            Self::MetreSplit | Self::MetreSplitBranched => encode_band(height_m, 1.0),
            Self::BinaryBandSplit => encode_band(height_m, f64::from(BINARY_BANDS_PER_M)),
            Self::CentimetreSplit => {
                let index = (height_m * 100.0).floor();
                split(index as i32, (height_m - index / 100.0).max(0.0) as f32)
            }
            Self::Compensated | Self::CompensatedGuarded => {
                let high = height_m as f32;
                let low = (height_m - f64::from(high)) as f32;
                [high.to_bits(), low.to_bits()]
            }
            Self::FixedPoint => {
                let units = (height_m * f64::from(FIXED_UNITS_PER_M)).round_ties_even();
                [(units as i32).cast_unsigned(), 0]
            }
        }
    }

    /// Exact value of a stored height [m].
    pub fn decode(self, h: Words) -> f64 {
        let index = f64::from(i(h[0]));
        let offset = f64::from(f(h[1]));
        match self {
            Self::Absolute => f64::from(f(h[0])),
            Self::MetreSplit | Self::MetreSplitBranched => index + offset,
            Self::BinaryBandSplit => (index + offset) / f64::from(BINARY_BANDS_PER_M),
            Self::CentimetreSplit => index / 100.0 + offset,
            Self::Compensated | Self::CompensatedGuarded => f64::from(f(h[0])) + offset,
            Self::FixedPoint => index / f64::from(FIXED_UNITS_PER_M),
        }
    }

    /// Add one binary32 displacement [m].
    pub fn add(self, h: Words, dz: f32) -> Words {
        match self {
            Self::Absolute => [(f(h[0]) + dz).to_bits(), 0],
            Self::MetreSplit | Self::MetreSplitBranched => add_band(h, dz, 1.0),
            Self::BinaryBandSplit => add_band(h, dz, BINARY_BANDS_PER_M),
            Self::CentimetreSplit => add_centimetre(h, dz),
            Self::Compensated | Self::CompensatedGuarded => add_compensated(h, dz),
            Self::FixedPoint => {
                let units = (dz * FIXED_UNITS_PER_M).round_ties_even() as i32;
                [i(h[0]).wrapping_add(units).cast_unsigned(), 0]
            }
        }
    }

    /// The inclusive comparison `height >= threshold` on the stored words.
    pub fn at_least(self, h: Words, threshold: Words) -> bool {
        match self {
            Self::Absolute => f(h[0]) >= f(threshold[0]),
            Self::Compensated | Self::CompensatedGuarded => {
                f(h[0]) > f(threshold[0])
                    || (f(h[0]) >= f(threshold[0]) && f(h[1]) >= f(threshold[1]))
            }
            Self::FixedPoint => i(h[0]) >= i(threshold[0]),
            _ => {
                i(h[0]) > i(threshold[0])
                    || (i(h[0]) == i(threshold[0]) && f(h[1]) >= f(threshold[1]))
            }
        }
    }

    /// The binary32 height that an unchanged consumer receives.
    pub fn project(self, h: Words) -> f32 {
        match self {
            Self::Absolute => f(h[0]),
            Self::MetreSplit | Self::MetreSplitBranched => i(h[0]) as f32 + f(h[1]),
            Self::BinaryBandSplit => (i(h[0]) as f32 + f(h[1])) / BINARY_BANDS_PER_M,
            Self::CentimetreSplit => i(h[0]) as f32 * CENTIMETRE_M + f(h[1]),
            Self::Compensated | Self::CompensatedGuarded => f(h[0]) + f(h[1]),
            Self::FixedPoint => i(h[0]) as f32 / FIXED_UNITS_PER_M,
        }
    }

    /// Distance above a stored level [m], without forming the absolute height.
    pub fn above(self, h: Words, low: Words) -> f32 {
        let index = i(h[0]).wrapping_sub(i(low[0])) as f32;
        let offset = f(h[1]) - f(low[1]);
        match self {
            Self::Absolute => f(h[0]) - f(low[0]),
            Self::MetreSplit | Self::MetreSplitBranched => index + offset,
            Self::BinaryBandSplit => (index + offset) / BINARY_BANDS_PER_M,
            Self::CentimetreSplit => index * CENTIMETRE_M + offset,
            Self::Compensated | Self::CompensatedGuarded => (f(h[0]) - f(low[0])) + offset,
            Self::FixedPoint => index / FIXED_UNITS_PER_M,
        }
    }

    /// Largest rounding error [m] of one addition that ends at `after` (binary32: half its spacing).
    /// `None` for the centimetre bands, whose inexact scale has no useful constant bound.
    pub fn step_bound(self, before: Words, after: Words, dz: f32) -> Option<f64> {
        const HALF_ULP_OF_ONE: f64 = 1.0 / 16_777_216.0;
        let half_spacing = |value: f32| f64::from(value.abs().next_up() - value.abs()) / 2.0;
        match self {
            Self::Absolute => Some(half_spacing(f(after[0]))),
            // One sum below 2 and one borrow below 1.
            Self::MetreSplit | Self::MetreSplitBranched => Some(1.5 * HALF_ULP_OF_ONE),
            Self::BinaryBandSplit => Some(1.5 * HALF_ULP_OF_ONE / f64::from(BINARY_BANDS_PER_M)),
            Self::CentimetreSplit => None,
            // Only the sum of the two low terms rounds; both stay below one spacing of the height.
            Self::Compensated | Self::CompensatedGuarded => {
                let largest = f(before[0]).abs().max(f(after[0]).abs()).max(dz.abs());
                Some(half_spacing(2.0 * half_spacing(largest) as f32) * 4.0)
            }
            Self::FixedPoint => Some(0.5 / f64::from(FIXED_UNITS_PER_M)),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const SPLITS: [Height; 3] = [
        Height::MetreSplit,
        Height::MetreSplitBranched,
        Height::BinaryBandSplit,
    ];

    #[test]
    fn test_split_carry_and_borrow_keep_canonical_offset() {
        for height in SPLITS {
            for start in [0.0, 1.0, 999.0, 8500.75, 20000.0] {
                for dz in [
                    0.0, 0.25, -0.25, 1.0, -1.0, 2.75, -2.75, 150.5, -150.5, 1.0e-30, -1.0e-30,
                ] {
                    let sum = height.add(height.encode(start), dz);
                    assert!((0.0..1.0).contains(&f(sum[1])), "{height:?} {start} {dz}");
                    assert!((height.decode(sum) - (start + f64::from(dz))).abs() < 1.0e-7);
                }
            }
        }
    }

    #[test]
    fn test_split_tiny_borrow_at_band_edge_never_stores_one() {
        for exponent in [24, 25, 26, 30] {
            let dz = -(2.0_f32.powi(-exponent));
            let sum = Height::MetreSplit.add(Height::MetreSplit.encode(1000.0), dz);
            let expected = if exponent == 24 {
                split(999, 1.0 - 2.0_f32.powi(-24))
            } else {
                split(1000, 0.0)
            };
            assert_eq!(sum, expected, "2^-{exponent}");
        }
    }

    #[test]
    fn test_all_formats_keep_exact_heights_and_order() {
        for height in ALL {
            let [low, high] = [height.encode(8500.75), height.encode(8501.0)];
            assert!((height.decode(low) - 8500.75).abs() < 1.0e-9);
            assert!(height.at_least(high, low) && height.at_least(low, low));
            assert!(!height.at_least(low, high));
            assert_eq!(height.project(high).to_bits(), 8501.0_f32.to_bits());
            assert!((height.above(high, low) - 0.25).abs() < 1.0e-7);
        }
    }

    #[test]
    fn test_absolute_loses_and_two_word_formats_keep_sub_ulp_steps() {
        let quarter_spacing = 2.0_f32.powi(-12);
        for height in ALL {
            let mut state = height.encode(8500.75);
            for _ in 0..4 {
                state = height.add(state, quarter_spacing);
            }
            let moved = height.decode(state) - 8500.75;
            let expected = if height == Height::Absolute {
                0.0
            } else {
                2.0_f64.powi(-10)
            };
            assert!((moved - expected).abs() < 1.0e-6, "{height:?} {moved}");
        }
    }
}
