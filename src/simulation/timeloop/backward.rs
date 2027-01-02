//! Backward receptor lifecycle, device steps and source attribution.

use crate::coords::GridDomain;
use crate::gpu::advection_resident::{
    ResidentAdvectionKernels, ResidentAdvectionStep, ResidentTransportScratch,
    ResidentTransportStatus,
};
use crate::gpu::buffers::wait_for_submission;
use crate::gpu::pbl::PblDiagnosis;
use crate::gpu::retirement_records::RetirementRecords;
use crate::gpu::turbulence_inputs::TurbulenceSampling;
use crate::gpu::turbulence_top::TurbulenceTopKernel;
use crate::gpu::{
    encode_decay_gpu_with_kernel, encode_dry_deposition_probability_gpu_with_kernel,
    encode_hanna_params_gpu_with_kernel,
    encode_update_particles_turbulence_langevin_gpu_with_hanna_output_and_kernel,
    encode_wet_deposition_probability_gpu_with_kernel, AdvectionDualWindDispatchKernel,
    DecayDispatchKernel, DecayStepParams, DryDepositionDispatchKernel, DryDepositionIoBuffers,
    DryDepositionStepParams, DualWindBuffers, GpuContext, HannaDispatchKernel,
    HannaParamsOutputBuffer, LangevinDispatchKernel, ParticleBuffers, PblBuffers,
    PblDiagnosticsDispatchKernel, SurfaceFieldBuffer, WetDepositionDispatchKernel,
    WetDepositionIoBuffers, WetDepositionStepParams, WindSamplingPath,
};
use crate::io::{
    compute_pbl_parameters_from_met, interpolate_surface_fields_linear, PblMetInputGrids,
};
use crate::particles::{ParticleStore, MAX_SPECIES};
use crate::physics::{LangevinStep, PhiloxCounter};
use crate::release::LegacyReleaseConfig;
use crate::release::ReleaseManager;
use crate::simulation::timeloop::config::{
    validate_backward_config, BackwardReceptorConfig, BackwardSourceCollection,
    BackwardSourceRegionConfig, BackwardTimeLoopConfig, TimeDirection,
};
use crate::simulation::timeloop::error::{DeviceFailureLatch, TimeLoopError};
use crate::simulation::timeloop::forcing::{
    cast_species_lanes, materialize_species_forcing_into, ForwardStepForcing,
};
use crate::simulation::timeloop::meteorology::{
    encode_pbl_diagnosis, CanonicalMeteorologyBracket, CanonicalMeteorologySlot, MetTimeBracket,
    PreparedCanonicalMeteorology,
};
use crate::simulation::timeloop::options::is_gpu_pbl_enabled;
use crate::simulation::timeloop::reports::BackwardStepReport;
use crate::simulation::timeloop::time::{
    format_timestamp_seconds, interpolation_alpha, timestep_seconds_f32,
};
use crate::simulation::timeloop::turbulence::{
    admit_density_term, encode_turbulence_sampling, require_accepted_samples,
    TurbulenceMeteorology, TurbulenceStep,
};
use std::collections::BTreeMap;

