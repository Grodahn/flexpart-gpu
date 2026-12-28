//! Execution of one logical population in resident cohorts (#577).
//!
//! A cohort is a [`ForwardTimeLoopDriver`] that owns a contiguous range of the logical indices of
//! one admitted allocation. This module holds no transport. It decides which cohorts exist, moves
//! them through the same steps, adds their exact ledgers and withholds every result until the
//! complete population has passed. `docs/cohort-scheduler.md` owns the contract.
//!
//! FLEXPART 11.2 has no cohorts. The partition must therefore not change any result.
//!
//! ```rust,ignore
//! let mut run = CohortRun::admit(context, setup, ReleaseAllocationInput::Fresh, plan)?;
//! while let Some(mut batch) = run.next_batch().await? {
//!     while let Some(bracket) = weather.next_bracket().await? {
//!         let mut slot = CanonicalMeteorologySlot::default();
//!         let owners = batch.prepare_canonical_meteorology(&bracket.canonical()?, &mut slot)?;
//!         // for each step of the bracket:
//!         batch.run_timestep(&owners, &forcing).await?;
//!     }
//!     weather.require_complete()?;
//!     run.complete(batch).await?;
//!     weather.restart()?; // if a batch remains
//! }
//! let result = run.finish()?;
//! ```

use super::cohort_plan::{CohortDeviceLimits, CohortPlan, CohortRunFeatures};
use super::config::{validate_config, ForwardTimeLoopConfig, ForwardTimeLoopMode};
use super::error::TimeLoopError;
use super::forcing::ForwardStepForcing;
use super::forward::{BoundaryInventory, ForwardTimeLoopDriver};
use super::meteorology::{
    CanonicalMeteorologyBracket, CanonicalMeteorologyResources, CanonicalMeteorologySlot,
};
use crate::config::SpeciesConfig;
use crate::coords::GridDomain;
use crate::gpu::buffers::wait_for_submitted_work;
use crate::gpu::error_scopes::{await_with_device_errors, with_device_errors};
use crate::gpu::meteorology::MeteorologyCompositionError;
use crate::gpu::GpuContext;
use crate::particles::Particle;
use crate::release::{ReleaseAllocation, ReleaseSpec};
use crate::release_injection::{
    AdmittedReleaseAllocation, ForwardReleaseSchedule, ReleaseAllocationInput,
};
use crate::validation::mass_ledger::{LedgerBalance, MassLedger, MassLedgerSchema, SpeciesRequest};
use std::ops::Range;
use std::sync::Arc;

#[cfg(test)]
thread_local! {
    /// Fault for the next step of the cohort that starts at this logical index.
    pub(crate) static TEST_COHORT_FAULT: std::cell::Cell<Option<(u64, super::LedgerFault)>> = const { std::cell::Cell::new(None) };
}

/// Complete definition of the simulation, which no cohort changes.
#[derive(Clone)]
pub struct CohortRunSetup {
    /// Run configuration. Host synchronization in every step is refused.
    pub config: ForwardTimeLoopConfig,
    /// Ordered sources of the complete population.
    pub releases: Vec<ReleaseSpec>,
    /// Species table of the run.
    pub species: Vec<SpeciesConfig>,
    /// Horizontal grid of the releases and of the meteorology.
    pub release_grid: GridDomain,
    /// Operator selection. Only deterministic advection is supported.
    pub mode: ForwardTimeLoopMode,
    /// What the host keeps of the particles.
    pub output: CohortOutput,
}

/// Particle output of a cohort run.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum CohortOutput {
    /// No particle leaves the device.
    LedgerOnly,
    /// The host reads the particles of each cohort once, at the end of its horizon, and keeps the
    /// complete population (96 bytes per particle).
    FinalParticles,
}

