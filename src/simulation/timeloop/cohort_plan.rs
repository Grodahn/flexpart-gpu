//! Deterministic memory plan that splits a logical particle population into cohorts (#575).
//!
//! Every resident cohort is one [`ForwardTimeLoopDriver`](super::ForwardTimeLoopDriver) with a
//! particle capacity of its own. The planner chooses the largest capacity that every per-buffer,
//! dispatch and budget limit admits, and then the largest number of cohorts that fit together.
//! It only calculates: it opens no device, allocates no population and does not schedule.
//!
//! The estimate covers the deterministic forward transport, and one cohort with turbulence on
//! canonical weather (#113 P7). It refuses every other feature.
//! `docs/cohort-planning.md` owns the memory model, the margins and the handoff to #577. #163 owns
//! the complete contract of cohort execution.

mod inventory;

pub use inventory::{ResourceLifetime, ResourceOwner, ResourcePlace};

use super::config::{ForwardDepositionOperators, ForwardTimeLoopConfig, ForwardTimeLoopMode};
use super::options::{is_compaction_enabled, is_validation_mode};
use super::sampling_order::TransportSamplingOrder;
use crate::gpu::meteorology::shared_wind::cell_index_order::INDEXED_SAMPLE_STORAGE_BUFFERS;
use crate::gpu::retirement_records::RetirementRecords;
use crate::gpu::workgroups_1d;
use crate::particle_identity::{LogicalParticleIdentityError, LogicalParticlePopulation};
use crate::simulation::weather::WeatherMemory;
use inventory::{
    observer_resources, resources, turbulence_resources, Resource, Space, CELL_INDEX_SLOT_ORDER,
};
use serde::Serialize;
use std::ops::Range;
use thiserror::Error;

/// Policy ceiling of one buffer and one storage binding [bytes], decimal gigabytes (#163).
/// It does not promise that a device supports this size: smaller device limits prevail.
pub const BUFFER_POLICY_CEILING_BYTES: u64 = 2_000_000_000;

/// Invocations per workgroup of every kernel that runs over particles or columns.
const WORKGROUP_SIZE: u32 = 64;
/// Storage bindings of the transport wind sampler, `SharedWindKernels::supported`.
const REQUIRED_STORAGE_BUFFERS: u32 = 11;
/// A step samples between two analyses.
const BRACKET_ANALYSES: u32 = 2;
/// The common heights need the ground and two model levels.
const MIN_LEVELS: u32 = 3;
const BASIS_POINTS: u16 = 10_000;

