//! Hardware replay of the four original-reader-confirmed #264 ERA5 analyses.

use super::*;
use crate::{
    config::ReleaseConfig,
    gpu::{vertical::sha256_hex, GpuAdapterClass},
    io::TimeBoundsBehavior,
    meteorology::temporal::{RequestedSampleTime, TemporalApplication},
    physics::VelocityToGridScale,
    simulation::ForwardTimeLoopMode,
};
use serde_json::Value;
use std::{
    fs,
    path::{Path, PathBuf},
};

const CASES: [&str; 4] = ["1994102321", "1994102400", "1994102403", "1994102406"];
const EPOCHS: [i64; 4] = [782_946_000, 782_956_800, 782_967_600, 782_978_400];
const START: &str = "19941024025900";
const END: &str = "19941024030100";
const DT_SECONDS: i64 = 60;
const CELLS: usize = 65 * 41;
const LEVELS: usize = 138;
const WIND_ABS_M_S: f64 = 1e-6;
const WIND_REL: f64 = 1e-5;
const POSITION_ABS: [f64; 3] = [3e-6, 3e-6, 2e-4];

/// Pinned original whose #270 probe outputs the replay admits and compares.
///
/// #270 recorded FLEXPART 11.1; #325 replays the same production path against
/// the #320 FLEXPART 11.2 regeneration. Only the oracle identity and its output
/// lock change; tolerances and the compared quantities stay as preregistered.
struct ProbeReference {
    revision: &'static str,
    output_lock: &'static str,
}

const PROBE_REFERENCE_11_1: ProbeReference = ProbeReference {
    revision: "c70586c2b7f5258850705325881c61f557ea9bd8",
    output_lock: include_str!("../../../fixtures/etex/petterssen-v1/oracle-outputs.sha256.txt"),
};

const PROBE_REFERENCE_11_2: ProbeReference = ProbeReference {
    revision: "d511c8cf8877a7fd1e57c48308706d0930687a62",
    output_lock: include_str!(
        "../../../fixtures/etex/m1-reference-11.2-v1/petterssen/oracle-outputs.sha256.txt"
    ),
};

/// Explicit `FLEXPART_270_REFERENCE` selection; the historical 11.1 replay is the default.
fn probe_reference() -> &'static ProbeReference {
    match std::env::var("FLEXPART_270_REFERENCE").as_deref() {
        Err(std::env::VarError::NotPresent) | Ok("11.1") => &PROBE_REFERENCE_11_1,
        Ok("11.2") => &PROBE_REFERENCE_11_2,
        other => panic!("unsupported FLEXPART_270_REFERENCE {other:?}; use 11.1 or 11.2"),
    }
}

fn replay_dir(name: &str) -> PathBuf {
    std::env::var_os(name)
        .unwrap_or_else(|| panic!("missing {name}"))
        .into()
}

fn verified_bytes(path: &Path, expected: &str) -> Vec<u8> {
    let bytes = fs::read(path).unwrap_or_else(|error| panic!("{}: {error}", path.display()));
    assert_eq!(
        sha256_hex(&bytes),
        expected,
        "source checksum for {}",
        path.display()
    );
    bytes
}

