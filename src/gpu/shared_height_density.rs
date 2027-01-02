//! GPU preparation of air density and its vertical gradient on the common heights (#625).
//!
//! The kernel [`DENSITY_SHADER`] owns the algorithm and its FLEXPART 11.2 reference. This file owns
//! the inputs, the identity and the device resources. It is a sibling of the U/V (#184) and W (#188)
//! preparation: it reads the native heights, the surface pressure and the target of a prepared U/V
//! member and derives no geometry.
//!
//! The preparation runs once for each analysis. Encoding never submits, polls or downloads. A
//! column is usable only with status 2, which its invocation writes last. 0 = not executed,
//! 1 = started, 3 = invalid input or target, 4 = unusable result.

use super::{
    buffers::GpuBufferError,
    error_scopes::DeviceErrorScopes,
    meteorology::{validate_runtime_binding, MeteorologyCompositionError},
    shared_height::{
        validate_shared_height_limits, NativeUpload, PreparedBuffer, PreparedSharedHeightMetadata,
        PreparedSharedHeightUv,
    },
    vertical::{sha256_hex, vertical_geometry_identity},
    GpuContext,
};
use crate::meteorology::{
    vertical::VerticalRuntimeView, Field, FieldId, HorizontalStaggering, Requirements,
    SignConvention, Snapshot, SnapshotSource, TemporalKind, Unit, VerticalCoordinateKind,
    VerticalOrdering, VerticalReference, VerticalStaggering,
};
use bytemuck::{Pod, Zeroable};
use serde::Serialize;
use std::sync::Arc;
use wgpu::util::DeviceExt;

type Error = MeteorologyCompositionError;

/// Exact kernel source, retained for scientific execution hashes.
pub const DENSITY_SHADER: &str = concat!(
    include_str!("../shaders/native_column.wgsl"),
    include_str!("../shaders/shared_height_density.wgsl")
);
/// Identity of the derivation: moist density, linear remap, difference quotient on common heights.
pub const DENSITY_ALGORITHM_ID: &str = "flexpart11_moist_density_common_height_gradient_v1";
const STORAGE_BUFFERS: u32 = 8;
const WORKGROUP_SIZE: u32 = 64;
const STATUS_COMPLETE: u32 = 2;

const INPUT_FIELDS: [FieldId; 5] = [
    FieldId::Temperature,
    FieldId::SpecificHumidity,
    FieldId::SurfacePressure,
    FieldId::Temperature2m,
    FieldId::Dewpoint2m,
];

const fn invalid(reason: &'static str) -> Error {
    Error::Incompatible(reason)
}

/// Identity of the thermodynamic input and of the prepared member whose heights it uses.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct SharedHeightDensityIdentity {
    /// Hash of the uploaded bottom-to-top [T, q] lanes with the ground plane [T2m, Td2m].
    pub thermodynamics_sha256: String,
    /// Hash of the uploaded bottom-to-top [A, B] coefficients of the model levels.
    pub coefficients_sha256: String,
    /// Identity of the U/V member: snapshot, geometry, time, context and run target.
    pub prepared_uv_sha256: String,
    /// Derivation that the kernel applies.
    pub algorithm: &'static str,
}

/// Immutable upload of the thermodynamic input of one analysis.
///
/// The PBL derivation (#667) reads the same columns. A run that needs both uploads them once.
#[derive(Clone)]
pub struct SharedHeightDensitySource(Arc<Source>);
struct Source {
    uv: Arc<PreparedSharedHeightUv>,
    identity: SharedHeightDensityIdentity,
    columns: u32,
    thermodynamics: NativeUpload,
    coefficients: NativeUpload,
}

/// Air density \[kg/m3\] and density gradient \[kg/m4\], x-fastest [target-level,y,x].
/// A consumer must require status 2 of the target and of every column.
pub struct PreparedSharedHeightDensity {
    source: SharedHeightDensitySource,
    density: PreparedBuffer,
    gradient: PreparedBuffer,
    status: PreparedBuffer,
}