/// Rejected planning request. No error is ever answered with a smaller population.
#[derive(Debug, PartialEq, Eq, Error)]
pub enum CohortPlanError {
    /// The run uses a feature whose resources the estimate does not contain.
    #[error("the cohort plan does not cover this feature: {0}")]
    UnsupportedFeature(&'static str),
    /// A run with turbulence is planned for one cohort only (#113 P7).
    #[error("a run with turbulence needs one cohort, this population needs {cohorts}: {limit}")]
    SeveralCohorts {
        /// Cohorts of the partition that the limits would require.
        cohorts: u64,
        /// Why one cohort does not hold the population.
        limit: LimitingConstraint,
    },
    /// The cell index order does not support this run (#618).
    #[error("cell index order of the transport sampler: {0}")]
    CellIndexOrder(&'static str),
    /// The complete population is outside the range of the logical identity (#168).
    #[error(transparent)]
    LogicalPopulation(#[from] LogicalParticleIdentityError),
    /// The retirement records cannot name every step.
    #[error("{intervals} transport intervals exceed the {max} that the retirement records name")]
    StepRange {
        /// Requested transport intervals.
        intervals: u64,
        /// Largest supported number.
        max: u64,
    },
    /// The device cannot bind the transport wind sampler.
    #[error(
        "transport needs {required} storage buffers per shader stage, the device has {available}"
    )]
    StorageBuffersPerStage {
        /// Bindings of the sampler.
        required: u32,
        /// Device limit.
        available: u32,
    },
    /// Unusable meteorology description.
    #[error("invalid meteorology residency: {0}")]
    Meteorology(&'static str),
    /// A margin or reserve leaves nothing, or is no valid share.
    #[error("the safety margin of the {0} leaves no usable bytes")]
    Margin(&'static str),
    /// A size does not fit in 64 bits.
    #[error("byte size of {0} overflows")]
    SizeOverflow(&'static str),
    /// Not even one particle fits.
    #[error("no cohort fits: {0}")]
    NoAdmissibleCohort(LimitingConstraint),
    /// The free host memory for prepared analyses was not free.
    #[error("the host cache changes the partition that it was planned for")]
    HostCachePartition,
}

/// Bytes that a limit keeps free, as an absolute size or as a share of the limit.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum SafetyMargin {
    /// Fixed number of bytes.
    Bytes(u64),
    /// Share in hundredths of a percent, rounded up to a whole byte.
    BasisPoints(u16),
}

impl SafetyMargin {
    /// Recommended margin of one buffer: 5 %. Requested sizes are exact, so it only covers what a
    /// backend or a later header adds to one buffer. It is a policy and not a measured value.
    pub const DEFAULT_PER_BUFFER: Self = Self::BasisPoints(500);

    fn of(self, limit: u64, name: &'static str) -> Result<u64, CohortPlanError> {
        let margin = match self {
            Self::Bytes(bytes) => Some(bytes),
            Self::BasisPoints(share) => u64::try_from(
                (u128::from(limit) * u128::from(share)).div_ceil(u128::from(BASIS_POINTS)),
            )
            .ok(),
        };
        margin
            .filter(|margin| *margin < limit)
            .ok_or(CohortPlanError::Margin(name))
    }
}

/// Configured memory of one kind and the part of it that no planned resource may use.
///
/// The budget is an explicit input. No portable interface reports free device memory.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct MemoryBudget {
    /// Memory that the run may use in total [bytes].
    pub configured_bytes: u64,
    /// Reserve for allocator blocks, pipelines and driver memory.
    pub reserve: SafetyMargin,
}

/// Host memory of the run.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize)]
pub struct HostMemory {
    /// Bytes that the caller holds independently of the cohorts, such as canonical snapshots and
    /// vertical geometry. The planner does not know the provider and takes the value as given.
    pub declared_fixed_bytes: u64,
    /// Limit for the declared and the planned bytes. `None` reports the estimate without a limit.
    pub budget: Option<MemoryBudget>,
}

/// Device limits that bound a cohort. Take them from the opened device, not from the adapter:
/// `GpuContext` requests only some adapter limits and leaves the others at the `WebGPU` default.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct CohortDeviceLimits {
    /// Largest buffer [bytes].
    pub max_buffer_size: u64,
    /// Largest storage binding [bytes].
    pub max_storage_buffer_binding_size: u64,
    /// Storage bindings of one compute stage.
    pub max_storage_buffers_per_shader_stage: u32,
    /// Workgroups in one dimension of a dispatch.
    pub max_compute_workgroups_per_dimension: u32,
}

impl From<&wgpu::Limits> for CohortDeviceLimits {
    fn from(limits: &wgpu::Limits) -> Self {
        Self {
            max_buffer_size: limits.max_buffer_size,
            max_storage_buffer_binding_size: limits.max_storage_buffer_binding_size,
            max_storage_buffers_per_shader_stage: limits.max_storage_buffers_per_shader_stage,
            max_compute_workgroups_per_dimension: limits.max_compute_workgroups_per_dimension,
        }
    }
}

/// Features of a forward run that need memory. A plan exists for [`Self::DETERMINISTIC`], with either
/// order of the transport sampler, and for [`Self::STANDARD`] with one cohort.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
#[allow(clippy::struct_excessive_bools)] // independent run options, each refused by name
pub struct CohortRunFeatures {
    /// Operator selection of the run.
    pub mode: ForwardTimeLoopMode,
    /// Active-particle compaction (`FLEXPART_GPU_COMPACTION`).
    pub compaction: bool,
    /// Separated turbulence kernels (`FLEXPART_GPU_VALIDATION`).
    pub separated_turbulence: bool,
    /// Host spatial sort.
    pub spatial_sort: bool,
    /// Readback of deposition probabilities.
    pub deposition_probabilities: bool,
    /// Concentration grids (`accumulate_concentration_grid`).
    pub concentration_output: bool,
    /// Dry and wet deposition of the driver. Deterministic advection never has them.
    pub deposition: ForwardDepositionOperators,
    /// Order of the slots in the transport sampler. The cell index order adds its buffers.
    pub sampling_order: TransportSamplingOrder,
    /// Fixed heights of the input observer (#520), 0 without an observer. Only with turbulence.
    pub observed_heights: u32,
}

impl CohortRunFeatures {
    /// Deterministic transport of one stable passive gas, without gridded output.
    pub const DETERMINISTIC: Self = Self {
        mode: ForwardTimeLoopMode::DeterministicAdvectionOnly,
        compaction: false,
        separated_turbulence: false,
        spatial_sort: false,
        deposition_probabilities: false,
        concentration_output: false,
        deposition: ForwardDepositionOperators::NONE,
        sampling_order: TransportSamplingOrder::Slot,
        observed_heights: 0,
    };

    /// Transport with turbulence, without deposition and gridded output (#113 P7).
    ///
    /// The plan needs [`MeteorologyResidency::with_pbl_surface`],
    /// [`MeteorologyResidency::with_air_density`] and one cohort. It counts memory. It does not say
    /// that the physics of such a run is complete.
    pub const STANDARD: Self = Self {
        mode: ForwardTimeLoopMode::Standard,
        ..Self::DETERMINISTIC
    };

    /// Features that a driver with this configuration has in this process. The driver reads the
    /// same environment switches. Gridded output is a separate call, so the caller names it.
    #[must_use]
    pub fn of_run(
        config: &ForwardTimeLoopConfig,
        mode: ForwardTimeLoopMode,
        concentration_output: bool,
    ) -> Self {
        Self {
            mode,
            compaction: is_compaction_enabled(),
            separated_turbulence: is_validation_mode(),
            spatial_sort: config.spatial_sort.is_some(),
            deposition_probabilities: config.collect_deposition_probabilities_each_step,
            concentration_output,
            deposition: match mode {
                ForwardTimeLoopMode::Standard => config.deposition,
                ForwardTimeLoopMode::DeterministicAdvectionOnly => ForwardDepositionOperators::NONE,
            },
            sampling_order: config.transport_sampling_order,
            observed_heights: 0,
        }
    }

    /// Count the lanes and the readback of a
    /// [`ForwardInputObserver`](super::ForwardInputObserver) with `heights` fixed heights.
    #[must_use]
    pub const fn with_input_observer(mut self, heights: u32) -> Self {
        self.observed_heights = heights;
        self
    }

    /// Refuse what the cohort scheduler cannot run. A plan for turbulence is no permission to run
    /// it in cohorts.
    pub(super) fn require_supported(self) -> Result<(), CohortPlanError> {
        if self.mode != ForwardTimeLoopMode::DeterministicAdvectionOnly {
            return Err(CohortPlanError::UnsupportedFeature(
                "forward physics beyond deterministic advection",
            ));
        }
        self.require_counted()
    }

