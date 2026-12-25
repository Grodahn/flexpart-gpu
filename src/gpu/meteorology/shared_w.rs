//! #190 adopts #188 corrected W; preparation and #87/#88/#89 retain all science.

use super::{
    CanonicalGpuField, FieldId, GpuContext, MeteorologyCompositionError, VerticalRuntimeView,
};
use crate::gpu::{shared_height::PreparedSharedHeightUv, shared_height_w::PreparedSharedHeightW};
use crate::meteorology::{vertical::NormalizedVerticalMotionProvenance, SnapshotSource};
use serde::{Deserialize, Serialize};
use std::sync::Arc;

/// Source-interface, normalization and correction identity of one accepted vector member.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SharedHeightWQueryIdentity {
    /// Exact #30 normalized interface motion lineage.
    pub normalization: NormalizedVerticalMotionProvenance,
    /// Physical bottom-to-top interface heights and normalized velocities.
    pub interface_input_sha256: String,
    /// Canonical regional horizontal geometry, including spacing and latitude.
    pub horizontal_sha256: String,
    /// Exact #184 source and target metadata consumed by W preparation.
    pub prepared_uv_sha256: String,
    /// Full physical correction; successful device status remains mandatory.
    pub correction_algorithm: String,
}

impl SharedHeightWQueryIdentity {
    pub(super) fn from_prepared(w: &PreparedSharedHeightW) -> Self {
        let identity = w.source().identity();
        Self {
            normalization: identity.normalization.clone(),
            interface_input_sha256: identity.interface_input_sha256.clone(),
            horizontal_sha256: identity.horizontal_sha256.clone(),
            prepared_uv_sha256: identity.prepared_uv_sha256.clone(),
            correction_algorithm: identity.correction_algorithm.into(),
        }
    }
}

fn prepared_w_descriptor(
    source: &crate::meteorology::Field,
    target_levels: usize,
) -> Result<crate::meteorology::Field, MeteorologyCompositionError> {
    let mut field = super::shared_uv::descriptor(source);
    field.id = FieldId::VerticalVelocity;
    field.sign = crate::meteorology::SignConvention::PositiveUpward;
    // Canonical shape is [x,y,z], independently of x-fastest buffer indexing.
    *field
        .shape
        .get_mut(2)
        .ok_or(MeteorologyCompositionError::Incompatible(
            "shared-height W requires a three-dimensional descriptor",
        ))? = target_levels;
    Ok(field)
}

impl CanonicalGpuField<'_> {
    /// Adopt one complete same-source U/V/W vector, in that order, on #184's AGL target.
    /// This validates immutable identities without reading device status. Each query
    /// requires completed target/U/V/W status on-device, allowing preparation and
    /// sampling to share the caller's encoder. Every component retains all W owners
    /// and their U/V, interface, target and context dependencies through consumption.
    /// A missing canonical W field is allowed: #30 normalized motion is authoritative.
    /// If present, canonical W must equal that exact normalized interface motion.
    /// Each snapshot has one identity for all three components. It is computed here at most
    /// once, and not at all for a snapshot that carries its proven identity (#473).
    /// # Errors
    /// Reject incomplete, foreign, mixed-source/target/time/geometry/motion vectors.
    pub fn from_shared_height_vector<'a, 's, S: SnapshotSource<'s>>(
        ctx: &GpuContext,
        snapshots: &[S],
        runtimes: &[VerticalRuntimeView<'a>],
        uv: &[Arc<PreparedSharedHeightUv>],
        w: &[Arc<PreparedSharedHeightW>],
    ) -> Result<[CanonicalGpuField<'a>; 3], MeteorologyCompositionError> {
        let invalid = || MeteorologyCompositionError::Incompatible("shared-height U/V/W identity");
        if w.is_empty()
            || w.len() != uv.len()
            || w.len() != snapshots.len()
            || w.len() != runtimes.len()
        {
            return Err(invalid());
        }
        let bound = snapshots
            .iter()
            .map(SnapshotSource::bind)
            .collect::<Result<Vec<_>, _>>()?;
        for (((source, runtime), uv), w) in bound.iter().zip(runtimes).zip(uv).zip(w) {
            w.require_reuse(ctx, w.source())?;
            let motion = runtime.vertical_velocity().ok_or_else(invalid)?;
            if !std::ptr::eq(uv.as_ref(), w.source().uv())
                || motion.provenance() != &w.source().identity().normalization
            {
                return Err(invalid());
            }
            if let Some(field) = source
                .snapshot()
                .fields
                .iter()
                .find(|f| f.id == FieldId::VerticalVelocity)
            {
                super::validate_runtime_binding(
                    source.snapshot(),
                    field,
                    *runtime,
                    source.sha256(),
                )?;
            }
        }
        let mut fields = [
            Self::adopt_shared_height(ctx, FieldId::WindU, &bound, runtimes, uv)?,
            Self::adopt_shared_height(ctx, FieldId::WindV, &bound, runtimes, uv)?,
            Self::adopt_shared_height(ctx, FieldId::WindU, &bound, runtimes, uv)?,
        ];
        for field in &mut fields {
            for (member, w) in field.members.iter_mut().zip(w) {
                member.prepared_w = Some(Arc::clone(w));
            }
        }
        let vertical = &mut fields[2];
        vertical.field_id = FieldId::VerticalVelocity;
        for member in &mut vertical.members {
            // The descriptor represents the prepared metric grid. Native interface
            // staggering and normalization remain explicit in corrected_w metadata.
            let uv = member.prepared_uv.as_ref().ok_or_else(invalid)?;
            let target_levels = uv.source_identity().levels as usize;
            member.field = prepared_w_descriptor(&member.field, target_levels)?;
            member.runtime.as_mut().ok_or_else(invalid)?.motion = member
                .prepared_w
                .as_ref()
                .map(|w| w.source().identity().normalization.clone());
        }
        Ok(fields)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::meteorology::Snapshot;

    #[test]
    fn test_prepared_w_descriptor_preserves_horizontal_shape_and_replaces_z() {
        let snapshot: Snapshot = serde_json::from_str(include_str!(
            "../../../fixtures/vertical/synthetic-column-v1.json"
        ))
        .expect("canonical fixture");
        let mut source = snapshot
            .fields
            .iter()
            .find(|field| field.id == FieldId::Temperature)
            .expect("fixture model-level shape")
            .clone();
        source.id = FieldId::WindU;
        source.unit = crate::meteorology::Unit::MeterPerSecond;
        source.sign = crate::meteorology::SignConvention::PositiveEastward;
        let original = source.clone();
        let target_levels = source.shape[2] + 1;
        let descriptor = prepared_w_descriptor(&source, target_levels).expect("3-D source");
        assert_eq!(
            descriptor.shape,
            [source.shape[0], source.shape[1], target_levels]
        );
        assert_eq!(descriptor.id, FieldId::VerticalVelocity);
        assert_eq!(
            descriptor.sign,
            crate::meteorology::SignConvention::PositiveUpward
        );
        assert!(descriptor.values.is_empty());
        assert_eq!(source, original);
    }
}
