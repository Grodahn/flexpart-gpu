//! GPU-resident native-center U/V preparation, scoped to issue #184.
//! Ports pinned FLEXPART 11.1 `verttransform_mod.f90:296-353,487-623` (eta=no),
//! using the existing #30 `verttransform_ecmwf_heights` geometry unchanged.
//!
//! Native #29/#30 data remain unchanged. The run target retains its initial source;
//! each prepared member retains both source and target until the final consumer.
//! Only a preparation reads the native upload. `PreparedSharedHeightW::release_native_uploads`
//! ends its life after the device has completed U, V and W (#542). The identities stay.
//! Encoding never submits, polls or downloads. Consumers must bind both statuses
//! and accept values only when target and every required column have status 2.
//! Pending=0/1, invalid=3, nonfinite result=4 are failures, never usable outputs.

use super::{
    buffers::{download_buffer_typed, GpuBufferError},
    meteorology::{validate_runtime_binding, MeteorologyCompositionError},
    vertical::{physical_model_column_from_runtime, sha256_hex, vertical_geometry_identity},
    GpuContext,
};
use crate::meteorology::{
    vertical::{VerticalRuntimeView, VerticalTransformProvenance},
    Field, FieldId, FieldTime, HorizontalGrid, HorizontalStaggering, Requirements, Snapshot,
    SnapshotSource, TemporalKind, VerticalOrdering,
};
use bytemuck::{Pod, Zeroable};
use serde::Serialize;
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc, PoisonError, RwLock,
};
use wgpu::util::DeviceExt;

/// Exact shader source retained for scientific execution hashes.
pub const SHARED_HEIGHT_SHADER: &str = include_str!("../shaders/shared_height_uv.wgsl");
const INITIAL_SELECTION_PRESSURE_PA: f32 = 100_000.0;
type Error = MeteorologyCompositionError;
fn invalid(message: &'static str) -> Error {
    Error::Incompatible(message)
}

/// Explicit initializer choices; #118/#272 cover the regional mother route.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SharedHeightInitialization {
    /// First load, regional mother grid, no restart or nests.
    RegionalMother,
    /// Requires a separately proved persisted-height contract.
    Restart,
    /// Requires a separately proved nested initializer.
    Nested,
    /// Requires a separately proved global/polar initializer.
    GlobalOrPolar,
}

/// Immutable source identity binding canonical fields to #30 geometry and time.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct SharedHeightSourceIdentity {
    /// Opaque run-local identity of the existing `GpuContext` token, retained by the source.
    pub device_context_identity: String,
    /// Complete immutable #29 snapshot hash, including field values and time.
    pub snapshot_sha256: String,
    /// Existing #30 geometry hash; no reconstruction is performed here.
    pub geometry_identity: String,
    /// Exact #30 transformation lineage.
    pub geometry_provenance: VerticalTransformProvenance,
    /// Instantaneous U/V source time.
    pub time: FieldTime,
    /// Native grid including origin and spacing.
    pub grid: HorizontalGrid,
    /// Native count including artificial ground.
    pub levels: u32,
    /// Hash of explicitly uploaded [height,U,V,ps] f32 lanes.
    pub input_sha256: String,
}

/// Native lanes of one analysis, which only its preparation reads (#542).
///
/// The slot is empty after the release. A preparation that is already encoded keeps the buffer
/// through its bind group, so a release never takes data away from recorded work.
pub(crate) struct NativeUpload {
    name: &'static str,
    buffer: RwLock<Option<wgpu::Buffer>>,
}
impl NativeUpload {
    pub(crate) fn new(ctx: &GpuContext, name: &'static str, contents: &[u8]) -> Self {
        let buffer = ctx
            .device
            .create_buffer_init(&wgpu::util::BufferInitDescriptor {
                label: Some(name),
                contents,
                usage: wgpu::BufferUsages::STORAGE,
            });
        Self {
            name,
            buffer: RwLock::new(Some(buffer)),
        }
    }
    /// Handle for the read-only binding of a preparation. A released upload is an error.
    pub(crate) fn lend(&self) -> Result<wgpu::Buffer, Error> {
        let slot = self.buffer.read().unwrap_or_else(PoisonError::into_inner);
        slot.clone().ok_or(Error::NativeUploadReleased(self.name))
    }
    /// Give up the buffer. The caller has proven that its preparation is complete.
    pub(crate) fn release(&self) {
        *self.buffer.write().unwrap_or_else(PoisonError::into_inner) = None;
    }
}

