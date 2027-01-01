//! GPU preparation of the thermal tropopause height of one analysis (#651).
//!
//! The kernel [`TROPOPAUSE_SHADER`] owns the algorithm and its FLEXPART 11.2 reference. This file
//! owns the inputs, the identity and the device resources. The heights and temperatures are the
//! native columns that the wind (#184) and density (#625) preparation of the same analysis already
//! uploaded. Nothing else is uploaded and no height is derived again.
//!
//! Above the boundary layer the original reads the value at the grid point `int(x), int(y)` of the
//! analysis at or before the time in the direction of integration, without interpolation. The consumer
//! `above_layer_turbulence.wgsl` owns that rule (#643). See `docs/research/tropopause-height-651.md`.
//!
//! Encoding never submits, polls or downloads. Status of a column, written last:
//! 0 = not executed, 1 = started, 2 = height is valid, 3 = invalid input, 4 = no tropopause.
//!
//! Status 4 is a fact about a column and no failure of the preparation: the original continues, and a
//! particle may never read this column. The consumer checks the status of each column that it reads and
//! ends the run at one without status 2 (#737).

use super::{
    buffers::GpuBufferError,
    error_scopes::DeviceErrorScopes,
    meteorology::MeteorologyCompositionError,
    shared_height::{
        validate_shared_height_limits, PreparedBuffer, PreparedSharedHeightMetadata,
        PreparedSharedHeightUv,
    },
    shared_height_density::{SharedHeightDensityIdentity, SharedHeightDensitySource},
    GpuContext,
};
use crate::meteorology::{FieldId, HorizontalGrid, Unit, VerticalReference};
use bytemuck::{Pod, Zeroable};
use serde::Serialize;
use std::sync::{Arc, OnceLock};
use wgpu::util::DeviceExt;

type Error = MeteorologyCompositionError;

/// Exact kernel source, retained for scientific execution hashes.
pub const TROPOPAUSE_SHADER: &str = include_str!("../shaders/tropopause_height.wgsl");
/// Identity of the derivation: thermal criterion of `calcpar` on canonical level heights.
pub const TROPOPAUSE_ALGORITHM_ID: &str = "flexpart11_calcpar_thermal_tropopause_v1";
const WORKGROUP_SIZE: u32 = 64;
/// Largest number of loop iterations in one invocation of the kernel, all loops together.
///
/// Mesa's software drivers end all loops after 65535 iterations without an error, and the search would
/// miss levels (`docs/research/zero-surface-stress-649.md`). This is half of it, as for the PBL kernels.
const LOOP_ITERATIONS: u32 = 1 << 15;

/// Loop iterations of `tropopause_height.wgsl` in the worst case for columns of `levels` levels.
///
/// The checks and the search over the candidates visit each level once. For each candidate the inner loop
/// has one pass that ends it. Its other passes raise `above`, less than `levels` times in one column. A
/// driver that runs the columns of a workgroup together can need them for each column in turn.
const fn loop_iterations(levels: u32) -> u32 {
    levels.saturating_mul(3 + WORKGROUP_SIZE)
}

/// The height of the column is valid.
pub const TROPOPAUSE_STATUS_COMPLETE: u32 = 2;
/// No level meets the criterion. There is no height for this column.
pub const TROPOPAUSE_STATUS_MISSING: u32 = 4;

/// Number of columns without a tropopause, or an error if a column was not executed or has invalid input.
fn missing_columns(status: &[u32]) -> Result<usize, Error> {
    let count = |wanted| status.iter().filter(|word| **word == wanted).count();
    let missing = count(TROPOPAUSE_STATUS_MISSING);
    if count(TROPOPAUSE_STATUS_COMPLETE) + missing != status.len() {
        return Err(Error::IncompletePreparation("tropopause height"));
    }
    Ok(missing)
}

/// Heights \[m above ground\] and status of one analysis, x fastest `[y,x]`.
pub struct PreparedTropopause {
    source: SharedHeightDensitySource,
    height: PreparedBuffer,
    status: PreparedBuffer,
    /// Columns without a tropopause. Set after the host has read a final status of every column.
    missing: OnceLock<usize>,
}

