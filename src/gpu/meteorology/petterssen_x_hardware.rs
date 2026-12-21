//! Opt-in hardware comparison for the frozen #284 replay.
//!
//! #286 selects the stage-local regional X conversion for the gate and retains the #284
//! fixed run-scale route as a separate control that must keep reproducing the divergence.

use super::{super::*, *};
use crate::{
    config::ReleaseConfig,
    gpu::advection_resident::{RegionalXGeometry, PREDICTOR_STATE_REGIONS},
    gpu::{
        advection_resident::TEST_FIXED_WINDS, compare_finite_values, ComparisonPolicy,
        GpuAdapterClass, GpuCalculationEvidence, GpuCalculationPath, GpuCandidateEvidence,
        GpuExecutionEvidence, GpuExecutionStatus, PinnedOracleEvidence,
    },
    physics::VelocityToGridScale,
    simulation::{ForwardTimeLoopMode, ForwardXDisplacementScaling},
};
use std::{fs, path::Path};

const START_EPOCH: i64 = 782_955_000;
const RELEASE_LAT: f64 = 48.058;
const TIMESTAMPS: [&str; 5] = [
    "19941023233000",
    "19941023234500",
    "19941024000000",
    "19941024001500",
    "19941024003000",
];
/// The #284 fixed-scale hardware result; the fixed control is compared to its rows.
const FIXED_SCALE_284_REPORT: &[u8] =
    include_bytes!("../../../fixtures/etex/m1-petterssen-x-v1/hardware-report.json");
/// The #325 replay of both routes against 11.2, including the same fixed-scale control.
const REPLAY_325_REPORT: &[u8] =
    include_bytes!("../../../fixtures/etex/m1-rebaseline-11.2-v1/candidate/petterssen-x-286.json");

/// Retained fixed-scale evidence of the selected release: whole report and its control rows.
///
/// 11.2 admits the report through the #325 handoff, which binds the #320 reference.
fn retained_fixed_scale(frozen: &FrozenDisplacement) -> (&'static [u8], Value, Value) {
    let Some(reference_handoff) = frozen.handoff else {
        let report: Value = serde_json::from_slice(FIXED_SCALE_284_REPORT).unwrap();
        let rows = report["rows"].clone();
        return (FIXED_SCALE_284_REPORT, report, rows);
    };
    frozen
        .reference
        .admit_rebaseline(
            include_bytes!("../../../fixtures/etex/m1-rebaseline-11.2-v1/handoff.json"),
            include_bytes!("../../../fixtures/etex/m1-rebaseline-11.2-v1/run-manifest.json"),
            reference_handoff,
        )
        .unwrap()
        .require_artifact("candidate/petterssen-x-286.json", REPLAY_325_REPORT)
        .unwrap();
    let report: Value = serde_json::from_slice(REPLAY_325_REPORT).unwrap();
    let control = &report["fixed_scale_control"];
    assert_eq!(control["x_scaling"], "fixed_run_scale");
    let rows = control["rows"].clone();
    (REPLAY_325_REPORT, report, rows)
}
const SHADERS: [(&str, &[u8]); 4] = [
    (
        "advection_predictor_query",
        include_bytes!("../../shaders/advection_predictor_query.wgsl"),
    ),
    (
        "advection_corrector",
        include_bytes!("../../shaders/advection_corrector.wgsl"),
    ),
    (
        "advection_step_guard",
        include_bytes!("../../shaders/advection_step_guard.wgsl"),
    ),
    (
        "advection_step_commit",
        include_bytes!("../../shaders/advection_step_commit.wgsl"),
    ),
];

