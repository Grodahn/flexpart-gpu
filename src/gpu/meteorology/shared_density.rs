//! Adoption of the prepared density pair of #625 as canonical fields.
//!
//! The preparation (`gpu::shared_height_density`) owns the science and #76/#171 own the sampling.
//! Density and gradient always enter together, but each is a field of its own: a consumer samples
//! both and divides at the particle, as FLEXPART 11.2 does.

use super::{
    CanonicalGpuField, FieldId, GpuContext, MeteorologyCompositionError, SourceMember,
    VerticalRuntimeView,
};
use crate::gpu::{
    shared_height::{PreparedBuffer, PreparedSharedHeightUv},
    shared_height_density::PreparedSharedHeightDensity,
};
use crate::meteorology::SnapshotSource;
use serde::{Deserialize, Serialize};
use std::sync::Arc;

/// Thermodynamic input and derivation of one adopted density member.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct SharedHeightDensityQueryIdentity {
    /// Uploaded temperature and humidity with the ground plane of 2 m values.
    pub thermodynamics_sha256: String,
    /// Uploaded hybrid coefficients of the level centres.
    pub coefficients_sha256: String,
    /// Exact #184 source and target metadata whose heights the fields use.
    pub prepared_uv_sha256: String,
    /// Derivation; the successful device status remains mandatory.
    pub algorithm: String,
}

impl SourceMember<'_> {
    pub(super) fn density_query_identity(&self) -> Option<SharedHeightDensityQueryIdentity> {
        self.prepared_density.as_ref().map(|prepared| {
            let identity = prepared.source_identity();
            SharedHeightDensityQueryIdentity {
                thermodynamics_sha256: identity.thermodynamics_sha256.clone(),
                coefficients_sha256: identity.coefficients_sha256.clone(),
                prepared_uv_sha256: identity.prepared_uv_sha256.clone(),
                algorithm: identity.algorithm.into(),
            }
        })
    }

    /// Resident buffer of an adopted density or gradient member.
    pub(super) fn density_values(&self) -> Option<&wgpu::Buffer> {
        let prepared = self.prepared_density.as_ref()?;
        let [density, gradient, _] = prepared.resident().map(PreparedBuffer::read_only);
        Some(if self.field.id == FieldId::DensityGradient {
            gradient
        } else {
            density
        })
    }
}

impl CanonicalGpuField<'_> {
    /// Adopt air density \[kg/m3\] and its vertical gradient \[kg/m4\], in this order.
    ///
    /// `uv` are the members of the wind bracket. Each density member must have been derived from
    /// exactly this owner, which fixes snapshot, geometry, time, run target and device. Nothing is
    /// copied or calculated. As with U/V, every query requires the complete device status of target
    /// and columns, so preparation and sampling may share one encoder.
    /// # Errors
    /// Rejects missing members and members of another U/V owner, and everything that the adoption
    /// of the U/V members rejects.
    pub fn from_shared_height_density<'a, 's, S: SnapshotSource<'s>>(
        ctx: &GpuContext,
        snapshots: &[S],
        runtimes: &[VerticalRuntimeView<'a>],
        uv: &[Arc<PreparedSharedHeightUv>],
        density: &[Arc<PreparedSharedHeightDensity>],
    ) -> Result<[CanonicalGpuField<'a>; 2], MeteorologyCompositionError> {
        if density.len() != uv.len() || !density.iter().zip(uv).all(|(d, uv)| d.uses(uv)) {
            return Err(MeteorologyCompositionError::Incompatible(
                "air density belongs to another prepared U/V member",
            ));
        }
        let bound = snapshots
            .iter()
            .map(SnapshotSource::bind)
            .collect::<Result<Vec<_>, _>>()?;
        // The upload has checked that all thermodynamic fields have the time and grid of U/V.
        let adopt = |index: usize| -> Result<CanonicalGpuField<'a>, MeteorologyCompositionError> {
            let mut field = Self::adopt_shared_height(ctx, FieldId::WindU, &bound, runtimes, uv)?;
            for (member, prepared) in field.members.iter_mut().zip(density) {
                let metadata = prepared.metadata();
                let descriptor = &mut member.field;
                descriptor.id = metadata.fields[index];
                descriptor.unit = metadata.units[index];
                descriptor.sign = metadata.signs[index];
                descriptor.source_quantization = None;
                // Canonical shape is [x,y,z]; the prepared fields have the common heights.
                let levels = metadata.prepared_uv.source.levels as usize;
                *descriptor
                    .shape
                    .get_mut(2)
                    .ok_or(MeteorologyCompositionError::Incompatible(
                        "air density requires a three-dimensional descriptor",
                    ))? = levels;
                field.field_id = metadata.fields[index];
                member.prepared_density = Some(Arc::clone(prepared));
            }
            Ok(field)
        };
        Ok([adopt(0)?, adopt(1)?])
    }
}
