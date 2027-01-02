//! Philox counter-based RNG CPU reference implementation.
//!
//! This is a deterministic implementation of Philox4x32-10 intended to be
//! paired with WGSL kernels for reproducible GPU/CPU parity tests.

use crate::particle_identity::{
    LogicalParticleId, LogicalParticleIdentityError, LogicalParticlePopulation,
};
use thiserror::Error;

/// 128-bit Philox counter as 4 x 32-bit lanes (lane 0 is least significant).
pub type PhiloxCounter = [u32; 4];
/// 64-bit Philox key as 2 x 32-bit lanes.
pub type PhiloxKey = [u32; 2];

/// Number of rounds for the standard Philox4x32 generator.
pub const PHILOX_ROUNDS: u32 = 10;

const PHILOX_M0: u32 = 0xD251_1F53;
const PHILOX_M1: u32 = 0xCD9E_8D57;
const PHILOX_W0: u32 = 0x9E37_79B9;
const PHILOX_W1: u32 = 0xBB67_AE85;
const U32_TO_UNIT_SCALE_24BIT: f32 = 1.0 / 16_777_216.0;

#[allow(clippy::cast_possible_truncation)]
#[inline]
fn mul_hi_lo_u32(a: u32, b: u32) -> (u32, u32) {
    let product = u64::from(a) * u64::from(b);
    ((product >> 32) as u32, product as u32)
}

#[inline]
fn philox_round(counter: PhiloxCounter, key: PhiloxKey) -> PhiloxCounter {
    let (hi0, lo0) = mul_hi_lo_u32(PHILOX_M0, counter[0]);
    let (hi1, lo1) = mul_hi_lo_u32(PHILOX_M1, counter[2]);
    [
        hi1 ^ counter[1] ^ key[0],
        lo1,
        hi0 ^ counter[3] ^ key[1],
        lo0,
    ]
}

#[inline]
fn raise_key(key: PhiloxKey) -> PhiloxKey {
    [
        key[0].wrapping_add(PHILOX_W0),
        key[1].wrapping_add(PHILOX_W1),
    ]
}

/// Stateless Philox4x32 with configurable round count.
#[must_use]
pub fn philox4x32_with_rounds(
    mut counter: PhiloxCounter,
    mut key: PhiloxKey,
    rounds: u32,
) -> PhiloxCounter {
    for _ in 0..rounds {
        counter = philox_round(counter, key);
        key = raise_key(key);
    }
    counter
}

/// Stateless Philox4x32-10 block generation.
#[must_use]
pub fn philox4x32(counter: PhiloxCounter, key: PhiloxKey) -> PhiloxCounter {
    philox4x32_with_rounds(counter, key, PHILOX_ROUNDS)
}

/// Add `offset` blocks to a Philox counter (128-bit wrapping arithmetic).
#[must_use]
pub fn philox_counter_add(counter: PhiloxCounter, offset: u64) -> PhiloxCounter {
    let [mut c0, mut c1, mut c2, mut c3] = counter;
    let low = offset as u32;
    let high = (offset >> 32) as u32;

    let (next0, carry0) = c0.overflowing_add(low);
    c0 = next0;
    let (next1, carry1a) = c1.overflowing_add(high);
    let (next1b, carry1b) = next1.overflowing_add(u32::from(carry0));
    c1 = next1b;

    let carry1 = carry1a || carry1b;
    let (next2, carry2) = c2.overflowing_add(u32::from(carry1));
    c2 = next2;
    let (next3, _) = c3.overflowing_add(u32::from(carry2));
    c3 = next3;

    [c0, c1, c2, c3]
}

/// Address version for the complete logical population, independent of dispatch layout.
pub const LOGICAL_PHILOX_ADDRESSING_V1: &str = "logical_population_v1";

/// Independent particle random domains within one candidate Philox identity.
///
/// Offset `4 * 2^64` is taken by the diagnostic local steps of #630 (`gpu/timestep_local_steps.rs`).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ParticlePhiloxProcess {
    /// A fixed number of vertical Langevin substeps throughout this run.
    Turbulence { vertical_substeps: u32 },
    /// Initial release position sampling, reserved separately from turbulence.
    ReleaseSampling,
    /// Gaussian turbulent velocity at release, one block per logical ID at step zero.
    ReleaseTurbulence,
    /// Step above the boundary layer, one block per logical ID and step (#643). The original makes at
    /// most one such step in an interval.
    AboveLayerTurbulence,
}