fn replay_snapshots(index: usize) -> [Snapshot; 2] {
    let mut snapshots = sources(0, 1);
    for (snapshot, offset) in snapshots.iter_mut().zip([0, DT]) {
        let grid = &mut snapshot.horizontal_grid;
        (
            grid.xlon0_deg,
            grid.ylat0_deg,
            grid.dx_deg,
            grid.dy_deg,
            grid.nx,
            grid.ny,
        ) = (GRID.xlon0, GRID.ylat0, GRID.dx, GRID.dy, GRID.nx, GRID.ny);
        for field in &mut snapshot.fields {
            field.shape[..2].copy_from_slice(&[GRID.nx, GRID.ny]);
            field.values = field
                .values
                .chunks_exact(4)
                .flat_map(|level| std::iter::repeat_n(level[0], GRID.nx * GRID.ny))
                .collect();
            if field.time.kind != TemporalKind::Static {
                field.time.valid_time_epoch_seconds = START_EPOCH + index as i64 * DT + offset;
            }
        }
    }
    snapshots
}

fn scaling_name(scaling: ForwardXDisplacementScaling) -> &'static str {
    match scaling {
        ForwardXDisplacementScaling::FixedRunScale => "fixed_run_scale",
        ForwardXDisplacementScaling::StageLocalLatitude => "stage_local_latitude",
    }
}

/// Binary32 grid Y exactly as both WGSL stages form it from a split coordinate.
fn split_grid_y(cell: i32, fraction: f32) -> f32 {
    #[allow(clippy::cast_precision_loss)]
    let cell = cell as f32;
    cell + fraction
}

