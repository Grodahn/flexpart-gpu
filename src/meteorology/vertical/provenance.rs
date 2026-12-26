//! Canonical transform identity and serialized input lineage.

use super::super::{ContentIdentityScheme, SnapshotRef, VerticalOrdering, VerticalReference};
use serde::{Deserialize, Serialize};

/// Accepted #30 pressure identities for current and previously serialized geometry.
pub(crate) const PRESSURE_ALGORITHM_IDS: [&str; 2] = [
    "ecmwf_hybrid_ab_local_ps_fulllevel_coefficient_mean_v2",
    "hybrid_interface_ab_local_ps_fulllevel_adjacent_mean_v1",
];

/// Machine-readable identity of the canonical vertical transformation.
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct VerticalTransformProvenance {
    pub source_schema_id: String,
    pub source_schema_version: u32,
    /// Scheme of `source_snapshot_sha256`. Records from before #553 have no such field.
    pub source_identity_scheme: ContentIdentityScheme,
    /// Content identity of the complete canonical Snapshot used to derive this runtime geometry.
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
            source_identity_scheme: ContentIdentityScheme::CURRENT,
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

    /// Identify geometry that comes from provider half-level heights (#243).
    ///
    /// Its own algorithm identities keep it apart from the hybrid reconstruction, so consumers
    /// that accept only the hybrid identities reject it. `source_vertical_ordering` is the order
    /// of heights here.
    pub(super) fn from_terrain_following(source: &SnapshotRef<'_>, level_count: usize) -> Self {
        Self {
            source_level_count: level_count,
            pressure_algorithm_id: "provider_full_level_pressure_surface_interface_only_v1"
                .to_string(),
            height_algorithm_id: "provider_half_level_height_adjacent_mean_v1".to_string(),
            w_height_algorithm_id: "provider_half_level_height_identity_v1".to_string(),
            pressure_reconstruction: "p_level=provider full-level pressure; p_interface(surface)=surface_pressure; interior and top interface pressure unsupported".to_string(),
            height_reconstruction: "z_interface=provider half-level height; z_level=0.5*(z_half(k)+z_half(k+1)) (binary64, one rounding to binary32)".to_string(),
            height_reference: "asl_from_provider; agl=asl-orography_asl".to_string(),
            ..Self::from_snapshot(source)
        }
    }

    /// Whether this geometry was derived from the snapshot with this current identity.
    ///
    /// A digest of another scheme never matches, even if its text is equal.
    pub(crate) fn is_derived_from(&self, snapshot_sha256: &str) -> bool {
        self.source_identity_scheme == ContentIdentityScheme::CURRENT
            && self.source_snapshot_sha256 == snapshot_sha256
    }
}

#[cfg(test)]
#[path = "tests/provenance.rs"]
mod tests;
