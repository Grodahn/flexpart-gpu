use super::*;
use crate::{
    config::{ReleaseConfig, SpeciesConfig},
    gpu::{advection_resident::TEST_QUERY_FAULT, GpuAdapterClass},
    release::ReleaseSpec,
    simulation::{
        CanonicalMeteorologyResources, ForwardDepositionOperators, ForwardTimeLoopMode,
        ParticleForcingField, TimeLoopError,
    },
    validation::mass_ledger::MASS_LEDGER_RELATIVE_TOLERANCE,
};

const START: &str = "20240101000001";
const END: &str = "20240101000002";
const CAPACITY: usize = 4;
const ACTIVE_PREFIX: usize = 2;

fn config() -> ForwardTimeLoopConfig {
    let mut transport = gas_settling(1);
    transport.species[0].particle_density_kg_m3 = None;
    ForwardTimeLoopConfig {
        transport_settling: Some(transport),
        start_timestamp: START.into(),
        end_timestamp: END.into(),
        sync_particle_store_each_step: false,
        collect_deposition_probabilities_each_step: false,
        ..Default::default()
    }
}

fn grid() -> GridDomain {
    GridDomain {
        xlon0: 6.0,
        ylat0: 50.0,
        dx: 0.25,
        dy: 0.25,
        nx: 8,
        ny: 4,
    }
}

fn releases(species: &[SpeciesConfig], top: f32) -> Vec<ReleaseSpec> {
    let input = format!(
        "ID=m1,START={START},END={START},LON_MIN=6.7,LON_MAX=7.74,LAT_MIN=50.25,LAT_MAX=50.25,Z1={top},Z2={top},VERTICAL_REF=agl,PARTICLES=2,MASS_SPECIES='12'"
    );
    let declarations =
        ReleaseConfig::parse_many(&input, std::path::Path::new("m1/RELEASES")).unwrap();
    ReleaseConfig::normalize_forward_mass(&declarations, species).unwrap()
}

async fn driver(
    config: ForwardTimeLoopConfig,
    releases: &[ReleaseSpec],
    species: &[SpeciesConfig],
) -> Result<ForwardTimeLoopDriver, TimeLoopError> {
    ForwardTimeLoopDriver::new_with_mode(
        config,
        releases,
        species,
        grid(),
        CAPACITY,
        ForwardTimeLoopMode::DeterministicAdvectionOnly,
    )
    .await
}

#[test]
fn test_deterministic_forward_incompatible_run_configuration_rejected() {
    pollster::block_on(async {
        let config = config();
        let species = config.transport_settling.as_ref().unwrap().species.clone();
        let release = releases(&species, 100.0);
        let mut two_sources = release.clone();
        two_sources.extend_from_slice(&release);
        let two_species = [species[0].clone(), species[0].clone()];
        for (sources, carriers) in [
            (&[][..], species.as_slice()),
            (two_sources.as_slice(), species.as_slice()),
            (release.as_slice(), &[][..]),
            (release.as_slice(), two_species.as_slice()),
        ] {
            assert!(matches!(
                driver(config.clone(), sources, carriers).await,
                Err(TimeLoopError::DeterministicAdvection(_))
            ));
        }
        for modify in [
            |s: &mut SpeciesConfig| s.decay_constant = Some(0.01),
            |s: &mut SpeciesConfig| s.dry_deposition_velocity = Some(0.01),
            |s: &mut SpeciesConfig| s.wet_a_gas = Some(0.01),
            |s: &mut SpeciesConfig| s.mean_diameter_um = Some(1.0),
        ] {
            let mut active = species.clone();
            modify(&mut active[0]);
            assert!(matches!(
                driver(config.clone(), &release, &active).await,
                Err(TimeLoopError::DeterministicAdvection(_))
            ));
        }
        for incompatible in [
            ForwardTimeLoopConfig {
                collect_deposition_probabilities_each_step: true,
                ..config.clone()
            },
            ForwardTimeLoopConfig {
                transport_settling: None,
                ..config.clone()
            },
        ] {
            assert!(matches!(
                driver(incompatible, &release, &species).await,
                Err(TimeLoopError::DeterministicAdvection(_))
            ));
        }
    });
}

