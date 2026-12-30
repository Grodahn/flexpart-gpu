//! PBL grids of a bracket at the time of a step (#113, packages P4 and P5; #667).
//!
//! Order, as in FLEXPART 11.2: `getfields_mod.f90:188-282` calls `calcpar` once for each analysis, and
//! `interpol_mod.f90:719-750, 1124-1163` interpolates its results for the time step.
//!
//! [`preparation`] derives the grids of one analysis when the analysis is prepared. A bracket takes the
//! grids of its two analyses. In each step the #89 kernel interpolates u\*, w\*, 1/L, both fluxes and
//! the stress magnitude, and `pbl_mixing_height_bracket.wgsl` owns the rule of the mixing height.
//! These stages are in the encoder of the step: `wgpu` refuses it as a whole, and no pass is optional.
//!
//! Only a bracket that asks for the grids has them. Without them a run has no further upload,
//! buffer, pipeline or dispatch.

pub mod preparation;

use super::{
    resident::{uniform, QueryPass},
    FieldId, GpuContext, MeteorologyCompositionError, MeteorologyTimeSelection, Snapshot,
    ValidatedTemporalSeries,
};
use crate::gpu::{
    pbl::PblDiagnosis,
    pbl_sample::PblAnalyses,
    shared_height::PreparedSharedHeightUv,
    temporal::{
        create_temporal_uniform_buffer, encode_temporal_blend, TemporalBlendOutput,
        TemporalBracketBuffers, TemporalInterpolationKernel,
    },
    PblBuffers,
};
use crate::meteorology::{temporal::TemporalBracket, ContractError, HorizontalGrid, SnapshotRef};
use preparation::PreparedPblSurface;
use std::sync::Arc;

const HEIGHT_SHADER: &str = include_str!("../../shaders/pbl_mixing_height_bracket.wgsl");

/// Canonical inputs of the PBL derivation. The first one gives the times of the analyses.
///
/// No provider gives u\*, 1/L or a mixing height.
pub const PBL_SURFACE_FIELDS: [FieldId; 11] = [
    FieldId::SurfacePressure,
    FieldId::Temperature2m,
    FieldId::Dewpoint2m,
    FieldId::SurfaceStressEastward,
    FieldId::SurfaceStressNorthward,
    FieldId::SensibleHeatFlux,
    FieldId::SurfaceSolarRadiation,
    FieldId::Temperature,
    FieldId::SpecificHumidity,
    FieldId::WindU,
    FieldId::WindV,
];

/// Prepared PBL grids that belong to one exact pair of analyses.
///
/// [`Self::new`] is the only constructor.
#[derive(Clone)]
pub(crate) struct ValidatedPblSurface {
    /// Times of the two analyses.
    series: ValidatedTemporalSeries,
    prepared: [Arc<PreparedPblSurface>; 2],
}

