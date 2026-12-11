//! Fixed-wind replay of the four independent #284 regional X steps.

use super::{bracket, gas_settling, runtime, sources, *};
use crate::{
    config::ReleaseConfig,
    gpu::{
        advection_resident::TEST_FIXED_WINDS, compare_finite_values, vertical::sha256_hex,
        ComparisonPolicy, GpuAdapterClass, GpuCalculationEvidence, GpuCalculationPath,
        GpuCandidateEvidence, GpuExecutionEvidence, GpuExecutionStatus, PinnedOracleEvidence,
    },
    physics::VelocityToGridScale,
    simulation::ForwardTimeLoopMode,
};
use serde::Deserialize;
use serde_json::Value;
use std::{fs, path::Path};

const REVISION: &str = "c70586c2b7f5258850705325881c61f557ea9bd8";
const TOLERANCE: f64 = 3e-6;
const DT: i64 = 900;
const START_EPOCH: i64 = 782_955_000;
const RELEASE_LAT: f64 = 48.058;
const GRID: GridDomain = GridDomain {
    xlon0: -8.,
    ylat0: 43.,
    dx: 0.25,
    dy: 0.25,
    nx: 65,
    ny: 41,
};
const TIMESTAMPS: [&str; 5] = [
    "19941023233000",
    "19941023234500",
    "19941024000000",
    "19941024001500",
    "19941024003000",
];
const TRACE: &[u8] = include_bytes!("../../../fixtures/etex/m1-wind-decision-v1/frozen-trace.txt");
const TRACE_MANIFEST: &[u8] =
    include_bytes!("../../../fixtures/etex/m1-wind-decision-v1/run-manifest.json");
const CASE: &[u8] = include_bytes!("../../../fixtures/corpus/cases/M1-ERA5-DET-277.json");
const ORACLE_MANIFEST: &[u8] =
    include_bytes!("../../../fixtures/etex/m1-petterssen-x-v1/run-manifest.json");
const OBSERVATIONS: &[u8] =
    include_bytes!("../../../fixtures/etex/m1-petterssen-x-v1/update-xy.txt");
const OBSERVATION_PROVENANCE: &[u8] =
    include_bytes!("../../../fixtures/etex/m1-petterssen-x-v1/observation-provenance.json");
const OBSERVATIONS_SHA256: &str =
    "3cb969ee7feda5247076268e621fa4cdc1353c0ea086ac91404ee3b847af81ee";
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

#[derive(Clone, Copy, Deserialize)]
struct Position {
    xlon: f64,
    ylat: f64,
    z: f64,
}

#[derive(Clone, Deserialize, serde::Serialize)]
struct OriginalCall {
    stage: String,
    itime: i64,
    ipart: u32,
    dt_s: i64,
    x_before: f64,
    x_after: f64,
    y_before: f64,
    latitude_operand_radians: f32,
    xchange_m: f32,
    dxconst: f32,
    cosfact: f32,
}

struct FrozenStep {
    current: Position,
    predictor: Position,
    final_position: Position,
    winds: [f32; 6],
}

fn require_hash(bytes: &[u8], expected: &str) -> Result<(), &'static str> {
    (sha256_hex(bytes) == expected)
        .then_some(())
        .ok_or("input SHA-256 mismatch")
}

fn verified_trace() -> Vec<FrozenStep> {
    for manifest in [TRACE_MANIFEST, ORACLE_MANIFEST] {
        let manifest: Value = serde_json::from_slice(manifest).unwrap();
        assert_eq!(manifest["oracle"]["pinned_commit"], REVISION);
        assert_eq!(manifest["oracle"]["worktree_dirty"], false);
        assert_eq!(manifest["cases"][0]["case_id"], "M1-ERA5-DET-277");
        require_hash(
            CASE,
            manifest["cases"][0]["case_manifest_sha256"]
                .as_str()
                .unwrap(),
        )
        .unwrap();
        let trace = manifest["executions"]
            .as_array()
            .unwrap()
            .iter()
            .find(|row| row["realization"]["mode"] == "trace")
            .unwrap();
        assert_eq!(trace["role"], "oracle");
        assert_eq!(trace["attribution"], "VERIFIED");
        assert_eq!(
            trace["oracle_executable_sha256"],
            manifest["oracle"]["executable_sha256"]
        );
        require_hash(
            TRACE,
            trace["outputs_sha256"]["frozen-trace.txt"]
                .as_str()
                .unwrap(),
        )
        .unwrap();
    }
    let rows: Vec<Value> = std::str::from_utf8(TRACE)
        .unwrap()
        .lines()
        .map(|line| serde_json::from_str::<Value>(line).unwrap())
        .filter(|row| {
            row["ipart"] == 1
                && matches!(
                    row["stage"].as_str(),
                    Some("current_pbl" | "endpoint" | "final")
                )
        })
        .collect();
    assert_eq!(rows.len(), 12);
    rows.chunks_exact(3)
        .enumerate()
        .map(|(index, rows)| {
            assert_eq!(
                rows.iter()
                    .map(|row| row["stage"].as_str().unwrap())
                    .collect::<Vec<_>>(),
                ["current_pbl", "endpoint", "final"]
            );
            let itime = index as i64 * DT;
            assert!(rows.iter().all(|row| row["itime"] == itime));
            assert_eq!(rows[1]["sample_time_s"], itime + DT);
            assert_eq!(rows[2]["nstop"], false);
            let position =
                |index: usize| serde_json::from_value(rows[index]["position"].clone()).unwrap();
            let current: [f32; 3] =
                serde_json::from_value(rows[0]["applied_wind_m_s"].clone()).unwrap();
            let endpoint: [f32; 3] =
                serde_json::from_value(rows[1]["applied_wind_m_s"].clone()).unwrap();
            FrozenStep {
                current: position(0),
                predictor: position(1),
                final_position: position(2),
                winds: [
                    current[0],
                    current[1],
                    current[2],
                    endpoint[0],
                    endpoint[1],
                    endpoint[2],
                ],
            }
        })
        .collect()
}