/// One simulation whose population runs in cohorts.
///
/// It has no result before [`Self::finish`]. Any error or a dropped future of a call ends it.
pub struct CohortRun {
    context: Arc<GpuContext>,
    setup: CohortRunSetup,
    plan: CohortPlan,
    schedule: ForwardReleaseSchedule,
    admission: Arc<AdmittedReleaseAllocation>,
    /// Audited boundaries of a complete horizon, including the closing one.
    boundary_count: usize,
    started_batches: u64,
    completed_batches: u64,
    /// Merged ledger of the completed batches, one entry per boundary.
    boundaries: Vec<BoundaryInventory>,
    particles: Vec<Particle>,
    completed: Vec<CompletedBatch>,
    /// False during a call and after a failed or abandoned one.
    valid: bool,
    /// Ties a batch to the run that opened it.
    identity: Arc<()>,
}

/// Work of one completed batch, for the comparison with the plan.
#[derive(Debug, Clone, PartialEq, Eq, serde::Serialize)]
pub struct CompletedBatch {
    /// Logical indices of each cohort.
    pub cohorts: Vec<Range<u64>>,
    /// Brackets that the batch adopted. Its cohorts shared the resources of each one.
    pub adopted_brackets: u64,
}

/// Confirmed result of the complete population.
#[derive(Debug)]
pub struct CohortRunResult {
    /// Merged ledger of all boundaries, accepted by the #38 audit.
    pub ledger: MassLedger,
    /// Cumulative inventories at each boundary.
    pub balances: Vec<LedgerBalance>,
    /// Final state in the order of the logical index, empty with [`CohortOutput::LedgerOnly`].
    /// Particles that left the domain are inactive members of it.
    pub particles: Vec<Particle>,
    /// The one admission of all cohorts with its source evidence.
    pub admission: Arc<AdmittedReleaseAllocation>,
    /// Batches in the order of their execution.
    pub batches: Vec<CompletedBatch>,
}

impl CohortRun {
    /// Admit the complete population and check that the plan fits it, before any allocation.
    ///
    /// # Errors
    /// Refuses unsupported operators, invalid or unverified release evidence, and a plan for
    /// another population, grid or device, or one that does not cover every particle once.
    pub fn admit(
        context: Arc<GpuContext>,
        setup: CohortRunSetup,
        allocation: ReleaseAllocationInput<'_>,
        plan: CohortPlan,
    ) -> Result<Self, TimeLoopError> {
        CohortRunFeatures::of_run(&setup.config, setup.mode, false).require_supported()?;
        if setup.config.sync_particle_store_each_step {
            return Err(TimeLoopError::CohortRun(
                "the host cannot read all particles in every step",
            ));
        }
        ForwardTimeLoopDriver::validate_sources(
            &setup.config,
            &setup.releases,
            &setup.species,
            setup.mode,
        )?;
        let (start, end) = validate_config(&setup.config)?;
        let intervals = (end - start) / setup.config.timestep_seconds;
        let boundary_count =
            usize::try_from(intervals + 1).map_err(|_| TimeLoopError::MassLedgerRange)?;
        let schedule = ForwardReleaseSchedule::admit(
            &setup.releases,
            &setup.species,
            setup.release_grid.clone(),
            allocation,
        )?;
        let admission = schedule
            .shared_admission()
            .ok_or(TimeLoopError::CohortRun("no admitted release allocation"))?;
        let device = CohortDeviceLimits::from(&context.device.limits());
        if plan.sampling_order() != setup.config.transport_sampling_order {
            return Err(TimeLoopError::CohortRun(
                "the plan assumes another order of the transport sampler",
            ));
        }
        require_plan(&plan, admission.allocation(), &setup.release_grid, device)?;
        Ok(Self {
            context,
            setup,
            plan,
            schedule,
            admission,
            boundary_count,
            started_batches: 0,
            completed_batches: 0,
            boundaries: Vec::new(),
            particles: Vec::new(),
            completed: Vec::new(),
            valid: true,
            identity: Arc::new(()),
        })
    }

