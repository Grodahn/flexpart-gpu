//! Observe uninterrupted M1 runs through the production forward driver.
//!
//! `test_m1_paired_production_trajectory` runs `M1-ERA5-DET-320` with its #320 FLEXPART
//! 11.2 receipts. The registered cases of #292 use the same loop and the same observer
//! (`m1_registered_cases.rs`, #446).

use super::*;
use crate::{
    config::SpeciesConfig,
    gpu::GpuBufferError,
    meteorology::vertical::VerticalRuntimeView,
    simulation::{ForwardXDisplacementScaling, TimeLoopError},
    validation::{
        case::ValidationCaseManifest,
        mass_ledger::{MassLedger, MassLedgerSchema, SpeciesRequest},
    },
};
use std::io::Write;
use std::time::Instant;

const PARTICLES: usize = 16;
const STEP_SECONDS: i64 = 900;
const START_TIME: &str = "19941023233000";
const SPECIES: &str = "SPECIES_024";
/// Stop word of a lane that left the horizontal domain (`advection_predictor_query.wgsl`).
const HORIZONTAL_EXIT: u32 = 4;

#[path = "m1_registered_cases.rs"]
mod m1_registered_cases;

/// Why an observation ended before its last step. It never holds a scientific result.
#[derive(Debug)]
struct Blocked {
    reason: &'static str,
    detail: String,
}

impl Blocked {
    const TIMEOUT: &'static str = "GPU_TIMEOUT";
    const FAILURE: &'static str = "EXECUTION_FAILURE";

    /// Classify a panic of a test accessor, which only leaves the text of its error.
    fn from_panic(failure: &(dyn std::any::Any + Send)) -> Self {
        let detail = failure
            .downcast_ref::<String>()
            .map(String::as_str)
            .or_else(|| failure.downcast_ref::<&str>().copied())
            .unwrap_or("test panic")
            .to_string();
        let timeout = ["DeviceWaitTimedOut", "ReadbackTimedOut"]
            .iter()
            .any(|name| detail.contains(name));
        Self {
            reason: if timeout {
                Self::TIMEOUT
            } else {
                Self::FAILURE
            },
            detail,
        }
    }
}

impl From<TimeLoopError> for Blocked {
    /// Keep the typed device timeouts of #456 and #459 apart from every other failure.
    fn from(error: TimeLoopError) -> Self {
        let timeout = matches!(
            &error,
            TimeLoopError::GpuBuffer(inner)
                | TimeLoopError::CanonicalMeteorology(MeteorologyCompositionError::Buffer(inner))
            if matches!(
                inner,
                GpuBufferError::DeviceWaitTimedOut { .. } | GpuBufferError::ReadbackTimedOut { .. }
            )
        );
        Self {
            reason: if timeout {
                Self::TIMEOUT
            } else {
                Self::FAILURE
            },
            detail: error.to_string(),
        }
    }
}

