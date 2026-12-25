//! Observe the registered M1 cases A-E through the production forward driver (#446).
//!
//! The registration of #292 owns cases, steps, fates and limits. This observer reads the
//! cases from it, records what the device did and gives no verdict: that is the task of
//! `scripts/corpus/m1_registered_score.py`.
//!
//! * `test_m1_registered_identity_observation` prepares the fields and drivers and records
//!   the execution identity. It never runs a time step.
//! * `test_m1_registered_trajectories` needs the permit that `m1_registered_run.py` writes
//!   after `m1_registration.verify(for_execution=True)`. Before the first step it compares
//!   its own identity with the registered one.
//! * `test_m1_unregistered_regression` runs the same steps without a permit, for a changed
//!   implementation that has no accepted registration yet (#471). It has its own schema,
//!   which the registered score rejects. `scripts/corpus/m1_regression.py` compares it with
//!   the accepted observation. It is no registered result and gives no scientific verdict.
//!
//! All cases of one process share one `GpuContext` and one set of prepared fields.

use super::*;
use crate::coords::{grid_to_geo, GridCoord};
use crate::gpu::advection_resident::RegionalXGeometry;

const REGISTRATION: &str = "fixtures/etex/m1-registration-292-v1/registration.json";
const SPECIES_OPTION: &str = "SPECIES/SPECIES_024";
/// Particle checkpoints of the original runs [s].
const CHECKPOINT_SECONDS: usize = 1800;

impl Blocked {
    const PERMIT: &'static str = "NO_EXECUTION_PERMIT";
    const IDENTITY: &'static str = "IDENTITY_MISMATCH";

    fn new(reason: &'static str, detail: impl Into<String>) -> Self {
        Self {
            reason,
            detail: detail.into(),
        }
    }
}

fn word(value: f32) -> String {
    format!("0x{:08x}", value.to_bits())
}

/// Require an accepted registration and a permit for exactly this text and identity.
///
/// The Python verifier owns the complete check, including the bound sources and the reviewed
/// revision. This check keeps the harness from running a step without its result.
fn admit(permit: &Value, registration: &Value, file_sha256: &str) -> Result<(), Blocked> {
    let accepted = &registration["acceptance"];
    let rules = [
        (
            registration["status"] == "ACCEPTED" && registration["execution_authorized"] == true,
            "the registration has no maintainer acceptance",
        ),
        (
            permit["schema"] == "flexpart-gpu.m1-execution-permit.v1"
                && permit["state"] == "ADMITTED",
            "no admitted permit",
        ),
        (
            permit["registration_file_sha256"] == file_sha256
                && accepted["registration_sha256"].is_string()
                && permit["registration_sha256"] == accepted["registration_sha256"],
            "the permit belongs to another registration",
        ),
        (
            registration["execution_identity"].is_object()
                && permit["identity"] == registration["execution_identity"],
            "the permit was given for another execution identity",
        ),
    ];
    match rules.iter().find(|(holds, _)| !holds) {
        Some((_, detail)) => Err(Blocked::new(Blocked::PERMIT, *detail)),
        None => Ok(()),
    }
}

/// Fields of the registered identity that this process observed with another value.
fn mismatches(registered: &Value, observed: &Value, path: &str) -> Vec<String> {
    match observed.as_object() {
        Some(fields) if registered.is_object() => fields
            .iter()
            .flat_map(|(key, value)| mismatches(&registered[key], value, &format!("{path}.{key}")))
            .collect(),
        _ if registered == observed => Vec::new(),
        _ => vec![path.to_string()],
    }
}