    /// The plan that this run executes.
    #[must_use]
    pub fn plan(&self) -> &CohortPlan {
        &self.plan
    }

    /// Whether a batch remains to be opened.
    #[must_use]
    pub fn has_remaining_batches(&self) -> bool {
        self.started_batches < self.plan.batch_count
    }

    /// Allocate the cohorts of the next batch, or return `None` after the last one.
    ///
    /// # Errors
    /// Fails while another batch is open, after an earlier failure, and when the device refuses a
    /// resource. The population is never reduced.
    pub async fn next_batch(&mut self) -> Result<Option<CohortBatch>, TimeLoopError> {
        self.begin_call()?;
        if self.started_batches != self.completed_batches {
            return Err(TimeLoopError::CohortRun(
                "the previous batch is not complete",
            ));
        }
        let Some(cohorts) = self.plan.batch(self.started_batches) else {
            self.valid = true;
            return Ok(None);
        };
        self.started_batches += 1;
        let mut members = Vec::new();
        for index in cohorts {
            let range = self
                .plan
                .cohort(index)
                .ok_or(TimeLoopError::CohortRun("the plan lacks a cohort"))?;
            members.push(self.open_cohort(range).await?);
        }
        self.valid = true;
        Ok(Some(CohortBatch {
            context: Arc::clone(&self.context),
            identity: Arc::clone(&self.identity),
            cohorts: members,
            boundaries: Vec::with_capacity(self.boundary_count),
            adopted_brackets: 0,
            valid: true,
        }))
    }

    async fn open_cohort(&self, range: Range<u64>) -> Result<Cohort, TimeLoopError> {
        let schedule = self.schedule.cohort(&range)?;
        let driver = ForwardTimeLoopDriver::new_cohort(
            Arc::clone(&self.context),
            self.setup.config.clone(),
            &self.setup.releases,
            &self.setup.species,
            self.setup.release_grid.clone(),
            self.setup.mode,
            &schedule,
        );
        // `wgpu` ends the process when nobody takes an error of the device.
        let driver = await_with_device_errors(&self.context.device, driver)
            .await
            .map_err(|error| device_error(&range, &error))??;
        Ok(Cohort {
            range,
            driver,
            released: 0,
        })
    }

    /// Confirm a batch at the end of its horizon, keep its contribution and free its resources.
    ///
    /// The contribution stays unconfirmed until [`Self::finish`].
    ///
    /// # Errors
    /// Refuses a batch of another run, one that failed or has steps left, and one whose device
    /// verdict, releases or final identities are not complete. The run has then failed.
    pub async fn complete(&mut self, batch: CohortBatch) -> Result<(), TimeLoopError> {
        self.begin_call()?;
        if !Arc::ptr_eq(&batch.identity, &self.identity) {
            return Err(TimeLoopError::CohortRun("the batch belongs to another run"));
        }
        if !batch.valid {
            return Err(TimeLoopError::RunFailed);
        }
        if batch.boundaries.len() != self.boundary_count || batch.has_remaining_steps() {
            return Err(TimeLoopError::RunIncomplete);
        }
        let mut ranges = Vec::with_capacity(batch.cohorts.len());
        for mut cohort in batch.cohorts {
            let (driver, output) = (&mut cohort.driver, self.setup.output);
            let confirmed = await_with_device_errors(&self.context.device, async {
                driver.finalize().await?;
                if output == CohortOutput::FinalParticles {
                    driver.sync_particle_store().await?;
                }
                Ok::<_, TimeLoopError>(())
            });
            confirmed
                .await
                .map_err(|error| device_error(&cohort.range, &error))??;
            if cohort.released != cohort.range.end - cohort.range.start {
                return Err(TimeLoopError::CohortRun(
                    "a cohort did not release its members",
                ));
            }
            if self.setup.output == CohortOutput::FinalParticles {
                let mut particles = cohort.driver.particle_store().as_slice().to_vec();
                particles.sort_unstable_by_key(Particle::logical_identity);
                require_members(self.admission.allocation(), &cohort.range, &particles)?;
                self.particles.append(&mut particles);
            }
            ranges.push(cohort.range);
        }
        // The drivers are gone, but the device frees their buffers only during a wait.
        wait_for_submitted_work(&self.context)?;
        if self.boundaries.is_empty() {
            self.boundaries = batch.boundaries;
        } else {
            for (sum, part) in self.boundaries.iter_mut().zip(&batch.boundaries) {
                sum.merge(part)?;
            }
        }
        self.completed.push(CompletedBatch {
            cohorts: ranges,
            adopted_brackets: batch.adopted_brackets,
        });
        self.completed_batches += 1;
        self.valid = true;
        Ok(())
    }

