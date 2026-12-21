//! Opt-in #272 original ERA5 initializer proof, requiring the staged #264 replay.

use flexpart_gpu::gpu::meteorology::{
    CanonicalGpuField, MeteorologyCompositionKernels, MeteorologyHeight, MeteorologySampleRequest,
    MeteorologyTimeSelection,
};
use flexpart_gpu::gpu::{
    evidence::GpuEvidenceSchema, shared_height::*, shared_height_w::*, vertical::sha256_hex, *,
};
use flexpart_gpu::meteorology::{temporal::RequestedSampleTime, vertical::*, *};
use serde_json::{json, Value};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Arc;

#[path = "support/shared_height_attribution.rs"]
mod attribution;

const CASES: [&str; 3] = ["1994102321", "1994102400", "1994102403"];
const NX: usize = 65;
const NY: usize = 41;
const LEVELS: usize = 138;

/// Pinned original whose `verttransform_init` outputs the opt-in run compares.
///
/// #272 recorded the historical FLEXPART 11.1 outputs; #325 replays the same
/// device path against the #320 FLEXPART 11.2 regeneration. The selection only
/// changes the oracle identity and its output lock, never the comparison policy.
struct OracleReference {
    version: &'static str,
    revision: &'static str,
    implementation_id: &'static str,
    output_lock: &'static str,
}

const REFERENCE_11_1: OracleReference = OracleReference {
    version: "11.1",
    revision: "c70586c2b7f5258850705325881c61f557ea9bd8",
    implementation_id: "FLEXPART 11.1 verttransform_init",
    output_lock: include_str!(
        "../fixtures/interpolation/shared-height-initializer-v1/oracle-output.sha256.txt"
    ),
};

const REFERENCE_11_2: OracleReference = OracleReference {
    version: "11.2",
    revision: "d511c8cf8877a7fd1e57c48308706d0930687a62",
    implementation_id: "FLEXPART 11.2 verttransform_init",
    output_lock: include_str!(
        "../fixtures/etex/m1-reference-11.2-v1/initializer/oracle-output.sha256.txt"
    ),
};

/// Explicit reference selection; the historical 11.1 replay stays the default.
fn oracle_reference() -> &'static OracleReference {
    match std::env::var("FLEXPART_272_REFERENCE").as_deref() {
        Err(std::env::VarError::NotPresent) | Ok("11.1") => &REFERENCE_11_1,
        Ok("11.2") => &REFERENCE_11_2,
        other => panic!("unsupported FLEXPART_272_REFERENCE {other:?}; use 11.1 or 11.2"),
    }
}

fn env_path(name: &str) -> PathBuf {
    std::env::var_os(name)
        .unwrap_or_else(|| panic!("missing {name}"))
        .into()
}

fn read_device<T: bytemuck::Pod>(ctx: &GpuContext, buffer: &wgpu::Buffer, count: usize) -> Vec<T> {
    pollster::block_on(download_buffer_typed(
        ctx,
        buffer,
        count,
        "#272 final validation",
    ))
    .unwrap()
}

fn read_json(path: &Path) -> Value {
    serde_json::from_slice(&fs::read(path).unwrap()).unwrap()
}

fn target_reference(path: &Path) -> ([usize; 2], f32, Vec<f64>) {
    let output = fs::read_to_string(path).unwrap();
    let mut lines = output
        .lines()
        .map(|line| line.split_whitespace().collect::<Vec<_>>());
    let coordinates = lines.next().unwrap();
    assert_eq!(coordinates.len(), 3);
    let xy = [
        coordinates[0].parse().unwrap(),
        coordinates[1].parse().unwrap(),
    ];
    let pressure = coordinates[2].parse().unwrap();
    let heights: Vec<_> = lines
        .enumerate()
        .map(|(i, row)| {
            assert_eq!(row.len(), 2);
            assert_eq!(row[0].parse::<usize>().unwrap(), i + 1);
            row[1].parse().unwrap()
        })
        .collect();
    assert_eq!(heights.len(), LEVELS);
    assert_eq!(heights[0], 0.0);
    (xy, pressure, heights)
}