/// Backward-mode integration driver (`ldirect = -1`) for receptor attribution.
///
/// Always uses the multi-dispatch path (separated Hanna, Langevin, dry/wet
/// deposition) which is the same as the forward driver's validation mode.
/// This gives full per-stage inspectability for scientific analysis.
///
/// Optimizations applied:
/// - Dual-wind bracket tracking (O-02): `wind_t0`/`t1` uploaded once per met
///   bracket, GPU interpolates inline.
/// - GPU PBL diagnostics (O-04): surface fields uploaded, PBL computed on
///   GPU. Falls back to CPU when `FLEXPART_GPU_PBL_CPU=1`.
/// - Batched command encoder: all dispatches in a single `queue.submit()`.
/// - Zero-forcing skip: deposition dispatches skipped when forcing is zero.
///
/// No pipeline overlap or compaction — backward mode always synchronizes
/// every step for source attribution readback.
pub struct BackwardTimeLoopDriver {
    config: BackwardTimeLoopConfig,
    #[cfg(test)]
    test_prescribed_receptors: bool,
    current_time_seconds: i64,
    end_time_seconds: i64,
    step_index: usize,
    philox_counter: PhiloxCounter,
    release_grid: GridDomain,
    release_manager: ReleaseManager,
    release_identity: crate::particle_identity::LogicalReleaseIdentity,
    transport_settling: Option<super::settling::TransportSettlingRoute>,
    particle_store: ParticleStore,
    gpu_context: GpuContext,
    /// Refuses further work once a device wait has timed out.
    device_failure: DeviceFailureLatch,
    particle_buffers: ParticleBuffers,
    /// Private copy that a step works on until its commit.
    staged_particles: ParticleBuffers,
    /// Emptied in each step, because a refused step must not leave a record.
    retirement_records: RetirementRecords,
    resident_advection_kernels: ResidentAdvectionKernels,
    /// Never replaced or cleared, so a transport failure ends the run (#510).
    transport_status: ResidentTransportStatus,
    canonical_run_target: super::meteorology::CanonicalRunTarget,
    #[cfg(test)]
    latest_advection: Option<ResidentAdvectionStep>,
    /// Dual-time wind buffers (O-02): t0 and t1 uploaded once per met bracket.
    /// `None` until the first bracket upload (3-D grid shape unknown before).
    dual_wind_buffers: Option<DualWindBuffers>,
    dual_wind_dispatch_kernel: AdvectionDualWindDispatchKernel,
    current_met_t0_seconds: Option<i64>,
    current_met_t1_seconds: Option<i64>,
    /// GPU PBL diagnostics kernel (O-04).
    pbl_dispatch_kernel: PblDiagnosticsDispatchKernel,
    /// GPU buffer for packed surface meteorological fields (O-04).
    surface_field_buffer: SurfaceFieldBuffer,
    /// Single PBL buffer (no double-buffering needed — backward syncs every step).
    pbl_buffers: PblBuffers,
    hanna_params_output: HannaParamsOutputBuffer,
    hanna_dispatch_kernel: HannaDispatchKernel,
    langevin_dispatch_kernel: LangevinDispatchKernel,
    /// Boundary-layer values at the particles, from the first step on.
    turbulence_sampling: Option<TurbulenceSampling>,
    turbulence_top_kernel: TurbulenceTopKernel,
    dry_deposition_io: DryDepositionIoBuffers,
    dry_deposition_dispatch_kernel: DryDepositionDispatchKernel,
    wet_deposition_io: WetDepositionIoBuffers,
    wet_deposition_dispatch_kernel: WetDepositionDispatchKernel,
    /// Radioactive decay kernel.
    decay_dispatch_kernel: DecayDispatchKernel,
    /// Reusable CPU-side scratch buffer for interleaved per-species dry
    /// deposition forcing (`slot * MAX_SPECIES + lane` layout).
    dry_forcing_scratch: Vec<f32>,
    /// Reusable CPU-side scratch buffer for interleaved per-species wet
    /// scavenging forcing.
    wet_scavenging_scratch: Vec<f32>,
    /// Reusable CPU-side scratch buffer for wet precipitating fraction forcing.
    wet_fraction_scratch: Vec<f32>,
    /// Last uploaded uniform dry deposition lanes, if all-species uniform.
    dry_uniform_cached: Option<[f32; MAX_SPECIES]>,
    /// Last uploaded uniform wet scavenging lanes, if all-species uniform.
    wet_scavenging_uniform_cached: Option<[f32; MAX_SPECIES]>,
    /// Last uploaded uniform wet precipitating fraction, if any.
    wet_fraction_uniform_cached: Option<f32>,
}

impl BackwardTimeLoopDriver {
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

    /// Overwrite one 32-bit word of a particle on the device, after the last step has finished.
    #[cfg(test)]
    pub(crate) fn test_write_particle_word(&self, slot: usize, word: usize, bits: u32) {
        let offset = slot * std::mem::size_of::<crate::particles::Particle>() + word * 4;
        self.gpu_context.queue.write_buffer(
            &self.particle_buffers.particle_buffer,
            offset as u64,
            bytemuck::bytes_of(&bits),
        );
    }

    #[cfg(test)]
    pub(crate) async fn test_raw_particles(&self) -> Vec<crate::particles::Particle> {
        self.particle_buffers
            .download_particles(&self.gpu_context)
            .await
            .expect("test particle snapshot")
    }

    /// Admit prescribed receptor states only for existing independent transport controls.
    #[cfg(test)]
    pub(crate) async fn new_with_prescribed_test_receptors(
        config: BackwardTimeLoopConfig,
        grid: GridDomain,
        capacity: usize,
    ) -> Result<Self, TimeLoopError> {
        let mut driver = Self::new(config, grid, capacity).await?;
        driver.test_prescribed_receptors = true;
        Ok(driver)
    }

    fn inject_logical_receptors(
        &mut self,
        timestamp: &str,
    ) -> Result<crate::release::ReleaseStepReport, TimeLoopError> {
        let report = self
            .release_manager
            .inject_for_time(timestamp, &mut self.particle_store)?;
        self.release_identity
            .assign_slots(&mut self.particle_store, &report.released_slots)?;
        self.particle_buffers.upload_particle_slots(
            &self.gpu_context,
            &self.particle_store,
            &report.released_slots,
        )?;
        Ok(report)
    }

