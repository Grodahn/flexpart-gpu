//! PBL diagnosis from the canonical surface fields of a bracket (#113, packages P4 and P5).
//!
//! Eight canonical fields of the two analyses of a bracket replace the host-packed cells of
//! `gpu::pbl`. Order, as in FLEXPART 11.2: `getfields_mod.f90:188-282` calls `calcpar` once for each
//! analysis, and `interpol_mod.f90:719-750, 1124-1163` interpolates its results for the time step.
//!
//! 1. `pbl_surface_input.wgsl` forms the input cells of one analysis with the stress magnitude.
//! 2. Only if the analysis has cells with zero in both stress components, `surface_stress_fill.wgsl`
//!    replaces them as the reader of 11.2 does. The canonical fields keep the zeros.
//! 3. `pbl_diagnostics.wgsl` derives the PBL grids of this analysis. A stress that is still zero is
//!    a value here and gives the floor of u\*.
//! 4. The #89 kernel interpolates u\*, w\*, 1/L, both fluxes and the stress magnitude to the time of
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
use serde::Serialize;
use std::sync::{Arc, OnceLock};

const CELLS_SHADER: &str = concat!(
    include_str!("../../shaders/surface_stress_cell.wgsl"),
    include_str!("../../shaders/pbl_surface_input.wgsl")
);
const STRESS_FILL_SHADER: &str = concat!(
    include_str!("../../shaders/surface_stress_cell.wgsl"),
    include_str!("../../shaders/surface_stress_fill.wgsl")
);
const HEIGHT_SHADER: &str = include_str!("../../shaders/pbl_mixing_height_bracket.wgsl");
/// Planes that one dispatch reads.
const PLANES_PER_PART: usize = 4;
/// Rule of the zero-stress fill (`docs/research/zero-surface-stress-649.md`).
pub const ZERO_STRESS_CONTRACT: &str = "zero-surface-stress-649-v1";
/// Largest number of loop iterations in one invocation of the zero-stress fill, all loops together.
///
/// One invocation scans a band of columns. Mesa's software drivers end all loops of an invocation
/// after 65535 iterations without an error (`LP_MAX_TGSI_LOOP_ITERATIONS` in `lp_bld_limits.h`), and
/// the rest of the band stays unfilled. Half of this leaves room for what else a driver counts.
pub(super) const STRESS_FILL_LOOP_ITERATIONS: usize = 1 << 15;
/// Iterations of one cell: itself, eight neighbours, and the pass that ends the loop over them.
/// llvmpipe runs that loop also for a cell that needs no fill.
const STRESS_FILL_CELL_ITERATIONS: usize = 10;
/// Iterations of one column besides its cells: itself and the passes that end both outer loops.
const STRESS_FILL_COLUMN_ITERATIONS: usize = 3;

/// Columns of one band of the zero-stress fill for columns of `rows` cells.
///
/// # Errors
/// A single column already exceeds the iterations of an invocation.
pub(super) fn stress_fill_columns(rows: usize) -> Result<usize, MeteorologyCompositionError> {
    let cells = rows.saturating_mul(STRESS_FILL_CELL_ITERATIONS);
    let column = cells.saturating_add(STRESS_FILL_COLUMN_ITERATIONS);
    match STRESS_FILL_LOOP_ITERATIONS / column {
        0 => Err(MeteorologyCompositionError::Unsupported(
            "the fill of a zero surface stress has too many rows for one invocation",
        )),
        columns => Ok(columns),
    }
}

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
    /// Cells of each analysis with zero in both stress components.
    zero_stress_pairs: [usize; 2],
}

impl ValidatedPblSurface {
    /// Check fields, times and fluxes of both analyses before any device resource exists.
    ///
    /// # Errors
    /// Rejects a missing or non-finite field, a flux that is not a point value, a changing grid, a
    /// heat flux or a stress of zero in every cell (11.2 then uses the profile method, #63), and a
    /// stress without a finite magnitude.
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
        let zero_stress_pairs = [require_fluxes(snapshots[0])?, require_fluxes(snapshots[1])?];
        Ok(Self {
            series,
            zero_stress_pairs,
        })
    }
}

fn surface_field(
    snapshot: &Snapshot,
    id: FieldId,
) -> Result<&crate::meteorology::Field, ContractError> {
    let found = snapshot.fields.iter().find(|field| field.id == id);
    found.ok_or(ContractError::MissingRequiredField(id))
}

/// Count the cells to fill and refuse the states in which FLEXPART 11.2 does not use the fluxes.
///
/// 11.2 also has no test for a stress whose square overflows. The kernel would take it for a
/// missing one, so it is an error here.
pub(super) fn require_fluxes(snapshot: &Snapshot) -> Result<usize, MeteorologyCompositionError> {
    let heat = surface_field(snapshot, FieldId::SensibleHeatFlux)?;
    if heat.values.iter().all(|value| *value == 0.0) {
        return Err(MeteorologyCompositionError::Missing(
            "sensible heat flux: it is zero in every cell of an analysis",
        ));
    }
    let east = surface_field(snapshot, FieldId::SurfaceStressEastward)?;
    let north = surface_field(snapshot, FieldId::SurfaceStressNorthward)?;
    let mut pairs = 0;
    for (east, north) in east.values.iter().zip(&north.values) {
        if !(east * east + north * north).is_finite() {
            return Err(MeteorologyCompositionError::Unsupported(
                "the magnitude of a surface stress exceeds binary32",
            ));
        }
        pairs += usize::from(*east == 0.0 && *north == 0.0);
    }
    if pairs == east.values.len() {
        return Err(MeteorologyCompositionError::Missing(
            "surface stress: both components are zero in every cell of an analysis",
        ));
    }
    let grid = &snapshot.horizontal_grid;
    if pairs > 0 && (grid.nx < 2 || grid.ny < 2) {
        return Err(MeteorologyCompositionError::Unsupported(
            "the fill of a zero surface stress needs two cells in each direction (#649)",
        ));
    }
    if pairs > 0 {
        stress_fill_columns(grid.ny)?;
    }
    Ok(pairs)
}

