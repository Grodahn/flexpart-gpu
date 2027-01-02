//! Forward run state, resource lifetime and public lifecycle facade.

use std::sync::Arc;

use crate::config::SpeciesConfig;
use crate::coords::GridDomain;
#[cfg(test)]
use crate::gpu::advection_resident::ResidentAdvectionStep;
use crate::gpu::advection_resident::{
    ResidentAdvectionKernels, ResidentTransportScratch, ResidentTransportStatus,
};
use crate::gpu::buffers::wait_for_submission;
use crate::gpu::retirement_records::RetirementRecords;
use crate::gpu::turbulence_inputs::TurbulenceSampling;
use crate::gpu::turbulence_top::TurbulenceTopKernel;
use crate::gpu::{
    AdvectionDualWindDispatchKernel, CompactionBuffers, CompactionPipelines, DecayDispatchKernel,
    DualWindBuffers, GpuContext, HannaDispatchKernel, HannaParamsOutputBuffer,
    LangevinDispatchKernel, LangevinFusedDispatchKernel, ParticleBuffers, PblBuffers,
    PblDiagnosticsDispatchKernel, SurfaceFieldBuffer, WindSamplingPath,
};
use crate::particles::ParticleStore;
use crate::physics::PhiloxCounter;
use crate::release::ReleaseManager;
use crate::release::{validate_release_bindings, LegacyReleaseConfig, ReleaseError, ReleaseSpec};
use crate::release_injection::{
    AdmittedReleaseAllocation, ForwardReleaseSchedule, ReleaseAllocationInput,
    ReleaseInjectionError,
};
use crate::simulation::timeloop::config::{
    validate_config, ForwardDepositionOperators, ForwardTimeLoopConfig, ForwardTimeLoopMode,
    ForwardXDisplacementScaling,
};
use crate::simulation::timeloop::error::{DeviceFailureLatch, TimeLoopError};
use crate::simulation::timeloop::forcing::ForwardStepForcing;
use crate::simulation::timeloop::meteorology::MetTimeBracket;
use crate::simulation::timeloop::options::{is_compaction_enabled, is_validation_mode};
use crate::simulation::timeloop::reports::ForwardStepReport;
use crate::simulation::timeloop::sampling_order::TransportSamplingOrder;
use crate::simulation::timeloop::turbulence::require_accepted_samples;

mod deposition;
mod forcing;
mod ledger;
pub(super) use ledger::{BoundaryInventory, LedgerBufferBytes};
#[cfg(test)]
pub(crate) use ledger::{
    LedgerFault, ALL_SUMS, EXIT_SUM, FLAGS_WORD, MASS_WORD, TEST_LEDGER_FAULT, TEST_MISSING_AUDIT,
};
mod input_observer;
#[cfg(any(test, feature = "timestep-diagnostic-630"))]
mod local_steps;
#[cfg(any(test, feature = "timestep-diagnostic-630"))]
pub use local_steps::{LocalStepInterval, LocalStepLane};
mod meteorology;
mod observation;
#[cfg(test)]
pub(crate) use input_observer::TEST_WITHOUT_DENSITY;
pub use input_observer::{ForwardFieldSample, ForwardInputObserver};
pub use observation::{
    FieldRange, ForwardInputObservation, ForwardLaneObservation, ForwardWeatherObservation,
};
mod operators;
mod output;
pub use output::ProvisionalOutput;
mod particles;
mod timestep;

