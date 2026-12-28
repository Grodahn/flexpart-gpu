//! Canonical surface fields as the input of the PBL diagnosis (#113, package P4).
//!
//! Eight canonical fields of the two analyses of a bracket replace the host-packed cells of
//! `gpu::pbl`. `pbl_surface_input.wgsl` arranges each analysis in the input layout of
//! `pbl_diagnostics.wgsl` and owns the stress magnitude. The #89 kernel then blends the two
//! analyses for the time of the step. This is the order of the host path that it replaces: blend
//! first, then derive. FLEXPART 11.2 derives first; #113 P5 owns that change.
//!
//! Only a bracket that asks for the fields has them. Without them a run has no further upload,
//! buffer, pipeline or dispatch.

use super::{
    resident::{uniform, QueryPass},
    upload_member, CanonicalGpuField, FieldId, GpuContext, MeteorologyCompositionError,
    MeteorologyTimeSelection, Requirements, Snapshot, ValidatedTemporalSeries,
};
use crate::gpu::{
    pbl::{SurfaceFieldBuffer, SURFACE_CELL_WORDS},
    temporal::{
        create_temporal_bracket_buffers, create_temporal_output_buffer,
        create_temporal_uniform_buffer, encode_temporal_blend, TemporalBlendOutput,
        TemporalBracketBuffers, TemporalInterpolationKernel,
    },
};
use crate::meteorology::{ContractError, SnapshotRef, SnapshotSource};
use std::sync::Arc;

const SHADER: &str = include_str!("../../shaders/pbl_surface_input.wgsl");
/// Planes that one dispatch reads.
const PLANES_PER_PART: usize = 4;

/// Canonical inputs of the PBL diagnosis, in the order of the planes of `pbl_surface_input.wgsl`.
///
/// The kernel does not read the 2 m dew point, and no provider gives u\*, 1/L or a mixing height.
pub const PBL_SURFACE_FIELDS: [FieldId; 2 * PLANES_PER_PART] = [
    FieldId::SurfacePressure,
    FieldId::Temperature2m,
    FieldId::WindU10m,
    FieldId::WindV10m,
    FieldId::SurfaceStressEastward,
    FieldId::SurfaceStressNorthward,
    FieldId::SensibleHeatFlux,
    FieldId::SurfaceSolarRadiation,
];

/// Proof that the PBL diagnosis can use the surface fields of one exact pair of analyses.
///
/// It holds the validated times and no values. [`Self::new`] is the only constructor.
#[derive(Debug, Clone)]
pub(crate) struct ValidatedPblSurface {
    /// One series for each of [`PBL_SURFACE_FIELDS`].
    series: Vec<ValidatedTemporalSeries>,
}