/// Deterministic runs own no deposition resources, whatever the configuration names (#546).
#[test]
fn test_deterministic_forward_owns_no_deposition_resources() {
    pollster::block_on(async {
        let context = Arc::new(GpuContext::new().await.expect("required WGSL adapter"));
        let config = config();
        let species = config.transport_settling.as_ref().unwrap().species.clone();
        let release = releases(&species, 100.0);
        let count = |mode, deposition| {
            let config = ForwardTimeLoopConfig {
                deposition,
                ..config.clone()
            };
            let (context, release, species) = (Arc::clone(&context), &release, &species);
            async move {
                let buffers = || {
                    context.queue.submit([]);
                    crate::gpu::buffers::wait_for_submitted_work(&context)
                        .expect("completed device work");
                    context.device.get_internal_counters().hal.buffers.read()
                };
                let before = buffers();
                let driver = ForwardTimeLoopDriver::new_on_context(
                    Arc::clone(&context),
                    config,
                    release,
                    species,
                    grid(),
                    CAPACITY,
                    mode,
                )
                .await
                .unwrap();
                let owned = buffers() - before;
                drop(driver);
                owned
            }
        };
        let both = ForwardDepositionOperators::default();
        let none = ForwardDepositionOperators::NONE;
        let deterministic = ForwardTimeLoopMode::DeterministicAdvectionOnly;
        let without = count(ForwardTimeLoopMode::Standard, none).await;
        assert!(without > 0, "the device counts its buffers");
        assert_eq!(count(deterministic, both).await, without);
        assert_eq!(count(deterministic, none).await, without);
        assert_eq!(
            count(ForwardTimeLoopMode::Standard, both).await,
            without + 5
        );
    });
}

#[test]
fn test_forward_species_with_disabled_deposition_is_rejected() {
    let mut config = config();
    config.deposition = ForwardDepositionOperators::NONE;
    let release = releases(&config.transport_settling.as_ref().unwrap().species, 100.0);
    for (operator, modify) in [
        (
            "dry",
            (|s| s.dry_deposition_velocity = Some(0.01)) as fn(&mut SpeciesConfig),
        ),
        ("wet", |s| s.wet_a_gas = Some(0.01)),
    ] {
        let mut config = config.clone();
        let species = &mut config.transport_settling.as_mut().unwrap().species;
        modify(&mut species[0]);
        let species = species.clone();
        let result = pollster::block_on(ForwardTimeLoopDriver::new(
            config,
            &release,
            &species,
            grid(),
            CAPACITY,
        ));
        assert!(matches!(
            result.err(),
            Some(TimeLoopError::DepositionOperatorDisabled(name)) if name == operator
        ));
    }
}

async fn check_preflight(
    driver: &mut ForwardTimeLoopDriver,
    met: &CanonicalMeteorologyResources<'_>,
    initial: &[crate::particles::Particle],
) {
    for modify in [
        |f: &mut ForwardStepForcing| f.settling_enabled = true,
        |f: &mut ForwardStepForcing| f.rho_grad_over_rho = 0.01,
        |f: &mut ForwardStepForcing| {
            f.dry_deposition_velocity_m_s[0] = ParticleForcingField::Uniform(0.01)
        },
        |f: &mut ForwardStepForcing| {
            f.wet_precipitating_fraction = ParticleForcingField::Uniform(0.5)
        },
        |f: &mut ForwardStepForcing| {
            f.wet_scavenging_coefficient_s_inv[0] = ParticleForcingField::Uniform(0.01)
        },
        |f: &mut ForwardStepForcing| f.decay_constant_s_inv[0] = 0.01,
        |f: &mut ForwardStepForcing| f.decay_constant_s_inv[0] = f32::NAN,
        |f: &mut ForwardStepForcing| {
            f.dry_deposition_velocity_m_s
                .push(ParticleForcingField::Uniform(0.0));
            f.wet_scavenging_coefficient_s_inv
                .push(ParticleForcingField::Uniform(0.0));
            f.decay_constant_s_inv.push(0.0);
        },
    ] {
        let mut forcing = ForwardStepForcing::default();
        modify(&mut forcing);
        assert!(matches!(
            driver.run_timestep(met, &forcing).await,
            Err(TimeLoopError::DeterministicAdvection(_))
        ));
    }
    let mut incomplete = ForwardStepForcing::default();
    incomplete.decay_constant_s_inv.clear();
    assert!(matches!(
        driver.run_timestep(met, &incomplete).await,
        Err(TimeLoopError::ForcingLengthMismatch { .. })
    ));

    let wind = uniform_wind_field(
        &WindFieldGrid::new(
            8,
            4,
            3,
            3,
            3,
            0.25,
            0.25,
            6.0,
            50.0,
            ndarray::Array1::from_vec(vec![0.0, 1.0, 2.0]),
        ),
        0.0,
        0.0,
        0.0,
    );
    let surface = SurfaceFields::zeros(8, 4);
    let absent = MetTimeBracket {
        canonical: None,
        wind_t0: &wind,
        wind_t1: &wind,
        surface_t0: &surface,
        surface_t1: &surface,
        time_t0_seconds: START_SECONDS,
        time_t1_seconds: START_SECONDS + 4,
    };
    let forcing = ForwardStepForcing::default();
    assert!(matches!(
        driver.run_timestep(&absent, &forcing).await,
        Err(TimeLoopError::CanonicalMeteorology(
            MeteorologyCompositionError::Missing(_)
        ))
    ));
    assert!(matches!(
        driver
            .run_legacy_diagnostic_timestep(&absent, &forcing)
            .await,
        Err(TimeLoopError::DeterministicAdvection(_))
    ));
    assert!(driver.test_operator_trace().is_empty());
    assert_eq!(driver.current_time_seconds(), START_SECONDS + 1);
    assert_eq!(
        bytemuck::cast_slice::<_, u8>(&driver.test_raw_particles().await),
        bytemuck::cast_slice::<_, u8>(initial)
    );
}

