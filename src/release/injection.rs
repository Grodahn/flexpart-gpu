//! Verified source admission and production forward initialization (#27).

#[path = "admission.rs"]
mod admission;

pub use admission::{AdmittedReleaseAllocation, ReleaseAllocationInput};

use crate::config::SpeciesConfig;
use crate::coords::{geo_to_grid, GeoCoord, GridDomain, RelativePosition};
use crate::gpu::release::ReleaseSampling;
use crate::particle_identity::{
    LogicalParticleId, LogicalParticleIdentityError, LogicalParticlePopulation,
};
use crate::particles::{Particle, ParticleError, ParticleInit};
use crate::physics::PhiloxKey;
use crate::release::{
    AllocationError, AllocationPolicy, AllocationVerificationError, ReleaseAllocation,
    ReleaseAllocationEntry, ReleaseAllocationReceipt, ReleaseError as LegacyReleaseError,
    ReleaseHeightRef, ReleaseManager, ReleaseSpec, ReleaseTime, VerifiedReleaseAllocation,
};
use std::ops::Range;
use std::sync::Arc;
use thiserror::Error;

/// Rejection at the verified release admission or injection-evidence boundary.
#[derive(Debug, Error)]
pub enum ReleaseInjectionError {
    /// Invalid authoritative #169 allocation inputs.
    #[error(transparent)]
    Allocation(#[from] AllocationError),
    /// Persisted source evidence failed #308 verification.
    #[error(transparent)]
    AllocationVerification(#[from] AllocationVerificationError),
    /// A persisted artifact was requested without a successful #108 receipt.
    #[error("persisted release allocation requires a verified #108 receipt")]
    MissingAllocationReceipt,
    /// The bridge did not supply a valid selected execution identity.
    #[error("invalid verified release allocation producer execution identity")]
    InvalidAllocationProducer,
    /// Device injection evidence is incomplete or inconsistent.
    #[error("release injection evidence: {0}")]
    InjectionEvidence(&'static str),
    /// An authoritative input or allocation artifact could not be encoded.
    #[error("release allocation artifact encoding: {0}")]
    AllocationArtifactEncoding(#[from] serde_json::Error),
    /// Invalid or unsupported source geometry, time, or diagnostic operation.
    #[error("unsupported release initialization: {0}")]
    Unsupported(String),
    /// Logical population out of range.
    #[error(transparent)]
    LogicalIdentity(#[from] LogicalParticleIdentityError),
    /// A cohort must own a nonempty part of the complete logical population.
    #[error("cohort {start}..{end} is no part of the population of {total} particles")]
    CohortRange {
        /// First logical index.
        start: u64,
        /// End of the logical indices.
        end: u64,
        /// Complete logical population.
        total: u64,
    },
    /// The resident batch exceeds capacity.
    #[error(transparent)]
    Particle(#[from] ParticleError),
    /// Legacy diagnostic preparation failed.
    #[error(transparent)]
    Legacy(#[from] LegacyReleaseError),
}

/// An immutable GPU payload template with aligned geometry descriptors.
pub(crate) struct PreparedReleaseBatch {
    pub(crate) particles: Vec<Particle>,
    pub(crate) samples: Vec<ReleaseSampling>,
}

impl PreparedReleaseBatch {
    pub(crate) fn as_slice(&self) -> &[Particle] {
        &self.particles
    }
    #[cfg(test)]
    pub(crate) fn capacity(&self) -> usize {
        self.particles.len()
    }
}

#[derive(Clone)]
struct SourceGeometry {
    lower: RelativePosition,
    height_m: f32,
    span: [f32; 3],
    strata: [u32; 3],
    seed: Option<u64>,
}

impl SourceGeometry {
    fn new(release: &ReleaseSpec, grid: &GridDomain) -> Result<Self, ReleaseInjectionError> {
        let invalid = || {
            ReleaseInjectionError::Unsupported(format!(
                "release `{}` geometry must lie inside the grid with representable AGL heights",
                release.id
            ))
        };
        let (lon_min, lon_max, lat_min, lat_max) = release.geometry.bounds();
        let (reference, z_min, z_max) = release.height.bounds();
        let lower = geo_to_grid(
            GeoCoord {
                lat: lat_min,
                lon: lon_min,
            },
            grid,
        );
        let upper = geo_to_grid(
            GeoCoord {
                lat: lat_max,
                lon: lon_max,
            },
            grid,
        );
        if reference != ReleaseHeightRef::Agl
            || z_max > f64::from(f32::MAX)
            || !grid.contains(&lower)
            || !grid.contains(&upper)
        {
            return Err(invalid());
        }
        let relative = lower.to_relative();
        let span = [
            (upper.x - lower.x) as f32,
            (upper.y - lower.y) as f32,
            (z_max - z_min) as f32,
        ];
        // Bound the represented endpoint as well as the authoritative f64 geometry. This also refuses
        // a corner whose only binary32 place is the exclusive east or north edge (#565).
        if i64::from(relative.cell_x) + (relative.frac_x + span[0]).floor() as i64
            >= (grid.nx - 1) as i64
            || i64::from(relative.cell_y) + (relative.frac_y + span[1]).floor() as i64
                >= (grid.ny - 1) as i64
            || !(z_min as f32 + span[2]).is_finite()
        {
            return Err(invalid());
        }
        let nx = (release.particle_count as f64).cbrt().ceil().max(1.0) as u32;
        let nz = release
            .particle_count
            .div_ceil(u64::from(nx) * u64::from(nx))
            .max(1);
        Ok(Self {
            lower: relative,
            height_m: z_min as f32,
            span,
            strata: [nx, nx, nz as u32],
            seed: release.sampling_seed,
        })
    }

    fn sampling(&self, member_index: u64, key: PhiloxKey) -> ReleaseSampling {
        let seed = self.seed.unwrap_or(0);
        ReleaseSampling {
            span: self.span,
            member_index: member_index as u32,
            strata: self.strata,
            seeded: u32::from(self.seed.is_some()),
            key: [key[0] ^ seed as u32, key[1] ^ (seed >> 32) as u32],
            pad: [0; 2],
        }
    }
}

#[derive(Clone)]
struct CanonicalReleaseSchedule {
    admission: Arc<AdmittedReleaseAllocation>,
    geometries: Arc<Vec<SourceGeometry>>,
    /// Members of each release that are out, counted from its first member.
    emitted: Vec<u64>,
    /// End of the members of each release that this schedule owns.
    ends: Arc<Vec<u64>>,
}

impl CanonicalReleaseSchedule {
    fn new(
        releases: &[ReleaseSpec],
        species: &[SpeciesConfig],
        input: ReleaseAllocationInput<'_>,
        grid: &GridDomain,
    ) -> Result<Self, ReleaseInjectionError> {
        let admission = Arc::new(AdmittedReleaseAllocation::new(releases, species, input)?);
        LogicalParticlePopulation::new(admission.allocation().total_logical_particles)?;
        if grid.nx < 2
            || grid.ny < 2
            || grid.nx > i32::MAX as usize
            || grid.ny > i32::MAX as usize
            || !grid.xlon0.is_finite()
            || !grid.ylat0.is_finite()
            || !grid.dx.is_finite()
            || !grid.dy.is_finite()
            || grid.dx <= 0.0
            || grid.dy <= 0.0
        {
            return Err(ReleaseInjectionError::Unsupported(
                "invalid release grid".into(),
            ));
        }
        let geometries = releases
            .iter()
            .map(|release| SourceGeometry::new(release, grid))
            .collect::<Result<Vec<_>, _>>()?;
        let ends = releases.iter().map(|release| release.particle_count);
        Ok(Self {
            admission,
            geometries: Arc::new(geometries),
            emitted: vec![0; releases.len()],
            ends: Arc::new(ends.collect()),
        })
    }

    /// The part of the same admission that owns the logical indices `range` (#577).
    ///
    /// Only the first and the last member of each release change. Identity, mass, time, geometry
    /// and random address of a member still follow from the complete allocation.
    fn cohort(&self, range: &Range<u64>) -> Result<Self, ReleaseInjectionError> {
        let allocation = self.admission.allocation();
        if range.is_empty() || range.end > allocation.total_logical_particles {
            return Err(ReleaseInjectionError::CohortRange {
                start: range.start,
                end: range.end,
                total: allocation.total_logical_particles,
            });
        }
        let member = |index: u64, release: &ReleaseAllocationEntry| {
            index
                .saturating_sub(release.first_logical_index)
                .min(release.particle_count)
        };
        let releases = &allocation.releases;
        Ok(Self {
            admission: Arc::clone(&self.admission),
            geometries: Arc::clone(&self.geometries),
            emitted: releases.iter().map(|r| member(range.start, r)).collect(),
            ends: Arc::new(releases.iter().map(|r| member(range.end, r)).collect()),
        })
    }

    fn eligible_count(
        &self,
        ordinal: usize,
        now: ReleaseTime,
    ) -> Result<u64, ReleaseInjectionError> {
        let allocation = self.admission.allocation();
        let entry = &allocation.releases[ordinal];
        let mut lower = self.emitted[ordinal];
        let mut upper = self.ends[ordinal];
        while lower < upper {
            let member = lower + (upper - lower) / 2;
            if allocation
                .logical_particle(entry.first_logical_index + member)?
                .release_time
                .unix_seconds()
                <= now.unix_seconds()
            {
                lower = member + 1;
            } else {
                upper = member;
            }
        }
        Ok(lower)
    }

    fn prepare(
        &self,
        timestamp: &str,
        available: usize,
        key: PhiloxKey,
    ) -> Result<Option<(Self, PreparedReleaseBatch)>, ReleaseInjectionError> {
        let now = ReleaseTime::parse_utc(timestamp).map_err(LegacyReleaseError::from)?;
        let time = i32::try_from(now.unix_seconds()).map_err(|_| {
            ReleaseInjectionError::Unsupported("release instant outside particle clock".into())
        })?;
        let targets = (0..self.emitted.len())
            .map(|ordinal| self.eligible_count(ordinal, now))
            .collect::<Result<Vec<_>, _>>()?;
        let count = targets
            .iter()
            .zip(&self.emitted)
            .map(|(target, emitted)| target - emitted)
            .sum::<u64>();
        if count > available as u64 {
            return Err(ParticleError::StoreFull {
                capacity: available,
            }
            .into());
        }
        if count == 0 {
            return Ok(None);
        }
        let mut particles = Vec::with_capacity(count as usize);
        let mut samples = Vec::with_capacity(count as usize);
        let allocation = self.admission.allocation();
        for (ordinal, &target) in targets.iter().enumerate() {
            let entry = &allocation.releases[ordinal];
            let geometry = &self.geometries[ordinal];
            for member in self.emitted[ordinal]..target {
                let init = allocation.logical_particle(entry.first_logical_index + member)?;
                particles.push(Particle::new_with_logical_id(
                    &ParticleInit {
                        cell_x: geometry.lower.cell_x,
                        cell_y: geometry.lower.cell_y,
                        pos_x: geometry.lower.frac_x,
                        pos_y: geometry.lower.frac_y,
                        pos_z: geometry.height_m,
                        mass: init.mass_kg,
                        release_point: i32::try_from(init.release_ordinal).map_err(|_| {
                            ReleaseInjectionError::Unsupported(
                                "release ordinal outside particle representation".into(),
                            )
                        })?,
                        class: 0,
                        time,
                    },
                    LogicalParticleId::new(init.logical_index)?,
                ));
                samples.push(geometry.sampling(init.member_index, key));
            }
        }
        let mut next = self.clone();
        next.emitted = targets;
        Ok(Some((next, PreparedReleaseBatch { particles, samples })))
    }
}

/// Separately owned canonical schedule and the explicitly requested historical diagnostic entry.
#[derive(Clone)]
pub(crate) struct ForwardReleaseSchedule {
    canonical: Option<CanonicalReleaseSchedule>,
    pub(crate) legacy: Option<ReleaseManager>,
}

impl ForwardReleaseSchedule {
    pub(crate) fn admit(
        releases: &[ReleaseSpec],
        species: &[SpeciesConfig],
        grid: GridDomain,
        input: ReleaseAllocationInput<'_>,
    ) -> Result<Self, ReleaseInjectionError> {
        let canonical = CanonicalReleaseSchedule::new(releases, species, input, &grid)?;
        let legacy = if matches!(input, ReleaseAllocationInput::Fresh)
            && releases
                .iter()
                .all(|release| release.sampling_seed.is_none())
        {
            Some(ReleaseManager::from_specs(releases, grid)?)
        } else {
            None
        };
        Ok(Self {
            canonical: Some(canonical),
            legacy,
        })
    }

    /// The part of an admitted canonical schedule that owns the logical indices `range`.
    ///
    /// The historical host scheduler knows no cohorts, so the part has none.
    pub(crate) fn cohort(&self, range: &Range<u64>) -> Result<Self, ReleaseInjectionError> {
        let canonical = self
            .canonical
            .as_ref()
            .ok_or(ReleaseInjectionError::InjectionEvidence(
                "cohorts require a canonical release schedule",
            ))?;
        Ok(Self {
            canonical: Some(canonical.cohort(range)?),
            legacy: None,
        })
    }

    /// Members that this schedule has not released yet.
    pub(crate) fn pending_members(&self) -> Option<u64> {
        self.canonical.as_ref().map(|schedule| {
            let ends = schedule.ends.iter();
            ends.zip(&schedule.emitted)
                .map(|(end, out)| end - out)
                .sum()
        })
    }

    pub(crate) fn legacy(manager: ReleaseManager) -> Self {
        Self {
            canonical: None,
            legacy: Some(manager),
        }
    }

    pub(crate) fn admitted_allocation(&self) -> Option<&AdmittedReleaseAllocation> {
        self.canonical
            .as_ref()
            .map(|schedule| schedule.admission.as_ref())
    }

    /// The admission as all cohorts share it.
    pub(crate) fn shared_admission(&self) -> Option<Arc<AdmittedReleaseAllocation>> {
        self.canonical
            .as_ref()
            .map(|schedule| Arc::clone(&schedule.admission))
    }

    pub(crate) fn supports_legacy_diagnostics(&self) -> bool {
        self.legacy.is_some()
    }

    pub(crate) fn prepare_batch(
        &self,
        timestamp: &str,
        available: usize,
        key: PhiloxKey,
    ) -> Result<Option<(Self, PreparedReleaseBatch)>, ReleaseInjectionError> {
        if let Some(canonical) = &self.canonical {
            return Ok(canonical
                .prepare(timestamp, available, key)?
                .map(|(schedule, batch)| {
                    (
                        Self {
                            canonical: Some(schedule),
                            legacy: self.legacy.clone(),
                        },
                        batch,
                    )
                }));
        }
        // Existing legacy test-only production callers have no admitted allocation.
        let legacy = self
            .legacy
            .as_ref()
            .ok_or(ReleaseInjectionError::InjectionEvidence(
                "missing release schedule",
            ))?;
        Ok(legacy
            .prepare_batch(timestamp, available)?
            .map(|(schedule, batch)| {
                let particles = batch.as_slice().to_vec();
                let samples = vec![
                    ReleaseSampling {
                        span: [0.; 3],
                        member_index: 0,
                        strata: [1; 3],
                        seeded: 0,
                        key,
                        pad: [0; 2]
                    };
                    particles.len()
                ];
                (
                    Self::legacy(schedule),
                    PreparedReleaseBatch { particles, samples },
                )
            }))
    }
}

#[cfg(test)]
#[path = "fraction_tests.rs"]
mod fraction_tests;

#[cfg(test)]
#[path = "cohort_tests.rs"]
mod cohort_tests;