/// Immutable explicit H2D source owner. Clone shares buffers, never overwrites a member.
#[derive(Clone)]
pub struct SharedHeightSource(Arc<Source>);
struct Source {
    context: Arc<()>,
    columns: u32,
    identity: SharedHeightSourceIdentity,
    coordinate_sha256: String,
    native: NativeUpload,
    initial_heights: Vec<f32>,
    initial_pressure_pa: f32,
}

/// Run-lifetime target provenance, available before the device executes.
/// The established #118 first-cell expectation is available immediately. Other
/// selections have device-only coordinates and heights until final diagnostics.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct SharedHeightTargetIdentity {
    /// Initial mother member, including geometry and time identity.
    pub initial_source: SharedHeightSourceIdentity,
    /// Exact accepted selection rule.
    pub selection_rule: String,
    /// Legacy first-cell expectation. See the target status buffer for device selection.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub selected_xy: Option<[u32; 2]>,
    /// Expected #118 f32 AGL bytes, ground first, when the first cell qualifies.
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub height_m_agl: Vec<f32>,
    /// SHA-256 of the legacy expected bytes, when known before device execution.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub height_sha256: Option<String>,
    /// Complete target provenance identity, including source and selection.
    pub identity_sha256: String,
}

/// Output buffer of one preparation, which knows whether other code can write to it (#476).
///
/// The library writes it once, when it encodes the preparation, and binds it read-only afterwards.
/// `STORAGE | COPY_SRC` rejects queue writes, copies into it and mapping. The public accessors
/// lend the raw handle, though, and a caller could bind that to a kernel that writes. A buffer that
/// was lent once is therefore never treated as immutable again.
pub(crate) struct PreparedBuffer {
    buffer: wgpu::Buffer,
    lent: AtomicBool,
}
impl PreparedBuffer {
    pub(crate) fn new(buffer: wgpu::Buffer) -> Self {
        Self {
            buffer,
            lent: AtomicBool::new(false),
        }
    }
    /// Handle for a read-only binding or readback inside the library.
    pub(crate) fn read_only(&self) -> &wgpu::Buffer {
        &self.buffer
    }
    /// Raw handle for a caller whose use of it cannot be checked.
    pub(crate) fn lend(&self) -> &wgpu::Buffer {
        self.lent.store(true, Ordering::Relaxed);
        &self.buffer
    }
    /// Whether only the preparation can have written this buffer.
    pub(crate) fn is_immutable(&self) -> bool {
        !self.lent.load(Ordering::Relaxed)
    }
    /// Explicit D2H of the complete buffer.
    pub(crate) async fn read<T: Pod>(
        &self,
        ctx: &GpuContext,
        label: &'static str,
    ) -> Result<Vec<T>, GpuBufferError> {
        let count = usize::try_from(self.buffer.size()).unwrap_or(usize::MAX) / size_of::<T>();
        download_buffer_typed(ctx, &self.buffer, count, label).await
    }
}

/// Shared GPU target. Its initializer is encoded exactly once by the private constructor.
#[derive(Clone)]
pub struct SharedHeightTarget(Arc<Target>);
struct Target {
    source: SharedHeightSource,
    identity: SharedHeightTargetIdentity,
    heights: PreparedBuffer,
    status: PreparedBuffer,
}

/// Immutable U/V scalar resources in x-fastest [target-level,y,x] order, m/s.
/// Retain this owner through the last submitted consumer; status gates all values.
pub struct PreparedSharedHeightUv {
    source: SharedHeightSource,
    target: SharedHeightTarget,
    u: PreparedBuffer,
    v: PreparedBuffer,
    status: PreparedBuffer,
}

