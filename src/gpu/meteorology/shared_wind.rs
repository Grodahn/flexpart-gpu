//! #471 transport sampler of one prepared shared-height U/V/W vector.
//!
//! The kernel follows `interpol_wind_meter` of FLEXPART 11.2 (`interpol_mod.f90:1656-1708`):
//! one vertical neighbourhood and one set of weights per particle serve U, V and W of both
//! analyses, and only the two bracketing levels are read. All intermediate values are shader
//! locals, so no resource here depends on the number of levels.
//!
//! This is the only sampler of the production Petterssen stages. A run can select the order in which
//! it visits the slots (`cell_index_order.rs`). The scalar route in
//! [`super::resident`] stays the query API of every other field and the bitwise reference of
//! this kernel. Preparation, identities, time brackets and status reasons keep their owners.

use super::resident::{storage, uniform, QueryPass, ResidentSampleMetadata};
use super::{
    CanonicalGpuField, FieldId, GpuContext, MeteorologyCompositionError, MeteorologyTimeSelection,
};
use crate::gpu::{
    advection_resident::CountedPass, shared_height::PreparedBuffer,
    shared_height_w::PreparedSharedHeightW, temporal::temporal_blend_weights, ParticleBuffers,
};
use crate::meteorology::temporal::TemporalBracket;
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc,
};

#[path = "cell_index_order.rs"]
pub(crate) mod cell_index_order;
use cell_index_order::CellIndexOrder;
#[path = "start_wind.rs"]
pub(crate) mod start_wind;

/// Storage bindings of `shared_height_wind_sample.wgsl`.
const SAMPLE_STORAGE_BUFFERS: u32 = 11;
/// Words of one #171 query lane.
const QUERY_LANE_WORDS: u64 = 8;
const COMPONENTS: [FieldId; 3] = [FieldId::WindU, FieldId::WindV, FieldId::VerticalVelocity];
const SAMPLE_SHADER: &str = include_str!("../../shaders/shared_height_wind_sample.wgsl");
const COMPLETION_SHADER: &str = include_str!("../../shaders/pass_completion.wgsl");

fn qualification_pass(ctx: &GpuContext) -> QueryPass {
    QueryPass::new(
        ctx,
        "shared-height wind qualification",
        include_str!("../../shaders/shared_height_wind_qualification.wgsl"),
        &[true, true, true, true, true, true, false],
    )
}

/// `completion` places the counter of finished workgroups in the status buffer.
fn sample_pass(ctx: &GpuContext, completion: &str) -> QueryPass {
    QueryPass::new(
        ctx,
        "shared-height wind sample",
        &format!("{completion}{SAMPLE_SHADER}"),
        &[
            true, true, true, true, true, true, true, true, true, false, false,
        ],
    )
}

/// Pipelines of the transport sampler, built once per driver.
pub(crate) struct SharedWindKernels {
    producer: QueryPass,
    qualification: QueryPass,
    sample: QueryPass,
    /// `None` visits the slots one after the other, which is the default.
    cell_order: Option<CellIndexOrder>,
}

/// Device verdict on the two prepared analyses of one adopted bracket (#476).
///
/// The prepared vectors are scanned once, in the first step that uses them, and every step reads
/// the verdict on the device. Each adopted bracket owns a new verdict, so none can be passed on.
/// The host decides only whether a scan is encoded again. It never decides that a source is valid:
/// a scan that did not reach the device leaves the verdict incomplete, and all steps are rejected.
pub(crate) struct SharedWindQualification {
    sources: [Arc<PreparedSharedHeightW>; 2],
    /// One word: the number of columns that the device proved, over both analyses.
    qualified_columns: wgpu::Buffer,
    /// Columns of one analysis; the verdict is complete at twice this number.
    columns: u32,
    /// Whether an encoder with the scan was submitted.
    submitted: AtomicBool,
    #[cfg(test)]
    pub(crate) scans: std::sync::atomic::AtomicU32,
}