/// Physical contract of the two prepared fields.
#[derive(Debug, Serialize)]
pub struct PreparedSharedHeightDensityMetadata<'a> {
    /// Density and gradient, in this order.
    pub fields: [FieldId; 2],
    /// kg/m3 and kg/m4.
    pub units: [Unit; 2],
    /// The gradient is positive when density increases upward.
    pub signs: [SignConvention; 2],
    /// Common grid above local ground, never above sea level.
    pub height_reference: VerticalReference,
    /// Level centres with the artificial ground.
    pub vertical_staggering: VerticalStaggering,
    /// Scalar indexing shared with the prepared winds.
    pub storage_layout: &'static str,
    /// Thermodynamic input and algorithm.
    pub source: &'a SharedHeightDensityIdentity,
    /// Snapshot, geometry, time and run target.
    pub prepared_uv: PreparedSharedHeightMetadata<'a>,
}

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
struct Parameters {
    columns: u32,
    levels: u32,
    padding: [u32; 2],
}

fn field(snapshot: &Snapshot, id: FieldId) -> Result<&Field, Error> {
    let mut fields = snapshot.fields.iter();
    fields
        .find(|field| field.id == id)
        .ok_or(Error::Missing("density input field"))
}

/// Index in the source order of the model level that is `physical` levels above the lowest one.
const fn source_level(ordering: VerticalOrdering, levels: usize, physical: usize) -> usize {
    match ordering {
        VerticalOrdering::Increasing => levels - 1 - physical,
        VerticalOrdering::Decreasing => physical,
    }
}

/// Bottom-to-top [T, q] lanes, x fastest. The first plane is [T2m, Td2m].
fn thermodynamic_lanes(snapshot: &Snapshot) -> Result<Vec<[f32; 2]>, Error> {
    let columns = snapshot.horizontal_grid.nx * snapshot.horizontal_grid.ny;
    let levels = snapshot.vertical_coordinate.level_values.len();
    let [temperature, humidity, _, temperature_2m, dewpoint_2m] = INPUT_FIELDS;
    let pair = |first, second, expected: usize| -> Result<[&[f32]; 2], Error> {
        let values = [
            &*field(snapshot, first)?.values,
            &*field(snapshot, second)?.values,
        ];
        if values.map(<[f32]>::len) == [expected; 2] {
            Ok(values)
        } else {
            Err(invalid("density input shape"))
        }
    };
    let surface = pair(temperature_2m, dewpoint_2m, columns)?;
    let volume = pair(temperature, humidity, columns * levels)?;
    let mut lanes = Vec::with_capacity(columns * (levels + 1));
    let mut push = |[first, second]: [&[f32]; 2]| {
        lanes.extend(first.iter().zip(second).map(|(a, b)| [*a, *b]));
    };
    push(surface);
    for physical in 0..levels {
        let level = source_level(snapshot.vertical_coordinate.ordering, levels, physical);
        push(volume.map(|values| &values[level * columns..(level + 1) * columns]));
    }
    Ok(lanes)
}

/// Bottom-to-top [A, B] of the level centres, ground first.
///
/// `windfields_mod.f90:739-763` rounds the mean of the two half-level coefficients before it meets a
/// surface pressure. #30 uses the same means for its heights.
#[allow(clippy::manual_midpoint)] // keeps the operations of the original
fn level_coefficients(snapshot: &Snapshot) -> Result<Vec<[f32; 2]>, Error> {
    let coordinate = &snapshot.vertical_coordinate;
    let unsupported = Error::Unsupported("density needs hybrid sigma-pressure levels");
    let (VerticalCoordinateKind::HybridSigmaPressure, Some(a), Some(b)) = (
        coordinate.kind,
        &coordinate.hybrid_a_interface_pa,
        &coordinate.hybrid_b_interface,
    ) else {
        return Err(unsupported);
    };
    let levels = coordinate.level_values.len();
    if [a.len(), b.len()] != [levels + 1; 2] {
        return Err(invalid("density coefficient shape"));
    }
    let ground = [0.0, 1.0];
    Ok(std::iter::once(ground)
        .chain((0..levels).map(|physical| {
            let level = source_level(coordinate.ordering, levels, physical);
            [a, b].map(|half| 0.5 * (half[level] + half[level + 1]))
        }))
        .collect())
}