fn read_member(
    handoff: &Path,
    staging: &Path,
    oracle: &Path,
    inputs: &Value,
    locked: &Value,
    i: usize,
) -> (Snapshot, VerticalTransformResult) {
    let case = CASES[i];
    let path = staging.join(format!("{case}.json"));
    let bytes = verified_bytes(
        &path,
        inputs[case]["candidate_snapshot_sha256"].as_str().unwrap(),
    );
    let snapshot: Snapshot = serde_json::from_slice(&bytes).unwrap();
    let original = verified_bytes(
        &handoff.join(case).join("snapshot.json"),
        locked[case]["snapshot_sha256"].as_str().unwrap(),
    );
    let mut geometry = snapshot.clone();
    geometry.fields.retain(|field| {
        !matches!(
            field.id,
            FieldId::WindU | FieldId::WindV | FieldId::WindU10m | FieldId::WindV10m
        )
    });
    assert!(
        geometry == serde_json::from_slice::<Snapshot>(&original).unwrap(),
        "changed #264 geometry or pressure for {case}"
    );
    let grid = &snapshot.horizontal_grid;
    assert_eq!(
        (
            grid.nx,
            grid.ny,
            grid.xlon0_deg,
            grid.ylat0_deg,
            grid.dx_deg,
            grid.dy_deg
        ),
        (65, 41, -8., 43., 0.25, 0.25)
    );
    assert_eq!(snapshot.vertical_coordinate.level_values.len(), LEVELS - 1);

    // Independent reader output contains 10 m at slot 1 and model winds bottom-up.
    let native = fs::read(oracle.join(format!("{case}.uv.f32"))).unwrap();
    assert_eq!(native.len(), 2 * CELLS * LEVELS * size_of::<f32>());
    for (component, (surface_id, model_id)) in [
        (FieldId::WindU10m, FieldId::WindU),
        (FieldId::WindV10m, FieldId::WindV),
    ]
    .into_iter()
    .enumerate()
    {
        let surface = snapshot.fields.iter().find(|f| f.id == surface_id).unwrap();
        let model = snapshot.fields.iter().find(|f| f.id == model_id).unwrap();
        for field in [surface, model] {
            assert_eq!(field.time.valid_time_epoch_seconds, EPOCHS[i]);
        }
        let offset = component * CELLS * LEVELS * size_of::<f32>();
        let surface_end = offset + CELLS * size_of::<f32>();
        assert_eq!(
            bytemuck::cast_slice::<_, u8>(&surface.values),
            &native[offset..surface_end]
        );
        for (level, values) in model.values.chunks_exact(CELLS).rev().enumerate() {
            let begin = surface_end + level * CELLS * size_of::<f32>();
            assert_eq!(
                bytemuck::cast_slice::<_, u8>(values),
                &native[begin..begin + CELLS * size_of::<f32>()],
                "{case} {model_id:?} level {level}"
            );
        }
        assert_eq!(model.values.len(), CELLS * (LEVELS - 1));
    }
    let motion = verified_bytes(
        &handoff.join(case).join("motion.json"),
        locked[case]["motion_sha256"].as_str().unwrap(),
    );
    let geometry = reconstruct_vertical_geometry_with_motion(
        &snapshot,
        &serde_json::from_slice(&motion).unwrap(),
    )
    .unwrap();
    assert_eq!(geometry.runtime_view().unwrap().dimensions(), (65, 41, 137));
    (snapshot, geometry)
}

async fn readback<T: bytemuck::Pod>(
    ctx: &GpuContext,
    buffer: &wgpu::Buffer,
    count: usize,
) -> Vec<T> {
    crate::gpu::download_buffer_typed(ctx, buffer, count, "#270 final validation")
        .await
        .unwrap()
}

fn assert_wind(oracle: &[f64], actual: &[f32]) {
    assert_eq!(oracle.len(), actual.len());
    for (&expected, &sample) in oracle.iter().zip(actual) {
        let sample = f64::from(sample);
        assert!(
            sample.is_finite()
                && (sample - expected).abs()
                    <= WIND_ABS_M_S + WIND_REL * sample.abs().max(expected.abs()),
            "wind {sample:.12} m/s versus oracle {expected:.12} m/s"
        );
    }
}

fn assert_position(oracle: &[f64], actual: [f64; 3]) {
    assert_eq!(oracle.len(), 3);
    for ((&expected, value), bound) in oracle.iter().zip(actual).zip(POSITION_ABS) {
        assert!(
            (value - expected).abs() <= bound,
            "position {actual:?} versus {oracle:?}"
        );
    }
}