fn pressure_from_oracle_input(bytes: &[u8]) -> Vec<f32> {
    let offset = (3 + 2 * LEVELS) * size_of::<f32>();
    bytes[offset..offset + NX * NY * size_of::<f32>()]
        .chunks_exact(size_of::<f32>())
        .map(|word| f32::from_le_bytes(word.try_into().unwrap()))
        .collect()
}

fn record_target(
    ctx: &GpuContext,
    target: &SharedHeightTarget,
    pressure: &[f32],
    output: &Path,
) -> Value {
    let (xy, oracle_pressure_pa, expected) = target_reference(output);
    let status = read_device::<u32>(ctx, target.status(), 2);
    assert_eq!(status, [2, (xy[0] + NX * xy[1]) as u32]);
    assert_eq!(pressure[status[1] as usize], oracle_pressure_pa);
    let actual = read_device::<f32>(ctx, target.heights(), LEVELS);
    assert_eq!(actual[0].to_bits(), 0);
    let actual_sha256 = sha256_hex(bytemuck::cast_slice(&actual));
    if let Some(expected_sha256) = &target.identity().height_sha256 {
        assert_eq!(&actual_sha256, expected_sha256);
    }
    let comparison = compare_finite_values(
        &expected,
        &actual.iter().copied().map(f64::from).collect::<Vec<_>>(),
        ComparisonPolicy::new(0.02, 1e-5).unwrap(),
    )
    .unwrap();
    let rows = expected
        .iter()
        .zip(actual)
        .enumerate()
        .map(|(level, (&oracle, gpu))| {
            json!({"level_fortran":level+1,"oracle_m_agl":oracle,"gpu_m_agl":gpu,
               "signed_error_m":f64::from(gpu)-oracle})
        })
        .collect::<Vec<_>>();
    json!({"state":"PASS","status":status,"selected_xy_zero_based":xy,
           "selected_xy_one_based":[xy[0]+1,xy[1]+1],"selected_pressure_pa":oracle_pressure_pa,
           "target_height_sha256":actual_sha256,"target":target.identity(),
           "comparison":comparison,"heights":rows})
}

fn setup_control(ctx: &GpuContext, snapshot: &Snapshot, pressure: Vec<f32>) -> SharedHeightSource {
    let mut snapshot = snapshot.clone();
    snapshot
        .fields
        .iter_mut()
        .find(|f| f.id == FieldId::SurfacePressure)
        .unwrap()
        .values = pressure;
    let geometry = reconstruct_vertical_geometry(&snapshot).unwrap();
    SharedHeightSource::upload(ctx, &snapshot, geometry.runtime_view().unwrap()).unwrap()
}

