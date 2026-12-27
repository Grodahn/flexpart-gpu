//! Typed #184 resource adoption; all numerical sampling stays with #87/#88/#89.
//!
//! An adopted member keeps the prepared owners, the grid, the field descriptor, the times and the
//! identities of its source. It has no copy of the snapshot or of field values and no buffer of
//! its own (#541). The caller keeps the snapshots, and the checks here read them in place.

use super::{
    resident, validate_runtime_binding, vertical_geometry_identity, CanonicalGpuField, Field,
    FieldId, GpuContext, HorizontalFieldBuffers, HorizontalStaggering, MeteorologyCompositionError,
    MeteorologyHeight, PreparedMeteorologySample, Requirements, RuntimeColumns, Snapshot,
    SourceMember, TemporalKind, ValidatedTemporalSeries, VerticalGridBuffers, VerticalQueryBuffers,
    VerticalReference, VerticalRuntimeView, VerticalSampleOutput, VerticalStaggering, VALUE_BYTES,
};
use crate::gpu::shared_height::{PreparedBuffer, PreparedSharedHeightUv};
use crate::gpu::vertical::{
    create_vertical_device_shared_grid, create_vertical_output_buffer,
    create_vertical_query_buffers,
};
use crate::meteorology::{SnapshotRef, SnapshotSource};
use serde::{Deserialize, Serialize};
use std::sync::Arc;
use wgpu::util::DeviceExt;

/// Explicit proof route and authoritative target identity for accepted U/V queries.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SharedHeightQueryIdentity {
    /// Scientific preparation route, never inferred from matching height values.
    pub preparation: String,
    /// Full run target identity, including the initial source and selection rule.
    pub target_identity_sha256: String,
    /// Expected #118 AGL bytes when the initializer starts at the first cell.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub target_height_sha256: Option<String>,
    /// Per-member native upload hashes, aligned with selected source snapshots.
    pub source_input_sha256: Vec<String>,
    /// Exact corrected-interface lineage for a complete prepared vector, in source order.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub corrected_w: Vec<super::shared_w::SharedHeightWQueryIdentity>,
    /// Thermodynamic lineage of a density or gradient query, in source order (#625).
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub density: Vec<super::shared_density::SharedHeightDensityQueryIdentity>,
}

/// Everything that a query reads of a prepared field: its metadata, without the source values.
pub(super) fn descriptor(source: &Field) -> Field {
    Field {
        id: source.id,
        shape: source.shape.clone(),
        axis_order: source.axis_order.clone(),
        storage_order: source.storage_order,
        unit: source.unit,
        sign: source.sign,
        horizontal_staggering: source.horizontal_staggering,
        vertical_staggering: source.vertical_staggering,
        time: source.time.clone(),
        values: Vec::new(),
        source_quantization: source.source_quantization.clone(),
    }
}

