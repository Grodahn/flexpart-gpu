//! DIAGNOSTIC (#630): one registered fixed arm of the timestep comparison on a revised PBL case.
//!
//! Admission, settings, memory plan and weather are those of the canonical route. Only the time loop
//! follows an arm (`src/gpu/timestep_local_steps.rs`). The module exists with the Cargo feature
//! `timestep-diagnostic-630` only, and the option of the same name has to select it. The result has its
//! own schema and route name, so no consumer of a canonical run accepts it. It compares nothing. Removal: #685.

use super::{
    is_grid_of_case, plan, weather_of_case, Admission, Arc, CanonicalMeteorologySlot, Context,
    ForwardStepForcing, ForwardTimeLoopDriver, ForwardTimeLoopMode, GpuAdapterEvidence, GpuContext,
    GridDomain, HorizontalGrid, MassLedger, MassLedgerSchema, PathBuf, ProcessContext, Request,
    Result, Settings, SpeciesRequest, Value, WeatherBracket,
};
use anyhow::{anyhow, ensure};
use flexpart_gpu::{
    content_digest::sha256_hex,
    gpu::timestep_local_steps::{LocalStepArm, LOCAL_STEP_INTERVAL_S, LOCAL_STEP_ROUTE},
    simulation::timeloop::{LocalStepInterval, LocalStepLane},
};
use serde_json::json;
use std::{fs, time::Instant};

const SCHEMA: &str = "flexpart-gpu.timestep-local-run.v1";

struct ArmOutcome {
    intervals: Vec<LocalStepInterval>,
    ledger: MassLedger,
    particle_words_sha256: String,
}

/// Run one realization of the case with `arm` and write `out_dir/<case>/<arm>/seed_NNN.json` for each of
/// the selected ones. The times of the runs go to the terminal, because the files have to repeat.
pub(in super::super) fn run(
    context: &ProcessContext,
    request: &Request<'_>,
    arm: LocalStepArm,
) -> Result<PathBuf> {
    ensure!(
        !request.is_observed
            && request.height_request.is_none()
            && request.release_ensembles.is_none(),
        "a diagnostic arm has no observed inputs"
    );
    super::validate_candidate_runner_support(request.case_id, request.manifest)
        .map_err(|e| anyhow!(e))?;
    let folder = request.out_dir.join(request.case_id).join(arm.id);
    ensure!(!folder.exists(), "{} exists", folder.display());
    let first = *request.seed_indices.first().context("a realization")?;
    let admission = Admission::of(request)?;
    let grid = admission.source.grid().clone();
    ensure!(
        is_grid_of_case(&grid, &request.manifest.domain),
        "another grid"
    );
    let settings = Settings::of(request, &grid, first)?;
    ensure!(
        settings.config.timestep_seconds == i64::from(LOCAL_STEP_INTERVAL_S),
        "the arms need the synchronization interval of 300 s"
    );
    let ctx = context.get().map_err(|error| anyhow!(error))?;
    let particles = request.manifest.release.particle_count;
    let plan = plan(&ctx, &admission.source, &settings, particles, 0)?;
    let program = &admission.program;
    let shared = json!({"schema": SCHEMA, "route": LOCAL_STEP_ROUTE, "issue": 630,
        "case_id": request.case_id,
        "case_sha256": super::text_sha256(request.case_text),
        "arm": {"id": arm.id, "local_step_s": arm.local_step_s, "substeps": arm.substeps},
        "interval_s": LOCAL_STEP_INTERVAL_S,
        "execution": {"revision": program.revision, "executable_sha256": program.executable_sha256},
        "build": program.build, "adapter": GpuAdapterEvidence::from_context(&ctx),
        "dataset": admission.dataset,
        "route_registration_sha256": admission.route_registration_sha256, "plan": plan});
    let started = Instant::now();
    let bracket = pollster::block_on(weather_of_case(&ctx, admission.source, &settings))?;
    eprintln!("weather: {} ms", started.elapsed().as_millis());
    let mut slot = CanonicalMeteorologySlot::default();
    fs::create_dir_all(&folder)?;
    for &seed_index in request.seed_indices {
        let settings = Settings::of(request, &grid, seed_index)?;
        let started = Instant::now();
        let simulation = simulate(&ctx, (&bracket, &mut slot), &grid, &settings, request, arm);
        let outcome = pollster::block_on(simulation)?;
        eprintln!(
            "{} {} seed {seed_index}: {} ms",
            request.case_id,
            arm.id,
            started.elapsed().as_millis()
        );
        let mut document = shared.clone();
        document["seed_index"] = json!(seed_index);
        document["philox_key"] = json!(settings.config.philox_key);
        document["philox_counter"] = json!(settings.config.initial_philox_counter);
        document["particle_words_sha256"] = json!(outcome.particle_words_sha256);
        document["ledger_sha256"] = json!(sha256_hex(&serde_json::to_vec(&outcome.ledger)?));
        document["logical_ids"] = column(&outcome.intervals[0], |lane| json!(lane.logical_id));
        let times = outcome.intervals.iter().map(interval_document);
        document["intervals"] = times.collect::<Vec<_>>().into();
        let path = folder.join(format!("seed_{seed_index:03}.json"));
        fs::write(path, serde_json::to_vec(&document)?)?;
    }
    Ok(folder)
}

