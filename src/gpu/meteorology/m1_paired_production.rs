//! Observe an uninterrupted frozen M1 run through the production forward driver.
//!
//! `FLEXPART_270_REFERENCE` selects case `M1-ERA5-DET-277` with its 11.1 receipts (`11.1`)
//! or the #320 successor `M1-ERA5-DET-320` with the 11.2 receipts (unset or `11.2`).

use super::*;
use crate::{
    config::SpeciesConfig,
    simulation::ForwardXDisplacementScaling,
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
const END_TIME: &str = "19941024003000";
const SPECIES: &str = "SPECIES_024";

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
    start: i64,
    previous: Option<&Value>,
) -> Value {
    let (particles, status, metadata, winds, queries) = driver.test_advection_state().await;
    let predictor_words = driver.test_predictor_state().await;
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
        assert_eq!(current.active, 1);
        assert_eq!(current_status(0), [2; 3]);
        if endpoint.active == 1 {
            assert_eq!(current_status(1), [2; 3]);
            assert_eq!(predictor[5] as usize, lane);
            assert_eq!(
                [predictor[1] as i32, predictor[3] as i32],
                [endpoint.cell_x, endpoint.cell_y]
            );
            assert_eq!(
                [predictor[2], predictor[4]],
                [endpoint.fraction_x.to_bits(), endpoint.fraction_y.to_bits()]
            );
            assert!(components(1).into_iter().all(f32::is_finite));
        }
        assert!(components(0).into_iter().all(f32::is_finite));
        assert_eq!(
            bytemuck::bytes_of(particle),
            bytemuck::bytes_of(&corrected[lane])
        );
        assert_eq!(
            [particle.turb_u, particle.turb_v, particle.turb_w],
            [0.0; 3]
        );
        if let Some(previous) = previous {
            assert_eq!(previous["lanes"][lane]["final_grid_xyz"], json!(begin));
        }
        lanes.push(json!({"lane":lane,"original_particle":lane+1,"release_point":particle.release_point,
            "current_grid_xyz":begin,"predictor_grid_xyz":predicted,"corrector_grid_xyz":particle_position(&corrected[lane]),
            "final_grid_xyz":finish,"current_query":current,"endpoint_query":endpoint,
            "current_wind_m_s":components(0),"endpoint_wind_m_s":components(1),
            "predictor_state_words":predictor,"raw_predictor_z_m":f32::from_bits(predictor[0]),
            "stop_word":stops[lane],"final_flags":particle.flags,"active":particle.is_active(),
            "mass_kg":particle.mass,"velocity_memory_m_s":[particle.vel_u,particle.vel_v,particle.vel_w]}));
    }
    json!({"epoch_seconds":start,"sources":source,"sampling":samples,"device_status":status,"lanes":lanes})
}

