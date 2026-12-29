//! An M1-SCALE stage through the cohort scheduler (#577).
//!
//! The cohort size is an artificial limit, so that a population that fits as a whole can be compared
//! with its partition. `particles.bin` has the format of the other modes and the order of the
//! logical index, which is the slot order of a release at one instant. Its hash can therefore be
//! compared with `performance` and `exits`.
//!
//! The buffer counts of the report are the requests of the plan. Memory of the device is sampled
//! from outside, as in V2 and V3. The report adds what the allocator of `wgpu` has reserved.
//!
//! With `--weather-cache` the plan contains the budget of the cache (#572). The device budget of the
//! plan grows with it, so the cache does not change the partition.
//!
//! [`run_batches`] is the only batch loop of this program. [`batch_loop_residency`] states what this
//! loop guarantees about the lifetimes of the weather, and every plan uses it.

use super::{analysis_records, milliseconds, sha256_hex, write_checkpoint, Session, Weather};
use anyhow::{bail, ensure, Context, Result};
use flexpart_gpu::{
    gpu::{
        buffers::{observe_submissions, SubmissionObservation},
        GpuContext,
    },
    release::ReleaseTime,
    release_injection::ReleaseAllocationInput,
    simulation::{
        cohort_plan::{
            CohortPlan, CohortPlanRequest, CohortRunFeatures, HostMemory, MemoryBudget,
            MeteorologyResidency, SafetyMargin,
        },
        cohorts::{CohortBatch, CohortOutput, CohortRun, CohortRunSetup},
        weather::{PreparedWeather, WeatherBracket, WeatherMemory, WeatherSource, WeatherStream},
        CanonicalMeteorologySlot, ForwardStepForcing, ForwardTimeLoopMode,
    },
};
use serde::Serialize;
use serde_json::{json, Value};
use std::{cell::RefCell, path::Path, rc::Rc, sync::Arc, time::Instant};

/// Particle record [bytes], the largest buffer that grows with the capacity.
const PARTICLE_BYTES: u64 = 96;
/// Decimal policy ceiling of the planner for one buffer [bytes].
const BUFFER_CEILING_BYTES: u64 = 2_000_000_000;

pub(super) struct CohortArguments {
    spread: bool,
    particles: usize,
    /// Artificial limit of one cohort.
    cohort: u64,
    /// Full cohorts that the artificial device budget admits together.
    resident: u64,
}

impl CohortArguments {
    pub(super) fn parse(arguments: &[String]) -> Result<Self> {
        let [source, particles, cohort, resident] = arguments else {
            bail!("{}", super::USAGE);
        };
        let parsed = Self {
            spread: match source.as_str() {
                "point" => false,
                "spread" => true,
                _ => bail!("{}", super::USAGE),
            },
            particles: particles.parse()?,
            cohort: cohort.parse()?,
            resident: resident.parse()?,
        };
        ensure!(
            parsed.particles > 0 && parsed.cohort > 0 && parsed.resident > 0,
            "particles, cohort and resident cohorts must be positive"
        );
        Ok(parsed)
    }
}

/// The plan with the artificial limits. Both only lower what the device offers.
fn plan(
    session: &Session<'_>,
    weather: &Weather<'_>,
    arguments: &CohortArguments,
    intervals: u64,
) -> Result<CohortPlan> {
    let grid = &session.preparation.grid;
    let limits = session.ctx.device.limits();
    let largest = limits
        .max_buffer_size
        .min(limits.max_storage_buffer_binding_size)
        .min(BUFFER_CEILING_BYTES);
    let capped = arguments
        .cohort
        .checked_mul(PARTICLE_BYTES)
        .context("cohort size")?;
    let meteorology = batch_loop_residency(
        [
            u32::try_from(grid.nx)?,
            u32::try_from(grid.ny)?,
            // The ground is a common height of its own.
            u32::try_from(session.preparation.model_levels + 1)?,
        ],
        u32::try_from(weather.analyses_per_pass())?,
        weather.cache_statistics().budget,
    )?;
    let request = |logical_particles, budget| -> Result<CohortPlanRequest> {
        Ok(CohortPlanRequest {
            logical_particles,
            transport_intervals: intervals,
            features: CohortRunFeatures::DETERMINISTIC,
            meteorology,
            device_limits: (&limits).into(),
            per_buffer_margin: SafetyMargin::Bytes(largest.saturating_sub(capped)),
            gpu_budget: MemoryBudget {
                configured_bytes: budget,
                reserve: SafetyMargin::Bytes(0),
            },
            host: HostMemory::default(),
        })
    };
    let particles = arguments.particles as u64;
    let cohort = arguments.cohort.min(particles);
    let resident = arguments.resident.min(particles.div_ceil(cohort));
    // The peak of exactly these cohorts. The sum of the parts in the report would be larger, because
    // some of them never meet, and would admit another cohort.
    let together = CohortPlan::new(&request(cohort * resident, u64::MAX)?)?;
    ensure!(
        together.cohort_capacity == cohort,
        "the device or the weather does not admit cohorts of this size: {:?}",
        together.capacity_limit
    );
    Ok(CohortPlan::new(&request(
        particles,
        together.gpu.batch_peak_bytes,
    )?)?)
}