impl SharedWindQualification {
    /// Bind a new, incomplete verdict to the exact owners of one prepared vector.
    /// # Errors
    /// Rejects a vector without two complete analyses and sizes beyond the device limits.
    pub(crate) fn new(
        ctx: &GpuContext,
        fields: &[CanonicalGpuField<'_>; 3],
    ) -> Result<Self, MeteorologyCompositionError> {
        let invalid = || MeteorologyCompositionError::Incompatible("transport wind vector");
        let sources: [_; 2] = fields[0]
            .prepared_advection_sources()
            .try_into()
            .map_err(|_| invalid())?;
        let grid = &sources[0].source().uv().source_identity().grid;
        let columns = u32::try_from(grid.nx * grid.ny).map_err(|_| invalid())?;
        columns.checked_mul(2).ok_or_else(invalid)?;
        Ok(Self {
            sources,
            // The device zeroes new buffers, and zero columns are never a complete verdict.
            qualified_columns: storage(ctx, 1, "transport wind qualification")?,
            columns,
            submitted: AtomicBool::new(false),
            #[cfg(test)]
            scans: std::sync::atomic::AtomicU32::new(0),
        })
    }

    /// Record that the encoder of a step was submitted, so later steps need no new scan.
    pub(crate) fn mark_submitted(&self) {
        self.submitted.store(true, Ordering::Release);
    }

    /// A buffer that other code can write has no lasting verdict and is scanned in every step.
    fn needs_scan(&self) -> bool {
        !self.submitted.load(Ordering::Acquire)
            || !self.sources.iter().all(|w| w.vector_is_immutable())
    }

    /// Record the scan of both analyses with `pass`, unless the bracket already has its verdict.
    fn encode(&self, ctx: &GpuContext, pass: &QueryPass, encoder: &mut wgpu::CommandEncoder) {
        if !self.needs_scan() {
            return;
        }
        encoder.clear_buffer(&self.qualified_columns, 0, None);
        for w in &self.sources {
            self.encode_analysis_scan(ctx, pass, w, encoder);
        }
    }

    fn encode_analysis_scan(
        &self,
        ctx: &GpuContext,
        pass: &QueryPass,
        w: &PreparedSharedHeightW,
        encoder: &mut wgpu::CommandEncoder,
    ) {
        let uv = w.source().uv();
        let [_, target_status] = uv.target().resident().map(PreparedBuffer::read_only);
        let [u, v, uv_status] = uv.resident().map(PreparedBuffer::read_only);
        let [w, w_status] = w.resident().map(PreparedBuffer::read_only);
        let columns = self.columns;
        pass.encode(
            ctx,
            &[
                target_status,
                uv_status,
                w_status,
                u,
                v,
                w,
                &self.qualified_columns,
                &uniform(ctx, &[columns, uv.source_identity().levels, 0, 0]),
            ],
            columns,
            encoder,
        );
        #[cfg(test)]
        self.scans.fetch_add(1, Ordering::Relaxed);
    }

    fn belongs_to(&self, fields: &[CanonicalGpuField<'_>; 3]) -> bool {
        fields.iter().all(|field| {
            field.members.len() == 2
                && field.members.iter().zip(&self.sources).all(|(member, w)| {
                    member
                        .prepared_w
                        .as_ref()
                        .is_some_and(|m| Arc::ptr_eq(m, w))
                })
        })
    }
}

/// Allocate the only sampling scratch: one #171 query lane per particle slot.
/// # Errors
/// Rejects an empty batch and sizes beyond the device limits.
pub(crate) fn transport_query_lanes(
    ctx: &GpuContext,
    capacity: u32,
) -> Result<wgpu::Buffer, MeteorologyCompositionError> {
    storage(
        ctx,
        u64::from(capacity) * QUERY_LANE_WORDS,
        "transport query lanes",
    )
}

/// Sampling resources of one timestep. Both Petterssen stages use them in turn.
pub(crate) struct SharedWindStep<'a> {
    /// #171 query lanes; the producer of each stage overwrites all of them.
    queries: &'a wgpu::Buffer,
    /// Status words of the run: six regions of `capacity + 1` words, `stage * 3 + component`, then
    /// the corrector word and the completion counters.
    status: &'a wgpu::Buffer,
    /// Six regions of `capacity` words, `stage * 3 + component`.
    winds: &'a wgpu::Buffer,
    capacity: u32,
    active_count: u32,
}

impl<'a> SharedWindStep<'a> {
    /// Bind the buffers of the caller, each with `capacity` lanes.
    pub(crate) fn new(
        [capacity, active_count]: [u32; 2],
        queries: &'a wgpu::Buffer,
        status: &'a wgpu::Buffer,
        winds: &'a wgpu::Buffer,
    ) -> Self {
        Self {
            queries,
            status,
            winds,
            capacity,
            active_count,
        }
    }
}

/// Checked inputs of one sample of the complete vector.
struct BoundSample<'a> {
    /// Bindings 0 to 10 of the sampler.
    buffers: Vec<&'a wgpu::Buffer>,
    /// Binding 11.
    params: wgpu::Buffer,
    analyses: Vec<usize>,
    bracket: TemporalBracket,
    grid: [u32; 2],
}