    /// Refuse a run whose resources the plan does not contain.
    fn require_planned(self, met: &MeteorologyResidency) -> Result<(), CohortPlanError> {
        self.require_counted()?;
        match self.mode {
            ForwardTimeLoopMode::DeterministicAdvectionOnly => Ok(()),
            ForwardTimeLoopMode::Standard => self.require_planned_turbulence(met),
        }
    }

    fn require_planned_turbulence(self, met: &MeteorologyResidency) -> Result<(), CohortPlanError> {
        if self.sampling_order != TransportSamplingOrder::Slot {
            return Err(CohortPlanError::CellIndexOrder(
                "only deterministic forward advection",
            ));
        }
        if !met.pbl_surface {
            return Err(CohortPlanError::UnsupportedFeature(
                "turbulence without the PBL grids of the weather stream",
            ));
        }
        if !met.tropopause {
            return Err(CohortPlanError::UnsupportedFeature(
                "turbulence without the tropopause of the weather stream",
            ));
        }
        if !met.air_density {
            return Err(CohortPlanError::UnsupportedFeature(
                "turbulence without the air density of the weather stream",
            ));
        }
        // Only the scheduler waits for every step, and it does not run turbulence.
        if met.preparation_between_steps {
            return Err(CohortPlanError::UnsupportedFeature(
                "turbulence with a preparation between two steps",
            ));
        }
        Ok(())
    }

    /// Refuse features without any row in the inventory.
    fn require_counted(self) -> Result<(), CohortPlanError> {
        // Without `..`, so that a new feature does not compile until it is planned or refused.
        let Self {
            // The callers decide about it.
            mode: _,
            compaction,
            separated_turbulence,
            spatial_sort,
            deposition_probabilities,
            concentration_output,
            deposition,
            // Planned by the inventory.
            sampling_order: _,
            observed_heights,
        } = self;
        for (active, name) in [
            (
                observed_heights > 0 && self.mode != ForwardTimeLoopMode::Standard,
                "input observer without turbulence",
            ),
            (compaction, "particle compaction"),
            (separated_turbulence, "separated turbulence kernels"),
            (spatial_sort, "host spatial sort"),
            (deposition_probabilities, "deposition probability output"),
            (concentration_output, "concentration output"),
            (deposition.dry, "dry deposition"),
            (deposition.wet, "wet deposition"),
        ] {
            if active {
                return Err(CohortPlanError::UnsupportedFeature(name));
            }
        }
        Ok(())
    }
}

/// Whether the resident cohorts use one set of prepared analyses.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum MeteorologyOwnership {
    /// All drivers are opened with `ForwardTimeLoopDriver::new_on_context` on one context and
    /// adopt each bracket through one `CanonicalMeteorologySlot`, as `m1-scale-run` does.
    SharedBracket,
    /// Every driver prepares its own analyses, for example because each has its own context.
    ReplicatedPerCohort,
}

/// Prepared analyses that exist at the same time.
#[allow(clippy::struct_excessive_bools)] // independent requests of a run, serialized by name
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct MeteorologyResidency {
    /// Columns in X of the meteorological grid, which is also the release grid.
    pub nx: u32,
    /// Columns in Y.
    pub ny: u32,
    /// Common heights including the artificial ground, one more than the model levels.
    pub levels: u32,
    /// Shared or replicated preparation.
    pub ownership: MeteorologyOwnership,
    /// Analyses that stay prepared: two for a bracket. A lookahead on the device would add its own.
    /// The one of the weather stream (#573) works on the host and adds none.
    pub resident_analyses: u32,
    /// Analyses that are loaded while all resident ones still exist. One is the safe value for a
    /// change of bracket, because the device frees a dropped analysis only after its last step.
    pub loading_analyses: u32,
    /// Analyses that a weather cache keeps in addition to the resident and loading ones (#572).
    pub cached_analyses: u32,
    /// Host budget of this cache: snapshots and geometry [bytes].
    pub cached_host_bytes: u64,
    /// Whether the caller keeps the native uploads instead of calling
    /// `PreparedSharedHeightW::release_native_uploads`.
    pub native_uploads_retained: bool,
    /// Whether each analysis also has air density and its gradient (#625).
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub air_density: bool,
    /// Whether each analysis also has the derived PBL grids (#667).
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub pbl_surface: bool,
    /// Whether each analysis also has the tropopause height (#651).
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub tropopause: bool,
    /// Whether each analysis is prepared and confirmed while no step of any resident cohort is in
    /// flight. See [`Self::with_preparation_between_steps`].
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub preparation_between_steps: bool,
}

impl MeteorologyResidency {
    /// One bracket for all resident cohorts, with released native uploads and one analysis loading.
    #[must_use]
    pub const fn shared_bracket(nx: u32, ny: u32, levels: u32) -> Self {
        Self {
            nx,
            ny,
            levels,
            ownership: MeteorologyOwnership::SharedBracket,
            resident_analyses: BRACKET_ANALYSES,
            loading_analyses: 1,
            cached_analyses: 0,
            cached_host_bytes: 0,
            native_uploads_retained: false,
            air_density: false,
            pbl_surface: false,
            tropopause: false,
            preparation_between_steps: false,
        }
    }

    /// State that the uploads of a weather preparation never meet those of a release (#663).
    ///
    /// Valid only if one task alternates between
    /// [`WeatherStream::next_bracket`](crate::simulation::weather::WeatherStream::next_bracket) and
    /// [`CohortBatch::run_timestep`](super::cohorts::CohortBatch::run_timestep). The first returns
    /// after the device has confirmed the preparation and its native uploads are released. The
    /// second returns after the ledger readback of every cohort, which waits for all their steps.
    /// A driver outside of a `CohortBatch` returns with its step in flight, so it must not use this.
    ///
    /// Only the device estimate changes. Without this call both groups are added.
    #[must_use]
    pub const fn with_preparation_between_steps(mut self) -> Self {
        self.preparation_between_steps = true;
        self
    }