    #[cfg(test)]
    pub(crate) fn test_prepare_mixed_lanes(&mut self) {
        self.inject_logical_receptors(&self.config.start_timestamp.clone())
            .expect("test release inventory");
        self.particle_store.as_mut_slice()[129].flags = 0x10;
        for p in self.particle_store.as_mut_slice().iter_mut().skip(130) {
            p.flags = 0x20;
            p.time = -123;
            p.vel_u = 42.0;
        }
        self.particle_buffers
            .upload_store(&self.gpu_context, &self.particle_store)
            .expect("sentinel upload");
        self.particle_buffers.set_dispatch_count(130);
    }

    #[cfg(test)]
    pub(crate) fn test_reject_compaction_then_missing_route(
        &mut self,
        met: &MetTimeBracket<'_>,
    ) -> Vec<String> {
        self.config.compact_particles = true;
        let compaction = pollster::block_on(self.run_timestep(met, &ForwardStepForcing::default()))
            .expect_err("backward compaction rejected")
            .to_string();
        assert!(compaction.contains("backward compaction"));
        self.config.compact_particles = false;
        self.transport_settling = None;
        let missing = pollster::block_on(self.run_timestep(met, &ForwardStepForcing::default()))
            .expect_err("missing run route rejected")
            .to_string();
        assert!(missing.contains("run-owned transport settling/carrier route"));
        vec![compaction, missing]
    }