async fn replay_step(
    index: usize,
    step: &FrozenStep,
    originals: &[OriginalCall],
    scaling: ForwardXDisplacementScaling,
) -> (GpuAdapterEvidence, [Value; 2]) {
    let snapshots = replay_snapshots(index);
    let runtimes = snapshots
        .each_ref()
        .map(|snapshot| runtime(snapshot, "#284 fixed wind replay"));
    let mut transport = gas_settling(1);
    transport.species[0].particle_density_kg_m3 = None;
    let species = transport.species.clone();
    let y_scale = 1. / (6_371_000.0 * GRID.dy.to_radians());
    let x_scale = (y_scale / RELEASE_LAT.to_radians().cos()) as f32;
    let config = ForwardTimeLoopConfig {
        transport_settling: Some(transport),
        start_timestamp: TIMESTAMPS[index].into(),
        end_timestamp: TIMESTAMPS[index + 1].into(),
        timestep_seconds: DT,
        velocity_to_grid_scale: VelocityToGridScale {
            x_grid_per_meter: x_scale,
            y_grid_per_meter: y_scale as f32,
            ..VelocityToGridScale::IDENTITY
        },
        x_displacement_scaling: scaling,
        sync_particle_store_each_step: false,
        collect_deposition_probabilities_each_step: false,
        ..Default::default()
    };
    let start = step.current;
    let lon = GRID.xlon0 + GRID.dx * start.xlon;
    let lat = GRID.ylat0 + GRID.dy * start.ylat;
    let z = start.z;
    let time = TIMESTAMPS[index];
    let releases = ReleaseConfig::parse_many(
        &format!("ID=x,START={time},END={time},LON_MIN={lon},LON_MAX={lon},LAT_MIN={lat},LAT_MAX={lat},Z1={z},Z2={z},VERTICAL_REF=agl,PARTICLES=1,MASS_SPECIES='1'"),
        Path::new("x/RELEASES"),
    ).unwrap();
    let releases = ReleaseConfig::normalize_forward_mass(&releases, &species).unwrap();
    let mut driver = ForwardTimeLoopDriver::new_with_mode(
        config,
        &releases,
        &species,
        GRID.clone(),
        1,
        ForwardTimeLoopMode::DeterministicAdvectionOnly,
    )
    .await
    .unwrap();
    let ctx = driver.meteorology_context();
    let adapter = GpuAdapterEvidence::from_context(ctx);
    assert_eq!(adapter.adapter_class, GpuAdapterClass::HardwareGpu);
    let pair = bracket(ctx, snapshots.each_ref(), runtimes.each_ref());
    let mut slot = CanonicalMeteorologySlot::default();
    let owners = Arc::clone(
        driver
            .prepare_canonical_meteorology(pair, &mut slot)
            .unwrap()
            .resources(),
    );
    TEST_FIXED_WINDS.with(|saved| assert!(saved.replace(Some(step.winds)).is_none()));
    let result = driver
        .run_timestep(owners.as_ref(), &ForwardStepForcing::default())
        .await;
    TEST_FIXED_WINDS
        .with(|saved| assert!(saved.take().is_none(), "frozen wind handoff was not used"));
    assert_eq!(result.unwrap().released_count, 1);
    assert_eq!(
        driver.test_operator_trace(),
        [
            "release",
            "resident-petterssen",
            "ledger-audit",
            "ledger-publish"
        ]
    );
    driver.finalize().await.unwrap();
    let (particles, status, _, values, queries) = driver.test_advection_state().await;
    let state = driver.test_predictor_state().await;
    assert_eq!(state.len(), PREDICTOR_STATE_REGIONS as usize);
    let word = |region: usize| f32::from_bits(state[region]);
    let regional = scaling == ForwardXDisplacementScaling::StageLocalLatitude;
    // Stage operands: (grid Y, latitude operand [rad], X scale [grid intervals/m]).
    let operands = [[6, 7, 8], [9, 10, 11]].map(|regions| regions.map(word));
    let geometry = RegionalXGeometry::from_grid(&replay_snapshots(index)[0].horizontal_grid)
        .expect("admitted #284 regional grid");
    if regional {
        // The corrector consumed the same lane's placed predictor straight from device memory.
        assert_eq!(state[5], 0, "predictor state belongs to lane 0");
        assert_eq!(
            [state[1], state[2], state[3], state[4]],
            [
                queries[1].cell_x.cast_unsigned(),
                queries[1].fraction_x.to_bits(),
                queries[1].cell_y.cast_unsigned(),
                queries[1].fraction_y.to_bits()
            ],
            "resident predictor state differs from the placed predictor query"
        );
        for (stage, query) in queries.iter().enumerate() {
            assert_eq!(
                operands[stage][0].to_bits(),
                split_grid_y(query.cell_y, query.fraction_y).to_bits(),
                "stage latitude does not come from this stage's own particle Y"
            );
        }
        assert_ne!(operands[0][0].to_bits(), operands[1][0].to_bits());
    } else {
        assert!(operands.iter().flatten().all(|value| value.is_nan()));
    }
    assert_eq!(status, [0, 2, 0, 2, 0, 2, 0, 2, 0, 2, 0, 2, 0]);
    assert_eq!(
        values.iter().map(|wind| wind.to_bits()).collect::<Vec<_>>(),
        step.winds.map(f32::to_bits)
    );
    assert_eq!((particles.len(), queries.len()), (1, 2));
    assert!(particles[0].is_active());
    assert!(queries.iter().all(|query| query.active == 1));
    let combine = |cell, fraction| f64::from(cell) + f64::from(fraction);
    let x = [
        combine(queries[0].cell_x, queries[0].fraction_x),
        combine(queries[1].cell_x, queries[1].fraction_x),
        combine(particles[0].cell_x, particles[0].pos_x),
    ];
    let y = [
        combine(queries[0].cell_y, queries[0].fraction_y),
        combine(queries[1].cell_y, queries[1].fraction_y),
    ];
    for (represented, frozen) in [x[0], y[0]].into_iter().zip([start.xlon, start.ylat]) {
        assert!(
            (represented - frozen).abs() <= f64::from(f32::EPSILON),
            "incorrect initial coordinate"
        );
    }
    assert_eq!(
        queries[0].height_agl_m.to_bits(),
        (start.z as f32).to_bits()
    );
    let rows = std::array::from_fn(|stage| {
        let original = &originals[stage];
        let oracle_dx = original.x_after - original.x_before;
        let gpu_dx = x[stage + 1] - x[stage];
        let effective_scale = if regional {
            operands[stage][2]
        } else {
            x_scale
        };
        let scale_effect = f64::from(original.xchange_m)
            * (f64::from(effective_scale) - f64::from(original.cosfact));
        let stage_operands = regional.then(|| {
            let [grid_y, operand, scale] = operands[stage];
            json!({
                "gpu_grid_y":grid_y,"gpu_grid_y_bits":grid_y.to_bits(),
                "gpu_latitude_operand_radians":operand,"gpu_latitude_operand_bits":operand.to_bits(),
                "host_mirror_latitude_operand_radians":geometry.latitude_operand(grid_y),
                "original_latitude_operand_radians":original.latitude_operand_radians,
                "latitude_operand_minus_original":f64::from(operand)-f64::from(original.latitude_operand_radians),
                "gpu_x_scale_grid_per_m":scale,"gpu_x_scale_bits":scale.to_bits(),
                "original_cosfact_grid_per_m":original.cosfact,
                "x_scale_relative_difference":(f64::from(scale)-f64::from(original.cosfact))/f64::from(original.cosfact),
                "gpu_dxconst":geometry.dxconst,"original_dxconst":original.dxconst,
                "dxconst_bits_equal":geometry.dxconst.to_bits()==original.dxconst.to_bits(),
            })
        });
        json!({"x_scaling":scaling_name(scaling),"stage_operands":stage_operands,
            "resident_predictor_state_words":state,
            "original":original,"frozen_wind_bits":step.winds.map(f32::to_bits),"device_wind_bits":values.iter().map(|wind| wind.to_bits()).collect::<Vec<_>>(),
            "device_queries":queries,"device_final_x_cell_and_fraction":[f64::from(particles[0].cell_x), f64::from(particles[0].pos_x)],
            "device_status_words":status,"advection_dispatches":{"predictor":3,"corrector":1,"guard":1,"commit":1},
            "gpu_fixed_x_scale_bits":x_scale.to_bits(),"gpu_fixed_x_scale":x_scale,
            "gpu_effective_x_scale":effective_scale,
            "gpu_grid_y":y[stage],"gpu_grid_y_minus_frozen":y[stage]-original.y_before,
            "original_frozen_latitude_deg":GRID.ylat0 + GRID.dy * original.y_before,
            "oracle_dx":oracle_dx,"gpu_dx":gpu_dx,"absolute_error":(gpu_dx-oracle_dx).abs(),"limit":TOLERANCE,
            "state":if (gpu_dx-oracle_dx).abs() <= TOLERANCE {"PASS"} else {"FAIL"},
            "scale_only_signed_error":scale_effect,"remaining_signed_error":gpu_dx-oracle_dx-scale_effect,
            "combined_gpu_dx":x[2]-x[0],"combined_original_dx":step.final_position.xlon-step.current.xlon,
        })
    });
    (adapter, rows)
}