    /// Audit the merged ledger of the complete population and release the result.
    ///
    /// # Errors
    /// Fails after any earlier failure, while a batch is missing, and when the merged ledger does
    /// not close or does not contain exactly the admitted mass.
    pub fn finish(self) -> Result<CohortRunResult, TimeLoopError> {
        if !self.valid {
            return Err(TimeLoopError::RunFailed);
        }
        if self.completed_batches != self.plan.batch_count {
            return Err(TimeLoopError::RunIncomplete);
        }
        let allocation = self.admission.allocation();
        let last = self
            .boundaries
            .last()
            .ok_or(TimeLoopError::MassLedgerUnavailable)?;
        if !last.injected_exactly(&allocation.releases) {
            return Err(TimeLoopError::CohortRun(
                "the injected mass differs from the admitted allocation",
            ));
        }
        let interval = self.setup.config.timestep_seconds.unsigned_abs();
        let time = |boundary: usize| boundary as u64 * interval;
        let species = &self.setup.species;
        let steps = self.boundaries.iter().enumerate().map(|(index, boundary)| {
            let terminal = index + 1 == self.boundary_count;
            boundary.observations(time(index), species.len(), terminal)
        });
        let ledger = MassLedger {
            schema: MassLedgerSchema::ForwardStableV1,
            species: species
                .iter()
                .enumerate()
                .map(|(slot, species)| SpeciesRequest {
                    id: species.name.clone(),
                    requested_kg: allocation
                        .species
                        .iter()
                        .filter(|total| usize::from(total.mass_slot) == slot)
                        .map(|total| total.inventory.requested_kg)
                        .sum(),
                })
                .collect(),
            sync_interval_seconds: interval,
            end_seconds: time(self.boundary_count - 1),
            steps: steps.collect(),
        };
        let balances = ledger.audit()?;
        Ok(CohortRunResult {
            ledger,
            balances,
            particles: self.particles,
            admission: self.admission,
            batches: self.completed,
        })
    }

    /// Mark the run as failed until the caller of this method reports success.
    fn begin_call(&mut self) -> Result<(), TimeLoopError> {
        if !std::mem::replace(&mut self.valid, false) {
            return Err(TimeLoopError::RunFailed);
        }
        Ok(())
    }
}

/// One resident cohort.
struct Cohort {
    range: Range<u64>,
    driver: ForwardTimeLoopDriver,
    /// Members that the driver has released.
    released: u64,
}

/// Cohorts that are resident together and take every step together.
pub struct CohortBatch {
    context: Arc<GpuContext>,
    identity: Arc<()>,
    cohorts: Vec<Cohort>,
    /// Merged ledger of the cohorts, one entry per accepted boundary.
    boundaries: Vec<BoundaryInventory>,
    adopted_brackets: u64,
    /// False during a step and after a failed or abandoned one.
    valid: bool,
}

impl CohortBatch {
    /// The device that all cohorts use, for the preparation of the meteorology.
    #[must_use]
    pub fn meteorology_context(&self) -> &Arc<GpuContext> {
        &self.context
    }