/// Immutable per-process block layout for the full logical particle population.
#[derive(Debug, Clone, Copy)]
pub struct LogicalPhiloxLayout {
    population: LogicalParticlePopulation,
    blocks_per_particle: u32,
    process: ParticlePhiloxProcess,
}

/// Unsupported or invalid logical Philox draw address.
#[derive(Debug, Error, PartialEq, Eq)]
pub enum LogicalPhiloxError {
    /// Missing or out-of-population logical identity.
    #[error(transparent)]
    Identity(#[from] LogicalParticleIdentityError),
    /// The current WGSL Langevin kernels admit one through four vertical substeps.
    #[error("logical Langevin addressing requires 1..=4 vertical substeps, got {count}")]
    InvalidSubsteps { count: u32 },
    /// A draw block lies outside the process's fixed block allocation.
    #[error("Philox block {block} is outside the per-particle allocation of {blocks}")]
    BlockRange { block: u32, blocks: u32 },
}

impl LogicalPhiloxLayout {
    /// Construct the fixed run/process address layout from the complete population.
    ///
    /// # Errors
    /// Rejects unsupported turbulence substeps before any draw is requested.
    pub fn new(
        population: LogicalParticlePopulation,
        process: ParticlePhiloxProcess,
    ) -> Result<Self, LogicalPhiloxError> {
        let blocks_per_particle = match process {
            ParticlePhiloxProcess::Turbulence { vertical_substeps } => {
                if !(1..=4).contains(&vertical_substeps) {
                    return Err(LogicalPhiloxError::InvalidSubsteps {
                        count: vertical_substeps,
                    });
                }
                langevin_blocks(vertical_substeps)
            }
            ParticlePhiloxProcess::ReleaseSampling
            | ParticlePhiloxProcess::ReleaseTurbulence
            | ParticlePhiloxProcess::AboveLayerTurbulence => 1,
        };
        Ok(Self {
            population,
            blocks_per_particle,
            process,
        })
    }

    /// Number of Philox blocks reserved for one logical step over the whole population.
    #[must_use]
    pub fn blocks_per_step(self) -> u64 {
        u64::from(self.population.count()) * u64::from(self.blocks_per_particle)
    }

    /// Compute the per-process base for a logical step from the #51 base counter.
    ///
    /// Turbulence preserves the historic contiguous sequence for a full population
    /// in logical order. Release sampling occupies the disjoint offset interval
    /// starting at 2^64; turbulent release starts at 2 * 2^64. Both use step zero. The steps above
    /// the boundary layer start at 3 * 2^64 and stay below that plus 2^63.
    #[must_use]
    pub fn step_counter(self, mut base: PhiloxCounter, step: u32) -> PhiloxCounter {
        let domain = match self.process {
            ParticlePhiloxProcess::Turbulence { .. } => 0,
            ParticlePhiloxProcess::ReleaseSampling => 1,
            ParticlePhiloxProcess::ReleaseTurbulence => 2,
            ParticlePhiloxProcess::AboveLayerTurbulence => 3,
        };
        if domain != 0 {
            let (next, carry) = base[2].overflowing_add(domain);
            base[2] = next;
            base[3] = base[3].wrapping_add(u32::from(carry));
        }
        philox_counter_add(base, u64::from(step) * self.blocks_per_step())
    }