async fn boundary_sample(
    ctx: &GpuContext,
    fields: &[CanonicalGpuField<'_>; 3],
    time: RequestedSampleTime,
) -> Vec<f32> {
    let kernels = MeteorologyCompositionKernels::new(ctx).unwrap();
    let request = MeteorologySampleRequest {
        xt: 0.0,
        yt: 20.5,
        height: Some(MeteorologyHeight {
            meters: 0.0,
            reference: crate::meteorology::VerticalReference::AboveGroundLevel,
        }),
        time: MeteorologyTimeSelection::Instantaneous(time),
    };
    let mut requests = fields
        .each_ref()
        .map(|field| field.prepare_sample(ctx, request).unwrap());
    let mut encoder = ctx.device.create_command_encoder(&Default::default());
    let outputs = requests
        .each_mut()
        .map(|query| query.encode(ctx, &kernels, &mut encoder).unwrap());
    ctx.queue.submit(Some(encoder.finish()));
    let mut values = Vec::new();
    for output in outputs {
        assert_eq!(
            readback::<u32>(ctx, output.status.unwrap(), 2).await,
            [0, 2]
        );
        values.push(readback::<f32>(ctx, output.values, 1).await[0]);
    }
    values
}

fn shaders() -> BTreeMap<&'static str, String> {
    macro_rules! hash_shaders {
        ($($name:literal),+ $(,)?) => {
            [$(
                ($name, sha256_hex(include_bytes!(concat!("../../shaders/", $name, ".wgsl"))))
            ),+].into_iter().collect()
        };
    }
    hash_shaders!(
        "shared_height_uv",
        "shared_height_w_remap",
        "interior_w_slope",
        "shared_height_query_status",
        "resident_status_reset",
        "particle_query",
        "resident_query_adapter",
        "resident_sample_status",
        "horizontal_interpolation",
        "vertical_sample",
        "temporal_interpolation",
        "advection_predictor_query",
        "advection_corrector",
        "advection_step_guard",
        "advection_step_commit",
        "forward_mass_ledger",
        "forward_mass_commit",
    )
}