/// What the zero-stress fill did in one analysis.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct ZeroStressEvidence {
    /// [`ZERO_STRESS_CONTRACT`].
    pub contract: &'static str,
    /// Identity of the source analysis.
    pub snapshot_sha256: String,
    /// Valid time of the source analysis.
    pub valid_time_epoch_seconds: i64,
    /// Cells with zero in both components as decoded. The fill runs only if there is one.
    pub zero_pairs: usize,
    /// Cells whose magnitude on the device is zero after the fill. It is a value there.
    pub zero_magnitudes_after: usize,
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
    /// Built for the first analysis that needs it.
    stress_fill: OnceLock<QueryPass>,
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
            stress_fill: OnceLock::new(),
            blend: TemporalInterpolationKernel::new(ctx)?,
            mixing_height: QueryPass::new(
                ctx,
                "PBL mixing height of a bracket",
                HEIGHT_SHADER,
                &[true, true, false],
            ),
        })
    }

    fn stress_fill(&self, ctx: &GpuContext) -> &QueryPass {
        self.stress_fill.get_or_init(|| {
            QueryPass::new(
                ctx,
                "fill of a zero surface stress",
                STRESS_FILL_SHADER,
                &[false],
            )
        })
    }
}

/// Device owner of the canonical PBL input and of the diagnosis at both analyses of one bracket.
pub struct CanonicalPblSurface {
    fields: Vec<CanonicalGpuField<'static>>,
    shape: (usize, usize),
    kernels: Arc<PblSurfaceKernels>,
    zero_stress_pairs: [usize; 2],
    /// Input cells of one analysis. Both analyses use them, one after the other.
    pub(super) cells: SurfaceFieldBuffer,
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
        if validated.zero_stress_pairs != [0, 0] {
            kernels.stress_fill(ctx);
        }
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
            zero_stress_pairs: validated.zero_stress_pairs,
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

    /// Read back what the zero-stress fill did in both analyses. A submitted step has run it.
    ///
    /// This is an explicit readback for provenance and validation. No step needs it.
    ///
    /// # Errors
    /// Rejects another device and errors of the readback.
    pub async fn download_zero_stress_evidence(
        &self,
        ctx: &GpuContext,
    ) -> Result<[ZeroStressEvidence; 2], MeteorologyCompositionError> {
        self.require_device(ctx)?;
        let after = [
            self.derived[0].download_state(ctx).await?,
            self.derived[1].download_state(ctx).await?,
        ];
        Ok([0, 1].map(|analysis| {
            let member = &self.fields[0].members[analysis];
            let stress = &after[analysis].surfstr;
            ZeroStressEvidence {
                contract: ZERO_STRESS_CONTRACT,
                snapshot_sha256: member.snapshot_sha256.clone(),
                valid_time_epoch_seconds: member.field.time.valid_time_epoch_seconds,
                zero_pairs: self.zero_stress_pairs[analysis],
                zero_magnitudes_after: stress.iter().filter(|value| **value == 0.0).count(),
            }
        }))
    }

    fn require_device(&self, ctx: &GpuContext) -> Result<(), MeteorologyCompositionError> {
        if self.belongs_to(ctx) {
            return Ok(());
        }
        Err(MeteorologyCompositionError::Incompatible(
            "the PBL surface belongs to another GPU device",
        ))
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
        self.require_device(ctx)?;
        for (analysis, derived) in self.derived.iter().enumerate() {
            self.encode_cells(ctx, analysis, encoder)?;
            if self.zero_stress_pairs[analysis] > 0 {
                let columns = stress_fill_columns(self.shape.1)?;
                self.encode_stress_fill(ctx, columns, encoder)?;
            }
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
    pub(super) fn encode_cells(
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

    /// Fill the zero stress pairs in the input cells of the analysis that `encode_cells` arranged.
    ///
    /// The bands run in the order of the scan, so the number of `columns` in a band does not change the
    /// result, as long as it is not above [`stress_fill_columns`].
    pub(super) fn encode_stress_fill(
        &self,
        ctx: &GpuContext,
        columns: usize,
        encoder: &mut wgpu::CommandEncoder,
    ) -> Result<(), MeteorologyCompositionError> {
        let (nx, ny) = self.shape;
        for first in (0..nx).step_by(columns) {
            let end = nx.min(first + columns);
            let words = [
                grid_u32(nx)?,
                grid_u32(ny)?,
                grid_u32(first)?,
                grid_u32(end)?,
            ];
            let buffers = [self.cells.buffer(), &uniform(ctx, &words)];
            self.kernels
                .stress_fill(ctx)
                .encode(ctx, &buffers, 1, encoder);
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