    /// Return the exact Philox counter for a logical particle and draw block.
    ///
    /// # Errors
    /// Rejects an identity outside the population or a block outside its process.
    pub fn counter(
        self,
        base: PhiloxCounter,
        step: u32,
        identity: LogicalParticleId,
        block: u32,
    ) -> Result<PhiloxCounter, LogicalPhiloxError> {
        self.population.validate_id(identity)?;
        if block >= self.blocks_per_particle {
            return Err(LogicalPhiloxError::BlockRange {
                block,
                blocks: self.blocks_per_particle,
            });
        }
        let offset =
            u64::from(identity.index()) * u64::from(self.blocks_per_particle) + u64::from(block);
        Ok(philox_counter_add(self.step_counter(base, step), offset))
    }
}

pub(crate) const fn langevin_blocks(substeps: u32) -> u32 {
    if substeps <= 2 {
        1
    } else {
        2
    }
}

/// Convert one `u32` to a reproducible uniform random value in `[0, 1)`.
///
/// Uses the high 24 bits so conversion is exactly representable in `f32`.
#[allow(clippy::cast_precision_loss)]
#[must_use]
pub fn u32_to_uniform01(value: u32) -> f32 {
    ((value >> 8) as f32) * U32_TO_UNIT_SCALE_24BIT
}

/// Convert a full Philox block to 4 uniform random values in `[0, 1)`.
#[must_use]
pub fn philox4x32_uniforms(counter: PhiloxCounter, key: PhiloxKey) -> [f32; 4] {
    let block = philox4x32(counter, key);
    [
        u32_to_uniform01(block[0]),
        u32_to_uniform01(block[1]),
        u32_to_uniform01(block[2]),
        u32_to_uniform01(block[3]),
    ]
}

/// Stateful deterministic Philox RNG stream.
#[derive(Debug, Clone)]
pub struct PhiloxRng {
    key: PhiloxKey,
    counter: PhiloxCounter,
    cached_block: PhiloxCounter,
    cached_index: usize,
}

impl PhiloxRng {
    /// Create a stream from an explicit key and counter.
    #[must_use]
    pub const fn new(key: PhiloxKey, counter: PhiloxCounter) -> Self {
        Self {
            key,
            counter,
            cached_block: [0; 4],
            cached_index: 4,
        }
    }

    fn refill(&mut self) {
        self.cached_block = philox4x32(self.counter, self.key);
        self.cached_index = 0;
        self.counter = philox_counter_add(self.counter, 1);
    }

    /// Next deterministic `u32` from the stream.
    #[must_use]
    pub fn next_u32(&mut self) -> u32 {
        if self.cached_index >= self.cached_block.len() {
            self.refill();
        }

        let value = self.cached_block[self.cached_index];
        self.cached_index += 1;
        value
    }

    /// Next deterministic uniform random in `[0, 1)`.
    #[must_use]
    pub fn next_uniform(&mut self) -> f32 {
        u32_to_uniform01(self.next_u32())
    }