async fn run(stages: &mut Value) -> Value {
    let handoff = replay_dir("FLEXPART_270_HANDOFF");
    let staging = replay_dir("FLEXPART_270_MEMBERS");
    let oracle = replay_dir("FLEXPART_270_ORACLE");
    let handoff_lock =
        include_bytes!("../../../fixtures/etex/eta-w-handoff-v1/handoff-manifest.json");
    let lock: Value = serde_json::from_slice(handoff_lock).unwrap();
    assert_eq!(
        lock["pressure_representation"],
        "same_fort15_parameter_134_pa"
    );
    let member_manifest = fs::read(staging.join("members.json")).unwrap();
    let inputs: Value = serde_json::from_slice(&member_manifest).unwrap();
    let reader_bytes = include_bytes!("../../../fixtures/etex/reader-envelope-v1/comparison.json");
    let reader: Value = serde_json::from_slice(reader_bytes).unwrap();
    assert_eq!(reader["state"], "PASS");
    for case in CASES {
        for name in [
            "fort.15",
            "complete.grib",
            "complete.float32",
            "surface.grib",
            &format!("flux{case}"),
        ] {
            assert_eq!(
                inputs[case]["sources_sha256"][name],
                reader["cases"][case]["sha256"][name]
            );
            assert!(inputs[case]["sources_sha256"][name].is_string());
        }
    }
    let probe = probe_reference();
    let mut oracle_hashes = BTreeMap::new();
    for row in probe.output_lock.lines() {
        let (hash, name) = row.split_once("  ").unwrap();
        verified_bytes(&oracle.join(name), hash);
        oracle_hashes.insert(name, hash);
    }
    let reference = fs::read_to_string(oracle.join("oracle.txt")).unwrap();
    let rows: Vec<Vec<f64>> = reference
        .lines()
        .map(|line| {
            line.split_whitespace()
                .map(|word| word.parse::<f64>().unwrap())
                .collect()
        })
        .collect();
    assert_eq!(
        rows.iter().map(Vec::len).collect::<Vec<_>>(),
        [LEVELS, 12, 3, 12, 3, 3]
    );
    let members = std::array::from_fn::<_, 4, _>(|i| {
        read_member(&handoff, &staging, &oracle, &inputs, &lock["cases"], i)
    });
    stages["source_and_oracle_admission"] = json!("PASS");

    let mut transport = gas_settling(1);
    transport.species[0].particle_density_kg_m3 = None;
    let species = transport.species.clone();
    let release = format!("ID=etex,START={START},END={START},LON_MIN=-1.875,LON_MAX=-1.875,LAT_MIN=48.125,LAT_MAX=48.125,Z1=100,Z2=100,VERTICAL_REF=agl,PARTICLES=1,MASS_SPECIES='1'");
    let release_config = ReleaseConfig::parse_many(&release, Path::new("etex/RELEASES")).unwrap();
    let releases = ReleaseConfig::normalize_forward_mass(&release_config, &species).unwrap();
    let grid = GridDomain {
        xlon0: -8.,
        ylat0: 43.,
        dx: 0.25,
        dy: 0.25,
        nx: 65,
        ny: 41,
    };
    // FLEXPART regional scale (windfields_mod.f90:630; par_mod.f90:61).
    // For this bounded case use the release latitude for the run-owned x scale.
    let y_scale = 1.0 / (6_371_000.0_f64 * 0.25_f64.to_radians());
    let x_scale = y_scale / 48.125_f64.to_radians().cos();
    let config = ForwardTimeLoopConfig {
        transport_settling: Some(transport),
        start_timestamp: START.into(),
        end_timestamp: END.into(),
        timestep_seconds: DT_SECONDS,
        time_bounds_behavior: TimeBoundsBehavior::Strict,
        velocity_to_grid_scale: VelocityToGridScale {
            x_grid_per_meter: x_scale as f32,
            y_grid_per_meter: y_scale as f32,
            ..VelocityToGridScale::IDENTITY
        },
        sync_particle_store_each_step: false,
        collect_deposition_probabilities_each_step: false,
        ..Default::default()
    };
    let mut driver = ForwardTimeLoopDriver::new_with_mode(
        config.clone(),
        &releases,
        &species,
        grid,
        1,
        ForwardTimeLoopMode::DeterministicAdvectionOnly,
    )
    .await
    .unwrap();
    let ctx = driver.meteorology_context();
    let adapter = GpuAdapterEvidence::from_context(ctx);
    assert_eq!(adapter.adapter_class, GpuAdapterClass::HardwareGpu);
    eprintln!(
        "#270 loaded four verified ERA5 analyses on {}",
        adapter.name
    );

    let snapshots = members.each_ref().map(|(snapshot, _)| snapshot);
    let views = members
        .each_ref()
        .map(|(_, geometry)| geometry.runtime_view().unwrap());
    let preparer = SharedHeightPreparer::new(ctx).await.unwrap();
    let w_preparer = SharedHeightWPreparer::new(ctx).await.unwrap();
    assert!(SharedHeightSource::upload(ctx, snapshots[0], views[1]).is_err());
    let mut incomplete = snapshots[0].clone();
    incomplete
        .fields
        .retain(|field| field.id != FieldId::WindU10m);
    assert!(SharedHeightSource::upload(ctx, &incomplete, views[0]).is_err());
    let sources = std::array::from_fn::<_, 4, _>(|i| {
        SharedHeightSource::upload(ctx, snapshots[i], views[i]).unwrap()
    });
    for filter in [
        wgpu::ErrorFilter::Internal,
        wgpu::ErrorFilter::OutOfMemory,
        wgpu::ErrorFilter::Validation,
    ] {
        ctx.device.push_error_scope(filter);
    }
    let mut encoder = ctx.device.create_command_encoder(&Default::default());
    let target = preparer
        .initialize(
            ctx,
            &sources[0],
            SharedHeightInitialization::RegionalMother,
            &mut encoder,
        )
        .unwrap();
    let uv = sources.each_ref().map(|source| {
        Arc::new(
            preparer
                .prepare(ctx, source, &target, &mut encoder)
                .unwrap(),
        )
    });
    let w = std::array::from_fn::<_, 4, _>(|i| {
        let source =
            SharedHeightWSource::upload(ctx, snapshots[i], views[i], Arc::clone(&uv[i])).unwrap();
        Arc::new(w_preparer.prepare(ctx, &source, &mut encoder).unwrap())
    });
    let missing_motion =
        crate::meteorology::vertical::reconstruct_vertical_geometry(snapshots[0]).unwrap();
    assert!(SharedHeightWSource::upload(
        ctx,
        snapshots[0],
        missing_motion.runtime_view().unwrap(),
        Arc::clone(&uv[0])
    )
    .is_err());
    ctx.queue.submit(Some(encoder.finish()));
    for _ in 0..3 {
        assert!(ctx.device.pop_error_scope().await.is_none());
    }
    let target_status = readback::<u32>(ctx, target.status(), 2).await;
    assert_eq!(target_status, [2, 44]);
    for (uv, w) in uv.iter().zip(&w) {
        for buffer in [uv.status(), w.status()] {
            assert!(readback::<u32>(ctx, buffer, CELLS)
                .await
                .iter()
                .all(|word| *word == 2));
        }
    }
    let heights = readback::<f32>(ctx, target.heights(), LEVELS).await;
    assert_eq!(heights[0].to_bits(), 0);
    let height_comparison = crate::gpu::compare_finite_values(
        &rows[0],
        &heights.iter().copied().map(f64::from).collect::<Vec<_>>(),
        crate::gpu::ComparisonPolicy::new(0.02, 1e-5).unwrap(),
    )
    .unwrap();
    assert_eq!(
        height_comparison.verdict,
        crate::gpu::NumericalVerdict::Passed
    );
    stages["shared_agl_target"] = json!("PASS");

    let mut report = Vec::new();
    let mut slot = CanonicalMeteorologySlot::default();
    let forcing = ForwardStepForcing::default();
    let mut boundary = Vec::new();
    let mut terminal_trace = Vec::new();
    for (step, lower) in [1, 2].into_iter().enumerate() {
        let upper = lower + 1;
        let bracket = CanonicalMeteorologyBracket::from_shared_height_vector(
            [snapshots[lower], snapshots[upper]],
            [views[lower], views[upper]],
            [Arc::clone(&uv[lower]), Arc::clone(&uv[upper])],
            [Arc::clone(&w[lower]), Arc::clone(&w[upper])],
        )
        .unwrap();
        let identity = bracket.identity().clone();
        assert_eq!(
            identity.source_times.map(|time| time.epoch_seconds),
            [EPOCHS[lower], EPOCHS[upper]]
        );
        let owners = Arc::clone(
            driver
                .prepare_canonical_meteorology(bracket, &mut slot)
                .unwrap()
                .resources(),
        );
        let current_time = EPOCHS[2] - DT_SECONDS + DT_SECONDS * step as i64;
        assert_eq!(driver.current_time_seconds(), current_time);
        if step == 0 {
            let mut active = forcing.clone();
            active.decay_constant_s_inv[0] = 0.1;
            assert!(matches!(
                driver.run_timestep(owners.as_ref(), &active).await,
                Err(crate::simulation::TimeLoopError::DeterministicAdvection(_))
            ));
            assert!(driver.test_operator_trace().is_empty());
            assert_eq!(driver.current_time_seconds(), current_time);
        } else {
            let boundary_time = EPOCHS[lower].midpoint(EPOCHS[upper]);
            boundary = boundary_sample(
                driver.meteorology_context(),
                owners.fields(),
                RequestedSampleTime::new(identity.source_times[0].calendar, boundary_time),
            )
            .await;
            assert_wind(&rows[5], &boundary);
        }
        let result = driver
            .run_timestep(owners.as_ref(), &forcing)
            .await
            .unwrap();
        assert_eq!(result.released_count, usize::from(step == 0));
        assert_eq!(result.next_philox_counter, config.initial_philox_counter);
        assert!(
            result.wet_deposition_probability.is_empty()
                && result.dry_deposition_probability.is_empty()
        );
        let trace = driver.test_operator_trace();
        let expected = if step == 0 {
            vec![
                "release",
                "resident-petterssen",
                "ledger-audit",
                "ledger-publish",
            ]
        } else {
            vec!["resident-petterssen", "ledger-audit", "ledger-publish"]
        };
        assert_eq!(trace, expected);
        let (particles, status, metadata, values, queries) = driver.test_advection_state().await;
        assert_eq!(status, [0, 2, 0, 2, 0, 2, 0, 2, 0, 2, 0, 2, 0]);
        assert_eq!((metadata.len(), values.len(), queries.len()), (6, 6, 2));
        let oracle_step = &rows[1 + step * 2];
        let applications = if step == 0 {
            [
                TemporalApplication::LinearInterior,
                TemporalApplication::LastEndpoint,
            ]
        } else {
            [
                TemporalApplication::FirstEndpoint,
                TemporalApplication::LinearInterior,
            ]
        };
        let mut sample_proof = Vec::new();
        for (pass, query) in queries.iter().enumerate() {
            let oracle = &oracle_step[pass * 6..pass * 6 + 6];
            assert_eq!(query.active, 1);
            let actual_position = [
                f64::from(query.cell_x) + f64::from(query.fraction_x),
                f64::from(query.cell_y) + f64::from(query.fraction_y),
                f64::from(query.height_agl_m),
            ];
            assert_position(&oracle[..3], actual_position);
            assert_wind(&oracle[3..], &values[pass * 3..pass * 3 + 3]);
            for (component, field) in [FieldId::WindU, FieldId::WindV, FieldId::VerticalVelocity]
                .into_iter()
                .enumerate()
            {
                let sample = &metadata[pass * 3 + component];
                let time = current_time + DT_SECONDS * pass as i64;
                assert_eq!(sample.field_id, field);
                assert_eq!(
                    sample.time,
                    MeteorologyTimeSelection::Instantaneous(RequestedSampleTime::new(
                        identity.source_times[0].calendar,
                        time
                    ))
                );
                let time_bracket = sample.temporal_bracket.as_ref().unwrap();
                assert_eq!(time_bracket.application, applications[pass]);
                assert_eq!(
                    time_bracket.source_timestamps.lower_epoch_seconds,
                    EPOCHS[lower]
                );
                assert_eq!(
                    time_bracket.source_timestamps.upper_epoch_seconds,
                    EPOCHS[upper]
                );
                assert_eq!(
                    time_bracket.weights.dt1_seconds,
                    (time - EPOCHS[lower]) as f64
                );
                assert_eq!(
                    time_bracket.weights.dt2_seconds,
                    (EPOCHS[upper] - time) as f64
                );
                assert_eq!(
                    sample.source_snapshot_sha256,
                    identity.source_snapshot_sha256
                );
                assert_eq!(sample.geometry_identity, identity.geometry_identity);
                let shared = sample.shared_height.as_ref().unwrap();
                assert_eq!(
                    shared.target_identity_sha256,
                    target.identity().identity_sha256
                );
                assert_eq!(shared.corrected_w.len(), 2);
                for (lineage, source) in shared.corrected_w.iter().zip([lower, upper]) {
                    assert_eq!(
                        &lineage.normalization,
                        &w[source].source().identity().normalization
                    );
                }
                sample_proof.push(json!({"field":field,"unit":sample.unit,"sign":sample.sign,
                    "time":sample.time,"temporal_bracket":time_bracket,
                    "source_upload_sha256":shared.source_input_sha256,
                    "target_identity_sha256":shared.target_identity_sha256}));
            }
        }
        let particle = &particles[0];
        let position = [
            f64::from(particle.cell_x) + f64::from(particle.pos_x),
            f64::from(particle.cell_y) + f64::from(particle.pos_y),
            f64::from(particle.pos_z),
        ];
        assert_position(&rows[2 + step * 2], position);
        assert!(particle.is_active());
        assert_eq!(
            [particle.turb_u, particle.turb_v, particle.turb_w],
            [0.0; 3]
        );
        assert_eq!(particle.mass[0], 1.0);
        let oracle_velocity =
            std::array::from_fn::<_, 3, _>(|i| (oracle_step[3 + i] + oracle_step[9 + i]) * 0.5);
        let velocity = [particle.vel_u, particle.vel_v, particle.vel_w];
        assert_wind(&oracle_velocity, &velocity);
        if step == 0 {
            assert!(matches!(
                driver.run_timestep(owners.as_ref(), &forcing).await,
                Err(crate::simulation::TimeLoopError::CanonicalMeteorology(_))
            ));
            assert_eq!(driver.current_time_seconds(), EPOCHS[2]);
        } else {
            assert_eq!(driver.current_time_seconds(), EPOCHS[2] + DT_SECONDS);
            let terminal = driver
                .run_timestep(owners.as_ref(), &forcing)
                .await
                .unwrap();
            assert_eq!(terminal.released_count, 0);
            terminal_trace = driver.test_operator_trace();
            assert_eq!(terminal_trace, ["ledger-audit", "ledger-publish"]);
        }
        report.push(
            json!({"time_epoch_seconds":current_time,"trace":trace,"status":status,
            "source":identity,"queries":queries,"samples_u_v_w":values,"sample_metadata":sample_proof,
            "oracle_queries_and_samples":oracle_step,"oracle_final_grid_xy_agl":rows[2 + step*2],
            "final_grid_xy_agl":position,"final_velocity_m_s":velocity,"mass_kg":particle.mass[0]}),
        );
    }
    driver.finalize().await.unwrap();
    stages["canonical_samples_and_forward_gpu"] = json!("PASS");
    let balance = driver.download_mass_ledger_balance().await.unwrap();
    assert_eq!(balance.total.injected_kg, 1.0);
    assert_eq!(balance.total.airborne_kg, 1.0);
    stages["final_device_checkpoint"] = json!("PASS");
    assert_eq!(balance.species, [balance.total]);
    let normalized_config = json!({"mode":"deterministic_advection_only","start":START,"end":END,
        "dt_seconds":DT_SECONDS,"release":release,"species":species,"capacity":1,
        "validation":false,"compaction":false,"x_grid_per_m":config.velocity_to_grid_scale.x_grid_per_meter,
        "y_grid_per_m":config.velocity_to_grid_scale.y_grid_per_meter,"z_m_per_m":1});
    json!({"adapter":adapter,"calculation_path":"wgsl_device","steps":report,"ledger":balance,"terminal_trace":terminal_trace,
        "boundary":[boundary,rows[5].clone()],"target_status":target_status,"target":target.identity(),
        "target_height_sha256":sha256_hex(bytemuck::cast_slice(&heights)),"height_comparison":height_comparison,
        "sources":inputs,"member_manifest_sha256":sha256_hex(&member_manifest),
        "handoff_manifest_sha256":sha256_hex(handoff_lock),"reader_comparison_sha256":sha256_hex(reader_bytes),
        "oracle_hashes":oracle_hashes,"oracle_link_manifest_sha256":sha256_hex(&fs::read(oracle.join("inputs.sha256")).unwrap()),
        "candidate_executable_sha256":sha256_hex(&fs::read(std::env::current_exe().unwrap()).unwrap()),
        "cargo_lock_sha256":sha256_hex(include_bytes!("../../../Cargo.lock")),
        "oracle_revision":probe.revision,"shader_sha256":shaders(),
        "config":normalized_config,"config_sha256":sha256_hex(&serde_json::to_vec(&normalized_config).unwrap()),
        "negative_controls":["foreign_geometry","missing_u10m","missing_motion","active_decay","predicted_time_outside_bracket"],
        "tolerances":{"position_abs_grid_xy_m_agl":POSITION_ABS,"wind_abs_m_s":WIND_ABS_M_S,"wind_rel":WIND_REL}})
}

