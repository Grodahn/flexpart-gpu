//! Source-integrity admission for the canonical forward release path.

use crate::config::SpeciesConfig;
use crate::particles::{Particle, MAX_SPECIES};
use crate::physics::{PhiloxCounter, PhiloxKey, LOGICAL_PHILOX_ADDRESSING_V1};
use sha2::{Digest, Sha256};
use std::collections::BTreeSet;

const DEVICE_INVENTORY_RELATIVE_TOLERANCE: f64 = 1e-5;

use super::{
    AllocationPolicy, ReleaseAllocation, ReleaseAllocationReceipt,
    ReleaseInjectionError as ReleaseError, ReleaseSpec, VerifiedReleaseAllocation,
};

/// Select fresh allocation or externally verified persisted evidence for one run.
///
/// The persisted receipt and producer execution ID must come from the successful
/// #108 bridge for the independently selected #53 producer execution. The caller
/// must not construct these identities from the document being admitted.
#[derive(Debug, Clone, Copy)]
pub enum ReleaseAllocationInput<'a> {
    /// Construct the complete #169 allocation directly from authoritative inputs.
    Fresh,
    /// Verify the original persisted bytes against the trusted producer receipt.
    Persisted {
        /// Exact allocation artifact bytes from the selected producer.
        bytes: &'a [u8],
        /// Independently selected #53 producer run identity.
        expected_run_id: &'a str,
        /// Independently selected normalized allocation output key.
        expected_artifact_key: &'a str,
        /// Producer execution identity checked by the #108 bridge.
        producer_execution_id: &'a str,
        /// Receipt from the successful #108 bridge; missing receipt fails closed.
        receipt: Option<&'a ReleaseAllocationReceipt>,
    },
}

/// Immutable admitted allocation and the exact source artifacts for provenance publication.
///
/// This is the host-side boundary before particle store or GPU resource creation.
/// The allocation is independent of resident capacity and later execution order.
#[derive(Debug, Clone)]
pub struct AdmittedReleaseAllocation {
    allocation: ReleaseAllocation,
    release_specs_bytes: Vec<u8>,
    species_table_bytes: Vec<u8>,
    allocation_bytes: Vec<u8>,
    receipt: Option<ReleaseAllocationReceipt>,
    producer_execution_id: Option<String>,
}

impl AdmittedReleaseAllocation {
    pub(crate) fn new(
        releases: &[ReleaseSpec],
        species: &[SpeciesConfig],
        input: ReleaseAllocationInput<'_>,
    ) -> Result<Self, ReleaseError> {
        let policy = AllocationPolicy::ExplicitReleaseCountsEqualMassV1;
        let (allocation, allocation_bytes, receipt, producer_execution_id) = match input {
            ReleaseAllocationInput::Fresh => {
                let allocation = ReleaseAllocation::new(releases, species, policy)?;
                let bytes = serde_json::to_vec(&allocation)?;
                (allocation, bytes, None, None)
            }
            ReleaseAllocationInput::Persisted {
                bytes,
                expected_run_id,
                expected_artifact_key,
                producer_execution_id,
                receipt,
            } => {
                let receipt = receipt.ok_or(ReleaseError::MissingAllocationReceipt)?;
                if producer_execution_id.len() != 64
                    || !producer_execution_id
                        .bytes()
                        .all(|byte| byte.is_ascii_digit() || (b'a'..=b'f').contains(&byte))
                {
                    return Err(ReleaseError::InvalidAllocationProducer);
                }
                let verified = VerifiedReleaseAllocation::verify(
                    bytes,
                    releases,
                    species,
                    policy,
                    expected_run_id,
                    expected_artifact_key,
                    receipt,
                )?;
                (
                    verified.allocation().clone(),
                    bytes.to_vec(),
                    Some(verified.receipt().clone()),
                    Some(producer_execution_id.to_owned()),
                )
            }
        };
        Ok(Self {
            allocation,
            release_specs_bytes: serde_json::to_vec(releases)?,
            species_table_bytes: serde_json::to_vec(species)?,
            allocation_bytes,
            receipt,
            producer_execution_id,
        })
    }

    /// The complete cohort-independent #169 allocation admitted for this run.
    #[must_use]
    pub fn allocation(&self) -> &ReleaseAllocation {
        &self.allocation
    }

    /// Exact ordered ReleaseSpec input artifact bytes for the #53 input map.
    #[must_use]
    pub fn release_specs_bytes(&self) -> &[u8] {
        &self.release_specs_bytes
    }

    /// Exact complete slot-ordered SpeciesConfig input artifact bytes.
    #[must_use]
    pub fn species_table_bytes(&self) -> &[u8] {
        &self.species_table_bytes
    }

    /// Generated or original allocation document bytes, without re-encoding persisted evidence.
    #[must_use]
    pub fn allocation_bytes(&self) -> &[u8] {
        &self.allocation_bytes
    }

    /// Checked prior producer receipt, present for persisted evidence consumption.
    #[must_use]
    pub fn receipt(&self) -> Option<&ReleaseAllocationReceipt> {
        self.receipt.as_ref()
    }