/// Prepared weather of a run of [`run_batches`], with the lifetimes that this loop guarantees (#663).
///
/// One task alternates between `next_bracket`, which returns after the confirmed preparation, and
/// `run_timestep`, which returns after the ledger readback of all cohorts. So the uploads of a
/// preparation and of a release never coincide. This is a property of the loop and no choice of a
/// workload. A loop that prepares weather on the device during a step must not use this residency.
pub(super) fn batch_loop_residency(
    [nx, ny, heights]: [u32; 3],
    analyses_per_pass: u32,
    cache: WeatherMemory,
) -> Result<MeteorologyResidency> {
    let bracket = MeteorologyResidency::shared_bracket(nx, ny, heights);
    let residency = MeteorologyResidency {
        // Each driver keeps U and V of the first analysis, so a third one can stay resident.
        resident_analyses: analyses_per_pass
            .saturating_sub(1)
            .clamp(bracket.resident_analyses, bracket.resident_analyses + 1),
        ..bracket.with_preparation_between_steps()
    };
    Ok(residency.with_weather_cache(cache, analyses_per_pass)?)
}

pub(super) async fn execute(
    session: &Session<'_>,
    weather: &mut Weather<'_>,
    arguments: &CohortArguments,
    folder: &Path,
) -> Result<Value> {
    let w = session.workload;
    let [start, end] = [&w.start, &w.end].map(|text| ReleaseTime::parse_utc(text));
    let (start, end) = (start?.unix_seconds(), end?.unix_seconds());
    let count = arguments.particles;
    let inputs = if arguments.spread {
        let release = w
            .exits
            .as_ref()
            .context("workload without spread release")?;
        session.inputs(&release.id, &release.geometry(), count, false)?
    } else {
        let release = &w.performance;
        session.inputs(&release.id, &release.geometry(), count, false)?
    };
    let plan = plan(
        session,
        weather,
        arguments,
        u64::try_from((end - start) / w.dt_seconds)?,
    )?;

    let total = Instant::now();
    let setup = CohortRunSetup {
        config: inputs.config,
        releases: inputs.releases,
        species: inputs.species,
        release_grid: inputs.grid,
        mode: ForwardTimeLoopMode::DeterministicAdvectionOnly,
        output: CohortOutput::FinalParticles,
    };
    let mut run = CohortRun::admit(
        Arc::clone(&session.ctx),
        setup,
        ReleaseAllocationInput::Fresh,
        plan.clone(),
    )?;
    let admission_ms = milliseconds(total);
    let mut allocator = AllocatorPeak::default();
    let mut observe = |_: &WeatherBracket| {
        allocator.sample(&session.ctx);
        Ok(())
    };
    let batches = run_batches(&mut run, weather, end, &mut observe, None).await?;
    let timer = Instant::now();
    let result = run.finish()?;
    let audit_ms = milliseconds(timer);
    let confirmed_ms = milliseconds(total);

    let (file, particles_sha256) =
        write_checkpoint(&result.particles, &folder.join("particles.bin"))?;
    // The scheduler returns particles of a confirmed run only.
    std::fs::rename(file.provisional_path(), folder.join("particles.bin"))?;
    let live = result.particles.iter().filter(|p| p.is_active()).count();
    let last = result.balances.last().context("terminal ledger")?;
    Ok(json!({
        "particles": count,
        "source": if arguments.spread { "spread" } else { "point" },
        "plan": plan,
        "admission_ms": admission_ms,
        "batches": batches,
        "completed_batches": result.batches,
        "merged_audit_ms": audit_ms,
        "confirmed_wall_ms": confirmed_ms,
        "simulated_seconds": end - start,
        "weather_preparations": weather.records().len(),
        "weather_cache": weather.cache_statistics(),
        "allocator": allocator,
        "analyses": analysis_records(session.preparation, weather.records())?,
        "last_checkpoint": {"file": "particles.bin", "sha256": particles_sha256, "epoch_s": end},
        "live_particles": live,
        "mass_ledger": {
            "state": "PASS",
            "steps": result.ledger.steps.len(),
            "terminal": last,
            // Hash over all boundaries, for the comparison of two partitions.
            "sha256": sha256_hex(&serde_json::to_vec(&result.ledger)?),
        },
    }))
}