/// One value of each slot, in the order of the slots.
fn column(interval: &LocalStepInterval, value: impl Fn(&LocalStepLane) -> Value) -> Value {
    interval.lanes.iter().map(value).collect::<Vec<_>>().into()
}

/// State at the end of an interval and its work. Binary32 numbers stand as exact binary64 ones.
fn interval_document(interval: &LocalStepInterval) -> Value {
    json!({"time_s": (interval.interval + 1) * LOCAL_STEP_INTERVAL_S,
        "heights_m": column(interval, |lane| json!(f64::from(lane.height_m))),
        "masses_kg": column(interval, |lane| json!(f64::from(lane.mass_kg))),
        "mixing_heights_m": column(interval, |lane| json!(f64::from(lane.mixing_height_m))),
        "elapsed_s": column(interval, |lane| json!(lane.elapsed_s)),
        "above_layer_s": column(interval, |lane| json!(lane.above_layer_s)),
        "local_steps": column(interval, |lane| json!(lane.local_steps)),
        "substeps": column(interval, |lane| json!(lane.substeps)),
        "corrected": column(interval, |lane| json!(u32::from(lane.is_corrected)))})
}

async fn simulate<'weather>(
    ctx: &Arc<GpuContext>,
    (bracket, slot): (
        &'weather WeatherBracket,
        &mut CanonicalMeteorologySlot<'weather>,
    ),
    grid: &HorizontalGrid,
    settings: &Settings,
    request: &Request<'_>,
    arm: LocalStepArm,
) -> Result<ArmOutcome> {
    let manifest = request.manifest;
    let transport = settings.config.transport_settling.as_ref();
    let species = transport.context("species")?.species.clone();
    let release = manifest
        .normalize_release(&species)
        .map_err(|e| anyhow!("{e}"))?;
    let slots = usize::try_from(release.particle_count)?;
    let domain = GridDomain {
        xlon0: grid.xlon0_deg,
        ylat0: grid.ylat0_deg,
        dx: grid.dx_deg,
        dy: grid.dy_deg,
        nx: grid.nx,
        ny: grid.ny,
    };
    let mut driver = ForwardTimeLoopDriver::new_on_context(
        Arc::clone(ctx),
        settings.config.clone(),
        &[release],
        &species,
        domain,
        slots,
        ForwardTimeLoopMode::Standard,
    )
    .await?;
    driver.use_local_steps(arm)?;
    let forcing = ForwardStepForcing::default();
    let met = {
        let prepared = driver.prepare_canonical_meteorology(bracket.canonical()?, slot)?;
        Arc::clone(prepared.resources())
    };
    let (mut ledger, mut intervals) = (Vec::new(), Vec::<LocalStepInterval>::new());
    while driver.has_remaining_steps() {
        driver.run_timestep(met.as_ref(), &forcing).await?;
        // The last step of the loop only closes the mass ledger.
        if intervals.len() < settings.steps as usize {
            intervals.push(driver.take_local_step_interval(&met).await?);
        }
        ledger.push(driver.download_mass_ledger_step().await?);
    }
    driver.finalize().await?;
    let ledger = MassLedger {
        schema: MassLedgerSchema::ForwardStableV1,
        species: vec![SpeciesRequest {
            id: species[0].name.clone(),
            requested_kg: f64::from(manifest.release.inventory.quantity_kg),
        }],
        sync_interval_seconds: settings.config.timestep_seconds.unsigned_abs(),
        end_seconds: (settings.end - settings.start).unsigned_abs(),
        steps: ledger,
    };
    ledger.audit()?;
    require_complete(&intervals, settings.steps, slots, arm)?;
    driver.sync_particle_store().await?;
    let words = bytemuck::cast_slice(driver.particle_store().as_slice());
    Ok(ArmOutcome {
        intervals,
        ledger,
        particle_words_sha256: sha256_hex(words),
    })
}