impl CanonicalGpuField<'_> {
    /// Adopt immutable #184 U/V resources without CPU remapping or prepared-field readback.
    /// Each member must match its exact canonical Snapshot and #30 runtime. The returned
    /// owner retains every prepared member and its single run target through submission.
    /// Preparation may precede queries in the same encoder; its successful device status
    /// is mandatory at consumption, rather than requiring an intermediate host checkpoint.
    /// A snapshot that carries its proven identity is not hashed again (#473).
    /// # Errors
    /// Rejects non-U/V fields, absent resources, source/time/geometry/context mismatch,
    /// independently initialized targets and invalid canonical time sequences.
    pub fn from_shared_height<'a, 's, S: SnapshotSource<'s>>(
        ctx: &GpuContext,
        field_id: FieldId,
        snapshots: &[S],
        runtimes: &[VerticalRuntimeView<'a>],
        prepared: &[Arc<PreparedSharedHeightUv>],
    ) -> Result<CanonicalGpuField<'a>, MeteorologyCompositionError> {
        let bound = snapshots
            .iter()
            .map(SnapshotSource::bind)
            .collect::<Result<Vec<_>, _>>()?;
        Self::adopt_shared_height(ctx, field_id, &bound, runtimes, prepared)
    }

    /// Check one component of the prepared U/V members against the identified sources.
    pub(super) fn adopt_shared_height<'a>(
        ctx: &GpuContext,
        field_id: FieldId,
        bound: &[SnapshotRef<'_>],
        runtimes: &[VerticalRuntimeView<'a>],
        prepared: &[Arc<PreparedSharedHeightUv>],
    ) -> Result<CanonicalGpuField<'a>, MeteorologyCompositionError> {
        let snapshots: Vec<&Snapshot> = bound.iter().map(SnapshotRef::snapshot).collect();
        let invalid =
            || MeteorologyCompositionError::Incompatible("shared-height U/V resource identity");
        if !matches!(field_id, FieldId::WindU | FieldId::WindV)
            || prepared.is_empty()
            || prepared.len() != snapshots.len()
            || prepared.len() != runtimes.len()
        {
            return Err(invalid());
        }
        let requirements = Requirements {
            required_fields: [field_id].into_iter().collect(),
        };
        let mut members = Vec::new();
        for ((source, runtime), resource) in bound.iter().zip(runtimes).zip(prepared) {
            let snapshot = source.snapshot();
            source.require_valid(&requirements)?;
            let field = snapshot.fields.iter().find(|f| f.id == field_id).ok_or(
                MeteorologyCompositionError::Missing("shared-height U/V field"),
            )?;
            let hash = source.sha256();
            validate_runtime_binding(snapshot, field, *runtime, hash)?;
            let identity = resource.source_identity();
            if !resource.belongs_to(ctx)
                || !resource.shares_target(&prepared[0])
                || identity.snapshot_sha256 != hash
                || identity.geometry_identity != vertical_geometry_identity(*runtime)
                || serde_json::to_value(&identity.geometry_provenance)?
                    != serde_json::to_value(runtime.provenance())?
                || identity.grid != snapshot.horizontal_grid
                || identity.time != field.time
                || snapshot.vertical_coordinate != snapshots[0].vertical_coordinate
                || field.vertical_staggering != VerticalStaggering::LevelCenter
                || field.horizontal_staggering != HorizontalStaggering::CellCenter
                || field.time.kind != TemporalKind::Instantaneous
            {
                return Err(invalid());
            }
            members.push(SourceMember {
                prepared_w: None,
                prepared_uv: Some(Arc::clone(resource)),
                prepared_density: None,
                resident_values: None,
                grid: identity.grid.clone(),
                snapshot_sha256: hash.to_string(),
                field: descriptor(field),
                planes: Vec::new(),
                plane_values: Vec::new(),
                runtime: Some(RuntimeColumns {
                    resident_heights: None,
                    view: *runtime,
                    heights: Vec::new(),
                    terrain: Vec::new(),
                    identity: identity.geometry_identity.clone(),
                    provenance: identity.geometry_provenance.clone(),
                    motion: None,
                }),
                w_inputs: None,
                shared_heights: None,
            });
        }
        let time_series = Some(ValidatedTemporalSeries::validate(field_id, &snapshots)?);
        Ok(CanonicalGpuField {
            owner_context: Arc::clone(&ctx.identity),
            field_id,
            members,
            time_series,
            accumulation: None,
        })
    }

    pub(super) fn shared_height_identity(
        &self,
        indices: &[usize],
    ) -> Option<SharedHeightQueryIdentity> {
        let first = self.members[*indices.first()?].prepared_uv.as_ref()?;
        Some(SharedHeightQueryIdentity {
            preparation: if self.members[0].prepared_density.is_some() {
                "shared_height_density_625"
            } else if self.members[0].prepared_w.is_some() {
                "shared_height_uvw_190"
            } else {
                "shared_height_uv_184"
            }
            .into(),
            corrected_w: indices
                .iter()
                .filter_map(|i| {
                    self.members[*i]
                        .prepared_w
                        .as_ref()
                        .map(|w| super::shared_w::SharedHeightWQueryIdentity::from_prepared(w))
                })
                .collect(),
            density: indices
                .iter()
                .filter_map(|i| self.members[*i].density_query_identity())
                .collect(),
            target_identity_sha256: first.target().identity().identity_sha256.clone(),
            target_height_sha256: first.target().identity().height_sha256.clone(),
            source_input_sha256: indices
                .iter()
                .map(|i| {
                    self.members[*i]
                        .prepared_uv
                        .as_ref()
                        .expect("all members have one validated representation")
                        .source_identity()
                        .input_sha256
                        .clone()
                })
                .collect(),
        })
    }
}