/// Physical contract of the prepared field.
#[derive(Debug, Serialize)]
pub struct PreparedTropopauseMetadata<'a> {
    /// Always the tropopause height.
    pub field: FieldId,
    /// m.
    pub unit: Unit,
    /// Above local ground, never above sea level.
    pub height_reference: VerticalReference,
    /// One value for each column.
    pub storage_layout: &'static str,
    /// Derivation that the kernel applies.
    pub algorithm: &'static str,
    /// Uploaded temperatures.
    pub source: &'a SharedHeightDensityIdentity,
    /// Snapshot, geometry, grid and source time.
    pub prepared_uv: PreparedSharedHeightMetadata<'a>,
}

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
struct Parameters {
    columns: u32,
    levels: u32,
    nx: u32,
    padding: u32,
    south_latitude: f32,
    latitude_step: f32,
    padding1: [u32; 2],
}

impl Parameters {
    /// The original computes the latitude of a row in binary32 (`getfields_mod.f90:961`).
    #[allow(clippy::cast_possible_truncation)]
    fn new(grid: &HorizontalGrid, levels: u32) -> Result<Self, Error> {
        let count = |value: usize| {
            u32::try_from(value).map_err(|_| Error::Incompatible("tropopause grid size"))
        };
        let nx = count(grid.nx)?;
        Ok(Self {
            columns: count(grid.nx * grid.ny)?,
            levels,
            nx,
            padding: 0,
            south_latitude: grid.ylat0_deg as f32,
            latitude_step: grid.dy_deg as f32,
            padding1: [0; 2],
        })
    }
}

/// Persistent pipeline under the existing [`GpuContext`].
pub struct TropopausePreparer {
    context: Arc<()>,
    pipeline: wgpu::ComputePipeline,
}