    /// Count the fields of
    /// [`WeatherStream::with_air_density`](crate::simulation::weather::WeatherStream::with_air_density).
    /// Call it before [`Self::with_weather_cache`], whose entries then have them too.
    #[must_use]
    pub const fn with_air_density(mut self) -> Self {
        self.air_density = true;
        self
    }

    /// Count the grids and the tropopause of
    /// [`WeatherStream::with_pbl_surface`](crate::simulation::weather::WeatherStream::with_pbl_surface).
    /// Call it before [`Self::with_weather_cache`], whose entries then have them too.
    #[must_use]
    pub const fn with_pbl_surface(mut self) -> Self {
        self.pbl_surface = true;
        self.with_tropopause()
    }

    /// Count the field of
    /// [`WeatherStream::with_tropopause`](crate::simulation::weather::WeatherStream::with_tropopause).
    /// Call it before [`Self::with_weather_cache`], whose entries then have it too.
    #[must_use]
    pub const fn with_tropopause(mut self) -> Self {
        self.tropopause = true;
        self
    }

    /// Add the cache of a [`WeatherStream`](crate::simulation::weather::WeatherStream) with this
    /// budget, for a run that needs `horizon` analyses.
    ///
    /// The cache shares its entries with the bracket. When the last analysis is loaded, at most
    /// `horizon - 1` others exist. So the part of the horizon that the resident and loading
    /// analyses already cover is not counted again.
    ///
    /// # Errors
    /// Rejects a grid whose size overflows.
    pub fn with_weather_cache(
        self,
        budget: WeatherMemory,
        horizon: u32,
    ) -> Result<Self, CohortPlanError> {
        let analysis = inventory::prepared_analysis_bytes(&self)?;
        let counted = self.resident_analyses.saturating_add(self.loading_analyses);
        let uncounted = horizon.saturating_sub(counted);
        let admitted = budget.gpu_bytes.checked_div(analysis).unwrap_or(0);
        let cached = u32::try_from(admitted).map_or(uncounted, |n| n.min(uncounted));
        let keeps_any = cached > 0 && budget.host_bytes > 0;
        Ok(Self {
            cached_analyses: if keeps_any { cached } else { 0 },
            cached_host_bytes: if keeps_any { budget.host_bytes } else { 0 },
            ..self
        })
    }

    /// Analyses that the cache of [`Self::with_weather_cache`] can keep within both of its budgets, each
    /// with `analysis_host_bytes` on the host.
    ///
    /// # Errors
    /// Rejects a grid whose size overflows.
    pub fn complete_cache_entries(
        &self,
        budget: WeatherMemory,
        analysis_host_bytes: u64,
        horizon: u32,
    ) -> Result<u32, CohortPlanError> {
        let fitting = |bytes: u64, one: u64| bytes.checked_div(one).unwrap_or(0);
        let on_device = fitting(budget.gpu_bytes, inventory::prepared_analysis_bytes(self)?);
        let entries = on_device.min(fitting(budget.host_bytes, analysis_host_bytes));
        Ok(u32::try_from(entries).map_or(horizon, |entries| entries.min(horizon)))
    }

    fn columns(&self) -> Result<u64, CohortPlanError> {
        let columns = u64::from(self.nx) * u64::from(self.ny);
        // The kernels count columns and wind nodes with 32 bits.
        if columns
            .checked_mul(u64::from(self.levels))
            .is_none_or(|nodes| nodes > u64::from(u32::MAX))
        {
            return Err(CohortPlanError::SizeOverflow("meteorology nodes"));
        }
        Ok(columns)
    }

    /// Whether these can be the analyses of one `WeatherStream`: it shares the bracket, loads one
    /// analysis and releases the native uploads, which includes the wait for the device. The
    /// loading one also stands for the third analysis that remains during the transport.
    fn is_bracket_of_a_stream(&self) -> bool {
        self.ownership == MeteorologyOwnership::SharedBracket
            && self.loading_analyses > 0
            && !self.native_uploads_retained
    }

    fn validate(&self, limits: CohortDeviceLimits) -> Result<(), CohortPlanError> {
        let columns = self.columns()?;
        let groups = columns.div_ceil(u64::from(WORKGROUP_SIZE));
        let problem = if columns == 0 || self.levels < MIN_LEVELS {
            "the grid needs columns, a ground level and two model levels"
        } else if self.resident_analyses < BRACKET_ANALYSES {
            "a bracket needs two resident analyses"
        } else if groups > u64::from(limits.max_compute_workgroups_per_dimension) {
            "the wind preparation exceeds the workgroups of one dispatch dimension"
        } else if self.preparation_between_steps && !self.is_bracket_of_a_stream() {
            "only the shared bracket of a weather stream is prepared between two steps"
        } else {
            return Ok(());
        };
        Err(CohortPlanError::Meteorology(problem))
    }
}

/// Complete input of one plan.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct CohortPlanRequest {
    /// Complete logical population of the simulation, never one cohort.
    pub logical_particles: u64,
    /// Transport intervals of the horizon, without the closing boundary step.
    pub transport_intervals: u64,
    /// Operators and outputs of the run.
    pub features: CohortRunFeatures,
    /// Prepared weather that is resident with the particles.
    pub meteorology: MeteorologyResidency,
    /// Limits of the opened device.
    pub device_limits: CohortDeviceLimits,
    /// Margin below the cap of each single buffer and binding.
    pub per_buffer_margin: SafetyMargin,
    /// Device memory for the sum of all resources.
    pub gpu_budget: MemoryBudget,
    /// Host memory, which has its own budget.
    pub host: HostMemory,
}

