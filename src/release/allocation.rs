//! Cohort-independent release mass partitioning (#169).
//!
//! A validated, species-bound list of [`ReleaseSpec`] values is mapped to one
//! complete logical particle population before any execution partitioning.
//! The initial mass of every logical particle in every species lane and its
//! nominal release instant are pure functions of the ordered release list, the
//! bound species table and the versioned [`AllocationPolicy`]. Physical buffer
//! capacity, cohort size and execution order are not inputs, so a cohort cannot
//! be renormalized to the release inventory.
//!
//! FLEXPART 11.1 counterpart (revision `c70586c2`): an explicit positive
//! `PARTS` per release (`readoptions_mod.f90:2449,2460-2467`) and one mass per
//! species for every particle of a release, `xmass(i,k) / real(npart(i))`
//! (`initialise_mod.f90:249-251`). The release-instant rule is a candidate
//! decision. `docs/release-allocation.md` records the contract, alternatives and
//! numerical limits.

use std::collections::{BTreeMap, BTreeSet};

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use thiserror::Error;

use super::spec::is_identity;
use super::{validate_release_bindings, ReleaseProfile, ReleaseQuantity, ReleaseSpec, ReleaseTime};
use crate::config::{ConfigError, SpeciesConfig};
use crate::particles::MAX_SPECIES;

/// Version of the allocation wire format and its interpretation.
pub const RELEASE_ALLOCATION_SCHEMA_VERSION: u32 = 1;

/// Largest supported total logical population, 2^53 particles.
///
/// Every count and partial count up to this value converts to `f64` exactly, so
/// each lane mass is one correctly rounded `f64` quotient.
pub const MAX_LOGICAL_PARTICLES: u64 = 1 << 53;

/// Bound on `|N m - M| / M` for one release lane with requested mass `M` [kg],
/// logical count `N` and binary32 particle mass `m` [kg].
///
/// `m` is the `f64` quotient `M / N` (relative error at most 2^-53) rounded once
/// to the nearest binary32 normal value (relative error at most 2^-24). The
/// `f64` product `N m` adds one further 2^-53 rounding and the residual
/// subtraction is exact (Sterbenz). The first-order sum 2^-24 + 2^-52 plus
/// higher-order terms stays below 2^-24 + 2^-51. The bound is derived from the
/// representation, not from observed residuals, and is independent of `N`.
#[must_use]
pub fn lane_relative_bound() -> f64 {
    f64::from(f32::EPSILON) / 2.0 + 2.0 * f64::EPSILON
}

/// Bound for an aggregate of `terms` lanes summed sequentially in `f64`.
///
/// Each lane satisfies [`lane_relative_bound`]. Sequential summation of `k`
/// nonnegative terms adds at most `gamma(k-1) <= 2 (k-1) 2^-53` relative error
/// to each of the requested and represented sums while `(k-1) 2^-53 <= 1/2`,
/// which holds for every supported release count.
#[must_use]
#[allow(clippy::cast_precision_loss)] // Lane counts are far below 2^53.
pub fn aggregate_relative_bound(terms: usize) -> f64 {
    f64::from(f32::EPSILON) / 2.0 + 2.0 * (terms as f64 + 1.0) * f64::EPSILON
}

/// Versioned rule set mapping releases to logical particles.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AllocationPolicy {
    /// FLEXPART-native explicit counts with equal mass per release lane.
    ///
    /// - Counts: each release receives exactly its `ReleaseSpec::particle_count`;
    ///   the logical population is their sum. No proportional redistribution.
    /// - Identity: releases occupy contiguous logical index ranges in release
    ///   order; member `k` of release `r` has index `first(r) + k`.
    /// - Species: one shared population per release. Every member carries every
    ///   lane of its release; unlisted lanes carry zero.
    /// - Mass: `m = (M as f64 / N as f64) as f32`, the same binary32 value for every
    ///   member. A positive lane requires a normal binary32 `m`. The residual is
    ///   recorded and bounded, never redistributed.
    /// - Time: an instantaneous release makes every member eligible at its instant.
    ///   A uniform window `[s, e]` makes member `k` eligible at
    ///   `s + ceil((k + 1) (e - s) / N)` whole seconds.
    ExplicitReleaseCountsEqualMassV1,
}