fn latitude_operand(grid_y: f64) -> f32 {
    // par_mod.f90:61–62 and advance_mod.f90:792, only for validating the captured operand.
    (grid_y as f32 * GRID.dy as f32 + GRID.ylat0 as f32) * (std::f32::consts::PI / 180.)
}

fn verify_calls(calls: &[OriginalCall], steps: &[FrozenStep]) -> Result<(), &'static str> {
    if steps.len() != 4 || calls.len() != 8 {
        return Err("incomplete oracle observations");
    }
    for (index, (step, pair)) in steps.iter().zip(calls.chunks_exact(2)).enumerate() {
        let u0 = step.winds[0];
        let u1 = step.winds[3];
        for (row, (stage, before, x_after, xchange)) in pair.iter().zip([
            (
                "predictor",
                step.current,
                step.predictor.xlon,
                u0 * DT as f32,
            ),
            (
                "corrector",
                step.predictor,
                step.final_position.xlon,
                ((u1 - u0) * 0.5) * DT as f32,
            ),
        ]) {
            if row.stage != stage
                || row.itime != index as i64 * DT
                || row.ipart != 1
                || row.dt_s != DT
                || row.x_before.to_bits() != before.xlon.to_bits()
                || row.y_before.to_bits() != before.ylat.to_bits()
                || row.x_after.to_bits() != x_after.to_bits()
                || row.xchange_m.to_bits() != xchange.to_bits()
                || row.latitude_operand_radians.to_bits() != latitude_operand(before.ylat).to_bits()
                || !row.cosfact.is_finite()
                || row.cosfact <= 0.
                || !row.dxconst.is_finite()
                || row.dxconst <= 0.
                || (row.x_after - row.x_before).to_bits()
                    != f64::from(row.xchange_m * row.cosfact).to_bits()
            {
                return Err("oracle stage, frozen inputs or update_xy placement disagree");
            }
        }
    }
    Ok(())
}

fn oracle_inputs() -> (Vec<FrozenStep>, Vec<OriginalCall>) {
    let observation: Value = serde_json::from_slice(OBSERVATION_PROVENANCE).unwrap();
    let manifest: Value = serde_json::from_slice(ORACLE_MANIFEST).unwrap();
    assert_eq!(
        observation["schema"],
        json!({"id":"flexpart-gpu.update-xy-observation","version":1})
    );
    assert_eq!(observation["oracle_revision"], REVISION);
    assert_eq!(observation["observation_sha256"], OBSERVATIONS_SHA256);
    assert_eq!(
        observation["executable_sha256"],
        manifest["oracle"]["executable_sha256"]
    );
    for (field, input) in [
        ("source_tree_sha256", "source.sha256"),
        ("toolchain_sha256", "toolchain.txt"),
    ] {
        assert!(observation[field].is_string());
        assert_eq!(observation[field], manifest["artifacts"]["inputs"][input]);
    }
    let steps = verified_trace();
    require_hash(OBSERVATIONS, OBSERVATIONS_SHA256).unwrap();
    let calls: Vec<OriginalCall> = std::str::from_utf8(OBSERVATIONS)
        .unwrap()
        .lines()
        .map(|line| serde_json::from_str(line.strip_prefix("M1_X ").unwrap()).unwrap())
        .collect();
    verify_calls(&calls, &steps).unwrap();
    (steps, calls)
}

#[test]
fn test_m1_x_frozen_input_controls() {
    let (steps, calls) = oracle_inputs();
    assert!(require_hash(b"changed trace", &sha256_hex(TRACE)).is_err());
    assert!(verify_calls(&calls[..7], &steps).is_err());
    let mut broken = calls.clone();
    broken[1] = calls[0].clone();
    assert!(verify_calls(&broken, &steps).is_err());
    broken[1] = calls[1].clone();
    broken[1].latitude_operand_radians = broken[0].latitude_operand_radians;
    assert!(verify_calls(&broken, &steps).is_err());
}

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

