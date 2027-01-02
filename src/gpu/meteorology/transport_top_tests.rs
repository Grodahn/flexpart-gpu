//! Genuine #180 controlled shared-wind experiment through both real timestep drivers.
//! The explicit shared forcing matches the Fortran driver, independently of remap tests.
use super::*;
use wgpu::util::DeviceExt;

#[path = "../../../tests/support/shared_height.rs"]
mod shared_fixture;

fn timestamp(seconds: i64) -> String {
    let (date, within_day) = if seconds < 0 {
        ("20231231", 86400 + seconds)
    } else {
        ("20240101", seconds)
    };
    format!(
        "{date}{:02}{:02}{:02}",
        within_day / 3600,
        (within_day % 3600) / 60,
        within_day % 60
    )
}

fn sources(geometry: usize, direction: i64) -> [Snapshot; 2] {
    let initial = shared_fixture::snapshot(1);
    [1, 2].map(|member| {
        let mut s = shared_fixture::snapshot(member);
        s.horizontal_grid.xlon0_deg = 0.0;
        s.horizontal_grid.ylat0_deg = 0.0;
        s.horizontal_grid.dx_deg = 1.0;
        s.horizontal_grid.dy_deg = 1.0;
        for f in &mut s.fields {
            if geometry == 0
                && matches!(
                    f.id,
                    FieldId::SurfacePressure
                        | FieldId::Temperature
                        | FieldId::SpecificHumidity
                        | FieldId::Temperature2m
                        | FieldId::Dewpoint2m
                )
            {
                let original = initial.fields.iter().find(|o| o.id == f.id).unwrap();
                for (i, v) in f.values.iter_mut().enumerate() {
                    *v = original.values[(i / 4) * 4];
                }
            }
            if f.time.kind != TemporalKind::Static {
                f.time.valid_time_epoch_seconds =
                    START_SECONDS + (member as i64 - 1) * direction * 3600;
            }
        }
        s
    })
}

/// Explicit experiment inputs, copied from the immutable #180 input controls, not its outputs.
/// Fortran also assigns already-shared uu/vv/ww directly before calling real advance.
fn controlled_shared_winds(
    ctx: &GpuContext,
    owners: &crate::simulation::CanonicalMeteorologyResources<'_>,
    row: &[serde_json::Value],
) -> Vec<serde_json::Value> {
    let direction = row[2].as_i64().unwrap() as f32;
    let epoch = row[3].as_i64().unwrap() as f32;
    let old = row[6].as_f64().unwrap() as f32;
    let end = row[7].as_f64().unwrap() as f32;
    let slope = row[8].as_f64().unwrap() as f32;
    let mut retained = Vec::new();
    for member in &owners.fields()[0].members {
        let uv = member.prepared_uv.as_ref().unwrap();
        let w = member.prepared_w.as_ref().unwrap();
        let relative_time =
            (uv.source_identity().time.valid_time_epoch_seconds - START_SECONDS) as f32;
        let fraction = (relative_time - epoch * 1200.0 * direction) / (600.0 * direction);
        let u = direction * 0.5 / (600.0 * (1.0 / 111_200.0_f32));
        let us = vec![u; 16];
        let vs = vec![0.0_f32; 16];
        let ws: Vec<_> = (0..16)
            .map(|i| direction * (old + (end - old) * fraction + slope * (i % 2) as f32))
            .collect();
        // Explicit test-only meteorological upload; the production sampler and boundary are unchanged.
        upload_control(ctx, uv.u(), &us);
        upload_control(ctx, uv.v(), &vs);
        upload_control(ctx, w.w(), &ws);
        retained.push(json!({"source_time":uv.source_identity().time,"u":us,"v":vs,"w":ws,"prepared_w":w.metadata()}));
    }
    retained
}

/// Assignment of prescribed words to prepared buffers, with one pipeline for all of them.
struct ControlUpload(resident::QueryPass);

impl ControlUpload {
    fn new(ctx: &GpuContext) -> Self {
        Self(resident::QueryPass::new(
            ctx,
            "test-only shared-wind assignment",
            include_str!("../../shaders/transport_top_fixture_assign.wgsl"),
            &[true, false],
        ))
    }

    /// The shader copies words, so every bit of a value arrives.
    fn assign<T: bytemuck::Pod>(&self, ctx: &GpuContext, output: &wgpu::Buffer, values: &[T]) {
        assert_eq!(std::mem::size_of::<T>(), 4);
        let input = ctx
            .device
            .create_buffer_init(&wgpu::util::BufferInitDescriptor {
                label: Some("explicit #180 shared-wind input"),
                contents: bytemuck::cast_slice(values),
                usage: wgpu::BufferUsages::STORAGE,
            });
        let params = resident::uniform(ctx, &[values.len() as u32, 0, 0, 0]);
        let mut encoder = ctx.device.create_command_encoder(&Default::default());
        self.0.encode(
            ctx,
            &[&input, output, &params],
            values.len() as u32,
            &mut encoder,
        );
        ctx.queue.submit(Some(encoder.finish()));
    }
}