/// Check the vector, its verdict and the time, and bind the buffers of `step`.
fn bind_sample<'a>(
    ctx: &GpuContext,
    fields: &'a [CanonicalGpuField<'_>; 3],
    qualification: &'a SharedWindQualification,
    time: MeteorologyTimeSelection,
    stage: u32,
    step: &SharedWindStep<'a>,
) -> Result<BoundSample<'a>, MeteorologyCompositionError> {
    let invalid = || MeteorologyCompositionError::Incompatible("transport wind vector");
    if fields.iter().map(|f| f.field_id).ne(COMPONENTS) || !qualification.belongs_to(fields) {
        return Err(invalid());
    }
    let (analyses, bracket, _, _) = fields[0].select_sources(time)?;
    let bracket = bracket.ok_or_else(invalid)?;
    let [dt1, dt2, dtt] = temporal_blend_weights(&bracket)?;
    let prepared = fields[0].members[analyses[0]]
        .prepared_uv
        .as_ref()
        .ok_or_else(invalid)?;
    let source = prepared.source_identity();
    let dimension = |n: usize| u32::try_from(n).map_err(|_| invalid());
    let grid = [dimension(source.grid.nx)?, dimension(source.grid.ny)?];
    let params = uniform(
        ctx,
        &[
            step.capacity,
            step.active_count,
            grid[0],
            grid[1],
            source.levels,
            stage,
            dt1.to_bits(),
            dt2.to_bits(),
            dtt.to_bits(),
            2 * qualification.columns,
            0,
            0,
        ],
    );
    let mut buffers = vec![step.queries, prepared.target().resident()[0].read_only()];
    for index in &analyses {
        for field in fields {
            buffers.push(
                field.members[*index]
                    .prepared_values()
                    .ok_or_else(invalid)?,
            );
        }
    }
    buffers.extend([&qualification.qualified_columns, step.status, step.winds]);
    Ok(BoundSample {
        buffers,
        params,
        analyses,
        bracket,
        grid,
    })
}

impl SharedWindKernels {
    /// Whether the adapter can bind the complete vector in one stage.
    pub(crate) fn supported(ctx: &GpuContext) -> bool {
        ctx.device.limits().max_storage_buffers_per_shader_stage >= SAMPLE_STORAGE_BUFFERS
    }

    /// Build the pipelines. The caller owns the device error scopes.
    pub(crate) fn new(ctx: &GpuContext) -> Self {
        Self {
            producer: QueryPass::new(
                ctx,
                "particle query producer",
                concat!(
                    include_str!("../../shaders/pass_completion.wgsl"),
                    include_str!("../../shaders/transport_particle_query.wgsl")
                ),
                &[true, false, false],
            ),
            qualification: qualification_pass(ctx),
            sample: sample_pass(ctx, COMPLETION_SHADER),
            cell_order: None,
        }
    }

