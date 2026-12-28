//! Cell index order of the transport sampler (#618), selected by the run.
//!
//! Particles in one grid cell read the same wind columns. In this order neighbouring invocations of
//! the sampler work on the same cell. The order is a permutation of all slots. No particle moves:
//! the sampler reads and publishes by the original slot, so results, identities, statuses,
//! retirement and ledger are those of the direct order.
//!
//! Each step rebuilds the order from the queries of the predictor, and the corrector reuses it. The
//! three passes and both samples share the encoder of the step. #589 measured the strategy
//! (`docs/benchmarks/wind-sampling-589.md`), `docs/resident-advection.md` owns the contract.
//!
//! *Failures and proof of execution:* the kernels count the lanes that passed the histogram and the
//! scatter. The indexed sampler raises the fatal words of its stage if one of them is missing.

use super::{storage, uniform, GpuContext, MeteorologyCompositionError, QueryPass};
use crate::gpu::dispatch_1d;
use std::sync::Arc;

/// Buckets for slots without a wind stencil, `INACTIVE_BUCKETS` in `cell_index_key.wgsl`.
const INACTIVE_BUCKETS: u64 = 256;
/// Lanes that the histogram counted and that the scatter wrote, behind the buckets and the slots.
const PROOF_WORDS: u64 = 2;
const WORD: u64 = 4;
/// Uniform words of the three passes.
const CONTROL_WORDS: u64 = 4;
/// Bindings of `shared_height_wind_sample.wgsl` before its uniform, and whether they are read only.
const SAMPLE_READ_ONLY: [bool; 11] = [
    true, true, true, true, true, true, true, true, true, false, false,
];
/// Storage bindings of the indexed sampler: those of the direct one and the order.
pub(crate) const INDEXED_SAMPLE_STORAGE_BUFFERS: u32 = 12;

/// Requested device bytes of one order. The cohort plan uses the same values.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) struct CellIndexOrderBytes {
    /// Slot numbers in the order of the cells.
    pub(crate) slot_order: u64,
    /// Counts of the buckets, then their cursors.
    pub(crate) cursors: u64,
    /// Uniform parameters.
    pub(crate) control: u64,
}

impl CellIndexOrderBytes {
    /// Sizes for `capacity` slots on `columns` grid columns, or `None` if they overflow.
    pub(crate) fn of(capacity: u64, columns: u64) -> Option<Self> {
        let bytes = |words: u64| words.checked_add(PROOF_WORDS)?.checked_mul(WORD);
        Some(Self {
            slot_order: bytes(capacity)?,
            cursors: bytes(columns.checked_add(INACTIVE_BUCKETS)?)?,
            control: CONTROL_WORDS * WORD,
        })
    }
}

/// Kernels and buffers of the order for one driver, from its construction to the end of the run.
pub(crate) struct CellIndexOrder {
    histogram: QueryPass,
    prefix: QueryPass,
    scatter: QueryPass,
    sample_layout: wgpu::BindGroupLayout,
    sample: wgpu::ComputePipeline,
    cursors: wgpu::Buffer,
    slot_order: wgpu::Buffer,
    params: wgpu::Buffer,
    capacity: u32,
    grid: [u32; 2],
    owner_context: Arc<()>,
}

impl CellIndexOrder {
    /// Build the kernels and allocate the order. The caller owns the device error scopes.
    /// # Errors
    /// Rejects an adapter without the bindings of the sampler and sizes beyond the device limits.
    pub(super) fn new(
        ctx: &GpuContext,
        capacity: u32,
        [nx, ny]: [u32; 2],
    ) -> Result<Self, MeteorologyCompositionError> {
        if ctx.device.limits().max_storage_buffers_per_shader_stage < INDEXED_SAMPLE_STORAGE_BUFFERS
        {
            return Err(MeteorologyCompositionError::Unsupported(
                "the cell index order needs 12 storage buffers per shader stage",
            ));
        }
        let overflow = || MeteorologyCompositionError::Incompatible("cell index order size");
        let columns = u64::from(nx) * u64::from(ny);
        let bytes = CellIndexOrderBytes::of(capacity.into(), columns)
            .filter(|_| capacity > 0 && columns > 0)
            .ok_or_else(overflow)?;
        let buckets = u32::try_from(columns + INACTIVE_BUCKETS).map_err(|_| overflow())?;
        let (sample_layout, sample) = indexed_sample(ctx);
        Ok(Self {
            histogram: QueryPass::new(
                ctx,
                "cell index histogram",
                concat!(
                    include_str!("../../shaders/cell_index_key.wgsl"),
                    include_str!("../../shaders/cell_index_histogram.wgsl")
                ),
                &[true, false],
            ),
            prefix: QueryPass::new(
                ctx,
                "cell index prefix sum",
                concat!(
                    include_str!("../../shaders/cell_index_key.wgsl"),
                    include_str!("../../shaders/cell_index_prefix.wgsl")
                ),
                &[false],
            ),
            scatter: QueryPass::new(
                ctx,
                "cell index scatter",
                concat!(
                    include_str!("../../shaders/cell_index_key.wgsl"),
                    include_str!("../../shaders/cell_index_scatter.wgsl")
                ),
                &[true, false, false],
            ),
            sample_layout,
            sample,
            cursors: storage(ctx, bytes.cursors / WORD, "cell index cursors")?,
            slot_order: storage(ctx, bytes.slot_order / WORD, "cell index slot order")?,
            params: uniform(ctx, &[capacity, nx, ny, buckets]),
            capacity,
            grid: [nx, ny],
            owner_context: Arc::clone(&ctx.identity),
        })
    }