impl TropopausePreparer {
    /// Create the pipeline. Only a run that needs the field creates it.
    /// # Errors
    /// Insufficient limits and shader, pipeline or memory errors of the device.
    pub fn new(ctx: &GpuContext) -> Result<Self, Error> {
        validate_shared_height_limits(&ctx.device.limits(), 1, 3)?;
        let scopes = DeviceErrorScopes::open(&ctx.device);
        let module = ctx.load_shader("tropopause height", TROPOPAUSE_SHADER);
        let pipeline = ctx
            .device
            .create_compute_pipeline(&wgpu::ComputePipelineDescriptor {
                label: Some("tropopause height"),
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
    /// Another context, or native columns that were released after an earlier preparation.
    pub fn prepare(
        &self,
        ctx: &GpuContext,
        source: &SharedHeightDensitySource,
        encoder: &mut wgpu::CommandEncoder,
    ) -> Result<PreparedTropopause, Error> {
        let uv = source.uv();
        if !Arc::ptr_eq(&self.context, &ctx.identity) || !uv.belongs_to(ctx) {
            return Err(Error::Incompatible("tropopause device ownership"));
        }
        let identity = uv.source_identity();
        let native = uv.native().lend()?;
        let [thermodynamics, _] = source.lend_columns()?;
        let parameters = Parameters::new(&identity.grid, identity.levels)?;
        let [height, status] = self.encode(ctx, [&native, &thermodynamics], parameters, encoder)?;
        Ok(PreparedTropopause {
            source: source.clone(),
            height,
            status,
            missing: OnceLock::new(),
        })
    }

    /// One pass over all columns. The output buffers are new and zero, so status 0 means not executed.
    fn encode(
        &self,
        ctx: &GpuContext,
        [native, thermodynamics]: [&wgpu::Buffer; 2],
        parameters: Parameters,
        encoder: &mut wgpu::CommandEncoder,
    ) -> Result<[PreparedBuffer; 2], Error> {
        let limits = ctx.device.limits();
        validate_shared_height_limits(&limits, parameters.columns, parameters.levels)?;
        if loop_iterations(parameters.levels) > LOOP_ITERATIONS {
            return Err(Error::Unsupported(
                "the search for the tropopause has too many levels for one invocation",
            ));
        }
        let output = [
            "prepared tropopause height m AGL",
            "tropopause column status",
        ]
        .map(|label| {
            PreparedBuffer::new(ctx.device.create_buffer(&wgpu::BufferDescriptor {
                label: Some(label),
                size: u64::from(parameters.columns) * 4,
                usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_SRC,
                mapped_at_creation: false,
            }))
        });
        let uniform = ctx
            .device
            .create_buffer_init(&wgpu::util::BufferInitDescriptor {
                label: Some("tropopause parameters"),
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
                label: Some("tropopause height"),
                layout: &self.pipeline.get_bind_group_layout(index),
                entries: &entries,
            })
        };
        let [height, status] = output.each_ref().map(PreparedBuffer::read_only);
        let groups = [
            group(0, &[]),
            group(1, &[native, thermodynamics, height, status]),
            group(2, &[&uniform]),
        ];
        let mut pass = encoder.begin_compute_pass(&wgpu::ComputePassDescriptor {
            label: Some("tropopause height"),
            timestamp_writes: None,
        });
        pass.set_pipeline(&self.pipeline);
        for (index, group) in (0_u32..).zip(&groups) {
            pass.set_bind_group(index, group, &[]);
        }
        pass.dispatch_workgroups(parameters.columns.div_ceil(WORKGROUP_SIZE), 1, 1);
        drop(pass);
        Ok(output)
    }
}

#[cfg(test)]
impl PreparedTropopause {
    /// Declared heights and status of an analysis, as if the device had derived and confirmed them.
    pub(crate) fn test_prescribed(
        ctx: &GpuContext,
        source: &SharedHeightDensitySource,
        heights: &[f32],
        status: &[u32],
    ) -> Self {
        let buffer = |words: &[u8]| {
            let descriptor = wgpu::util::BufferInitDescriptor {
                label: Some("prescribed tropopause"),
                contents: words,
                usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_SRC,
            };
            PreparedBuffer::new(ctx.device.create_buffer_init(&descriptor))
        };
        Self {
            source: source.clone(),
            height: buffer(bytemuck::cast_slice(heights)),
            status: buffer(bytemuck::cast_slice(status)),
            missing: OnceLock::from(0),
        }
    }
}

impl PreparedTropopause {
    /// Physical contract with the identities of input, geometry and time.
    #[must_use]
    pub fn metadata(&self) -> PreparedTropopauseMetadata<'_> {
        PreparedTropopauseMetadata {
            field: FieldId::TropopauseHeight,
            unit: Unit::Meter,
            height_reference: VerticalReference::AboveGroundLevel,
            storage_layout: "[y,x]; x fastest",
            algorithm: TROPOPAUSE_ALGORITHM_ID,
            source: self.source.identity(),
            prepared_uv: self.source.uv().metadata(),
        }
    }

    /// Wait for this preparation and return the number of columns without a tropopause.
    /// # Errors
    /// The preparation was not submitted, an input was invalid, or the device or the readback failed.
    pub async fn confirm(&self, ctx: &GpuContext) -> Result<usize, Error> {
        let missing = missing_columns(&self.read_status(ctx).await?)?;
        Ok(*self.missing.get_or_init(|| missing))
    }

    /// Give up the shared temperature and humidity, if no other preparation has done it.
    /// # Errors
    /// [`Self::confirm`] has not succeeded.
    pub(crate) fn release_native_uploads(&self) -> Result<(), Error> {
        if !self.is_confirmed() {
            return Err(Error::IncompletePreparation("tropopause height"));
        }
        self.source.release_columns();
        Ok(())
    }

    /// Whether the device has completed every column of this preparation.
    pub(crate) fn is_confirmed(&self) -> bool {
        self.missing.get().is_some()
    }

    /// Whether this field was prepared from exactly this U/V owner.
    pub(crate) fn uses(&self, uv: &Arc<PreparedSharedHeightUv>) -> bool {
        Arc::ptr_eq(self.source.uv(), uv)
    }

    /// Buffers that stay after the release of the native uploads.
    pub(crate) fn resident(&self) -> [&PreparedBuffer; 2] {
        [&self.height, &self.status]
    }

    /// Explicit readback of the heights for validation. A column without status 2 has no number.
    /// # Errors
    /// Device and mapping errors.
    pub async fn read_heights(&self, ctx: &GpuContext) -> Result<Vec<f32>, GpuBufferError> {
        self.height.read(ctx, "tropopause height").await
    }

    /// Explicit readback of the status of every column.
    /// # Errors
    /// Device and mapping errors.
    pub async fn read_status(&self, ctx: &GpuContext) -> Result<Vec<u32>, GpuBufferError> {
        self.status.read(ctx, "tropopause status").await
    }
}

#[cfg(test)]
#[path = "tropopause_tests.rs"]
mod tests;