fn validate_limits(limits: &wgpu::Limits, columns: u32, levels: u32) -> Result<(), Error> {
    validate_shared_height_limits(limits, columns, levels)?;
    if limits.max_storage_buffers_per_shader_stage < STORAGE_BUFFERS
        || limits.max_bindings_per_bind_group < STORAGE_BUFFERS
    {
        return Err(invalid("density bindings exceed device limits"));
    }
    Ok(())
}

impl SharedHeightDensitySource {
    /// Upload temperature, humidity and level coefficients of the analysis that `uv` was prepared from.
    ///
    /// The heights, the surface pressure and the run target come from `uv`. Plain data are hashed
    /// for the identity check.
    /// # Errors
    /// Rejects missing or nonfinite fields, another snapshot, geometry, time or context, a coordinate
    /// without hybrid coefficients, and exceeded device limits.
    #[allow(clippy::needless_pass_by_value)] // every source is a reference
    pub fn upload<'a>(
        ctx: &GpuContext,
        source: impl SnapshotSource<'a>,
        runtime: VerticalRuntimeView<'_>,
        uv: Arc<PreparedSharedHeightUv>,
    ) -> Result<Self, Error> {
        uv.require_reuse(ctx, uv.source(), uv.target())?;
        source.require_valid(&Requirements {
            required_fields: INPUT_FIELDS.into_iter().collect(),
        })?;
        let bound = source.bind()?;
        let snapshot = bound.snapshot();
        let member = uv.source_identity();
        if bound.sha256() != member.snapshot_sha256
            || vertical_geometry_identity(runtime) != member.geometry_identity
            || runtime.provenance() != &member.geometry_provenance
        {
            return Err(invalid("density snapshot or geometry differs from the U/V"));
        }
        for id in INPUT_FIELDS {
            let input = field(snapshot, id)?;
            validate_runtime_binding(snapshot, input, runtime, bound.sha256())?;
            if input.time != member.time
                || input.time.kind != TemporalKind::Instantaneous
                || input.horizontal_staggering != HorizontalStaggering::CellCenter
            {
                return Err(invalid("density input staggering or source time"));
            }
        }
        let (nx, ny, _) = runtime.dimensions();
        let columns = u32::try_from(nx * ny).map_err(|_| invalid("density column overflow"))?;
        validate_limits(&ctx.device.limits(), columns, member.levels)?;
        let coefficients = level_coefficients(snapshot)?;
        let lanes = thermodynamic_lanes(snapshot)?;
        if coefficients.len() != member.levels as usize
            || lanes.len() != coefficients.len() * columns as usize
        {
            return Err(invalid("density level count"));
        }
        let [lanes, coefficients] = [&lanes, &coefficients].map(|v| bytemuck::cast_slice(v));
        let identity = SharedHeightDensityIdentity {
            thermodynamics_sha256: sha256_hex(lanes),
            coefficients_sha256: sha256_hex(coefficients),
            prepared_uv_sha256: sha256_hex(&serde_json::to_vec(&uv.metadata())?),
            algorithm: DENSITY_ALGORITHM_ID,
        };
        Ok(Self(Arc::new(Source {
            uv,
            identity,
            columns,
            thermodynamics: NativeUpload::new(ctx, "native temperature and humidity", lanes),
            coefficients: NativeUpload::new(ctx, "hybrid level coefficients", coefficients),
        })))
    }

    /// Identity of the uploaded input and of its prepared member.
    #[must_use]
    pub fn identity(&self) -> &SharedHeightDensityIdentity {
        &self.0.identity
    }

    /// Prepared U/V member of the same analysis, which has the native winds and pressures.
    pub(crate) fn uv(&self) -> &Arc<PreparedSharedHeightUv> {
        &self.0.uv
    }

    /// [T, q] and [A, B] for another kernel on native columns, until they are released.
    pub(crate) fn lend_columns(&self) -> Result<[wgpu::Buffer; 2], Error> {
        Ok([self.0.thermodynamics.lend()?, self.0.coefficients.lend()?])
    }

    /// Give up both uploads. The caller has proven that every preparation from them is complete.
    pub(crate) fn release_columns(&self) {
        self.0.thermodynamics.release();
        self.0.coefficients.release();
    }
}