async fn replay_all(
    scaling: ForwardXDisplacementScaling,
    adapter: &mut Option<GpuAdapterEvidence>,
) -> Vec<Value> {
    let (steps, calls) = oracle_inputs(frozen_displacement());
    let mut rows = Vec::new();
    for (index, step) in steps.iter().enumerate() {
        let (device, pair) =
            replay_step(index, step, &calls[index * 2..index * 2 + 2], scaling).await;
        assert!(adapter.as_ref().is_none_or(|previous| *previous == device));
        *adapter = Some(device);
        rows.extend(pair);
    }
    rows
}

fn max_error(rows: &[Value], stage: usize) -> f64 {
    rows.iter()
        .skip(stage)
        .step_by(2)
        .map(|row| row["absolute_error"].as_f64().unwrap())
        .fold(0., f64::max)
}

/// The unchanged #284 route must still exceed the budget; bitwise reuse is diagnostic.
fn fixed_scale_control(rows: &[Value], adapter: &GpuAdapterEvidence) -> Value {
    let frozen = frozen_displacement();
    let (_, previous, previous_rows) = retained_fixed_scale(frozen);
    let same_adapter = serde_json::to_value(adapter).unwrap()
        == previous["gpu_execution_evidence"]["execution"]["adapter"];
    let reproduced = rows
        .iter()
        .zip(previous_rows.as_array().unwrap())
        .map(|(row, old)| {
            row["gpu_dx"].as_f64().map(f64::to_bits) == old["gpu_dx"].as_f64().map(f64::to_bits)
        })
        .collect::<Vec<_>>();
    let failing = rows.iter().filter(|row| row["state"] == "FAIL").count();
    assert!(
        failing > 0,
        "fixed-scale control no longer reproduces the #284 divergence"
    );
    let owner = frozen.reference.select("284", "325");
    let mut control = json!({"x_scaling":"fixed_run_scale","rows":rows,
        "max_absolute_error_grid_intervals":{"predictor":max_error(rows, 0),"corrector":max_error(rows, 1)},
        "failing_increments":failing,"state":"FAIL"});
    control[format!("same_adapter_as_{owner}")] = json!(same_adapter);
    control[format!("reproduces_{owner}_bitwise")] = json!(reproduced.iter().all(|equal| *equal));
    control[format!("gpu_dx_bitwise_equal_to_{owner}")] = json!(reproduced);
    control
}

