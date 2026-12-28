//! PBL diagnosis from the canonical surface fields of a bracket (#113, packages P4 and P5).
//!
//! Eight canonical fields of the two analyses of a bracket replace the host-packed cells of
//! `gpu::pbl`. Order, as in FLEXPART 11.2: `getfields_mod.f90:188-282` calls `calcpar` once for each
//! analysis, and `interpol_mod.f90:719-750, 1124-1163` interpolates its results for the time step.
//!
//! 1. `pbl_surface_input.wgsl` forms the input cells of one analysis and owns the stress magnitude.
//! 2. `pbl_diagnostics.wgsl`, unchanged, derives the PBL grids of this analysis.
//! 3. The #89 kernel interpolates u\*, w\*, 1/L, both fluxes and the stress magnitude to the time of
//!    the step. `pbl_mixing_height_bracket.wgsl` owns the rule of the mixing height.
//!
//! The derivation is recorded in every step, although its result is constant for a bracket. So no
//! step depends on the submission of an earlier one. All stages are in the encoder of the step:
//! `wgpu` refuses it as a whole, and no pass is optional. There is no failure status on the device.
//!
//! Only a bracket that asks for the fields has them. Without them a run has no further upload,
//! buffer, pipeline or dispatch.

use super::{
    resident::{uniform, QueryPass},
    upload_member, CanonicalGpuField, FieldId, GpuContext, MeteorologyCompositionError,
    MeteorologyTimeSelection, Requirements, Snapshot, ValidatedTemporalSeries,
};
use crate::gpu::{
    encode_pbl_diagnostics_gpu_with_kernel,
    pbl::{PblDiagnosis, SurfaceFieldBuffer, SURFACE_CELL_WORDS},
    temporal::{
        create_temporal_output_buffer, create_temporal_uniform_buffer, encode_temporal_blend,
        TemporalBlendOutput, TemporalBracketBuffers, TemporalInterpolationKernel,
    },
    PblBuffers,
};
use crate::meteorology::{ContractError, SnapshotRef, SnapshotSource};
use crate::pbl::PblState;
use std::sync::Arc;

const CELLS_SHADER: &str = include_str!("../../shaders/pbl_surface_input.wgsl");
const HEIGHT_SHADER: &str = include_str!("../../shaders/pbl_mixing_height_bracket.wgsl");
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

/// Grids with a linear interpolation in time. The mixing height has its own rule.
fn linear_grids(pbl: &PblBuffers) -> [&wgpu::Buffer; 6] {
    [
        &pbl.ustar,
        &pbl.wstar,
        &pbl.oli,
        &pbl.sshf,
        &pbl.ssr,
        &pbl.surfstr,
    ]
}

/// Pipelines of the canonical PBL input. Consecutive brackets of a run share them.
struct PblSurfaceKernels {
    cells: QueryPass,
    blend: TemporalInterpolationKernel,
    mixing_height: QueryPass,
}

impl PblSurfaceKernels {
    fn new(ctx: &GpuContext) -> Result<Self, MeteorologyCompositionError> {
        Ok(Self {
            cells: QueryPass::new(
                ctx,
                "canonical PBL surface input",
                CELLS_SHADER,
                &[true, true, true, true, false],
            ),
            blend: TemporalInterpolationKernel::new(ctx)?,
            mixing_height: QueryPass::new(
                ctx,
                "PBL mixing height of a bracket",
                HEIGHT_SHADER,
                &[true, true, false],
            ),
        })
    }
}