fn upload_control(ctx: &GpuContext, output: &wgpu::Buffer, values: &[f32]) {
    ControlUpload::new(ctx).assign(ctx, output, values);
}

#[test]
fn test_transport_top_pinned_production_driver_matrix() {
    let root = std::env::var("FLEXPART_GPU_TRANSPORT_TOP_EVIDENCE").unwrap_or_else(|_| {
        format!(
            "target/ci-gate/transport-top/validation-{}-compaction-{}",
            std::env::var("FLEXPART_GPU_VALIDATION").unwrap_or_else(|_| "0".into()),
            std::env::var("FLEXPART_GPU_COMPACTION").unwrap_or_else(|_| "0".into())
        )
    });
    let root = std::path::Path::new(&root);
    std::fs::create_dir_all(root).unwrap();
    let _ = std::fs::remove_file(root.join("report.json"));
    let oracle_bytes =
        std::fs::read("fixtures/transport/top-boundary-v3/direct-180/report.json").unwrap();
    let oracle: serde_json::Value = serde_json::from_slice(&oracle_bytes).unwrap();
    let grid = GridDomain {
        xlon0: 0.0,
        ylat0: 0.0,
        dx: 1.0,
        dy: 1.0,
        nx: 2,
        ny: 2,
    };
    let wind = uniform_wind_field(
        &WindFieldGrid::new(
            2,
            2,
            3,
            3,
            3,
            1.0,
            1.0,
            0.0,
            0.0,
            ndarray::Array1::from_vec(vec![0.0, 1.0, 2.0]),
        ),
        1000.0,
        1000.0,
        1000.0,
    );
    let mut surface = SurfaceFields::zeros(2, 2);
    surface.surface_pressure_pa.fill(101_325.0);
    surface.temperature_2m_k.fill(280.0);
    surface.dewpoint_2m_k.fill(275.0);
    surface.mixing_height_m.fill(100.0);
    let flagged_bytes =
        std::fs::read("fixtures/transport/top-boundary-v3/flagged-213/report.json").unwrap();
    let flagged_oracle: serde_json::Value = serde_json::from_slice(&flagged_bytes).unwrap();
    let expected_revision = "d511c8cf8877a7fd1e57c48308706d0930687a62";
    assert_eq!(oracle["provenance"]["pinned_commit"], expected_revision);
    assert_eq!(
        flagged_oracle["provenance"]["pinned_commit"],
        expected_revision
    );
    let lifecycle = mixed_lifecycle(&flagged_oracle, &grid, &wind, &surface);
    let mut flagged_rows = Vec::new();
    let mut rows = Vec::new();
    for (flagged, raw) in oracle["science"]["rows"]["ADVANCE"]
        .as_array()
        .unwrap()
        .iter()
        .map(|r| (false, r))
        .chain(
            flagged_oracle["science"]["rows"]["ADVANCE"]
                .as_array()
                .unwrap()
                .iter()
                .map(|r| (true, r)),
        )
    {
        let row = raw.as_array().unwrap();
        let id = row[0].as_u64().unwrap();
        let case = flagged.then(|| {
            flagged_oracle["science"]["cases"]
                .as_array()
                .unwrap()
                .iter()
                .find(|c| c["id"].as_u64() == Some(id))
                .unwrap()
        });
        let geometry = row[1].as_u64().unwrap() as usize;
        let direction = row[2].as_i64().unwrap();
        let epoch = row[3].as_i64().unwrap();
        let scenario = row[4].as_u64().unwrap();
        let start_seconds = epoch * 1200 * direction;
        let start = timestamp(start_seconds);
        let end = timestamp(start_seconds + 600 * direction);
        let height = row[5].as_f64().unwrap();
        let snapshots = sources(geometry, direction);
        let runtimes = snapshots
            .each_ref()
            .map(|s| runtime(s, "#198 explicit normalized zero-omega preparation"));
        let releases = [LegacyReleaseConfig {
            name: "transport-top".into(),
            start_time: start.clone(),
            end_time: start.clone(),
            lon: 0.25,
            lat: 0.0,
            z_min: height,
            z_max: height,
            mass_kg: 1.0,
            particle_count: 130,
            species_masses_kg: if flagged { None } else { Some(vec![0.5, 0.5]) },
            raw: BTreeMap::new(),
        }];
        let scale = crate::physics::VelocityToGridScale {
            x_grid_per_meter: 1.0 / 111_200.0,
            y_grid_per_meter: 1.0 / 111_200.0,
            z_grid_per_meter: 1.0,
            ..crate::physics::VelocityToGridScale::IDENTITY
        };
        let mut forward = (direction == 1).then(|| {
            pollster::block_on(ForwardTimeLoopDriver::new_legacy_test_sources(
                ForwardTimeLoopConfig {
                    transport_settling: Some(gas_settling(if flagged { 1 } else { 2 })),
                    start_timestamp: start.clone(),
                    end_timestamp: end.clone(),
                    timestep_seconds: 600,
                    velocity_to_grid_scale: scale,
                    ..Default::default()
                },
                &releases,
                grid.clone(),
                131,
            ))
            .expect("required forward adapter")
        });
        let mut backward = (direction == -1).then(|| {
            pollster::block_on(BackwardTimeLoopDriver::new_with_prescribed_test_receptors(
                BackwardTimeLoopConfig {
                    transport_settling: Some(gas_settling(if flagged { 1 } else { 2 })),
                    start_timestamp: start,
                    end_timestamp: timestamp(start_seconds - 1200),
                    timestep_seconds: 600,
                    velocity_to_grid_scale: scale,
                    source_regions: vec![crate::simulation::BackwardSourceRegionConfig {
                        name: "all-scientific-lanes".into(),
                        lon_min: 0.0,
                        lon_max: 2.0,
                        lat_min: 0.0,
                        lat_max: 2.0,
                        z_min_m: 0.0,
                        z_max_m: 20000.0,
                    }],
                    receptors: vec![BackwardReceptorConfig {
                        species_masses_kg: if flagged { None } else { Some(vec![0.5, 0.5]) },
                        name: "transport-top".into(),
                        lon: 0.25,
                        lat: 0.0,
                        z_m: height,
                        particle_count: 130,
                        mass_kg: 1.0,
                    }],
                    ..Default::default()
                },
                grid.clone(),
                131,
            ))
            .expect("required backward adapter")
        });
        if let Some(d) = &mut forward {
            d.test_set_active_prefix(130);
        }
        if let Some(d) = &mut backward {
            d.test_set_active_prefix(130);
        }
        let ctx = forward.as_ref().map_or_else(
            || backward.as_ref().unwrap().meteorology_context(),
            |d| d.meteorology_context(),
        );
        let order = if direction == 1 { [0, 1] } else { [1, 0] };
        let source = bracket_with_initial(
            ctx,
            order.map(|i| &snapshots[i]),
            order.map(|i| &runtimes[i]),
            usize::from(direction == -1),
        );
        // The rows are those of the mean wind. So the lanes above the layer get no noise (#643).
        let points = grid.nx * grid.ny;
        let (heights_m, complete) = (vec![HIGH_TROPOPAUSE_M; points], vec![2; points]);
        let _without_noise = WithoutNoise::new();
        let source = source.with_test_tropopause(ctx, [(&heights_m, &complete); 2]);
        let mut slot = CanonicalMeteorologySlot::default();
        let prepared = if let Some(d) = &forward {
            d.prepare_canonical_meteorology(source, &mut slot)
        } else {
            backward
                .as_ref()
                .unwrap()
                .prepare_canonical_meteorology(source, &mut slot)
        }
        .unwrap();
        let owners = Arc::clone(prepared.resources());
        let ctx = prepared.context();
        let adapter = GpuAdapterEvidence::from_context(ctx);
        let uv = owners.fields()[0].members[0].prepared_uv.as_ref().unwrap();
        let target = uv.target().identity().clone();
        let device_target = pollster::block_on(crate::gpu::download_buffer_typed::<f32>(
            ctx,
            uv.target().heights(),
            4,
            "test device target",
        ))
        .unwrap();
        let target_status = pollster::block_on(crate::gpu::download_buffer_typed::<u32>(
            ctx,
            uv.target().status(),
            1,
            "test target status",
        ))
        .unwrap();
        assert_eq!(device_target[3], 9521.84375);
        assert_eq!(target_status, [2]);
        let controlled = controlled_shared_winds(ctx, &owners, row);
        let mut preimage = target.clone();
        preimage.identity_sha256.clear();
        let target_identity_json = serde_json::to_string(&preimage).unwrap();
        let input = json!({"snapshot_json":snapshots.iter().map(|s|serde_json::to_string(s).unwrap()).collect::<Vec<_>>(),
            "native_motion_json":snapshots.iter().map(|s|serde_json::to_string(&native_motion(s,"#198 explicit normalized zero-omega preparation")).unwrap()).collect::<Vec<_>>(),
            "target_identity_json":target_identity_json,"runtimes":runtimes,"controlled_shared_winds":controlled,"target":target,"device_target":device_target,
            "target_status":target_status,"initial_z":height,"nxmax_from_nxfield":2});
        let input_bytes = serde_json::to_vec(&input).unwrap();
        let input_file = format!("input-{}-{id}.json", if flagged { "v2" } else { "v1" });
        std::fs::write(root.join(&input_file), &input_bytes).unwrap();
        drop(prepared);
        let met = MetTimeBracket {
            canonical: Some(&owners),
            wind_t0: &wind,
            wind_t1: &wind,
            surface_t0: &surface,
            surface_t1: &surface,
            time_t0_seconds: START_SECONDS + (3600 * direction).min(0),
            time_t1_seconds: START_SECONDS + (3600 * direction).max(0),
        };
        let forcing = ForwardStepForcing {
            settling_enabled: scenario == 9,
            ..Default::default()
        };
        if scenario == 9 {
            let before = if let Some(d) = &forward {
                pollster::block_on(d.test_raw_particles())
            } else {
                pollster::block_on(backward.as_ref().unwrap().test_raw_particles())
            };
            let error = if let Some(d) = &mut forward {
                pollster::block_on(d.run_timestep(&met, &forcing))
                    .unwrap_err()
                    .to_string()
            } else {
                pollster::block_on(backward.as_mut().unwrap().run_timestep(&met, &forcing))
                    .unwrap_err()
                    .to_string()
            };
            assert!(error.contains("sticky particle-stop state"));
            let after = if let Some(d) = &forward {
                pollster::block_on(d.test_raw_particles())
            } else {
                pollster::block_on(backward.as_ref().unwrap().test_raw_particles())
            };
            assert_eq!(
                bytemuck::cast_slice::<_, u8>(&before),
                bytemuck::cast_slice::<_, u8>(&after)
            );
            rows.push(json!({"oracle_id":id,"settling_rejected":true,"error":error,"initial_bytes":bytemuck::cast_slice::<_,u8>(&before),"final_bytes":bytemuck::cast_slice::<_,u8>(&after),"adapter":adapter,"input_file":input_file,"input_sha256":format!("{:x}",Sha256::digest(&input_bytes))}));
            continue;
        }
        let initial_particles = if let Some(d) = &mut forward {
            d.test_prepared_releases()
        } else {
            let d = backward.as_mut().unwrap();
            d.test_prime_releases();
            pollster::block_on(d.test_raw_particles())
        };
        let (published, status, metadata, values, queries, corrected) =
            if let Some(d) = &mut forward {
                pollster::block_on(d.run_timestep(&met, &forcing)).unwrap();
                let (p, s, m, v, q) = pollster::block_on(d.test_advection_state());
                (
                    p,
                    s,
                    m,
                    v,
                    q,
                    pollster::block_on(d.test_corrected_advection()),
                )
            } else {
                let d = backward.as_mut().unwrap();
                pollster::block_on(d.run_timestep(&met, &forcing)).unwrap();
                let (p, s, m, v, q) = pollster::block_on(d.test_advection_state());
                (
                    p,
                    s,
                    m,
                    v,
                    q,
                    pollster::block_on(d.test_corrected_advection()),
                )
            };
        let predictor_heights = if let Some(d) = &forward {
            pollster::block_on(d.test_predictor_heights())
        } else {
            pollster::block_on(backward.as_ref().unwrap().test_predictor_heights())
        };
        let stops = if let Some(d) = &forward {
            pollster::block_on(d.test_stop_words())
        } else {
            pollster::block_on(backward.as_ref().unwrap().test_stop_words())
        };
        let expected_stop = case.map_or(0, |c| {
            u32::from(c["predictor_stop"].as_bool().unwrap())
                | (u32::from(c["corrector_stop"].as_bool().unwrap()) << 1)
        });
        assert_eq!(&stops[..130], vec![expected_stop; 130]);
        assert_eq!(stops[130], 0);
        for lane in 0..130 {
            assert_eq!(
                (published[lane].flags & crate::particles::FLAG_ACTIVE) == 0,
                expected_stop != 0
            );
            assert_eq!(published[lane].mass, corrected[lane].mass);
            if expected_stop != 0 {
                let mut expected = corrected[lane];
                expected.flags &= !crate::particles::FLAG_ACTIVE;
                // Released with zero velocities. The transport read the turned ones, which have
                // zeros of either sign, and the state keeps its own (#757).
                [expected.turb_u, expected.turb_v] = [0.0; 2];
                assert_eq!(
                    bytemuck::bytes_of(&expected),
                    bytemuck::bytes_of(&published[lane])
                );
            }
            if let Some(c) = case {
                assert_eq!(
                    queries[131 + lane].height_agl_m.to_bits(),
                    (c["stages"]["ADVANCED_IN"]["z_m"].as_f64().unwrap() as f32).to_bits(),
                    "v2 advanced row {id}"
                );
            }
        }
        let second_step = if flagged && direction == -1 && scenario == 4 {
            let d = backward.as_mut().unwrap();
            let report = pollster::block_on(d.run_timestep(&met, &forcing)).unwrap();
            assert_eq!(
                report.source_collections["all-scientific-lanes"].hit_count,
                0
            );
            let second = pollster::block_on(d.test_raw_particles());
            let second_stops = pollster::block_on(d.test_stop_words());
            assert_eq!(
                bytemuck::cast_slice::<_, u8>(&published),
                bytemuck::cast_slice::<_, u8>(&second)
            );
            assert!(second_stops.iter().all(|s| *s == 0));
            Some(
                json!({"published_bytes":bytemuck::cast_slice::<_,u8>(&second),"stop_words":second_stops,"source_hits":report.source_collections["all-scientific-lanes"].hit_count}),
            )
        } else {
            None
        };
        for region in status[..792].chunks_exact(132) {
            assert_eq!(region[0], 0);
            assert!(region[1..131].iter().all(|s| *s == 2));
            assert_eq!(region[131], 0);
        }
        assert_eq!(status[792], 0);
        for lane in 0..130 {
            assert_eq!(
                queries[lane].height_agl_m.to_bits(),
                (height as f32).to_bits()
            );
            if scenario != 8 {
                assert_eq!(
                    corrected[lane].pos_z.to_bits(),
                    (row[11].as_f64().unwrap() as f32).to_bits(),
                    "oracle row {id}, lane {lane}"
                );
            }
        }
        assert_eq!(corrected[130].time, -123);
        assert_eq!(corrected[130].vel_u, 42.0);
        assert_eq!(
            bytemuck::bytes_of(&corrected[130]),
            bytemuck::bytes_of(&published[130])
        );
        let settling_provenance = if let Some(d) = &forward {
            d.test_settling_provenance()
        } else {
            backward.as_ref().unwrap().test_settling_provenance()
        };
        let device_file = format!("device-{}-{id}.json", if flagged { "v2" } else { "v1" });
        let bytes = serde_json::to_vec(&json!({"initial_bytes":bytemuck::cast_slice::<_,u8>(&initial_particles),"predictor_heights":&predictor_heights[..130],"settling_provenance_sha256":settling_provenance.0,"settling_provenance_json":settling_provenance.1,"stop_words":stops,"second_step":second_step,"queries":queries,"sampled_values":values,"status":status,"metadata":metadata,
            "corrected_bytes":bytemuck::cast_slice::<_,u8>(&corrected),"published_bytes":bytemuck::cast_slice::<_,u8>(&published)})).unwrap();
        std::fs::write(root.join(&device_file), &bytes).unwrap();
        let output_rows = if flagged {
            &mut flagged_rows
        } else {
            &mut rows
        };
        output_rows.push(json!({"oracle_id":id,"settling_rejected":false,"adapter":adapter,"device_file":device_file,"device_sha256":format!("{:x}",Sha256::digest(&bytes)),
            "input_file":input_file,"input_sha256":format!("{:x}",Sha256::digest(&input_bytes)),"comparison":if scenario == 8 {"no_trajectory_policy_204"} else {"exact_f32_projection_of_original_z"}}));
    }
    let sources = [
        "src/gpu/advection_resident.rs",
        "src/simulation/timeloop/settling.rs",
        "src/simulation/timeloop/config.rs",
        "src/gpu/meteorology/transport_boundary.rs",
        "src/gpu/meteorology/transport_top_tests.rs",
        "src/simulation/timeloop/forward/timestep.rs",
        "src/simulation/timeloop/forward/operators.rs",
        "src/simulation/timeloop/backward.rs",
        "src/simulation/timeloop/forward.rs",
        "src/gpu/meteorology/advection_production_tests.rs",
        "tests/support/shared_height.rs",
        "src/gpu/meteorology.rs",
        "src/simulation/timeloop/meteorology.rs",
        "src/simulation/timeloop/forcing.rs",
    ];
    let hashes: BTreeMap<_, _> = sources
        .map(|p| {
            (
                p,
                format!("{:x}", Sha256::digest(std::fs::read(p).unwrap())),
            )
        })
        .into();
    let shaders: BTreeMap<_, _> = [
        "transport_top_fixture_assign",
        "advection_predictor_query",
        "advection_corrector",
        "mean_wind_height",
        "advection_step_guard",
        "advection_step_commit",
        "pass_completion",
        "transport_particle_query",
        "shared_height_wind_qualification",
        "shared_height_wind_sample",
        "shared_height_uv",
        "shared_height_w_remap",
        "interior_w_slope",
    ]
    .map(|p| {
        (
            p,
            format!(
                "{:x}",
                Sha256::digest(std::fs::read(format!("src/shaders/{p}.wgsl")).unwrap())
            ),
        )
    })
    .into();
    let report = json!({"schema":"flexpart-gpu.transport-top.v1","execution":"wgsl_device","candidate_revision":shared_fixture::revision(),
        "candidate_executable_sha256":crate::content_digest::sha256_hex(&std::fs::read(std::env::current_exe().unwrap()).unwrap()),
        "lifecycle":lifecycle,"flagged_rows":flagged_rows,"flagged_oracle_fixture_sha256":format!("{:x}",Sha256::digest(&flagged_bytes)),"source_hashes":hashes,"shader_hashes":shaders,"oracle_fixture_sha256":format!("{:x}",Sha256::digest(&oracle_bytes)),"rows":rows,
        "precision_scope":"f32 state; exact f32 projection is not f64 trajectory equivalence; f64-only predicate probes excluded",
        "scientific_verdict":"AWAITING_FRESH_PINNED_AUDIT"});
    std::fs::write(
        root.join("report.json"),
        serde_json::to_vec_pretty(&report).unwrap(),
    )
    .unwrap();
    eprintln!("TRANSPORT-TOP-198: both real drivers, 56 exact projections, 8 trajectory diagnostics (#204), 8 settling requests rejected (#203)");
}

