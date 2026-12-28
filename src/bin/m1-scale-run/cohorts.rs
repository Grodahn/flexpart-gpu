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

use super::{analysis_records, milliseconds, sha256_hex, write_checkpoint, Session, Weather};
use anyhow::{bail, ensure, Context, Result};
use flexpart_gpu::{
    gpu::GpuContext,
    release::ReleaseTime,
    release_injection::ReleaseAllocationInput,
    simulation::{
        cohort_plan::{
            CohortPlan, CohortPlanRequest, CohortRunFeatures, HostMemory, MemoryBudget,
            MeteorologyResidency, SafetyMargin,
        },
        cohorts::{CohortBatch, CohortOutput, CohortRun, CohortRunSetup},
        weather::{PreparedWeather, WeatherBracket, WeatherSource, WeatherStream},
        CanonicalMeteorologySlot, ForwardStepForcing, ForwardTimeLoopMode,
    },
};
use serde::Serialize;
use serde_json::{json, Value};
use std::{path::Path, sync::Arc, time::Instant};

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
    let meteorology = MeteorologyResidency::shared_bracket(
        u32::try_from(grid.nx)?,
        u32::try_from(grid.ny)?,
        // The ground is a common height of its own.
        u32::try_from(session.preparation.model_levels + 1)?,
    )
    .with_weather_cache(
        weather.cache_statistics().budget,
        u32::try_from(weather.analyses_per_pass())?,
    )?;
    let request = |budget| -> Result<CohortPlanRequest> {
        Ok(CohortPlanRequest {
            logical_particles: arguments.particles as u64,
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
    let one_batch = CohortPlan::new(&request(u64::MAX)?)?;
    ensure!(
        one_batch.cohort_capacity == arguments.cohort.min(arguments.particles as u64),
        "the device or the weather does not admit cohorts of this size: {:?}",
        one_batch.capacity_limit
    );
    // Exact only because this residency adds all transients. With `with_preparation_between_steps`
    // the sum would exceed the peak and could admit another cohort (#663).
    let budget = arguments
        .resident
        .checked_mul(one_batch.gpu.cohort_peak_bytes)
        .and_then(|cohorts| cohorts.checked_add(one_batch.gpu.shared_bytes))
        .context("resident cohorts")?;
    Ok(CohortPlan::new(&request(budget)?)?)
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
    let batches = run_batches(&mut run, weather, end, &mut observe).await?;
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
pub(super) async fn run_batches<S: WeatherSource>(
    run: &mut CohortRun,
    weather: &mut WeatherStream<S>,
    end: i64,
    observe: &mut impl FnMut(&WeatherBracket) -> Result<()>,
) -> Result<Vec<Value>> {
    let mut batches = Vec::new();
    loop {
        let timer = Instant::now();
        let Some(mut batch) = run.next_batch().await? else {
            return Ok(batches);
        };
        let allocation_ms = milliseconds(timer);
        let timer = Instant::now();
        let mut row = integrate(&mut batch, weather, end, observe).await?;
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
        batches.push(row);
        if run.has_remaining_batches() {
            weather.restart()?;
        }
    }
}

/// Largest state of the device allocator, seen once per bracket. Short peaks are missed.
#[derive(Default, Serialize)]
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
}

/// Bring one batch to the end of the run and time its parts.
async fn integrate<S: WeatherSource>(
    batch: &mut CohortBatch,
    weather: &mut WeatherStream<S>,
    end: i64,
    observe: &mut impl FnMut(&WeatherBracket) -> Result<()>,
) -> Result<Value> {
    let forcing = ForwardStepForcing::default();
    let (mut weather_ms, mut adoption_ms, mut transport_ms) = (0.0, 0.0, 0.0);
    let mut step_ms = Vec::new();
    loop {
        let timer = Instant::now();
        let bracket = weather.next_bracket().await?;
        weather_ms += milliseconds(timer);
        let Some(bracket) = bracket else { break };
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
            batch.run_timestep(&resources, &forcing).await?;
            step_ms.push(milliseconds(timer));
            transport_ms += milliseconds(timer);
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
