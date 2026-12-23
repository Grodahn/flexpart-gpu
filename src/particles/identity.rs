//! Versioned logical particle identity carried with the resident particle ABI.

use std::collections::BTreeSet;

use thiserror::Error;

use crate::particles::{Particle, ParticleInit, ParticleStore};

/// Maximum logical population supported by particle-addressed Philox v1.
/// Two Philox blocks per member must fit the shader's 32-bit block offset.
pub const MAX_LOGICAL_PARTICLE_POPULATION: u64 = 1 << 31;

/// Zero-based immutable index in the complete ordered release population.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Hash)]
pub struct LogicalParticleId(u32);

impl LogicalParticleId {
    /// Validate a #169 logical index before assigning particle identity.
    ///
    /// # Errors
    /// Returns an error when the index is outside the v1 representable population.
    pub fn new(index: u64) -> Result<Self, LogicalParticleIdentityError> {
        if index >= MAX_LOGICAL_PARTICLE_POPULATION {
            return Err(LogicalParticleIdentityError::IndexRange { index });
        }
        Ok(Self(
            u32::try_from(index).expect("index is bounded by the v1 population"),
        ))
    }

    /// Zero-based index used in Philox stream addressing.
    #[must_use]
    pub const fn index(self) -> u32 {
        self.0
    }

    /// Resident word encoding, reserving zero for particles with no identity.
    pub(super) const fn encoded(self) -> u32 {
        self.0 + 1
    }

    pub(super) fn from_encoded(encoded: u32) -> Option<Self> {
        encoded
            .checked_sub(1)
            .and_then(|index| Self::new(u64::from(index)).ok())
    }
}

impl Particle {
    /// Construct a particle with a validated logical member identity.
    #[must_use]
    pub fn new_with_logical_id(init: &ParticleInit, identity: LogicalParticleId) -> Self {
        let mut particle = Self::new(init);
        particle.pad0 = identity.encoded();
        particle
    }

    /// Logical identity encoded in the existing reserved particle word.
    #[must_use]
    pub fn logical_identity(&self) -> Option<LogicalParticleId> {
        LogicalParticleId::from_encoded(self.pad0)
    }
}

/// Assign logical IDs at the release boundary without changing the existing scheduler.
#[derive(Clone)]
pub(crate) struct LogicalReleaseIdentity {
    population: LogicalParticlePopulation,
    ranges: Vec<std::ops::Range<u64>>,
}

impl LogicalReleaseIdentity {
    pub(crate) fn new(
        counts: impl IntoIterator<Item = u64>,
    ) -> Result<Self, LogicalParticleIdentityError> {
        let mut total = 0_u64;
        let mut ranges = Vec::new();
        for count in counts {
            let end = total
                .checked_add(count)
                .ok_or(LogicalParticleIdentityError::PopulationRange { count: u64::MAX })?;
            ranges.push(total..end);
            total = end;
        }
        Ok(Self {
            population: LogicalParticlePopulation::new(total)?,
            ranges,
        })
    }

    pub(crate) fn population(&self) -> LogicalParticlePopulation {
        self.population
    }

    /// Assign the next member of an explicitly identified release.
    pub(crate) fn assign(
        &mut self,
        particle: &mut Particle,
    ) -> Result<(), LogicalParticleIdentityError> {
        let release = usize::try_from(particle.release_point)
            .ok()
            .and_then(|ordinal| self.ranges.get_mut(ordinal))
            .ok_or(LogicalParticleIdentityError::InvalidReleaseOrdinal {
                ordinal: particle.release_point,
            })?;
        let index = release
            .next()
            .ok_or(LogicalParticleIdentityError::InvalidReleaseOrdinal {
                ordinal: particle.release_point,
            })?;
        particle.pad0 = LogicalParticleId::new(index)?.encoded();
        Ok(())
    }

    /// Assign a release batch through its explicit new-slot list.
    pub(crate) fn assign_slots(
        &mut self,
        store: &mut ParticleStore,
        slots: &[usize],
    ) -> Result<(), LogicalParticleIdentityError> {
        for &slot in slots {
            let particle = store
                .get_mut(slot)
                .ok_or(LogicalParticleIdentityError::Missing { slot })?;
            self.assign(particle)?;
        }
        Ok(())
    }
}