    /// Visit the slots in the order of their grid cells, for `capacity` slots on `grid` (#618).
    /// The caller owns the device error scopes.
    /// # Errors
    /// Rejects an adapter without the bindings of the sampler and sizes beyond the device limits.
    pub(crate) fn order_by_cell(
        self,
        ctx: &GpuContext,
        capacity: u32,
        grid: [u32; 2],
    ) -> Result<Self, MeteorologyCompositionError> {
        Ok(Self {
            cell_order: Some(CellIndexOrder::new(ctx, capacity, grid)?),
            ..self
        })
    }

    #[cfg(test)]
    pub(crate) fn test_cell_order(&self) -> Option<&CellIndexOrder> {
        self.cell_order.as_ref()
    }

    /// Scan every column of both prepared analyses, unless the bracket already has its verdict.
    ///
    /// Both stages, all three components and all later steps of the bracket share the verdict.
    /// A failed column outside every stencil still rejects.
    pub(crate) fn encode_qualification(
        &self,
        ctx: &GpuContext,
        qualification: &SharedWindQualification,
        encoder: &mut wgpu::CommandEncoder,
    ) {
        qualification.encode(ctx, &self.qualification, encoder);
    }

    /// Copy the split particle positions into the query lanes of the first stage.
    pub(crate) fn encode_particle_queries(
        &self,
        ctx: &GpuContext,
        particles: &ParticleBuffers,
        step: &SharedWindStep<'_>,
        encoder: &mut wgpu::CommandEncoder,
    ) {
        self.producer.encode(
            ctx,
            &[
                &particles.particle_buffer,
                step.queries,
                step.status,
                &uniform(ctx, &[step.capacity, step.active_count, 0, 0]),
            ],
            CountedPass::ParticleQuery.invocations(step.capacity),
            encoder,
        );
    }

    /// Sample the complete vector at the current query lanes and write its three regions.
    ///
    /// `fields` is a vector that `SharedHeightTransportBoundary::new` accepted: one target,
    /// one grid and the same two analyses for every component. With a cell index order, the first
    /// stage builds it from the current query lanes and the second one reuses it.
    /// # Errors
    /// Rejects an unprepared vector, the verdict of another vector, a time outside the bracket and
    /// a cell index order for another population or grid, before encoding.
    #[allow(clippy::too_many_arguments)]
    pub(crate) fn encode_sample(
        &self,
        ctx: &GpuContext,
        fields: &[CanonicalGpuField<'_>; 3],
        qualification: &SharedWindQualification,
        time: MeteorologyTimeSelection,
        stage: u32,
        step: &SharedWindStep<'_>,
        encoder: &mut wgpu::CommandEncoder,
    ) -> Result<[ResidentSampleMetadata; 3], MeteorologyCompositionError> {
        let sample = bind_sample(ctx, fields, qualification, time, stage, step)?;
        let mut buffers = sample.buffers;
        buffers.push(&sample.params);
        if let Some(order) = &self.cell_order {
            if !order.belongs_to(ctx, step.capacity, sample.grid) {
                return Err(MeteorologyCompositionError::Incompatible(
                    "cell index order of another population or grid",
                ));
            }
        }
        let counted = if stage == 0 {
            CountedPass::FirstSample
        } else {
            CountedPass::SecondSample
        };
        let invocations = counted.invocations(step.capacity);
        if let Some(order) = &self.cell_order {
            if stage == 0 {
                order.encode_rebuild(ctx, step.queries, encoder);
            }
            order.encode_sample(ctx, &buffers, invocations, encoder);
        } else {
            self.sample.encode(ctx, &buffers, invocations, encoder);
        }

        let metadata = |field: &CanonicalGpuField<'_>| {
            field.resident_metadata(
                [step.capacity, step.active_count],
                &sample.analyses,
                Some(&sample.bracket),
                time,
            )
        };
        Ok([
            metadata(&fields[0])?,
            metadata(&fields[1])?,
            metadata(&fields[2])?,
        ])
    }
}

#[cfg(test)]
#[path = "shared_wind_tests.rs"]
mod tests;