/// Errors that reject a complete allocation before any particle is produced.
#[derive(Debug, Error)]
pub enum AllocationError {
    /// The release list or its species binding is invalid.
    #[error("release allocation input: {0}")]
    Binding(#[from] ConfigError),
    /// The release list is empty.
    #[error("release allocation requires at least one release")]
    NoReleases,
    /// Activity requires a conversion that policy v1 does not define.
    #[error("release `{release}`: activity inventory cannot be allocated as particle mass")]
    Activity { release: String },
    /// Release identity, lane identity or lane uniqueness is inconsistent.
    #[error("release allocation identity: {0}")]
    Identity(String),
    /// A release requested no particles.
    #[error("release `{release}`: at least one logical particle is required")]
    ZeroParticles { release: String },
    /// A release has no positive inventory lane.
    #[error("release `{release}`: at least one positive inventory lane is required")]
    NoPositiveInventory { release: String },
    /// The release count exceeds the existing `i32` release-point layout.
    #[error("{count} releases exceed the supported release ordinal range")]
    ReleaseOrdinalRange { count: usize },
    /// The total logical population exceeds [`MAX_LOGICAL_PARTICLES`].
    #[error("logical particle population exceeds {MAX_LOGICAL_PARTICLES}")]
    PopulationRange,
    /// A requested inventory is negative, negative zero or not finite.
    #[error(
        "release `{release}` species `{species}`: requested mass must be finite and nonnegative"
    )]
    InvalidInventory { release: String, species: String },
    /// A positive lane mass underflows, overflows or is subnormal in binary32.
    #[error(
        "release `{release}` species `{species}`: per-particle mass {quotient_kg:e} kg over {particle_count} particles is not a normal binary32 value"
    )]
    UnrepresentableParticleMass {
        release: String,
        species: String,
        quotient_kg: f64,
        particle_count: u64,
    },
    /// The represented inventory violates the derived representation bound.
    #[error("{scope}: represented inventory residual exceeds the derived bound")]
    RepresentationBound { scope: String },
    /// A uniform window is not strictly increasing or a release instant is out of range.
    #[error("release `{release}`: invalid release time profile")]
    InvalidProfile { release: String },
    /// A logical index lies outside the population.
    #[error("logical particle index {index} is outside the population of {total}")]
    LogicalIndexOutOfRange { index: u64, total: u64 },
    /// A cohort partition contains one logical index more than once.
    #[error("cohort partition repeats logical particle index {index}")]
    DuplicateLogicalIndex { index: u64 },
    /// A cohort partition omits a logical index.
    #[error("cohort partition omits logical particle index {index}")]
    MissingLogicalIndex { index: u64 },
    /// Serialized evidence uses another schema version.
    #[error("unsupported release allocation schema version {0}")]
    SchemaVersion(u32),
    /// Serialized evidence differs from the recomputation under its policy.
    #[error("release allocation evidence does not match its policy recomputation")]
    EvidenceMismatch,
}

/// One species lane of one release.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct LaneAllocation {
    /// Species identity from the bound #10 table.
    pub species_id: String,
    /// Zero-based particle mass lane.
    pub mass_slot: u8,
    /// Requested interval-integrated inventory [kg].
    pub requested_kg: f64,
    /// Initial mass of every member of the release in this lane [kg].
    pub particle_mass_kg: f32,
    /// IEEE 754 binary32 bits of `particle_mass_kg`, the lossless value.
    pub particle_mass_bits: u32,
    /// `particle_count * particle_mass_kg` evaluated in `f64` [kg].
    pub represented_kg: f64,
    /// `represented_kg - requested_kg` [kg].
    pub residual_kg: f64,
    /// `|residual_kg| / requested_kg`, zero for a zero request.
    pub relative_residual: f64,
}

/// The complete logical particle allocation of one release.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ReleaseAllocationEntry {
    /// Canonical release identity.
    pub release_id: String,
    /// Zero-based release order, equal to the existing `release_point`.
    pub release_ordinal: u32,
    /// Logical index of member zero.
    pub first_logical_index: u64,
    /// Number of logical members.
    pub particle_count: u64,
    /// Canonical interval-integrated time profile.
    pub profile: ReleaseProfile,
    /// Nominal eligibility instant of member zero.
    pub first_release_time: ReleaseTime,
    /// Nominal eligibility instant of the last member.
    pub last_release_time: ReleaseTime,
    /// Requested lanes in ascending mass-slot order.
    pub lanes: Vec<LaneAllocation>,
}

/// Requested and represented inventory over several lanes.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct InventoryCheck {
    /// Number of lanes summed sequentially in release order.
    pub lanes: usize,
    /// Sum of requested inventories [kg].
    pub requested_kg: f64,
    /// Sum of represented inventories [kg].
    pub represented_kg: f64,
    /// `represented_kg - requested_kg` [kg].
    pub residual_kg: f64,
    /// `|residual_kg| / requested_kg`, zero for a zero request.
    pub relative_residual: f64,
    /// [`aggregate_relative_bound`] for this number of lanes.
    pub relative_bound: f64,
}

/// One species lane summed over all releases.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SpeciesAllocationTotal {
    /// Species identity from the bound #10 table.
    pub species_id: String,
    /// Zero-based particle mass lane.
    pub mass_slot: u8,
    /// Sums over the releases requesting this lane.
    pub inventory: InventoryCheck,
}