/// Forward-mode integration driver orchestrating per-timestep GPU dispatch.
///
/// All GPU buffers and dispatch kernels are pre-allocated at construction time
/// (O-06) based on the known `particle_capacity` and grid dimensions. This
/// eliminates per-step `ensure_*` lazy-init checks.
pub struct ForwardTimeLoopDriver {
    config: ForwardTimeLoopConfig,
    mode: ForwardTimeLoopMode,
    #[cfg(test)]
    test_prescribed_release: bool,
    /// Submitted steps that initialized a turbulent release, in ascending order. Only for the text
    /// of a refusal (#650).
    turbulent_release_steps: Vec<u32>,
    #[cfg(test)]
    last_operator_trace: std::cell::RefCell<Vec<&'static str>>,
    current_time_seconds: i64,
    end_time_seconds: i64,
    step_index: usize,
    philox_counter: PhiloxCounter,
    release_manager: ForwardReleaseSchedule,
    release_identity: Option<crate::particle_identity::LogicalReleaseIdentity>,
    transport_settling: Option<super::settling::TransportSettlingRoute>,
    release_grid: GridDomain,
    particle_store: ParticleStore,
    /// Owned alone, or shared with the caller of [`Self::new_on_context`].
    gpu_context: Arc<GpuContext>,
    particle_buffers: ParticleBuffers,
    release_producer: crate::gpu::release::ReleaseProducer,
    mass_ledger: ledger::ForwardMassLedger,
    ledger_duration_seconds: i64,
    latest_submitted_ledger_step: Option<u32>,
    /// Set by the first error after a production step was submitted, and never cleared. The step
    /// has already changed the particles, so the run has no valid result any more (#511).
    run_failed: bool,
    next_production_slot: usize,
    /// Released particles of the latest submitted step: their number and their device payload.
    latest_release: Option<(usize, Option<wgpu::Buffer>)>,
    resident_advection_kernels: ResidentAdvectionKernels,
    /// Never replaced or cleared, so a transport failure ends the run (#510).
    transport_status: ResidentTransportStatus,
    retirement_records: RetirementRecords,
    /// Intermediate values of the transport, from the first canonical step to the end of the run.
    transport_scratch: Option<ResidentTransportScratch>,
    canonical_run_target: super::meteorology::CanonicalRunTarget,
    #[cfg(test)]
    latest_advection: Option<ResidentAdvectionStep>,
    /// Dual-time wind buffers: t0 and t1 uploaded once per met bracket,
    /// GPU interpolates inline using `alpha` (O-02 / Tier 1.2).
    /// Remains `Option` because the 3-D wind grid shape is only known at
    /// the first met bracket upload.
    dual_wind_buffers: Option<DualWindBuffers>,
    /// Pre-allocated dual-wind advection kernel; sampling path resolved from
    /// GPU capabilities at construction time.
    dual_wind_dispatch_kernel: AdvectionDualWindDispatchKernel,
    /// Met bracket tracking: lower bound [s since epoch].
    current_met_t0_seconds: Option<i64>,
    /// Met bracket tracking: upper bound [s since epoch].
    current_met_t1_seconds: Option<i64>,
    /// PBL diagnostics compute kernel (O-04 GPU PBL path).
    pbl_dispatch_kernel: PblDiagnosticsDispatchKernel,
    /// GPU buffer for packed surface meteorological fields (O-04 GPU PBL path).
    surface_field_buffer: SurfaceFieldBuffer,
    /// Double-buffered PBL state (ping-pong A/B, O-03 pipeline overlap).
    /// While the GPU reads from one slot, the CPU can upload the next
    /// step's PBL to the other slot without a data hazard.
    pbl_buffers: [PblBuffers; 2],
    /// Index into `pbl_buffers` for the current CPU write target (alternates 0 ↔ 1).
    pbl_write_index: usize,
    /// The in-flight step that has not yet been waited on. A confirmed device wait clears
    /// it, and so does a readback, which waits for a later submission.
    pending_submission: Option<wgpu::SubmissionIndex>,
    /// Refuses further work once a device wait has timed out.
    device_failure: DeviceFailureLatch,
    /// `true` when running the full multi-dispatch validation path
    /// (`FLEXPART_GPU_VALIDATION=1`). Uses separated Hanna → Langevin
    /// dispatches so intermediate buffers can be inspected.
    /// Production path uses the fused Hanna+Langevin kernel instead.
    validation_mode: bool,
    /// Fused Hanna+Langevin dispatch kernel (production path).
    /// `None` in validation mode.
    langevin_fused_dispatch_kernel: Option<LangevinFusedDispatchKernel>,
    /// Boundary-layer values at the particles, from the first step with turbulence.
    turbulence_sampling: Option<TurbulenceSampling>,
    /// Absent without turbulence.
    turbulence_top_kernel: Option<TurbulenceTopKernel>,
    /// Diagnostic run of #630 with several local steps in an interval. Never in a production build.
    #[cfg(any(test, feature = "timestep-diagnostic-630"))]
    local_steps: Option<local_steps::LocalSteps>,
    /// Intermediate Hanna output buffer (validation path only).
    hanna_params_output: Option<HannaParamsOutputBuffer>,
    /// Separated Hanna kernel (validation path only).
    hanna_dispatch_kernel: Option<HannaDispatchKernel>,
    /// Separated Langevin kernel (validation path only).
    langevin_dispatch_kernel: Option<LangevinDispatchKernel>,
    /// Dry deposition resources; `None` when the run disables the operator.
    dry_deposition: Option<deposition::DryDeposition>,
    /// Wet deposition resources; `None` when the run disables the operator.
    wet_deposition: Option<deposition::WetDeposition>,
    /// Radioactive decay kernel (both production and validation paths).
    decay_dispatch_kernel: DecayDispatchKernel,
    /// Whether active-particle compaction is enabled (O-07).
    /// Controlled by `FLEXPART_GPU_COMPACTION=1`.
    use_compaction: bool,
    /// Pre-allocated compaction pipelines (prefix-sum + gather/reorder).
    /// `None` when compaction is disabled.
    compaction_pipelines: Option<CompactionPipelines>,
    /// Pre-allocated compaction buffers (sized to `particle_capacity`).
    /// `None` when compaction is disabled.
    compaction_buffers: Option<CompactionBuffers>,
}

#[derive(Clone, Copy)]
struct CanonicalReleaseSources<'a> {
    releases: &'a [ReleaseSpec],
    species: &'a [SpeciesConfig],
    allocation: ReleaseAdmission<'a>,
}