/// Typed physical/storage contract lent with each immutable prepared member.
#[derive(Debug, Serialize)]
pub struct PreparedSharedHeightMetadata<'a> {
    /// Independent U/V scalar fields, in this order.
    pub fields: [FieldId; 2],
    /// Both fields represent velocity in metres per second.
    pub unit: crate::meteorology::Unit,
    /// Preserved eastward/northward signs.
    pub signs: [crate::meteorology::SignConvention; 2],
    /// Accepted cell-center horizontal layout.
    pub horizontal_staggering: HorizontalStaggering,
    /// Centers on the common grid, including artificial ground.
    pub vertical_staggering: crate::meteorology::VerticalStaggering,
    /// Common grid is above local ground, never ASL.
    pub height_reference: crate::meteorology::VerticalReference,
    /// Exact scalar field indexing contract.
    pub storage_layout: &'static str,
    /// Immutable canonical member and its context token.
    pub source: &'a SharedHeightSourceIdentity,
    /// Initial source, selected column, bytes/hash and run-target identity.
    pub target: &'a SharedHeightTargetIdentity,
}

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
struct Parameters {
    columns: u32,
    levels: u32,
    initialize: u32,
    padding: u32,
}

/// Persistent pipeline under the existing `GpuContext`; no separate runtime or submission.
pub struct SharedHeightPreparer {
    context: Arc<()>,
    pipeline: wgpu::ComputePipeline,
    layout: wgpu::BindGroupLayout,
    parameters: wgpu::BindGroupLayout,
    empty: wgpu::BindGroup,
}

/// Check finite dimensions, WGSL index arithmetic, binding and dispatch limits before allocation.
/// # Errors
/// Unsupported sizes/limits are explicit failures without a CPU fallback.
pub fn validate_shared_height_limits(
    limits: &wgpu::Limits,
    columns: u32,
    levels: u32,
) -> Result<(), Error> {
    let words = columns
        .checked_mul(levels)
        .ok_or_else(|| invalid("shared-height index overflow"))?;
    if columns == 0
        || levels < 3
        || columns.div_ceil(64) > limits.max_compute_workgroups_per_dimension
        || limits.max_storage_buffers_per_shader_stage < 6
        || limits.max_bind_groups < 3
        || limits.max_bindings_per_bind_group < 6
        || limits.max_compute_workgroup_size_x < 64
        || limits.max_compute_invocations_per_workgroup < 64
        || limits.max_uniform_buffer_binding_size < 16
        || u64::from(words) * 16
            > limits
                .max_buffer_size
                .min(u64::from(limits.max_storage_buffer_binding_size))
    {
        return Err(invalid(
            "shared-height dimensions or bindings exceed device limits",
        ));
    }
    Ok(())
}

fn storage(ctx: &GpuContext, bytes: u64, label: &str) -> wgpu::Buffer {
    ctx.device.create_buffer(&wgpu::BufferDescriptor {
        label: Some(label),
        size: bytes,
        usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_SRC,
        mapped_at_creation: false,
    })
}
fn field(snapshot: &Snapshot, id: FieldId) -> Result<&Field, Error> {
    snapshot
        .fields
        .iter()
        .find(|f| f.id == id)
        .ok_or(Error::Missing("shared-height field"))
}

fn validate_source_fields(snapshot: &Snapshot, time: &FieldTime) -> Result<(), Error> {
    for id in [
        FieldId::WindU,
        FieldId::WindV,
        FieldId::WindU10m,
        FieldId::WindV10m,
        FieldId::SurfacePressure,
    ] {
        let f = field(snapshot, id)?;
        if f.horizontal_staggering != HorizontalStaggering::CellCenter
            || &f.time != time
            || f.time.kind != TemporalKind::Instantaneous
        {
            return Err(invalid("shared-height staggering or source time"));
        }
    }
    Ok(())
}