/// Kind of limit that stopped a larger cohort or a larger batch.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case", tag = "kind", content = "resource")]
pub enum LimitingResource {
    /// Effective cap of one storage binding, reached by this resource.
    StorageBinding(&'static str),
    /// Effective cap of one buffer, reached by this resource.
    BufferAllocation(&'static str),
    /// Workgroups of a dispatch over all particle slots.
    DispatchWorkgroups,
    /// Aggregate device memory after the reserve.
    GpuBudget,
    /// Aggregate host memory after the reserve.
    HostBudget,
}

/// The first limit that the next larger choice would break. Bytes, except for a dispatch, which
/// counts the workgroups of its largest dimension.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct LimitingConstraint {
    /// Broken limit.
    pub limit: LimitingResource,
    /// Need of the next larger choice.
    pub required: u64,
    /// Usable amount after margin or reserve.
    pub available: u64,
}

impl std::fmt::Display for LimitingConstraint {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(
            f,
            "{:?} requires {} and has {}",
            self.limit, self.required, self.available
        )
    }
}

/// Per-buffer caps after the policy ceiling, the device limits and the margin [bytes].
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct EffectiveBufferCaps {
    /// Policy ceiling before any margin.
    pub policy_ceiling_bytes: u64,
    /// Margin below the smaller of policy and buffer limit.
    pub allocation_margin_bytes: u64,
    /// Largest planned buffer.
    pub allocation_bytes: u64,
    /// Margin below the smallest of policy, buffer and binding limit.
    pub storage_binding_margin_bytes: u64,
    /// Largest planned storage binding.
    pub storage_binding_bytes: u64,
}

impl EffectiveBufferCaps {
    fn new(limits: CohortDeviceLimits, margin: SafetyMargin) -> Result<Self, CohortPlanError> {
        let allocation = BUFFER_POLICY_CEILING_BYTES.min(limits.max_buffer_size);
        let binding = allocation.min(limits.max_storage_buffer_binding_size);
        let allocation_margin_bytes = margin.of(allocation, "buffer allocation")?;
        let storage_binding_margin_bytes = margin.of(binding, "storage binding")?;
        Ok(Self {
            policy_ceiling_bytes: BUFFER_POLICY_CEILING_BYTES,
            allocation_margin_bytes,
            allocation_bytes: allocation - allocation_margin_bytes,
            storage_binding_margin_bytes,
            storage_binding_bytes: binding - storage_binding_margin_bytes,
        })
    }
}

/// One resource at the planned capacity.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct ResourceEstimate {
    /// Name in `docs/cohort-planning.md`.
    pub name: &'static str,
    /// Counted once, or once per resident cohort.
    pub owner: ResourceOwner,
    /// When it exists.
    pub lifetime: ResourceLifetime,
    /// Where it exists.
    pub place: ResourcePlace,
    /// Number of equal buffers of one owner.
    pub buffers: u64,
    /// Bytes of one buffer.
    pub bytes_per_buffer: u64,
}

/// Estimated bytes in one kind of memory. Calculated from requested sizes, never measured.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct MemoryEstimate {
    /// Configured budget, if this memory has one.
    pub configured_bytes: Option<u64>,
    /// Part of the budget that stays unused by plan.
    pub reserve_bytes: u64,
    /// Resources that all resident cohorts share, including the loading of an analysis.
    pub shared_bytes: u64,
    /// What one full cohort holds during its complete horizon.
    pub cohort_resident_bytes: u64,
    /// Peak of one full cohort, including its largest transient phase.
    pub cohort_peak_bytes: u64,
    /// Part of the cohort peak that does not depend on the capacity.
    pub cohort_fixed_bytes: u64,
    /// The other part, divided by the capacity and rounded up.
    pub bytes_per_particle: u64,
    /// Largest sum over the shared and all cohort-owned resources of any resident batch. It is below
    /// the sum of the shared bytes and all cohort peaks if the request excludes a coincidence.
    pub batch_peak_bytes: u64,
}

/// Partition of the population into cohorts and resident batches, with its memory estimate.
///
/// Cohort `i` owns the contiguous logical indices of [`Self::cohort`]. A batch completes the whole
/// horizon before the next one starts. Only the last cohort can be smaller, and its driver has
/// exactly its own number of slots.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct CohortPlan {
    /// Identity of this report format.
    pub schema: &'static str,
    /// Complete logical population.
    pub logical_particles: u64,
    /// Particle slots of every cohort except possibly the last.
    pub cohort_capacity: u64,
    /// Number of cohorts.
    pub cohort_count: u64,
    /// Particles of the last cohort.
    pub last_cohort_particles: u64,
    /// Full cohorts that fit together. The last batch can hold a partial cohort in addition.
    pub resident_full_cohorts: u64,
    /// Largest number of cohorts in one batch.
    pub max_resident_cohorts: u64,
    /// Number of batches, which is the number of passes over the horizon.
    pub batch_count: u64,
    /// Why the capacity is not larger; `None` if one cohort holds the population.
    pub capacity_limit: Option<LimitingConstraint>,
    /// Why a batch is not larger; `None` if all cohorts are resident together.
    pub residency_limit: Option<LimitingConstraint>,
    /// Device limits of the request.
    pub device_limits: CohortDeviceLimits,
    /// Caps of one buffer and one binding.
    pub buffer_caps: EffectiveBufferCaps,
    /// Meteorology of the request.
    pub meteorology: MeteorologyResidency,
    /// Device memory.
    pub gpu: MemoryEstimate,
    /// Host memory. `shared_bytes` contains the bytes that the caller declared.
    pub host: MemoryEstimate,
    /// Every resource at the planned capacity.
    pub resources: Vec<ResourceEstimate>,
    /// Conditions under which the estimate holds.
    pub assumptions: Vec<&'static str>,
}