impl ValidatedPblSurface {
    /// Accept the grids of both analyses of a bracket with the prepared winds `uv`.
    ///
    /// # Errors
    /// Rejects grids that were not derived from exactly these U/V owners, which fix snapshot,
    /// geometry, time and device, and grids whose device status nobody has read.
    pub(crate) fn new(
        sources: &[SnapshotRef<'_>; 2],
        uv: &[Arc<PreparedSharedHeightUv>; 2],
        prepared: [Arc<PreparedPblSurface>; 2],
    ) -> Result<Self, MeteorologyCompositionError> {
        if !prepared.iter().zip(uv).all(|(pbl, uv)| pbl.uses(uv)) {
            return Err(MeteorologyCompositionError::Incompatible(
                "PBL grids belong to another prepared U/V member",
            ));
        }
        if !prepared.iter().all(|pbl| pbl.is_confirmed()) {
            return Err(MeteorologyCompositionError::IncompletePreparation(
                "PBL derivation: its column status was not read",
            ));
        }
        let snapshots = sources.each_ref().map(SnapshotRef::snapshot);
        if snapshots[0].horizontal_grid != snapshots[1].horizontal_grid {
            return Err(MeteorologyCompositionError::Incompatible(
                "surface grid of the PBL derivation changes",
            ));
        }
        let series = ValidatedTemporalSeries::validate(PBL_SURFACE_FIELDS[0], &snapshots)?;
        Ok(Self { series, prepared })
    }
}

fn surface_field(
    snapshot: &Snapshot,
    id: FieldId,
) -> Result<&crate::meteorology::Field, ContractError> {
    let found = snapshot.fields.iter().find(|field| field.id == id);
    found.ok_or(ContractError::MissingRequiredField(id))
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

/// Pipelines of the interpolation. Consecutive brackets of a run share them.
struct PblSurfaceKernels {
    blend: TemporalInterpolationKernel,
    mixing_height: QueryPass,
}

impl PblSurfaceKernels {
    fn new(ctx: &GpuContext) -> Result<Self, MeteorologyCompositionError> {
        Ok(Self {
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

/// PBL grids at both analyses of one bracket and their interpolation in time.
pub struct CanonicalPblSurface {
    owner_context: Arc<()>,
    shape: (usize, usize),
    kernels: Arc<PblSurfaceKernels>,
    series: ValidatedTemporalSeries,
    prepared: [Arc<PreparedPblSurface>; 2],
    valid_times: [i64; 2],
    horizontal_grid: HorizontalGrid,
    /// The grids of `prepared`, one pair for each of [`linear_grids`].
    brackets: Vec<TemporalBracketBuffers>,
}

impl CanonicalPblSurface {
    /// Bind the prepared grids for the life of the bracket. No value is copied.
    ///
    /// `previous` lends its pipelines if it belongs to the same device.
    ///
    /// # Errors
    /// Rejects errors of the temporal stage.
    pub(crate) fn upload(
        ctx: &GpuContext,
        sources: &[SnapshotRef<'_>; 2],
        validated: &ValidatedPblSurface,
        previous: Option<&Self>,
    ) -> Result<Self, MeteorologyCompositionError> {
        let prepared = validated.prepared.clone();
        let shape = prepared[0].shape();
        let kernels = match previous.filter(|previous| previous.belongs_to(ctx)) {
            Some(previous) => Arc::clone(&previous.kernels),
            None => Arc::new(PblSurfaceKernels::new(ctx)?),
        };
        let time = |analysis: usize| {
            let field = surface_field(sources[analysis].snapshot(), PBL_SURFACE_FIELDS[0])?;
            Ok::<_, ContractError>(field.time.valid_time_epoch_seconds)
        };
        let valid_times = [time(0)?, time(1)?];
        let [lower, upper] = prepared.each_ref().map(|pbl| linear_grids(pbl.grids()));
        let brackets = lower
            .into_iter()
            .zip(upper)
            .map(|(lower, upper)| {
                let pair = [lower.clone(), upper.clone()];
                TemporalBracketBuffers::from_device_buffers(pair, shape.0 * shape.1, valid_times)
            })
            .collect::<Result<_, _>>()?;
        Ok(Self {
            owner_context: Arc::clone(&ctx.identity),
            shape,
            kernels,
            series: validated.series.clone(),
            prepared,
            valid_times,
            horizontal_grid: sources[0].snapshot().horizontal_grid.clone(),
            brackets,
        })
    }

    fn belongs_to(&self, ctx: &GpuContext) -> bool {
        Arc::ptr_eq(&self.owner_context, &ctx.identity)
    }

    /// PBL grids of the two analyses with their identities.
    #[must_use]
    pub fn prepared(&self) -> &[Arc<PreparedPblSurface>; 2] {
        &self.prepared
    }

    /// Lend the grids of both analyses unchanged to a kernel that samples them itself (#113 P6).
    ///
    /// # Errors
    /// `surface` is absent because the bracket was built without PBL grids.
    pub(crate) fn analyses(
        surface: Option<&Self>,
    ) -> Result<PblAnalyses<'_>, MeteorologyCompositionError> {
        let surface = surface.ok_or(MeteorologyCompositionError::Missing(
            "PBL grids, which this bracket was not asked for",
        ))?;
        Ok(PblAnalyses {
            values: surface.prepared.each_ref().map(|pbl| pbl.grids()),
            grid: &surface.horizontal_grid,
            valid_epoch_seconds: surface.valid_times,
        })
    }

    /// The analyses around `time` and its weights between them, for the sampler (#113 P6).
    ///
    /// # Errors
    /// Rejects a time outside the bracket and an accumulation interval.
    pub(crate) fn step_time(
        &self,
        time: MeteorologyTimeSelection,
    ) -> Result<TemporalBracket, MeteorologyCompositionError> {
        let MeteorologyTimeSelection::Instantaneous(request) = time else {
            return Err(MeteorologyCompositionError::Unsupported(
                "the PBL grids need an instantaneous time",
            ));
        };
        Ok(self.series.resolve(request)?)
    }

    /// Record the interpolation of the PBL grids to one time.
    ///
    /// It uses the encoder of the caller and never submits, waits or reads back. Kernel and options
    /// of `diagnosis` belong to host fields and have no influence here.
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
        let output = diagnosis.output;
        if !self.belongs_to(ctx) {
            return Err(MeteorologyCompositionError::Incompatible(
                "the PBL surface belongs to another GPU device",
            ));
        }
        if output.shape != self.shape {
            return Err(MeteorologyCompositionError::Incompatible(
                "the PBL grids of the driver have another shape than the canonical surface",
            ));
        }
        let bracket = self.step_time(time)?;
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
        let [lower, upper] = Self::analyses(Some(self))?.values;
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