/// Physical bottom-to-top [height AGL m, U m/s, V m/s, surface pressure Pa] lanes, x fastest.
/// The first plane is the artificial ground with the 10 m winds.
///
/// Sources and lanes are walked plane by plane in storage order (#571). Every column must have a
/// positive finite surface pressure, finite winds and finite heights that rise from the ground.
pub(super) fn native_center_lanes(
    runtime: VerticalRuntimeView<'_>,
    u: &[f32],
    v: &[f32],
    [u10, v10, pressure]: [&Field; 3],
) -> Result<Vec<[f32; 4]>, Error> {
    let (nx, ny, nz) = runtime.dimensions();
    let columns = nx * ny;
    let pressure = &pressure.values;
    if [&u10.values, &v10.values, pressure].map(Vec::len) != [columns; 3] {
        return Err(invalid("shared-height surface shape"));
    }
    if [u.len(), v.len()] != [columns * nz; 2] {
        return Err(first_rejected_column(runtime, u, v, pressure));
    }
    let mut accepted = pressure.iter().all(|ps| ps.is_finite() && *ps > 0.0);
    let mut lanes = vec![[0.0_f32; 4]; columns * (nz + 1)];
    for (column, lane) in lanes[..columns].iter_mut().enumerate() {
        *lane = [
            0.0,
            u10.values[column],
            v10.values[column],
            pressure[column],
        ];
    }
    for physical in 0..nz {
        let canonical = match runtime.provenance().source_vertical_ordering {
            VerticalOrdering::Increasing => nz - 1 - physical,
            VerticalOrdering::Decreasing => physical,
        };
        let stored = canonical * columns..(canonical + 1) * columns;
        let heights = runtime.level_heights_agl_m(canonical)?;
        let (us, vs) = (&u[stored.clone()], &v[stored]);
        let (below, above) = lanes[physical * columns..].split_at_mut(columns);
        for (column, lane) in above[..columns].iter_mut().enumerate() {
            let [height, u, v] = [heights[column], us[column], vs[column]];
            accepted &= height.is_finite() && height > below[column][0];
            accepted &= u.is_finite() && v.is_finite();
            *lane = [height, u, v, pressure[column]];
        }
    }
    if accepted {
        Ok(lanes)
    } else {
        Err(first_rejected_column(runtime, u, v, pressure))
    }
}

/// Name the first failed check in column order. Runs only for data that are already rejected.
fn first_rejected_column(
    runtime: VerticalRuntimeView<'_>,
    u: &[f32],
    v: &[f32],
    pressure: &[f32],
) -> Error {
    let (nx, ny, _) = runtime.dimensions();
    let check = |x: usize, y: usize| -> Result<(), Error> {
        let ps = pressure[x + nx * y];
        if !ps.is_finite() || ps <= 0.0 {
            return Err(invalid("invalid shared-height surface pressure"));
        }
        let (heights, _) = physical_model_column_from_runtime(runtime, FieldId::WindU, u, x, y)?;
        physical_model_column_from_runtime(runtime, FieldId::WindV, v, x, y)?;
        if heights[0] <= 0.0 {
            return Err(invalid(
                "real native levels must lie above artificial ground",
            ));
        }
        Ok(())
    };
    (0..ny)
        .flat_map(|y| (0..nx).map(move |x| (x, y)))
        .find_map(|(x, y)| check(x, y).err())
        .unwrap_or_else(|| invalid("shared-height native lanes"))
}