/// The uniform of both Petterssen stages, from the inputs of `ResidentAdvectionStep::prepare`.
///
/// The buffer itself has no readback. `predictor_state_words` of every step hold the
/// resulting grid Y, latitude operand and X scale of the device as an independent check.
fn control_words(
    case: &ProductionCase,
    grid: &crate::meteorology::HorizontalGrid,
    released: usize,
    levels: usize,
) -> Value {
    let regional = RegionalXGeometry::from_grid(grid).unwrap();
    let margin =
        crate::gpu::meteorology::transport_boundary::original_top_margin_m(grid.nx).unwrap();
    json!({
        "active_count": released, "nx": grid.nx, "ny": grid.ny,
        "dt": word(case.config.timestep_seconds as f32),
        "y_scale": word(case.config.velocity_to_grid_scale.y_grid_per_meter),
        "target_levels": levels, "top_margin_m": word(margin),
        // Only a backward run with settling stops a lane at the top (`settling.rs`).
        "stop_route": u32::from(!case.species[0].is_passive_tracer()),
        // `forward/operators.rs` passes this for every forward run.
        "forward_exits": 1, "periodic_x": u32::from(grid.is_periodic_x()),
        "x_mode": u32::from(
            case.config.x_displacement_scaling == ForwardXDisplacementScaling::StageLocalLatitude
        ),
        "dxconst": word(regional.dxconst), "dy_deg": word(regional.dy_deg),
        "ylat0_deg": word(regional.ylat0_deg), "pi180": word(regional.pi180),
    })
}

/// The words of the prepared release. Every lane must hold the same position and 1 kg.
fn release_record(particles: &[Particle]) -> Value {
    let first = &particles[0];
    for particle in particles {
        assert!(particle.is_active());
        assert_eq!(particle.mass, [1.0, 0.0, 0.0, 0.0]);
        assert_eq!(
            [particle.cell_x, particle.cell_y],
            [first.cell_x, first.cell_y]
        );
        assert_eq!(
            [particle.pos_x, particle.pos_y, particle.pos_z].map(f32::to_bits),
            [first.pos_x, first.pos_y, first.pos_z].map(f32::to_bits)
        );
    }
    json!({"cell_x": first.cell_x, "cell_y": first.cell_y, "pos_x": word(first.pos_x),
        "pos_y": word(first.pos_y), "pos_z": word(first.pos_z)})
}

/// Exported geographic position and mass of every active lane at one checkpoint.
fn export(epoch: i64, lanes: &[(Option<[f64; 3]>, f64)]) -> Value {
    let grid = m1_grid();
    let rows: Vec<_> = lanes
        .iter()
        .enumerate()
        .map(|(lane, (position, mass))| {
            position.map(|[x, y, z]| {
                let geographic = grid_to_geo(GridCoord { x, y }, &grid);
                json!({"original_particle": lane + 1, "lon_deg": geographic.lon,
                    "lat_deg": geographic.lat, "z_m_agl": z, "mass_kg": mass})
            })
        })
        .collect();
    json!({"epoch_s": epoch, "lanes": rows})
}

/// Checkpoints of a completed run: the release and every 1800 s.
fn exports(case: &ProductionCase, released: &[Particle], steps: &[Value]) -> Vec<Value> {
    let initial: Vec<_> = released
        .iter()
        .map(|p| (Some(particle_position(p)), f64::from(p.mass[0])))
        .collect();
    let every = CHECKPOINT_SECONDS / usize::try_from(STEP_SECONDS).unwrap();
    std::iter::once(export(case.start_epoch, &initial))
        .chain(steps.iter().skip(every - 1).step_by(every).map(|step| {
            let lanes: Vec<_> = step["lanes"]
                .as_array()
                .unwrap()
                .iter()
                .map(|lane| {
                    let position = serde_json::from_value(lane["final_grid_xyz"].clone()).unwrap();
                    (position, lane["mass_kg"][0].as_f64().unwrap())
                })
                .collect();
            export(
                step["epoch_seconds"].as_i64().unwrap() + STEP_SECONDS,
                &lanes,
            )
        }))
        .collect()
}

fn registered_cases(registration: &Value, staged: &Path) -> Vec<(String, String, ProductionCase)> {
    let root = Path::new(env!("CARGO_MANIFEST_DIR"));
    registration["cases"]
        .as_array()
        .unwrap()
        .iter()
        .map(|record| {
            let id = record["id"].as_str().unwrap().to_string();
            let path = root.join(record["manifest"]["path"].as_str().unwrap());
            let bytes = fs::read(&path).unwrap();
            let manifest =
                ValidationCaseManifest::parse(std::str::from_utf8(&bytes).unwrap(), &path).unwrap();
            assert_eq!(manifest.case_id, id);
            assert_eq!(manifest.output.interval_s, CHECKPOINT_SECONDS as u32);
            let species = staged.join(&id).join("options").join(SPECIES_OPTION);
            verified_bytes(
                &species,
                registration["execution_identity"]["cases"][&id]["options_sha256"][SPECIES_OPTION]
                    .as_str()
                    .unwrap(),
            );
            let start = record["release"]["epoch_s"].as_i64().unwrap();
            let case = ProductionCase::new(manifest, start, &species);
            assert_eq!(json!(case.steps), record["steps"]);
            (id, sha256_hex(&bytes), case)
        })
        .collect()
}