/// Supplemental structural controls use genuine scenario-5 winds at multiple release heights.
/// Scientific expected stages remain independently checked against #213 in the row matrix.
fn mixed_lifecycle(
    oracle: &serde_json::Value,
    grid: &GridDomain,
    wind: &crate::wind::WindField3D,
    surface: &SurfaceFields,
) -> Vec<serde_json::Value> {
    let mut evidence = Vec::new();
    for fault in [None, Some((2, 1))] {
        let original = oracle["science"]["rows"]["ADVANCE"]
            .as_array()
            .unwrap()
            .iter()
            .find(|row| row[1] == 0 && row[2] == -1 && row[3] == 0 && row[4] == 5)
            .unwrap()
            .as_array()
            .unwrap();
        let top = oracle["science"]["target_top_m_agl"].as_f64().unwrap();
        let mut driver =
            pollster::block_on(BackwardTimeLoopDriver::new_with_prescribed_test_receptors(
                BackwardTimeLoopConfig {
                    transport_settling: Some(gas_settling(1)),
                    start_timestamp: timestamp(0),
                    end_timestamp: timestamp(-1200),
                    timestep_seconds: 600,
                    velocity_to_grid_scale: crate::physics::VelocityToGridScale {
                        x_grid_per_meter: 1.0 / 111_200.0,
                        y_grid_per_meter: 1.0 / 111_200.0,
                        z_grid_per_meter: 1.0,
                        ..crate::physics::VelocityToGridScale::IDENTITY
                    },
                    receptors: (0..130)
                        .map(|i| BackwardReceptorConfig {
                            species_masses_kg: None,
                            name: format!("lane-{i}"),
                            lon: 0.25,
                            lat: 0.0,
                            z_m: top + [-1000.0, -1.0, 0.0, 1.0][i % 4],
                            particle_count: 1,
                            mass_kg: 1.0,
                        })
                        .collect(),
                    source_regions: vec![crate::simulation::BackwardSourceRegionConfig {
                        name: "all".into(),
                        lon_min: 0.0,
                        lon_max: 2.0,
                        lat_min: 0.0,
                        lat_max: 2.0,
                        z_min_m: 0.0,
                        z_max_m: 20000.0,
                    }],
                    ..Default::default()
                },
                grid.clone(),
                133,
            ))
            .unwrap();
        driver.test_prepare_mixed_lanes();
        let initial = pollster::block_on(driver.test_raw_particles());
        let snapshots = sources(0, -1);
        let runtimes = snapshots
            .each_ref()
            .map(|s| runtime(s, "#214 mixed scenario-5 zero-omega"));
        let mut slot = CanonicalMeteorologySlot::default();
        // The rows are those of the mean wind. So the lanes above the layer get no noise (#643).
        let points = snapshots[0].horizontal_grid.nx * snapshots[0].horizontal_grid.ny;
        let (heights_m, complete) = (vec![HIGH_TROPOPAUSE_M; points], vec![2; points]);
        let _without_noise = WithoutNoise::new();
        let context = driver.meteorology_context();
        let source = bracket_with_initial(
            context,
            [&snapshots[1], &snapshots[0]],
            [&runtimes[1], &runtimes[0]],
            1,
        )
        .with_test_tropopause(context, [(&heights_m, &complete); 2]);
        let prepared = driver
            .prepare_canonical_meteorology(source, &mut slot)
            .unwrap();
        let owners = Arc::clone(prepared.resources());
        let adapter = GpuAdapterEvidence::from_context(prepared.context());
        let controls = controlled_shared_winds(prepared.context(), &owners, original);
        drop(prepared);
        let met = MetTimeBracket {
            canonical: Some(&owners),
            wind_t0: wind,
            wind_t1: wind,
            surface_t0: surface,
            surface_t1: surface,
            time_t0_seconds: START_SECONDS - 3600,
            time_t1_seconds: START_SECONDS,
        };
        crate::gpu::advection_resident::TEST_QUERY_FAULT.with(|f| f.set(fault));
        let forcing = ForwardStepForcing {
            dry_deposition_velocity_m_s: vec![crate::simulation::ParticleForcingField::Uniform(
                0.1,
            )],
            wet_scavenging_coefficient_s_inv: vec![
                crate::simulation::ParticleForcingField::Uniform(0.001),
            ],
            wet_precipitating_fraction: crate::simulation::ParticleForcingField::Uniform(0.5),
            decay_constant_s_inv: vec![0.001],
            ..Default::default()
        };
        let result = pollster::block_on(driver.run_timestep(&met, &forcing));
        assert_eq!(result.is_err(), fault.is_some());
        let (published, status, metadata, values, queries) =
            pollster::block_on(driver.test_advection_state());
        let corrected = pollster::block_on(driver.test_corrected_advection());
        let stops = pollster::block_on(driver.test_stop_words());
        let mut second = None;
        if fault.is_some() {
            assert_eq!(
                bytemuck::cast_slice::<_, u8>(&initial),
                bytemuck::cast_slice::<_, u8>(&published)
            );
            assert!(status.iter().any(|s| *s == 1));
            assert_eq!(stops[66] & 1, 1, "valid stopped peer in another workgroup");
        } else {
            let hits = result.unwrap().source_collections["all"].hit_count;
            assert_eq!(hits, 33);
            for i in 0..129 {
                let expected = [0, 2, 3, 3][i % 4];
                assert_eq!(stops[i], expected);
                assert_eq!(published[i].flags & 1, u32::from(expected == 0));
                if expected == 0 {
                    assert!(published[i].mass[0] < initial[i].mass[0]);
                } else {
                    assert_eq!(initial[i].mass, published[i].mass);
                }
                if expected != 0 {
                    let mut expected_particle = corrected[i];
                    expected_particle.flags &= !1;
                    // The transport read the turned velocities, the state keeps its own (#757).
                    expected_particle.turb_u = initial[i].turb_u;
                    expected_particle.turb_v = initial[i].turb_v;
                    assert_eq!(
                        bytemuck::bytes_of(&expected_particle),
                        bytemuck::bytes_of(&published[i])
                    );
                }
            }
            let next = pollster::block_on(driver.run_timestep(&met, &forcing)).unwrap();
            let after = pollster::block_on(driver.test_raw_particles());
            let next_stops = pollster::block_on(driver.test_stop_words());
            for i in 0..133 {
                if i >= 129 || stops[i] != 0 {
                    assert_eq!(
                        bytemuck::bytes_of(&published[i]),
                        bytemuck::bytes_of(&after[i])
                    );
                    assert_eq!(next_stops[i], 0);
                }
            }
            assert_eq!(next.source_collections["all"].hit_count, 33);
            second = Some(
                json!({"published_bytes":bytemuck::cast_slice::<_,u8>(&after),"stop_words":next_stops,"source_hits":33}),
            );
        }
        let preflight = if fault.is_none() {
            let before = pollster::block_on(driver.test_raw_particles());
            let errors = driver.test_reject_compaction_then_missing_route(&met);
            let after = pollster::block_on(driver.test_raw_particles());
            assert_eq!(
                bytemuck::cast_slice::<_, u8>(&before),
                bytemuck::cast_slice::<_, u8>(&after)
            );
            Some(
                json!({"errors":errors,"before":bytemuck::cast_slice::<_,u8>(&before),"after":bytemuck::cast_slice::<_,u8>(&after)}),
            )
        } else {
            None
        };
        for i in 129..133 {
            assert_eq!(
                bytemuck::bytes_of(&initial[i]),
                bytemuck::bytes_of(&published[i])
            );
            assert_eq!(stops[i], 0);
        }
        evidence.push(json!({"adapter":adapter,"fault":fault,"active_prefix":130,"capacity":133,"workgroups":3,
            "downstream_forcing":{"dry_velocity_m_s":0.1,"wet_lambda_s_inv":0.001,"wet_fraction":0.5,"decay_s_inv":0.001},"preflight":preflight,"controls":controls,"initial_bytes":bytemuck::cast_slice::<_,u8>(&initial),"published_bytes":bytemuck::cast_slice::<_,u8>(&published),
            "corrected_bytes":bytemuck::cast_slice::<_,u8>(&corrected),"stop_words":stops,"status":status,"metadata":metadata,"values":values,"queries":queries,"second_step":second}));
    }
    evidence
}