impl SharedHeightSource {
    /// Validate immutable canonical U/V, required U10/V10/pressure and matching #30 geometry,
    /// then explicitly upload native lanes. Adds only artificial zero, never derives heights.
    /// The geometry must name the identity of these data. Plain data are hashed for this check.
    /// # Errors
    /// Rejects missing/nonfinite fields, staggering, time, geometry, pressure and size errors.
    #[allow(clippy::needless_pass_by_value)] // every source is a reference
    pub fn upload<'a>(
        ctx: &GpuContext,
        source: impl SnapshotSource<'a>,
        runtime: VerticalRuntimeView<'_>,
    ) -> Result<Self, Error> {
        let snapshot = source.snapshot();
        source.require_valid(&Requirements {
            required_fields: [
                FieldId::WindU,
                FieldId::WindV,
                FieldId::WindU10m,
                FieldId::WindV10m,
                FieldId::SurfacePressure,
            ]
            .into_iter()
            .collect(),
        })?;
        let bound = source.bind()?;
        let u = field(snapshot, FieldId::WindU)?;
        let v = field(snapshot, FieldId::WindV)?;
        validate_runtime_binding(snapshot, u, runtime, bound.sha256())?;
        let grid = &snapshot.horizontal_grid;
        let (nx, ny, nz) = runtime.dimensions();
        let columns = u32::try_from(
            nx.checked_mul(ny)
                .ok_or_else(|| invalid("column overflow"))?,
        )
        .map_err(|_| invalid("column overflow"))?;
        let levels = u32::try_from(nz.checked_add(1).ok_or_else(|| invalid("level overflow"))?)
            .map_err(|_| invalid("level overflow"))?;
        validate_shared_height_limits(&ctx.device.limits(), columns, levels)?;
        if grid.is_periodic_x()
            || grid.ylat0_deg - grid.dy_deg / 2.0 <= -90.0
            || grid.ylat0_deg
                + (f64::from(u32::try_from(ny).map_err(|_| invalid("y count overflow"))?) - 0.5)
                    * grid.dy_deg
                >= 90.0
        {
            return Err(Error::Unsupported("shared-height global/polar geometry"));
        }
        validate_source_fields(snapshot, &u.time)?;
        let u10 = field(snapshot, FieldId::WindU10m)?;
        let v10 = field(snapshot, FieldId::WindV10m)?;
        let pressure = field(snapshot, FieldId::SurfacePressure)?;
        let lanes = native_center_lanes(runtime, &u.values, &v.values, [u10, v10, pressure])?;
        let first_column = lanes.iter().step_by(columns as usize);
        let initial_heights = first_column.map(|lane| lane[0]).collect();
        let bytes = bytemuck::cast_slice(&lanes);
        let identity = SharedHeightSourceIdentity {
            device_context_identity: sha256_hex(
                format!("{:p}", Arc::as_ptr(&ctx.identity)).as_bytes(),
            ),
            snapshot_sha256: bound.sha256().to_string(),
            geometry_identity: vertical_geometry_identity(runtime),
            geometry_provenance: runtime.provenance().clone(),
            time: u.time.clone(),
            grid: grid.clone(),
            levels,
            input_sha256: sha256_hex(bytes),
        };
        Ok(Self(Arc::new(Source {
            context: Arc::clone(&ctx.identity),
            columns,
            identity,
            coordinate_sha256: sha256_hex(&serde_json::to_vec(&snapshot.vertical_coordinate)?),
            native: NativeUpload::new(ctx, "shared-height explicit native upload", bytes),
            initial_heights,
            initial_pressure_pa: pressure.values[0],
        })))
    }

    /// Borrow exact source provenance without allowing metadata mutation.
    #[must_use]
    pub fn identity(&self) -> &SharedHeightSourceIdentity {
        &self.0.identity
    }
}

impl SharedHeightTarget {
    /// Borrow run-lifetime provenance; expected bytes are verified against GPU output.
    #[must_use]
    pub fn identity(&self) -> &SharedHeightTargetIdentity {
        &self.0.identity
    }
    /// Lend device heights for status-aware consumers and explicit validation readback.
    #[must_use]
    pub fn heights(&self) -> &wgpu::Buffer {
        self.0.heights.lend()
    }
    /// Target heights and status for library kernels that bind them read-only.
    pub(crate) fn resident(&self) -> [&PreparedBuffer; 2] {
        [&self.0.heights, &self.0.status]
    }
    /// Explicit readback of the target heights \[m AGL\]. It keeps the target immutable.
    /// # Errors
    /// Surfaces device and mapping errors.
    pub async fn read_heights(&self, ctx: &GpuContext) -> Result<Vec<f32>, GpuBufferError> {
        self.0.heights.read(ctx, "target heights").await
    }
    /// Explicit readback of the two target status words. It keeps the target immutable.
    /// # Errors
    /// Surfaces device and mapping errors.
    pub async fn read_status(&self, ctx: &GpuContext) -> Result<Vec<u32>, GpuBufferError> {
        self.0.status.read(ctx, "target status").await
    }
    /// Target status: consumers require word zero == 2 before using any prepared value.
    /// Word one records the selected x-fastest column index on success. Status 3
    /// rejects an invalid or unmatched initializer without selecting a fallback.
    #[must_use]
    pub fn status(&self) -> &wgpu::Buffer {
        self.0.status.lend()
    }
}