/// Bring all batches to the end of the run and time their parts.
///
/// `observe` sees every bracket after it was prepared and before a cohort adopts it. Its error ends the run.
/// With `phases` each batch also reports the peak of the device allocator in each of its phases.
pub(super) async fn run_batches<S: WeatherSource>(
    run: &mut CohortRun,
    weather: &mut WeatherStream<S>,
    end: i64,
    observe: &mut impl FnMut(&WeatherBracket) -> Result<()>,
    phases: Option<&AllocatorObserver>,
) -> Result<Vec<Value>> {
    let mut batches = Vec::new();
    loop {
        let timer = Instant::now();
        let Some(mut batch) = run.next_batch().await? else {
            return Ok(batches);
        };
        let allocation_ms = milliseconds(timer);
        let mut peaks = PhasePeaks::default();
        close_phase(phases, &mut peaks.cohort_allocation);
        let timer = Instant::now();
        let mut row = integrate(&mut batch, weather, end, observe, phases, &mut peaks).await?;
        weather.require_complete()?;
        row["allocation_ms"] = json!(allocation_ms);
        row["horizon_ms"] = json!(milliseconds(timer));
        row["weather_cache"] = json!(weather.cache_statistics().pass);
        if let Some(statistics) = weather.host_cache_statistics() {
            row["weather_host_cache"] = json!(statistics.pass);
        }
        let timer = Instant::now();
        run.complete(batch).await?;
        row["confirmation_and_particle_readback_ms"] = json!(milliseconds(timer));
        close_phase(phases, &mut peaks.confirmation);
        if phases.is_some() {
            row["device_allocator_by_phase"] = json!(peaks);
        }
        batches.push(row);
        if run.has_remaining_batches() {
            weather.restart()?;
        }
    }
}

/// Largest state of the device allocator over its samples. One sample per bracket misses short peaks;
/// an [`AllocatorObserver`] does not.
#[derive(Clone, Copy, Debug, Default, Serialize)]
pub(super) struct AllocatorPeak {
    /// Zero if the backend reports nothing.
    pub(super) samples: usize,
    pub(super) allocated_bytes: u64,
    pub(super) reserved_bytes: u64,
}

impl AllocatorPeak {
    pub(super) fn sample(&mut self, ctx: &GpuContext) {
        if let Some(report) = ctx.device.generate_allocator_report() {
            self.samples += 1;
            self.allocated_bytes = self.allocated_bytes.max(report.total_allocated_bytes);
            self.reserved_bytes = self.reserved_bytes.max(report.total_reserved_bytes);
        }
    }

    /// Not less than the bytes that `other` saw. The samples stay those of this peak.
    pub(super) fn raise_to(&mut self, other: Self) {
        self.allocated_bytes = self.allocated_bytes.max(other.allocated_bytes);
        self.reserved_bytes = self.reserved_bytes.max(other.reserved_bytes);
    }
}

/// Peaks of the device allocator in one batch, by phase (#663).
#[derive(Default, Serialize)]
struct PhasePeaks {
    cohort_allocation: AllocatorPeak,
    /// Preparation of the first bracket, together with the uploads of the new drivers.
    first_preparation: AllocatorPeak,
    /// Steps that released particles.
    release: AllocatorPeak,
    /// All other steps.
    transport: AllocatorPeak,
    later_preparations: AllocatorPeak,
    confirmation: AllocatorPeak,
}