impl SourceMember<'_> {
    pub(super) fn prepared_values(&self) -> Option<&wgpu::Buffer> {
        if let Some(values) = self.density_values() {
            return Some(values);
        }
        if self.field.id == FieldId::VerticalVelocity {
            return self
                .prepared_w
                .as_ref()
                .map(|p| p.resident()[0].read_only());
        }
        self.prepared_uv.as_ref().map(|p| {
            let [u, v, _] = p.resident();
            if self.field.id == FieldId::WindU {
                u
            } else {
                v
            }
            .read_only()
        })
    }

    /// Planes that a scalar query plan of prepared winds fills by device copies, one per level.
    ///
    /// The plan owns them, because only its horizontal stage reads them. The transport sampler
    /// binds the prepared buffers directly. Empty for uploaded fields, which own their planes.
    pub(super) fn create_prepared_planes(
        &self,
        ctx: &GpuContext,
    ) -> Result<Vec<HorizontalFieldBuffers>, MeteorologyCompositionError> {
        let Some(prepared) = &self.prepared_uv else {
            return Ok(Vec::new());
        };
        let zeros = vec![0.0; self.grid.nx * self.grid.ny];
        (0..prepared.source_identity().levels)
            .map(|_| {
                Ok(HorizontalFieldBuffers::from_grid_and_values(
                    ctx,
                    &self.grid,
                    &zeros,
                    self.field.horizontal_staggering,
                )?)
            })
            .collect()
    }

    /// Planes that the horizontal stage samples, given those that the plan owns.
    pub(super) fn sampled_planes<'a>(
        &'a self,
        prepared_planes: &'a [HorizontalFieldBuffers],
    ) -> &'a [HorizontalFieldBuffers] {
        if self.prepared_uv.is_some() {
            prepared_planes
        } else {
            &self.planes
        }
    }

    pub(super) fn encode_prepared_planes(
        &self,
        planes: &[HorizontalFieldBuffers],
        encoder: &mut wgpu::CommandEncoder,
    ) -> usize {
        if let Some(values) = self.prepared_values() {
            let bytes = (self.grid.nx * self.grid.ny) as u64 * VALUE_BYTES;
            for (level, plane) in planes.iter().enumerate() {
                encoder.copy_buffer_to_buffer(
                    values,
                    level as u64 * bytes,
                    &plane.buffer,
                    0,
                    bytes,
                );
            }
            return planes.len();
        }
        0
    }
}

pub(super) struct PreparationStatusKernel(resident::QueryPass);

/// Prepare the existing #88 grid/query resources without sampling or deriving geometry.
pub(super) fn prepare_vertical(
    ctx: &GpuContext,
    prepared: &PreparedSharedHeightUv,
    height: Option<MeteorologyHeight>,
) -> Result<
    (
        VerticalGridBuffers,
        VerticalQueryBuffers,
        VerticalSampleOutput,
        f32,
    ),
    MeteorologyCompositionError,
> {
    let height = height.ok_or(MeteorologyCompositionError::Missing(
        "shared-height AGL query",
    ))?;
    if height.reference != VerticalReference::AboveGroundLevel || !height.meters.is_finite() {
        return Err(MeteorologyCompositionError::Unsupported(
            "prepared U/V requires finite AGL height",
        ));
    }
    Ok((
        create_vertical_device_shared_grid(ctx, prepared.source_identity().levels as usize)?,
        create_vertical_query_buffers(ctx, &[height.meters])?,
        create_vertical_output_buffer(ctx, 1)?,
        height.meters,
    ))
}