async fn run(report: &mut Value) {
    let frozen = frozen_original();
    let case = ValidationCaseManifest::parse(
        std::str::from_utf8(frozen.case).unwrap(),
        Path::new(frozen.case_path),
    )
    .unwrap();
    assert_eq!(case.integration.start, START_TIME);
    assert_eq!(case.integration.dt_s, STEP_SECONDS as f32);
    assert_eq!(case.integration.steps, 4);
    assert_eq!(case.integration.total_s, 3600.0);
    assert_eq!(case.release.particle_count, PARTICLES as u32);
    assert_eq!(case.release.mass_kg_per_particle, Some(1.0));
    assert_eq!(case.release.inventory.quantity_kg, 16.0);
    let switches = case.physics_switches;
    assert!(
        !(switches.turbulence
            || switches.convection
            || switches.wet_deposition
            || switches.dry_deposition
            || switches.decay)
    );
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
    let species = vec![SpeciesConfig::from_file(&species_path).unwrap()];
    assert!(species[0].is_passive_tracer());
    let release = case.normalize_release(&species).unwrap();
    let config = ForwardTimeLoopConfig {
        transport_settling: Some(crate::simulation::TransportSettlingConfig {
            species: species.clone(),
            ..Default::default()
        }),
        start_timestamp: START_TIME.into(),
        end_timestamp: END_TIME.into(),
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
    report["configuration"] = json!({"release":release,"species":species,"start":START_TIME,"end":END_TIME,
        "duration_seconds":3600,"dt_seconds":STEP_SECONDS,"particle_capacity":PARTICLES,
        "particle_checkpoint_interval_seconds":case.output.interval_s,"release_datum":"agl",
        "physics_switches":switches,"mode":"DeterministicAdvectionOnly","x_scaling":"StageLocalLatitude",
        "y_grid_per_meter":config.velocity_to_grid_scale.y_grid_per_meter});
    let philox = config.initial_philox_counter;
    let grid = GridDomain {
        xlon0: -8.,
        ylat0: 43.,
        dx: 0.25,
        dy: 0.25,
        nx: 65,
        ny: 41,
    };
    let margin =
        crate::gpu::meteorology::transport_boundary::original_top_margin_m(grid.nx).unwrap();
    let mut driver = ForwardTimeLoopDriver::new_with_mode(
        config,
        &[release],
        &species,
        grid,
        PARTICLES,
        ForwardTimeLoopMode::DeterministicAdvectionOnly,
    )
    .await
    .unwrap();
    let ctx = driver.meteorology_context();
    let adapter = GpuAdapterEvidence::from_context(ctx);
    assert_eq!(adapter.adapter_class, GpuAdapterClass::HardwareGpu);
    assert_eq!(adapter.backend, "vulkan");
    report["adapter"] = json!(adapter);
    let snapshots = members.each_ref().map(|(snapshot, _)| snapshot);
    let views = members
        .each_ref()
        .map(|(_, geometry)| geometry.runtime_view().unwrap());
    let (_, uv, w) =
        prepare_shared_height(ctx, &snapshots, &views, &reference_heights, report).await;
    let heights = report["target"]["heights_m_agl"].as_array().unwrap();
    let top = heights.last().unwrap().as_f64().unwrap() as f32;
    report["ordinary_upper_placement_m_agl"] = json!(top - margin);
    let mut slot = CanonicalMeteorologySlot::default();
    let forcing = ForwardStepForcing::default();
    let mut records = Vec::new();
    for lower in [0, 1] {
        let indices = [lower, lower + 1];
        let bracket = CanonicalMeteorologyBracket::from_shared_height_vector(
            indices.map(|i| snapshots[i]),
            indices.map(|i| views[i]),
            indices.map(|i| Arc::clone(&uv[i])),
            indices.map(|i| Arc::clone(&w[i])),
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
                .unwrap()
                .resources(),
        );
        for substep in 0..2 {
            let step = lower * 2 + substep;
            let start = RELEASE_EPOCH + i64::try_from(step).unwrap() * STEP_SECONDS;
            assert_eq!(driver.current_time_seconds(), start);
            let timer = Instant::now();
            let execution = driver
                .run_timestep(owners.as_ref(), &forcing)
                .await
                .unwrap();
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
                &driver,
                &source,
                start,
                report["steps"].as_array().unwrap().last(),
            )
            .await;
            observed["submit_wall_ms"] = json!(submit_wall_ms);
            observed["observed_wall_ms"] = json!(timer.elapsed().as_secs_f64() * 1000.0);
            let operators = driver.test_operator_trace();
            let expected = ["resident-petterssen", "ledger-audit", "ledger-publish"];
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
            records.push(driver.download_mass_ledger_step().await.unwrap());
            observed["device_ledger"] = json!(driver.download_mass_ledger_balance().await.unwrap());
            report["steps"].as_array_mut().unwrap().push(observed);
        }
        if lower == 1 {
            assert_eq!(
                driver.current_time_seconds(),
                RELEASE_EPOCH + 4 * STEP_SECONDS
            );
            let terminal = driver
                .run_timestep(owners.as_ref(), &forcing)
                .await
                .unwrap();
            assert_eq!(terminal.released_count, 0);
            assert_eq!(
                driver.test_operator_trace(),
                ["ledger-audit", "ledger-publish"]
            );
            records.push(driver.download_mass_ledger_step().await.unwrap());
            report["terminal_device_ledger"] =
                json!(driver.download_mass_ledger_balance().await.unwrap());
        }
    }
    driver.finalize().await.unwrap();
    let ledger = MassLedger {
        schema: MassLedgerSchema::ForwardStableV1,
        species: vec![SpeciesRequest {
            id: SPECIES.into(),
            requested_kg: 16.0,
        }],
        sync_interval_seconds: STEP_SECONDS as u64,
        end_seconds: 3600,
        steps: records,
    };
    let balance = ledger.audit().unwrap();
    assert_eq!(
        report["terminal_device_ledger"],
        json!(balance.last().unwrap())
    );
    for (step, expected) in report["steps"].as_array().unwrap().iter().zip(&balance) {
        assert_eq!(step["device_ledger"], json!(expected));
    }
    report["mass_ledger"] = json!(ledger);
    report["state"] = json!("PASS");
}

#[test]
fn test_m1_paired_production_trajectory() {
    let path = replay_dir("FLEXPART_288_REPORT");
    let mut file = fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(path)
        .unwrap();
    let reference = frozen_original().reference;
    let mut report = json!({"schema":"flexpart-gpu.m1-production-observations.v1","case_id":reference.case_id(),
        "state":"BLOCKED","calculation_path":"wgsl_device","steps":[],"oracle_revision":reference.pinned_commit(),
        "trajectory_policy":"DIAGNOSTIC_NO_PREREGISTERED_TOLERANCE",
        "candidate_executable_sha256":sha256_hex(&fs::read(std::env::current_exe().unwrap()).unwrap()),
        "replay_source_sha256":sha256_hex(include_bytes!("m1_paired_production.rs")),"shader_sha256":shaders()});
    let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
        pollster::block_on(run(&mut report))
    }));
    if let Err(failure) = &result {
        report["failure"] = json!(failure
            .downcast_ref::<String>()
            .map(String::as_str)
            .or_else(|| failure.downcast_ref::<&str>().copied())
            .unwrap_or("test panic"));
    }
    serde_json::to_writer_pretty(&mut file, &report).unwrap();
    writeln!(file).unwrap();
    if let Err(failure) = result {
        std::panic::resume_unwind(failure);
    }
}
