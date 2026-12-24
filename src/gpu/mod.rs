/// GPU device management and compute pipeline infrastructure using wgpu.
///
/// This module handles WebGPU device initialization, buffer management,
/// and compute shader dispatch. All GPU operations go through `GpuContext`.
use thiserror::Error;

pub mod accumulation;
pub mod adapter;
pub mod advection;
pub(crate) mod advection_resident;
pub mod buffers;
pub mod cbl;
pub mod compaction;
pub mod convection;
pub mod decay;
pub mod deposition;
pub mod evidence;
pub mod gridding;
pub mod hanna;
pub mod horizontal;
pub mod interpolation;
pub mod langevin;
pub mod langevin_fused;
pub mod meteorology;
pub mod particle_step;
pub mod pbl;
pub mod pbl_reflection;
pub mod precipitation_members;
pub mod precipitation_resident;
pub mod precipitation_temporal;
pub mod preflight;
pub(crate) mod release;
pub mod rng;
pub mod settling;
pub mod shared_height;
pub mod shared_height_w;
pub mod temporal;
pub mod vertical;
pub mod wet_deposition;
pub mod workgroup;
pub use accumulation::{
    build_accumulated_gpu_report, build_transform_inputs, dispatch_accumulated_intervals_gpu,
    dispatch_accumulated_intervals_gpu_with_kernel, encode_accumulated_intervals_gpu_with_kernel,
    transform_accumulated_intervals_gpu, transform_classified_intervals_gpu,
    AccumulatedGpuIntervalEvidence, AccumulatedGpuReport, AccumulatedIntervalBuffers,
    AccumulatedIntervalKernel, AccumulatedTransformInput, AccumulatedTransformInputs,
    ClassifiedTransformInputs, GpuAccumulationError, ACCUMULATED_GPU_EVIDENCE_SCHEMA_ID,
    ACCUMULATED_GPU_EVIDENCE_SCHEMA_VERSION, ACCUMULATED_GPU_IMPLEMENTATION_ID,
    TRANSFORM_MODE_DELTA, TRANSFORM_MODE_PACKING_ADMISSION, TRANSFORM_MODE_RESET,
};
pub use advection::{
    advect_particles_dual_wind_gpu, advect_particles_gpu, advect_particles_gpu_with_sampling,
    dispatch_advection_gpu_with_sampling_and_kernel, encode_advection_dual_wind_gpu_with_kernel,
    encode_advection_gpu_with_kernel, resolve_dual_wind_sampling_path, resolve_wind_sampling_path,
    AdvectionBufferDispatchKernel, AdvectionDispatchKernel, AdvectionDualWindBufferDispatchKernel,
    AdvectionDualWindDispatchKernel, AdvectionDualWindTextureDispatchKernel,
    AdvectionTextureDispatchKernel, DualWindAdvectionParams, GpuAdvectionError,
    WindSamplingOptions, WindSamplingPath,
};
pub use buffers::{
    download_buffer_bytes, download_buffer_typed, DualWindBuffers, GpuBufferError,
    GpuBufferManager, ParticleBuffers, PblBuffers, PblHostData, WindBuffers, WindHostData,
};
pub use cbl::{
    sample_cbl_vertical_velocity_gpu, sample_cbl_vertical_velocity_workflow, CblSamplingInput,
    CblSamplingOutput, GpuCblError, GpuCblWorkflowError,
};
pub use compaction::{
    compact_active_particles, encode_compaction, encode_compaction_with_reorder, CompactionBuffers,
    CompactionPipelines, CompactionResult, GpuCompactionError,
};
pub use convection::{
    apply_convective_mixing_step_workflow, dispatch_convective_mixing_gpu, GpuConvectionError,
    GpuConvectionWorkflowError,
};
pub use decay::{
    apply_decay_step_gpu, apply_decay_step_workflow, decay_dispatch_needed, dispatch_decay_gpu,
    dispatch_decay_gpu_with_kernel, encode_decay_gpu_with_kernel, DecayDispatchKernel,
    DecayStepParams, GpuDecayError, GpuDecayWorkflowError,
};
pub use deposition::{
    apply_dry_deposition_step_gpu, apply_dry_deposition_step_workflow,
    dispatch_dry_deposition_probability_gpu, dispatch_dry_deposition_probability_gpu_with_kernel,
    encode_dry_deposition_probability_gpu_with_kernel, DryDepositionDispatchKernel,
    DryDepositionIoBuffers, DryDepositionStepParams, GpuDryDepositionError,
    GpuDryDepositionWorkflowError,
};
pub use evidence::{
    compare_finite_values, ComparisonEvidence, ComparisonFailure, ComparisonFailureKind,
    ComparisonPolicy, GpuAdapterClass, GpuAdapterEvidence, GpuCalculationEvidence,
    GpuCalculationPath, GpuCandidateEvidence, GpuEvidenceError, GpuEvidenceSchema,
    GpuExecutionEvidence, GpuExecutionStatus, NumericalVerdict, PinnedOracleEvidence,
    GPU_EVIDENCE_SCHEMA_ID, GPU_EVIDENCE_SCHEMA_VERSION,
};
pub use gridding::{
    accumulate_concentration_grid_gpu, dispatch_concentration_gridding_gpu,
    ConcentrationGridIoBuffers, ConcentrationGridOutput, ConcentrationGridShape,
    ConcentrationGriddingParams, GpuConcentrationGriddingError, MAX_OUTPUT_LEVELS,
};
pub use hanna::{
    compute_hanna_params_gpu, dispatch_hanna_params_gpu, dispatch_hanna_params_gpu_with_kernel,
    encode_hanna_params_gpu_with_kernel, GpuHannaError, HannaDispatchKernel,
    HannaParamsOutputBuffer,
};
pub use horizontal::{
    build_horizontal_gpu_row, create_horizontal_output_buffer, create_horizontal_query_buffers,
    create_horizontal_query_buffers_geographic, create_horizontal_uniform_buffer,
    default_comparison_policy as default_horizontal_comparison_policy,
    dispatch_horizontal_samples_and_wait, download_horizontal_output, encode_horizontal_samples,
    horizontal_inputs_sha256, horizontal_shader_sha256, sample_horizontal_geographic_gpu,
    sample_horizontal_gpu, GpuHorizontalError, HorizontalFieldBuffers, HorizontalGpuReport,
    HorizontalGpuRow, HorizontalInterpolationKernel, HorizontalQueryBuffers,
    HorizontalSampleOutput, HorizontalSampleQuery, HorizontalUniforms,
    HORIZONTAL_GPU_ABSOLUTE_TOLERANCE, HORIZONTAL_GPU_CANDIDATE_DESCRIPTION,
    HORIZONTAL_GPU_IMPLEMENTATION_ID, HORIZONTAL_GPU_RELATIVE_TOLERANCE,
    HORIZONTAL_GPU_REPORT_SCHEMA_ID, HORIZONTAL_GPU_REPORT_SCHEMA_VERSION,
    HORIZONTAL_ORACLE_EXECUTABLE_SHA256, HORIZONTAL_ORACLE_IMPLEMENTATION_ID,
    HORIZONTAL_ORACLE_OUTPUT_SHA256_GEOGRAPHIC, HORIZONTAL_ORACLE_OUTPUT_SHA256_INTERIOR,
    HORIZONTAL_ORACLE_OUTPUT_SHA256_PERIODIC, HORIZONTAL_ORACLE_REVISION,
};
pub use interpolation::{
    interpolate_wind_trilinear_gpu, GpuWindInterpolationError, WindInterpolationQuery,
};
pub(crate) use langevin::encode_update_particles_turbulence_langevin_gpu_with_hanna_output_and_kernel;
pub use langevin::{
    encode_update_particles_turbulence_langevin_gpu_with_hanna_buffer_and_kernel,
    update_particles_turbulence_langevin_gpu,
    update_particles_turbulence_langevin_gpu_with_hanna_buffer,
    update_particles_turbulence_langevin_gpu_with_hanna_buffer_and_kernel, GpuLangevinError,
    LangevinDispatchKernel,
};
pub use langevin_fused::{
    encode_langevin_fused_gpu, GpuLangevinFusedError, LangevinFusedDispatchKernel,
};
// Mega-kernel (particle_step) is abandoned due to register pressure.
// The production path uses langevin_fused + separate advection/deposition.
// Kept for reference and testing only.
pub use adapter::{
    is_software_adapter_requested_from_env, BackendSelector, GpuAdapterOptions,
    InvalidBackendSelector, BACKEND_ENV, SOFTWARE_ADAPTER_ENV, SOFTWARE_ADAPTER_ENV_ALIAS,
};
pub use particle_step::{
    dispatch_particle_step_gpu, encode_particle_step_gpu, encode_particle_step_gpu_persistent,
    supports_mega_kernel, GpuParticleStepError, PackedDepositionBuffer, PackedPblBuffer,
    ParticleStepDispatchKernel, ParticleStepInput, ParticleStepParams, ParticleStepResources,
};
pub use pbl::{
    dispatch_pbl_diagnostics_gpu, dispatch_pbl_diagnostics_gpu_with_kernel,
    encode_pbl_diagnostics_gpu_with_kernel, GpuPblDiagnosticsError, PblDiagnosticsDispatchKernel,
    SurfaceFieldBuffer,
};
pub use pbl_reflection::{
    encode_pbl_reflection_gpu_with_kernel, GpuPblReflectionError, PblReflectionDispatchKernel,
};
pub use preflight::{
    normalize_backend_selector, run_preflight, run_preflight_record, DeviceLimitsSummary,
    GpuPreflightError, GpuPreflightOptions, GpuPreflightRecord, GpuPreflightReport,
    GpuSmokeTestEvidence, GPU_PREFLIGHT_SCHEMA_ID, GPU_PREFLIGHT_SCHEMA_VERSION,
};
pub use rng::{sample_philox_uniform4_gpu, GpuPhiloxError, PhiloxUniformBlock};
pub use settling::{
    build_settling_gpu_row, compute_settling_velocities_gpu, create_settling_output_buffer,
    create_settling_query_buffers, create_settling_uniform_buffer,
    default_comparison_policy as default_settling_comparison_policy,
    dispatch_settling_velocities_and_wait, download_settling_velocities,
    encode_settling_velocities, settling_inputs_sha256, settling_shader_sha256, GpuSettlingError,
    SettlingCarrier, SettlingGpuReport, SettlingGpuRow, SettlingQuery, SettlingQueryBuffers,
    SettlingReportSchema, SettlingReportUnits, SettlingUniforms, SettlingVelocityKernel,
    SettlingVelocityOutput, SETTLING_GPU_ABSOLUTE_TOLERANCE, SETTLING_GPU_CANDIDATE_DESCRIPTION,
    SETTLING_GPU_IMPLEMENTATION_ID, SETTLING_GPU_RELATIVE_TOLERANCE, SETTLING_GPU_REPORT_SCHEMA_ID,
    SETTLING_GPU_REPORT_SCHEMA_VERSION, SETTLING_ORACLE_IMPLEMENTATION_ID,
    SETTLING_ORACLE_REVISION,
};
pub use temporal::{
    build_temporal_gpu_report, create_temporal_bracket_buffers, create_temporal_output_buffer,
    create_temporal_uniform_buffer, default_comparison_policy, dispatch_temporal_blend_and_wait,
    download_temporal_output, encode_temporal_blend, sample_field_gpu, GpuTemporalError,
    TemporalBlendOutput, TemporalBlendUniforms, TemporalBracketBuffers, TemporalGpuReport,
    TemporalGpuRow, TemporalGpuSample, TemporalInterpolationKernel,
    TEMPORAL_GPU_CANDIDATE_DESCRIPTION, TEMPORAL_GPU_IMPLEMENTATION_ID,
    TEMPORAL_GPU_REPORT_SCHEMA_ID, TEMPORAL_GPU_REPORT_SCHEMA_VERSION,
    TEMPORAL_ORACLE_EXECUTABLE_SHA256, TEMPORAL_ORACLE_IMPLEMENTATION_ID,
    TEMPORAL_ORACLE_OUTPUT_SHA256, TEMPORAL_ORACLE_REVISION,
};
pub use vertical::{
    build_vertical_model_gpu_row, build_vertical_w_gpu_row, create_vertical_grid_buffers,
    create_vertical_output_buffer, create_vertical_query_buffers, create_vertical_shared_grid,
    create_vertical_w_interface_inputs, dispatch_vertical_remap_w_with_kernel,
    dispatch_vertical_sample_with_kernel, download_vertical_samples,
    encode_vertical_remap_w_with_kernel, encode_vertical_sample_with_kernel,
    encode_vertical_w_two_stage_with_kernels, physical_center_w_column_from_runtime,
    physical_model_column_from_runtime, physical_w_columns_from_runtime, resolve_query_heights_agl,
    sample_vertical_grid_gpu, sample_vertical_w_gpu_two_stage, vertical_geometry_identity,
    vertical_inputs_sha256, vertical_model_comparison_policy, vertical_remap_shader_sha256,
    vertical_sample_shader_sha256, vertical_w_bundle_shader_sha256, vertical_w_comparison_policy,
    vertical_w_inputs_sha256, GpuVerticalError, VerticalGpuReport, VerticalGpuRow,
    VerticalGridBuffers, VerticalModelOracleCase, VerticalQueryBuffers, VerticalSampleKernel,
    VerticalSampleOutput, VerticalWInterfaceInputs, VerticalWRemapKernel, VerticalWSourceLanes,
    VERTICAL_GPU_ABSOLUTE_TOLERANCE, VERTICAL_GPU_CANDIDATE_DESCRIPTION,
    VERTICAL_GPU_IMPLEMENTATION_ID, VERTICAL_GPU_RELATIVE_TOLERANCE_MODEL,
    VERTICAL_GPU_RELATIVE_TOLERANCE_W, VERTICAL_GPU_REPORT_SCHEMA_ID,
    VERTICAL_GPU_REPORT_SCHEMA_VERSION, VERTICAL_MODEL_ORACLE_IMPLEMENTATION_ID,
    VERTICAL_MODEL_ORACLE_OUTPUT_SHA256_MODEL_LEVELS,
    VERTICAL_MODEL_ORACLE_OUTPUT_SHA256_REAL_COLUMN, VERTICAL_ORACLE_EXECUTABLE_SHA256,
    VERTICAL_ORACLE_REVISION, VERTICAL_W_ORACLE_BINARY_SHA256, VERTICAL_W_ORACLE_IMPLEMENTATION_ID,
    VERTICAL_W_ORACLE_OUTPUT_SHA256,
};
pub use wet_deposition::{
    apply_wet_deposition_step_gpu, apply_wet_deposition_step_workflow,
    dispatch_wet_deposition_probability_gpu, dispatch_wet_deposition_probability_gpu_with_kernel,
    encode_wet_deposition_probability_gpu_with_kernel, GpuWetDepositionError,
    GpuWetDepositionWorkflowError, WetDepositionDispatchKernel, WetDepositionIoBuffers,
    WetDepositionStepParams,
};
pub use workgroup::{
    auto_tune_key_kernels, default_autotune_cache_path, render_shader_with_workgroup_size,
    runtime_workgroup_size, save_autotune_report_default, ScopedWorkgroupOverride,
    WorkgroupAutoTuneError, WorkgroupAutoTuneOptions, WorkgroupAutoTuneReport, WorkgroupKernel,
    WorkgroupSizeConfig,
};