    /// Build a complete injection summary from actual pre-transport device observations.
    /// The caller accumulates `ForwardTimeLoopDriver::download_last_release` on every step.
    ///
    /// # Errors
    /// Rejects incomplete, repeated or altered logical members and mass bits.
    pub fn injection_summary(
        &self,
        observed: &[Particle],
        key: PhiloxKey,
        counter: PhiloxCounter,
        adapter: &wgpu::AdapterInfo,
    ) -> Result<serde_json::Value, ReleaseError> {
        let sources: Vec<ReleaseSpec> = serde_json::from_slice(&self.release_specs_bytes)?;
        let mut seen = BTreeSet::new();
        let mut counts = vec![0_u64; self.allocation.releases.len()];
        let mut totals = vec![[0.0_f64; MAX_SPECIES]; self.allocation.releases.len()];
        let mut members = Vec::with_capacity(observed.len());
        for particle in observed {
            let identity = particle
                .logical_identity()
                .ok_or(ReleaseError::InjectionEvidence("missing logical identity"))?;
            if !particle.is_active() || !seen.insert(identity) {
                return Err(ReleaseError::InjectionEvidence(
                    "inactive or repeated logical member",
                ));
            }
            let expected = self
                .allocation
                .logical_particle(u64::from(identity.index()))?;
            let ordinal =
                usize::try_from(expected.release_ordinal).expect("release ordinal fits usize");
            if particle.release_point
                != i32::try_from(expected.release_ordinal)
                    .expect("admitted release ordinal fits i32")
                || particle.mass.map(f32::to_bits) != expected.mass_kg.map(f32::to_bits)
                || i64::from(particle.time_mem) < expected.release_time.unix_seconds()
            {
                return Err(ReleaseError::InjectionEvidence(
                    "device member identity, mass or release time differs from allocation",
                ));
            }
            counts[ordinal] += 1;
            for (total, mass) in totals[ordinal].iter_mut().zip(particle.mass) {
                *total += f64::from(mass);
            }
            members.push(serde_json::json!({
                "logical_index": expected.logical_index,
                "release_ordinal": ordinal,
                "member_index": expected.member_index,
                "nominal_time": expected.release_time,
                "injected_time_seconds": particle.time_mem,
                "mass_bits": particle.mass.map(f32::to_bits),
            }));
        }
        let mut releases = Vec::new();
        let mut requested_all = 0.0;
        let mut actual_all = 0.0;
        for (ordinal, allocation) in self.allocation.releases.iter().enumerate() {
            if counts[ordinal] != allocation.particle_count {
                return Err(ReleaseError::InjectionEvidence(
                    "incomplete logical release population",
                ));
            }
            let mut lanes = Vec::new();
            for lane in &allocation.lanes {
                let actual = totals[ordinal][usize::from(lane.mass_slot)];
                let requested = lane.requested_kg;
                if (requested == 0.0 && actual != 0.0)
                    || (requested > 0.0
                        && (actual - requested).abs() / requested
                            > DEVICE_INVENTORY_RELATIVE_TOLERANCE)
                {
                    return Err(ReleaseError::InjectionEvidence(
                        "device inventory exceeds relative acceptance bound",
                    ));
                }
                requested_all += requested;
                actual_all += actual;
                lanes.push(serde_json::json!({
                    "species_id": lane.species_id,
                    "mass_slot": lane.mass_slot,
                    "requested_kg": requested,
                    "injected_kg": actual,
                    "particle_mass_bits": lane.particle_mass_bits,
                }));
            }
            releases.push(serde_json::json!({
                "release_id": allocation.release_id,
                "release_ordinal": ordinal,
                "requested_count": allocation.particle_count,
                "injected_count": counts[ordinal],
                "sampling_seed": sources[ordinal].sampling_seed,
                "lanes": lanes,
            }));
        }
        if requested_all > 0.0
            && (actual_all - requested_all).abs() / requested_all
                > DEVICE_INVENTORY_RELATIVE_TOLERANCE
        {
            return Err(ReleaseError::InjectionEvidence(
                "coupled device inventory exceeds relative acceptance bound",
            ));
        }
        Ok(serde_json::json!({
            "schema": "flexpart-gpu.release-injection-summary",
            "schema_version": 1,
            "requested_count": self.allocation.total_logical_particles,
            "injected_count": observed.len(),
            "requested_kg": requested_all,
            "injected_kg": actual_all,
            "philox_key": key,
            "philox_counter": counter,
            "addressing": LOGICAL_PHILOX_ADDRESSING_V1,
            "adapter": adapter.name,
            "backend": format!("{:?}", adapter.backend),
            "adapter_device_type": format!("{:?}", adapter.device_type),
            "release_shader_sha256": format!("{:x}", Sha256::digest(include_bytes!("../shaders/release_init.wgsl"))),
            "inventory_relative_tolerance": DEVICE_INVENTORY_RELATIVE_TOLERANCE,
            "receipt": self.receipt,
            "producer_execution_id": self.producer_execution_id,
            "releases": releases,
            "members": members,
        }))
    }

    /// Prior #53 execution identity supplied by the verified receipt bridge.
    #[must_use]
    pub fn producer_execution_id(&self) -> Option<&str> {
        self.producer_execution_id.as_deref()
    }
}