/// Serializable allocation fields shared by construction and evidence.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ReleaseAllocationFields {
    /// Allocation rules used.
    pub policy: AllocationPolicy,
    /// Sum of all release counts.
    pub total_logical_particles: u64,
    /// [`lane_relative_bound`].
    pub lane_relative_bound: f64,
    /// Releases in canonical order.
    pub releases: Vec<ReleaseAllocationEntry>,
    /// Requested lanes in ascending mass-slot order.
    pub species: Vec<SpeciesAllocationTotal>,
    /// All lanes of all releases, in kilograms.
    pub total: InventoryCheck,
}

#[derive(Serialize, Deserialize)]
enum ReleaseAllocationSchema {
    #[serde(rename = "flexpart-gpu.release-allocation")]
    ReleaseAllocation,
}

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
struct ReleaseAllocationDocument {
    schema: ReleaseAllocationSchema,
    schema_version: u32,
    allocation: ReleaseAllocationFields,
}

/// The validated complete allocation and its machine-readable evidence.
///
/// Deserialization recomputes the allocation from its requested inputs and
/// rejects evidence that differs in any field.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(
    try_from = "ReleaseAllocationDocument",
    into = "ReleaseAllocationDocument"
)]
pub struct ReleaseAllocation(ReleaseAllocationFields);

impl std::ops::Deref for ReleaseAllocation {
    type Target = ReleaseAllocationFields;

    fn deref(&self) -> &Self::Target {
        &self.0
    }
}

impl From<ReleaseAllocation> for ReleaseAllocationDocument {
    fn from(value: ReleaseAllocation) -> Self {
        Self {
            schema: ReleaseAllocationSchema::ReleaseAllocation,
            schema_version: RELEASE_ALLOCATION_SCHEMA_VERSION,
            allocation: value.0,
        }
    }
}

impl TryFrom<ReleaseAllocationDocument> for ReleaseAllocation {
    type Error = AllocationError;

    fn try_from(document: ReleaseAllocationDocument) -> Result<Self, Self::Error> {
        if document.schema_version != RELEASE_ALLOCATION_SCHEMA_VERSION {
            return Err(AllocationError::SchemaVersion(document.schema_version));
        }
        let fields = document.allocation;
        let inputs = fields
            .releases
            .iter()
            .map(|release| ReleaseInput {
                id: &release.release_id,
                profile: release.profile,
                particle_count: release.particle_count,
                lanes: release
                    .lanes
                    .iter()
                    .map(|lane| LaneInput {
                        species_id: &lane.species_id,
                        mass_slot: lane.mass_slot,
                        requested_kg: lane.requested_kg,
                    })
                    .collect(),
            })
            .collect::<Vec<_>>();
        let recomputed = build(fields.policy, &inputs)?;
        if recomputed.0 == fields {
            Ok(recomputed)
        } else {
            Err(AllocationError::EvidenceMismatch)
        }
    }
}

/// Authoritative #53 artifact and input hashes selected by the consuming workflow.
///
/// The caller must obtain these values from the verified run manifest for its
/// intended execution. They must never be derived from an untrusted allocation
/// document. The input artifacts are the compact JSON encodings of the ordered
/// `ReleaseSpec` and `SpeciesConfig` slices, respectively.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ReleaseAllocationReceipt {
    /// #53 run identity, a lowercase SHA-256 digest.
    pub run_id: String,
    /// #53 normalized, case-scoped key of the allocation output artifact.
    pub artifact_key: String,
    /// SHA-256 of the exact allocation artifact bytes.
    pub allocation_sha256: String,
    /// SHA-256 of `serde_json::to_vec(releases)` in canonical release order.
    pub release_specs_sha256: String,
    /// SHA-256 of `serde_json::to_vec(species)` in configured slot order.
    pub species_table_sha256: String,
}

