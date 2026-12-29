//! Derivation of the PBL grids of one analysis from its native columns (#667, #113 P5).
//!
//! FLEXPART 11.2 calls `calcpar` once for each analysis, before it interpolates in time. This
//! preparation does the same, next to the winds (#184, #188) and the air density (#625). It lends their
//! native columns and uploads only stress, heat flux and solar radiation:
//!
//! 1. If the analysis has cells with zero in both stress components, `surface_stress_fill.wgsl` replaces
//!    them in this upload as the reader of 11.2 does (#649). The canonical snapshot keeps the zeros.
//! 2. `pbl_derivation.wgsl` derives u\*, 1/L, w\* and the mixing height. A stress that is still
//!    zero is a value.
//!
//! Encoding never submits, waits or reads back. The host reads the status of every column once, in
//! [`PreparedPblSurface::release_native_uploads`]. No bracket accepts grids without that proof, so an
//! invalid column or one without a stable layer ends the run before a particle uses it.

use super::super::{
    resident::{uniform, QueryPass},
    FieldId, GpuContext, MeteorologyCompositionError as Error, Requirements, Snapshot,
};
use super::{grid_u32, surface_field, PBL_SURFACE_FIELDS};
use crate::gpu::{
    shared_height::{NativeUpload, PreparedBuffer, PreparedSharedHeightUv},
    shared_height_density::SharedHeightDensitySource,
    vertical::sha256_hex,
    GpuBufferError, PblBuffers,
};
use crate::meteorology::{HorizontalStaggering, SnapshotSource, TemporalKind};
use crate::pbl::PblState;
use serde::Serialize;
use std::sync::{Arc, OnceLock};

const DERIVATION_SHADER: &str = concat!(
    include_str!("../../../shaders/native_column.wgsl"),
    include_str!("../../../shaders/surface_stress_cell.wgsl"),
    include_str!("../../../shaders/pbl_derivation.wgsl")
);
const STRESS_FILL_SHADER: &str = concat!(
    include_str!("../../../shaders/surface_stress_cell.wgsl"),
    include_str!("../../../shaders/surface_stress_fill.wgsl")
);
/// Rule of the zero-stress fill (`docs/research/zero-surface-stress-649.md`).
pub const ZERO_STRESS_CONTRACT: &str = "zero-surface-stress-649-v1";
/// Identity of the derivation: `calcpar`, ECMWF branch, without orography excess.
pub const PBL_ALGORITHM_ID: &str = "flexpart11_calcpar_ecmwf_without_orography_excess_v1";
/// Largest number of loop iterations in one invocation of a kernel, all loops together.
///
/// Mesa's software drivers end all loops of an invocation after 65535 iterations without an error
/// (`LP_MAX_TGSI_LOOP_ITERATIONS` in `lp_bld_limits.h`). The rest of a band of the zero-stress fill
/// would stay unfilled, and the derivation would miss levels. Half of this leaves room for what else a
/// driver counts.
pub(in super::super) const LOOP_ITERATIONS: usize = 1 << 15;
/// Iterations of one cell: itself, eight neighbours, and the pass that ends the loop over them.
/// llvmpipe runs that loop also for a cell that needs no fill.
const STRESS_FILL_CELL_ITERATIONS: usize = 10;
/// Iterations of one column besides its cells: itself and the passes that end both outer loops.
const STRESS_FILL_COLUMN_ITERATIONS: usize = 3;

/// Columns of one band of the zero-stress fill for columns of `rows` cells.
///
/// # Errors
/// A single column already exceeds the iterations of an invocation.
pub(in super::super) fn stress_fill_columns(rows: usize) -> Result<usize, Error> {
    let cells = rows.saturating_mul(STRESS_FILL_CELL_ITERATIONS);
    let column = cells.saturating_add(STRESS_FILL_COLUMN_ITERATIONS);
    match LOOP_ITERATIONS / column {
        0 => Err(Error::Unsupported(
            "the fill of a zero surface stress has too many rows for one invocation",
        )),
        columns => Ok(columns),
    }
}