impl ValidatedPblSurface {
    /// Check fields, times and fluxes of both analyses before any device resource exists.
    ///
    /// # Errors
    /// Rejects a missing field, a flux that is not a point value, a changing grid, a heat flux of
    /// zero in every cell (11.2 then uses the profile method, #63) and a cell without a stress
    /// magnitude (#649, Z-1).
    pub(crate) fn new(sources: &[SnapshotRef<'_>; 2]) -> Result<Self, MeteorologyCompositionError> {
        let requirements = Requirements {
            required_fields: PBL_SURFACE_FIELDS.into_iter().collect(),
        };
        for source in sources {
            source.require_valid(&requirements)?;
        }
        let snapshots = sources.each_ref().map(SnapshotRef::snapshot);
        if snapshots[0].horizontal_grid != snapshots[1].horizontal_grid {
            return Err(MeteorologyCompositionError::Incompatible(
                "surface grid of the PBL diagnosis changes",
            ));
        }
        let series = PBL_SURFACE_FIELDS
            .iter()
            .map(|id| ValidatedTemporalSeries::validate(*id, &snapshots))
            .collect::<Result<_, _>>()?;
        for snapshot in snapshots {
            require_fluxes(snapshot)?;
        }
        Ok(Self { series })
    }
}

fn surface_field(
    snapshot: &Snapshot,
    id: FieldId,
) -> Result<&crate::meteorology::Field, ContractError> {
    let found = snapshot.fields.iter().find(|field| field.id == id);
    found.ok_or(ContractError::MissingRequiredField(id))
}

/// Refuse the states in which FLEXPART 11.2 does more than read the flux of the cell.
fn require_fluxes(snapshot: &Snapshot) -> Result<(), MeteorologyCompositionError> {
    let heat = surface_field(snapshot, FieldId::SensibleHeatFlux)?;
    if heat.values.iter().all(|value| *value == 0.0) {
        return Err(MeteorologyCompositionError::Missing(
            "sensible heat flux: it is zero in every cell of an analysis",
        ));
    }
    let east = surface_field(snapshot, FieldId::SurfaceStressEastward)?;
    let north = surface_field(snapshot, FieldId::SurfaceStressNorthward)?;
    // `pbl_diagnostics.wgsl` takes a magnitude of zero for a missing stress and would use the 10 m
    // wind. A pair whose squares underflow gives the same zero, and a device may flush subnormals.
    let cells = east
        .values
        .iter()
        .zip(&north.values)
        .filter(|(east, north)| *east * *east + *north * *north < f32::MIN_POSITIVE)
        .count();
    if cells > 0 {
        return Err(MeteorologyCompositionError::ZeroSurfaceStress {
            valid_time_epoch_seconds: east.time.valid_time_epoch_seconds,
            cells,
        });
    }
    Ok(())
}

/// Pipelines of the canonical PBL input. Consecutive brackets of a run share them.
struct PblSurfaceKernels {
    cells: QueryPass,
    blend: TemporalInterpolationKernel,
}

/// Device owner of the canonical PBL input of one bracket.
pub struct CanonicalPblSurface {
    fields: Vec<CanonicalGpuField<'static>>,
    shape: (usize, usize),
    kernels: Arc<PblSurfaceKernels>,
    /// Input cells of the lower and of the upper analysis.
    analyses: TemporalBracketBuffers,
    blended: TemporalBlendOutput,
    /// The same buffer as `blended`, in the form that the PBL dispatch takes.
    input: SurfaceFieldBuffer,
}

impl CanonicalPblSurface {
    /// Upload the validated fields once for the life of the bracket.
    ///
    /// `previous` lends its pipelines if it belongs to the same device.
    ///
    /// # Errors
    /// Rejects sizes beyond the device limits and upload errors.
    pub(crate) fn upload(
        ctx: &GpuContext,
        sources: &[SnapshotRef<'_>; 2],
        validated: &ValidatedPblSurface,
        previous: Option<&Self>,
    ) -> Result<Self, MeteorologyCompositionError> {
        let fields = PBL_SURFACE_FIELDS
            .iter()
            .zip(&validated.series)
            .map(|(id, series)| upload_field(ctx, *id, sources, series))
            .collect::<Result<Vec<_>, _>>()?;
        let grid = &sources[0].snapshot().horizontal_grid;
        let words = grid.nx * grid.ny * SURFACE_CELL_WORDS;
        let limits = ctx.device.limits();
        let limit = limits
            .max_buffer_size
            .min(limits.max_storage_buffer_binding_size);
        if (words as u64).saturating_mul(super::VALUE_BYTES) > limit {
            return Err(MeteorologyCompositionError::Unsupported(
                "the PBL surface input exceeds a buffer of this device",
            ));
        }
        let kernels = match previous.filter(|previous| previous.belongs_to(ctx)) {
            Some(previous) => Arc::clone(&previous.kernels),
            None => Arc::new(PblSurfaceKernels {
                cells: QueryPass::new(
                    ctx,
                    "canonical PBL surface input",
                    SHADER,
                    &[true, true, true, true, false],
                ),
                blend: TemporalInterpolationKernel::new(ctx)?,
            }),
        };
        let times = sources
            .each_ref()
            .map(|source| surface_field(source.snapshot(), PBL_SURFACE_FIELDS[0]));
        let [lower, upper] = times;
        // Every step writes both analyses completely before it reads them.
        let unwritten = vec![0.0; words];
        let analyses = create_temporal_bracket_buffers(
            ctx,
            &unwritten,
            &unwritten,
            lower?.time.valid_time_epoch_seconds,
            upper?.time.valid_time_epoch_seconds,
        )?;
        let blended = create_temporal_output_buffer(ctx, words)?;
        let shape = (grid.nx, grid.ny);
        Ok(Self {
            fields,
            shape,
            kernels,
            analyses,
            input: SurfaceFieldBuffer::from_device_cells(blended.buffer.clone(), shape),
            blended,
        })
    }

    fn belongs_to(&self, ctx: &GpuContext) -> bool {
        self.fields.iter().all(|field| field.belongs_to(ctx))
    }

    /// The canonical owners, in the order of [`PBL_SURFACE_FIELDS`].
    #[must_use]
    pub fn fields(&self) -> &[CanonicalGpuField<'static>] {
        &self.fields
    }

    /// Record the input for one time into the encoder of the caller and lend it for the diagnosis.
    ///
    /// It never submits, waits or reads back. At the time of an analysis the input is this
    /// analysis without a blend.
    ///
    /// # Errors
    /// Rejects another device, a time outside the bracket and errors of the #89 stage.
    pub(crate) fn encode(
        &self,
        ctx: &GpuContext,
        time: MeteorologyTimeSelection,
        encoder: &mut wgpu::CommandEncoder,
    ) -> Result<&SurfaceFieldBuffer, MeteorologyCompositionError> {
        if !self.belongs_to(ctx) {
            return Err(MeteorologyCompositionError::Incompatible(
                "the PBL surface belongs to another GPU device",
            ));
        }
        let (_, bracket, _, _) = self.fields[0].select_sources(time)?;
        let mut bracket = bracket.ok_or(MeteorologyCompositionError::Unsupported(
            "the PBL diagnosis needs instantaneous surface fields",
        ))?;
        bracket.element_count = self.blended.element_count();
        let too_large =
            |_| MeteorologyCompositionError::Unsupported("the PBL surface grid exceeds u32");
        let (nx, ny) = (
            u32::try_from(self.shape.0).map_err(too_large)?,
            u32::try_from(self.shape.1).map_err(too_large)?,
        );
        let cells = u32::try_from(self.shape.0 * self.shape.1).map_err(too_large)?;
        for (part, fields) in (0..).zip(self.fields.chunks_exact(PLANES_PER_PART)) {
            let params = uniform(ctx, &[nx, ny, part, 0]);
            let targets = [&self.analyses.lower_buffer, &self.analyses.upper_buffer];
            for (analysis, target) in targets.into_iter().enumerate() {
                let mut buffers: Vec<_> = fields
                    .iter()
                    .map(|field| &field.members[analysis].planes[0].buffer)
                    .collect();
                buffers.extend([target, &params]);
                self.kernels.cells.encode(ctx, &buffers, cells, encoder);
            }
        }
        let weights = create_temporal_uniform_buffer(ctx, &bracket)?;
        encode_temporal_blend(
            ctx,
            &self.analyses,
            &self.blended,
            &weights,
            &bracket,
            &self.kernels.blend,
            encoder,
        )?;
        Ok(&self.input)
    }
}

/// Surface field of both analyses with the identities that the bracket already has.
fn upload_field(
    ctx: &GpuContext,
    field_id: FieldId,
    sources: &[SnapshotRef<'_>; 2],
    series: &ValidatedTemporalSeries,
) -> Result<CanonicalGpuField<'static>, MeteorologyCompositionError> {
    let members = sources
        .iter()
        .map(|source| {
            let snapshot = source.snapshot();
            let field = surface_field(snapshot, field_id)?;
            upload_member(ctx, snapshot, field, None, source.sha256().to_string())
        })
        .collect::<Result<_, _>>()?;
    Ok(CanonicalGpuField {
        owner_context: Arc::clone(&ctx.identity),
        field_id,
        members,
        time_series: Some(series.clone()),
        accumulation: None,
    })
}