/// Complete logical population independent of physical capacity or cohort size.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct LogicalParticlePopulation(u32);

impl LogicalParticlePopulation {
    /// Validate the complete logical member count for the v1 address space.
    ///
    /// # Errors
    /// Rejects empty or oversized logical populations.
    pub fn new(count: u64) -> Result<Self, LogicalParticleIdentityError> {
        if count == 0 || count > MAX_LOGICAL_PARTICLE_POPULATION {
            return Err(LogicalParticleIdentityError::PopulationRange { count });
        }
        Ok(Self(
            u32::try_from(count).expect("count is bounded by the v1 population"),
        ))
    }

    /// Complete logical member count.
    #[must_use]
    pub const fn count(self) -> u32 {
        self.0
    }

    /// Check a logical member belongs to this population.
    ///
    /// # Errors
    /// Rejects an identity from outside the population.
    pub fn validate_id(
        self,
        identity: LogicalParticleId,
    ) -> Result<(), LogicalParticleIdentityError> {
        if identity.index() >= self.0 {
            return Err(LogicalParticleIdentityError::OutsidePopulation {
                index: identity.index(),
                population: self.0,
            });
        }
        Ok(())
    }

    /// Validate active particle identities before a host/device transfer.
    /// Inactive slots may retain retired identities, but are never RNG consumers.
    ///
    /// # Errors
    /// Rejects absent, out-of-population or duplicate active particle identities.
    pub fn validate_particles(
        self,
        particles: &[Particle],
    ) -> Result<(), LogicalParticleIdentityError> {
        let mut active = BTreeSet::new();
        for (slot, particle) in particles.iter().enumerate().filter(|(_, p)| p.is_active()) {
            let identity = particle
                .logical_identity()
                .ok_or(LogicalParticleIdentityError::Missing { slot })?;
            self.validate_id(identity)?;
            if !active.insert(identity) {
                return Err(LogicalParticleIdentityError::Duplicate {
                    index: identity.index(),
                });
            }
        }
        Ok(())
    }
}

/// Invalid logical identity or population before device calculation.
#[derive(Debug, Error, PartialEq, Eq)]
pub enum LogicalParticleIdentityError {
    /// The release ordinal is absent from the declared population or already exhausted.
    #[error("logical release ordinal {ordinal} is invalid or exhausted")]
    InvalidReleaseOrdinal { ordinal: i32 },
    /// Requested population lies outside the supported v1 address space.
    #[error(
        "logical particle population {count} is outside 1..={MAX_LOGICAL_PARTICLE_POPULATION}"
    )]
    PopulationRange { count: u64 },
    /// Requested identity lies outside the supported v1 index range.
    #[error("logical particle index {index} exceeds the v1 address space")]
    IndexRange { index: u64 },
    /// An active particle has no valid logical identity.
    #[error("active particle at slot {slot} has no valid logical identity")]
    Missing { slot: usize },
    /// An identity belongs to a different or oversized population.
    #[error("logical particle index {index} is outside population {population}")]
    OutsidePopulation { index: u32, population: u32 },
    /// Two active particles claim the same immutable identity.
    #[error("duplicate active logical particle index {index}")]
    Duplicate { index: u32 },
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_logical_identity_uses_release_order_even_when_emission_is_interleaved() {
        let mut schedule = LogicalReleaseIdentity::new([12, 2]).unwrap();
        let mut particles = [Particle::new(&ParticleInit {
            cell_x: 0,
            cell_y: 0,
            pos_x: 0.0,
            pos_y: 0.0,
            pos_z: 0.0,
            mass: [0.0; 4],
            release_point: 1,
            class: 0,
            time: 0,
        }); 14];
        for particle in &mut particles[2..] {
            particle.release_point = 0;
        }
        for particle in &mut particles {
            schedule.assign(particle).unwrap();
        }
        assert_eq!(schedule.population().count(), 14);
        assert_eq!(
            particles.map(|particle| particle.logical_identity().unwrap().index()),
            [12, 13, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11]
        );
        assert!(schedule.assign(&mut particles[0]).is_err());
    }
}