/// Loop iterations of `pbl_derivation.wgsl` for one column in the worst case.
///
/// Three passes visit each level. A driver may run the search over the 20 parts, with its last pass,
/// also for a level that does not qualify. The checks of the input add each level once more, and the
/// loops with a fixed length less than 32 iterations.
pub(in super::super) const fn derivation_iterations(levels: usize) -> usize {
    const PASSES: usize = 3;
    const PARTS: usize = 20;
    levels
        .saturating_mul(PASSES * (PARTS + 2) + 1)
        .saturating_add(32 + 2 * PASSES)
}

/// Surface input of one column, in the order of `surface_stress_cell.wgsl`.
const SURFACE_LANE: [FieldId; 4] = [
    FieldId::SurfaceStressEastward,
    FieldId::SurfaceStressNorthward,
    FieldId::SensibleHeatFlux,
    FieldId::SurfaceSolarRadiation,
];
/// Grids of [`PblBuffers`], each one plane of the kernel output. The selection follows them.
const GRID_PLANES: u64 = 7;
const WORD: u64 = 4;
const STATUS_COMPLETE: u32 = 2;
const STATUS_INVALID: u32 = 3;
const STATUS_NONFINITE: u32 = 4;
const STATUS_NO_STABLE_LAYER: u32 = 5;

/// Identity of the input of one derivation.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct PblSurfaceIdentity {
    /// Hash of the uploaded surface words, before the fill.
    pub surface_sha256: String,
    /// Hash of the uploaded [T, q] lanes.
    pub thermodynamics_sha256: String,
    /// Hash of the uploaded [A, B] coefficients.
    pub coefficients_sha256: String,
    /// Identity of the U/V member: snapshot, geometry, time, context and run target.
    pub prepared_uv_sha256: String,
    /// [`PBL_ALGORITHM_ID`].
    pub algorithm: &'static str,
    /// [`ZERO_STRESS_CONTRACT`].
    pub zero_stress_contract: &'static str,
}

/// Surface input of one analysis with the native columns that it belongs to.
///
/// [`PblSurfacePreparer::prepare`] consumes it, because the fill changes the upload.
pub struct PblSurfaceSource {
    columns: SharedHeightDensitySource,
    surface: NativeUpload,
    shape: (usize, usize),
    zero_stress_pairs: usize,
    identity: PblSurfaceIdentity,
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

/// Where the derivation found the mixing height of one column.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct PblSelection {
    /// 0 not executed, 2 complete, 3 invalid input, 4 result not finite, 5 no stable layer.
    pub status: u32,
    /// Passes with the excess temperature, one without an upward heat flux.
    pub iterations: u32,
    /// Part of the layer, 1 to 20.
    pub sublevel: u32,
    /// Upper level of the layer. The surface is 0.
    pub level: u32,
}

impl PblSelection {
    /// Word of the last plane of `pbl_derivation.wgsl`.
    const fn from_word(word: u32) -> Self {
        Self {
            status: word & 0xf,
            iterations: (word >> 4) & 0xf,
            sublevel: (word >> 8) & 0xff,
            level: word >> 16,
        }
    }
}

