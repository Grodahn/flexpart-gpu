//! Forward timestep phases, pending-work transitions, report and inclusive time advancement.

use super::forcing::PreparedForcing;
use super::meteorology::{admit_native_turbulence, PreparedMeteorology};
use super::operators::SubmittedStep;
use super::ForwardTimeLoopDriver;
use crate::gpu::meteorology::{MeteorologyCompositionError, MeteorologyTimeSelection};
use crate::release::ReleaseStepReport;
use crate::simulation::timeloop::config::ForwardTimeLoopMode;
use crate::simulation::timeloop::error::TimeLoopError;
use crate::simulation::timeloop::forcing::ForwardStepForcing;
use crate::simulation::timeloop::meteorology::{ForwardStepMeteorology, MetTimeBracket};
use crate::simulation::timeloop::options::{dur_ms, is_profiling_enabled};
use crate::simulation::timeloop::reports::{ForwardStepReport, StepTimingReport};
use crate::simulation::timeloop::time::format_timestamp_seconds;
use crate::simulation::timeloop::turbulence::admit_density_term;
use std::time::{Duration, Instant};

impl ForwardTimeLoopDriver {
    /// Run one orchestrated timestep with CPU/GPU overlap (O-03).
    ///
    /// The method is split into four phases:
    ///
    /// 1. **CPU prep** — surface interpolation, PBL computation, buffer
    ///    staging. Runs concurrently with the *previous* step's in-flight
    ///    GPU work.
    /// 2. **Wait previous GPU** — block until the previous submission
    ///    completes (no-op on the first step).
    /// 3. **Encode + submit** — build the command encoder and call
    ///    `queue.submit()`. Returns immediately; GPU starts asynchronously.
    /// 4. **Optional wait + readback** — if per-step synchronization or
    ///    deposition probability collection is enabled, block until *this*
    ///    step's GPU work finishes and download results.
    ///
    /// PBL buffers use a ping-pong double buffer so that CPU uploads for
    /// step N+1 never race with GPU reads from step N.
    ///
    /// A production step changes the particles in place, so a failed step ends the run:
    /// nothing restores the state before it, and no later step or output is accepted (#511).
    /// Without a readback the device may refuse a step that the host has already reported.
    /// Reports therefore describe queued work until [`finalize`](Self::finalize) succeeds.
    pub async fn run_timestep<'a>(
        &mut self,
        met: impl Into<ForwardStepMeteorology<'a>>,
        forcing: &ForwardStepForcing,
    ) -> Result<ForwardStepReport, TimeLoopError> {
        self.run_timestep_impl(met.into(), forcing, false).await
    }

    /// Explicit legacy diagnostic only; never production or canonical-migration evidence.
    /// Retained for the existing independently owned synthetic/oracle diagnostics (#117).
    pub async fn run_legacy_diagnostic_timestep(
        &mut self,
        met: &MetTimeBracket<'_>,
        forcing: &ForwardStepForcing,
    ) -> Result<ForwardStepReport, TimeLoopError> {
        self.run_timestep_impl(met.into(), forcing, true).await
    }

    async fn run_timestep_impl(
        &mut self,
        met: ForwardStepMeteorology<'_>,
        forcing: &ForwardStepForcing,
        legacy_diagnostic: bool,
    ) -> Result<ForwardStepReport, TimeLoopError> {
        self.device_failure.check()?;
        let submitted = self.latest_submitted_ledger_step;
        let result = self.run_step_phases(met, forcing, legacy_diagnostic).await;
        let result = self.device_failure.record(result);
        // An error before the submission of this step leaves the accepted state unchanged. A
        // failed confirmation of the step before, or an error after the submission, does not.
        let changed = self.latest_submitted_ledger_step != submitted;
        let refused = matches!(result, Err(TimeLoopError::RefusedPblSample));
        if result.is_err() && (changed || refused || self.device_failure.check().is_err()) {
            self.fail_run();
        }
        result
    }

    async fn run_step_phases(
        &mut self,
        met: ForwardStepMeteorology<'_>,
        forcing: &ForwardStepForcing,
        legacy_diagnostic: bool,
    ) -> Result<ForwardStepReport, TimeLoopError> {
        if legacy_diagnostic && !self.release_manager.supports_legacy_diagnostics() {
            return Err(
                crate::release_injection::ReleaseInjectionError::InjectionEvidence(
                    "legacy diagnostic steps need fresh unseeded releases and the fixed X scale; use the canonical step",
                )
                .into(),
            );
        }
        if self.run_failed {
            // Repeat the device verdict, which names the cause, if there is one.
            self.require_forward_ledger_success().await?;
        }
        if (legacy_diagnostic && self.latest_submitted_ledger_step.is_some())
            || (!legacy_diagnostic
                && self.step_index != 0
                && self.latest_submitted_ledger_step.is_none())
        {
            return Err(TimeLoopError::MassLedgerUnsupported(
                "cannot switch between diagnostic and production runs",
            ));
        }
        if !self.has_remaining_steps() {
            return Err(TimeLoopError::SimulationComplete);
        }
        let deterministic = self.mode == ForwardTimeLoopMode::DeterministicAdvectionOnly;
        if deterministic && legacy_diagnostic {
            return Err(TimeLoopError::DeterministicAdvection(
                "legacy diagnostic route",
            ));
        }
        let (met_with_surface, canonical) = match met {
            ForwardStepMeteorology::WithSurface(met) => (Some(met), met.canonical),
            ForwardStepMeteorology::CanonicalOnly(canonical) => {
                if !deterministic {
                    admit_native_turbulence(canonical)?;
                }
                (None, Some(canonical))
            }
        };
        let deterministic_forcing = deterministic
            .then(|| self.prepare_deterministic_forcing(forcing))
            .transpose()?;
        if !legacy_diagnostic && canonical.is_none() {
            return Err(crate::gpu::meteorology::MeteorologyCompositionError::Missing(
                "production advection requires #173 canonical meteorology; legacy-only provider inputs need #32").into());
        }
        if legacy_diagnostic && canonical.is_some() {
            return Err(
                crate::gpu::meteorology::MeteorologyCompositionError::Incompatible(
                    "canonical fields cannot enter the legacy diagnostic path",
                )
                .into(),
            );
        }
        if deterministic {
            forcing.check_density_gradient()?;
        } else {
            admit_density_term(&self.gpu_context, canonical, forcing)?;
        }
        // A per-step override cannot replace the run-owned carrier route or enable a velocity producer.
        if forcing.settling_enabled {
            return Err(crate::gpu::meteorology::MeteorologyCompositionError::Unsupported(
                "transport settling requires validated settling and sticky particle-stop state (#203; physics #35/#37)",
            ).into());
        }
        if !legacy_diagnostic {
            let route = self.transport_settling.as_ref().ok_or(
                crate::gpu::meteorology::MeteorologyCompositionError::Missing(
                    "run-owned transport settling/carrier route",
                ),
            )?;
            route.stop_route(
                &self.gpu_context,
                crate::simulation::timeloop::time::timestep_seconds_f32(
                    self.config.timestep_seconds,
                )?,
            )?;
        }
        if let Some(canonical) = canonical {
            canonical.validate_production(&self.gpu_context)?;
            if deterministic || met_with_surface.is_none() {
                canonical
                    .bracket()
                    .require_run_target(&self.canonical_run_target)?;
            }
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
            // #286: reject incompatible regional geometry before any operator is encoded.
            if self.config.x_displacement_scaling
                == crate::simulation::ForwardXDisplacementScaling::StageLocalLatitude
            {
                crate::gpu::advection_resident::RegionalXGeometry::from_grid(grid)?;
            }
            // #618: the grid and the run are admitted, so only the heights are new here.
            for analysis in canonical.fields()[0].prepared_advection_sources() {
                let levels = analysis.source().uv().source_identity().levels;
                self.config
                    .transport_sampling_order
                    .admit_levels(levels)
                    .map_err(TimeLoopError::CellIndexOrder)?;
            }
        }
        let step_number =
            u32::try_from(self.step_index).map_err(|_| TimeLoopError::MassLedgerRange)?;
        let terminal = !legacy_diagnostic && self.is_terminal_ledger_step(step_number)?;
        if !legacy_diagnostic {
            if self.ledger_duration_seconds % self.config.timestep_seconds != 0 {
                return Err(TimeLoopError::MassLedgerUnsupported(
                    "terminal time must align with the v1 synchronization interval",
                ));
            }
            let species = &self
                .config
                .transport_settling
                .as_ref()
                .expect("canonical species ownership checked")
                .species;
            if !forcing
                .wet_scavenging_coefficient_s_inv
                .iter()
                .all(super::super::forcing::ParticleForcingField::is_zero)
                || !forcing.wet_precipitating_fraction.is_zero()
                || species
                    .iter()
                    .any(|s| s.below_cloud_wet_active() || s.in_cloud_wet_active())
            {
                return Err(TimeLoopError::MassLedgerUnsupported(
                    "#34 pre-release canonical wet-deposition mass credits are unavailable",
                ));
            }
            if !forcing.skip_dry_deposition()
                || species
                    .iter()
                    .any(crate::config::SpeciesConfig::dry_deposition_active)
            {
                return Err(TimeLoopError::MassLedgerUnsupported(
                    "#37 transport-substep dry-deposition mass credits are unavailable",
                ));
            }
            if forcing
                .decay_constant_s_inv
                .iter()
                .any(|lambda| *lambda != 0.0)
                || species
                    .iter()
                    .any(crate::config::SpeciesConfig::decay_active)
            {
                return Err(TimeLoopError::MassLedgerUnsupported(
                    "#39 coupled dry/decay and deposited-stock decay are unavailable",
                ));
            }
            if self.config.spatial_sort.is_some() {
                return Err(TimeLoopError::MassLedgerUnsupported(
                    "host spatial sorting cannot mutate a production ledger transaction",
                ));
            }
        }
        self.require_enabled_deposition(forcing)?;
        let times = canonical
            .filter(|_| !terminal)
            .map(|canonical| {
                canonical
                    .bracket()
                    .resolve_step_times(self.current_time_seconds, self.config.timestep_seconds)
            })
            .transpose()?;
        if legacy_diagnostic {
            self.apply_spatial_sort_if_enabled()?;
        }

        let profiling = is_profiling_enabled();
        let total_start = profiling.then(Instant::now);

        // ── Phase 1: CPU prep (overlaps with previous GPU submission) ──

        let timestamp = format_timestamp_seconds(self.current_time_seconds)?;
        let mut batch = if legacy_diagnostic {
            None
        } else {
            self.release_manager.prepare_batch(
                &timestamp,
                self.particle_buffers.capacity() - self.next_production_slot,
                self.config.philox_key,
            )?
        };
        self.release_producer.prepare_sampling(
            batch
                .as_mut()
                .map_or_else(Vec::new, |(_, batch)| std::mem::take(&mut batch.samples)),
        );
        let mut release_identity = self.release_identity.clone();
        let release = batch
            .as_ref()
            .map_or(&[][..], |(_, batch)| batch.as_slice());
        // timemanager_mod.f90:353 places a release at the last boundary, and 418 leaves the loop before
        // init_particle (477). So these particles stay without a turbulent start state. Nothing
        // transports them: the run has no further step, and no run starts from the particles of another.
        let initialize_release = !deterministic && !terminal && !release.is_empty();
        #[cfg(test)]
        let initialize_release = initialize_release && !self.test_prescribed_release;
        if initialize_release {
            let surface = canonical.and_then(|met| met.pbl_surface()).ok_or(
                MeteorologyCompositionError::Missing(
                    "canonical analysis PBL grids for Gaussian turbulent release (#650)",
                ),
            )?;
            let Some(MeteorologyTimeSelection::Instantaneous(release_time)) =
                times.map(|times| times.current)
            else {
                return Err(MeteorologyCompositionError::Missing(
                    "start time of the step for Gaussian turbulent release (#650)",
                )
                .into());
            };
            self.release_producer.prepare_turbulence(
                &self.gpu_context,
                surface,
                release_time,
                &self.particle_buffers,
                self.next_production_slot..self.next_production_slot + release.len(),
                self.config.philox_key,
                self.config.initial_philox_counter,
            )?;
        }
        let release_report = if legacy_diagnostic {
            let report = self
                .release_manager
                .legacy
                .as_mut()
                .ok_or(
                    crate::release_injection::ReleaseInjectionError::InjectionEvidence(
                        "legacy diagnostics require fresh unseeded sources",
                    ),
                )?
                .inject_for_time(&timestamp, &mut self.particle_store)?;
            if let Some(identity) = &mut release_identity {
                identity.assign_slots(&mut self.particle_store, &report.released_slots)?;
            }
            self.particle_buffers.upload_particle_slots(
                &self.gpu_context,
                &self.particle_store,
                &report.released_slots,
            )?;
            self.release_identity = release_identity.clone();
            report
        } else {
            ReleaseStepReport {
                released_count: release.len(),
                released_slots: (self.next_production_slot
                    ..self.next_production_slot + release.len())
                    .collect(),
            }
        };

        // O-07: After release, widen the dispatch window to cover both the
        // compacted active prefix from the previous step and newly released
        // particles (which the release manager placed at the first free
        // slots immediately after the active prefix).
        if self.use_compaction && legacy_diagnostic {
            self.particle_buffers
                .set_dispatch_count(self.particle_store.active_count());
        }

        let prepared_met = match met_with_surface {
            Some(met) if !deterministic => {
                if legacy_diagnostic {
                    self.upload_dual_wind_if_bracket_changed(met)?;
                }
                self.prepare_meteorology(met, profiling)?
            }
            _ => self.prepare_native_meteorology(canonical.expect("canonical preflight"))?,
        };
        let PreparedMeteorology {
            interpolation_alpha,
            wind_upload_dur,
            wind_interp_dur,
            surf_interp_dur,
            pbl_dur,
            pbl_upload_dur,
            ..
        } = prepared_met;

        let prepared_forcing = match deterministic_forcing {
            Some(prepared) => prepared,
            None => self.prepare_forcing(forcing, profiling)?,
        };
        let PreparedForcing {
            skip_dry_deposition,
            skip_wet_deposition,
            forcing_dur,
            dep_upload_dur,
            ..
        } = prepared_forcing;

        // ── Phase 2: Wait for previous GPU submission ──────────────────

        let t = (profiling && self.pending_submission.is_some()).then(Instant::now);
        self.wait_for_pending_submission()?;
        let wait_prev_dur = t.map_or(Duration::ZERO, |t| t.elapsed());

        let dispatch = if self.use_compaction && !legacy_diagnostic {
            self.next_production_slot + release.len()
        } else {
            self.particle_buffers.particle_count()
        };
        if !legacy_diagnostic {
            self.particle_buffers.set_dispatch_count(dispatch);
        }

        // ── Phase 3: Encode + submit (non-blocking) ───────────────────

        let submitted = self.submit_operators(
            &prepared_met,
            canonical,
            times,
            &prepared_forcing,
            forcing,
            profiling,
            release,
        );
        self.release_producer.clear_turbulence_inputs();
        let SubmittedStep {
            submission,
            next_philox_counter,
            gpu_encode_dur,
            advection,
            release_payload,
        } = submitted?;

        #[cfg(test)]
        {
            if advection.is_some() {
                self.latest_advection = advection;
            }
        }
        #[cfg(not(test))]
        drop(advection);
        if !legacy_diagnostic {
            self.latest_submitted_ledger_step = Some(step_number);
            if initialize_release {
                self.turbulent_release_steps.push(step_number);
            }
            self.latest_release = Some((release.len(), release_payload));
            self.next_production_slot += release.len();
            if let Some((schedule, _)) = batch {
                self.release_manager = schedule;
            }
        }
        self.pending_submission = Some(submission);
        if !deterministic {
            self.pbl_write_index = 1 - self.pbl_write_index;
        }

        // ── Phase 4: Optional wait + readback ──────────────────────────
        // When profiling, we always poll to measure `gpu_exec`. When
        // collecting deposition probabilities or syncing the particle
        // store, the async download methods poll internally.

        let gpu_exec_dur = if profiling {
            let t = Instant::now();
            self.wait_for_pending_submission()?;
            t.elapsed()
        } else {
            Duration::ZERO
        };

        if profiling
            || self.use_compaction
            || self.config.sync_particle_store_each_step
            || self.config.collect_deposition_probabilities_each_step
        {
            self.require_forward_ledger_success().await?;
        }
        self.philox_counter = next_philox_counter;
        let collect = self.config.collect_deposition_probabilities_each_step;
        let collected_dry = self
            .dry_deposition
            .as_ref()
            .filter(|_| collect && !skip_dry_deposition);
        let dry_probability = if let Some(dry) = collected_dry {
            let result = dry.io.download_probabilities(&self.gpu_context).await?;
            self.pending_submission = None;
            result
        } else {
            Vec::new()
        };
        let collected_wet = self
            .wet_deposition
            .as_ref()
            .filter(|_| collect && !skip_wet_deposition);
        let wet_probability = if let Some(wet) = collected_wet {
            let result = wet.io.download_probabilities(&self.gpu_context).await?;
            self.pending_submission = None;
            result
        } else {
            Vec::new()
        };

        let t_compact = profiling.then(Instant::now);
        if self.use_compaction && !terminal {
            self.wait_for_pending_submission()?;
            let active_count = self
                .compaction_buffers
                .as_ref()
                .expect("compaction buffers allocated when compaction is enabled")
                .download_active_count(&self.gpu_context)
                .await? as usize;
            self.particle_buffers.set_dispatch_count(active_count);
            self.particle_store.reset_after_compaction(active_count);
            if !legacy_diagnostic {
                self.next_production_slot = active_count;
            }
        }
        if self.use_compaction && terminal {
            self.particle_buffers.set_dispatch_count(dispatch);
            self.particle_store.reset_after_compaction(dispatch);
        }
        if self.config.sync_particle_store_each_step {
            self.wait_for_pending_submission()?;
            self.sync_store_from_gpu().await?;
        }
        let compaction_dur = t_compact.map_or(Duration::ZERO, |t| t.elapsed());

        let timing = if profiling {
            let total_dur = total_start.map_or(Duration::ZERO, |t| t.elapsed());
            let report = StepTimingReport {
                wind_interp_ms: dur_ms(wind_interp_dur),
                surf_interp_ms: dur_ms(surf_interp_dur),
                pbl_ms: dur_ms(pbl_dur),
                wind_upload_ms: dur_ms(wind_upload_dur),
                pbl_upload_ms: dur_ms(pbl_upload_dur),
                forcing_ms: dur_ms(forcing_dur),
                dep_upload_ms: dur_ms(dep_upload_dur),
                wait_prev_gpu_ms: dur_ms(wait_prev_dur),
                gpu_encode_ms: dur_ms(gpu_encode_dur),
                gpu_exec_ms: dur_ms(gpu_exec_dur),
                compaction_ms: dur_ms(compaction_dur),
                total_ms: dur_ms(total_dur),
            };
            report.print_summary(self.step_index);
            Some(report)
        } else {
            None
        };

        let report = ForwardStepReport {
            step_index: self.step_index,
            timestamp,
            simulation_time_seconds: self.current_time_seconds,
            interpolation_alpha,
            released_count: release_report.released_count,
            released_slots: release_report.released_slots,
            // In performance mode without per-step host sync, this value reflects
            // the host-side cached count and can lag GPU-side deactivations.
            active_particle_count: self.particle_store.active_count(),
            dry_deposition_probability: dry_probability,
            wet_deposition_probability: wet_probability,
            next_philox_counter: self.philox_counter,
            timing,
        };

        self.step_index += 1;
        self.current_time_seconds = self
            .current_time_seconds
            .saturating_add(self.config.timestep_seconds);

        Ok(report)
    }
}