/// Errors that prevent publication of an allocation with authoritative attribution.
#[derive(Debug, Error)]
pub enum AllocationVerificationError {
    /// The caller did not provide a valid run and case-scoped artifact identity.
    #[error("invalid expected allocation run or artifact identity")]
    InvalidContext,
    /// The receipt belongs to a different run.
    #[error("release allocation run identity mismatch")]
    RunMismatch,
    /// The receipt identifies another artifact within the run.
    #[error("release allocation artifact identity mismatch")]
    ArtifactMismatch,
    /// The allocation bytes differ from the recorded output artifact.
    #[error("release allocation artifact SHA-256 mismatch")]
    ArtifactHashMismatch,
    /// The ordered canonical releases differ from the recorded input.
    #[error("ordered ReleaseSpec input SHA-256 mismatch")]
    ReleaseSpecsMismatch,
    /// The complete configured species table differs from the recorded input.
    #[error("species table input SHA-256 mismatch")]
    SpeciesTableMismatch,
    /// The allocation cannot be constructed from the authoritative inputs.
    #[error(transparent)]
    Allocation(#[from] AllocationError),
    /// The authoritative input serialization failed.
    #[error("cannot encode authoritative allocation inputs: {0}")]
    InputEncoding(serde_json::Error),
    /// The document is malformed or fails internal allocation validation.
    #[error("invalid release allocation document: {0}")]
    Document(serde_json::Error),
    /// The internally valid document allocates a different logical population.
    #[error("release allocation does not match the authoritative inputs and policy")]
    AllocationMismatch,
}

/// An allocation verified against the intended run, exact artifact bytes and
/// complete authoritative source inputs before downstream particle injection.
#[derive(Debug, Clone)]
pub struct VerifiedReleaseAllocation {
    allocation: ReleaseAllocation,
    receipt: ReleaseAllocationReceipt,
}

impl VerifiedReleaseAllocation {
    /// Verify a serialized allocation before publishing it to a consumer.
    ///
    /// `receipt` comes from the independently verified #53 artifact maps.
    /// `expected_run_id` and `expected_artifact_key` select the intended run
    /// and allocation in the calling workflow. The same bytes checked against
    /// the receipt are deserialized and compared with a fresh allocation.
    ///
    /// # Errors
    /// Rejects invalid context, stale identities, mismatched input or output
    /// hashes, malformed evidence and differences from the expected allocation.
    pub fn verify(
        bytes: &[u8],
        releases: &[ReleaseSpec],
        species: &[SpeciesConfig],
        policy: AllocationPolicy,
        expected_run_id: &str,
        expected_artifact_key: &str,
        receipt: &ReleaseAllocationReceipt,
    ) -> Result<Self, AllocationVerificationError> {
        use AllocationVerificationError as Error;

        if expected_run_id.len() != 64
            || !expected_run_id
                .bytes()
                .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
            || !expected_artifact_key.contains('/')
            || expected_artifact_key.contains(['\\', ':'])
            || expected_artifact_key
                .split('/')
                .any(|part| !is_identity(part) || matches!(part, "." | ".."))
        {
            return Err(Error::InvalidContext);
        }
        if receipt.run_id != expected_run_id {
            return Err(Error::RunMismatch);
        }
        if receipt.artifact_key != expected_artifact_key {
            return Err(Error::ArtifactMismatch);
        }
        if receipt.allocation_sha256 != format!("{:x}", Sha256::digest(bytes)) {
            return Err(Error::ArtifactHashMismatch);
        }
        let expected = ReleaseAllocation::new(releases, species, policy)?;
        let release_bytes = serde_json::to_vec(releases).map_err(Error::InputEncoding)?;
        if receipt.release_specs_sha256 != format!("{:x}", Sha256::digest(&release_bytes)) {
            return Err(Error::ReleaseSpecsMismatch);
        }
        let species_bytes = serde_json::to_vec(species).map_err(Error::InputEncoding)?;
        if receipt.species_table_sha256 != format!("{:x}", Sha256::digest(&species_bytes)) {
            return Err(Error::SpeciesTableMismatch);
        }
        let allocation: ReleaseAllocation =
            serde_json::from_slice(bytes).map_err(Error::Document)?;
        if allocation != expected {
            return Err(Error::AllocationMismatch);
        }
        Ok(Self {
            allocation,
            receipt: receipt.clone(),
        })
    }

    /// Validated allocation for the complete logical population.
    #[must_use]
    pub fn allocation(&self) -> &ReleaseAllocation {
        &self.allocation
    }

    /// Exact authoritative identities that were checked before publication.
    #[must_use]
    pub fn receipt(&self) -> &ReleaseAllocationReceipt {
        &self.receipt
    }
}

/// Initial state of one logical particle as defined by the allocation.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct LogicalParticleInit {
    /// Allocation index in `0..total_logical_particles`.
    pub logical_index: u64,
    /// Zero-based release order, equal to the existing `release_point`.
    pub release_ordinal: u32,
    /// Zero-based member index within the release.
    pub member_index: u64,
    /// Nominal instant from which the member is eligible for release.
    pub release_time: ReleaseTime,
    /// Initial mass per particle mass lane [kg]; unused lanes are zero.
    pub mass_kg: [f32; MAX_SPECIES],
}

