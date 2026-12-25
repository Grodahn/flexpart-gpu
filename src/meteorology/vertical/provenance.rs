//! Canonical transform identity and serialized input lineage.

use super::super::{SnapshotRef, VerticalOrdering, VerticalReference};
use super::VerticalTransformError;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::io::BufWriter;

/// Accepted #30 pressure identities for current and previously serialized geometry.
pub(crate) const PRESSURE_ALGORITHM_IDS: [&str; 2] = [
    "ecmwf_hybrid_ab_local_ps_fulllevel_coefficient_mean_v2",
    "hybrid_interface_ab_local_ps_fulllevel_adjacent_mean_v1",
];

/// Encoded text collected before one digest update [bytes]. It has no effect on the digest.
const ENCODING_BUFFER_BYTES: usize = 64 * 1024;

/// Machine-readable identity of the canonical vertical transformation.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct VerticalTransformProvenance {
    pub source_schema_id: String,
    pub source_schema_version: u32,
    /// SHA-256 of the compact serde representation of the complete canonical
    /// Snapshot used to derive this runtime geometry.
    pub source_snapshot_sha256: String,
    pub source_vertical_ordering: VerticalOrdering,
    pub source_level_count: usize,
    pub pressure_algorithm_id: String,
    pub height_algorithm_id: String,
    pub w_height_algorithm_id: String,
    pub terrain_reference: VerticalReference,
    pub pressure_reconstruction: String,
    pub height_reconstruction: String,
    pub height_reference: String,
}

impl VerticalTransformProvenance {
    /// Bind derived geometry to its immutable Snapshot and existing algorithm identities.
    ///
    /// The caller binds the snapshot, so data that carry their identity are not hashed again.
    pub(super) fn from_snapshot(source: &SnapshotRef<'_>) -> Self {
        let snapshot = source.snapshot();
        Self {
            source_schema_id: snapshot.schema.id.clone(),
            source_schema_version: snapshot.schema.version,
            source_snapshot_sha256: source.sha256().to_string(),
            source_vertical_ordering: snapshot.vertical_coordinate.ordering,
            source_level_count: snapshot.vertical_coordinate.level_values.len(),
            pressure_algorithm_id: PRESSURE_ALGORITHM_IDS[0].to_string(),
            height_algorithm_id: "flexpart11_verttransform_ecmwf_heights_v1".to_string(),
            w_height_algorithm_id: "flexpart11_wzlev_from_uvzlev_v1".to_string(),
            terrain_reference: VerticalReference::AboveMeanSeaLevel,
            pressure_reconstruction: "p_interface=a_interface+b_interface*local_surface_pressure; p_level=mean(adjacent_a)+mean(adjacent_b)*local_surface_pressure (binary32, separate multiply and add)".to_string(),
            height_reconstruction: "FLEXPART-11.1 verttransform_ecmwf_heights hypsometric integration from surface virtual temperature (T2m/dewpoint) through model-level T/q".to_string(),
            height_reference: "agl_integrated_from_local_surface; asl=agl+orography_asl".to_string(),
        }
    }
}

/// Hash the existing compact serde encoding to retain exact input lineage.
///
/// The text goes to the digest in blocks. One analysis encodes to about 60 MB, which no
/// consumer needs as a whole (#547). An error leaves no digest of the partial text.
pub(in crate::meteorology) fn sha256_serialized<T: Serialize>(
    value: &T,
    input: &'static str,
) -> Result<String, VerticalTransformError> {
    let failed = || VerticalTransformError::ProvenanceSerialization { input };
    let mut text = BufWriter::with_capacity(ENCODING_BUFFER_BYTES, Sha256::new());
    serde_json::to_writer(&mut text, value).map_err(|_| failed())?;
    let digest = text.into_inner().map_err(|_| failed())?.finalize();
    Ok(digest.iter().map(|byte| format!("{byte:02x}")).collect())
}

#[cfg(test)]
#[path = "tests/provenance.rs"]
mod tests;