async fn replay_step(
    index: usize,
    step: &FrozenStep,
    originals: &[OriginalCall],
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
        let scale_effect =
            f64::from(original.xchange_m) * (f64::from(x_scale) - f64::from(original.cosfact));
        json!({
            "original":original,"frozen_wind_bits":step.winds.map(f32::to_bits),"device_wind_bits":values.iter().map(|wind| wind.to_bits()).collect::<Vec<_>>(),
            "device_queries":queries,"device_final_x_cell_and_fraction":[f64::from(particles[0].cell_x), f64::from(particles[0].pos_x)],
            "device_status_words":status,"advection_dispatches":{"predictor":3,"corrector":1,"guard":1,"commit":1},
            "gpu_fixed_x_scale_bits":x_scale.to_bits(),"gpu_fixed_x_scale":x_scale,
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

async fn compare(report: &mut Value) -> GpuCalculationEvidence {
    let (steps, calls) = oracle_inputs();
    let mut rows = Vec::new();
    let mut adapter = None;
    for (index, step) in steps.iter().enumerate() {
        let (device, pair) = replay_step(index, step, &calls[index * 2..index * 2 + 2]).await;
        assert!(adapter.as_ref().is_none_or(|previous| *previous == device));
        adapter = Some(device);
        rows.extend(pair);
    }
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
    let max_error = |stage| {
        rows.iter()
            .skip(stage)
            .step_by(2)
            .map(|row| row["absolute_error"].as_f64().unwrap())
            .fold(0., f64::max)
    };
    report["max_absolute_error_grid_intervals"] =
        json!({"predictor":max_error(0), "corrector":max_error(1)});
    report["first_failing_stage"] = rows.iter().find(|row| row["state"] == "FAIL").map_or(
        Value::Null,
        |row| json!({"stage":row["original"]["stage"],"itime":row["original"]["itime"]}),
    );
    report["output_sha256"] = json!(sha256_hex(&serde_json::to_vec(&rows).unwrap()));
    report["rows"] = json!(rows);
    let origin: Value = serde_json::from_slice(ORACLE_MANIFEST).unwrap();
    let shaders = SHADERS.map(|(name, bytes)| (name, sha256_hex(bytes)));
    report["shader_hashes"] = json!(shaders);
    GpuCalculationEvidence {
        schema: crate::gpu::GpuEvidenceSchema::default(),
        case_id: "M1-ERA5-DET-277".into(),
        candidate: GpuCandidateEvidence {
            implementation_id: "resident-petterssen-fixed-wind-x-displacement".into(),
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
            implementation_id: "FLEXPART-11.1 advance_mod::update_xy".into(),
            revision: REVISION.into(),
            executable_sha256: origin["oracle"]["executable_sha256"]
                .as_str()
                .unwrap()
                .into(),
            output_sha256: OBSERVATIONS_SHA256.into(),
        }),
        comparison,
    }
}

#[test]
#[ignore = "Explicit hardware scientific gate; requires FLEXPART_284_REPORT"]
fn test_m1_frozen_petterssen_x_displacement() {
    use std::{
        io::Write,
        panic::{catch_unwind, AssertUnwindSafe},
    };
    let mut file = fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(std::env::var_os("FLEXPART_284_REPORT").expect("set FLEXPART_284_REPORT"))
        .unwrap();
    let revision = std::process::Command::new("git")
        .args(["rev-parse", "HEAD"])
        .output()
        .unwrap();
    assert!(revision.status.success());
    let mut report = json!({
        "schema":{"id":"flexpart-gpu.m1-petterssen-x","version":1},
        "candidate_revision":String::from_utf8(revision.stdout).unwrap().trim(),
        "candidate_executable_sha256":sha256_hex(&fs::read(std::env::current_exe().unwrap()).unwrap()),
        "replay_test_sha256":sha256_hex(include_bytes!("petterssen_x_tests.rs")),
        "inputs":{"case_sha256":sha256_hex(CASE),"trace_sha256":sha256_hex(TRACE),"trace_manifest_sha256":sha256_hex(TRACE_MANIFEST),
            "oracle_manifest_sha256":sha256_hex(ORACLE_MANIFEST),"observation_provenance_sha256":sha256_hex(OBSERVATION_PROVENANCE),"observations_sha256":OBSERVATIONS_SHA256,
            "release_lat_deg":RELEASE_LAT,"grid_origin_deg":[GRID.xlon0,GRID.ylat0],
            "grid_spacing_deg":[GRID.dx,GRID.dy],"grid_shape":[GRID.nx,GRID.ny],"dt_s":DT},
        "absolute_tolerance_grid_intervals":TOLERANCE,
    });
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
        "frozen X displacement exceeds the preregistered limit; see FLEXPART_284_REPORT"
    );
}