fn assert_missing_normalized_w(ctx: &GpuContext, snapshot: &Snapshot) {
    let runtime = crate::meteorology::vertical::reconstruct_vertical_geometry(snapshot).unwrap();
    let view = runtime.runtime_view().unwrap();
    let preparer = pollster::block_on(SharedHeightPreparer::new(ctx)).unwrap();
    let source = SharedHeightSource::upload(ctx, snapshot, view).unwrap();
    let mut encoder = ctx.device.create_command_encoder(&Default::default());
    let target = preparer
        .initialize(
            ctx,
            &source,
            SharedHeightInitialization::RegionalMother,
            &mut encoder,
        )
        .unwrap();
    let uv = Arc::new(
        preparer
            .prepare(ctx, &source, &target, &mut encoder)
            .unwrap(),
    );
    assert!(matches!(
        SharedHeightWSource::upload(ctx, snapshot, view, uv),
        Err(MeteorologyCompositionError::Missing(
            "normalized interface W"
        ))
    ));
}

#[test]
fn test_deterministic_forward_device_dispatch_and_repeatability() {
    pollster::block_on(async {
        let snapshots = [
            analytic_snapshot(START_SECONDS, true),
            analytic_snapshot(START_SECONDS + 4, true),
        ];
        let native = snapshots.each_ref().map(|snapshot| {
            let mut motion = native_motion(snapshot, "#273 synthetic upward motion");
            motion.values.fill(-1.0);
            motion
        });
        let runtimes = [0, 1]
            .map(|i| reconstruct_vertical_geometry_with_motion(&snapshots[i], &native[i]).unwrap());
        let refs = runtimes.each_ref();
        let views = refs.map(|runtime| runtime.runtime_view().unwrap());
        let top = views[0].level(0, 0, 0).unwrap().height_agl_m;
        let expected_top =
            top - super::super::transport_boundary::original_top_margin_m(grid().nx).unwrap();
        assert!(expected_top < top);
        let config = config();
        let species = config.transport_settling.as_ref().unwrap().species.clone();
        let releases = releases(&species, top);
        let forcing = ForwardStepForcing::default();

        let mut runs: Vec<serde_json::Value> = Vec::new();
        for variant in ["first", "repeat", "predicted-w-fatal"] {
            let mut driver = driver(config.clone(), &releases, &species)
                .await
                .expect("required #273 WGSL adapter");
            driver.test_set_active_prefix(ACTIVE_PREFIX);
            let initial = driver.test_raw_particles().await;
            let ctx = driver.meteorology_context();
            let adapter = GpuAdapterEvidence::from_context(ctx);
            if std::env::var("FLEXPART_273_REQUIRE_HARDWARE").as_deref() == Ok("1") {
                assert_eq!(adapter.adapter_class, GpuAdapterClass::HardwareGpu);
            }
            let source = bracket(ctx, snapshots.each_ref(), refs);
            if variant == "first" {
                for field in [FieldId::WindU, FieldId::WindV] {
                    let mut incomplete = snapshots[0].clone();
                    incomplete.fields.retain(|entry| entry.id != field);
                    assert!(SharedHeightSource::upload(ctx, &incomplete, views[0]).is_err());
                }
                assert!(SharedHeightSource::upload(ctx, &snapshots[0], views[1]).is_err());
                assert_missing_normalized_w(ctx, &snapshots[0]);
                assert!(CanonicalMeteorologyBracket::new(snapshots.each_ref(), views).is_err());
                assert!(source.resolve_step_times(START_SECONDS + 3, 2).is_err());
            }
            let mut slot = CanonicalMeteorologySlot::default();
            let prepared = driver
                .prepare_canonical_meteorology(source, &mut slot)
                .unwrap();
            let owners = Arc::clone(prepared.resources());
            drop(prepared);
            if variant == "first" {
                let fresh = bracket(driver.meteorology_context(), snapshots.each_ref(), refs);
                assert!(driver
                    .prepare_canonical_meteorology(fresh, &mut slot)
                    .is_err());
                check_preflight(&mut driver, &owners, &initial).await;
            }
            if variant == "predicted-w-fatal" {
                TEST_QUERY_FAULT.with(|fault| fault.set(Some((2, 1))));
            }
            let result = driver.run_timestep(owners.as_ref(), &forcing).await;
            let trace = driver.test_operator_trace();
            let mut expected = vec!["release", "resident-petterssen", "ledger-audit"];
            let compaction = std::env::var("FLEXPART_GPU_COMPACTION").as_deref() == Ok("1");
            if compaction {
                expected.push("compaction");
            }
            assert_eq!(trace, expected);
            let (particles, status, metadata, values, queries) =
                driver.test_advection_state().await;
            let finalized = driver.finalize().await;
            if variant == "predicted-w-fatal" {
                assert_eq!(result.is_err(), compaction);
                assert!(matches!(
                    finalized,
                    Err(TimeLoopError::MassLedgerRejected { .. })
                ));
                assert_ne!(status[5 * (CAPACITY + 1)], 0);
                assert!(particles.iter().all(|p| !p.is_active()));
                assert!(driver.download_mass_ledger_balance().await.is_err());
                runs.push(json!({"variant":variant,"trace":trace,"status":status,"adapter":adapter,"error":finalized.unwrap_err().to_string()}));
                continue;
            }

            let result = result.unwrap();
            finalized.unwrap();
            assert_eq!(result.released_count, ACTIVE_PREFIX);
            assert_eq!(result.next_philox_counter, config.initial_philox_counter);
            assert_eq!(result.interpolation_alpha, 0.25);
            assert!(result.dry_deposition_probability.is_empty());
            assert!(result.wet_deposition_probability.is_empty());
            assert_eq!(metadata.len(), 6);
            assert_ne!(metadata[0].time, metadata[3].time);
            assert_eq!(queries[0].height_agl_m, top);
            assert_eq!(queries[CAPACITY].height_agl_m, expected_top);
            assert_eq!(particles[0].pos_z, expected_top);
            assert_ne!(queries[0].fraction_x, queries[CAPACITY].fraction_x);
            assert_eq!(queries[ACTIVE_PREFIX].active, 0);
            assert_eq!(queries[CAPACITY + ACTIVE_PREFIX].active, 0);
            assert!(status.chunks_exact(CAPACITY + 1).all(|batch| batch[0] == 0));
            let observed = [
                values[0],
                values[3 * CAPACITY],
                values[CAPACITY],
                values[4 * CAPACITY],
                particles[0].cell_x as f32 + particles[0].pos_x,
            ];
            assert_eq!(
                crate::gpu::compare_finite_values(
                    &[0.868, 1.1416, 0.125, 0.125, 4.8448],
                    &observed.map(f64::from),
                    crate::gpu::vertical::vertical_model_comparison_policy().unwrap(),
                )
                .unwrap()
                .verdict,
                crate::gpu::NumericalVerdict::Passed
            );
            assert_eq!(
                [
                    particles[0].turb_u,
                    particles[0].turb_v,
                    particles[0].turb_w
                ],
                [0.0; 3]
            );
            assert!(values[2 * CAPACITY] > 0.0 && values[5 * CAPACITY] > 0.0);
            assert!(particles[0].is_active());
            assert!(!particles[1].is_active());
            assert_eq!(
                bytemuck::cast_slice::<_, u8>(&particles[ACTIVE_PREFIX..]),
                bytemuck::cast_slice::<_, u8>(&initial[ACTIVE_PREFIX..])
            );

            let ledger_step = driver.download_mass_ledger_step().await.unwrap();
            let final_report = driver
                .run_timestep(owners.as_ref(), &forcing)
                .await
                .unwrap();
            assert_eq!(final_report.released_count, 0);
            assert_eq!(driver.test_operator_trace(), ["ledger-audit"]);
            driver.finalize().await.unwrap();
            let balance = driver.download_mass_ledger_balance().await.unwrap();
            assert_eq!(balance.species, [balance.total]);
            for (observed, expected) in [
                (balance.total.injected_kg, 12.0),
                (balance.total.airborne_kg, 6.0),
                (balance.total.horizontal_exit_kg, 6.0),
            ] {
                assert!((observed - expected).abs() <= expected * MASS_LEDGER_RELATIVE_TOLERANCE);
            }
            assert_eq!(
                crate::validation::mass_ledger::MassInventory {
                    injected_kg: 0.0,
                    airborne_kg: 0.0,
                    horizontal_exit_kg: 0.0,
                    ..balance.total
                },
                crate::validation::mass_ledger::MassInventory::default()
            );
            let final_particles = driver.test_raw_particles().await;
            let output = json!({"trace":trace,"particle_bytes":bytemuck::cast_slice::<_,u8>(&particles),
                "terminal_particle_bytes":bytemuck::cast_slice::<_,u8>(&final_particles),
                "status":status,"values":values,"queries":queries,"step":ledger_step,"balance":balance});
            if variant == "repeat" {
                assert!(
                    output == runs[0]["output"],
                    "scientific outputs differ between identical runs"
                );
            }
            // Device-owner identities in the metadata are intentionally unique across runs.
            runs.push(
                json!({"variant":variant,"output":output,"metadata":metadata,"adapter":adapter}),
            );
        }
        let root = std::path::Path::new("target/ci-gate/resident-advection-production");
        std::fs::create_dir_all(root).unwrap();
        let revision = std::process::Command::new("git")
            .args(["rev-parse", "HEAD"])
            .output()
            .unwrap();
        assert!(revision.status.success());
        let inputs = json!({"snapshots":snapshots,"native_motion":native,"releases":releases,"species":species,"capacity":CAPACITY,"active_prefix":ACTIVE_PREFIX,"start":START,"end":END,"dt_seconds":1,"top":top,"expected_top":expected_top,"velocity_to_grid_scale":"identity"});
        let normalized = serde_json::to_vec(&inputs).unwrap();
        std::fs::write(
            root.join("deterministic-forward-273-inputs.json"),
            &normalized,
        )
        .unwrap();
        let shader_sources = [
            "shared_height_uv.wgsl",
            "shared_height_w_remap.wgsl",
            "interior_w_slope.wgsl",
            "pass_completion.wgsl",
            "transport_particle_query.wgsl",
            "shared_height_wind_qualification.wgsl",
            "shared_height_wind_sample.wgsl",
            "advection_predictor_query.wgsl",
            "advection_corrector.wgsl",
            "mean_wind_height.wgsl",
            "advection_step_guard.wgsl",
            "exact_mass_sum.wgsl",
            "forward_mass_partial.wgsl",
            "forward_mass_combine.wgsl",
            "forward_mass_ledger.wgsl",
            "forward_release.wgsl",
        ];
        let shader_sha256 = shader_sources.map(|file| {
            let bytes = std::fs::read(std::path::Path::new("src/shaders").join(file)).unwrap();
            (file, format!("{:x}", Sha256::digest(bytes)))
        });
        let report = json!({"schema":"flexpart-gpu.deterministic-forward-mode","version":1,"status":"passed","candidate_revision":String::from_utf8(revision.stdout).unwrap().trim(),
            "inputs_sha256":format!("{:x}",Sha256::digest(&normalized)),"transport_shader_sha256":shader_sha256,"runs":runs});
        let variant = format!(
            "validation-{}-compaction-{}",
            std::env::var("FLEXPART_GPU_VALIDATION").unwrap_or_else(|_| "0".into()),
            std::env::var("FLEXPART_GPU_COMPACTION").unwrap_or_else(|_| "0".into())
        );
        std::fs::write(
            root.join(format!("deterministic-forward-273-{variant}.json")),
            serde_json::to_vec_pretty(&report).unwrap(),
        )
        .unwrap();
        eprintln!("DETERMINISTIC-FORWARD-273: actual Petterssen dispatch and stable ledger repeated; predictor W fatal preserved all particle bytes");
    });
}

#[path = "deterministic_forward_regional_x_tests.rs"]
mod regional_x_tests;