/// Every released particle has every time of the run, in the order of its logical identity.
fn require_complete(
    intervals: &[LocalStepInterval],
    steps: u32,
    particles: usize,
    arm: LocalStepArm,
) -> Result<()> {
    ensure!(intervals.len() == steps as usize, "missing intervals");
    for (number, interval) in (0_u32..).zip(intervals) {
        let is_complete = |(id, lane): (u32, &LocalStepLane)| {
            lane.is_active
                && lane.logical_id == id
                && lane.elapsed_s == LOCAL_STEP_INTERVAL_S
                && lane.local_steps * arm.local_step_s + lane.above_layer_s == LOCAL_STEP_INTERVAL_S
                && lane.substeps == lane.local_steps * arm.substeps
        };
        ensure!(
            interval.interval == number
                && interval.lanes.len() == particles
                && (1..).zip(&interval.lanes).all(is_complete),
            "interval {number} is not complete"
        );
    }
    Ok(())
}

/// Arm of the option, or an error that names the admitted ones.
pub(in super::super) fn arm_of_option(name: &str) -> Result<LocalStepArm, String> {
    LocalStepArm::named(name)
        .ok_or_else(|| format!("--timestep-diagnostic-630 needs a registered arm, not {name}"))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_only_registered_arms_are_selected() {
        assert_eq!(arm_of_option("H60").map(|arm| arm.local_step_s), Ok(30));
        assert!(arm_of_option("adaptive").is_err());
    }

    #[test]
    fn test_incomplete_intervals_are_refused() {
        let arm = arm_of_option("C").expect("arm");
        let lane = |logical_id| LocalStepLane {
            logical_id,
            is_active: true,
            height_m: 50.0,
            mass_kg: 1.0,
            mixing_height_m: 400.0,
            elapsed_s: 300,
            above_layer_s: 60,
            local_steps: 4,
            substeps: 16,
            is_corrected: false,
        };
        let of = |lanes| [LocalStepInterval { interval: 0, lanes }];
        assert!(require_complete(&of(vec![lane(1), lane(2)]), 1, 2, arm).is_ok());
        assert!(require_complete(&of(vec![lane(2), lane(1)]), 1, 2, arm).is_err());
        assert!(require_complete(&of(vec![lane(1)]), 1, 2, arm).is_err());
        assert!(require_complete(&of(vec![lane(1), lane(2)]), 2, 2, arm).is_err());
        let mut short = lane(2);
        short.local_steps = 3;
        assert!(require_complete(&of(vec![lane(1), short]), 1, 2, arm).is_err());
    }
}