    #[cfg(test)]
    pub(crate) fn test_prime_releases(&mut self) {
        self.inject_logical_receptors(&self.config.start_timestamp.clone())
            .expect("test initial source state");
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

    /// Absent before the first step with turbulence.
    #[cfg(test)]
    pub(crate) const fn test_turbulence_sampling(&self) -> Option<&TurbulenceSampling> {
        self.turbulence_sampling.as_ref()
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

    /// PBL grids of the last submitted step.
    #[cfg(test)]
    pub(crate) async fn test_pbl_state(&self) -> crate::pbl::PblState {
        self.pbl_buffers
            .download_state(&self.gpu_context)
            .await
            .unwrap()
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

    /// Lend this run's device for explicit #184/#188 source preparation in caller encoders.
    #[must_use]
    pub fn meteorology_context(&self) -> &crate::gpu::GpuContext {
        &self.gpu_context
    }

    /// Adopt canonical meteorology for the current backward step and -dt.
    ///
    /// Use `CanonicalMeteorologyBracket::from_shared_height_vector` for production.
    /// This boundary retains the complete prepared owners. It neither
    /// advances particles nor calls the legacy advection operator. Keep `slot`
    /// across steps and retain returned resource owners through their last consumer.
    /// # Errors
    /// Rejects completed simulations, invalid coverage, device mixing and upload errors.
    pub fn prepare_canonical_meteorology<'step, 'source>(
        &'step self,
        bracket: CanonicalMeteorologyBracket<'source>,
        slot: &mut CanonicalMeteorologySlot<'source>,
    ) -> Result<PreparedCanonicalMeteorology<'step, 'source>, TimeLoopError> {
        if !self.has_remaining_steps() {
            return Err(TimeLoopError::SimulationComplete);
        }
        Ok(slot.prepare(
            &self.gpu_context,
            bracket,
            self.current_time_seconds,
            -self.config.timestep_seconds,
            &self.canonical_run_target,
        )?)
    }

    /// Create a new backward timeloop driver with empty particle store.
    ///
    /// All GPU buffers and dispatch kernels are pre-allocated here based on
    /// `particle_capacity` and `release_grid` dimensions, following the
    /// forward driver pattern (O-06).
    pub async fn new(
        config: BackwardTimeLoopConfig,
        release_grid: GridDomain,
        particle_capacity: usize,
    ) -> Result<Self, TimeLoopError> {
        let (start_time_seconds, end_time_seconds) = validate_backward_config(&config)?;
        let initial_philox_counter = config.initial_philox_counter;
        let met_grid_shape = (release_grid.nx, release_grid.ny);
        let release_manager = ReleaseManager::new_legacy(
            &build_receptor_release_configs(&config.receptors, &config.start_timestamp),
            release_grid.clone(),
        )?;
        let particle_store = ParticleStore::with_capacity(particle_capacity);
        let gpu_context = GpuContext::new().await?;
        let transport_settling = config
            .transport_settling
            .as_ref()
            .map(|options| {
                super::settling::TransportSettlingRoute::new(
                    &gpu_context,
                    options,
                    &build_receptor_release_configs(&config.receptors, &config.start_timestamp),
                    super::config::TimeDirection::Backward,
                )
            })
            .transpose()?;
        let release_identity = crate::particle_identity::LogicalReleaseIdentity::new(
            config
                .receptors
                .iter()
                .map(|receptor| receptor.particle_count),
        )?;
        let logical_population = release_identity.population();
        let particle_buffers =
            ParticleBuffers::from_logical_store(&gpu_context, &particle_store, logical_population)?;
        let retirement_records = RetirementRecords::new(&gpu_context, particle_capacity);
        let staged_particles =
            ParticleBuffers::from_logical_store(&gpu_context, &particle_store, logical_population)?;
        let resident_advection_kernels = ResidentAdvectionKernels::new(&gpu_context)?;
        let transport_status = ResidentTransportStatus::new(&gpu_context, particle_capacity)?;

        let dual_wind_sampling_path = if gpu_context.supports_wind_texture_sampling() {
            WindSamplingPath::SampledTexture3d
        } else {
            WindSamplingPath::BufferStorage
        };
        let dual_wind_dispatch_kernel =
            AdvectionDualWindDispatchKernel::new(&gpu_context, dual_wind_sampling_path);

        let pbl_dispatch_kernel = PblDiagnosticsDispatchKernel::new(&gpu_context);
        let surface_field_buffer = SurfaceFieldBuffer::with_shape(&gpu_context, met_grid_shape);
        let pbl_placeholder = crate::pbl::PblState::new(met_grid_shape.0, met_grid_shape.1);
        let pbl_buffers = PblBuffers::from_state(&gpu_context, &pbl_placeholder)?;

        let hanna_params_output = HannaParamsOutputBuffer::new(&gpu_context, particle_capacity)?;
        let hanna_dispatch_kernel = HannaDispatchKernel::new(&gpu_context);
        let langevin_dispatch_kernel = LangevinDispatchKernel::new(&gpu_context);
        let turbulence_top_kernel = TurbulenceTopKernel::new(&gpu_context);

        let zeros = vec![0.0_f32; particle_capacity];
        let zeros_species = vec![[0.0_f32; MAX_SPECIES]; particle_capacity];
        let dry_deposition_io =
            DryDepositionIoBuffers::from_species_velocities(&gpu_context, &zeros_species)?;
        let dry_deposition_dispatch_kernel = DryDepositionDispatchKernel::new(&gpu_context);
        let wet_deposition_io =
            WetDepositionIoBuffers::from_inputs(&gpu_context, &zeros_species, &zeros)?;
        let wet_deposition_dispatch_kernel = WetDepositionDispatchKernel::new(&gpu_context);
        let decay_dispatch_kernel = DecayDispatchKernel::new(&gpu_context);

        Ok(Self {
            config,
            #[cfg(test)]
            test_prescribed_receptors: false,
            current_time_seconds: start_time_seconds,
            end_time_seconds,
            step_index: 0,
            philox_counter: initial_philox_counter,
            release_grid,
            release_manager,
            release_identity,
            transport_settling,
            particle_store,
            gpu_context,
            device_failure: DeviceFailureLatch::default(),
            particle_buffers,
            staged_particles,
            retirement_records,
            resident_advection_kernels,
            transport_status,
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
            hanna_params_output,
            hanna_dispatch_kernel,
            langevin_dispatch_kernel,
            turbulence_sampling: None,
            turbulence_top_kernel,
            dry_deposition_io,
            dry_deposition_dispatch_kernel,
            wet_deposition_io,
            wet_deposition_dispatch_kernel,
            decay_dispatch_kernel,
            dry_forcing_scratch: Vec::with_capacity(particle_capacity),
            wet_scavenging_scratch: Vec::with_capacity(particle_capacity),
            wet_fraction_scratch: Vec::with_capacity(particle_capacity),
            dry_uniform_cached: None,
            wet_scavenging_uniform_cached: None,
            wet_fraction_uniform_cached: None,
        })
    }

    /// Returns `true` while at least one timestep remains.
    #[must_use]
    pub fn has_remaining_steps(&self) -> bool {
        self.current_time_seconds >= self.end_time_seconds
    }

    /// Current simulation time [s since epoch].
    #[must_use]
    pub fn current_time_seconds(&self) -> i64 {
        self.current_time_seconds
    }

    /// Read-only access to host-side particle storage.
    #[must_use]
    pub fn particle_store(&self) -> &ParticleStore {
        &self.particle_store
    }

    /// Consume the driver and return host-side particle storage.
    #[must_use]
    pub fn into_particle_store(self) -> ParticleStore {
        self.particle_store
    }

    /// Run one orchestrated backward timestep.
    ///
    /// All GPU dispatches are encoded into a single command encoder and
    /// submitted in one `queue.submit()` call. The driver always waits for
    /// GPU completion and downloads particle state, because source
    /// attribution needs host-side particle data.
    pub async fn run_timestep(
        &mut self,
        met: &MetTimeBracket<'_>,
        forcing: &ForwardStepForcing,
    ) -> Result<BackwardStepReport, TimeLoopError> {
        self.run_timestep_impl(met, forcing, false).await
    }

    /// Explicit legacy diagnostic only; never production or canonical-migration evidence.
    /// Retained for the existing independently owned synthetic/oracle diagnostics (#117).
    pub async fn run_legacy_diagnostic_timestep(
        &mut self,
        met: &MetTimeBracket<'_>,
        forcing: &ForwardStepForcing,
    ) -> Result<BackwardStepReport, TimeLoopError> {
        self.run_timestep_impl(met, forcing, true).await
    }

    async fn run_timestep_impl(
        &mut self,
        met: &MetTimeBracket<'_>,
        forcing: &ForwardStepForcing,
        legacy_diagnostic: bool,
    ) -> Result<BackwardStepReport, TimeLoopError> {
        self.device_failure.check()?;
        let result = self.run_step(met, forcing, legacy_diagnostic).await;
        self.device_failure.record(result)
    }

    async fn run_step(
        &mut self,
        met: &MetTimeBracket<'_>,
        forcing: &ForwardStepForcing,
        legacy_diagnostic: bool,
    ) -> Result<BackwardStepReport, TimeLoopError> {
        if !self.has_remaining_steps() {
            return Err(TimeLoopError::SimulationComplete);
        }
        require_accepted_samples(&self.gpu_context, self.turbulence_sampling.as_ref())?;

        if !legacy_diagnostic && met.canonical.is_none() {
            return Err(crate::gpu::meteorology::MeteorologyCompositionError::Missing(
                "production advection requires #173 canonical meteorology; legacy-only provider inputs need #32").into());
        }
        if legacy_diagnostic && met.canonical.is_some() {
            return Err(
                crate::gpu::meteorology::MeteorologyCompositionError::Incompatible(
                    "canonical fields cannot enter the legacy diagnostic path",
                )
                .into(),
            );
        }
        admit_density_term(&self.gpu_context, met.canonical, forcing)?;
        // A per-step override cannot replace the run-owned carrier route or enable a velocity producer.
        if forcing.settling_enabled {
            return Err(crate::gpu::meteorology::MeteorologyCompositionError::Unsupported(
                "transport settling requires validated settling and sticky particle-stop state (#203; physics #35/#37)",
            ).into());
        }
        if !legacy_diagnostic {
            if self.config.compact_particles {
                return Err(
                    crate::gpu::meteorology::MeteorologyCompositionError::Unsupported(
                        "backward compaction (#214)",
                    )
                    .into(),
                );
            }
            let route = self.transport_settling.as_ref().ok_or(
                crate::gpu::meteorology::MeteorologyCompositionError::Missing(
                    "run-owned transport settling/carrier route",
                ),
            )?;
            route.stop_route(
                &self.gpu_context,
                -(crate::simulation::timeloop::time::timestep_seconds_f32(
                    self.config.timestep_seconds,
                )?),
            )?;
        }
        if let Some(canonical) = met.canonical {
            canonical.validate_production(&self.gpu_context)?;
            let grid = canonical.bracket().horizontal_grid();
            let release = &self.release_grid;
            if grid.nx != release.nx
                || grid.ny != release.ny
                || grid.xlon0_deg != release.xlon0
                || grid.ylat0_deg != release.ylat0
                || grid.dx_deg != release.dx
                || grid.dy_deg != release.dy
            {
                return Err(
                    crate::gpu::meteorology::MeteorologyCompositionError::Incompatible(
                        "canonical meteorology and particle coordinate grids differ",
                    )
                    .into(),
                );
            }
        }
        // O-04: GPU PBL by default; CPU fallback with FLEXPART_GPU_PBL_CPU=1.
        let use_gpu_pbl = is_gpu_pbl_enabled();
        let canonical_pbl = match met.canonical {
            Some(canonical) => canonical.drives_pbl(use_gpu_pbl)?,
            None => false,
        };
        let times = met
            .canonical
            .map(|canonical| {
                canonical
                    .bracket()
                    .resolve_step_times(self.current_time_seconds, -self.config.timestep_seconds)
            })
            .transpose()?;
        let timestamp = format_timestamp_seconds(self.current_time_seconds)?;
        let refuse_release = !legacy_diagnostic;
        #[cfg(test)]
        let refuse_release = refuse_release && !self.test_prescribed_receptors;
        // Every receptor is an instantaneous release at the run's first boundary.
        if refuse_release && self.step_index == 0 {
            return Err(
                crate::gpu::meteorology::MeteorologyCompositionError::Unsupported(
                    "Gaussian turbulent release initialization for backward receptors (#650, #113)",
                )
                .into(),
            );
        }
        let release_report = self.inject_logical_receptors(&timestamp)?;

        let interpolation_alpha = interpolation_alpha(
            met.time_t0_seconds,
            met.time_t1_seconds,
            self.current_time_seconds,
            self.config.time_bounds_behavior,
        )?;

        // O-02: upload wind_t0/t1 once per met bracket.
        if legacy_diagnostic {
            self.upload_dual_wind_if_bracket_changed(met)?;
        }

        if !canonical_pbl {
            let interpolated_surface = interpolate_surface_fields_linear(
                met.surface_t0,
                met.surface_t1,
                met.time_t0_seconds,
                met.time_t1_seconds,
                self.current_time_seconds,
                self.config.time_bounds_behavior,
            )?;
            if use_gpu_pbl {
                self.surface_field_buffer
                    .upload(&self.gpu_context, &interpolated_surface)?;
            } else {
                let computed_pbl = compute_pbl_parameters_from_met(
                    PblMetInputGrids {
                        surface: &interpolated_surface,
                        profile: None,
                    },
                    self.config.pbl_options,
                )?;
                self.pbl_buffers
                    .upload_state(&self.gpu_context, &computed_pbl.pbl_state)?;
            }
        }

        let dt_seconds = timestep_seconds_f32(self.config.timestep_seconds)?;

        forcing.check_species_shape()?;
        let skip_dry_deposition = forcing.skip_dry_deposition();
        let skip_wet_deposition = forcing.skip_wet_deposition();
        let skip_decay = forcing.skip_decay();

        let slot_count = self.particle_buffers.capacity();
        if !skip_dry_deposition {
            let dry_velocity = materialize_species_forcing_into(
                &forcing.dry_deposition_velocity_m_s,
                slot_count,
                "dry_deposition_velocity_m_s",
                &mut self.dry_forcing_scratch,
                &mut self.dry_uniform_cached,
            )?;
            if let Some(dry_velocity) = dry_velocity {
                let lanes = cast_species_lanes(dry_velocity, slot_count)?;
                self.dry_deposition_io
                    .upload_deposition_velocity(&self.gpu_context, lanes)?;
            }
        }
        if !skip_wet_deposition {
            let wet_scavenging = materialize_species_forcing_into(
                &forcing.wet_scavenging_coefficient_s_inv,
                slot_count,
                "wet_scavenging_coefficient_s_inv",
                &mut self.wet_scavenging_scratch,
                &mut self.wet_scavenging_uniform_cached,
            )?;
            let wet_fraction = forcing.wet_precipitating_fraction.materialize_into(
                slot_count,
                "wet_precipitating_fraction",
                &mut self.wet_fraction_scratch,
                &mut self.wet_fraction_uniform_cached,
            )?;
            if let Some(wet_scavenging) = wet_scavenging {
                let lanes = cast_species_lanes(wet_scavenging, slot_count)?;
                self.wet_deposition_io
                    .upload_scavenging_coefficient(&self.gpu_context, lanes)?;
            }
            if let Some(wet_fraction) = wet_fraction {
                self.wet_deposition_io
                    .upload_precipitating_fraction(&self.gpu_context, wet_fraction)?;
            }
        }

        self.staged_particles
            .set_dispatch_count(self.particle_buffers.particle_count());
        // ── Encode all GPU dispatches in a single command encoder ──────
        let (next_philox_counter, advection, submission) = {
            let mut encoder =
                self.gpu_context
                    .device
                    .create_command_encoder(&wgpu::CommandEncoderDescriptor {
                        label: Some("backward_timeloop_step_encoder"),
                    });

            if use_gpu_pbl {
                encode_pbl_diagnosis(
                    &self.gpu_context,
                    met.canonical,
                    times,
                    &self.surface_field_buffer,
                    PblDiagnosis {
                        kernel: &self.pbl_dispatch_kernel,
                        options: &self.config.pbl_options,
                        output: &self.pbl_buffers,
                    },
                    &mut encoder,
                )?;
            }

            if met.canonical.is_some() {
                // This driver keeps its transaction: the step works on a copy, and the commit
                // publishes it. The records then belong to this copy, not to the run.
                encoder.copy_buffer_to_buffer(
                    &self.particle_buffers.particle_buffer,
                    0,
                    &self.staged_particles.particle_buffer,
                    0,
                    self.particle_buffers.particle_buffer.size(),
                );
                self.retirement_records.encode_clear(&mut encoder);
            }
            let physics_particles = if met.canonical.is_some() {
                &self.staged_particles
            } else {
                &self.particle_buffers
            };

            // PBL values at the start position of the step.
            encode_turbulence_sampling(
                &self.gpu_context,
                &mut self.turbulence_sampling,
                physics_particles,
                &TurbulenceMeteorology {
                    canonical: met.canonical,
                    times,
                    step_grids: &self.pbl_buffers,
                    release_grid: &self.release_grid,
                },
                TurbulenceStep {
                    dt_seconds,
                    is_backward: true,
                    philox_key: self.config.philox_key,
                    initial_philox_counter: self.config.initial_philox_counter,
                    index: self.step_index,
                },
                &self.transport_status,
                &mut encoder,
            )?;

            // Advection: negative dt for backward time direction.
            let advection = if let Some(canonical) = met.canonical {
                let step = ResidentAdvectionStep::encode(
                    &self.gpu_context,
                    &self.staged_particles,
                    &self.transport_status,
                    &self.retirement_records,
                    // New in each step: this driver does not check that every pass ran.
                    &ResidentTransportScratch::new(
                        &self.gpu_context,
                        self.staged_particles.capacity(),
                    )?,
                    0,
                    self.transport_settling
                        .as_ref()
                        .expect("production route preflight"),
                    canonical.fields(),
                    canonical.wind_qualification()?,
                    canonical.bracket().horizontal_grid(),
                    [
                        times.expect("canonical times resolved").current,
                        times.expect("canonical times resolved").predicted,
                    ],
                    TimeDirection::Backward.advection_dt_seconds(dt_seconds),
                    false,
                    self.config.velocity_to_grid_scale,
                    crate::simulation::ForwardXDisplacementScaling::FixedRunScale,
                    &self.resident_advection_kernels,
                    self.turbulence_sampling
                        .as_ref()
                        .and_then(TurbulenceSampling::above_layer),
                    &mut encoder,
                )?;

                Some(step)
            } else {
                crate::gpu::encode_advection_dual_wind_gpu_with_kernel(
                    &self.gpu_context,
                    &self.particle_buffers,
                    self.dual_wind_buffers
                        .as_ref()
                        .expect("explicit diagnostic upload"),
                    interpolation_alpha,
                    TimeDirection::Backward.advection_dt_seconds(dt_seconds),
                    self.config.velocity_to_grid_scale,
                    &self.dual_wind_dispatch_kernel,
                    &mut encoder,
                )?;
                None
            };
            // B-01 MVP: turbulence and deposition use positive dt magnitude.
            let langevin_step = LangevinStep {
                dt_seconds,
                rho_grad_over_rho: forcing.rho_grad_over_rho,
                n_substeps: 4,
            };

            let sampling = self
                .turbulence_sampling
                .as_ref()
                .expect("sampled before the transport");
            encode_hanna_params_gpu_with_kernel(
                &self.gpu_context,
                physics_particles,
                &sampling.inputs(&self.transport_status)?,
                &self.hanna_params_output,
                &self.hanna_dispatch_kernel,
                &mut encoder,
            )?;

            let next_pc =
                encode_update_particles_turbulence_langevin_gpu_with_hanna_output_and_kernel(
                    &self.gpu_context,
                    physics_particles,
                    &self.hanna_params_output,
                    langevin_step,
                    self.config.philox_key,
                    self.philox_counter,
                    &self.langevin_dispatch_kernel,
                    &mut encoder,
                )?;

            // The top applies to the displacement of the turbulence as to that of the wind (#644).
            if let Some(step) = &advection {
                self.turbulence_top_kernel.encode(
                    &self.gpu_context,
                    physics_particles,
                    step,
                    &mut encoder,
                );
            }

            if !skip_dry_deposition {
                encode_dry_deposition_probability_gpu_with_kernel(
                    &self.gpu_context,
                    physics_particles,
                    &self.dry_deposition_io,
                    DryDepositionStepParams {
                        dt_seconds,
                        reference_height_m: self.config.dry_reference_height_m,
                    },
                    &self.dry_deposition_dispatch_kernel,
                    &mut encoder,
                )?;
            }

            if !skip_wet_deposition {
                encode_wet_deposition_probability_gpu_with_kernel(
                    &self.gpu_context,
                    physics_particles,
                    &self.wet_deposition_io,
                    WetDepositionStepParams { dt_seconds },
                    &self.wet_deposition_dispatch_kernel,
                    &mut encoder,
                )?;
            }

            // B-01 MVP: decay uses positive dt magnitude like deposition.
            if !skip_decay {
                encode_decay_gpu_with_kernel(
                    &self.gpu_context,
                    physics_particles,
                    DecayStepParams {
                        dt_seconds,
                        decay_constants_s_inv: forcing.decay_lanes(),
                    },
                    &self.decay_dispatch_kernel,
                    &mut encoder,
                )?;
            }

            if let Some(step) = &advection {
                step.encode_commit(
                    &self.gpu_context,
                    &self.staged_particles,
                    &self.particle_buffers,
                    &self.resident_advection_kernels,
                    &mut encoder,
                );
            } else {
                // The commit refuses a canonical step. The legacy path has only this verdict.
                sampling.encode_verdict(&self.transport_status, &mut encoder);
            }
            let submission = self.gpu_context.submit(encoder.finish())?;
            if let (Some(canonical), Some(_)) = (met.canonical, &advection) {
                canonical.transport_submitted();
            }
            (next_pc, advection, submission)
        };

        #[cfg(test)]
        {
            self.latest_advection = advection.clone();
        }
        wait_for_submission(&self.gpu_context, submission)?;
        if let Some(step) = &advection {
            step.require_success(&self.gpu_context).await?;
        }
        require_accepted_samples(&self.gpu_context, self.turbulence_sampling.as_ref())?;
        self.philox_counter = next_philox_counter;

        self.sync_store_from_gpu().await?;
        let source_collections = collect_source_collections(
            &self.particle_store,
            &self.release_grid,
            &self.config.source_regions,
        );
        let report = BackwardStepReport {
            step_index: self.step_index,
            timestamp,
            simulation_time_seconds: self.current_time_seconds,
            interpolation_alpha,
            released_count: release_report.released_count,
            released_slots: release_report.released_slots,
            active_particle_count: self.particle_store.active_count(),
            source_collections,
            next_philox_counter: self.philox_counter,
        };

        self.step_index += 1;
        self.current_time_seconds = self
            .current_time_seconds
            .saturating_sub(self.config.timestep_seconds);

        Ok(report)
    }

    /// Run until `end_timestamp` using fixed forcing and one met bracket.
    /// Explicit legacy diagnostic loop; never canonical production validation.
    pub async fn run_legacy_diagnostic_to_end(
        &mut self,
        met: &MetTimeBracket<'_>,
        forcing: &ForwardStepForcing,
    ) -> Result<Vec<BackwardStepReport>, TimeLoopError> {
        let mut reports = Vec::new();
        while self.has_remaining_steps() {
            reports.push(self.run_legacy_diagnostic_timestep(met, forcing).await?);
        }
        Ok(reports)
    }

    /// Integrate the canonical production path through the inclusive final step.
    pub async fn run_to_end(
        &mut self,
        met: &MetTimeBracket<'_>,
        forcing: &ForwardStepForcing,
    ) -> Result<Vec<BackwardStepReport>, TimeLoopError> {
        let mut reports = Vec::new();
        while self.has_remaining_steps() {
            reports.push(self.run_timestep(met, forcing).await?);
        }
        Ok(reports)
    }

    /// Upload wind_t0 and wind_t1 to dual-time GPU buffers if the met bracket
    /// changed. Creates buffers on first call. Skips when the bracket is
    /// unchanged (only `alpha` varies within a bracket).
    fn upload_dual_wind_if_bracket_changed(
        &mut self,
        met: &MetTimeBracket<'_>,
    ) -> Result<(), TimeLoopError> {
        let bracket_changed = self.current_met_t0_seconds != Some(met.time_t0_seconds)
            || self.current_met_t1_seconds != Some(met.time_t1_seconds);
        if !bracket_changed {
            return Ok(());
        }

        if let Some(buffers) = &self.dual_wind_buffers {
            buffers.upload_t0(&self.gpu_context, met.wind_t0)?;
            buffers.upload_t1(&self.gpu_context, met.wind_t1)?;
        } else {
            self.dual_wind_buffers = Some(DualWindBuffers::from_fields(
                &self.gpu_context,
                met.wind_t0,
                met.wind_t1,
            )?);
        }

        self.current_met_t0_seconds = Some(met.time_t0_seconds);
        self.current_met_t1_seconds = Some(met.time_t1_seconds);
        Ok(())
    }

    async fn sync_store_from_gpu(&mut self) -> Result<(), TimeLoopError> {
        let updated = self
            .particle_buffers
            .download_particles(&self.gpu_context)
            .await?;
        self.particle_store.as_mut_slice().copy_from_slice(&updated);
        self.particle_store.recount_active();
        Ok(())
    }
}

pub(super) fn collect_source_collections(
    store: &ParticleStore,
    grid: &GridDomain,
    source_regions: &[BackwardSourceRegionConfig],
) -> BTreeMap<String, BackwardSourceCollection> {
    let mut collections: BTreeMap<String, BackwardSourceCollection> = source_regions
        .iter()
        .map(|source| (source.name.clone(), BackwardSourceCollection::default()))
        .collect();
    if source_regions.is_empty() {
        return collections;
    }

    for particle in store.as_slice() {
        if !particle.is_active() {
            continue;
        }
        for source in source_regions {
            if source.contains_particle(particle, grid) {
                if let Some(collection) = collections.get_mut(&source.name) {
                    collection.hit_count += 1;
                    collection.total_mass_kg += particle.mass[0];
                }
            }
        }
    }

    collections
}

fn build_receptor_release_configs(
    receptors: &[BackwardReceptorConfig],
    release_timestamp: &str,
) -> Vec<LegacyReleaseConfig> {
    receptors
        .iter()
        .map(|receptor| LegacyReleaseConfig {
            name: receptor.name.clone(),
            start_time: release_timestamp.to_string(),
            end_time: release_timestamp.to_string(),
            lon: receptor.lon,
            lat: receptor.lat,
            z_min: receptor.z_m,
            z_max: receptor.z_m,
            mass_kg: receptor.mass_kg,
            particle_count: receptor.particle_count,
            species_masses_kg: receptor.species_masses_kg.clone(),
            raw: BTreeMap::new(),
        })
        .collect()
}