#[test]
#[ignore = "requires original #264 ERA5 replay, fresh pinned Fortran output and a hardware adapter"]
fn test_shared_height_era5_matches_original_initializer() {
    let oracle = env_path("FLEXPART_272_ORACLE");
    let handoff = env_path("FLEXPART_272_HANDOFF");
    let members = env_path("FLEXPART_272_MEMBERS");
    let report_path = env_path("FLEXPART_272_REPORT");
    assert!(!report_path.exists(), "use a fresh evidence path");
    let oracle_inputs = read_json(&oracle.join("inputs.json"));
    let member_inputs = read_json(&members.join("members.json"));
    let handoff_lock: Value = serde_json::from_str(include_str!(
        "../fixtures/etex/eta-w-handoff-v1/handoff-manifest.json"
    ))
    .unwrap();
    assert_eq!(oracle_inputs["source"], handoff_lock["cases"][CASES[0]]);
    let reference = oracle_reference();
    for line in reference.output_lock.lines() {
        let (expected, name) = line.split_once("  ").unwrap();
        assert_eq!(sha256_hex(&fs::read(oracle.join(name)).unwrap()), expected);
    }
    let snapshots = CASES.map(|case| {
        let bytes = fs::read(members.join(format!("{case}.json"))).unwrap();
        assert_eq!(
            sha256_hex(&bytes),
            member_inputs[case]["candidate_snapshot_sha256"]
        );
        let snapshot: Snapshot = serde_json::from_slice(&bytes).unwrap();
        let original = fs::read(handoff.join(case).join("snapshot.json")).unwrap();
        assert_eq!(
            sha256_hex(&original),
            handoff_lock["cases"][case]["snapshot_sha256"],
            "#264 source receipt for {case}"
        );
        let original: Snapshot = serde_json::from_slice(&original).unwrap();
        let mut geometry_snapshot = snapshot.clone();
        geometry_snapshot.fields.retain(|field| {
            !matches!(
                field.id,
                FieldId::WindU | FieldId::WindV | FieldId::WindU10m | FieldId::WindV10m
            )
        });
        assert!(
            geometry_snapshot == original,
            "staged geometry or time differs from the original #264 snapshot for {case}"
        );
        assert_eq!(
            (snapshot.horizontal_grid.nx, snapshot.horizontal_grid.ny),
            (NX, NY)
        );
        assert_eq!(snapshot.vertical_coordinate.level_values.len(), LEVELS - 1);
        snapshot
    });
    let geometries = std::array::from_fn::<_, 3, _>(|i| {
        let case = CASES[i];
        let bytes = fs::read(handoff.join(case).join("motion.json")).unwrap();
        assert_eq!(
            sha256_hex(&bytes),
            handoff_lock["cases"][case]["motion_sha256"]
        );
        reconstruct_vertical_geometry_with_motion(
            &snapshots[i],
            &serde_json::from_slice(&bytes).unwrap(),
        )
        .unwrap()
    });
    let views = geometries
        .each_ref()
        .map(|geometry| geometry.runtime_view().unwrap());
    let ctx = pollster::block_on(GpuContext::new()).expect("hardware device required");
    assert!(
        !ctx.is_software_adapter(),
        "#272 requires a hardware adapter"
    );
    let uv_preparer = pollster::block_on(SharedHeightPreparer::new(&ctx)).unwrap();
    let w_preparer = pollster::block_on(SharedHeightWPreparer::new(&ctx)).unwrap();
    let sources = std::array::from_fn::<_, 3, _>(|i| {
        SharedHeightSource::upload(&ctx, &snapshots[i], views[i]).unwrap()
    });
    assert!(SharedHeightSource::upload(&ctx, &snapshots[1], views[0]).is_err());
    eprintln!("#272 uploaded three source-bound analyses");
    let controls = ["era5", "ordering", "first", "no_match"].map(|name| {
        let bytes = fs::read(oracle.join(format!("{name}.input"))).unwrap();
        assert_eq!(sha256_hex(&bytes), oracle_inputs["inputs"][name]["sha256"]);
        let pressure = pressure_from_oracle_input(&bytes);
        assert_eq!(
            sha256_hex(bytemuck::cast_slice(&pressure)),
            oracle_inputs["inputs"][name]["pressure_sha256"]
        );
        (name, pressure)
    });
    assert_eq!(
        controls[0].1,
        snapshots[0]
            .fields
            .iter()
            .find(|f| f.id == FieldId::SurfacePressure)
            .unwrap()
            .values
    );
    let kernels = MeteorologyCompositionKernels::new(&ctx).unwrap();
    for filter in [
        wgpu::ErrorFilter::OutOfMemory,
        wgpu::ErrorFilter::Internal,
        wgpu::ErrorFilter::Validation,
    ] {
        ctx.device.push_error_scope(filter);
    }
    let mut encoder = ctx.device.create_command_encoder(&Default::default());
    let mode = SharedHeightInitialization::RegionalMother;
    let target = uv_preparer
        .initialize(&ctx, &sources[0], mode, &mut encoder)
        .unwrap();
    let prepared = sources
        .each_ref()
        .map(|s| Arc::new(uv_preparer.prepare(&ctx, s, &target, &mut encoder).unwrap()));
    let w_sources = std::array::from_fn::<_, 3, _>(|i| {
        SharedHeightWSource::upload(&ctx, &snapshots[i], views[i], Arc::clone(&prepared[i]))
            .unwrap()
    });
    let w = w_sources
        .each_ref()
        .map(|s| Arc::new(w_preparer.prepare(&ctx, s, &mut encoder).unwrap()));
    let mut queries = Vec::new();
    for i in 0..2 {
        let members = [&snapshots[i], &snapshots[i + 1]];
        let fields = CanonicalGpuField::from_shared_height_vector(
            &ctx,
            &members,
            &views[i..=i + 1],
            &prepared[i..=i + 1],
            &w[i..=i + 1],
        )
        .unwrap();
        let lower = &sources[i].identity().time;
        let upper = &sources[i + 1].identity().time;
        assert_ne!(lower, upper);
        let epoch = lower
            .valid_time_epoch_seconds
            .midpoint(upper.valid_time_epoch_seconds);
        for field in &fields {
            let mut query = field
                .prepare_sample(
                    &ctx,
                    MeteorologySampleRequest {
                        xt: 44.25,
                        yt: 0.5,
                        height: Some(MeteorologyHeight {
                            meters: 500.0,
                            reference: VerticalReference::AboveGroundLevel,
                        }),
                        time: MeteorologyTimeSelection::Instantaneous(RequestedSampleTime::new(
                            lower.calendar,
                            epoch,
                        )),
                    },
                )
                .unwrap();
            let encoded = query.encode(&ctx, &kernels, &mut encoder).unwrap();
            let result = ctx.device.create_buffer(&wgpu::BufferDescriptor {
                label: Some("#272 canonical query final output"),
                size: 4,
                usage: wgpu::BufferUsages::COPY_SRC | wgpu::BufferUsages::COPY_DST,
                mapped_at_creation: false,
            });
            encoder.copy_buffer_to_buffer(encoded.values, 0, &result, 0, 4);
            queries.push((
                result,
                encoded.status.unwrap().clone(),
                serde_json::to_value(encoded.metadata).unwrap(),
            ));
        }
    }
    let middle_reupload = SharedHeightSource::upload(&ctx, &snapshots[1], views[1]).unwrap();
    prepared[1]
        .require_reuse(&ctx, &middle_reupload, &target)
        .unwrap();
    w[1].require_reuse(&ctx, &w_sources[1]).unwrap();
    assert!(prepared[0]
        .require_reuse(&ctx, &middle_reupload, &target)
        .is_err());
    let other_targets = controls[1..]
        .iter()
        .map(|(_, pressure)| {
            let source = setup_control(&ctx, &snapshots[0], pressure.clone());
            uv_preparer
                .initialize(&ctx, &source, mode, &mut encoder)
                .unwrap()
        })
        .collect::<Vec<_>>();
    assert!(prepared[1]
        .require_reuse(&ctx, &middle_reupload, &other_targets[0])
        .is_err());
    eprintln!("#272 submitting initializer, preparation, queries and controls");
    ctx.queue.submit(Some(encoder.finish()));
    for _ in 0..3 {
        assert!(pollster::block_on(ctx.device.pop_error_scope()).is_none());
    }
    let mut results = serde_json::Map::new();
    for ((name, pressure), target) in controls
        .iter()
        .zip(std::iter::once(&target).chain(&other_targets))
    {
        let output = oracle.join(format!("{name}.output"));
        let row = if *name == "no_match" {
            let status = read_device::<u32>(&ctx, target.status(), 2);
            assert_eq!(status, [3, u32::MAX]);
            json!({"state":"BLOCKED","status":status,"original_fallback_zero_based":target_reference(&output).0})
        } else {
            record_target(&ctx, target, pressure, &output)
        };
        results.insert((*name).into(), row);
    }
    if let Some(path) = std::env::var_os("FLEXPART_311_CANDIDATE") {
        attribution::write_candidate(
            Path::new(&path),
            &ctx,
            &snapshots[0],
            views[0],
            &sources[0],
            &target,
            &prepared,
            &oracle,
        );
    }

    let member_statuses = prepared
        .iter()
        .zip(&w)
        .map(|(uv, w)| {
            let uvs = read_device::<u32>(&ctx, uv.status(), NX * NY);
            let ws = read_device::<u32>(&ctx, w.status(), NX * NY);
            assert!(uvs.iter().all(|&s| s == 2));
            let failures: Vec<_> = ws
                .iter()
                .enumerate()
                .filter(|(_, s)| **s != 2)
                .take(12)
                .collect();
            assert!(failures.is_empty(), "W preparation rejected: {failures:?}");
            json!({"uv_completed_columns":uvs.len(),"w_completed_columns":ws.len(),
               "target_identity_sha256":uv.target().identity().identity_sha256})
        })
        .collect::<Vec<_>>();
    let sampled = queries
        .iter()
        .map(|(result, status, metadata)| {
            let status = read_device::<u32>(&ctx, status, 2);
            assert_eq!(status, [0, 2]);
            let value = read_device::<f32>(&ctx, result, 1)[0];
            assert!(value.is_finite());
            json!({"status":status,"value_m_s":value,"metadata":metadata})
        })
        .collect::<Vec<_>>();
    let run_hashes = fs::read_to_string(oracle.join("run.sha256")).unwrap();
    let executable = fs::read(oracle.join("shared-height-initializer-oracle")).unwrap();
    let executable_sha256 = sha256_hex(&executable);
    assert!(run_hashes.contains(&executable_sha256));
    let output_sha256 = sha256_hex(&fs::read(oracle.join("era5.output")).unwrap());
    assert!(run_hashes.contains(&output_sha256));
    let evidence = GpuCalculationEvidence {
        schema: GpuEvidenceSchema::default(),
        case_id: "ERA5-SHARED-HEIGHT-INITIALIZER-272".into(),
        candidate: GpuCandidateEvidence {
            implementation_id: "shared_height_uv_initializer".into(),
            revision: std::process::Command::new("git")
                .args(["rev-parse", "HEAD"])
                .output()
                .map(|o| String::from_utf8(o.stdout).unwrap().trim().into())
                .unwrap(),
            shader_sha256: sha256_hex(SHARED_HEIGHT_SHADER.as_bytes()),
            input_sha256: sources[0].identity().input_sha256.clone(),
        },
        execution: GpuExecutionEvidence {
            status: GpuExecutionStatus::Passed,
            calculation_path: GpuCalculationPath::WgslDevice,
            adapter: Some(GpuAdapterEvidence::from_context(&ctx)),
            failure: None,
            skip_reason: None,
        },
        oracle: Some(PinnedOracleEvidence {
            implementation_id: reference.implementation_id.into(),
            revision: reference.revision.into(),
            executable_sha256,
            output_sha256,
        }),
        comparison: serde_json::from_value(results["era5"]["comparison"].clone()).unwrap(),
    };
    evidence.require_paired_pass().unwrap();
    for name in ["ordering", "first"] {
        let comparison: ComparisonEvidence =
            serde_json::from_value(results[name]["comparison"].clone()).unwrap();
        assert_eq!(comparison.verdict, NumericalVerdict::Passed, "{name}");
    }
    let adapter = &evidence.execution.adapter.as_ref().unwrap();
    eprintln!(
        "#272 compared {} levels on {} with maximum absolute error {:?} m",
        LEVELS, adapter.name, evidence.comparison.max_absolute_error
    );
    let report = json!({"state":"PASS","oracle_reference_version":reference.version,
        "gpu_evidence":evidence,"cases":results,"original_inputs":oracle_inputs,
        "fortran_artifacts_sha256":run_hashes,"member_inputs":member_inputs,"member_statuses":member_statuses,
        "sources":sources.each_ref().map(SharedHeightSource::identity),"canonical_queries":sampled,
        "one_encoder_one_submission":true,"adjacent_bracket_reuse_checked":true,
        "negative_controls":{"foreign_source_geometry":"PASS","stale_target_reuse":"PASS","wrong_time_reuse":"PASS"}});
    fs::write(report_path, serde_json::to_vec_pretty(&report).unwrap()).unwrap();
}