impl ReleaseAllocation {
    /// Allocate the complete logical population of bound mass releases.
    ///
    /// The whole list is validated before any allocation is returned, so an
    /// invalid release rejects every release.
    ///
    /// # Errors
    /// Returns an error for invalid bindings, activity inventories, empty or
    /// oversized populations, invalid profiles and unrepresentable masses.
    pub fn new(
        releases: &[ReleaseSpec],
        species: &[SpeciesConfig],
        policy: AllocationPolicy,
    ) -> Result<Self, AllocationError> {
        validate_release_bindings(releases, species)?;
        let inputs = releases
            .iter()
            .map(ReleaseInput::from_spec)
            .collect::<Result<Vec<_>, _>>()?;
        build(policy, &inputs)
    }

    /// Return the allocation of one logical index, independent of any cohort.
    ///
    /// # Errors
    /// Returns [`AllocationError::LogicalIndexOutOfRange`] outside the population.
    pub fn logical_particle(
        &self,
        logical_index: u64,
    ) -> Result<LogicalParticleInit, AllocationError> {
        let ordinal = self.release_containing(logical_index)?;
        let release = &self.releases[ordinal];
        let member_index = logical_index - release.first_logical_index;
        Ok(LogicalParticleInit {
            logical_index,
            release_ordinal: release.release_ordinal,
            member_index,
            release_time: member_release_time(
                &release.release_id,
                release.profile,
                release.particle_count,
                member_index,
            )?,
            mass_kg: lane_masses(release),
        })
    }

    /// Count the members of each release in one cohort, in release order.
    ///
    /// A cohort's inventory in a lane is this count times the lane's particle
    /// mass. It is never scaled to the release inventory.
    ///
    /// # Errors
    /// Returns an error for an index outside the population.
    pub fn cohort_member_counts(&self, cohort: &[u64]) -> Result<Vec<u64>, AllocationError> {
        let mut counts = vec![0; self.releases.len()];
        for &index in cohort {
            counts[self.release_containing(index)?] += 1;
        }
        Ok(counts)
    }

    /// Check that cohorts cover every logical index exactly once.
    ///
    /// # Errors
    /// Reports the smallest index that is out of range, repeated or missing.
    pub fn verify_cohort_cover(&self, cohorts: &[Vec<u64>]) -> Result<(), AllocationError> {
        let total = self.total_logical_particles;
        let mut indices = cohorts.iter().flatten().copied().collect::<Vec<_>>();
        indices.sort_unstable();
        let mut expected = 0;
        for index in indices {
            if index >= total {
                return Err(AllocationError::LogicalIndexOutOfRange { index, total });
            }
            if index < expected {
                return Err(AllocationError::DuplicateLogicalIndex { index });
            }
            if index > expected {
                return Err(AllocationError::MissingLogicalIndex { index: expected });
            }
            expected += 1;
        }
        if expected < total {
            return Err(AllocationError::MissingLogicalIndex { index: expected });
        }
        Ok(())
    }

    fn release_containing(&self, index: u64) -> Result<usize, AllocationError> {
        let total = self.total_logical_particles;
        if index >= total {
            return Err(AllocationError::LogicalIndexOutOfRange { index, total });
        }
        Ok(self.releases.partition_point(|release| {
            release.first_logical_index + release.particle_count <= index
        }))
    }
}

struct ReleaseInput<'a> {
    id: &'a str,
    profile: ReleaseProfile,
    particle_count: u64,
    lanes: Vec<LaneInput<'a>>,
}

struct LaneInput<'a> {
    species_id: &'a str,
    mass_slot: u8,
    requested_kg: f64,
}

impl<'a> ReleaseInput<'a> {
    fn from_spec(spec: &'a ReleaseSpec) -> Result<Self, AllocationError> {
        let lanes = spec
            .inventories
            .iter()
            .map(|inventory| match inventory.quantity {
                ReleaseQuantity::Mass { kg } => Ok(LaneInput {
                    species_id: &inventory.species_id,
                    mass_slot: inventory.mass_slot,
                    requested_kg: kg,
                }),
                ReleaseQuantity::Activity { .. } => Err(AllocationError::Activity {
                    release: spec.id.clone(),
                }),
            })
            .collect::<Result<Vec<_>, _>>()?;
        Ok(Self {
            id: &spec.id,
            profile: spec.profile,
            particle_count: spec.particle_count,
            lanes,
        })
    }
}