/// Persistent pipeline under the existing [`GpuContext`].
pub struct SharedHeightDensityPreparer {
    context: Arc<()>,
    pipeline: wgpu::ComputePipeline,
}

impl SharedHeightDensityPreparer {
    /// Create the pipeline.
    /// # Errors
    /// Insufficient limits and shader, pipeline or memory errors of the device.
    #[allow(clippy::unused_async)] // Callers await it, as with every other device constructor.
    pub async fn new(ctx: &GpuContext) -> Result<Self, Error> {
        validate_limits(&ctx.device.limits(), 1, 3)?;
        let scopes = DeviceErrorScopes::open(&ctx.device);
        let module = ctx.load_shader("shared-height density", DENSITY_SHADER);
        let pipeline = ctx
            .device
            .create_compute_pipeline(&wgpu::ComputePipelineDescriptor {
                label: Some("shared-height density"),
                layout: None,
                module: &module,
                entry_point: Some("main"),
                compilation_options: wgpu::PipelineCompilationOptions::default(),
                cache: None,
            });
        if let Some(error) = scopes.close().into_iter().next() {
            return Err(Error::ResidentDevice(error.to_string()));
        }
        Ok(Self {
            context: Arc::clone(&ctx.identity),
            pipeline,
        })
    }

    /// Encode the preparation of one analysis into the encoder of the caller.
    /// # Errors
    /// Another context, or native heights that were released after the wind preparation.
    pub fn prepare(
        &self,
        ctx: &GpuContext,
        source: &SharedHeightDensitySource,
        encoder: &mut wgpu::CommandEncoder,
    ) -> Result<PreparedSharedHeightDensity, Error> {
        let Source { uv, columns, .. } = &*source.0;
        if !Arc::ptr_eq(&self.context, &ctx.identity) || !uv.belongs_to(ctx) {
            return Err(invalid("density device ownership"));
        }
        let native = uv.native().lend()?;
        let [thermodynamics, coefficients] = source.lend_columns()?;
        let levels = uv.source_identity().levels;
        let output = |words: u64, label| {
            PreparedBuffer::new(ctx.device.create_buffer(&wgpu::BufferDescriptor {
                label: Some(label),
                size: words * 4,
                usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_SRC,
                mapped_at_creation: false,
            }))
        };
        let volume = u64::from(*columns) * u64::from(levels);
        let prepared = PreparedSharedHeightDensity {
            source: source.clone(),
            density: output(volume, "prepared air density kg/m3"),
            gradient: output(volume, "prepared density gradient kg/m4"),
            status: output(u64::from(*columns), "density column status"),
        };
        let [heights, target_status] = uv.target().resident().map(PreparedBuffer::read_only);
        self.encode(
            ctx,
            &[
                &native,
                &thermodynamics,
                &coefficients,
                heights,
                target_status,
                prepared.density.read_only(),
                prepared.gradient.read_only(),
                prepared.status.read_only(),
            ],
            Parameters {
                columns: *columns,
                levels,
                padding: [0; 2],
            },
            encoder,
        );
        Ok(prepared)
    }

    fn encode(
        &self,
        ctx: &GpuContext,
        resources: &[&wgpu::Buffer; STORAGE_BUFFERS as usize],
        parameters: Parameters,
        encoder: &mut wgpu::CommandEncoder,
    ) {
        let uniform = ctx
            .device
            .create_buffer_init(&wgpu::util::BufferInitDescriptor {
                label: Some("shared-height density parameters"),
                contents: bytemuck::bytes_of(&parameters),
                usage: wgpu::BufferUsages::UNIFORM,
            });
        let group = |index, buffers: &[&wgpu::Buffer]| {
            let entries: Vec<_> = buffers
                .iter()
                .zip(0_u32..)
                .map(|(buffer, binding)| wgpu::BindGroupEntry {
                    binding,
                    resource: buffer.as_entire_binding(),
                })
                .collect();
            ctx.device.create_bind_group(&wgpu::BindGroupDescriptor {
                label: Some("shared-height density"),
                layout: &self.pipeline.get_bind_group_layout(index),
                entries: &entries,
            })
        };
        let groups = [group(0, &[]), group(1, resources), group(2, &[&uniform])];
        let mut pass = encoder.begin_compute_pass(&wgpu::ComputePassDescriptor {
            label: Some("shared-height density"),
            timestamp_writes: None,
        });
        pass.set_pipeline(&self.pipeline);
        for (index, group) in (0_u32..).zip(&groups) {
            pass.set_bind_group(index, group, &[]);
        }
        pass.dispatch_workgroups(parameters.columns.div_ceil(WORKGROUP_SIZE), 1, 1);
    }
}