/// Conditions that the planner cannot check.
const ASSUMPTIONS: &[&str] = &[
    "sizes are requested bytes; the reserve must cover allocator blocks, pipelines and driver memory",
    "staging memory counts against the device and the host budget, because wgpu names no heap",
    "upload transients of all resident cohorts coincide, and one release can fill a whole cohort",
    "release and weather uploads coincide on the device unless meteorology.preparation_between_steps is true",
    "a batch is dropped and the device is polled before the next batch is allocated",
    "a shared bracket needs drivers on one context that adopt it through one slot",
    "the host result of a cohort run (96 bytes per logical particle) is part of the declared bytes",
];

/// Further conditions of a run with turbulence.
const TURBULENCE_ASSUMPTIONS: &[&str] = &[
    "host wind and surface fields of the step input are part of the declared bytes",
    "memory only: turbulence is not scientifically complete",
];

impl CohortPlan {
    /// Calculate the plan. The same request always gives the same plan.
    ///
    /// # Errors
    /// Refuses unsupported features, invalid inputs, overflowing sizes and limits that do not even
    /// admit one particle. It never reduces the population.
    pub fn new(request: &CohortPlanRequest) -> Result<Self, CohortPlanError> {
        request.features.require_planned(&request.meteorology)?;
        LogicalParticlePopulation::new(request.logical_particles)?;
        let max_intervals = RetirementRecords::MAX_STEPS as u64 - 1;
        if request.transport_intervals > max_intervals {
            return Err(CohortPlanError::StepRange {
                intervals: request.transport_intervals,
                max: max_intervals,
            });
        }
        let limits = request.device_limits;
        let met = &request.meteorology;
        let order = request.features.sampling_order;
        order
            .admit_plan(
                [met.nx, met.ny, met.levels],
                request.logical_particles,
                request.transport_intervals,
            )
            .map_err(CohortPlanError::CellIndexOrder)?;
        let required = match order {
            TransportSamplingOrder::Slot => REQUIRED_STORAGE_BUFFERS,
            TransportSamplingOrder::CellIndex => INDEXED_SAMPLE_STORAGE_BUFFERS,
        };
        if limits.max_storage_buffers_per_shader_stage < required {
            return Err(CohortPlanError::StorageBuffersPerStage {
                required,
                available: limits.max_storage_buffers_per_shader_stage,
            });
        }
        request.meteorology.validate(limits)?;
        let mut resources = resources(&request.meteorology, order)?;
        if request.features.mode == ForwardTimeLoopMode::Standard {
            resources.extend(turbulence_resources());
            if request.features.observed_heights > 0 {
                resources.extend(observer_resources(met, request.features.observed_heights)?);
            }
        }
        let model = MemoryModel {
            resources,
            caps: EffectiveBufferCaps::new(limits, request.per_buffer_margin)?,
            max_workgroups: limits.max_compute_workgroups_per_dimension,
            preparation_between_steps: request.meteorology.preparation_between_steps,
            gpu: Usable::new(Some(request.gpu_budget), 0, "device memory budget")?,
            host: Usable::new(
                request.host.budget,
                request.host.declared_fixed_bytes,
                "host memory budget",
            )?,
        };
        let plan = model.plan(request)?;
        match (request.features.mode, plan.capacity_limit) {
            // Only a population of several cohorts has a limit.
            (ForwardTimeLoopMode::Standard, Some(limit)) => Err(CohortPlanError::SeveralCohorts {
                cohorts: plan.cohort_count,
                limit,
            }),
            _ => Ok(plan),
        }
    }

    /// Order of the transport sampler whose buffers the plan contains.
    pub(super) fn sampling_order(&self) -> TransportSamplingOrder {
        let planned = |r: &ResourceEstimate| r.name == CELL_INDEX_SLOT_ORDER;
        if self.resources.iter().any(planned) {
            TransportSamplingOrder::CellIndex
        } else {
            TransportSamplingOrder::Slot
        }
    }

    /// Logical indices of cohort `index`, or `None` beyond the last one.
    #[must_use]
    pub fn cohort(&self, index: u64) -> Option<Range<u64>> {
        (index < self.cohort_count).then(|| {
            let start = index * self.cohort_capacity;
            start..(start + self.cohort_capacity).min(self.logical_particles)
        })
    }

    /// Indices of the cohorts in batch `index`, or `None` beyond the last one.
    #[must_use]
    pub fn batch(&self, index: u64) -> Option<Range<u64>> {
        (index < self.batch_count).then(|| {
            let start = index * self.resident_full_cohorts;
            let end = if index + 1 == self.batch_count {
                self.cohort_count
            } else {
                start + self.resident_full_cohorts
            };
            start..end
        })
    }
}

/// Usable bytes of one kind of memory. Without a budget the estimate has no limit.
struct Usable {
    configured: Option<u64>,
    reserve: u64,
    declared: u64,
}

impl Usable {
    fn new(
        budget: Option<MemoryBudget>,
        declared: u64,
        name: &'static str,
    ) -> Result<Self, CohortPlanError> {
        let reserve = budget.map_or(Ok(0), |budget| {
            budget.reserve.of(budget.configured_bytes, name)
        })?;
        Ok(Self {
            configured: budget.map(|budget| budget.configured_bytes),
            reserve,
            declared,
        })
    }

    fn bytes(&self) -> u64 {
        self.configured
            .map_or(u64::MAX, |configured| configured - self.reserve)
    }
}