/// The three admitted analyses with their resident winds, shared by all cases of a process.
struct PreparedAnalyses<'a> {
    snapshots: [&'a Snapshot; 3],
    views: [VerticalRuntimeView<'a>; 3],
    uv: [Arc<PreparedSharedHeightUv>; 3],
    w: [Arc<PreparedSharedHeightW>; 3],
}

/// One deterministic point release, fully described by its #51 manifest.
struct ProductionCase {
    manifest: ValidationCaseManifest,
    species: Vec<SpeciesConfig>,
    release: crate::release::ReleaseSpec,
    config: ForwardTimeLoopConfig,
    start_epoch: i64,
    steps: usize,
}

const MODE: ForwardTimeLoopMode = ForwardTimeLoopMode::DeterministicAdvectionOnly;

fn m1_grid() -> GridDomain {
    GridDomain {
        xlon0: -8.,
        ylat0: 43.,
        dx: 0.25,
        dy: 0.25,
        nx: 65,
        ny: 41,
    }
}

/// UTC timestamp of an epoch inside the frozen analyses of 23 and 24 October 1994.
fn october_timestamp(epoch: i64) -> String {
    let seconds = epoch - MIDNIGHT;
    let (day, second) = (24 + seconds.div_euclid(86_400), seconds.rem_euclid(86_400));
    assert!((23..=24).contains(&day));
    format!(
        "199410{day}{:02}{:02}{:02}",
        second / 3600,
        second / 60 % 60,
        second % 60
    )
}

impl ProductionCase {
    fn new(manifest: ValidationCaseManifest, start_epoch: i64, species_path: &Path) -> Self {
        let integration = &manifest.integration;
        let steps = usize::try_from(integration.steps).unwrap();
        assert_eq!(integration.start, october_timestamp(start_epoch));
        assert_eq!(integration.dt_s, STEP_SECONDS as f32);
        assert_eq!(integration.total_s, (steps as i64 * STEP_SECONDS) as f32);
        assert_eq!(manifest.release.particle_count, PARTICLES as u32);
        assert_eq!(manifest.release.mass_kg_per_particle, Some(1.0));
        assert_eq!(manifest.release.inventory.quantity_kg, 16.0);
        let switches = &manifest.physics_switches;
        assert!(
            !(switches.turbulence
                || switches.convection
                || switches.wet_deposition
                || switches.dry_deposition
                || switches.decay)
        );
        let species = vec![SpeciesConfig::from_file(species_path).unwrap()];
        assert!(species[0].is_passive_tracer());
        let release = manifest.normalize_release(&species).unwrap();
        let config = ForwardTimeLoopConfig {
            transport_settling: Some(crate::simulation::TransportSettlingConfig {
                species: species.clone(),
                ..Default::default()
            }),
            start_timestamp: october_timestamp(start_epoch),
            end_timestamp: october_timestamp(start_epoch + steps as i64 * STEP_SECONDS),
            timestep_seconds: STEP_SECONDS,
            x_displacement_scaling: ForwardXDisplacementScaling::StageLocalLatitude,
            time_bounds_behavior: TimeBoundsBehavior::Strict,
            velocity_to_grid_scale: VelocityToGridScale {
                // windfields_mod.f90:631 uses binary32 for the regional Y conversion.
                y_grid_per_meter: 180.0 / (0.25 * 6_371_000.0 * std::f32::consts::PI),
                ..VelocityToGridScale::IDENTITY
            },
            sync_particle_store_each_step: false,
            collect_deposition_probabilities_each_step: false,
            ..Default::default()
        };
        Self {
            manifest,
            species,
            release,
            config,
            start_epoch,
            steps,
        }
    }

    fn configuration(&self) -> Value {
        json!({"release":self.release,"species":self.species,"start":self.config.start_timestamp,
            "end":self.config.end_timestamp,"duration_seconds":self.steps as i64*STEP_SECONDS,
            "dt_seconds":STEP_SECONDS,"particle_capacity":PARTICLES,
            "particle_checkpoint_interval_seconds":self.manifest.output.interval_s,"release_datum":"agl",
            "physics_switches":self.manifest.physics_switches,"mode":format!("{MODE:?}"),
            "x_scaling":format!("{:?}",self.config.x_displacement_scaling),
            "y_grid_per_meter":self.config.velocity_to_grid_scale.y_grid_per_meter})
    }

    async fn driver(&self, ctx: &Arc<GpuContext>) -> Result<ForwardTimeLoopDriver, Blocked> {
        Ok(ForwardTimeLoopDriver::new_on_context(
            Arc::clone(ctx),
            self.config.clone(),
            std::slice::from_ref(&self.release),
            &self.species,
            m1_grid(),
            PARTICLES,
            MODE,
        )
        .await?)
    }
}

fn particle_position(p: &Particle) -> [f64; 3] {
    [
        f64::from(p.cell_x) + f64::from(p.pos_x),
        f64::from(p.cell_y) + f64::from(p.pos_y),
        f64::from(p.pos_z),
    ]
}

fn query_position(q: &ResidentQueryLane) -> [f64; 3] {
    [
        f64::from(q.cell_x) + f64::from(q.fraction_x),
        f64::from(q.cell_y) + f64::from(q.fraction_y),
        f64::from(q.height_agl_m),
    ]
}

async fn observe_step(
    driver: &ForwardTimeLoopDriver,
    source: &crate::simulation::CanonicalMeteorologyIdentity,
    step: usize,
    start: i64,
    previous: Option<&Value>,
) -> Value {
    let (particles, status, metadata, winds, queries) = driver.test_advection_state().await;
    let predictor_words = driver.test_predictor_state().await;
    let step_tag = crate::gpu::retirement_records::RetirementRecords::tag(step).unwrap();
    let stops = driver.test_stop_words().await;
    let corrected = driver.test_corrected_advection().await;
    let pair = source.source_times.map(|time| time.epoch_seconds);
    assert_eq!(particles.len(), PARTICLES);
    assert_eq!(status.len(), 6 * (PARTICLES + 1) + 1);
    assert_eq!(
        (metadata.len(), winds.len(), queries.len()),
        (6, 6 * PARTICLES, 2 * PARTICLES)
    );
    assert_eq!(status.last(), Some(&0));
    let samples: Vec<_> = metadata
        .iter()
        .enumerate()
        .map(|(index, sample)| {
            let query_time = start + i64::try_from(index / 3).unwrap() * STEP_SECONDS;
            let bracket = sample.temporal_bracket.as_ref().unwrap();
            let application = if query_time == pair[0] {
                TemporalApplication::FirstEndpoint
            } else if query_time == pair[1] {
                TemporalApplication::LastEndpoint
            } else {
                assert!(query_time > pair[0] && query_time < pair[1]);
                TemporalApplication::LinearInterior
            };
            assert_eq!(sample.field_id, FIELDS[index % 3]);
            assert_eq!(sample.sign, SIGNS[index % 3]);
            assert_eq!(
                sample.time,
                MeteorologyTimeSelection::Instantaneous(RequestedSampleTime::new(
                    source.source_times[0].calendar,
                    query_time
                ))
            );
            assert_eq!(bracket.application, application);
            assert_eq!(
                [
                    bracket.source_timestamps.lower_epoch_seconds,
                    bracket.source_timestamps.upper_epoch_seconds
                ],
                pair
            );
            assert_eq!(bracket.weights.dt1_seconds, (query_time - pair[0]) as f64);
            assert_eq!(bracket.weights.dt2_seconds, (pair[1] - query_time) as f64);
            assert_eq!(sample.source_snapshot_sha256, source.source_snapshot_sha256);
            assert_eq!(sample.geometry_identity, source.geometry_identity);
            assert_eq!(sample.active_count, PARTICLES as u32);
            assert!(sample.shared_height.is_some());
            // Each component stores an aggregate status followed by one status per lane.
            let words = &status[index * (PARTICLES + 1)..(index + 1) * (PARTICLES + 1)];
            assert_eq!(words[0], 0);
            json!({"field":sample.field_id,"time":sample.time,"bracket":bracket,
            "sources":sample.source_snapshot_sha256,"geometry":sample.geometry_identity,
            "shared_height":sample.shared_height,"status":words})
        })
        .collect();
    let mut lanes = Vec::new();
    for (lane, particle) in particles.iter().enumerate() {
        // A lane that stopped in an earlier step has no query, position or wind any more.
        let live = previous.is_none_or(|row| row["lanes"][lane]["active"] == json!(true));
        let exited = stops[lane] & HORIZONTAL_EXIT != 0;
        let current = &queries[lane];
        let endpoint = &queries[PARTICLES + lane];
        let predictor: Vec<_> = predictor_words
            .chunks_exact(PARTICLES)
            .map(|row| row[lane])
            .collect();
        let components = |pass: usize| {
            std::array::from_fn::<_, 3, _>(|axis| winds[(pass * 3 + axis) * PARTICLES + lane])
        };
        let current_status = |pass: usize| {
            std::array::from_fn::<_, 3, _>(|axis| {
                status[(pass * 3 + axis) * (PARTICLES + 1) + 1 + lane]
            })
        };
        let begin = query_position(current);
        let predicted = query_position(endpoint);
        let finish = particle_position(particle);
        assert!(begin
            .into_iter()
            .chain(predicted)
            .chain(finish)
            .all(f64::is_finite));
        assert_eq!(current.active, u32::from(live));
        assert_eq!(current_status(0), [if live { 2 } else { 0 }; 3]);
        assert_eq!(particle.is_active(), live && !exited);
        if endpoint.active == 1 {
            assert_eq!(current_status(1), [2; 3]);
            // The owner word names the lane and the step, because the buffer is reused (#548).
            assert_eq!((predictor[5] ^ step_tag) as usize, lane);
            assert_eq!(
                [predictor[1] as i32, predictor[3] as i32],
                [endpoint.cell_x, endpoint.cell_y]
            );
            assert_eq!(
                [predictor[2], predictor[4]],
                [endpoint.fraction_x.to_bits(), endpoint.fraction_y.to_bits()]
            );
            assert!(components(1).into_iter().all(f32::is_finite));
        } else {
            // Only an exit in the predictor or an earlier one leaves out the second query.
            assert!(exited || !live);
            assert_eq!(current_status(1), [0; 3]);
        }
        if live {
            assert!(components(0).into_iter().all(f32::is_finite));
        }
        if live && !exited {
            assert_eq!(
                bytemuck::bytes_of(particle),
                bytemuck::bytes_of(&corrected[lane])
            );
        }
        assert_eq!(
            [particle.turb_u, particle.turb_v, particle.turb_w],
            [0.0; 3]
        );
        if let Some(previous) = previous.filter(|_| live) {
            assert_eq!(previous["lanes"][lane]["final_grid_xyz"], json!(begin));
        }
        // The slot of a stopped lane keeps its last bytes. They are no position of the step.
        let begin = live.then_some(begin);
        let predicted = (endpoint.active == 1).then_some(predicted);
        let ended = live && !exited;
        lanes.push(json!({"lane":lane,"original_particle":lane+1,"release_point":particle.release_point,
            "current_grid_xyz":begin,"predictor_grid_xyz":predicted,
            "corrector_grid_xyz":ended.then(||particle_position(&corrected[lane])),
            "final_grid_xyz":ended.then_some(finish),"current_query":current,"endpoint_query":endpoint,
            "current_wind_m_s":live.then(||components(0)),
            "endpoint_wind_m_s":(endpoint.active==1).then(||components(1)),
            "predictor_state_words":predictor,"raw_predictor_z_m":f32::from_bits(predictor[0]),
            "stop_word":stops[lane],"final_flags":particle.flags,"active":particle.is_active(),
            "mass_kg":particle.mass,"velocity_memory_m_s":[particle.vel_u,particle.vel_v,particle.vel_w]}));
    }
    json!({"epoch_seconds":start,"sources":source,"sampling":samples,"device_status":status,"lanes":lanes})
}

/// Run one case from its release to its terminal ledger and observe every step.
///
/// The observation grows in `out`, so a stopped run keeps its completed steps. Only a
/// complete run has a `mass_ledger`.
async fn run_case(
    driver: &mut ForwardTimeLoopDriver,
    case: &ProductionCase,
    analyses: &PreparedAnalyses<'_>,
    out: &mut Value,
) -> Result<(), Blocked> {
    let philox = case.config.initial_philox_counter;
    let forcing = ForwardStepForcing::default();
    let mut slot = CanonicalMeteorologySlot::default();
    let mut resident = None;
    let mut records = Vec::new();
    out["steps"] = json!([]);
    for step in 0..case.steps {
        let start = case.start_epoch + i64::try_from(step).unwrap() * STEP_SECONDS;
        // At an analysis the next step uses the new pair; its endpoint still used the old one.
        let lower = (0..2)
            .find(|&i| (EPOCHS[i]..EPOCHS[i + 1]).contains(&start))
            .expect("step inside the admitted analyses");
        if resident.as_ref().is_none_or(|(pair, _, _)| *pair != lower) {
            let indices = [lower, lower + 1];
            let bracket = CanonicalMeteorologyBracket::from_shared_height_vector(
                indices.map(|i| analyses.snapshots[i]),
                indices.map(|i| analyses.views[i]),
                indices.map(|i| Arc::clone(&analyses.uv[i])),
                indices.map(|i| Arc::clone(&analyses.w[i])),
            )
            .unwrap();
            let source = bracket.identity().clone();
            assert_eq!(
                source.source_times.map(|time| time.epoch_seconds),
                indices.map(|i| EPOCHS[i])
            );
            let owners = Arc::clone(
                driver
                    .prepare_canonical_meteorology(bracket, &mut slot)
                    .map_err(Blocked::from)?
                    .resources(),
            );
            resident = Some((lower, source, owners));
        }
        let (_, source, owners) = resident.as_ref().expect("prepared analysis pair");
        assert_eq!(driver.current_time_seconds(), start);
        let timer = Instant::now();
        let execution = driver.run_timestep(owners.as_ref(), &forcing).await?;
        let submit_wall_ms = timer.elapsed().as_secs_f64() * 1000.0;
        assert_eq!(execution.step_index, step);
        assert_eq!(execution.next_philox_counter, philox);
        assert_eq!(
            execution.released_count,
            if step == 0 { PARTICLES } else { 0 }
        );
        assert_eq!(
            execution.released_slots,
            if step == 0 {
                (0..PARTICLES).collect()
            } else {
                Vec::new()
            }
        );
        assert!(
            execution.wet_deposition_probability.is_empty()
                && execution.dry_deposition_probability.is_empty()
        );
        let mut observed = observe_step(
            driver,
            source,
            step,
            start,
            out["steps"].as_array().unwrap().last(),
        )
        .await;
        observed["submit_wall_ms"] = json!(submit_wall_ms);
        observed["observed_wall_ms"] = json!(timer.elapsed().as_secs_f64() * 1000.0);
        let operators = driver.test_operator_trace();
        let expected = ["resident-petterssen", "ledger-audit"];
        assert_eq!(
            operators,
            if step == 0 {
                [&["release"][..], &expected].concat()
            } else {
                expected.to_vec()
            }
        );
        observed["operators"] = json!(operators);
        observed["released_slots"] = json!(execution.released_slots);
        records.push(driver.download_mass_ledger_step().await?);
        observed["device_ledger"] = json!(driver.download_mass_ledger_balance().await?);
        out["steps"].as_array_mut().unwrap().push(observed);
    }
    let (_, _, owners) = resident.as_ref().expect("at least one step");
    let duration = i64::try_from(case.steps).unwrap() * STEP_SECONDS;
    assert_eq!(driver.current_time_seconds(), case.start_epoch + duration);
    let terminal = driver.run_timestep(owners.as_ref(), &forcing).await?;
    assert_eq!(terminal.released_count, 0);
    assert_eq!(driver.test_operator_trace(), ["ledger-audit"]);
    records.push(driver.download_mass_ledger_step().await?);
    out["terminal_device_ledger"] = json!(driver.download_mass_ledger_balance().await?);
    driver.finalize().await?;
    let ledger = MassLedger {
        schema: MassLedgerSchema::ForwardStableV1,
        species: vec![SpeciesRequest {
            id: SPECIES.into(),
            requested_kg: 16.0,
        }],
        sync_interval_seconds: STEP_SECONDS as u64,
        end_seconds: duration.unsigned_abs(),
        steps: records,
    };
    let balance = ledger.audit().unwrap();
    assert_eq!(
        out["terminal_device_ledger"],
        json!(balance.last().unwrap())
    );
    for (step, expected) in out["steps"].as_array().unwrap().iter().zip(&balance) {
        assert_eq!(step["device_ledger"], json!(expected));
    }
    out["mass_ledger"] = json!(ledger);
    Ok(())
}

fn hardware_adapter(ctx: &GpuContext) -> GpuAdapterEvidence {
    let adapter = GpuAdapterEvidence::from_context(ctx);
    assert_eq!(adapter.adapter_class, GpuAdapterClass::HardwareGpu);
    assert_eq!(adapter.backend, "vulkan");
    adapter
}

async fn run(report: &mut Value) -> Result<(), Blocked> {
    let frozen = &FROZEN;
    let manifest = ValidationCaseManifest::parse(
        std::str::from_utf8(frozen.case).unwrap(),
        Path::new(FROZEN_CASE_PATH),
    )
    .unwrap();
    assert_eq!(manifest.integration.start, START_TIME);
    assert_eq!(manifest.integration.steps, 4);
    let (members, reference_heights) = admit_sources(report, frozen);
    let options = replay_dir("FLEXPART_288_ORIGINAL").join("frozen/options");
    let species_path = options.join("SPECIES").join(SPECIES);
    let preflight = json_bytes(frozen.preflight);
    verified_bytes(
        &species_path,
        preflight["staged_options_sha256"]["SPECIES/SPECIES_024"]
            .as_str()
            .unwrap(),
    );
    let case = ProductionCase::new(manifest, RELEASE_EPOCH, &species_path);
    report["configuration"] = case.configuration();
    let ctx = Arc::new(GpuContext::new().await.unwrap());
    report["adapter"] = json!(hardware_adapter(&ctx));
    let snapshots = members.each_ref().map(|(snapshot, _)| snapshot);
    let views = members
        .each_ref()
        .map(|(_, geometry)| geometry.runtime_view().unwrap());
    let (_, uv, w) =
        prepare_shared_height(&ctx, &snapshots, &views, &reference_heights, report).await;
    report["ordinary_upper_placement_m_agl"] = json!(upper_placement(report));
    let analyses = PreparedAnalyses {
        snapshots,
        views,
        uv,
        w,
    };
    let mut driver = case.driver(&ctx).await?;
    run_case(&mut driver, &case, &analyses, report).await?;
    report["state"] = json!("PASS");
    Ok(())
}

/// Height at which the original and the device place a particle that reaches the top [m AGL].
fn upper_placement(report: &Value) -> f32 {
    let heights = report["target"]["heights_m_agl"].as_array().unwrap();
    let top = heights.last().unwrap().as_f64().unwrap() as f32;
    top - crate::gpu::meteorology::transport_boundary::original_top_margin_m(m1_grid().nx).unwrap()
}

#[test]
fn test_m1_paired_production_trajectory() {
    let path = replay_dir("FLEXPART_288_REPORT");
    let mut file = fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(path)
        .unwrap();
    let mut report = json!({"schema":"flexpart-gpu.m1-production-observations.v1","case_id":m1::CASE_ID,
        "state":"BLOCKED","calculation_path":"wgsl_device","steps":[],"oracle_revision":pinned_commit(),
        "trajectory_policy":"DIAGNOSTIC_NO_PREREGISTERED_TOLERANCE",
        "candidate_executable_sha256":sha256_hex(&fs::read(std::env::current_exe().unwrap()).unwrap()),
        "replay_source_sha256":sha256_hex(include_bytes!("m1_paired_production.rs")),"shader_sha256":shaders()});
    let result = observed(&mut report, |report| pollster::block_on(run(report)));
    serde_json::to_writer_pretty(&mut file, &report).unwrap();
    writeln!(file).unwrap();
    result.unwrap();
}

/// Run an observation and record why it stopped, also if a test accessor panics.
fn observed(
    report: &mut Value,
    run: impl FnOnce(&mut Value) -> Result<(), Blocked>,
) -> Result<(), Blocked> {
    let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| run(report)))
        .unwrap_or_else(|failure| Err(Blocked::from_panic(failure.as_ref())));
    if let Err(blocked) = &result {
        report["blocked_reason"] = json!(blocked.reason);
        report["failure"] = json!(blocked.detail);
    }
    result
}