#[test]
fn test_m1_deterministic_ground_control() {
    pollster::block_on(async {
        let grid = GridDomain {
            xlon0: 0.0,
            ylat0: 0.0,
            dx: 1.0,
            dy: 1.0,
            nx: 2,
            ny: 2,
        };
        let snapshots = sources(0, 1);
        let runtimes = snapshots
            .each_ref()
            .map(|s| runtime(s, "#280 controlled shared W"));
        let mut transport = gas_settling(1);
        transport.species[0].particle_density_kg_m3 = None;
        let species = transport.species.clone();
        let config = ForwardTimeLoopConfig {
            transport_settling: Some(transport),
            start_timestamp: timestamp(0),
            end_timestamp: timestamp(900),
            timestep_seconds: 900,
            sync_particle_store_each_step: false,
            collect_deposition_probabilities_each_step: false,
            ..Default::default()
        };
        let release = crate::config::ReleaseConfig::parse_many(
            "ID=ground,START=20240101000000,END=20240101000000,LON_MIN=0.25,LON_MAX=0.25,LAT_MIN=0.25,LAT_MAX=0.25,Z1=10,Z2=10,VERTICAL_REF=agl,PARTICLES=1,MASS_SPECIES='1'",
            std::path::Path::new("ground/RELEASES"),
        )
        .unwrap();
        let release =
            crate::config::ReleaseConfig::normalize_forward_mass(&release, &species).unwrap();
        for (name, w0, w1, query_z, final_z) in [
            ("no crossing", 0.0, 0.0, 10.0, 10.0),
            ("predictor crossing", -0.03125, -0.03125, 0.0, 0.0),
            ("corrector crossing", 0.0, -0.03125, 10.0, 0.0),
        ] {
            let mut driver = ForwardTimeLoopDriver::new_with_mode(
                config.clone(),
                &release,
                &species,
                grid.clone(),
                1,
                crate::simulation::ForwardTimeLoopMode::DeterministicAdvectionOnly,
            )
            .await
            .expect("required #280 WGSL adapter");
            let ctx = driver.meteorology_context();
            let source = bracket_with_density(ctx, snapshots.each_ref(), runtimes.each_ref());
            let mut slot = CanonicalMeteorologySlot::default();
            let prepared = driver
                .prepare_canonical_meteorology(source, &mut slot)
                .unwrap();
            let owners = Arc::clone(prepared.resources());
            let ctx = prepared.context();
            let adapter = GpuAdapterEvidence::from_context(ctx);
            // The member timestamps are 0 and 3600 s. The predicted query is at 900 s.
            for (member, member_w) in owners.fields()[0]
                .members
                .iter()
                .zip([w0, w0 + 4.0 * (w1 - w0)])
            {
                let uv = member.prepared_uv.as_ref().unwrap();
                upload_control(ctx, uv.u(), &[0.0; 16]);
                upload_control(ctx, uv.v(), &[0.0; 16]);
                upload_control(
                    ctx,
                    member.prepared_w.as_ref().unwrap().w(),
                    &[member_w; 16],
                );
            }
            drop(prepared);
            driver
                .run_timestep(owners.as_ref(), &ForwardStepForcing::default())
                .await
                .unwrap();
            driver.finalize().await.unwrap();
            let (particles, status, _, values, queries) = driver.test_advection_state().await;
            assert_eq!(values[2], w0, "{name}");
            assert_eq!(values[5], w1, "{name}");
            assert_eq!(queries[0].height_agl_m, 10.0, "{name}");
            assert_eq!(queries[1].height_agl_m, query_z, "{name}");
            assert_eq!(particles[0].pos_z, final_z, "{name}");
            assert!(status.chunks_exact(2).all(|batch| batch[0] == 0));
            println!(
                "M1_GPU_CONTROL {}",
                json!({
                    "name": name, "adapter": adapter, "w0_m_s": values[2], "w1_m_s": values[5],
                    "predictor_query_m": queries[1].height_agl_m, "final_m": particles[0].pos_z
                })
            );
        }
    });
}

#[path = "petterssen_x_tests.rs"]
mod petterssen_x_tests;

#[path = "turbulence_top_tests.rs"]
mod turbulence_top_tests;