/// Diagnostic observation of the device allocator before every submission of this thread.
///
/// It adds no submission and no wait, and it keeps no buffer alive. Its reports cost host time, so a run
/// with it is no timing run.
pub(super) struct AllocatorObserver {
    ctx: Arc<GpuContext>,
    /// Peak since the last phase ended.
    open: Rc<RefCell<AllocatorPeak>>,
    /// Peak of all ended phases.
    ended: RefCell<AllocatorPeak>,
    _observation: SubmissionObservation,
}

impl AllocatorObserver {
    pub(super) fn new(ctx: &Arc<GpuContext>) -> Self {
        let open = Rc::new(RefCell::new(AllocatorPeak::default()));
        let peak = Rc::clone(&open);
        Self {
            ctx: Arc::clone(ctx),
            open,
            ended: RefCell::default(),
            _observation: observe_submissions(move |ctx| peak.borrow_mut().sample(ctx)),
        }
    }

    /// End the current phase and return its peak.
    fn close(&self) -> AllocatorPeak {
        let mut peak = self.open.take();
        peak.sample(&self.ctx);
        self.ended.borrow_mut().raise_to(peak);
        peak
    }

    /// Peak of all phases that have ended.
    pub(super) fn peak(&self) -> AllocatorPeak {
        *self.ended.borrow()
    }
}

/// Add the peak since the last call to this phase.
fn close_phase(observer: Option<&AllocatorObserver>, phase: &mut AllocatorPeak) {
    if let Some(peak) = observer.map(AllocatorObserver::close) {
        phase.raise_to(peak);
        phase.samples += peak.samples;
    }
}

/// Bring one batch to the end of the run and time its parts.
async fn integrate<S: WeatherSource>(
    batch: &mut CohortBatch,
    weather: &mut WeatherStream<S>,
    end: i64,
    observe: &mut impl FnMut(&WeatherBracket) -> Result<()>,
    phases: Option<&AllocatorObserver>,
    peaks: &mut PhasePeaks,
) -> Result<Value> {
    let forcing = ForwardStepForcing::default();
    let (mut weather_ms, mut adoption_ms, mut transport_ms) = (0.0, 0.0, 0.0);
    let mut step_ms = Vec::new();
    let mut prepared = false;
    loop {
        let timer = Instant::now();
        let bracket = weather.next_bracket().await?;
        weather_ms += milliseconds(timer);
        let Some(bracket) = bracket else { break };
        let first = !std::mem::replace(&mut prepared, true);
        close_phase(
            phases,
            if first {
                &mut peaks.first_preparation
            } else {
                &mut peaks.later_preparations
            },
        );
        observe(&bracket)?;
        let second = bracket.analyses().map(PreparedWeather::epoch)[1];
        let timer = Instant::now();
        let canonical = bracket.canonical()?;
        let mut slot = CanonicalMeteorologySlot::default();
        let resources = batch.prepare_canonical_meteorology(&canonical, &mut slot)?;
        adoption_ms += milliseconds(timer);
        // The last bracket also has the closing boundary, which moves nothing.
        while batch.has_remaining_steps()
            && (second >= end || batch.current_time_seconds() < second)
        {
            let timer = Instant::now();
            let released = batch.run_timestep(&resources, &forcing).await?;
            step_ms.push(milliseconds(timer));
            transport_ms += milliseconds(timer);
            close_phase(
                phases,
                if released > 0 {
                    &mut peaks.release
                } else {
                    &mut peaks.transport
                },
            );
        }
    }
    Ok(
        json!({"cohorts": batch.cohorts().collect::<Vec<_>>(), "weather_ms": weather_ms,
        "adoption_ms": adoption_ms, "transport_with_ledger_readback_ms": transport_ms,
        "step_ms": step_ms}),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_m1_scale_cohort_arguments_are_complete_and_positive() {
        let parse = |line: &str| {
            let words: Vec<_> = line.split(' ').map(String::from).collect();
            CohortArguments::parse(&words)
        };
        let parsed = parse("spread 1000 400 2").expect("valid arguments");
        assert!(parsed.spread);
        assert_eq!(
            (parsed.particles, parsed.cohort, parsed.resident),
            (1000, 400, 2)
        );
        for refused in [
            "box 1000 400 2",
            "point 0 400 2",
            "point 1000 0 2",
            "point 1000 400 0",
            "point 1000 400",
        ] {
            assert!(parse(refused).is_err(), "{refused}");
        }
    }
}