/// Count the cells to fill and refuse the states in which FLEXPART 11.2 does not use the fluxes.
///
/// 11.2 has no test for a stress whose square overflows. The derivation could only report a result
/// that is not finite, so it is an error here.
fn require_fluxes(snapshot: &Snapshot) -> Result<usize, Error> {
    let heat = surface_field(snapshot, FieldId::SensibleHeatFlux)?;
    if heat.values.iter().all(|value| *value == 0.0) {
        return Err(Error::Missing(
            "sensible heat flux: it is zero in every cell of an analysis",
        ));
    }
    let east = surface_field(snapshot, FieldId::SurfaceStressEastward)?;
    let north = surface_field(snapshot, FieldId::SurfaceStressNorthward)?;
    let mut pairs = 0;
    for (east, north) in east.values.iter().zip(&north.values) {
        if !(east * east + north * north).is_finite() {
            return Err(Error::Unsupported(
                "the magnitude of a surface stress exceeds binary32",
            ));
        }
        pairs += usize::from(*east == 0.0 && *north == 0.0);
    }
    if pairs == east.values.len() {
        return Err(Error::Missing(
            "surface stress: both components are zero in every cell of an analysis",
        ));
    }
    let grid = &snapshot.horizontal_grid;
    if pairs > 0 && (grid.nx < 2 || grid.ny < 2) {
        return Err(Error::Unsupported(
            "the fill of a zero surface stress needs two cells in each direction (#649)",
        ));
    }
    if pairs > 0 {
        stress_fill_columns(grid.ny)?;
    }
    Ok(pairs)
}

/// Check the fields of the derivation and count the zero stress pairs, before any device resource.
///
/// The caller has checked that every value is present and finite.
///
/// # Errors
/// Rejects a field that is not a point value at cell centers and at the time of the others, a heat
/// flux or a stress of zero in every cell (11.2 then uses the profile method, #63), and a stress
/// without a finite magnitude.
pub(in super::super) fn require_pbl_fields(snapshot: &Snapshot) -> Result<usize, Error> {
    let time = &surface_field(snapshot, FieldId::SurfacePressure)?.time;
    for id in PBL_SURFACE_FIELDS {
        let field = surface_field(snapshot, id)?;
        if field.time.kind != TemporalKind::Instantaneous {
            return Err(Error::Unsupported(
                "the PBL derivation needs instantaneous fields",
            ));
        }
        if field.time != *time || field.horizontal_staggering != HorizontalStaggering::CellCenter {
            return Err(Error::Incompatible(
                "staggering or source time of a PBL input",
            ));
        }
    }
    require_fluxes(snapshot)
}

/// Lanes of [`SURFACE_LANE`], x fastest.
pub(in super::super) fn surface_lanes(snapshot: &Snapshot) -> Result<Vec<[f32; 4]>, Error> {
    let cells = snapshot.horizontal_grid.nx * snapshot.horizontal_grid.ny;
    let mut lanes = vec![[0.0; SURFACE_LANE.len()]; cells];
    for (word, id) in SURFACE_LANE.into_iter().enumerate() {
        let values = &surface_field(snapshot, id)?.values;
        if values.len() != cells {
            return Err(Error::Incompatible("shape of a PBL surface field"));
        }
        for (lane, value) in lanes.iter_mut().zip(values) {
            lane[word] = *value;
        }
    }
    Ok(lanes)
}