impl PreparedSharedHeightDensity {
    /// The uploaded columns, to build another field of the same analysis in a test.
    #[cfg(test)]
    pub(crate) const fn test_source(&self) -> &SharedHeightDensitySource {
        &self.source
    }

    /// Physical contract with the identities of input, geometry and target.
    #[must_use]
    pub fn metadata(&self) -> PreparedSharedHeightDensityMetadata<'_> {
        PreparedSharedHeightDensityMetadata {
            fields: [FieldId::AirDensity, FieldId::DensityGradient],
            units: [Unit::KilogramPerCubicMeter, Unit::KilogramPerQuarticMeter],
            signs: [SignConvention::NonNegative, SignConvention::SignedScalar],
            height_reference: VerticalReference::AboveGroundLevel,
            vertical_staggering: VerticalStaggering::LevelCenter,
            storage_layout: "[target-level,y,x]; x fastest",
            source: self.source.identity(),
            prepared_uv: self.source.0.uv.metadata(),
        }
    }

    /// Prepared U/V member whose heights and run target these fields use.
    #[must_use]
    pub fn uv(&self) -> &Arc<PreparedSharedHeightUv> {
        &self.source.0.uv
    }

    /// Density, gradient and their column status for library kernels that bind them read-only.
    pub(crate) fn resident(&self) -> [&PreparedBuffer; 3] {
        [&self.density, &self.gradient, &self.status]
    }

    /// Thermodynamic input and algorithm with the identity of the prepared member.
    #[must_use]
    pub fn source_identity(&self) -> &SharedHeightDensityIdentity {
        self.source.identity()
    }

    /// Whether these fields were derived from exactly this U/V owner, not from one with equal bytes.
    pub(crate) fn uses(&self, uv: &Arc<PreparedSharedHeightUv>) -> bool {
        Arc::ptr_eq(&self.source.0.uv, uv)
    }

    /// Wait for this preparation, require its success and release temperature, humidity and
    /// coefficients: 8 bytes per column and level.
    ///
    /// Call it once after the submission, like
    /// [`PreparedSharedHeightW::release_native_uploads`](super::shared_height_w::PreparedSharedHeightW::release_native_uploads).
    /// Both are independent of each other. Fields and identity stay as they are.
    /// # Errors
    /// Without the complete status of every column nothing is released: the preparation was not
    /// submitted, it failed, or the device or the readback failed.
    pub async fn release_native_uploads(&self, ctx: &GpuContext) -> Result<(), Error> {
        let status = self.read_status(ctx).await?;
        if !status.iter().all(|word| *word == STATUS_COMPLETE) {
            return Err(Error::IncompletePreparation("air density"));
        }
        self.source.release_columns();
        Ok(())
    }

    /// Explicit readback of density \[kg/m3\] and gradient \[kg/m4\] for validation.
    /// # Errors
    /// Device and mapping errors.
    pub async fn read_fields(&self, ctx: &GpuContext) -> Result<[Vec<f32>; 2], GpuBufferError> {
        Ok([
            self.density.read(ctx, "prepared density").await?,
            self.gradient.read(ctx, "prepared density gradient").await?,
        ])
    }

    /// Explicit readback of the status of every column. Only 2 is a completed column.
    /// # Errors
    /// Device and mapping errors.
    pub async fn read_status(&self, ctx: &GpuContext) -> Result<Vec<u32>, GpuBufferError> {
        self.status.read(ctx, "density status").await
    }
}