impl PreparedMeteorologySample<'_, '_> {
    /// Attach the existing #171 finite-result check to prepared host-query status.
    pub(super) fn encode_result_status(
        &self,
        ctx: &GpuContext,
        kernels: &super::MeteorologyCompositionKernels<'_>,
        values: &wgpu::Buffer,
        encoder: &mut wgpu::CommandEncoder,
    ) {
        if let Some(status) = &self.status {
            kernels.result_status.encode(
                ctx,
                &[values, status, &resident::uniform(ctx, &[1, 1, 0, 0])],
                1,
                encoder,
            );
        }
    }

    /// Recheck immutable preparation after each query-local reset, preserving source failures.
    pub(super) fn encode_preparation_status(
        &mut self,
        ctx: &GpuContext,
        kernels: &super::MeteorologyCompositionKernels<'_>,
        encoder: &mut wgpu::CommandEncoder,
    ) {
        if let Some(status) = &self.status {
            // Encoder-local reset is ordered after earlier consumers, even on plan reuse.
            let initial = ctx
                .device
                .create_buffer_init(&wgpu::util::BufferInitDescriptor {
                    label: Some("shared U/V query status reset"),
                    contents: bytemuck::cast_slice(&[0_u32, 2]),
                    usage: wgpu::BufferUsages::COPY_SRC,
                });
            encoder.copy_buffer_to_buffer(&initial, 0, status, 0, 8);
            self.device_copies += 1;
            for index in &self.indices {
                kernels.preparation_status.encode(
                    ctx,
                    &self.source.members[*index],
                    status,
                    encoder,
                );
            }
        }
    }
}

impl PreparationStatusKernel {
    pub(super) fn new(ctx: &GpuContext) -> Result<Self, MeteorologyCompositionError> {
        let scope = ctx.device.push_error_scope(wgpu::ErrorFilter::Validation);
        let kernel = Self(resident::QueryPass::new(
            ctx,
            "shared-height query preparation status",
            include_str!("../../shaders/shared_height_query_status.wgsl"),
            &[true, true, false, true],
        ));
        if let Some(error) = pollster::block_on(scope.pop()) {
            return Err(MeteorologyCompositionError::ResidentDevice(
                error.to_string(),
            ));
        }
        Ok(kernel)
    }

    pub(super) fn encode(
        &self,
        ctx: &GpuContext,
        member: &SourceMember<'_>,
        status: &wgpu::Buffer,
        encoder: &mut wgpu::CommandEncoder,
    ) {
        if let Some(prepared) = &member.prepared_uv {
            // Check every source column in a separate pass before any scientific consumer.
            // This also catches a failed column outside the particle's current stencil.
            let columns = u32::try_from(
                prepared.source_identity().grid.nx * prepared.source_identity().grid.ny,
            )
            .expect("#184 validated column count fits u32");
            let [u, v, uv_status] = prepared.resident().map(PreparedBuffer::read_only);
            let [_, target_status] = prepared.target().resident().map(PreparedBuffer::read_only);
            let dependencies = if let Some(density) = &member.prepared_density {
                let [density, gradient, status] = density.resident().map(PreparedBuffer::read_only);
                vec![(density, status), (gradient, status)]
            } else if let Some(w) = &member.prepared_w {
                let [w, w_status] = w.resident().map(PreparedBuffer::read_only);
                vec![(u, uv_status), (v, uv_status), (w, w_status)]
            } else {
                vec![(
                    member
                        .prepared_values()
                        .expect("validated prepared U/V member"),
                    uv_status,
                )]
            };
            // Every component of a complete vector requires all three dependencies, and either
            // field of the density pair requires both.
            for (values, preparation) in dependencies {
                self.0.encode(
                    ctx,
                    &[
                        target_status,
                        preparation,
                        status,
                        values,
                        &resident::uniform(ctx, &[0; 4]),
                    ],
                    columns,
                    encoder,
                );
            }
        }
    }
}