impl PblSurfaceSource {
    /// Check the fields of the analysis that `columns` was uploaded from and upload the surface.
    ///
    /// Pressure, 2 m values, temperature, humidity and wind come from `columns` and its U/V member.
    ///
    /// # Errors
    /// Rejects missing or non-finite fields, the states of `require_pbl_fields`, another analysis than
    /// that of `columns`, and sizes beyond the device limits.
    #[allow(clippy::needless_pass_by_value)] // every source is a reference
    pub fn upload<'a>(
        ctx: &GpuContext,
        source: impl SnapshotSource<'a>,
        columns: &SharedHeightDensitySource,
    ) -> Result<Self, Error> {
        source.require_valid(&Requirements {
            required_fields: PBL_SURFACE_FIELDS.into_iter().collect(),
        })?;
        let bound = source.bind()?;
        let snapshot = bound.snapshot();
        let zero_stress_pairs = require_pbl_fields(snapshot)?;
        let member = columns.uv().source_identity();
        if !columns.uv().belongs_to(ctx) || bound.sha256() != member.snapshot_sha256 {
            return Err(Error::Incompatible(
                "the PBL surface belongs to another analysis or device than its columns",
            ));
        }
        let shape = (snapshot.horizontal_grid.nx, snapshot.horizontal_grid.ny);
        let limits = ctx.device.limits();
        let limit = limits
            .max_buffer_size
            .min(limits.max_storage_buffer_binding_size);
        let planes = ((shape.0 * shape.1) as u64).saturating_mul((GRID_PLANES + 1) * WORD);
        if planes > limit {
            return Err(Error::Unsupported(
                "the PBL grids of an analysis exceed a buffer of this device",
            ));
        }
        if derivation_iterations(member.levels as usize) > LOOP_ITERATIONS {
            return Err(Error::Unsupported(
                "the PBL derivation has too many levels for one invocation",
            ));
        }
        let lanes = surface_lanes(snapshot)?;
        let bytes = bytemuck::cast_slice(&lanes);
        let native = columns.identity();
        let identity = PblSurfaceIdentity {
            surface_sha256: sha256_hex(bytes),
            thermodynamics_sha256: native.thermodynamics_sha256.clone(),
            coefficients_sha256: native.coefficients_sha256.clone(),
            prepared_uv_sha256: native.prepared_uv_sha256.clone(),
            algorithm: PBL_ALGORITHM_ID,
            zero_stress_contract: ZERO_STRESS_CONTRACT,
        };
        Ok(Self {
            columns: columns.clone(),
            surface: NativeUpload::new(ctx, "native surface stress and fluxes", bytes),
            shape,
            zero_stress_pairs,
            identity,
        })
    }
}

/// Persistent pipelines of the derivation. Every analysis of a run uses them.
pub struct PblSurfacePreparer {
    derivation: QueryPass,
    /// Built for the first analysis that needs it.
    stress_fill: OnceLock<QueryPass>,
}

/// Native buffers that one derivation reads.
pub(in super::super) struct DerivationInput<'a> {
    /// `[height, U, V, surface pressure]`, ground plane first.
    pub native: &'a wgpu::Buffer,
    /// `[T, q]`, ground plane `[T2m, Td2m]` first.
    pub thermodynamics: &'a wgpu::Buffer,
    /// `[A, B]` of the level centers, ground first.
    pub coefficients: &'a wgpu::Buffer,
    /// Lanes of `surface_lanes`, with filled stress.
    pub surface: &'a wgpu::Buffer,
    pub shape: (usize, usize),
    /// With the ground plane.
    pub levels: u32,
}

impl PblSurfacePreparer {
    /// Create the pipeline of the derivation.
    #[must_use]
    pub fn new(ctx: &GpuContext) -> Self {
        Self {
            derivation: QueryPass::new(
                ctx,
                "PBL derivation",
                DERIVATION_SHADER,
                &[true, true, true, true, false],
            ),
            stress_fill: OnceLock::new(),
        }
    }

    /// Encode the derivation of one analysis into the encoder of the caller.
    ///
    /// # Errors
    /// Another device, and native columns that were released after an earlier preparation.
    pub fn prepare(
        &self,
        ctx: &GpuContext,
        source: PblSurfaceSource,
        encoder: &mut wgpu::CommandEncoder,
    ) -> Result<PreparedPblSurface, Error> {
        let uv = source.columns.uv();
        if !uv.belongs_to(ctx) {
            return Err(Error::Incompatible("device of the PBL derivation"));
        }
        let native = uv.native().lend()?;
        let [thermodynamics, coefficients] = source.columns.lend_columns()?;
        let surface = source.surface.lend()?;
        if source.zero_stress_pairs > 0 {
            let columns = stress_fill_columns(source.shape.1)?;
            self.encode_stress_fill(ctx, &surface, source.shape, columns, encoder)?;
        }
        let input = DerivationInput {
            native: &native,
            thermodynamics: &thermodynamics,
            coefficients: &coefficients,
            surface: &surface,
            shape: source.shape,
            levels: uv.source_identity().levels,
        };
        let (grids, selection) = self.encode_derivation(ctx, &input, encoder)?;
        Ok(PreparedPblSurface {
            source,
            grids,
            selection,
            confirmed: OnceLock::new(),
        })
    }