/// Both identities of every snapshot and native motion (#553).
///
/// The accepted observation of #446 names its inputs by JSON digests. A regression run names them
/// by the current scheme. This record lets `m1_regression.py` relate the two for equal content.
fn content_identities(snapshots: &[&Snapshot; 3], views: &[VerticalRuntimeView<'_>; 3]) -> Value {
    use crate::meteorology::ContentIdentityScheme;
    let handoff = replay_dir("FLEXPART_270_HANDOFF");
    let schemes = [
        ContentIdentityScheme::CanonicalBinaryV1,
        ContentIdentityScheme::CanonicalJsonV1,
    ];
    let mut rows = Vec::new();
    for ((member, snapshot), view) in CASES.iter().zip(snapshots).zip(views) {
        let bytes = fs::read(handoff.join(member).join("motion.json")).unwrap();
        let motion: NativeVerticalMotion = serde_json::from_slice(&bytes).unwrap();
        assert!(view
            .provenance()
            .is_derived_from(&schemes[0].sha256(*snapshot).unwrap()));
        rows.push(json!(
            schemes.map(|scheme| scheme.sha256(*snapshot).unwrap())
        ));
        rows.push(json!(schemes.map(|scheme| scheme.sha256(&motion).unwrap())));
    }
    json!({"schemes": schemes, "sha256": rows})
}

/// Prepare fields and drivers, record the identity and, if admitted, run every case.
async fn observe(report: &mut Value, registration: &Value, execute: bool) -> Result<(), Blocked> {
    let output = replay_dir("FLEXPART_446_FIELDS");
    let cases = registered_cases(registration, &replay_dir("FLEXPART_446_CASES"));
    let (members, reference_heights) = admit_sources(report, &FROZEN);
    let ctx = Arc::new(GpuContext::new().await.unwrap());
    let adapter = hardware_adapter(&ctx);
    report["adapter"] = json!(adapter);
    let snapshots = members.each_ref().map(|(snapshot, _)| snapshot);
    let views = members
        .each_ref()
        .map(|(_, geometry)| geometry.runtime_view().unwrap());
    let (_, uv, w) =
        prepare_shared_height(&ctx, &snapshots, &views, &reference_heights, report).await;
    if report["claim"] == "NO_REGISTERED_RESULT" {
        report["content_identities"] = content_identities(&snapshots, &views);
    }
    report["ordinary_upper_placement_m_agl"] = json!(upper_placement(report));

    // The winds that the device samples, read back after their preparation.
    let mut prepared = Vec::new();
    for (index, member) in CASES[..3].iter().enumerate() {
        let mut bytes = Vec::new();
        for buffer in [uv[index].u(), uv[index].v(), w[index].w()] {
            let values = readback::<f32>(&ctx, buffer, CELLS * LEVELS).await;
            assert!(values.iter().all(|value| value.is_finite()));
            bytes.extend_from_slice(bytemuck::cast_slice(&values));
        }
        fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(output.join(format!("{member}.prepared.f32")))
            .unwrap()
            .write_all(&bytes)
            .unwrap();
        prepared.push(sha256_hex(&bytes));
    }
    let analyses = PreparedAnalyses {
        snapshots,
        views,
        uv,
        w,
    };

    let mut drivers = Vec::new();
    let mut identities = serde_json::Map::new();
    let mut controls = Vec::new();
    for (id, manifest_sha256, case) in &cases {
        let driver = case.driver(&ctx).await?;
        let released = driver.test_prepared_releases();
        assert_eq!(released.len(), PARTICLES);
        controls.push(control_words(
            case,
            &snapshots[0].horizontal_grid,
            released.iter().filter(|p| p.is_active()).count(),
            LEVELS,
        ));
        identities.insert(
            id.clone(),
            json!({"manifest_sha256": manifest_sha256, "start_epoch_s": case.start_epoch,
                "dt_s": case.config.timestep_seconds, "steps": case.steps,
                "release_words": release_record(&released)}),
        );
        drivers.push((driver, released));
    }
    assert!(controls.iter().all(|words| *words == controls[0]));
    report["observed_identity"] = json!({
        "candidate": {
            "adapter_class": adapter.adapter_class, "backend": adapter.backend,
            "software_fallback_requested": adapter.software_fallback_requested,
            "calculation_path": report["calculation_path"], "mode": format!("{MODE:?}"),
            "x_scaling": format!("{:?}", cases[0].2.config.x_displacement_scaling),
            "control_words": controls[0]},
        "prepared": {
            "envelope_sha256": report["input"]["complete_envelope_sha256"],
            "heights_sha256": report["target"]["height_sha256"], "candidate_sha256": prepared},
        "cases": identities,
    });
    let changed = mismatches(
        &registration["execution_identity"],
        &report["observed_identity"],
        "identity",
    );
    if !changed.is_empty() {
        return Err(Blocked::new(Blocked::IDENTITY, changed.join(", ")));
    }
    if !execute {
        return Ok(());
    }

    for ((id, _, case), (mut driver, released)) in cases.iter().zip(drivers) {
        let mut observation = json!({"state": "BLOCKED", "configuration": case.configuration()});
        let result = run_case(&mut driver, case, &analyses, &mut observation).await;
        if result.is_ok() {
            observation["exports"] = json!(exports(
                case,
                &released,
                observation["steps"].as_array().unwrap()
            ));
            observation["state"] = json!("COMPLETE");
        }
        report["cases"][id] = observation;
        // The context cannot prove anything after a failed wait, so no later case may start.
        result?;
    }
    Ok(())
}

const OBSERVATION_SCHEMA: &str = "flexpart-gpu.m1-registered-observation.v1";
/// Another schema on purpose: the registered run and its score accept only the first one.
const REGRESSION_SCHEMA: &str = "flexpart-gpu.m1-unregistered-regression.v1";

fn execute(mode: &str) {
    let mut file = fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(replay_dir("FLEXPART_446_REPORT"))
        .unwrap();
    let bytes = fs::read(Path::new(env!("CARGO_MANIFEST_DIR")).join(REGISTRATION)).unwrap();
    let registration = json_bytes(&bytes);
    let regression = mode == "REGRESSION";
    let schema = if regression {
        REGRESSION_SCHEMA
    } else {
        OBSERVATION_SCHEMA
    };
    let mut report = json!({
        "schema": schema, "mode": mode, "state": "BLOCKED",
        "calculation_path": "wgsl_device", "oracle_revision": pinned_commit(),
        "units": {"horizontal": "grid_interval", "vertical": "m_agl", "wind": "m_s", "mass": "kg", "time": "epoch_s"},
        "registration_file_sha256": sha256_hex(&bytes), "permit_sha256": null,
        "candidate_executable_sha256": sha256_hex(&fs::read(std::env::current_exe().unwrap()).unwrap()),
        "observer_sha256": {
            "m1_paired_production.rs": sha256_hex(include_bytes!("m1_paired_production.rs")),
            "m1_registered_cases.rs": sha256_hex(include_bytes!("m1_registered_cases.rs"))},
        "shader_sha256": shaders(), "cases": {},
    });
    let run = mode == "TRAJECTORIES";
    let result = observed(&mut report, |report| {
        if regression {
            report["claim"] = json!("NO_REGISTERED_RESULT");
        }
        if run {
            let permit = std::env::var_os("FLEXPART_446_PERMIT")
                .and_then(|path| fs::read(path).ok())
                .ok_or_else(|| Blocked::new(Blocked::PERMIT, "missing permit"))?;
            report["permit_sha256"] = json!(sha256_hex(&permit));
            let document = serde_json::from_slice(&permit)
                .map_err(|error| Blocked::new(Blocked::PERMIT, error.to_string()))?;
            admit(&document, &registration, &sha256_hex(&bytes))?;
        }
        pollster::block_on(observe(report, &registration, run || regression))
    });
    if result.is_ok() {
        report["state"] = json!("COMPLETE");
    }
    serde_json::to_writer(&mut file, &report).unwrap();
    writeln!(file).unwrap();
    result.unwrap();
}

#[test]
#[ignore = "requires the archived ERA5 inputs, the staged cases and Vulkan hardware"]
fn test_m1_registered_identity_observation() {
    execute("IDENTITY");
}

#[test]
#[ignore = "requires an admitted registration, its permit and Vulkan hardware"]
fn test_m1_registered_trajectories() {
    execute("TRAJECTORIES");
}

#[test]
#[ignore = "requires the archived ERA5 inputs, the staged cases and Vulkan hardware"]
fn test_m1_unregistered_regression() {
    execute("REGRESSION");
}

/// Synthetic documents only. They prove the lock, not an acceptance.
#[test]
fn test_m1_registered_permit_rejects_every_missing_condition() {
    let identity = json!({"candidate": {"backend": "vulkan"}});
    let registration = json!({"status": "ACCEPTED", "execution_authorized": true,
        "acceptance": {"registration_sha256": "text"}, "execution_identity": identity});
    let permit = json!({"schema": "flexpart-gpu.m1-execution-permit.v1", "state": "ADMITTED",
        "registration_file_sha256": "file", "registration_sha256": "text", "identity": identity});
    admit(&permit, &registration, "file").unwrap();
    let changed = |document: &Value, key: &str, value: Value| {
        let mut document = document.clone();
        document[key] = value;
        document
    };
    let other = json!({"candidate": {"backend": "dx12"}});
    for (permit, registration, file) in [
        (json!({}), registration.clone(), "file"),
        (permit.clone(), registration.clone(), "changed file"),
        (
            changed(&permit, "state", json!("BLOCKED")),
            registration.clone(),
            "file",
        ),
        (
            changed(&permit, "registration_sha256", json!("other")),
            registration.clone(),
            "file",
        ),
        (
            changed(&permit, "identity", other.clone()),
            registration.clone(),
            "file",
        ),
        (
            permit.clone(),
            changed(&registration, "execution_identity", other),
            "file",
        ),
        (
            permit.clone(),
            changed(&registration, "acceptance", Value::Null),
            "file",
        ),
        (
            permit.clone(),
            changed(&registration, "execution_authorized", json!(false)),
            "file",
        ),
        (
            changed(&permit, "registration_sha256", Value::Null),
            changed(&registration, "acceptance", json!({})),
            "file",
        ),
    ] {
        let blocked = admit(&permit, &registration, file).unwrap_err();
        assert_eq!(blocked.reason, Blocked::PERMIT);
    }
}

#[test]
fn test_m1_registered_identity_names_every_changed_field() {
    let registered = json!({"candidate": {"backend": "vulkan", "adapter_class": "hardware_gpu"},
        "original": {"revision": "not observed here"}});
    let same = json!({"candidate": {"backend": "vulkan", "adapter_class": "hardware_gpu"}});
    assert!(mismatches(&registered, &same, "identity").is_empty());
    let other =
        json!({"candidate": {"backend": "vulkan", "adapter_class": "software_wgsl", "extra": 1}});
    let mut changed = mismatches(&registered, &other, "identity");
    changed.sort();
    assert_eq!(
        changed,
        [
            "identity.candidate.adapter_class",
            "identity.candidate.extra"
        ]
    );
}

#[test]
fn test_m1_registered_timeout_is_blocked_and_never_a_result() {
    let waited = std::time::Duration::from_secs(60);
    for error in [
        TimeLoopError::from(GpuBufferError::DeviceWaitTimedOut { waited }),
        TimeLoopError::from(MeteorologyCompositionError::from(
            GpuBufferError::ReadbackTimedOut { waited },
        )),
    ] {
        let mut report = json!({"state": "BLOCKED"});
        observed(&mut report, |_| Err(error.into())).unwrap_err();
        assert_eq!(report["blocked_reason"], Blocked::TIMEOUT);
        assert_eq!(report["state"], "BLOCKED");
    }
    let mut report = json!({"state": "BLOCKED"});
    observed(&mut report, |_| {
        Err::<(), _>(GpuBufferError::ReadbackTimedOut { waited }).expect("status readback");
        Ok(())
    })
    .unwrap_err();
    assert_eq!(report["blocked_reason"], Blocked::TIMEOUT);
    let other = Blocked::from(TimeLoopError::SimulationComplete);
    assert_eq!(other.reason, Blocked::FAILURE);
}

/// Synthetic control on the 8x4 analytic grid: some lanes leave through the east edge.
///
/// It proves how the observer records a predictor exit. It is no registered case and no
/// comparison with the original.
#[test]
fn test_m1_registered_observer_records_exit_without_later_position() {
    pollster::block_on(async {
        let snapshots = [0, 3600].map(|offset| analytic_snapshot(START_SECONDS + offset, false));
        let runtimes = snapshots
            .each_ref()
            .map(|s| runtime(s, "#446 synthetic exit control"));
        let mut species = gas_settling(1).species;
        species[0].particle_density_kg_m3 = None;
        let release = format!(
            "ID=exit,START=20240101000000,END=20240101000000,LON_MIN=7.738,LON_MAX=7.7499,LAT_MIN=50.25,LAT_MAX=50.25,Z1=100,Z2=100,VERTICAL_REF=agl,PARTICLES={PARTICLES},MASS_SPECIES='16'"
        );
        let declared = ReleaseConfig::parse_many(&release, Path::new("exit/RELEASES")).unwrap();
        let releases = ReleaseConfig::normalize_forward_mass(&declared, &species).unwrap();
        let config = ForwardTimeLoopConfig {
            transport_settling: Some(crate::simulation::TransportSettlingConfig {
                species: species.clone(),
                ..Default::default()
            }),
            start_timestamp: "20240101000000".into(),
            end_timestamp: "20240101003000".into(),
            timestep_seconds: STEP_SECONDS,
            x_displacement_scaling: ForwardXDisplacementScaling::StageLocalLatitude,
            velocity_to_grid_scale: VelocityToGridScale {
                y_grid_per_meter: 180.0 / (0.25 * 6_371_000.0 * std::f32::consts::PI),
                ..VelocityToGridScale::IDENTITY
            },
            sync_particle_store_each_step: false,
            collect_deposition_probabilities_each_step: false,
            ..Default::default()
        };
        let grid = GridDomain {
            xlon0: 6.0,
            ylat0: 50.0,
            dx: 0.25,
            dy: 0.25,
            nx: 8,
            ny: 4,
        };
        let ctx = Arc::new(GpuContext::new().await.unwrap());
        let mut driver = ForwardTimeLoopDriver::new_on_context(
            ctx, config, &releases, &species, grid, PARTICLES, MODE,
        )
        .await
        .unwrap();
        let source = bracket(
            driver.meteorology_context(),
            snapshots.each_ref(),
            runtimes.each_ref(),
        );
        let identity = source.identity().clone();
        let mut slot = CanonicalMeteorologySlot::default();
        let owners = Arc::clone(
            driver
                .prepare_canonical_meteorology(source, &mut slot)
                .unwrap()
                .resources(),
        );
        let mut steps: Vec<Value> = Vec::new();
        for step in 0..2 {
            driver
                .run_timestep(owners.as_ref(), &ForwardStepForcing::default())
                .await
                .unwrap();
            let start = START_SECONDS + step * STEP_SECONDS;
            let mut observed =
                observe_step(&driver, &identity, steps.len(), start, steps.last()).await;
            observed["ledger"] = json!(driver.download_mass_ledger_balance().await.unwrap());
            steps.push(observed);
        }
        let exits = |step: usize| {
            steps[step]["lanes"]
                .as_array()
                .unwrap()
                .iter()
                .map(|lane| lane["active"] == false)
                .collect::<Vec<_>>()
        };
        let first = exits(0);
        let count = first.iter().filter(|exit| **exit).count();
        assert!((1..PARTICLES).contains(&count), "{count} exits");
        for (lane, exited) in first.iter().enumerate() {
            let [now, next] = [0, 1].map(|step| &steps[step]["lanes"][lane]);
            assert!(now["current_grid_xyz"].is_array());
            assert_eq!(now["stop_word"], if *exited { HORIZONTAL_EXIT } else { 0 });
            for key in ["predictor_grid_xyz", "endpoint_wind_m_s", "final_grid_xyz"] {
                assert_eq!(now[key].is_null(), *exited, "{key}");
            }
            assert_eq!(next["current_grid_xyz"].is_null(), *exited);
            assert_eq!(next["current_wind_m_s"].is_null(), *exited);
        }
        let total = &steps[0]["ledger"]["total"];
        assert_eq!(total["horizontal_exit_kg"], count as f64);
        assert_eq!(total["airborne_kg"], (PARTICLES - count) as f64);
    });
}