/// Device owner of the canonical PBL input and of the diagnosis at both analyses of one bracket.
pub struct CanonicalPblSurface {
    fields: Vec<CanonicalGpuField<'static>>,
    shape: (usize, usize),
    kernels: Arc<PblSurfaceKernels>,
    /// Input cells of one analysis. Both analyses use them, one after the other.
    cells: SurfaceFieldBuffer,
    /// PBL grids at the time of the lower and of the upper analysis.
    derived: [PblBuffers; 2],
    /// The same buffers as `derived`, one pair for each of [`linear_grids`].
    brackets: Vec<TemporalBracketBuffers>,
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
        let shape = (grid.nx, grid.ny);
        let cell_count = grid.nx * grid.ny;
        let words = cell_count * SURFACE_CELL_WORDS;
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
            None => Arc::new(PblSurfaceKernels::new(ctx)?),
        };
        let time = |analysis: usize| {
            let field = surface_field(sources[analysis].snapshot(), PBL_SURFACE_FIELDS[0])?;
            Ok::<_, ContractError>(field.time.valid_time_epoch_seconds)
        };
        let times = [time(0)?, time(1)?];
        // Every step writes the cells and the grids of both analyses completely before it reads them.
        let cells = create_temporal_output_buffer(ctx, words)?.buffer;
        let unwritten = PblState::new(shape.0, shape.1);
        let derived = [
            PblBuffers::from_state(ctx, &unwritten)?,
            PblBuffers::from_state(ctx, &unwritten)?,
        ];
        let [lower, upper] = derived.each_ref().map(linear_grids);
        let brackets = lower
            .into_iter()
            .zip(upper)
            .map(|(lower, upper)| {
                let pair = [lower.clone(), upper.clone()];
                TemporalBracketBuffers::from_device_buffers(pair, cell_count, times)
            })
            .collect::<Result<_, _>>()?;
        Ok(Self {
            fields,
            shape,
            kernels,
            cells: SurfaceFieldBuffer::from_device_cells(cells, shape),
            derived,
            brackets,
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

    /// PBL grids at the times of the two analyses. A submitted step has written them.
    #[must_use]
    pub fn derived(&self) -> &[PblBuffers; 2] {
        &self.derived
    }

    /// Record the diagnosis at both analyses and its interpolation to one time.
    ///
    /// It uses the encoder of the caller and never submits, waits or reads back.
    ///
    /// # Errors
    /// Rejects another device, another grid, a time outside the bracket and errors of the stages.
    pub(crate) fn encode(
        &self,
        ctx: &GpuContext,
        time: MeteorologyTimeSelection,
        diagnosis: PblDiagnosis<'_>,
        encoder: &mut wgpu::CommandEncoder,
    ) -> Result<(), MeteorologyCompositionError> {
        if !self.belongs_to(ctx) {
            return Err(MeteorologyCompositionError::Incompatible(
                "the PBL surface belongs to another GPU device",
            ));
        }
        for (analysis, derived) in self.derived.iter().enumerate() {
            self.encode_cells(ctx, analysis, encoder)?;
            encode_pbl_diagnostics_gpu_with_kernel(
                ctx,
                &self.cells,
                derived,
                diagnosis.options,
                diagnosis.kernel,
                encoder,
            )?;
        }
        self.encode_interpolation(ctx, time, diagnosis.output, encoder)
    }

    /// Arrange the canonical fields of one analysis as the input cells of the diagnosis.
    fn encode_cells(
        &self,
        ctx: &GpuContext,
        analysis: usize,
        encoder: &mut wgpu::CommandEncoder,
    ) -> Result<(), MeteorologyCompositionError> {
        let (nx, ny) = (grid_u32(self.shape.0)?, grid_u32(self.shape.1)?);
        for (part, fields) in (0..).zip(self.fields.chunks_exact(PLANES_PER_PART)) {
            let params = uniform(ctx, &[nx, ny, part, 0]);
            let mut buffers: Vec<_> = fields
                .iter()
                .map(|field| &field.members[analysis].planes[0].buffer)
                .collect();
            buffers.extend([self.cells.buffer(), &params]);
            self.kernels
                .cells
                .encode(ctx, &buffers, grid_u32(self.cells.cell_count())?, encoder);
        }
        Ok(())
    }

    /// Interpolate the derived grids of both analyses to one time.
    pub(super) fn encode_interpolation(
        &self,
        ctx: &GpuContext,
        time: MeteorologyTimeSelection,
        output: &PblBuffers,
        encoder: &mut wgpu::CommandEncoder,
    ) -> Result<(), MeteorologyCompositionError> {
        if output.shape != self.shape {
            return Err(MeteorologyCompositionError::Incompatible(
                "the PBL grids of the driver have another shape than the canonical surface",
            ));
        }
        let (_, bracket, _, _) = self.fields[0].select_sources(time)?;
        let mut bracket = bracket.ok_or(MeteorologyCompositionError::Unsupported(
            "the PBL diagnosis needs instantaneous surface fields",
        ))?;
        bracket.element_count = self.cells.cell_count();
        let weights = create_temporal_uniform_buffer(ctx, &bracket)?;
        for (pair, grid) in self.brackets.iter().zip(linear_grids(output)) {
            let target =
                TemporalBlendOutput::from_device_buffer(grid.clone(), bracket.element_count)?;
            encode_temporal_blend(
                ctx,
                pair,
                &target,
                &weights,
                &bracket,
                &self.kernels.blend,
                encoder,
            )?;
        }
        let cells = grid_u32(bracket.element_count)?;
        let [lower, upper] = &self.derived;
        self.kernels.mixing_height.encode(
            ctx,
            &[
                &lower.hmix,
                &upper.hmix,
                &output.hmix,
                &uniform(ctx, &[cells, 0, 0, 0]),
            ],
            cells,
            encoder,
        );
        Ok(())
    }
}

fn grid_u32(value: usize) -> Result<u32, MeteorologyCompositionError> {
    u32::try_from(value)
        .map_err(|_| MeteorologyCompositionError::Unsupported("the PBL surface grid exceeds u32"))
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