async fn compare(report: &mut Value) -> GpuCalculationEvidence {
    let mut adapter = None;
    let rows = replay_all(
        ForwardXDisplacementScaling::StageLocalLatitude,
        &mut adapter,
    )
    .await;
    let control = replay_all(ForwardXDisplacementScaling::FixedRunScale, &mut adapter).await;
    report["fixed_scale_control"] =
        fixed_scale_control(&control, adapter.as_ref().expect("replayed adapter"));
    let oracle: Vec<_> = rows
        .iter()
        .map(|row| row["oracle_dx"].as_f64().unwrap())
        .collect();
    let gpu: Vec<_> = rows
        .iter()
        .map(|row| row["gpu_dx"].as_f64().unwrap())
        .collect();
    let comparison =
        compare_finite_values(&oracle, &gpu, ComparisonPolicy::new(TOLERANCE, 0.).unwrap())
            .unwrap();
    report["max_absolute_error_grid_intervals"] =
        json!({"predictor":max_error(&rows, 0), "corrector":max_error(&rows, 1)});
    report["first_failing_stage"] = rows.iter().find(|row| row["state"] == "FAIL").map_or(
        Value::Null,
        |row| json!({"stage":row["original"]["stage"],"itime":row["original"]["itime"]}),
    );
    report["output_sha256"] = json!(sha256_hex(&serde_json::to_vec(&rows).unwrap()));
    report["rows"] = json!(rows);
    let frozen = frozen_displacement();
    let observation: Value = serde_json::from_slice(frozen.observation_provenance).unwrap();
    let shaders = SHADERS.map(|(name, bytes)| (name, sha256_hex(bytes)));
    report["shader_hashes"] = json!(shaders);
    GpuCalculationEvidence {
        schema: crate::gpu::GpuEvidenceSchema::default(),
        case_id: frozen.reference.case_id().into(),
        candidate: GpuCandidateEvidence {
            implementation_id: "resident-petterssen-stage-local-latitude-x-displacement".into(),
            revision: report["candidate_revision"].as_str().unwrap().into(),
            shader_sha256: sha256_hex(&serde_json::to_vec(&shaders).unwrap()),
            input_sha256: sha256_hex(&serde_json::to_vec(&report["inputs"]).unwrap()),
        },
        execution: GpuExecutionEvidence {
            status: GpuExecutionStatus::Passed,
            calculation_path: GpuCalculationPath::WgslDevice,
            adapter,
            failure: None,
            skip_reason: None,
        },
        oracle: Some(PinnedOracleEvidence {
            implementation_id: format!(
                "{} advance_mod::update_xy",
                frozen.reference.release_label()
            ),
            revision: frozen.reference.pinned_commit(),
            executable_sha256: observation["executable_sha256"].as_str().unwrap().into(),
            output_sha256: OBSERVATIONS_SHA256.into(),
        }),
        comparison,
    }
}