    /// Next 4 uniforms from the stream.
    #[must_use]
    pub fn next_uniform4(&mut self) -> [f32; 4] {
        [
            self.next_uniform(),
            self.next_uniform(),
            self.next_uniform(),
            self.next_uniform(),
        ]
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_release_turbulence_domain_disjoint_at_maximum_population() {
        use crate::particle_identity::MAX_LOGICAL_PARTICLE_POPULATION;

        let population = LogicalParticlePopulation::new(MAX_LOGICAL_PARTICLE_POPULATION).unwrap();
        let initial =
            LogicalPhiloxLayout::new(population, ParticlePhiloxProcess::ReleaseTurbulence).unwrap();
        let position =
            LogicalPhiloxLayout::new(population, ParticlePhiloxProcess::ReleaseSampling).unwrap();
        let base = [u32::MAX, u32::MAX, u32::MAX, u32::MAX];
        let to_u128 = |counter: PhiloxCounter| {
            counter
                .into_iter()
                .enumerate()
                .fold(0_u128, |value, (word, limb)| {
                    value | (u128::from(limb) << (32 * word))
                })
        };
        let relative = |counter| to_u128(counter).wrapping_sub(to_u128(base));
        let first = LogicalParticleId::new(0).unwrap();
        let last = LogicalParticleId::new(MAX_LOGICAL_PARTICLE_POPULATION - 1).unwrap();
        let initial_first = relative(initial.counter(base, 0, first, 0).unwrap());
        assert_eq!(initial_first, 2_u128 << 64);
        assert!(relative(position.counter(base, 0, last, 0).unwrap()) < initial_first);
        assert_eq!(
            relative(initial.counter(base, 0, last, 0).unwrap()),
            initial_first + u128::from(last.index())
        );
        for vertical_substeps in 1..=4 {
            let transport = LogicalPhiloxLayout::new(
                population,
                ParticlePhiloxProcess::Turbulence { vertical_substeps },
            )
            .unwrap();
            let last_block = langevin_blocks(vertical_substeps) - 1;
            assert!(
                relative(transport.counter(base, u32::MAX, last, last_block).unwrap())
                    < 1_u128 << 64
            );
        }
        // Every step above the layer, also after the wrap of the run counter (#643).
        let above =
            LogicalPhiloxLayout::new(population, ParticlePhiloxProcess::AboveLayerTurbulence)
                .unwrap();
        let above_first = relative(above.counter(base, 0, first, 0).unwrap());
        assert_eq!(above_first, 3_u128 << 64);
        assert!(relative(initial.counter(base, 0, last, 0).unwrap()) < above_first);
        let above_last = relative(above.counter(base, u32::MAX, last, 0).unwrap());
        assert!(above_last < above_first + (1_u128 << 63));
        assert!(above.counter(base, 0, first, 1).is_err());
    }

    #[test]
    fn logical_address_boundaries_and_domains_do_not_alias() {
        use crate::particle_identity::MAX_LOGICAL_PARTICLE_POPULATION;
        let population = LogicalParticlePopulation::new(MAX_LOGICAL_PARTICLE_POPULATION).unwrap();
        let first = LogicalParticleId::new(0).unwrap();
        let last = LogicalParticleId::new(MAX_LOGICAL_PARTICLE_POPULATION - 1).unwrap();
        let turbulence = LogicalPhiloxLayout::new(
            population,
            ParticlePhiloxProcess::Turbulence {
                vertical_substeps: 4,
            },
        )
        .unwrap();
        let release =
            LogicalPhiloxLayout::new(population, ParticlePhiloxProcess::ReleaseSampling).unwrap();
        let base = [u32::MAX; 4];
        assert_eq!(turbulence.blocks_per_step(), 1_u64 << 32);
        assert_eq!(
            turbulence.counter(base, u32::MAX, last, 1).unwrap(),
            philox_counter_add(base, u64::MAX)
        );
        assert_eq!(
            release.counter(base, 0, first, 0).unwrap(),
            [u32::MAX, u32::MAX, 0, 0]
        );
        assert_ne!(
            turbulence.counter(base, u32::MAX, last, 1).unwrap(),
            release.counter(base, 0, first, 0).unwrap()
        );
        assert!(turbulence.counter(base, 0, first, 2).is_err());
        assert!(LogicalParticlePopulation::new(MAX_LOGICAL_PARTICLE_POPULATION + 1).is_err());
        assert!(LogicalParticleId::new(MAX_LOGICAL_PARTICLE_POPULATION).is_err());
        let small = LogicalParticlePopulation::new(7).unwrap();
        let mut counters = std::collections::BTreeSet::new();
        for process in [
            ParticlePhiloxProcess::ReleaseSampling,
            ParticlePhiloxProcess::AboveLayerTurbulence,
            ParticlePhiloxProcess::Turbulence {
                vertical_substeps: 4,
            },
        ] {
            let layout = LogicalPhiloxLayout::new(small, process).unwrap();
            for step in 0..3 {
                for index in 0..7 {
                    for block in 0..layout.blocks_per_particle {
                        assert!(counters.insert(
                            layout
                                .counter(base, step, LogicalParticleId::new(index).unwrap(), block)
                                .unwrap()
                        ));
                    }
                }
            }
        }
    }

    #[test]
    fn philox_zero_vector_matches_reference_block() {
        let counter = [0, 0, 0, 0];
        let key = [0, 0];
        let block = philox4x32(counter, key);
        assert_eq!(block, [0x6627_E8D5, 0xE169_C58D, 0xBC57_AC4C, 0x9B00_DBD8]);
    }

    #[test]
    fn philox_stream_is_deterministic_for_fixed_seed() {
        let key = [0xDECA_FBAD, 0x1234_5678];
        let counter = [0, 1, 2, 3];
        let mut rng_a = PhiloxRng::new(key, counter);
        let mut rng_b = PhiloxRng::new(key, counter);

        for _ in 0..64 {
            assert_eq!(rng_a.next_u32(), rng_b.next_u32());
        }
    }

    #[test]
    fn philox_uniform_distribution_mean_is_near_half() {
        let mut rng = PhiloxRng::new([0xA409_3822, 0x299F_31D0], [0x243F_6A88, 0x85A3_08D3, 0, 0]);
        let sample_count = 200_000_u32;
        let mut sum = 0.0_f64;

        for _ in 0..sample_count {
            let value = rng.next_uniform();
            assert!((0.0..1.0).contains(&value));
            sum += f64::from(value);
        }

        let mean = sum / f64::from(sample_count);
        assert!(
            (mean - 0.5).abs() < 0.01,
            "mean should be close to 0.5, got {mean}"
        );
    }

    #[test]
    fn philox_counter_add_handles_carry() {
        let counter = [u32::MAX, u32::MAX, 7, 9];
        let next = philox_counter_add(counter, 1);
        assert_eq!(next, [0, 0, 8, 9]);
    }
}