    /// Whether the order can serve this population on this grid.
    pub(super) fn belongs_to(&self, ctx: &GpuContext, capacity: u32, grid: [u32; 2]) -> bool {
        Arc::ptr_eq(&self.owner_context, &ctx.identity)
            && (self.capacity, self.grid) == (capacity, grid)
    }

    /// Order all slots by the cells of the current queries.
    pub(super) fn encode_rebuild(
        &self,
        ctx: &GpuContext,
        queries: &wgpu::Buffer,
        encoder: &mut wgpu::CommandEncoder,
    ) {
        encoder.clear_buffer(&self.cursors, 0, None);
        self.histogram.encode(
            ctx,
            &[queries, &self.cursors, &self.params],
            OrderPass::Histogram.invocations(self.capacity),
            encoder,
        );
        self.prefix.encode(
            ctx,
            &[&self.cursors, &self.params],
            OrderPass::Prefix.invocations(1),
            encoder,
        );
        self.scatter.encode(
            ctx,
            &[queries, &self.cursors, &self.slot_order, &self.params],
            OrderPass::Scatter.invocations(self.capacity),
            encoder,
        );
        // The sampler has no binding left for the cursors.
        let proof = PROOF_WORDS * WORD;
        encoder.copy_buffer_to_buffer(
            &self.cursors,
            self.cursors.size() - proof,
            &self.slot_order,
            self.slot_order.size() - proof,
            proof,
        );
    }

    /// Sample with the bindings of the direct sampler, in the order of the latest rebuild.
    pub(super) fn encode_sample(
        &self,
        ctx: &GpuContext,
        buffers: &[&wgpu::Buffer],
        invocations: u32,
        encoder: &mut wgpu::CommandEncoder,
    ) {
        let entries: Vec<_> = (0..)
            .zip(buffers.iter().copied().chain([&self.slot_order]))
            .map(|(binding, buffer)| wgpu::BindGroupEntry {
                binding,
                resource: buffer.as_entire_binding(),
            })
            .collect();
        let group = ctx.device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("indexed wind sample"),
            layout: &self.sample_layout,
            entries: &entries,
        });
        let mut pass = encoder.begin_compute_pass(&wgpu::ComputePassDescriptor {
            label: Some("indexed wind sample"),
            timestamp_writes: None,
        });
        pass.set_pipeline(&self.sample);
        pass.set_bind_group(0, &group, &[]);
        dispatch_1d(&mut pass, invocations, 64);
    }

    /// The slots in their order, then the two proof words.
    #[cfg(test)]
    pub(crate) fn test_slot_order(&self) -> &wgpu::Buffer {
        &self.slot_order
    }

    /// Requested bytes of slot order, cursors and control.
    #[cfg(test)]
    pub(crate) fn test_bytes(&self) -> CellIndexOrderBytes {
        CellIndexOrderBytes {
            slot_order: self.slot_order.size(),
            cursors: self.cursors.size(),
            control: self.params.size(),
        }
    }
}

/// The module of the direct sampler with the entry point of the order. The sample exists once.
fn indexed_sample(ctx: &GpuContext) -> (wgpu::BindGroupLayout, wgpu::ComputePipeline) {
    let label = "shared-height wind sample in cell index order";
    let storage = |read_only| wgpu::BufferBindingType::Storage { read_only };
    let bindings = SAMPLE_READ_ONLY.map(storage).into_iter();
    let entries: Vec<_> = (0..)
        .zip(bindings.chain([wgpu::BufferBindingType::Uniform, storage(true)]))
        .map(|(binding, ty)| wgpu::BindGroupLayoutEntry {
            binding,
            visibility: wgpu::ShaderStages::COMPUTE,
            ty: wgpu::BindingType::Buffer {
                ty,
                has_dynamic_offset: false,
                min_binding_size: None,
            },
            count: None,
        })
        .collect();
    let layout = ctx
        .device
        .create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
            label: Some(label),
            entries: &entries,
        });
    let shader = ctx.load_shader(
        label,
        concat!(
            include_str!("../../shaders/pass_completion.wgsl"),
            include_str!("../../shaders/shared_height_wind_sample.wgsl"),
            include_str!("../../shaders/shared_height_wind_sample_indexed.wgsl")
        ),
    );
    let pipeline = ctx.create_compute_pipeline_with_options(
        label,
        &shader,
        "indexed_main",
        &[&layout],
        wgpu::PipelineCompilationOptions::default(),
    );
    (layout, pipeline)
}

/// Passes that build the order.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum OrderPass {
    Histogram,
    Prefix,
    Scatter,
}

impl OrderPass {
    /// Invocations to dispatch: `count`, unless a test injects a missing part.
    #[cfg_attr(not(test), allow(clippy::unused_self))]
    fn invocations(self, count: u32) -> u32 {
        #[cfg(test)]
        if let Some((_, missing)) = TEST_MISSING_ORDER_WORK.get().filter(|f| f.0 == self) {
            use crate::gpu::advection_resident::MissingWork;
            TEST_MISSING_ORDER_WORK.set(None);
            return match missing {
                MissingWork::Pass => 0,
                MissingWork::Workgroup => (count.div_ceil(64) - 1) * 64,
            };
        }
        count
    }
}

#[cfg(test)]
thread_local! {
    /// The next dispatch of this pass does not run, or runs with one workgroup less.
    pub(crate) static TEST_MISSING_ORDER_WORK: std::cell::Cell<Option<(OrderPass, crate::gpu::advection_resident::MissingWork)>> = const { std::cell::Cell::new(None) };
}