    /// Derive the grids of one analysis and the selection of each cell.
    pub(in super::super) fn encode_derivation(
        &self,
        ctx: &GpuContext,
        input: &DerivationInput<'_>,
        encoder: &mut wgpu::CommandEncoder,
    ) -> Result<(PblBuffers, PreparedBuffer), Error> {
        let (nx, ny) = input.shape;
        let cells = nx * ny;
        let plane = cells as u64 * WORD;
        // One buffer for all planes keeps the pass within eight storage buffers.
        let planes = ctx.device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("PBL grids of one analysis"),
            size: (GRID_PLANES + 1) * plane,
            usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_SRC,
            mapped_at_creation: false,
        });
        let params = uniform(ctx, &[grid_u32(nx)?, grid_u32(ny)?, input.levels, 0]);
        self.derivation.encode(
            ctx,
            &[
                input.native,
                input.thermodynamics,
                input.coefficients,
                input.surface,
                &planes,
                &params,
            ],
            grid_u32(cells)?,
            encoder,
        );
        let grids = PblBuffers::from_state(ctx, &PblState::new(nx, ny))?;
        let selection = ctx.device.create_buffer(&wgpu::BufferDescriptor {
            label: Some("PBL selection of one analysis"),
            size: plane,
            usage: wgpu::BufferUsages::COPY_DST | wgpu::BufferUsages::COPY_SRC,
            mapped_at_creation: false,
        });
        for (index, target) in (0..).zip(output_planes(&grids, &selection)) {
            encoder.copy_buffer_to_buffer(&planes, index * plane, target, 0, plane);
        }
        Ok((grids, PreparedBuffer::new(selection)))
    }

    /// Fill the zero stress pairs in the surface input of an analysis.
    ///
    /// The bands run in the order of the scan, so the number of `columns` in a band does not change the
    /// result, as long as it is not above [`stress_fill_columns`].
    pub(in super::super) fn encode_stress_fill(
        &self,
        ctx: &GpuContext,
        surface: &wgpu::Buffer,
        (nx, ny): (usize, usize),
        columns: usize,
        encoder: &mut wgpu::CommandEncoder,
    ) -> Result<(), Error> {
        let kernel = self.stress_fill.get_or_init(|| {
            QueryPass::new(
                ctx,
                "fill of a zero surface stress",
                STRESS_FILL_SHADER,
                &[false],
            )
        });
        for first in (0..nx).step_by(columns) {
            let end = nx.min(first + columns);
            let words = [
                grid_u32(nx)?,
                grid_u32(ny)?,
                grid_u32(first)?,
                grid_u32(end)?,
            ];
            kernel.encode(ctx, &[surface, &uniform(ctx, &words)], 1, encoder);
        }
        Ok(())
    }
}

/// Targets of the planes of `pbl_derivation.wgsl`, in their order.
fn output_planes<'a>(grids: &'a PblBuffers, selection: &'a wgpu::Buffer) -> [&'a wgpu::Buffer; 8] {
    [
        &grids.ustar,
        &grids.wstar,
        &grids.hmix,
        &grids.oli,
        &grids.sshf,
        &grids.ssr,
        &grids.surfstr,
        selection,
    ]
}

/// PBL grids of one analysis at its own time, in the order of the grids of the drivers.
pub struct PreparedPblSurface {
    source: PblSurfaceSource,
    grids: PblBuffers,
    selection: PreparedBuffer,
    /// Set after the host has read a complete status of every column.
    confirmed: OnceLock<()>,
}

impl PreparedPblSurface {
    /// Identity of the input and of the algorithm.
    #[must_use]
    pub fn identity(&self) -> &PblSurfaceIdentity {
        &self.source.identity
    }