/// Where the release schedule of a canonical run comes from.
#[derive(Clone, Copy)]
enum ReleaseAdmission<'a> {
    /// The run admits the complete population itself.
    Complete(ReleaseAllocationInput<'a>),
    /// One cohort of a population that its scheduler has admitted (#577).
    Cohort(&'a ForwardReleaseSchedule),
}

#[derive(Clone, Copy)]
enum ForwardSources<'a> {
    Canonical(CanonicalReleaseSources<'a>),
    LegacyDiagnostic(&'a [LegacyReleaseConfig]),
}

impl ForwardTimeLoopDriver {
    /// Construct the forward driver from canonical releases bound to the run species table.
    ///
    /// # Errors
    /// Returns an error if a source is incompatible with the run or GPU initialization fails.
    pub async fn new(
        config: ForwardTimeLoopConfig,
        releases: &[ReleaseSpec],
        species: &[SpeciesConfig],
        release_grid: GridDomain,
        particle_capacity: usize,
    ) -> Result<Self, TimeLoopError> {
        Self::new_with_mode(
            config,
            releases,
            species,
            release_grid,
            particle_capacity,
            ForwardTimeLoopMode::Standard,
        )
        .await
    }

    /// Construct the same forward driver with an explicit run-owned operator selection.
    ///
    /// Deterministic advection requires one canonical release and a stable passive gas.
    /// Use the canonical-only meteorology input to run without legacy surface fields.
    ///
    /// # Errors
    /// Rejects incompatible sources, species, or output settings before GPU initialization.
    pub async fn new_with_mode(
        config: ForwardTimeLoopConfig,
        releases: &[ReleaseSpec],
        species: &[SpeciesConfig],
        release_grid: GridDomain,
        particle_capacity: usize,
        mode: ForwardTimeLoopMode,
    ) -> Result<Self, TimeLoopError> {
        Self::from_specs(
            None,
            config,
            CanonicalReleaseSources {
                releases,
                species,
                allocation: ReleaseAdmission::Complete(ReleaseAllocationInput::Fresh),
            },
            release_grid,
            particle_capacity,
            mode,
        )
        .await
    }

    /// Construct the same canonical forward driver with an explicit allocation artifact.
    ///
    /// Persisted evidence requires a trusted receipt from the #108 bridge.
    /// The complete allocation is admitted before creating particle or GPU resources.
    ///
    /// # Errors
    /// Returns a typed release error for missing or incompatible allocation provenance,
    /// invalid authoritative inputs, or unsupported capacity and geometry.
    pub async fn new_with_allocation(
        config: ForwardTimeLoopConfig,
        releases: &[ReleaseSpec],
        species: &[SpeciesConfig],
        release_grid: GridDomain,
        particle_capacity: usize,
        mode: ForwardTimeLoopMode,
        allocation: ReleaseAllocationInput<'_>,
    ) -> Result<Self, TimeLoopError> {
        Self::from_specs(
            None,
            config,
            CanonicalReleaseSources {
                releases,
                species,
                allocation: ReleaseAdmission::Complete(allocation),
            },
            release_grid,
            particle_capacity,
            mode,
        )
        .await
    }

    /// Construct the driver of [`Self::new_with_mode`] on a context that the caller owns.
    ///
    /// This lets one process run several realizations, one after the other, on a single
    /// device. Buffers and kernels stay owned by each driver. Resources that carry a
    /// context identity are accepted only when they were created on this same context.
    ///
    /// # Errors
    /// Rejects the same inputs as [`Self::new_with_mode`]; it never creates a context.
    pub async fn new_on_context(
        gpu_context: Arc<GpuContext>,
        config: ForwardTimeLoopConfig,
        releases: &[ReleaseSpec],
        species: &[SpeciesConfig],
        release_grid: GridDomain,
        particle_capacity: usize,
        mode: ForwardTimeLoopMode,
    ) -> Result<Self, TimeLoopError> {
        Self::from_specs(
            Some(gpu_context),
            config,
            CanonicalReleaseSources {
                releases,
                species,
                allocation: ReleaseAdmission::Complete(ReleaseAllocationInput::Fresh),
            },
            release_grid,
            particle_capacity,
            mode,
        )
        .await
    }

    async fn from_specs(
        gpu_context: Option<Arc<GpuContext>>,
        config: ForwardTimeLoopConfig,
        sources: CanonicalReleaseSources<'_>,
        release_grid: GridDomain,
        particle_capacity: usize,
        mode: ForwardTimeLoopMode,
    ) -> Result<Self, TimeLoopError> {
        let CanonicalReleaseSources {
            releases, species, ..
        } = sources;
        Self::validate_sources(&config, releases, species, mode)?;
        Self::build(
            gpu_context,
            config,
            ForwardSources::Canonical(sources),
            release_grid,
            particle_capacity,
            mode,
        )
        .await
    }

    /// Construct the driver of one cohort, whose capacity is exactly the size of its range (#577).
    ///
    /// Everything else equals [`Self::new_on_context`] for the complete population.
    pub(super) async fn new_cohort(
        gpu_context: Arc<GpuContext>,
        config: ForwardTimeLoopConfig,
        releases: &[ReleaseSpec],
        species: &[SpeciesConfig],
        release_grid: GridDomain,
        mode: ForwardTimeLoopMode,
        schedule: &ForwardReleaseSchedule,
    ) -> Result<Self, TimeLoopError> {
        let capacity = schedule
            .pending_members()
            .and_then(|members| usize::try_from(members).ok())
            .ok_or(TimeLoopError::MassLedgerRange)?;
        Self::from_specs(
            Some(gpu_context),
            config,
            CanonicalReleaseSources {
                releases,
                species,
                allocation: ReleaseAdmission::Cohort(schedule),
            },
            release_grid,
            capacity,
            mode,
        )
        .await
    }

    /// Refuse sources that the selected mode cannot represent, without any device.
    pub(super) fn validate_sources(
        config: &ForwardTimeLoopConfig,
        releases: &[ReleaseSpec],
        species: &[SpeciesConfig],
        mode: ForwardTimeLoopMode,
    ) -> Result<(), TimeLoopError> {
        if mode == ForwardTimeLoopMode::DeterministicAdvectionOnly {
            let [tracer] = species else {
                return Err(TimeLoopError::DeterministicAdvection(
                    "exactly one species required",
                ));
            };
            if releases.len() != 1 {
                return Err(TimeLoopError::DeterministicAdvection(
                    "exactly one canonical release required",
                ));
            }
            if !tracer.is_passive_tracer() || tracer.mean_diameter_um.is_some() {
                return Err(TimeLoopError::DeterministicAdvection(
                    "species must be a stable passive gas without deposition or settling",
                ));
            }
            if config.transport_settling.is_none() {
                return Err(TimeLoopError::DeterministicAdvection(
                    "run-owned transport carrier required",
                ));
            }
            if config.spatial_sort.is_some() || config.collect_deposition_probabilities_each_step {
                return Err(TimeLoopError::DeterministicAdvection(
                    "host spatial sort and deposition probability output are unsupported",
                ));
            }
        }
        if !config.deposition.dry && species.iter().any(SpeciesConfig::dry_deposition_active) {
            return Err(TimeLoopError::DepositionOperatorDisabled("dry"));
        }
        if !config.deposition.wet
            && species
                .iter()
                .any(|s| s.below_cloud_wet_active() || s.in_cloud_wet_active())
        {
            return Err(TimeLoopError::DepositionOperatorDisabled("wet"));
        }
        validate_release_bindings(releases, species).map_err(ReleaseError::from)?;
        if let Some(carriers) = &config.transport_settling {
            if carriers.species != species {
                return Err(ReleaseError::from(crate::release::invalid_release(
                    "forward release species table must match the run transport species table",
                ))
                .into());
            }
        }
        Ok(())
    }

    /// Construct the transitional driver for callers with programmatic diagnostic source inputs.
    ///
    /// # Errors
    /// Returns an error if a production carrier route is requested or driver initialization fails.
    pub async fn new_legacy_diagnostic(
        config: ForwardTimeLoopConfig,
        releases: &[LegacyReleaseConfig],
        release_grid: GridDomain,
        particle_capacity: usize,
    ) -> Result<Self, TimeLoopError> {
        if config.transport_settling.is_some() {
            return Err(ReleaseError::from(crate::release::invalid_release(
                "canonical forward transport requires ReleaseSpec inputs",
            ))
            .into());
        }
        Self::build(
            None,
            config,
            ForwardSources::LegacyDiagnostic(releases),
            release_grid,
            particle_capacity,
            ForwardTimeLoopMode::Standard,
        )
        .await
    }

    #[cfg(test)]
    pub(crate) async fn new_legacy_test_sources(
        config: ForwardTimeLoopConfig,
        releases: &[LegacyReleaseConfig],
        release_grid: GridDomain,
        particle_capacity: usize,
    ) -> Result<Self, TimeLoopError> {
        Self::build(
            None,
            config,
            ForwardSources::LegacyDiagnostic(releases),
            release_grid,
            particle_capacity,
            ForwardTimeLoopMode::Standard,
        )
        .await
        .map(Self::test_with_prescribed_release)
    }

    /// Keep a test fixture's initial state for independent transport and ledger controls.
    #[cfg(test)]
    pub(crate) fn test_with_prescribed_release(mut self) -> Self {
        self.test_prescribed_release = true;
        self
    }

    /// Validates every input before it creates a context for a caller without one.
    async fn build(
        gpu_context: Option<Arc<GpuContext>>,
        config: ForwardTimeLoopConfig,
        sources: ForwardSources<'_>,
        release_grid: GridDomain,
        particle_capacity: usize,
        mode: ForwardTimeLoopMode,
    ) -> Result<Self, TimeLoopError> {
        // The legacy diagnostic advection has one run-wide X scale (#286, #743).
        let stage_local_x =
            config.x_displacement_scaling != ForwardXDisplacementScaling::FixedRunScale;
        if stage_local_x && matches!(sources, ForwardSources::LegacyDiagnostic(_)) {
            return Err(TimeLoopError::DeterministicAdvection(
                "stage-local X scaling requires canonical forward advection",
            ));
        }
        let (start_time_seconds, end_time_seconds) = validate_config(&config)?;
        if matches!(sources, ForwardSources::Canonical(_))
            && (i32::try_from(start_time_seconds).is_err()
                || i32::try_from(end_time_seconds).is_err())
        {
            return Err(ReleaseInjectionError::Unsupported(
                "run boundaries exceed the particle release clock".into(),
            )
            .into());
        }
        config
            .transport_sampling_order
            .admit_run(
                &config,
                mode,
                &release_grid,
                particle_capacity as u64,
                ((end_time_seconds - start_time_seconds) / config.timestep_seconds).unsigned_abs(),
                is_compaction_enabled(),
            )
            .map_err(TimeLoopError::CellIndexOrder)?;
        let initial_philox_counter = config.initial_philox_counter;
        let met_grid_shape = (release_grid.nx, release_grid.ny);
        let mut release_manager = match sources {
            ForwardSources::Canonical(sources) => match sources.allocation {
                ReleaseAdmission::Complete(allocation) => ForwardReleaseSchedule::admit(
                    sources.releases,
                    sources.species,
                    release_grid.clone(),
                    allocation,
                )?,
                ReleaseAdmission::Cohort(schedule) => schedule.clone(),
            },
            ForwardSources::LegacyDiagnostic(releases) => ForwardReleaseSchedule::legacy(
                ReleaseManager::new_legacy(releases, release_grid.clone())?,
            ),
        };
        if let ForwardSources::Canonical(sources) = sources {
            let releases = sources.releases;
            if stage_local_x {
                // A legacy diagnostic step of this driver would silently use the run-wide scale.
                release_manager.legacy = None;
            }
            super::config::validate_logical_step_range(
                end_time_seconds - start_time_seconds,
                config.timestep_seconds,
            )?;
            // The mass audit names the step of every exit.
            let intervals = (end_time_seconds - start_time_seconds) / config.timestep_seconds;
            if usize::try_from(intervals).map_or(true, |n| n >= RetirementRecords::MAX_STEPS) {
                return Err(TimeLoopError::MassLedgerRange);
            }
            // Every member keeps its slot, so the capacity must hold all members of this run.
            if release_manager.pending_members().is_some_and(|members| {
                usize::try_from(members).map_or(true, |members| members > particle_capacity)
            }) {
                return Err(
                    ReleaseError::from(crate::particles::ParticleError::StoreFull {
                        capacity: particle_capacity,
                    })
                    .into(),
                );
            }
            let run_start = crate::release::ReleaseTime::parse_utc(&config.start_timestamp)
                .map_err(ReleaseError::from)?
                .unix_seconds();
            let run_end = crate::release::ReleaseTime::parse_utc(&config.end_timestamp)
                .map_err(ReleaseError::from)?
                .unix_seconds();
            for release in releases {
                let (start, end) = release.profile.bounds();
                if start.unix_seconds() < run_start || end.unix_seconds() > run_end {
                    return Err(ReleaseError::from(crate::release::invalid_release(format!(
                        "release `{}` must fit within the run",
                        release.id,
                    )))
                    .into());
                }
                // The independent legacy scheduler requires an end boundary on its own tick.
                if (end.unix_seconds() - run_start) % config.timestep_seconds != 0 {
                    release_manager.legacy = None;
                }
            }
        }
        let logical_population = release_manager
            .admitted_allocation()
            .map(|admission| {
                crate::particle_identity::LogicalParticlePopulation::new(
                    admission.allocation().total_logical_particles,
                )
            })
            .transpose()?;
        let release_identity = match sources {
            ForwardSources::Canonical(sources) if release_manager.supports_legacy_diagnostics() => {
                Some(crate::particle_identity::LogicalReleaseIdentity::new(
                    sources
                        .releases
                        .iter()
                        .map(|release| release.particle_count),
                )?)
            }
            _ => None,
        };
        let particle_store = ParticleStore::with_capacity(particle_capacity);
        let gpu_context = match gpu_context {
            Some(shared) => shared,
            None => Arc::new(GpuContext::new().await?),
        };
        let transport_settling = config
            .transport_settling
            .as_ref()
            .map(|options| match sources {
                ForwardSources::Canonical(sources) => {
                    super::settling::TransportSettlingRoute::from_specs(
                        &gpu_context,
                        options,
                        sources.releases,
                    )
                }
                ForwardSources::LegacyDiagnostic(releases) => {
                    super::settling::TransportSettlingRoute::new(
                        &gpu_context,
                        options,
                        releases,
                        super::config::TimeDirection::Forward,
                    )
                }
            })
            .transpose()?;
        let particle_buffers = || match logical_population {
            Some(population) => {
                ParticleBuffers::from_logical_store(&gpu_context, &particle_store, population)
            }
            None => Ok(ParticleBuffers::from_store(&gpu_context, &particle_store)),
        };
        let particle_buffers = particle_buffers()?;
        let mass_ledger = ledger::ForwardMassLedger::new(&gpu_context, particle_capacity)?;
        let release_philox_base = if let Some(admitted) = release_manager.admitted_allocation() {
            let population = crate::particle_identity::LogicalParticlePopulation::new(
                admitted.allocation().total_logical_particles,
            )?;
            crate::physics::LogicalPhiloxLayout::new(
                population,
                crate::physics::ParticlePhiloxProcess::ReleaseSampling,
            )
            .map_err(crate::gpu::GpuLangevinError::from)?
            .step_counter(initial_philox_counter, 0)
        } else {
            initial_philox_counter
        };
        let release_producer =
            crate::gpu::release::ReleaseProducer::new(&gpu_context, release_philox_base);
        let mut resident_advection_kernels = ResidentAdvectionKernels::new(&gpu_context)?;
        if config.transport_sampling_order == TransportSamplingOrder::CellIndex {
            resident_advection_kernels = resident_advection_kernels.order_by_cell(
                &gpu_context,
                particle_capacity,
                [release_grid.nx, release_grid.ny],
            )?;
        }
        let transport_status = ResidentTransportStatus::new(&gpu_context, particle_capacity)?;
        let retirement_records = RetirementRecords::new(&gpu_context, particle_capacity);

        let validation_mode = is_validation_mode();

        let dual_wind_sampling_path = if gpu_context.supports_wind_texture_sampling() {
            WindSamplingPath::SampledTexture3d
        } else {
            WindSamplingPath::BufferStorage
        };
        let dual_wind_dispatch_kernel =
            AdvectionDualWindDispatchKernel::new(&gpu_context, dual_wind_sampling_path);

        let pbl_dispatch_kernel = PblDiagnosticsDispatchKernel::new(&gpu_context);
        let surface_field_buffer = SurfaceFieldBuffer::with_shape(&gpu_context, met_grid_shape);
        let pbl_placeholder_a = crate::pbl::PblState::new(met_grid_shape.0, met_grid_shape.1);
        let pbl_placeholder_b = crate::pbl::PblState::new(met_grid_shape.0, met_grid_shape.1);
        let pbl_buffers = [
            PblBuffers::from_state(&gpu_context, &pbl_placeholder_a)?,
            PblBuffers::from_state(&gpu_context, &pbl_placeholder_b)?,
        ];

        let langevin_fused_dispatch_kernel = if validation_mode {
            None
        } else {
            Some(LangevinFusedDispatchKernel::new(&gpu_context))
        };

        let turbulence_top_kernel =
            (mode == ForwardTimeLoopMode::Standard).then(|| TurbulenceTopKernel::new(&gpu_context));

        let (hanna_params_output, hanna_dispatch_kernel, langevin_dispatch_kernel) =
            if validation_mode {
                (
                    Some(HannaParamsOutputBuffer::new(
                        &gpu_context,
                        particle_capacity,
                    )?),
                    Some(HannaDispatchKernel::new(&gpu_context)),
                    Some(LangevinDispatchKernel::new(&gpu_context)),
                )
            } else {
                (None, None, None)
            };

        let operators = match mode {
            ForwardTimeLoopMode::Standard => config.deposition,
            ForwardTimeLoopMode::DeterministicAdvectionOnly => ForwardDepositionOperators::NONE,
        };
        let dry_deposition = operators
            .dry
            .then(|| deposition::DryDeposition::new(&gpu_context, particle_capacity))
            .transpose()?;
        let wet_deposition = operators
            .wet
            .then(|| deposition::WetDeposition::new(&gpu_context, particle_capacity))
            .transpose()?;

        let use_compaction = is_compaction_enabled();
        let (compaction_pipelines, compaction_buffers) = if use_compaction {
            let pipelines = CompactionPipelines::new(&gpu_context);
            let buffers = CompactionBuffers::new(&gpu_context, particle_capacity)?;
            (Some(pipelines), Some(buffers))
        } else {
            (None, None)
        };

        Ok(Self {
            config,
            #[cfg(test)]
            test_prescribed_release: false,
            turbulent_release_steps: Vec::new(),
            mode,
            #[cfg(test)]
            last_operator_trace: Default::default(),
            current_time_seconds: start_time_seconds,
            end_time_seconds,
            step_index: 0,
            philox_counter: initial_philox_counter,
            release_manager,
            release_identity,
            transport_settling,
            release_grid,
            particle_store,
            decay_dispatch_kernel: DecayDispatchKernel::new(&gpu_context),
            gpu_context,
            particle_buffers,
            release_producer,
            mass_ledger,
            ledger_duration_seconds: end_time_seconds - start_time_seconds,
            latest_submitted_ledger_step: None,
            run_failed: false,
            next_production_slot: 0,
            latest_release: None,
            resident_advection_kernels,
            transport_status,
            retirement_records,
            transport_scratch: None,
            canonical_run_target: super::meteorology::CanonicalRunTarget::new(),
            #[cfg(test)]
            latest_advection: None,
            dual_wind_buffers: None,
            dual_wind_dispatch_kernel,
            current_met_t0_seconds: None,
            current_met_t1_seconds: None,
            pbl_dispatch_kernel,
            surface_field_buffer,
            pbl_buffers,
            pbl_write_index: 0,
            pending_submission: None,
            device_failure: DeviceFailureLatch::default(),
            validation_mode,
            langevin_fused_dispatch_kernel,
            turbulence_sampling: None,
            turbulence_top_kernel,
            #[cfg(any(test, feature = "timestep-diagnostic-630"))]
            local_steps: None,
            hanna_params_output,
            hanna_dispatch_kernel,
            langevin_dispatch_kernel,
            dry_deposition,
            wet_deposition,
            use_compaction,
            compaction_pipelines,
            compaction_buffers,
        })
    }

    #[cfg(test)]
    pub(crate) fn test_transport_scratch(&self) -> Option<&ResidentTransportScratch> {
        self.transport_scratch.as_ref()
    }

    /// The cell index order of this run, if it selected one.
    #[cfg(test)]
    pub(crate) fn test_cell_order(
        &self,
    ) -> Option<&crate::gpu::meteorology::shared_wind::cell_index_order::CellIndexOrder> {
        self.resident_advection_kernels
            .test_sampling()
            .test_cell_order()
    }

    /// Let the next step allocate new, zeroed scratch.
    #[cfg(test)]
    pub(crate) fn test_drop_transport_scratch(&mut self) {
        self.transport_scratch = None;
    }

    /// Absent before the first step with turbulence.
    #[cfg(test)]
    pub(crate) const fn test_turbulence_sampling(&self) -> Option<&TurbulenceSampling> {
        self.turbulence_sampling.as_ref()
    }

    #[cfg(test)]
    pub(crate) fn test_operator_trace(&self) -> Vec<&'static str> {
        self.last_operator_trace.borrow().clone()
    }

    #[cfg(test)]
    pub(crate) fn test_set_active_prefix(&mut self, count: usize) {
        for particle in self.particle_store.as_mut_slice().iter_mut().skip(count) {
            particle.time = -123;
            particle.vel_u = 42.0;
        }
        self.particle_buffers
            .upload_store(&self.gpu_context, &self.particle_store)
            .expect("test inactive-tail upload");
        self.particle_buffers.set_dispatch_count(count);
    }

    /// Prescribe the particles between two steps, for a start state that no release gives (#743).
    #[cfg(test)]
    pub(crate) fn test_prescribe_particles(&self, particles: &[crate::particles::Particle]) {
        self.particle_buffers
            .upload_particles(&self.gpu_context, particles)
            .expect("test particle upload");
    }

    #[cfg(test)]
    pub(crate) async fn test_raw_particles(&self) -> Vec<crate::particles::Particle> {
        self.particle_buffers
            .download_particles(&self.gpu_context)
            .await
            .expect("test particle snapshot")
    }

    #[cfg(test)]
    pub(crate) fn test_prepared_releases(&self) -> Vec<crate::particles::Particle> {
        let (_, batch) = self
            .release_manager
            .prepare_batch(
                &self.config.start_timestamp,
                self.particle_buffers.capacity(),
                self.config.philox_key,
            )
            .expect("test source preparation")
            .expect("test source is due");
        let mut particles = self.particle_store.as_slice().to_vec();
        particles[..batch.capacity()].copy_from_slice(batch.as_slice());
        particles
    }

    #[cfg(test)]
    pub(crate) fn test_reset_release_slot(&mut self) {
        self.next_production_slot = 0;
    }

    #[cfg(test)]
    pub(crate) async fn test_predictor_heights(&self) -> Vec<f32> {
        let step = self.latest_advection.as_ref().expect("encoded step");
        crate::gpu::download_buffer_typed(
            &self.gpu_context,
            &step.predictor_state,
            self.particle_buffers.capacity(),
            "test predictor heights",
        )
        .await
        .expect("predictor readback")
    }

    /// Validation readback of the complete resident predictor state of the latest step.
    #[cfg(test)]
    pub(crate) async fn test_predictor_state(&self) -> Vec<u32> {
        let step = self.latest_advection.as_ref().expect("encoded step");
        let regions = usize::try_from(crate::gpu::advection_resident::PREDICTOR_STATE_REGIONS)
            .expect("twelve predictor state regions");
        let words = regions * self.particle_buffers.capacity();
        crate::gpu::download_buffer_typed(
            &self.gpu_context,
            &step.predictor_state,
            words,
            "test predictor state",
        )
        .await
        .expect("predictor state readback")
    }

    #[cfg(test)]
    pub(crate) fn test_settling_provenance(&self) -> (&str, &str) {
        let step = self.latest_advection.as_ref().expect("encoded step");
        (
            &step.settling_provenance_sha256,
            &step.settling_provenance_json,
        )
    }

    #[cfg(test)]
    pub(crate) async fn test_stop_words(&self) -> Vec<u32> {
        let step = self
            .latest_advection
            .as_ref()
            .expect("production advection");
        let records = crate::gpu::download_buffer_typed(
            &self.gpu_context,
            &step.retirement_records,
            self.particle_buffers.capacity(),
            "test scientific stop evidence",
        )
        .await
        .expect("stop readback");
        step.stops_of_step(&records)
    }

    #[cfg(test)]
    pub(crate) async fn test_corrected_advection(&self) -> Vec<crate::particles::Particle> {
        let step = self
            .latest_advection
            .as_ref()
            .expect("production advection encoded");
        crate::gpu::download_buffer_typed(
            &self.gpu_context,
            &step.corrected_particles,
            self.particle_buffers.capacity(),
            "test pre-physics corrected state",
        )
        .await
        .expect("corrected readback")
    }

    #[cfg(test)]
    pub(crate) async fn test_advection_state(
        &self,
    ) -> (
        Vec<crate::particles::Particle>,
        Vec<u32>,
        Vec<crate::gpu::meteorology::resident::ResidentSampleMetadata>,
        Vec<f32>,
        Vec<crate::gpu::meteorology::resident::ResidentQueryLane>,
    ) {
        let step = self
            .latest_advection
            .as_ref()
            .expect("production step encoded");
        let status = crate::gpu::download_buffer_typed::<u32>(
            &self.gpu_context,
            &step.status,
            6 * (self.particle_buffers.capacity() + 1) + 1,
            "test final Petterssen status",
        )
        .await
        .expect("status readback");
        (
            self.particle_buffers
                .download_particles(&self.gpu_context)
                .await
                .expect("final particles"),
            status,
            step.metadata.clone(),
            crate::gpu::download_buffer_typed::<f32>(&self.gpu_context, &step.values,6*self.particle_buffers.capacity(),"test final sampled values").await.unwrap(),
            crate::gpu::download_buffer_typed::<crate::gpu::meteorology::resident::ResidentQueryLane>(&self.gpu_context,&step.queries,2*self.particle_buffers.capacity(),"test final queries").await.unwrap(),
        )
    }

    /// Returns `true` while at least one timestep remains.
    #[must_use]
    pub fn has_remaining_steps(&self) -> bool {
        self.current_time_seconds <= self.end_time_seconds
    }

    /// Current simulation time [s since epoch].
    #[must_use]
    pub fn current_time_seconds(&self) -> i64 {
        self.current_time_seconds
    }

    /// Inclusive configured end time [s since epoch].
    #[must_use]
    pub fn end_time_seconds(&self) -> i64 {
        self.end_time_seconds
    }

    /// Return the admitted canonical release allocation and exact source evidence.
    /// Diagnostic legacy sources have no allocation artifact.
    #[must_use]
    pub fn admitted_release_allocation(&self) -> Option<&AdmittedReleaseAllocation> {
        self.release_manager.admitted_allocation()
    }

    /// Read back the most recently accepted release batch before transport or deposition.
    /// This explicitly requested validation transfer observes the particles that the device
    /// sampled for the release and then put into the population. For a Gaussian release,
    /// this includes the initialized state before transport. A release at the end of the run has no
    /// turbulent start state, as in the original. Call after a successful step.
    ///
    /// # Errors
    /// Rejects missing canonical admission, an uncommitted step, a failed device ledger
    /// and a device wait that timed out, now or in an earlier step.
    pub async fn download_last_release(
        &mut self,
    ) -> Result<Vec<crate::particles::Particle>, TimeLoopError> {
        self.device_failure.check()?;
        let result = self.download_last_release_impl().await;
        self.device_failure.record(result)
    }

    async fn download_last_release_impl(
        &self,
    ) -> Result<Vec<crate::particles::Particle>, TimeLoopError> {
        if self.admitted_release_allocation().is_none() {
            return Err(
                ReleaseInjectionError::InjectionEvidence("canonical allocation required").into(),
            );
        }
        let (count, payload) =
            self.latest_release
                .as_ref()
                .ok_or(ReleaseInjectionError::InjectionEvidence(
                    "no submitted release boundary",
                ))?;
        self.require_forward_ledger_success().await?;
        let Some(payload) = payload else {
            return Ok(Vec::new());
        };
        Ok(crate::gpu::download_buffer_typed(
            &self.gpu_context,
            payload,
            *count,
            "release observation",
        )
        .await?)
    }

    /// Read-only access to host-side particle storage.
    #[must_use]
    pub fn particle_store(&self) -> &ParticleStore {
        &self.particle_store
    }

    /// Consume the driver and return the host-side particle storage.
    #[must_use]
    pub fn into_particle_store(self) -> ParticleStore {
        self.particle_store
    }

    /// Run until `end_timestamp` using fixed forcing and one met bracket.
    ///
    /// Calls [`finalize`](Self::finalize) after the last step to drain any
    /// pending GPU submission.
    /// Explicit legacy diagnostic loop; never canonical production validation.
    pub async fn run_legacy_diagnostic_to_end(
        &mut self,
        met: &MetTimeBracket<'_>,
        forcing: &ForwardStepForcing,
    ) -> Result<Vec<ForwardStepReport>, TimeLoopError> {
        let mut reports = Vec::new();
        while self.has_remaining_steps() {
            reports.push(self.run_legacy_diagnostic_timestep(met, forcing).await?);
        }
        self.finalize().await?;
        Ok(reports)
    }

    /// Integrate the canonical production path through the inclusive final step.
    pub async fn run_to_end(
        &mut self,
        met: &MetTimeBracket<'_>,
        forcing: &ForwardStepForcing,
    ) -> Result<Vec<ForwardStepReport>, TimeLoopError> {
        let mut reports = Vec::new();
        while self.has_remaining_steps() {
            reports.push(self.run_timestep(met, forcing).await?);
        }
        self.finalize().await?;
        Ok(reports)
    }

    /// Drain the last pending GPU submission (if any) and confirm the run up to that step.
    ///
    /// Must be called after the final [`run_timestep`](Self::run_timestep)
    /// when the caller drives the loop manually. [`run_to_end`](Self::run_to_end)
    /// calls this automatically. Safe to call multiple times.
    ///
    /// Only a successful return makes earlier results of a production run usable. The verdict
    /// covers all steps, so an output that was written before it is provisional.
    ///
    /// # Errors
    /// Fails when a device wait timed out, now or in an earlier step, or when the
    /// mass ledger rejects the run. The run then has no valid result, and every later call and
    /// every output of this driver fails too.
    pub async fn finalize(&mut self) -> Result<(), TimeLoopError> {
        self.device_failure.check()?;
        let result = self.finalize_impl().await;
        let result = self.device_failure.record(result);
        if result.is_err()
            && (self.latest_submitted_ledger_step.is_some()
                || matches!(result, Err(TimeLoopError::RefusedPblSample)))
        {
            self.fail_run();
        }
        result
    }

    /// End a production run without a result.
    ///
    /// The last submitted step has changed the particles in place, and nothing can restore them.
    /// The host copy belongs to an earlier step of a failed run, so it is discarded as well.
    pub(super) fn fail_run(&mut self) {
        self.run_failed = true;
        self.latest_release = None;
        self.particle_store = ParticleStore::with_capacity(self.particle_store.capacity());
    }

    /// Wait for the in-flight submission, if there is one.
    ///
    /// The legacy path also learns here whether the device refused that step.
    fn wait_for_pending_submission(&mut self) -> Result<(), TimeLoopError> {
        if let Some(submission) = self.pending_submission.clone() {
            wait_for_submission(&self.gpu_context, submission)?;
            self.pending_submission = None;
        }
        require_accepted_samples(&self.gpu_context, self.turbulence_sampling.as_ref())
    }

    /// Refuse a result of the legacy path after a refused step, also one that is still in flight.
    ///
    /// Only that path records a verdict. Without one this neither waits nor reads.
    fn require_accepted_legacy_steps(&self) -> Result<(), TimeLoopError> {
        let sampling = self.turbulence_sampling.as_ref();
        if sampling.is_some_and(TurbulenceSampling::has_open_verdict) {
            if let Some(submission) = self.pending_submission.clone() {
                wait_for_submission(&self.gpu_context, submission)?;
            }
        }
        require_accepted_samples(&self.gpu_context, sampling)
    }

    async fn finalize_impl(&mut self) -> Result<(), TimeLoopError> {
        self.wait_for_pending_submission()?;
        self.require_forward_ledger_success().await
    }
}