#[derive(Error, Debug)]
pub enum GpuError {
    #[error("no suitable GPU adapter found (try setting WGPU_BACKEND)")]
    NoAdapter,
    /// Kept apart from [`Self::NoAdapter`] so that callers which tolerate a
    /// host without a GPU do not tolerate an unmet explicit request.
    #[error(
        "no suitable GPU adapter on the requested backend `{requested}` \
         (software fallback requested: {software_fallback}); no other backend was tried"
    )]
    BackendUnavailable {
        requested: String,
        software_fallback: bool,
    },
    #[error(transparent)]
    InvalidBackendSelector(#[from] InvalidBackendSelector),
    #[error("failed to request GPU device: {0}")]
    DeviceRequest(#[from] wgpu::RequestDeviceError),
    #[error("shader compilation failed: {message}")]
    ShaderCompilation { message: String },
    #[error("buffer operation failed: {0}")]
    BufferMap(#[from] wgpu::BufferAsyncError),
}

/// Maximum workgroups per dimension (WebGPU spec minimum guarantee).
pub const MAX_WORKGROUPS_PER_DIM: u32 = 65535;

/// Encode a 1-D dispatch that spills into the Y dimension when the number of
/// workgroups exceeds [`MAX_WORKGROUPS_PER_DIM`].
///
/// Shaders must compute their global index as:
/// ```text
/// let idx = gid.y * (nwg.x * WG_SIZE) + gid.x;
/// ```
/// where `nwg` comes from `@builtin(num_workgroups)`.
pub fn dispatch_1d(cpass: &mut wgpu::ComputePass<'_>, total_items: u32, workgroup_size: u32) {
    let groups = total_items.div_ceil(workgroup_size);
    if groups <= MAX_WORKGROUPS_PER_DIM {
        cpass.dispatch_workgroups(groups, 1, 1);
    } else {
        let groups_y = groups.div_ceil(MAX_WORKGROUPS_PER_DIM);
        cpass.dispatch_workgroups(MAX_WORKGROUPS_PER_DIM, groups_y, 1);
    }
}

/// Test builds only: the first NVIDIA Vulkan device of the process, never released (#347).
///
/// The driver creates one low-priority worker thread when no other device is alive.
/// If that thread first runs after its device is gone, it reads freed memory and
/// ends the process. One living device limits a test process to a single such thread.
/// Every test still creates its own context. See `docs/nvidia-context-lifecycle.md`.
#[cfg(all(test, windows))]
static FIRST_NVIDIA_TEST_DEVICE: std::sync::OnceLock<wgpu::Device> = std::sync::OnceLock::new();

#[cfg(all(test, windows))]
fn keep_first_nvidia_test_device(device: &wgpu::Device, adapter: &wgpu::AdapterInfo) {
    const NVIDIA_PCI_VENDOR: u32 = 0x10DE;
    if adapter.vendor == NVIDIA_PCI_VENDOR && adapter.backend == wgpu::Backend::Vulkan {
        FIRST_NVIDIA_TEST_DEVICE.get_or_init(|| device.clone());
    }
}

/// Central GPU context holding the wgpu device, queue, and adapter info.
pub struct GpuContext {
    /// Unique runtime token; backend handle equality can collide across instances.
    pub(crate) identity: std::sync::Arc<()>,
    pub device: wgpu::Device,
    pub queue: wgpu::Queue,
    adapter_info: wgpu::AdapterInfo,
    fallback_requested: bool,
}

impl GpuContext {
    /// Initialize the GPU: request adapter, device, and queue.
    ///
    /// Opens only the backends named by the `WGPU_BACKEND` env var (all when it
    /// is unset or `auto`) and respects
    /// `FLEXPART_GPU_SOFTWARE` / `WGPU_FORCE_FALLBACK_ADAPTER` for requesting
    /// the software fallback adapter. The fallback path still executes the
    /// real WGSL compute shaders; it is not a CPU replacement. Timings
    /// measured on a software adapter must not be reported as GPU
    /// performance values.
    ///
    /// # Errors
    ///
    /// Returns [`GpuError::InvalidBackendSelector`] for an unknown backend name,
    /// [`GpuError::BackendUnavailable`] when an explicitly requested backend has
    /// no suitable adapter, [`GpuError::NoAdapter`] when automatic selection
    /// finds none, or [`GpuError::DeviceRequest`] when device creation fails.
    pub async fn new() -> Result<Self, GpuError> {
        Self::with_options(GpuAdapterOptions::from_env()).await
    }

    /// Initialize the GPU with explicit adapter selection options.
    ///
    /// Use [`GpuAdapterOptions::software`] to force the software fallback
    /// adapter on machines without a hardware GPU.
    ///
    /// # Errors
    ///
    /// Returns [`GpuError::InvalidBackendSelector`] for an unknown backend name,
    /// [`GpuError::BackendUnavailable`] when an explicitly requested backend has
    /// no suitable adapter, [`GpuError::NoAdapter`] when automatic selection
    /// finds none, or [`GpuError::DeviceRequest`] when device creation fails.
    pub async fn with_options(options: GpuAdapterOptions) -> Result<Self, GpuError> {
        let selector = BackendSelector::resolve(options.backend_override.as_deref())?;
        let adapter = selector
            .create_instance()
            .request_adapter(&options.to_request_adapter_options())
            .await
            .ok_or_else(|| {
                if selector.is_automatic() {
                    GpuError::NoAdapter
                } else {
                    GpuError::BackendUnavailable {
                        requested: selector.canonical().to_string(),
                        software_fallback: options.force_software_fallback,
                    }
                }
            })?;

        let adapter_info = adapter.get_info();
        if options.force_software_fallback {
            log::info!(
                "wgpu adapter (software fallback requested): {} ({:?}, {:?})",
                adapter_info.name,
                adapter_info.backend,
                adapter_info.device_type
            );
        } else {
            log::info!(
                "wgpu adapter: {} ({:?}, {:?})",
                adapter_info.name,
                adapter_info.backend,
                adapter_info.device_type
            );
        }
        if adapter::is_software_adapter(&adapter_info) {
            log::warn!(
                "using software WGSL adapter ({}); timings must not be used as GPU performance values",
                adapter_info.name
            );
        }

        let optional_features = wgpu::Features::FLOAT32_FILTERABLE;
        let requested_features = adapter.features() & optional_features;
        let mut required_limits = wgpu::Limits::default();
        required_limits.max_buffer_size = adapter.limits().max_buffer_size;
        required_limits.max_storage_buffer_binding_size =
            adapter.limits().max_storage_buffer_binding_size;
        required_limits.max_storage_buffers_per_shader_stage =
            adapter.limits().max_storage_buffers_per_shader_stage;
        let (device, queue) = adapter
            .request_device(
                &wgpu::DeviceDescriptor {
                    label: Some("flexpart-gpu"),
                    required_features: requested_features,
                    required_limits,
                    memory_hints: wgpu::MemoryHints::Performance,
                },
                None,
            )
            .await?;
        #[cfg(all(test, windows))]
        keep_first_nvidia_test_device(&device, &adapter_info);

        Ok(Self {
            identity: std::sync::Arc::new(()),
            device,
            queue,
            adapter_info,
            fallback_requested: options.force_software_fallback,
        })
    }

    /// Adapter name reported by `wgpu` for diagnostics and provenance.
    #[must_use]
    pub fn device_name(&self) -> &str {
        &self.adapter_info.name
    }

    /// Backend selected by `wgpu` for this context.
    #[must_use]
    pub fn backend(&self) -> wgpu::Backend {
        self.adapter_info.backend
    }

    /// Complete adapter metadata used by machine-readable execution evidence.
    #[must_use]
    pub const fn adapter_info(&self) -> &wgpu::AdapterInfo {
        &self.adapter_info
    }

    /// Adapter device type reported by `wgpu` (software adapters report `Cpu`).
    #[must_use]
    pub const fn adapter_type(&self) -> wgpu::DeviceType {
        self.adapter_info.device_type
    }

    /// Whether the software fallback adapter was explicitly requested.
    #[must_use]
    pub const fn fallback_requested(&self) -> bool {
        self.fallback_requested
    }

    /// Whether the selected adapter is a software (CPU) rasterizer.
    ///
    /// Such adapters run the real WGSL shaders. Their timings must not be
    /// used as GPU performance values.
    #[must_use]
    pub fn is_software_adapter(&self) -> bool {
        adapter::is_software_adapter(&self.adapter_info)
    }

    /// Returns true when a filterable float 3-D sampled texture path is usable.
    #[must_use]
    pub fn supports_wind_texture_sampling(&self) -> bool {
        self.device
            .features()
            .contains(wgpu::Features::FLOAT32_FILTERABLE)
    }

    /// Load a WGSL shader from source and create a `ShaderModule`.
    pub fn load_shader(&self, label: &str, source: &str) -> wgpu::ShaderModule {
        self.device
            .create_shader_module(wgpu::ShaderModuleDescriptor {
                label: Some(label),
                source: wgpu::ShaderSource::Wgsl(source.into()),
            })
    }

    /// Create a compute pipeline from a shader module and entry point.
    pub fn create_compute_pipeline(
        &self,
        label: &str,
        shader: &wgpu::ShaderModule,
        entry_point: &str,
        bind_group_layouts: &[&wgpu::BindGroupLayout],
    ) -> wgpu::ComputePipeline {
        self.create_compute_pipeline_with_options(
            label,
            shader,
            entry_point,
            bind_group_layouts,
            wgpu::PipelineCompilationOptions::default(),
        )
    }

    /// Create a compute pipeline whose shader needs non-default compilation options.
    pub(crate) fn create_compute_pipeline_with_options(
        &self,
        label: &str,
        shader: &wgpu::ShaderModule,
        entry_point: &str,
        bind_group_layouts: &[&wgpu::BindGroupLayout],
        compilation_options: wgpu::PipelineCompilationOptions<'_>,
    ) -> wgpu::ComputePipeline {
        let layout = self
            .device
            .create_pipeline_layout(&wgpu::PipelineLayoutDescriptor {
                label: Some(&format!("{label}_layout")),
                bind_group_layouts,
                push_constant_ranges: &[],
            });

        self.device
            .create_compute_pipeline(&wgpu::ComputePipelineDescriptor {
                label: Some(label),
                layout: Some(&layout),
                module: shader,
                entry_point: Some(entry_point),
                compilation_options,
                cache: None,
            })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_gpu_context_creation() {
        // Skip if no GPU available (CI environment)
        let result = pollster::block_on(GpuContext::new());
        match result {
            Ok(ctx) => {
                assert!(!ctx.device_name().is_empty());
                println!("GPU: {} ({:?})", ctx.device_name(), ctx.backend());
            }
            Err(GpuError::NoAdapter) => {
                eprintln!("No GPU adapter found — skipping test");
            }
            Err(e) => panic!("Unexpected error: {e}"),
        }
    }
}