    /// Logical indices of the resident cohorts.
    pub fn cohorts(&self) -> impl Iterator<Item = &Range<u64>> {
        self.cohorts.iter().map(|cohort| &cohort.range)
    }

    /// Common simulation time of the cohorts [s since epoch].
    #[must_use]
    pub fn current_time_seconds(&self) -> i64 {
        self.cohorts[0].driver.current_time_seconds()
    }

    /// Whether at least one step, including the closing boundary, remains.
    #[must_use]
    pub fn has_remaining_steps(&self) -> bool {
        self.cohorts
            .iter()
            .any(|cohort| cohort.driver.has_remaining_steps())
    }

    /// Let every cohort adopt the same bracket through one slot.
    ///
    /// All cohorts stand at the same boundary, so none of them needs an earlier bracket any more.
    ///
    /// # Errors
    /// Fails like [`ForwardTimeLoopDriver::prepare_canonical_meteorology`] and changes no particle.
    pub fn prepare_canonical_meteorology<'source>(
        &mut self,
        bracket: &CanonicalMeteorologyBracket<'source>,
        slot: &mut CanonicalMeteorologySlot<'source>,
    ) -> Result<Arc<CanonicalMeteorologyResources<'source>>, TimeLoopError> {
        let mut shared: Option<Arc<CanonicalMeteorologyResources<'source>>> = None;
        let mut adopted = 0;
        for cohort in &self.cohorts {
            let prepared = with_device_errors(&self.context.device, || {
                cohort
                    .driver
                    .prepare_canonical_meteorology(bracket.clone(), slot)
            })
            .map_err(|error| device_error(&cohort.range, &error))??;
            adopted += u64::from(!prepared.reused);
            let resources = Arc::clone(prepared.resources());
            if !Arc::ptr_eq(
                shared.get_or_insert_with(|| Arc::clone(&resources)),
                &resources,
            ) {
                return Err(TimeLoopError::CohortRun("the cohorts share no bracket"));
            }
        }
        self.adopted_brackets += adopted;
        shared.ok_or(TimeLoopError::CohortRun("the batch has no cohort"))
    }

    /// Advance all cohorts by one step, then read and add their exact ledgers.
    ///
    /// Returns the number of particles that the step released.
    ///
    /// # Errors
    /// Fails like [`ForwardTimeLoopDriver::run_timestep`]. One failed cohort ends the batch, and
    /// with it the run, because the others have already moved.
    pub async fn run_timestep(
        &mut self,
        meteorology: &CanonicalMeteorologyResources<'_>,
        forcing: &ForwardStepForcing,
    ) -> Result<u64, TimeLoopError> {
        if !std::mem::replace(&mut self.valid, false) {
            return Err(TimeLoopError::RunFailed);
        }
        let result = self.step(meteorology, forcing).await;
        if result.is_err() {
            for cohort in &mut self.cohorts {
                cohort.driver.fail_run();
            }
        }
        self.valid = result.is_ok();
        result
    }

    async fn step(
        &mut self,
        meteorology: &CanonicalMeteorologyResources<'_>,
        forcing: &ForwardStepForcing,
    ) -> Result<u64, TimeLoopError> {
        let mut released = 0;
        #[cfg(test)]
        let mut fault = TEST_COHORT_FAULT.take();
        for cohort in &mut self.cohorts {
            #[cfg(test)]
            if let Some((_, fault)) = fault.take_if(|(start, _)| *start == cohort.range.start) {
                super::TEST_LEDGER_FAULT.set(Some(fault));
            }
            let step = cohort.driver.run_timestep(meteorology, forcing);
            let report = await_with_device_errors(&self.context.device, step)
                .await
                .map_err(|error| device_error(&cohort.range, &error))??;
            cohort.released += report.released_count as u64;
            released += report.released_count as u64;
        }
        let mut merged: Option<BoundaryInventory> = None;
        for cohort in &self.cohorts {
            let boundary = cohort.driver.download_boundary_inventory();
            let boundary = await_with_device_errors(&self.context.device, boundary)
                .await
                .map_err(|error| device_error(&cohort.range, &error))??;
            match &mut merged {
                Some(sum) => sum.merge(&boundary)?,
                None => merged = Some(boundary),
            }
        }
        let merged = merged.ok_or(TimeLoopError::CohortRun("the batch has no cohort"))?;
        if merged.step() as usize != self.boundaries.len() {
            return Err(TimeLoopError::CohortRun("a ledger boundary is missing"));
        }
        self.boundaries.push(merged);
        Ok(released)
    }
}