impl SharedHeightPreparer {
    /// Create a scoped, fallible pipeline on the configured device.
    /// # Errors
    /// Unsupported limits or wgpu validation/OOM/internal errors fail initialization.
    pub async fn new(ctx: &GpuContext) -> Result<Self, Error> {
        validate_shared_height_limits(&ctx.device.limits(), 1, 3)?;
        for filter in [
            wgpu::ErrorFilter::OutOfMemory,
            wgpu::ErrorFilter::Internal,
            wgpu::ErrorFilter::Validation,
        ] {
            ctx.device.push_error_scope(filter);
        }
        let entries: Vec<_> = (0..6)
            .map(|binding| wgpu::BindGroupLayoutEntry {
                binding,
                visibility: wgpu::ShaderStages::COMPUTE,
                ty: wgpu::BindingType::Buffer {
                    ty: wgpu::BufferBindingType::Storage {
                        read_only: binding == 0,
                    },
                    has_dynamic_offset: false,
                    min_binding_size: None,
                },
                count: None,
            })
            .collect();
        let layout = ctx
            .device
            .create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
                label: Some("shared-height resources"),
                entries: &entries,
            });
        let parameters = ctx
            .device
            .create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
                label: Some("shared-height parameters"),
                entries: &[wgpu::BindGroupLayoutEntry {
                    binding: 0,
                    visibility: wgpu::ShaderStages::COMPUTE,
                    ty: wgpu::BindingType::Buffer {
                        ty: wgpu::BufferBindingType::Uniform,
                        has_dynamic_offset: false,
                        min_binding_size: None,
                    },
                    count: None,
                }],
            });
        let empty_layout = ctx
            .device
            .create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
                label: Some("unused shared-height group"),
                entries: &[],
            });
        let empty = ctx.device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: None,
            layout: &empty_layout,
            entries: &[],
        });
        let pipeline_layout = ctx
            .device
            .create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
                label: None,
                bind_group_layouts: &[&layout, &empty_layout, &parameters],
                push_constant_ranges: &[],
            });
        let shader = ctx.load_shader("shared-height U/V", SHARED_HEIGHT_SHADER);
        let pipeline = ctx
            .device
            .create_compute_pipeline(&wgpu::ComputePipelineDescriptor {
                label: Some("shared-height U/V"),
                layout: Some(&pipeline_layout),
                module: &shader,
                entry_point: Some("main"),
                compilation_options: wgpu::PipelineCompilationOptions::default(),
                cache: None,
            });
        let mut failure = None;
        for _ in 0..3 {
            if let Some(error) = ctx.device.pop_error_scope().await {
                failure = Some(error.to_string());
            }
        }
        if let Some(error) = failure {
            return Err(Error::ResidentDevice(error));
        }
        Ok(Self {
            context: Arc::clone(&ctx.identity),
            pipeline,
            layout,
            parameters,
            empty,
        })
    }

    fn check_context(&self, ctx: &GpuContext, source: &SharedHeightSource) -> Result<(), Error> {
        if !Arc::ptr_eq(&self.context, &ctx.identity)
            || !Arc::ptr_eq(&source.0.context, &ctx.identity)
        {
            return Err(invalid("shared-height device ownership"));
        }
        Ok(())
    }

    /// Encode the accepted GPU column selection/copy once. Retain the returned target for the run.
    /// # Errors
    /// Other initializer variants and a released source fail before encoding. A grid without a
    /// qualifying column produces a failed device status.
    pub fn initialize(
        &self,
        ctx: &GpuContext,
        source: &SharedHeightSource,
        mode: SharedHeightInitialization,
        encoder: &mut wgpu::CommandEncoder,
    ) -> Result<SharedHeightTarget, Error> {
        self.check_context(ctx, source)?;
        if mode != SharedHeightInitialization::RegionalMother {
            return Err(Error::Unsupported("shared-height initializer variant"));
        }
        // Preserve the #118 audit metadata for the established first-cell case.
        // No host expectation is used to select or to populate the device target.
        let first_cell_expected = source.0.initial_pressure_pa > INITIAL_SELECTION_PRESSURE_PA;
        let mut identity = SharedHeightTargetIdentity {
            initial_source: source.identity().clone(),
            selection_rule: if first_cell_expected {
                "regional_mother_nonrestart_first_y_then_x_ps_gt_100000_at_0_0_ground_zero"
            } else {
                "regional_mother_nonrestart_first_y_then_x_ps_gt_100000_ground_zero"
            }
            .into(),
            selected_xy: first_cell_expected.then_some([0, 0]),
            height_sha256: first_cell_expected
                .then(|| sha256_hex(bytemuck::cast_slice(&source.0.initial_heights))),
            height_m_agl: if first_cell_expected {
                source.0.initial_heights.clone()
            } else {
                Vec::new()
            },
            identity_sha256: String::new(),
        };
        identity.identity_sha256 = sha256_hex(&serde_json::to_vec(&identity)?);
        let target = SharedHeightTarget(Arc::new(Target {
            source: source.clone(),
            heights: PreparedBuffer::new(storage(
                ctx,
                u64::from(source.identity().levels) * 4,
                "run shared heights",
            )),
            status: PreparedBuffer::new(storage(
                ctx,
                8,
                "run shared height status and selected column",
            )),
            identity,
        }));
        let dummy_u = storage(ctx, 4, "initializer unused U");
        let dummy_v = storage(ctx, 4, "initializer unused V");
        let dummy_status = storage(ctx, 4, "initializer unused member status");
        self.encode(
            ctx,
            source,
            &target,
            [&dummy_u, &dummy_v, &dummy_status],
            true,
            encoder,
        )?;
        Ok(target)
    }

    /// Encode a new immutable member against the retained target in the caller encoder.
    /// Both bracket members can coexist; no target is regenerated or source overwritten.
    /// # Errors
    /// Source/target device, grid, vertical-coordinate or level-count mismatch and a released
    /// source fail closed.
    pub fn prepare(
        &self,
        ctx: &GpuContext,
        source: &SharedHeightSource,
        target: &SharedHeightTarget,
        encoder: &mut wgpu::CommandEncoder,
    ) -> Result<PreparedSharedHeightUv, Error> {
        self.check_context(ctx, source)?;
        self.check_context(ctx, &target.0.source)?;
        if source.identity().grid != target.0.source.identity().grid
            || source.identity().levels != target.0.source.identity().levels
            || source.0.coordinate_sha256 != target.0.source.0.coordinate_sha256
        {
            return Err(invalid("shared-height grid/coordinate/count mismatch"));
        }
        let columns = source.0.columns;
        let bytes = u64::from(columns) * u64::from(source.identity().levels) * 4;
        let prepared = PreparedSharedHeightUv {
            source: source.clone(),
            target: target.clone(),
            u: PreparedBuffer::new(storage(ctx, bytes, "prepared shared U m/s")),
            v: PreparedBuffer::new(storage(ctx, bytes, "prepared shared V m/s")),
            status: PreparedBuffer::new(storage(
                ctx,
                u64::from(columns) * 4,
                "shared U/V column status",
            )),
        };
        self.encode(
            ctx,
            source,
            target,
            [
                prepared.u.read_only(),
                prepared.v.read_only(),
                prepared.status.read_only(),
            ],
            false,
            encoder,
        )?;
        Ok(prepared)
    }

    fn encode(
        &self,
        ctx: &GpuContext,
        source: &SharedHeightSource,
        target: &SharedHeightTarget,
        outputs: [&wgpu::Buffer; 3],
        initialize: bool,
        encoder: &mut wgpu::CommandEncoder,
    ) -> Result<(), Error> {
        let native = source.0.native.lend()?;
        let columns = source.0.columns;
        let params = Parameters {
            columns,
            levels: source.identity().levels,
            initialize: u32::from(initialize),
            padding: 0,
        };
        let uniform = ctx
            .device
            .create_buffer_init(&wgpu::util::BufferInitDescriptor {
                label: Some("shared-height parameters"),
                contents: bytemuck::bytes_of(&params),
                usage: wgpu::BufferUsages::UNIFORM,
            });
        let resources = [
            &native,
            target.0.heights.read_only(),
            target.0.status.read_only(),
            outputs[0],
            outputs[1],
            outputs[2],
        ];
        let entries: Vec<_> = resources
            .iter()
            .zip(0_u32..)
            .map(|(buffer, binding)| wgpu::BindGroupEntry {
                binding,
                resource: buffer.as_entire_binding(),
            })
            .collect();
        let group = ctx.device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: None,
            layout: &self.layout,
            entries: &entries,
        });
        let params_group = ctx.device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: None,
            layout: &self.parameters,
            entries: &[wgpu::BindGroupEntry {
                binding: 0,
                resource: uniform.as_entire_binding(),
            }],
        });
        let mut pass = encoder.begin_compute_pass(&wgpu::ComputePassDescriptor {
            label: Some("shared-height preparation"),
            timestamp_writes: None,
        });
        pass.set_pipeline(&self.pipeline);
        pass.set_bind_group(0, &group, &[]);
        pass.set_bind_group(1, &self.empty, &[]);
        pass.set_bind_group(2, &params_group, &[]);
        pass.dispatch_workgroups(if initialize { 1 } else { columns.div_ceil(64) }, 1, 1);
        Ok(())
    }
}