#[test]
fn test_era5_petterssen_forward_production() {
    let path = replay_dir("FLEXPART_270_REPORT");
    let mut file = fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(path)
        .unwrap();
    let mut stages = json!({"source_and_oracle_admission":"BLOCKED","shared_agl_target":"BLOCKED",
        "canonical_samples_and_forward_gpu":"BLOCKED","final_device_checkpoint":"BLOCKED"});
    let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
        pollster::block_on(run(&mut stages))
    }));
    let revision = std::process::Command::new("git")
        .args(["rev-parse", "HEAD"])
        .output()
        .unwrap();
    assert!(revision.status.success());
    if result.is_err() {
        for stage in [
            "source_and_oracle_admission",
            "shared_agl_target",
            "canonical_samples_and_forward_gpu",
            "final_device_checkpoint",
        ] {
            if stages[stage] == "BLOCKED" {
                stages[stage] = json!("FAIL");
                break;
            }
        }
    }
    let mut evidence = json!({"schema":"flexpart-gpu.era5-petterssen-270.v1",
        "candidate_revision":String::from_utf8(revision.stdout).unwrap().trim(),"stages":stages});
    match &result {
        Ok(report) => {
            evidence["state"] = json!("PASS");
            evidence["evidence"] = report.clone();
        }
        Err(error) => {
            evidence["state"] = json!("FAIL");
            evidence["failure"] = json!(error
                .downcast_ref::<String>()
                .map(String::as_str)
                .or_else(|| error.downcast_ref::<&str>().copied())
                .unwrap_or("test panic"));
        }
    }
    serde_json::to_writer_pretty(&mut file, &evidence).unwrap();
    if let Err(error) = result {
        std::panic::resume_unwind(error);
    }
}

#[path = "era5_frozen_wind_tests.rs"]
mod era5_frozen_wind_tests;