#[test]
fn test_m1_retained_fixed_scale_evidence_binds_each_release() {
    for (frozen, case_id) in [
        (&DISPLACEMENT_11_1, "M1-ERA5-DET-277"),
        (&DISPLACEMENT_11_2, "M1-ERA5-DET-320"),
    ] {
        assert_eq!(frozen.reference.case_id(), case_id);
        // The hardware gate replays exactly the update_xy observations of its release.
        let observations = frozen.reference.select(
            "fixtures/etex/m1-petterssen-x-v1/update-xy.txt",
            "fixtures/etex/m1-reference-11.2-v1/petterssen-x/update-xy.txt",
        );
        let root = Path::new(env!("CARGO_MANIFEST_DIR"));
        assert_eq!(
            fs::read(root.join(observations)).unwrap(),
            frozen.observations
        );
        let (bytes, report, rows) = retained_fixed_scale(frozen);
        let evidence = &report["gpu_execution_evidence"];
        assert_eq!(
            evidence["execution"]["adapter"]["adapter_class"],
            "hardware_gpu"
        );
        assert_eq!(rows.as_array().unwrap().len(), 8);
        assert!(!bytes.is_empty());
    }
}

#[test]
fn test_m1_frozen_petterssen_x_displacement() {
    use std::{
        io::Write,
        panic::{catch_unwind, AssertUnwindSafe},
    };
    let mut file = fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(std::env::var_os("FLEXPART_286_REPORT").expect("set FLEXPART_286_REPORT"))
        .unwrap();
    let revision = std::process::Command::new("git")
        .args(["rev-parse", "HEAD"])
        .output()
        .unwrap();
    assert!(revision.status.success());
    let frozen = frozen_displacement();
    let mut report = json!({
        "schema":{"id":"flexpart-gpu.m1-petterssen-x","version":2},
        "x_scaling":"stage_local_latitude",
        "candidate_revision":String::from_utf8(revision.stdout).unwrap().trim(),
        "candidate_executable_sha256":sha256_hex(&fs::read(std::env::current_exe().unwrap()).unwrap()),
        "replay_test_sha256":sha256_hex(include_bytes!("petterssen_x_hardware.rs")),
        "inputs":{"frozen_fixture_validator_sha256":sha256_hex(include_bytes!("petterssen_x_tests.rs")),"case_sha256":sha256_hex(frozen.case),"trace_sha256":sha256_hex(frozen.trace),"trace_manifest_sha256":sha256_hex(frozen.trace_manifest),
            "oracle_manifest_sha256":sha256_hex(frozen.oracle_manifest),"observation_provenance_sha256":sha256_hex(frozen.observation_provenance),"observations_sha256":OBSERVATIONS_SHA256,
            "release_lat_deg":RELEASE_LAT,"grid_origin_deg":[GRID.xlon0,GRID.ylat0],
            "grid_spacing_deg":[GRID.dx,GRID.dy],"grid_shape":[GRID.nx,GRID.ny],"dt_s":DT},
        "absolute_tolerance_grid_intervals":TOLERANCE,
    });
    let retained = frozen
        .reference
        .select("fixed_scale_284_report_sha256", "replay_325_report_sha256");
    report["inputs"][retained] = json!(sha256_hex(retained_fixed_scale(frozen).0));
    if let Some(reference_handoff) = frozen.handoff {
        report["inputs"]["reference_version"] = json!(frozen.reference.version());
        report["inputs"]["reference_handoff_sha256"] = json!(sha256_hex(reference_handoff));
    }
    let outcome = catch_unwind(AssertUnwindSafe(|| {
        let evidence = pollster::block_on(compare(&mut report));
        evidence.validate().unwrap();
        evidence
    }));
    let passed = match &outcome {
        Ok(evidence) => {
            report["gpu_execution_evidence"] = json!(evidence);
            let passed = evidence.require_paired_pass().is_ok();
            report["state"] = json!(if passed { "PASS" } else { "FAIL" });
            passed
        }
        Err(error) => {
            report["state"] = json!("BLOCKED");
            report["reason"] = json!(error
                .downcast_ref::<String>()
                .map(String::as_str)
                .or_else(|| error.downcast_ref::<&str>().copied())
                .unwrap_or("replay panic"));
            false
        }
    };
    serde_json::to_writer_pretty(&mut file, &report).unwrap();
    writeln!(file).unwrap();
    if let Err(error) = outcome {
        std::panic::resume_unwind(error);
    }
    assert!(
        passed,
        "frozen X displacement exceeds the preregistered limit; see FLEXPART_286_REPORT"
    );
}