/// Part of a run whose transient resources can exist together. `Run` resources are in every phase.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Phase {
    /// Nothing excludes a preparation during a step.
    Unordered,
    /// One analysis is loaded while no step is in flight.
    Preparation,
    /// Steps, ledger and particle readback, without a preparation.
    Transport,
}

struct MemoryModel {
    resources: Vec<Resource>,
    caps: EffectiveBufferCaps,
    max_workgroups: u32,
    preparation_between_steps: bool,
    gpu: Usable,
    host: Usable,
}

const SPACES: [(Space, LimitingResource); 2] = [
    (Space::Gpu, LimitingResource::GpuBudget),
    (Space::Host, LimitingResource::HostBudget),
];

fn add(a: u64, b: u64) -> Result<u64, CohortPlanError> {
    a.checked_add(b)
        .ok_or(CohortPlanError::SizeOverflow("aggregate memory"))
}

fn multiply(a: u64, b: u64) -> Result<u64, CohortPlanError> {
    a.checked_mul(b)
        .ok_or(CohortPlanError::SizeOverflow("aggregate memory"))
}

impl MemoryModel {
    fn usable(&self, space: Space) -> &Usable {
        match space {
            Space::Gpu => &self.gpu,
            Space::Host => &self.host,
        }
    }

    fn sum(
        &self,
        space: Space,
        capacity: u64,
        select: impl Fn(&Resource) -> bool,
    ) -> Result<u64, CohortPlanError> {
        self.resources
            .iter()
            .filter(|resource| resource.place.counts_in(space) && select(resource))
            .try_fold(0, |sum, resource| add(sum, resource.total_bytes(capacity)?))
    }