/// The device refused a resource or a command of the cohort with these logical indices.
fn device_error(range: &Range<u64>, error: &str) -> TimeLoopError {
    MeteorologyCompositionError::ResidentDevice(format!(
        "cohort {}..{}: {error}",
        range.start, range.end
    ))
    .into()
}

/// Check the plan against the run that it has to describe.
fn require_plan(
    plan: &CohortPlan,
    allocation: &ReleaseAllocation,
    grid: &GridDomain,
    device: CohortDeviceLimits,
) -> Result<(), TimeLoopError> {
    let planned = plan.device_limits;
    if planned.max_buffer_size > device.max_buffer_size
        || planned.max_storage_buffer_binding_size > device.max_storage_buffer_binding_size
        || planned.max_storage_buffers_per_shader_stage
            > device.max_storage_buffers_per_shader_stage
        || planned.max_compute_workgroups_per_dimension
            > device.max_compute_workgroups_per_dimension
    {
        return Err(TimeLoopError::CohortRun(
            "the plan assumes larger limits than the device has",
        ));
    }
    if plan.meteorology.nx as usize != grid.nx || plan.meteorology.ny as usize != grid.ny {
        return Err(TimeLoopError::CohortRun("the plan assumes another grid"));
    }
    // The fields of a plan are public, so its ranges are checked and not only its totals.
    let (mut cohorts, mut particles) = (0, 0);
    for batch in 0..plan.batch_count {
        let members = plan.batch(batch).filter(|members| members.start == cohorts);
        let resident = 1..=plan.max_resident_cohorts;
        let members = members.filter(|members| resident.contains(&(members.end - members.start)));
        let members = members.ok_or(TimeLoopError::CohortRun(
            "the batches do not contain every cohort once within the planned residency",
        ))?;
        for index in members.clone() {
            particles = plan
                .cohort(index)
                .filter(|range| range.start == particles && !range.is_empty())
                .ok_or(TimeLoopError::CohortRun(
                    "the cohorts do not cover every particle once",
                ))?
                .end;
        }
        cohorts = members.end;
    }
    if cohorts != plan.cohort_count
        || particles != allocation.total_logical_particles
        || plan.logical_particles != allocation.total_logical_particles
    {
        return Err(TimeLoopError::CohortRun(
            "the plan does not cover the admitted population",
        ));
    }
    Ok(())
}

/// Check that `particles`, ordered by identity, are exactly the members of `range` with their
/// admitted source and mass. A particle that left the domain keeps both.
fn require_members(
    allocation: &ReleaseAllocation,
    range: &Range<u64>,
    particles: &[Particle],
) -> Result<(), TimeLoopError> {
    let incomplete = TimeLoopError::CohortRun("the final particles are not the cohort");
    if particles.len() as u64 != range.end - range.start {
        return Err(incomplete);
    }
    for (index, particle) in range.clone().zip(particles) {
        let member = allocation
            .logical_particle(index)
            .map_err(crate::release_injection::ReleaseInjectionError::from)?;
        if particle.logical_identity().map(|id| u64::from(id.index())) != Some(index)
            || u32::try_from(particle.release_point) != Ok(member.release_ordinal)
            || particle.mass.map(f32::to_bits) != member.mass_kg.map(f32::to_bits)
        {
            return Err(incomplete);
        }
    }
    Ok(())
}