impl PreparedSharedHeightUv {
    /// Retain exact device ownership when lending immutable prepared fields to queries.
    pub(crate) fn belongs_to(&self, ctx: &GpuContext) -> bool {
        Arc::ptr_eq(&self.source.0.context, &ctx.identity)
    }

    /// Distinguish a retained run target from an independent initializer with equal bytes.
    pub(crate) fn shares_target(&self, other: &Self) -> bool {
        Arc::ptr_eq(&self.target.0, &other.target.0)
    }

    /// Lend the retained native upload for the #188 same-source slope calculation.
    pub(crate) fn source(&self) -> &SharedHeightSource {
        &self.source
    }

    /// Lend native center heights without another geometry upload or reconstruction.
    pub(crate) fn native(&self) -> &NativeUpload {
        &self.source.0.native
    }

    /// Lend explicit physical metadata together with exact source and target provenance.
    #[must_use]
    pub fn metadata(&self) -> PreparedSharedHeightMetadata<'_> {
        PreparedSharedHeightMetadata {
            fields: [FieldId::WindU, FieldId::WindV],
            unit: crate::meteorology::Unit::MeterPerSecond,
            signs: [
                crate::meteorology::SignConvention::PositiveEastward,
                crate::meteorology::SignConvention::PositiveNorthward,
            ],
            horizontal_staggering: HorizontalStaggering::CellCenter,
            vertical_staggering: crate::meteorology::VerticalStaggering::LevelCenter,
            height_reference: crate::meteorology::VerticalReference::AboveGroundLevel,
            storage_layout: "[target-level,y,x]; x fastest",
            source: self.source_identity(),
            target: self.target().identity(),
        }
    }
    /// Check exact reuse across adjacent brackets, including source fields/time/geometry and target owner.
    /// # Errors
    /// Any incompatible source, target or context prevents reuse of this member.
    pub fn require_reuse(
        &self,
        ctx: &GpuContext,
        source: &SharedHeightSource,
        target: &SharedHeightTarget,
    ) -> Result<(), Error> {
        if !Arc::ptr_eq(&self.source.0.context, &ctx.identity)
            || !Arc::ptr_eq(&source.0.context, &ctx.identity)
            || self.source.identity() != source.identity()
            || !Arc::ptr_eq(&self.target.0, &target.0)
        {
            return Err(invalid("incompatible shared-height member reuse"));
        }
        Ok(())
    }
    /// Read-only scalar U binding, m/s in [target-level,y,x] storage order.
    #[must_use]
    pub fn u(&self) -> &wgpu::Buffer {
        self.u.lend()
    }
    /// Read-only scalar V binding, m/s in [target-level,y,x] storage order.
    #[must_use]
    pub fn v(&self) -> &wgpu::Buffer {
        self.v.lend()
    }
    /// One status per column; every required column must equal 2 before acceptance.
    #[must_use]
    pub fn status(&self) -> &wgpu::Buffer {
        self.status.lend()
    }
    /// U, V and their column status for library kernels that bind them read-only.
    pub(crate) fn resident(&self) -> [&PreparedBuffer; 3] {
        [&self.u, &self.v, &self.status]
    }
    /// Explicit readback of U and V \[m/s\]. It keeps the member immutable.
    /// # Errors
    /// Surfaces device and mapping errors.
    pub async fn read_winds(&self, ctx: &GpuContext) -> Result<[Vec<f32>; 2], GpuBufferError> {
        Ok([
            self.u.read(ctx, "prepared U").await?,
            self.v.read(ctx, "prepared V").await?,
        ])
    }
    /// Explicit readback of the status of every column. It keeps the member immutable.
    /// # Errors
    /// Surfaces device and mapping errors.
    pub async fn read_status(&self, ctx: &GpuContext) -> Result<Vec<u32>, GpuBufferError> {
        self.status.read(ctx, "U/V status").await
    }
    /// Retained run target, including its mandatory status resource.
    #[must_use]
    pub fn target(&self) -> &SharedHeightTarget {
        &self.target
    }
    /// Exact member identity for device handoff and provenance.
    #[must_use]
    pub fn source_identity(&self) -> &SharedHeightSourceIdentity {
        self.source.identity()
    }
}