    /// Phases whose maximum is the peak of this memory.
    ///
    /// The host always adds everything: a driver keeps the sampling geometry of its latest release
    /// until its next step, so on the host it does meet the next preparation.
    fn phases(&self, space: Space) -> &'static [Phase] {
        match space {
            Space::Gpu if self.preparation_between_steps => &[Phase::Preparation, Phase::Transport],
            Space::Gpu | Space::Host => &[Phase::Unordered],
        }
    }

    fn shared_bytes(&self, space: Space, phase: Phase) -> Result<u64, CohortPlanError> {
        // Shared resources do not depend on the capacity.
        let planned = self.sum(space, 0, |r| {
            r.owner == ResourceOwner::Shared
                && (r.lifetime == ResourceLifetime::Run || phase != Phase::Transport)
        })?;
        add(planned, self.usable(space).declared)
    }

    /// Peak of one cohort within `phase`, for the selected resources.
    fn cohort_peak(
        &self,
        space: Space,
        phase: Phase,
        capacity: u64,
        select: impl Fn(&Resource) -> bool,
    ) -> Result<u64, CohortPlanError> {
        use ResourceLifetime::{Construction, ParticleReadback, Preparation, Release, Run};
        let held = |lifetimes: &[ResourceLifetime]| {
            self.sum(space, capacity, |r| {
                r.owner == ResourceOwner::Cohort && lifetimes.contains(&r.lifetime) && select(r)
            })
        };
        if phase == Phase::Preparation {
            return held(&[Run, Preparation, Construction]);
        }
        let transient = held(&[Construction, Release])?.max(held(&[ParticleReadback])?);
        let kept: &[_] = match phase {
            Phase::Transport => &[Run],
            Phase::Unordered | Phase::Preparation => &[Run, Preparation],
        };
        add(held(kept)?, transient)
    }

    /// Bytes of a batch of full cohorts and an optional partial one in its largest phase.
    fn batch_peak(
        &self,
        space: Space,
        capacity: u64,
        full: u64,
        partial: Option<u64>,
    ) -> Result<u64, CohortPlanError> {
        self.phases(space).iter().try_fold(0, |peak, phase| {
            let cohort = |slots| self.cohort_peak(space, *phase, slots, |_| true);
            let cohorts = multiply(cohort(capacity)?, full)?;
            let partial = partial.map_or(Ok(0), cohort)?;
            let bytes = add(self.shared_bytes(space, *phase)?, add(cohorts, partial)?)?;
            Ok(peak.max(bytes))
        })
    }

    /// The first aggregate limit that a batch breaks.
    fn batch_violation(
        &self,
        capacity: u64,
        full: u64,
        partial: Option<u64>,
    ) -> Result<Option<LimitingConstraint>, CohortPlanError> {
        for (space, limit) in SPACES {
            let required = self.batch_peak(space, capacity, full, partial)?;
            let available = self.usable(space).bytes();
            if required > available {
                return Ok(Some(LimitingConstraint {
                    limit,
                    required,
                    available,
                }));
            }
        }
        Ok(None)
    }

    /// The first limit that a single cohort of `capacity` slots breaks. A capacity that breaks one
    /// also breaks it at every larger capacity, because all sizes are monotone.
    fn violation(&self, capacity: u64) -> Result<Option<LimitingConstraint>, CohortPlanError> {
        for resource in &self.resources {
            let required = resource.buffer_bytes(capacity)?;
            let binding = (
                LimitingResource::StorageBinding(resource.name),
                self.caps.storage_binding_bytes,
            );
            let allocation = (
                LimitingResource::BufferAllocation(resource.name),
                self.caps.allocation_bytes,
            );
            // The binding cap includes the allocation cap.
            let (limit, available) = match resource.place {
                ResourcePlace::DeviceStorage => binding,
                ResourcePlace::Staging => allocation,
                // Control buffers are a sum of small buffers and have no single size to compare.
                ResourcePlace::DeviceControl | ResourcePlace::Host => continue,
            };
            if required > available {
                return Ok(Some(LimitingConstraint {
                    limit,
                    required,
                    available,
                }));
            }
        }
        let slots = u32::try_from(capacity)
            .map_err(|_| CohortPlanError::SizeOverflow("cohort capacity"))?;
        let [x, y] = workgroups_1d(slots, WORKGROUP_SIZE);
        if x.max(y) > self.max_workgroups {
            return Ok(Some(LimitingConstraint {
                limit: LimitingResource::DispatchWorkgroups,
                required: u64::from(x.max(y)),
                available: u64::from(self.max_workgroups),
            }));
        }
        self.batch_violation(capacity, 1, None)
    }

    /// Largest capacity up to `population`, and the limit that stops the next one.
    fn capacity(
        &self,
        population: u64,
    ) -> Result<(u64, Option<LimitingConstraint>), CohortPlanError> {
        if let Some(constraint) = self.violation(1)? {
            return Err(CohortPlanError::NoAdmissibleCohort(constraint));
        }
        let Some(mut limit) = self.violation(population)? else {
            return Ok((population, None));
        };
        let (mut admitted, mut refused) = (1, population);
        while refused - admitted > 1 {
            let middle = admitted + (refused - admitted) / 2;
            match self.violation(middle)? {
                None => admitted = middle,
                Some(constraint) => (refused, limit) = (middle, constraint),
            }
        }
        Ok((admitted, Some(limit)))
    }

    /// Full cohorts that fit together. One always fits, because `capacity` was admitted.
    fn resident_full_cohorts(&self, capacity: u64) -> Result<u64, CohortPlanError> {
        let mut resident = u64::MAX;
        for (space, _) in SPACES {
            for phase in self.phases(space) {
                let shared = self.shared_bytes(space, *phase)?;
                let free = self.usable(space).bytes().saturating_sub(shared);
                let cohort = self.cohort_peak(space, *phase, capacity, |_| true)?;
                resident = resident.min(free / cohort);
            }
        }
        Ok(resident)
    }

    fn estimate(
        &self,
        space: Space,
        capacity: u64,
        batches: [(u64, Option<u64>); 2],
    ) -> Result<MemoryEstimate, CohortPlanError> {
        let usable = self.usable(space);
        // One cohort and the shared resources are reported by themselves, so without an exclusion.
        let cohort_peak = |select: fn(&Resource) -> bool| {
            self.cohort_peak(space, Phase::Unordered, capacity, select)
        };
        let cohort_peak_bytes = cohort_peak(|_| true)?;
        let scaled = cohort_peak(Resource::grows_with_capacity)?;
        let [first, last] =
            batches.map(|(full, partial)| self.batch_peak(space, capacity, full, partial));
        Ok(MemoryEstimate {
            configured_bytes: usable.configured,
            reserve_bytes: usable.reserve,
            shared_bytes: self.shared_bytes(space, Phase::Unordered)?,
            cohort_resident_bytes: self.sum(space, capacity, |r| {
                r.owner == ResourceOwner::Cohort && r.lifetime == ResourceLifetime::Run
            })?,
            cohort_peak_bytes,
            cohort_fixed_bytes: cohort_peak_bytes - scaled,
            bytes_per_particle: scaled.div_ceil(capacity),
            batch_peak_bytes: first?.max(last?),
        })
    }

    fn plan(self, request: &CohortPlanRequest) -> Result<CohortPlan, CohortPlanError> {
        let population = request.logical_particles;
        let (capacity, capacity_limit) = self.capacity(population)?;
        let full = population / capacity;
        let partial = Some(population % capacity).filter(|rest| *rest > 0);
        let cohort_count = full + u64::from(partial.is_some());
        let resident = self.resident_full_cohorts(capacity)?.min(full);

        // The partial cohort joins the last batch whenever it fits there, which saves a complete
        // pass over the horizon.
        let mut last = full - (full.div_ceil(resident) - 1) * resident;
        let mut batch_count = full.div_ceil(resident);
        if partial.is_some() && self.batch_violation(capacity, last, partial)?.is_some() {
            batch_count += 1;
            last = 0;
        }
        let residency_limit = if batch_count == 1 {
            None
        } else if resident < full {
            self.batch_violation(capacity, resident + 1, None)?
        } else {
            self.batch_violation(capacity, resident, partial)?
        };
        let batches = [(resident.min(full - last).max(last), None), (last, partial)];
        Ok(CohortPlan {
            schema: "flexpart-gpu.cohort-plan.v1",
            logical_particles: population,
            cohort_capacity: capacity,
            cohort_count,
            last_cohort_particles: partial.unwrap_or(capacity),
            resident_full_cohorts: resident,
            max_resident_cohorts: resident.max(last + u64::from(partial.is_some())),
            batch_count,
            capacity_limit,
            residency_limit,
            device_limits: request.device_limits,
            buffer_caps: self.caps,
            meteorology: request.meteorology,
            gpu: self.estimate(Space::Gpu, capacity, batches)?,
            host: self.estimate(Space::Host, capacity, batches)?,
            resources: self
                .resources
                .iter()
                .map(|resource| {
                    Ok(ResourceEstimate {
                        name: resource.name,
                        owner: resource.owner,
                        lifetime: resource.lifetime,
                        place: resource.place,
                        buffers: resource.buffers,
                        bytes_per_buffer: resource.buffer_bytes(capacity)?,
                    })
                })
                .collect::<Result<_, CohortPlanError>>()?,
            assumptions: match request.features.mode {
                ForwardTimeLoopMode::DeterministicAdvectionOnly => ASSUMPTIONS.to_vec(),
                ForwardTimeLoopMode::Standard => [ASSUMPTIONS, TURBULENCE_ASSUMPTIONS].concat(),
            },
        })
    }
}

#[cfg(test)]
mod tests;