    /// Whether these grids were derived from exactly this U/V owner.
    pub(crate) fn uses(&self, uv: &Arc<PreparedSharedHeightUv>) -> bool {
        Arc::ptr_eq(self.source.columns.uv(), uv)
    }

    /// Whether the device has completed every column of this derivation.
    pub(crate) fn is_confirmed(&self) -> bool {
        self.confirmed.get().is_some()
    }

    pub(crate) fn grids(&self) -> &PblBuffers {
        &self.grids
    }

    /// Grid shape (nx, ny).
    pub(crate) fn shape(&self) -> (usize, usize) {
        self.source.shape
    }

    /// Requested device memory that stays after the release of the native uploads.
    pub(crate) fn resident_bytes(&self) -> u64 {
        let planes = output_planes(&self.grids, self.selection.read_only());
        planes.iter().map(|buffer| buffer.size()).sum()
    }

    /// Wait for this derivation, require its success in every column and release the native input.
    ///
    /// Call it once after the submission, and after the same call for an air density from the same
    /// columns. Without it no bracket accepts the grids.
    ///
    /// # Errors
    /// Invalid input, a result that is not finite, a column without a stable layer, a derivation that
    /// was not submitted, and errors of the readback. Nothing is released then.
    pub async fn release_native_uploads(&self, ctx: &GpuContext) -> Result<(), Error> {
        for selection in self.read_selection(ctx).await? {
            let reason = match selection.status {
                STATUS_COMPLETE => continue,
                STATUS_INVALID => "PBL derivation: a column has an invalid input",
                STATUS_NONFINITE => "PBL derivation: a result is not finite",
                STATUS_NO_STABLE_LAYER => {
                    "PBL derivation: a column has no stable layer below its last level"
                }
                _ => "PBL derivation: it was not executed",
            };
            return Err(Error::IncompletePreparation(reason));
        }
        self.source.surface.release();
        self.source.columns.release_columns();
        self.confirmed.get_or_init(|| ());
        Ok(())
    }

    /// Explicit readback of the grids for validation.
    ///
    /// # Errors
    /// Device and mapping errors.
    pub async fn read_grids(&self, ctx: &GpuContext) -> Result<PblState, GpuBufferError> {
        self.grids.download_state(ctx).await
    }

    /// Explicit readback of status and selection, in the order x * ny + y of the grids.
    ///
    /// # Errors
    /// Device and mapping errors.
    pub async fn read_selection(
        &self,
        ctx: &GpuContext,
    ) -> Result<Vec<PblSelection>, GpuBufferError> {
        read_selection(ctx, &self.selection).await
    }

    /// Read back what the zero-stress fill did, for provenance and validation. No step needs it.
    ///
    /// # Errors
    /// Errors of the readback.
    pub async fn read_zero_stress_evidence(
        &self,
        ctx: &GpuContext,
    ) -> Result<ZeroStressEvidence, GpuBufferError> {
        let stress = self.read_grids(ctx).await?.surfstr;
        let member = self.source.columns.uv().source_identity();
        Ok(ZeroStressEvidence {
            contract: ZERO_STRESS_CONTRACT,
            snapshot_sha256: member.snapshot_sha256.clone(),
            valid_time_epoch_seconds: member.time.valid_time_epoch_seconds,
            zero_pairs: self.source.zero_stress_pairs,
            zero_magnitudes_after: stress.iter().filter(|value| **value == 0.0).count(),
        })
    }
}

/// Selection of every cell, in the order of the grids.
pub(in super::super) async fn read_selection(
    ctx: &GpuContext,
    selection: &PreparedBuffer,
) -> Result<Vec<PblSelection>, GpuBufferError> {
    let words: Vec<u32> = selection.read(ctx, "PBL selection").await?;
    Ok(words.into_iter().map(PblSelection::from_word).collect())
}