fn build(
    policy: AllocationPolicy,
    inputs: &[ReleaseInput<'_>],
) -> Result<ReleaseAllocation, AllocationError> {
    let AllocationPolicy::ExplicitReleaseCountsEqualMassV1 = policy;
    if inputs.is_empty() {
        return Err(AllocationError::NoReleases);
    }
    if i32::try_from(inputs.len()).is_err() {
        return Err(AllocationError::ReleaseOrdinalRange {
            count: inputs.len(),
        });
    }
    check_identities(inputs)?;
    let mut releases = Vec::with_capacity(inputs.len());
    let mut next_index = 0_u64;
    for (ordinal, input) in inputs.iter().enumerate() {
        releases.push(allocate_release(ordinal, next_index, input)?);
        next_index = next_index
            .checked_add(input.particle_count)
            .filter(|total| *total <= MAX_LOGICAL_PARTICLES)
            .ok_or(AllocationError::PopulationRange)?;
    }
    let species = species_totals(&releases)?;
    let total = inventory_check(
        "release allocation total",
        releases.iter().flat_map(|release| &release.lanes),
    )?;
    Ok(ReleaseAllocation(ReleaseAllocationFields {
        policy,
        total_logical_particles: next_index,
        lane_relative_bound: lane_relative_bound(),
        releases,
        species,
        total,
    }))
}

fn check_identities(inputs: &[ReleaseInput<'_>]) -> Result<(), AllocationError> {
    let mut release_ids = BTreeSet::new();
    let mut lane_species = BTreeMap::new();
    let mut species_slots = BTreeMap::new();
    for input in inputs {
        if !is_identity(input.id) || !release_ids.insert(input.id) {
            return Err(AllocationError::Identity(format!(
                "empty or duplicate release ID `{}`",
                input.id
            )));
        }
        let mut previous_slot = None;
        for lane in &input.lanes {
            let ordered = previous_slot.is_none_or(|slot| slot < lane.mass_slot);
            let consistent = *lane_species
                .entry(lane.mass_slot)
                .or_insert(lane.species_id)
                == lane.species_id;
            let unique_slot = *species_slots
                .entry(lane.species_id.to_ascii_lowercase())
                .or_insert(lane.mass_slot)
                == lane.mass_slot;
            if !is_identity(lane.species_id)
                || usize::from(lane.mass_slot) >= MAX_SPECIES
                || !ordered
                || !consistent
                || !unique_slot
            {
                return Err(AllocationError::Identity(format!(
                    "release `{}`: species `{}` in lane {} is unordered, duplicate or inconsistent",
                    input.id, lane.species_id, lane.mass_slot
                )));
            }
            previous_slot = Some(lane.mass_slot);
        }
    }
    Ok(())
}

fn allocate_release(
    ordinal: usize,
    first_logical_index: u64,
    input: &ReleaseInput<'_>,
) -> Result<ReleaseAllocationEntry, AllocationError> {
    let release = input.id.to_owned();
    let count = input.particle_count;
    if count == 0 {
        return Err(AllocationError::ZeroParticles { release });
    }
    if count > MAX_LOGICAL_PARTICLES {
        return Err(AllocationError::PopulationRange);
    }
    if let ReleaseProfile::UniformWindow { start, end } = input.profile {
        if start >= end {
            return Err(AllocationError::InvalidProfile { release });
        }
    }
    let lanes = input
        .lanes
        .iter()
        .map(|lane| allocate_lane(input.id, count, lane))
        .collect::<Result<Vec<_>, _>>()?;
    if !lanes.iter().any(|lane| lane.requested_kg > 0.0) {
        return Err(AllocationError::NoPositiveInventory { release });
    }
    Ok(ReleaseAllocationEntry {
        release_ordinal: u32::try_from(ordinal)
            .map_err(|_| AllocationError::ReleaseOrdinalRange { count: ordinal + 1 })?,
        first_logical_index,
        particle_count: count,
        profile: input.profile,
        first_release_time: member_release_time(input.id, input.profile, count, 0)?,
        last_release_time: member_release_time(input.id, input.profile, count, count - 1)?,
        lanes,
        release_id: release,
    })
}

#[allow(clippy::cast_precision_loss)] // Counts are at most 2^53 and convert exactly.
#[allow(clippy::cast_possible_truncation)] // The binary32 rounding is the contract.
fn allocate_lane(
    release: &str,
    particle_count: u64,
    lane: &LaneInput<'_>,
) -> Result<LaneAllocation, AllocationError> {
    let requested_kg = lane.requested_kg;
    if !requested_kg.is_finite() || requested_kg.is_sign_negative() {
        return Err(AllocationError::InvalidInventory {
            release: release.to_owned(),
            species: lane.species_id.to_owned(),
        });
    }
    let count = particle_count as f64;
    let quotient_kg = requested_kg / count;
    let particle_mass_kg = quotient_kg as f32;
    if requested_kg > 0.0 && !particle_mass_kg.is_normal() {
        return Err(AllocationError::UnrepresentableParticleMass {
            release: release.to_owned(),
            species: lane.species_id.to_owned(),
            quotient_kg,
            particle_count,
        });
    }
    let represented_kg = count * f64::from(particle_mass_kg);
    let residual_kg = represented_kg - requested_kg;
    let relative_residual = relative(residual_kg, requested_kg);
    if relative_residual.is_nan() || relative_residual > lane_relative_bound() {
        return Err(AllocationError::RepresentationBound {
            scope: format!("release `{release}` species `{}`", lane.species_id),
        });
    }
    Ok(LaneAllocation {
        species_id: lane.species_id.to_owned(),
        mass_slot: lane.mass_slot,
        requested_kg,
        particle_mass_kg,
        particle_mass_bits: particle_mass_kg.to_bits(),
        represented_kg,
        residual_kg,
        relative_residual,
    })
}

fn species_totals(
    releases: &[ReleaseAllocationEntry],
) -> Result<Vec<SpeciesAllocationTotal>, AllocationError> {
    let mut totals = Vec::new();
    for slot in 0..MAX_SPECIES {
        let lanes = releases
            .iter()
            .flat_map(|release| &release.lanes)
            .filter(|lane| usize::from(lane.mass_slot) == slot)
            .collect::<Vec<_>>();
        let Some(first) = lanes.first() else {
            continue;
        };
        totals.push(SpeciesAllocationTotal {
            species_id: first.species_id.clone(),
            mass_slot: first.mass_slot,
            inventory: inventory_check(&format!("species `{}`", first.species_id), lanes)?,
        });
    }
    Ok(totals)
}

fn inventory_check<'a>(
    scope: &str,
    lanes: impl IntoIterator<Item = &'a LaneAllocation>,
) -> Result<InventoryCheck, AllocationError> {
    let (mut count, mut requested_kg, mut represented_kg) = (0, 0.0, 0.0);
    for lane in lanes {
        count += 1;
        requested_kg += lane.requested_kg;
        represented_kg += lane.represented_kg;
    }
    let residual_kg = represented_kg - requested_kg;
    let relative_residual = relative(residual_kg, requested_kg);
    let relative_bound = aggregate_relative_bound(count);
    if relative_residual.is_nan() || relative_residual > relative_bound {
        return Err(AllocationError::RepresentationBound {
            scope: scope.to_owned(),
        });
    }
    Ok(InventoryCheck {
        lanes: count,
        requested_kg,
        represented_kg,
        residual_kg,
        relative_residual,
        relative_bound,
    })
}

/// Relative residual; a zero request requires a zero residual.
fn relative(residual_kg: f64, requested_kg: f64) -> f64 {
    if requested_kg == 0.0 {
        if residual_kg == 0.0 {
            0.0
        } else {
            f64::INFINITY
        }
    } else {
        residual_kg.abs() / requested_kg
    }
}

fn lane_masses(release: &ReleaseAllocationEntry) -> [f32; MAX_SPECIES] {
    let mut masses = [0.0; MAX_SPECIES];
    for lane in &release.lanes {
        masses[usize::from(lane.mass_slot)] = lane.particle_mass_kg;
    }
    masses
}

/// Nominal eligibility instant of one member, in exact integer arithmetic.
///
/// For a uniform window of `D` seconds, `#{k : t_k <= s + e} = floor(N e / D)`
/// for every whole elapsed second `e` in `[0, D]`. This is the cumulative count
/// that the existing scheduler emits at a tick, so the rule assigns each member
/// to the first tick at or after its instant without depending on the tick grid.
fn member_release_time(
    release: &str,
    profile: ReleaseProfile,
    particle_count: u64,
    member_index: u64,
) -> Result<ReleaseTime, AllocationError> {
    let invalid = || AllocationError::InvalidProfile {
        release: release.to_owned(),
    };
    let (start, end) = match profile {
        ReleaseProfile::Instant { at } => return Ok(at),
        ReleaseProfile::UniformWindow { start, end } => (start.unix_seconds(), end.unix_seconds()),
    };
    let duration = u128::try_from(end - start).map_err(|_| invalid())?;
    if duration == 0 || member_index >= particle_count {
        return Err(invalid());
    }
    let offset = ((u128::from(member_index) + 1) * duration).div_ceil(u128::from(particle_count));
    let seconds = i64::try_from(offset)
        .ok()
        .and_then(|offset| start.checked_add(offset))
        .ok_or_else(invalid)?;
    ReleaseTime::try_from(seconds).map_err(|_| invalid())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::config::SpeciesConfig;
    use crate::coords::GridDomain;
    use crate::particles::ParticleStore;
    use crate::release::{
        ReleaseGeometry, ReleaseHeight, ReleaseHeightRef, ReleaseHorizontalRef, ReleaseInventory,
        ReleaseManager, ReleaseSource, ReleaseSpecFields,
    };

    fn species() -> Vec<SpeciesConfig> {
        let directory = tempfile::tempdir().expect("temporary species directory");
        ["A", "B"]
            .into_iter()
            .enumerate()
            .map(|(index, name)| {
                let path = directory.path().join(format!("SPECIES_00{index}"));
                std::fs::write(&path, format!("NAME={name}")).expect("species file");
                SpeciesConfig::from_file(&path).expect("species")
            })
            .collect()
    }

    fn window_release(id: &str, masses: [f64; 2], count: u64) -> ReleaseSpec {
        let time = |value| ReleaseTime::parse_utc(value).expect("UTC time");
        ReleaseSpec::new(ReleaseSpecFields {
            id: id.to_owned(),
            profile: ReleaseProfile::UniformWindow {
                start: time("20240101010000"),
                end: time("20240101020000"),
            },
            horizontal_ref: ReleaseHorizontalRef::GeographicWgs84Degrees,
            geometry: ReleaseGeometry::from_bounds(10.0, 12.0, 45.0, 46.0),
            height: ReleaseHeight::from_bounds(ReleaseHeightRef::Agl, 100.0, 200.0),
            inventories: ["A", "B"]
                .into_iter()
                .zip(masses)
                .enumerate()
                .map(|(slot, (species_id, kg))| ReleaseInventory {
                    species_id: species_id.to_owned(),
                    mass_slot: u8::try_from(slot).expect("slot"),
                    quantity: ReleaseQuantity::Mass { kg },
                    conversion: None,
                })
                .collect(),
            particle_count: count,
            sampling_seed: None,
            source: ReleaseSource::ExplicitV1 {
                source_id: "issue-169-unit".to_owned(),
            },
        })
        .expect("valid release")
    }

    #[test]
    fn test_allocation_window_rule_matches_cumulative_floor_count() {
        for count in [1, 2, 7, 3600, 3601, 10_000] {
            let release = window_release("window", [1.0, 0.0], count);
            let allocation = ReleaseAllocation::new(
                std::slice::from_ref(&release),
                &species(),
                AllocationPolicy::ExplicitReleaseCountsEqualMassV1,
            )
            .expect("allocation");
            let start = allocation.releases[0].profile.bounds().0.unix_seconds();
            let mut eligible = vec![0_u64; 3601];
            for index in 0..count {
                let time = allocation
                    .logical_particle(index)
                    .expect("member")
                    .release_time;
                let elapsed = usize::try_from(time.unix_seconds() - start).expect("offset");
                eligible[elapsed] += 1;
            }
            let mut cumulative = 0;
            for (elapsed, due) in eligible.into_iter().enumerate() {
                cumulative += due;
                let expected = u64::try_from(elapsed).expect("elapsed") * count / 3600;
                assert_eq!(cumulative, expected, "count {count}, elapsed {elapsed}");
            }
        }
    }

    /// Diagnostic only: the unchanged M1 scheduler already emits the contract's
    /// masses and release ticks. This is not #27 production adoption.
    #[test]
    fn test_allocation_existing_scheduler_conforms_without_change() {
        let species = species();
        let releases = [
            window_release("first", [1.0, 0.25], 13),
            window_release("second", [1.0e-3, 0.0], 5),
        ];
        let allocation = ReleaseAllocation::new(
            &releases,
            &species,
            AllocationPolicy::ExplicitReleaseCountsEqualMassV1,
        )
        .expect("allocation");
        let grid = GridDomain {
            xlon0: 0.0,
            ylat0: 0.0,
            dx: 1.0,
            dy: 1.0,
            nx: 40,
            ny: 80,
        };
        let mut manager = ReleaseManager::from_specs(&releases, grid).expect("scheduler");
        let mut store = ParticleStore::with_capacity(18);
        let mut emitted = vec![Vec::new(); releases.len()];
        for minute in (0..=60).step_by(10) {
            let tick = format!("202401010{}{:02}00", 1 + minute / 60, minute % 60);
            let tick_seconds = ReleaseTime::parse_utc(&tick).expect("tick").unix_seconds();
            let report = manager.inject_for_time(&tick, &mut store).expect("inject");
            for slot in report.released_slots {
                let particle = *store.get(slot).expect("slot");
                let ordinal = usize::try_from(particle.release_point).expect("ordinal");
                emitted[ordinal].push((tick_seconds, particle.mass, particle.time));
            }
        }
        for (release, members) in allocation.releases.iter().zip(emitted) {
            assert_eq!(members.len() as u64, release.particle_count);
            for (member, (tick, mass, particle_time)) in members.into_iter().enumerate() {
                let init = allocation
                    .logical_particle(release.first_logical_index + member as u64)
                    .expect("member");
                assert_eq!(mass.map(f32::to_bits), init.mass_kg.map(f32::to_bits));
                assert_eq!(i64::from(particle_time), tick);
                let nominal = init.release_time.unix_seconds();
                assert!(
                    nominal <= tick && tick - nominal < 600,
                    "first tick at or after"
                );
            }
        }
    }
}
