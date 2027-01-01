#[path = "support/bracket_density.rs"]
mod bracket_density;
#[path = "support/gpu_context.rs"]
mod gpu_context;

use flexpart_gpu::gpu::buffers::wait_for_submitted_work;
use std::collections::BTreeMap;

use flexpart_gpu::coords::GridDomain;
use flexpart_gpu::gpu::GpuError;
use flexpart_gpu::io::TimeBoundsBehavior;
use flexpart_gpu::particles::{
    ParticleSpatialSortOptions, SpatialSortBounds, SpatialSortBoundsMode,
};
use flexpart_gpu::physics::VelocityToGridScale;
use flexpart_gpu::release::LegacyReleaseConfig;
use flexpart_gpu::simulation::{
    ForwardDepositionOperators, ForwardSpatialSortConfig, ForwardStepForcing, ForwardStepReport,
    ForwardTimeLoopConfig, ForwardTimeLoopDriver, MetTimeBracket, ParticleForcingField,
    TimeLoopError,
};
use flexpart_gpu::wind::{uniform_wind_field, SurfaceFields, WindFieldGrid};
use ndarray::Array1;

// WARP can crash when several forward tests create devices concurrently.
static GPU_TEST_LOCK: std::sync::Mutex<()> = std::sync::Mutex::new(());

fn lock_gpu_tests() -> std::sync::MutexGuard<'static, ()> {
    // Preserve the original failure if another test panics while holding the lock.
    GPU_TEST_LOCK
        .lock()
        .unwrap_or_else(std::sync::PoisonError::into_inner)
}

fn synthetic_wind_grid(nx: usize, ny: usize, nz: usize) -> WindFieldGrid {
    WindFieldGrid::new(
        nx,
        ny,
        nz,
        nz,
        nz,
        1.0,
        1.0,
        0.0,
        0.0,
        Array1::from_iter((0..nz).map(|k| k as f32)),
    )
}

fn synthetic_surface_fields(nx: usize, ny: usize) -> SurfaceFields {
    let mut surface = SurfaceFields::zeros(nx, ny);
    surface.surface_pressure_pa.fill(101_325.0);
    surface.u10_ms.fill(2.0);
    surface.v10_ms.fill(0.0);
    surface.temperature_2m_k.fill(290.0);
    surface.dewpoint_2m_k.fill(285.0);
    surface.precip_large_scale_mm_h.fill(0.0);
    surface.precip_convective_mm_h.fill(0.0);
    surface.sensible_heat_flux_w_m2.fill(0.0);
    surface.solar_radiation_w_m2.fill(0.0);
    surface.surface_stress_n_m2.fill(0.0);
    surface.friction_velocity_ms.fill(0.0);
    surface.convective_velocity_scale_ms.fill(0.0);
    surface.mixing_height_m.fill(1_000.0);
    surface.tropopause_height_m.fill(10_000.0);
    surface.inv_obukhov_length_per_m.fill(0.0);
    surface
}

#[test]
fn test_forward_timeloop_synthetic_uniform_wind_is_deterministic() {
    let _gpu_test_guard = lock_gpu_tests();
    let config = ForwardTimeLoopConfig {
        start_timestamp: "20240101000000".to_string(),
        end_timestamp: "20240101000002".to_string(),
        timestep_seconds: 1,
        time_bounds_behavior: TimeBoundsBehavior::Strict,
        velocity_to_grid_scale: VelocityToGridScale::IDENTITY,
        ..ForwardTimeLoopConfig::default()
    };

    let releases = vec![LegacyReleaseConfig {
        name: "synthetic_point".to_string(),
        start_time: "20240101000000".to_string(),
        end_time: "20240101000000".to_string(),
        lon: 10.0,
        lat: 5.0,
        z_min: 1.0,
        z_max: 1.0,
        mass_kg: 1.0,
        particle_count: 1,
        species_masses_kg: None,
        raw: BTreeMap::new(),
    }];
    let release_grid = GridDomain {
        xlon0: 0.0,
        ylat0: 0.0,
        dx: 1.0,
        dy: 1.0,
        nx: 64,
        ny: 64,
    };

    let mut driver = match gpu_context::open_owner(
        ForwardTimeLoopDriver::new_legacy_diagnostic(config, &releases, release_grid, 8),
        ForwardTimeLoopDriver::meteorology_context,
    ) {
        Ok(driver) => driver,
        Err(TimeLoopError::Gpu(GpuError::NoAdapter)) => return,
        Err(err) => panic!("driver initialization failed: {err}"),
    };

    let wind_grid = synthetic_wind_grid(64, 64, 16);
    let wind_t0 = uniform_wind_field(&wind_grid, 1.0, 0.0, 0.0);
    let wind_t1 = uniform_wind_field(&wind_grid, 3.0, 0.0, 0.0);
    let surface_t0 = synthetic_surface_fields(64, 64);
    let surface_t1 = synthetic_surface_fields(64, 64);
    let met = MetTimeBracket {
        canonical: None,
        wind_t0: &wind_t0,
        wind_t1: &wind_t1,
        surface_t0: &surface_t0,
        surface_t1: &surface_t1,
        time_t0_seconds: driver.current_time_seconds(),
        time_t1_seconds: driver.current_time_seconds() + 2,
    };

    let forcing = ForwardStepForcing::default();
    let reports = pollster::block_on(driver.run_legacy_diagnostic_to_end(&met, &forcing))
        .expect("timeloop run should succeed");

    assert_eq!(reports.len(), 3);
    assert_eq!(reports[0].released_count, 1);
    assert_eq!(reports[1].released_count, 0);
    assert_eq!(reports[2].released_count, 0);

    let expected_alpha = [0.0_f32, 0.5_f32, 1.0_f32];
    for (report, expected) in reports.iter().zip(expected_alpha) {
        assert!(
            (report.interpolation_alpha - expected).abs() < 1.0e-6,
            "unexpected interpolation alpha: got {}, expected {expected}",
            report.interpolation_alpha
        );
        assert!(
            report
                .dry_deposition_probability
                .iter()
                .all(|p| p.iter().all(|v| v.abs() < 1.0e-8)),
            "dry deposition should be zero for zero forcing"
        );
        assert!(
            report
                .wet_deposition_probability
                .iter()
                .all(|p| p.iter().all(|v| v.abs() < 1.0e-8)),
            "wet deposition should be zero for zero forcing"
        );
    }

    let released_slot = reports[0]
        .released_slots
        .first()
        .copied()
        .expect("one slot should be released in first step");
    let particle = driver
        .particle_store()
        .get(released_slot)
        .expect("released slot should still exist");
    assert!(particle.is_active());

    // Particle released at x=10 with u=[1..3] over 3 steps.
    // Pure advection yields x≈16, but Langevin turbulence adds stochastic
    // displacement. We verify the particle moved substantially in +x and
    // stayed near the initial y/z within turbulence bounds.
    assert!(
        particle.grid_x() > 12.0 && particle.grid_x() < 20.0,
        "particle should drift in +x direction: grid_x={}",
        particle.grid_x()
    );
    assert!(
        (particle.grid_y() - 5.0).abs() < 2.0,
        "y should stay near initial: grid_y={}",
        particle.grid_y()
    );
    assert!(
        particle.pos_z >= 0.0 && particle.pos_z < 16.0,
        "z should stay in domain: pos_z={}",
        particle.pos_z
    );
    assert!((particle.mass[0] - 1.0).abs() < 1.0e-6);
    eprintln!("TIMELOOP-FORWARD-175: WGSL deterministic transport executed");
}

#[test]
fn test_forward_timeloop_optional_spatial_sort_reorders_particle_slots() {
    let _gpu_test_guard = lock_gpu_tests();
    let config = ForwardTimeLoopConfig {
        start_timestamp: "20240101000000".to_string(),
        end_timestamp: "20240101000001".to_string(),
        timestep_seconds: 1,
        time_bounds_behavior: TimeBoundsBehavior::Strict,
        velocity_to_grid_scale: VelocityToGridScale::IDENTITY,
        spatial_sort: Some(ForwardSpatialSortConfig {
            interval_steps: 1,
            sort_options: ParticleSpatialSortOptions {
                bits_per_axis: 10,
                bounds_mode: SpatialSortBoundsMode::Explicit(SpatialSortBounds {
                    x_min: 0.0,
                    x_max: 64.0,
                    y_min: 0.0,
                    y_max: 64.0,
                    z_min: 0.0,
                    z_max: 1000.0,
                }),
                include_inverse_map: false,
            },
        }),
        ..ForwardTimeLoopConfig::default()
    };

    let releases = vec![
        LegacyReleaseConfig {
            name: "high_x".to_string(),
            start_time: "20240101000000".to_string(),
            end_time: "20240101000000".to_string(),
            lon: 30.0,
            lat: 5.0,
            z_min: 1.0,
            z_max: 1.0,
            mass_kg: 1.0,
            particle_count: 1,
            species_masses_kg: None,
            raw: BTreeMap::new(),
        },
        LegacyReleaseConfig {
            name: "low_x".to_string(),
            start_time: "20240101000000".to_string(),
            end_time: "20240101000000".to_string(),
            lon: 10.0,
            lat: 5.0,
            z_min: 1.0,
            z_max: 1.0,
            mass_kg: 1.0,
            particle_count: 1,
            species_masses_kg: None,
            raw: BTreeMap::new(),
        },
    ];
    let release_grid = GridDomain {
        xlon0: 0.0,
        ylat0: 0.0,
        dx: 1.0,
        dy: 1.0,
        nx: 64,
        ny: 64,
    };

    let mut driver = match gpu_context::open_owner(
        ForwardTimeLoopDriver::new_legacy_diagnostic(config, &releases, release_grid, 8),
        ForwardTimeLoopDriver::meteorology_context,
    ) {
        Ok(driver) => driver,
        Err(TimeLoopError::Gpu(GpuError::NoAdapter)) => return,
        Err(err) => panic!("driver initialization failed: {err}"),
    };

    let wind_grid = synthetic_wind_grid(64, 64, 16);
    let wind_t0 = uniform_wind_field(&wind_grid, 0.0, 0.0, 0.0);
    let wind_t1 = uniform_wind_field(&wind_grid, 0.0, 0.0, 0.0);
    let surface_t0 = synthetic_surface_fields(64, 64);
    let surface_t1 = synthetic_surface_fields(64, 64);
    let met = MetTimeBracket {
        canonical: None,
        wind_t0: &wind_t0,
        wind_t1: &wind_t1,
        surface_t0: &surface_t0,
        surface_t1: &surface_t1,
        time_t0_seconds: driver.current_time_seconds(),
        time_t1_seconds: driver.current_time_seconds() + 1,
    };

    let forcing = ForwardStepForcing::default();
    let reports = pollster::block_on(driver.run_legacy_diagnostic_to_end(&met, &forcing))
        .expect("timeloop run should succeed");
    assert_eq!(reports.len(), 2);

    let slot0 = driver.particle_store().get(0).expect("slot 0 exists");
    let slot1 = driver.particle_store().get(1).expect("slot 1 exists");
    assert_eq!(
        slot0.release_point, 1,
        "spatial sort should place low-x particle first"
    );
    assert_eq!(slot1.release_point, 0);
    eprintln!("TIMELOOP-SORT-175: WGSL spatial sort executed");
}

#[test]
fn test_forward_timeloop_operator_call_order_is_preserved() {
    // Source order covers commuting mass operators that final mass alone cannot distinguish.
    let source = include_str!("../src/simulation/timeloop/forward/operators.rs");
    let start = source
        .find("label: Some(\"forward_timeloop_step_encoder\")")
        .expect("forward encoder");
    let source = &source[start..];
    let mut offset = 0;
    for operation in [
        "encode_pbl_diagnosis(",
        // The original samples before the particle moves (advance_mod.f90:190-198, 520; #113).
        "encode_turbulence_sampling(",
        "encode_advection_dual_wind_gpu_with_kernel(",
        "encode_langevin_fused_gpu(",
        "encode_hanna_params_gpu_with_kernel(",
        "encode_update_particles_turbulence_langevin_gpu_with_hanna_output_and_kernel(",
        "encode_dry_deposition_probability_gpu_with_kernel(",
        "encode_wet_deposition_probability_gpu_with_kernel(",
        "encode_decay_gpu_with_kernel(",
        "encode_compaction_with_reorder(",
        "self.gpu_context.submit(",
    ] {
        assert_eq!(
            source.matches(operation).count(),
            1,
            "operator {operation} must occur exactly once in its preserved branch"
        );
        offset += source[offset..]
            .find(operation)
            .unwrap_or_else(|| panic!("missing/out-of-order {operation}"))
            + operation.len();
    }
    // The PBL call of both drivers is one shared function with two routes. The host route records the
    // host kernel once. The canonical route takes grids that the preparation of each analysis derived,
    // with one call of its own kernel. It never records the host kernel.
    let pbl_surface = include_str!("../src/gpu/meteorology/pbl_surface.rs");
    let pbl_preparation = include_str!("../src/gpu/meteorology/pbl_surface/preparation.rs");
    for (owner, kernel_call) in [
        (
            include_str!("../src/simulation/timeloop/meteorology.rs"),
            "encode_pbl_diagnostics_gpu_with_kernel(",
        ),
        (
            include_str!("../src/simulation/timeloop/meteorology.rs"),
            "surface.encode(context, times.current, diagnosis, encoder)",
        ),
        (pbl_preparation, "self.encode_derivation("),
        (pbl_preparation, "fn encode_derivation("),
        (
            include_str!("../src/simulation/timeloop/backward.rs"),
            "encode_pbl_diagnosis(",
        ),
    ] {
        assert_eq!(owner.matches(kernel_call).count(), 1, "{kernel_call}");
    }
    for canonical in [pbl_surface, pbl_preparation] {
        assert_eq!(canonical.matches("encode_pbl_diagnostics").count(), 0);
        assert_eq!(canonical.matches("pbl_diagnostics.wgsl").count(), 0);
    }
    assert_eq!(pbl_surface.matches("encode_derivation(").count(), 0);
    assert!(!source.contains("encode_pbl_diagnostics_gpu_with_kernel("));
    for caller in [
        source,
        include_str!("../src/simulation/timeloop/backward.rs"),
    ] {
        let place = |operation: &str| {
            let places: Vec<_> = caller.match_indices(operation).collect();
            assert_eq!(places.len(), 1, "{operation}");
            places[0].0
        };
        let sampling = place("encode_turbulence_sampling(");
        for transport in [
            "ResidentAdvectionStep::encode(",
            "encode_advection_dual_wind_gpu_with_kernel(",
        ] {
            assert!(sampling < place(transport), "{transport}");
        }
        assert_eq!(
            caller
                .matches(
                    "encode_update_particles_turbulence_langevin_gpu_with_hanna_output_and_kernel("
                )
                .count(),
            1
        );
        assert!(!caller.contains(
            "encode_update_particles_turbulence_langevin_gpu_with_hanna_buffer_and_kernel("
        ));
        for raw_handoff in [
            "hanna_output.buffer",
            "hanna_output.particle_count()",
            "hanna_params_output.buffer",
            "hanna_params_output.particle_count()",
        ] {
            assert!(
                !caller.contains(raw_handoff),
                "caller reconstructs {raw_handoff}"
            );
        }
    }
    let coordinator = include_str!("../src/simulation/timeloop/forward/timestep.rs");
    let mut offset = 0;
    for boundary in [
        "self.apply_spatial_sort_if_enabled()",
        ".inject_for_time(&timestamp, &mut self.particle_store)",
        "identity.assign_slots(",
        "self.particle_buffers.upload_particle_slots(",
        "self.prepare_meteorology(",
        "self.prepare_forcing(",
        "self.wait_for_pending_submission()",
        "self.submit_operators(",
        "self.pending_submission = Some(submission)",
        "self.pbl_write_index = 1 - self.pbl_write_index",
        "self.philox_counter = next_philox_counter",
        "let dry_probability =",
        ".download_probabilities(",
        "let wet_probability =",
        ".download_probabilities(",
        ".download_active_count(",
        "self.sync_store_from_gpu().await?",
        "let report = ForwardStepReport",
        "self.step_index += 1",
        ".saturating_add(",
    ] {
        offset += coordinator[offset..]
            .find(boundary)
            .unwrap_or_else(|| panic!("missing/out-of-order timestep boundary {boundary}"))
            + boundary.len();
    }
}

#[test]
fn test_forward_timeloop_transport_precedes_deposition_and_reports_precede_advance() {
    let _gpu_test_guard = lock_gpu_tests();
    check_transport_deposition_prefix(1, 0.3);
}

#[test]
fn test_forward_timeloop_dry_deposition_multiple_active_and_full_capacity() {
    let _gpu_test_guard = lock_gpu_tests();
    for particle_count in [1, 3, 8] {
        check_transport_deposition_prefix(particle_count, 0.0);
    }
}

#[test]
fn test_forward_timeloop_mixed_deposition_multiple_active_and_full_capacity() {
    let _gpu_test_guard = lock_gpu_tests();
    for particle_count in [1, 3, 8] {
        check_transport_deposition_prefix(particle_count, 0.3);
    }
}

fn check_transport_deposition_prefix(particle_count: usize, wet_coefficient_s_inv: f32) {
    let _ = env_logger::builder().is_test(true).try_init();
    use flexpart_gpu::simulation::ParticleForcingField;

    let releases = vec![LegacyReleaseConfig {
        name: "order_probe".to_string(),
        start_time: "20240101000000".to_string(),
        end_time: "20240101000000".to_string(),
        lon: 10.0,
        lat: 5.0,
        z_min: 1.0,
        z_max: 1.0,
        mass_kg: 1.0,
        particle_count: particle_count as u64,
        species_masses_kg: None,
        raw: BTreeMap::new(),
    }];
    let grid = GridDomain {
        xlon0: 0.0,
        ylat0: 0.0,
        dx: 1.0,
        dy: 1.0,
        nx: 64,
        ny: 64,
    };
    let config = ForwardTimeLoopConfig {
        start_timestamp: "20240101000000".to_string(),
        end_timestamp: "20240101000001".to_string(),
        dry_reference_height_m: 2.0,
        time_bounds_behavior: TimeBoundsBehavior::Strict,
        ..ForwardTimeLoopConfig::default()
    };
    // Required regression: missing device execution must fail, never become a successful skip.
    let mut driver = gpu_context::open_owner(
        ForwardTimeLoopDriver::new_legacy_diagnostic(config, &releases, grid, 8),
        ForwardTimeLoopDriver::meteorology_context,
    )
    .expect("order regression requires a WGSL adapter");
    let start = driver.current_time_seconds();
    let wind_grid = synthetic_wind_grid(64, 64, 64);
    let still = uniform_wind_field(&wind_grid, 0.0, 0.0, 0.0);
    let upward = uniform_wind_field(&wind_grid, 0.0, 0.0, 10.0);
    let surface = synthetic_surface_fields(64, 64);
    let forcing = ForwardStepForcing {
        settling_enabled: false,
        dry_deposition_velocity_m_s: vec![ParticleForcingField::Uniform(0.8)],
        wet_scavenging_coefficient_s_inv: vec![ParticleForcingField::Uniform(
            wet_coefficient_s_inv,
        )],
        wet_precipitating_fraction: ParticleForcingField::Uniform(0.5),
        decay_constant_s_inv: vec![0.1],
        rho_grad_over_rho: 0.0,
    };
    let mut expected_mass = 1.0_f32 / particle_count as f32;
    for (index, wind) in [&still, &upward].into_iter().enumerate() {
        let met = MetTimeBracket {
            canonical: None,
            wind_t0: wind,
            wind_t1: wind,
            surface_t0: &surface,
            surface_t1: &surface,
            time_t0_seconds: start + index as i64,
            time_t1_seconds: start + index as i64 + 1,
        };
        let report = pollster::block_on(driver.run_legacy_diagnostic_timestep(&met, &forcing))
            .expect("GPU step");
        assert_eq!(report.step_index, index);
        assert_eq!(report.simulation_time_seconds, start + index as i64);
        assert_eq!(report.timestamp, format!("2024010100000{index}"));
        assert_eq!(
            report.released_count,
            if index == 0 { particle_count } else { 0 }
        );
        assert_eq!(driver.particle_store().active_count(), particle_count);
        assert_eq!(driver.current_time_seconds(), start + index as i64 + 1);
        let dry_probability = if index == 0 {
            1.0 - (-0.2_f32).exp()
        } else {
            0.0
        };
        let wet_probability = 0.5 * (1.0 - (-wet_coefficient_s_inv).exp());
        assert!((report.dry_deposition_probability[0][0] - dry_probability).abs() < 1.0e-5);

        expected_mass *= (1.0 - dry_probability) * (1.0 - wet_probability) * (-0.1_f32).exp();
        let particle = driver.particle_store().get(0).expect("released particle");
        for slot in 0..particle_count {
            let active = driver.particle_store().get(slot).expect("active prefix");
            assert!((active.mass[0] - expected_mass).abs() < 1.0e-5);
            assert!((report.dry_deposition_probability[slot][0] - dry_probability).abs() < 1.0e-5);
            if wet_coefficient_s_inv > 0.0 {
                assert!(
                    (report.wet_deposition_probability[slot][0] - wet_probability).abs() < 1.0e-5
                );
            } else {
                assert!(report.wet_deposition_probability.is_empty());
            }
        }
        eprintln!("DRY-FORWARD-135: capacity=8 active={particle_count} compaction={} step={index} dt=1 href=2 vdep=0.8 wet_lambda={wet_coefficient_s_inv} wet_fraction=0.5 decay=0.1 mass={} dry={:?} wet={:?}", std::env::var("FLEXPART_GPU_COMPACTION").unwrap_or_default(), particle.mass[0], report.dry_deposition_probability, report.wet_deposition_probability);
        if wet_coefficient_s_inv > 0.0 {
            eprintln!("WET-FORWARD-138: capacity=8 active={particle_count} compaction={} step={index} dt=1 href=2 vdep=0.8 wet_lambda={wet_coefficient_s_inv} wet_fraction=0.5 decay=0.1 masses={:?} dry={:?} wet={:?}", std::env::var("FLEXPART_GPU_COMPACTION").unwrap_or_default(), driver.particle_store().as_slice().iter().map(|p| p.mass).collect::<Vec<_>>(), report.dry_deposition_probability, report.wet_deposition_probability);
        }
        if index == 1 {
            assert!(
                particle.pos_z > 4.0,
                "transport must precede the dry-deposition height check"
            );
        }
    }
    assert!(!driver.has_remaining_steps());
    let met = MetTimeBracket {
        canonical: None,
        wind_t0: &upward,
        wind_t1: &upward,
        surface_t0: &surface,
        surface_t1: &surface,
        time_t0_seconds: start,
        time_t1_seconds: start + 3,
    };
    assert!(matches!(
        pollster::block_on(driver.run_legacy_diagnostic_timestep(&met, &forcing)),
        Err(TimeLoopError::SimulationComplete)
    ));
    assert_eq!(driver.current_time_seconds(), start + 2);
    pollster::block_on(driver.finalize()).expect("finalize");
    eprintln!("TIMELOOP-ORDER-126: WGSL transport/deposition/decay executed; inclusive end and report/advance verified");
}

#[test]
fn test_forward_timeloop_deferred_readback_preserves_gpu_output_and_cached_host_mass() {
    let _gpu_test_guard = lock_gpu_tests();
    use flexpart_gpu::gpu::{ConcentrationGridShape, ConcentrationGriddingParams};
    let config = ForwardTimeLoopConfig {
        start_timestamp: "20240101000000".to_string(),
        end_timestamp: "20240101000002".to_string(),
        sync_particle_store_each_step: false,
        collect_deposition_probabilities_each_step: false,
        ..ForwardTimeLoopConfig::default()
    };
    let releases = vec![LegacyReleaseConfig {
        name: "deferred".to_string(),
        start_time: "20240101000000".to_string(),
        end_time: "20240101000000".to_string(),
        lon: 10.0,
        lat: 5.0,
        z_min: 1.0,
        z_max: 1.0,
        mass_kg: 1.0,
        particle_count: 1,
        species_masses_kg: None,
        raw: BTreeMap::new(),
    }];
    let grid = GridDomain {
        xlon0: 0.0,
        ylat0: 0.0,
        dx: 1.0,
        dy: 1.0,
        nx: 64,
        ny: 64,
    };
    let mut driver = gpu_context::open_owner(
        ForwardTimeLoopDriver::new_legacy_diagnostic(config, &releases, grid, 8),
        ForwardTimeLoopDriver::meteorology_context,
    )
    .expect("deferred output regression requires a WGSL adapter");
    let start = driver.current_time_seconds();
    let wind = uniform_wind_field(&synthetic_wind_grid(64, 64, 16), 1.0, 0.0, 0.0);
    let surface = synthetic_surface_fields(64, 64);
    let met = MetTimeBracket {
        canonical: None,
        wind_t0: &wind,
        wind_t1: &wind,
        surface_t0: &surface,
        surface_t1: &surface,
        time_t0_seconds: start,
        time_t1_seconds: start + 2,
    };
    let forcing = ForwardStepForcing {
        decay_constant_s_inv: vec![0.1],
        ..ForwardStepForcing::default()
    };
    let reports = pollster::block_on(driver.run_legacy_diagnostic_to_end(&met, &forcing))
        .expect("deferred forward run");
    assert_eq!(reports.len(), 3);
    assert!(reports.iter().all(
        |r| r.dry_deposition_probability.is_empty() && r.wet_deposition_probability.is_empty()
    ));
    // Finalize drains the device, but never refreshes the intentionally cached host mass.
    assert_eq!(
        driver.particle_store().get(0).expect("host particle").mass[0],
        1.0
    );
    let output = pollster::block_on(driver.accumulate_concentration_grid(
        ConcentrationGridShape {
            nx: 64,
            ny: 64,
            nz: 16,
        },
        ConcentrationGriddingParams::default(),
    ))
    .expect("explicit GPU output boundary");
    assert_eq!(output.particle_count_per_cell.iter().sum::<u32>(), 1);
    assert!((output.concentration_mass_kg.iter().sum::<f32>() - (-0.3_f32).exp()).abs() < 2.0e-6);
    assert_eq!(
        driver.particle_store().get(0).expect("host particle").mass[0],
        1.0
    );
    pollster::block_on(driver.finalize()).expect("idempotent finalize");
    eprintln!("TIMELOOP-DEFERRED-126: WGSL output observes three decay steps; host cache remains unchanged");
}

#[test]
fn test_forward_timeloop_preparation_errors_preserve_release_and_retry_state() {
    use flexpart_gpu::io::TemporalInterpolationError;
    use flexpart_gpu::simulation::ParticleForcingField;

    let _gpu_test_guard = lock_gpu_tests();
    let config = ForwardTimeLoopConfig {
        start_timestamp: "20240101000000".to_string(),
        end_timestamp: "20240101000000".to_string(),
        time_bounds_behavior: TimeBoundsBehavior::Strict,
        ..ForwardTimeLoopConfig::default()
    };
    let releases = vec![LegacyReleaseConfig {
        name: "error_retry".to_string(),
        start_time: config.start_timestamp.clone(),
        end_time: config.end_timestamp.clone(),
        lon: 10.0,
        lat: 5.0,
        z_min: 1.0,
        z_max: 1.0,
        mass_kg: 1.0,
        particle_count: 1,
        species_masses_kg: None,
        raw: BTreeMap::new(),
    }];
    let grid = GridDomain {
        xlon0: 0.0,
        ylat0: 0.0,
        dx: 1.0,
        dy: 1.0,
        nx: 64,
        ny: 64,
    };
    let mut driver = gpu_context::open_owner(
        ForwardTimeLoopDriver::new_legacy_diagnostic(config, &releases, grid, 8),
        ForwardTimeLoopDriver::meteorology_context,
    )
    .expect("error/retry regression requires a WGSL adapter");
    let start = driver.current_time_seconds();
    let wind = uniform_wind_field(&synthetic_wind_grid(64, 64, 16), 0.0, 0.0, 0.0);
    let surface = synthetic_surface_fields(64, 64);
    let mut met = MetTimeBracket {
        canonical: None,
        wind_t0: &wind,
        wind_t1: &wind,
        surface_t0: &surface,
        surface_t1: &surface,
        time_t0_seconds: start,
        time_t1_seconds: start,
    };
    let forcing = ForwardStepForcing {
        decay_constant_s_inv: vec![0.1],
        ..ForwardStepForcing::default()
    };
    assert!(matches!(
        pollster::block_on(driver.run_legacy_diagnostic_timestep(&met, &forcing)),
        Err(TimeLoopError::Temporal(
            TemporalInterpolationError::InvalidTimeBracket { .. }
        ))
    ));
    // Release precedes meteorology validation in the original driver; errors do not roll it back.
    assert_eq!(driver.current_time_seconds(), start);
    assert_eq!(driver.particle_store().active_count(), 1);
    assert_eq!(
        driver
            .particle_store()
            .get(0)
            .expect("released particle")
            .mass[0],
        1.0
    );

    met.time_t1_seconds = start + 1;
    let invalid_species = ForwardStepForcing {
        wet_scavenging_coefficient_s_inv: Vec::new(),
        ..forcing.clone()
    };
    assert!(matches!(
        pollster::block_on(driver.run_legacy_diagnostic_timestep(&met, &invalid_species)),
        Err(TimeLoopError::ForcingLengthMismatch {
            field: "wet_scavenging_coefficient_s_inv",
            expected: 1,
            actual: 0
        })
    ));
    let invalid_slots = ForwardStepForcing {
        dry_deposition_velocity_m_s: vec![ParticleForcingField::PerParticle(vec![0.8; 7])],
        ..forcing.clone()
    };
    assert!(matches!(
        pollster::block_on(driver.run_legacy_diagnostic_timestep(&met, &invalid_slots)),
        Err(TimeLoopError::ForcingLengthMismatch {
            field: "dry_deposition_velocity_m_s",
            expected: 8,
            actual: 7
        })
    ));
    assert_eq!(driver.current_time_seconds(), start);
    assert_eq!(driver.particle_store().active_count(), 1);
    assert_eq!(
        driver
            .particle_store()
            .get(0)
            .expect("released particle")
            .mass[0],
        1.0
    );

    let report = pollster::block_on(driver.run_legacy_diagnostic_timestep(&met, &forcing))
        .expect("retry GPU step");
    assert_eq!(report.step_index, 0);
    assert_eq!(report.simulation_time_seconds, start);
    assert_eq!(report.timestamp, "20240101000000");
    assert_eq!(report.released_count, 0);
    assert!(report.released_slots.is_empty());
    assert_eq!(report.active_particle_count, 1);
    assert!(
        (driver
            .particle_store()
            .get(0)
            .expect("released particle")
            .mass[0]
            - (-0.1_f32).exp())
        .abs()
            < 1.0e-5
    );
    assert_eq!(driver.current_time_seconds(), start + 1);
    assert!(!driver.has_remaining_steps());
    pollster::block_on(driver.finalize()).expect("finalize");
    eprintln!("TIMELOOP-ERROR-126: bracket/species/slot errors preserve clock and release state; one WGSL retry executed");
}

#[test]
fn test_forward_timeloop_verified_release_injection_production() {
    use flexpart_gpu::config::SpeciesConfig;
    use flexpart_gpu::gpu::meteorology::pbl_surface::preparation::{
        PblSurfacePreparer, PblSurfaceSource,
    };
    use flexpart_gpu::gpu::shared_height_density::SharedHeightDensitySource;
    use flexpart_gpu::gpu::{shared_height::*, shared_height_w::*};
    use flexpart_gpu::meteorology::{
        vertical::*, FieldId, SignConvention, Snapshot, TemporalKind, Unit, VerticalStaggering,
    };
    use flexpart_gpu::particles::Particle;
    use flexpart_gpu::release::{
        AllocationPolicy, ReleaseAllocation, ReleaseAllocationReceipt, ReleaseGeometry,
        ReleaseHeight, ReleaseHeightRef, ReleaseHorizontalRef, ReleaseInventory, ReleaseProfile,
        ReleaseQuantity, ReleaseSource, ReleaseSpec, ReleaseSpecFields, ReleaseTime,
    };
    use flexpart_gpu::release_injection::ReleaseAllocationInput;
    use flexpart_gpu::simulation::{
        CanonicalMeteorologyBracket, CanonicalMeteorologySlot, ForwardTimeLoopMode,
        ParticleForcingField, TransportSettlingConfig,
    };
    use serde_json::{json, Value};
    use sha2::{Digest, Sha256};
    use std::{path::Path, sync::Arc};

    let _gpu_test_guard = lock_gpu_tests();
    let species: Vec<SpeciesConfig> = ["A", "B"]
        .map(|name| serde_json::from_value(json!({"name":name,"raw":{"pdensity":"-1"}})).unwrap())
        .to_vec();
    let at = |stamp| ReleaseTime::parse_utc(stamp).unwrap();
    let window = |start, end| ReleaseProfile::UniformWindow {
        start: at(start),
        end: at(end),
    };
    let make = |id: &str, profile, count, mass_a, mass_b, seed| {
        ReleaseSpec::new(ReleaseSpecFields {
            id: id.into(),
            profile,
            horizontal_ref: ReleaseHorizontalRef::GeographicWgs84Degrees,
            geometry: ReleaseGeometry::from_bounds(6.25, 6.50, 50.25, 50.40),
            height: ReleaseHeight::from_bounds(ReleaseHeightRef::Agl, 100.0, 150.0),
            inventories: vec![
                ReleaseInventory {
                    species_id: "A".into(),
                    mass_slot: 0,
                    quantity: ReleaseQuantity::Mass { kg: mass_a },
                    conversion: None,
                },
                ReleaseInventory {
                    species_id: "B".into(),
                    mass_slot: 1,
                    quantity: ReleaseQuantity::Mass { kg: mass_b },
                    conversion: None,
                },
            ],
            particle_count: count,
            sampling_seed: seed,
            source: ReleaseSource::ExplicitV1 {
                source_id: "issue-27-injection-fixture".into(),
            },
        })
        .unwrap()
    };
    let releases = vec![
        make(
            "window",
            window("20240101000000", "20240101000003"),
            7,
            8.0,
            2.0,
            Some(91),
        ),
        make(
            "small-window",
            window("20240101000001", "20240101000003"),
            3,
            0.0,
            3.0e-8,
            Some(19),
        ),
        make(
            "instant",
            ReleaseProfile::Instant {
                at: at("20240101000001"),
            },
            4,
            0.1,
            0.2,
            None,
        ),
    ];
    let policy = AllocationPolicy::ExplicitReleaseCountsEqualMassV1;
    let allocation = ReleaseAllocation::new(&releases, &species, policy).unwrap();
    assert!(allocation.total.relative_residual <= 1e-6);
    assert!(allocation
        .releases
        .iter()
        .flat_map(|r| &r.lanes)
        .all(|lane| lane.relative_residual <= 1e-6));
    // The last release still belongs to +4 s. Give that release an outgoing transport interval.
    let config = ForwardTimeLoopConfig {
        start_timestamp: "20240101000000".into(),
        end_timestamp: "20240101000006".into(),
        timestep_seconds: 2,
        transport_settling: Some(TransportSettlingConfig {
            species: species.clone(),
            ..Default::default()
        }),
        velocity_to_grid_scale: VelocityToGridScale {
            x_grid_per_meter: 0.01,
            y_grid_per_meter: 0.0,
            z_grid_per_meter: 1.0,
            ..VelocityToGridScale::IDENTITY
        },
        sync_particle_store_each_step: false,
        ..Default::default()
    };
    let grid = GridDomain {
        xlon0: 6.,
        ylat0: 50.,
        dx: 0.25,
        dy: 0.25,
        nx: 8,
        ny: 4,
    };
    let start = at("20240101000000").unix_seconds();
    let snapshot = |seconds| {
        let mut s: Snapshot = serde_json::from_str(include_str!(
            "../fixtures/vertical/synthetic-column-v1.json"
        ))
        .unwrap();
        s.horizontal_grid.nx = 8;
        s.horizontal_grid.ny = 4;
        for f in &mut s.fields {
            f.shape[0] = 8;
            f.shape[1] = 4;
            f.values = f.values.iter().flat_map(|v| [*v; 32]).collect();
            if f.time.kind != TemporalKind::Static {
                f.time.valid_time_epoch_seconds = seconds;
            }
        }
        s.fields
            .iter_mut()
            .find(|f| f.id == FieldId::SurfacePressure)
            .unwrap()
            .values
            .fill(101_325.0);
        let template = s
            .fields
            .iter()
            .find(|f| f.id == FieldId::Temperature)
            .unwrap()
            .clone();
        let surface_template = s
            .fields
            .iter()
            .find(|f| f.id == FieldId::Temperature2m)
            .unwrap()
            .clone();
        for (id, value, sign, mut field) in [
            (
                FieldId::WindU,
                0.5,
                SignConvention::PositiveEastward,
                template.clone(),
            ),
            (
                FieldId::WindV,
                0.125,
                SignConvention::PositiveNorthward,
                template,
            ),
            (
                FieldId::WindU10m,
                0.5,
                SignConvention::PositiveEastward,
                surface_template.clone(),
            ),
            (
                FieldId::WindV10m,
                0.125,
                SignConvention::PositiveNorthward,
                surface_template.clone(),
            ),
        ] {
            field.id = id;
            field.unit = Unit::MeterPerSecond;
            field.sign = sign;
            field.values.fill(value);
            s.fields.push(field);
        }
        for (id, value) in [
            (FieldId::SurfaceStressEastward, 0.2),
            (FieldId::SurfaceStressNorthward, 0.1),
            (FieldId::SensibleHeatFlux, 32.0),
            (FieldId::SurfaceSolarRadiation, 80.0),
        ] {
            let spec = flexpart_gpu::meteorology::FIELD_SPECS
                .iter()
                .find(|field| field.id == id)
                .unwrap();
            let mut field = surface_template.clone();
            (field.id, field.unit, field.sign) = (id, spec.unit, spec.sign);
            field.values.fill(value);
            s.fields.push(field);
        }
        s
    };
    let snapshots = [snapshot(start), snapshot(start + 6)];
    let native = NativeVerticalMotion {
        kind: NativeVerticalMotionKind::PressureVelocityOmega,
        unit: NativeVerticalMotionUnit::PascalPerSecond,
        sign: NativeVerticalMotionSign::PositivePressureIncreasing,
        vertical_staggering: VerticalStaggering::LevelInterface,
        values: vec![0.0; 8 * 4 * 4],
        provenance: NativeVerticalMotionProvenance {
            source_id: "issue-27-synthetic".into(),
        },
    };
    let runtimes = snapshots
        .each_ref()
        .map(|s| reconstruct_vertical_geometry_with_motion(s, &native).unwrap());
    let wind = uniform_wind_field(&synthetic_wind_grid(8, 4, 3), 0.0, 0.0, 0.0);
    let surface = synthetic_surface_fields(8, 4);
    let forcing = ForwardStepForcing {
        dry_deposition_velocity_m_s: vec![ParticleForcingField::Uniform(0.0); 2],
        wet_scavenging_coefficient_s_inv: vec![ParticleForcingField::Uniform(0.0); 2],
        decay_constant_s_inv: vec![0.0; 2],
        ..Default::default()
    };
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("target/ci-gate/release-injection");
    std::fs::create_dir_all(&root).unwrap();
    let fixture = tempfile::Builder::new()
        .prefix("run-")
        .tempdir_in(&root)
        .unwrap();
    let python = std::env::var_os("PYTHON")
        .unwrap_or_else(|| if cfg!(windows) { "python" } else { "python3" }.into());
    let script = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("scripts/provenance/allocation_receipt_fixture.py");
    let upstream = fixture.path().join("producer");
    let upstream_case = upstream.join("DEMO-001");
    std::fs::create_dir_all(&upstream_case).unwrap();
    let mut fresh_rows = Vec::new();
    let build = |source: ReleaseAllocationInput<'_>,
                 releases: &[ReleaseSpec],
                 species: &[SpeciesConfig]| {
        let mut config = config.clone();
        config.transport_settling.as_mut().unwrap().species = species.to_vec();
        gpu_context::open_owner(
            ForwardTimeLoopDriver::new_with_allocation(
                config,
                releases,
                species,
                grid.clone(),
                16,
                ForwardTimeLoopMode::Standard,
                source,
            ),
            ForwardTimeLoopDriver::meteorology_context,
        )
    };
    let run = |mut driver: ForwardTimeLoopDriver, mode: &str| {
        let mut slot = CanonicalMeteorologySlot::default();
        let ctx = driver.meteorology_context();
        let views = runtimes.each_ref().map(|r| r.runtime_view().unwrap());
        let prep = pollster::block_on(SharedHeightPreparer::new(ctx)).unwrap();
        let wp = pollster::block_on(SharedHeightWPreparer::new(ctx)).unwrap();
        let sources =
            [0, 1].map(|i| SharedHeightSource::upload(ctx, &snapshots[i], views[i]).unwrap());
        let mut encoder = ctx.device.create_command_encoder(&Default::default());
        let target = prep
            .initialize(
                ctx,
                &sources[0],
                SharedHeightInitialization::RegionalMother,
                &mut encoder,
            )
            .unwrap();
        let uv = sources.map(|s| Arc::new(prep.prepare(ctx, &s, &target, &mut encoder).unwrap()));
        let w = [0, 1].map(|i| {
            let s = SharedHeightWSource::upload(ctx, &snapshots[i], views[i], Arc::clone(&uv[i]))
                .unwrap();
            Arc::new(wp.prepare(ctx, &s, &mut encoder).unwrap())
        });
        let pbl_preparer = PblSurfacePreparer::new(ctx);
        let pbl = [0, 1].map(|i| {
            let columns =
                SharedHeightDensitySource::upload(ctx, &snapshots[i], views[i], Arc::clone(&uv[i]))
                    .unwrap();
            let source = PblSurfaceSource::upload(ctx, &snapshots[i], &columns).unwrap();
            Arc::new(pbl_preparer.prepare(ctx, source, &mut encoder).unwrap())
        });
        ctx.queue.submit(Some(encoder.finish()));
        let density = bracket_density::prepared_density(ctx, snapshots.each_ref(), views, &uv);
        for analysis in &pbl {
            pollster::block_on(analysis.release_native_uploads(ctx)).unwrap();
        }
        let bracket = CanonicalMeteorologyBracket::from_shared_height_vector(
            snapshots.each_ref(),
            views,
            uv,
            w,
        )
        .and_then(|bracket| bracket.with_air_density(density))
        .and_then(|bracket| bracket.with_pbl_surface(pbl))
        .unwrap();
        let prepared = driver
            .prepare_canonical_meteorology(bracket, &mut slot)
            .unwrap();
        let owners = Arc::clone(prepared.resources());
        drop(prepared);
        let met = MetTimeBracket {
            canonical: Some(&owners),
            wind_t0: &wind,
            wind_t1: &wind,
            surface_t0: &surface,
            surface_t1: &surface,
            time_t0_seconds: start,
            time_t1_seconds: start + 6,
        };
        let mut observed = Vec::new();
        for tick in [start, start + 2, start + 4, start + 6] {
            let report = pollster::block_on(driver.run_timestep(&met, &forcing)).unwrap();
            let batch = pollster::block_on(driver.download_last_release()).unwrap();
            assert_eq!(report.released_count, batch.len());
            for particle in &batch {
                let expected = allocation
                    .logical_particle(u64::from(particle.logical_identity().unwrap().index()))
                    .unwrap();
                assert_eq!(
                    start + 2 * ((expected.release_time.unix_seconds() - start + 1) / 2),
                    tick
                );
                assert_eq!(particle.time_mem as i64, tick);
                assert_eq!(
                    particle.mass.map(f32::to_bits),
                    expected.mass_kg.map(f32::to_bits)
                );
                assert!((1.0..=2.0).contains(&(particle.cell_x as f32 + particle.pos_x)));
                assert!((1.0..=1.6).contains(&(particle.cell_y as f32 + particle.pos_y)));
                assert!((100.0..=150.0).contains(&particle.pos_z));
                if let Some(seed) = releases[expected.release_ordinal as usize].sampling_seed {
                    use flexpart_gpu::particle_identity::{
                        LogicalParticleId, LogicalParticlePopulation,
                    };
                    use flexpart_gpu::physics::{
                        philox4x32_uniforms, LogicalPhiloxLayout, ParticlePhiloxProcess,
                    };
                    let layout = LogicalPhiloxLayout::new(
                        LogicalParticlePopulation::new(allocation.total_logical_particles).unwrap(),
                        ParticlePhiloxProcess::ReleaseSampling,
                    )
                    .unwrap();
                    let address = layout
                        .counter(
                            config.initial_philox_counter,
                            0,
                            LogicalParticleId::new(expected.logical_index).unwrap(),
                            0,
                        )
                        .unwrap();
                    let uniforms = philox4x32_uniforms(
                        address,
                        [
                            config.philox_key[0] ^ seed as u32,
                            config.philox_key[1] ^ (seed >> 32) as u32,
                        ],
                    );
                    assert!(
                        (particle.cell_x as f32 + particle.pos_x - (1.0 + uniforms[0])).abs()
                            <= 1e-6
                    );
                    assert!(
                        (particle.cell_y as f32 + particle.pos_y - (1.0 + 0.6 * uniforms[1])).abs()
                            <= 1e-6
                    );
                    assert!((particle.pos_z - (100.0 + 50.0 * uniforms[2])).abs() <= 2e-5);
                }
            }
            observed.extend(batch);
        }
        pollster::block_on(driver.finalize()).unwrap();
        let admission = driver.admitted_release_allocation().unwrap();
        let summary = admission
            .injection_summary(
                &observed,
                config.philox_key,
                config.initial_philox_counter,
                driver.meteorology_context().adapter_info(),
            )
            .unwrap();
        assert_eq!(summary["injected_count"], 14);
        // Aggregate count and mass cannot hide a wrong release, species or member.
        let corrupted = |change: &dyn Fn(&mut Vec<Particle>)| {
            let mut rows = observed.clone();
            change(&mut rows);
            admission.injection_summary(
                &rows,
                config.philox_key,
                config.initial_philox_counter,
                driver.meteorology_context().adapter_info(),
            )
        };
        let release = |ordinal: i32| {
            observed
                .iter()
                .position(|p| p.release_point == ordinal)
                .unwrap()
        };
        let (window, small, instant) = (release(0), release(1), release(2));
        let changes: [(&str, &dyn Fn(&mut Vec<Particle>)); 7] = [
            ("swapped species lanes", &|rows: &mut Vec<Particle>| {
                rows[window].mass.swap(0, 1)
            }),
            ("swapped release masses", &|rows: &mut Vec<Particle>| {
                let mass = rows[window].mass;
                rows[window].mass = rows[instant].mass;
                rows[instant].mass = mass;
            }),
            ("swapped release ordinals", &|rows: &mut Vec<Particle>| {
                rows[window].release_point = 2;
                rows[instant].release_point = 0;
            }),
            ("small inventory moved to slot 0", &|rows: &mut Vec<
                Particle,
            >| {
                rows[small].mass.swap(0, 1);
            }),
            ("missing member", &|rows: &mut Vec<Particle>| {
                rows.remove(small);
            }),
            ("repeated member", &|rows: &mut Vec<Particle>| {
                rows[window] = rows[instant]
            }),
            ("release before the nominal instant", &|rows: &mut Vec<
                Particle,
            >| {
                rows[instant].time_mem = i32::try_from(start).unwrap();
            }),
        ];
        for (name, change) in changes {
            assert!(
                matches!(
                    corrupted(change),
                    Err(
                        flexpart_gpu::release_injection::ReleaseInjectionError::InjectionEvidence(
                            _
                        )
                    )
                ),
                "accepted {name}"
            );
        }
        assert_eq!(summary["releases"][1]["lanes"][1]["requested_kg"], 3.0e-8);
        assert!(
            summary["releases"][1]["lanes"][1]["injected_kg"]
                .as_f64()
                .unwrap()
                > 0.0
        );
        let mode_root = fixture.path().join(mode).join("DEMO-001");
        std::fs::create_dir_all(&mode_root).unwrap();
        for (name, bytes) in [
            ("release-specs.json", admission.release_specs_bytes()),
            ("species-table.json", admission.species_table_bytes()),
            ("allocation.json", admission.allocation_bytes()),
        ] {
            std::fs::write(mode_root.join(name), bytes).unwrap();
        }
        std::fs::write(
            mode_root.join("injection-summary.json"),
            serde_json::to_vec_pretty(&summary).unwrap(),
        )
        .unwrap();
        std::fs::write(
            mode_root.join("meteorology.json"),
            serde_json::to_vec(&json!({"snapshots":snapshots,"native":native})).unwrap(),
        )
        .unwrap();
        std::fs::write(mode_root.join("case.json"),serde_json::to_vec(&json!({"schema_version":2,"case_id":"DEMO-001","description":"#27 overlapping release integration", "timestep_seconds":2,"key":config.philox_key,"counter":config.initial_philox_counter})).unwrap()).unwrap();
        // The shared GPU evidence schema requires an actual device identity. Its paired
        // comparison field is intentionally unevaluated for this analytical #169 check.
        use flexpart_gpu::gpu::{
            ComparisonEvidence, GpuAdapterEvidence, GpuCalculationEvidence, GpuCalculationPath,
            GpuCandidateEvidence, GpuEvidenceSchema, GpuExecutionEvidence, GpuExecutionStatus,
        };
        let input_hashes = [
            "release-specs.json",
            "species-table.json",
            "allocation.json",
            "case.json",
            "meteorology.json",
        ]
        .into_iter()
        .map(|name| {
            (
                name,
                format!(
                    "{:x}",
                    Sha256::digest(std::fs::read(mode_root.join(name)).unwrap())
                ),
            )
        })
        .collect::<BTreeMap<_, _>>();
        let input_manifest=serde_json::to_vec(&json!({"artifacts":input_hashes,"receipt":summary["receipt"],"prior_execution_id":summary["producer_execution_id"]})).unwrap();
        std::fs::write(mode_root.join("gpu-input-manifest.json"), &input_manifest).unwrap();
        let revision = std::process::Command::new("git")
            .args(["rev-parse", "HEAD"])
            .output()
            .unwrap();
        assert!(revision.status.success());
        let proof = GpuCalculationEvidence {
            schema: GpuEvidenceSchema::default(),
            case_id: "DEMO-001".into(),
            candidate: GpuCandidateEvidence {
                implementation_id: "forward-release-init-v1".into(),
                revision: String::from_utf8(revision.stdout).unwrap().trim().into(),
                shader_sha256: summary["release_shader_sha256"].as_str().unwrap().into(),
                input_sha256: format!("{:x}", Sha256::digest(&input_manifest)),
            },
            execution: GpuExecutionEvidence {
                status: GpuExecutionStatus::Passed,
                calculation_path: GpuCalculationPath::WgslDevice,
                adapter: Some(GpuAdapterEvidence::from_context(
                    driver.meteorology_context(),
                )),
                failure: None,
                skip_reason: None,
            },
            oracle: None,
            comparison: ComparisonEvidence::not_evaluated(),
        };
        proof.validate().unwrap();
        std::fs::write(
            mode_root.join("gpu-execution.json"),
            serde_json::to_vec_pretty(&proof).unwrap(),
        )
        .unwrap();
        if mode == "fresh" {
            for name in [
                "release-specs.json",
                "species-table.json",
                "allocation.json",
            ] {
                std::fs::copy(mode_root.join(name), upstream_case.join(name)).unwrap();
            }
        }
        observed.sort_by_key(|p| p.logical_identity().unwrap());
        observed
    };
    fresh_rows.extend(run(
        build(ReleaseAllocationInput::Fresh, &releases, &species).expect("fresh production device"),
        "fresh",
    ));
    let bridge = std::process::Command::new(&python)
        .arg(script)
        .arg(&upstream)
        .output()
        .unwrap();
    assert!(
        bridge.status.success(),
        "{}",
        String::from_utf8_lossy(&bridge.stderr)
    );
    let checked: Value = serde_json::from_slice(&bridge.stdout).unwrap();
    let receipt: ReleaseAllocationReceipt =
        serde_json::from_value(checked["receipt"].clone()).unwrap();
    let execution_id = checked["binding"]["execution_id"].as_str().unwrap();
    let expected_run = checked["expected_run_id"].as_str().unwrap();
    let expected_key = checked["expected_artifact_key"].as_str().unwrap();
    let bytes = std::fs::read(upstream_case.join("allocation.json")).unwrap();
    macro_rules! persisted {
        ($bytes:expr, $receipt:expr) => {
            ReleaseAllocationInput::Persisted {
                bytes: $bytes,
                expected_run_id: expected_run,
                expected_artifact_key: expected_key,
                producer_execution_id: execution_id,
                receipt: $receipt,
            }
        };
    }
    let persisted_rows = run(
        build(persisted!(&bytes, Some(&receipt)), &releases, &species)
            .expect("verified receipt production device"),
        "persisted",
    );
    assert_eq!(
        bytemuck::cast_slice::<_, u8>(&fresh_rows),
        bytemuck::cast_slice::<_, u8>(&persisted_rows)
    );
    let reject = |source: ReleaseAllocationInput<'_>,
                  releases: &[ReleaseSpec],
                  species: &[SpeciesConfig]| {
        assert!(matches!(
            build(source, releases, species),
            Err(TimeLoopError::ReleaseInjection(_))
        ))
    };
    reject(persisted!(&bytes, None), &releases, &species);
    let mut modified = bytes.clone();
    modified.push(b' ');
    reject(persisted!(&modified, Some(&receipt)), &releases, &species);
    for (run_id, artifact_key) in [
        (
            "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            expected_key,
        ),
        (expected_run, "DEMO-001/wrong.json"),
    ] {
        reject(
            ReleaseAllocationInput::Persisted {
                bytes: &bytes,
                expected_run_id: run_id,
                expected_artifact_key: artifact_key,
                producer_execution_id: execution_id,
                receipt: Some(&receipt),
            },
            &releases,
            &species,
        );
    }
    let mut altered_species = species.clone();
    altered_species[0].molecular_weight = Some(29.0);
    reject(
        persisted!(&bytes, Some(&receipt)),
        &releases,
        &altered_species,
    );
    for replacement in [
        make("window", releases[0].profile, 8, 8.0, 2.0, Some(91)),
        make("window", releases[0].profile, 7, 9.0, 2.0, Some(91)),
        make(
            "window",
            window("20240101000001", "20240101000003"),
            7,
            8.0,
            2.0,
            Some(91),
        ),
    ] {
        let mut altered = releases.clone();
        altered[0] = replacement;
        let substituted =
            serde_json::to_vec(&ReleaseAllocation::new(&altered, &species, policy).unwrap())
                .unwrap();
        let mut forged = receipt.clone();
        forged.allocation_sha256 = format!("{:x}", Sha256::digest(&substituted));
        reject(persisted!(&substituted, Some(&forged)), &releases, &species);
    }
    let mut reordered = releases.clone();
    reordered.swap(0, 1);
    let substituted =
        serde_json::to_vec(&ReleaseAllocation::new(&reordered, &species, policy).unwrap()).unwrap();
    let mut forged = receipt.clone();
    forged.allocation_sha256 = format!("{:x}", Sha256::digest(&substituted));
    reject(persisted!(&substituted, Some(&forged)), &releases, &species);
    let mut invalid_fields = (*releases[0]).clone();
    invalid_fields.height = ReleaseHeight::from_bounds(ReleaseHeightRef::Asl, 100.0, 150.0);
    let mut invalid_sources = releases.clone();
    invalid_sources[0] = ReleaseSpec::new(invalid_fields).unwrap();
    reject(ReleaseAllocationInput::Fresh, &invalid_sources, &species);
    let mut invalid_fields = (*releases[0]).clone();
    invalid_fields.geometry = ReleaseGeometry::from_bounds(0.0, 1.0, 0.0, 1.0);
    invalid_sources[0] = ReleaseSpec::new(invalid_fields).unwrap();
    reject(ReleaseAllocationInput::Fresh, &invalid_sources, &species);
    assert!(gpu_context::open_owner(
        ForwardTimeLoopDriver::new(config.clone(), &releases, &species, grid.clone(), 13),
        ForwardTimeLoopDriver::meteorology_context
    )
    .is_err());
    let mut future_config = config.clone();
    future_config.start_timestamp = "20400101000000".into();
    future_config.end_timestamp = "20400101000004".into();
    let future = make(
        "future",
        ReleaseProfile::Instant {
            at: at("20400101000001"),
        },
        1,
        1.0,
        1.0,
        None,
    );
    assert!(matches!(
        gpu_context::open_owner(
            ForwardTimeLoopDriver::new(future_config, &[future], &species, grid.clone(), 1),
            ForwardTimeLoopDriver::meteorology_context
        ),
        Err(TimeLoopError::ReleaseInjection(
            flexpart_gpu::release_injection::ReleaseInjectionError::Unsupported(_)
        ))
    ));
    let writer = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("scripts/provenance/release_injection_evidence.py");
    for mode in ["fresh", "persisted"] {
        let mut command = std::process::Command::new(&python);
        command
            .arg(&writer)
            .arg(fixture.path().join(mode))
            .arg("--case-id")
            .arg("DEMO-001")
            .arg("--executable")
            .arg(std::env::current_exe().unwrap())
            .arg("--repository")
            .arg(env!("CARGO_MANIFEST_DIR"));
        if mode == "persisted" {
            command.arg("--producer").arg(&upstream);
        }
        let result = command.output().unwrap();
        assert!(
            result.status.success(),
            "{}",
            String::from_utf8_lossy(&result.stderr)
        );
        let report: Value = serde_json::from_slice(&result.stdout).unwrap();
        assert_eq!(report["verification"]["state"], "PARTIAL");
    }
    let retained = fixture.keep();
    eprintln!("#27 injection evidence: {}", retained.display());
}

const DEPOSITION_CAPACITY: usize = 8;
const DEPOSITION_PARTICLES: usize = 3;

/// A two-step diagnostic run in still air whose deposition operators the caller selects.
fn deposition_driver(deposition: ForwardDepositionOperators) -> ForwardTimeLoopDriver {
    let releases = [LegacyReleaseConfig {
        name: "deposition_operators".to_string(),
        start_time: "20240101000000".to_string(),
        end_time: "20240101000000".to_string(),
        lon: 10.0,
        lat: 5.0,
        z_min: 1.0,
        z_max: 1.0,
        mass_kg: 1.0,
        particle_count: DEPOSITION_PARTICLES as u64,
        species_masses_kg: None,
        raw: BTreeMap::new(),
    }];
    let grid = GridDomain {
        xlon0: 0.0,
        ylat0: 0.0,
        dx: 1.0,
        dy: 1.0,
        nx: 64,
        ny: 64,
    };
    let config = ForwardTimeLoopConfig {
        start_timestamp: "20240101000000".to_string(),
        end_timestamp: "20240101000001".to_string(),
        deposition,
        ..ForwardTimeLoopConfig::default()
    };
    gpu_context::open_owner(
        ForwardTimeLoopDriver::new_legacy_diagnostic(config, &releases, grid, DEPOSITION_CAPACITY),
        ForwardTimeLoopDriver::meteorology_context,
    )
    .expect("deposition operator regression requires a WGSL adapter")
}

fn deposition_step(
    driver: &mut ForwardTimeLoopDriver,
    forcing: &ForwardStepForcing,
) -> Result<ForwardStepReport, TimeLoopError> {
    let wind = uniform_wind_field(&synthetic_wind_grid(64, 64, 16), 0.0, 0.0, 0.0);
    let surface = synthetic_surface_fields(64, 64);
    let start = driver.end_time_seconds() - 1;
    let met = MetTimeBracket {
        canonical: None,
        wind_t0: &wind,
        wind_t1: &wind,
        surface_t0: &surface,
        surface_t1: &surface,
        time_t0_seconds: start,
        time_t1_seconds: start + 1,
    };
    pollster::block_on(driver.run_legacy_diagnostic_timestep(&met, forcing))
}

fn deposition_forcing(dry: bool, wet: bool) -> ForwardStepForcing {
    let value = |active, value| ParticleForcingField::Uniform(if active { value } else { 0.0 });
    ForwardStepForcing {
        dry_deposition_velocity_m_s: vec![value(dry, 0.8)],
        wet_scavenging_coefficient_s_inv: vec![value(wet, 0.3)],
        wet_precipitating_fraction: value(wet, 0.5),
        ..ForwardStepForcing::default()
    }
}

/// Buffers and compute pipelines that exist on the device of the driver, without pending frees.
fn device_resources(driver: &ForwardTimeLoopDriver) -> [isize; 2] {
    let ctx = driver.meteorology_context();
    ctx.queue.submit([]);
    wait_for_submitted_work(ctx).expect("completed device work");
    let counters = ctx.device.get_internal_counters().hal;
    [counters.buffers.read(), counters.compute_pipelines.read()]
}

#[test]
fn test_forward_timeloop_disabled_deposition_has_no_resources_and_same_results() {
    let _gpu_test_guard = lock_gpu_tests();
    let mut neither = None;
    // Dry deposition owns two buffers, wet deposition three, and each has one pipeline.
    for (dry, wet, added) in [
        (false, false, [0, 0]),
        (true, false, [2, 1]),
        (false, true, [3, 1]),
        (true, true, [5, 2]),
    ] {
        let forcing = deposition_forcing(dry, wet);
        let run = |operators| {
            let mut driver = deposition_driver(operators);
            let resources = device_resources(&driver);
            let reports = [0, 1].map(|_| deposition_step(&mut driver, &forcing).expect("GPU step"));
            pollster::block_on(driver.finalize()).expect("finalize");
            (resources, reports, driver.into_particle_store())
        };
        let (resources, reports, particles) = run(ForwardDepositionOperators { dry, wet });
        let [buffers, pipelines] = *neither.get_or_insert(resources);
        assert!(buffers > 0 && pipelines > 0, "the device counts resources");
        assert_eq!(
            resources,
            [buffers + added[0], pipelines + added[1]],
            "dry={dry} wet={wet}"
        );

        for report in &reports {
            assert_eq!(report.dry_deposition_probability.is_empty(), !dry);
            assert_eq!(report.wet_deposition_probability.is_empty(), !wet);
        }
        let mass = particles.get(0).expect("released particle").mass[0];
        assert_eq!(mass < 1.0 / DEPOSITION_PARTICLES as f32, dry || wet);
        eprintln!("DEPOSITION-OPERATORS-546: dry={dry} wet={wet} buffers_and_pipelines={resources:?} mass={mass}");

        // The default keeps both operators. The same forcing gives the same bits.
        if dry && wet {
            continue;
        }
        let (_, default_reports, default_particles) = run(ForwardDepositionOperators::default());
        assert_eq!(
            bytemuck::cast_slice::<_, u8>(particles.as_slice()),
            bytemuck::cast_slice::<_, u8>(default_particles.as_slice())
        );
        for (report, default) in reports.iter().zip(&default_reports) {
            assert_eq!(
                report.dry_deposition_probability,
                default.dry_deposition_probability
            );
            assert_eq!(
                report.wet_deposition_probability,
                default.wet_deposition_probability
            );
        }
    }
}

#[test]
fn test_forward_timeloop_disabled_deposition_refuses_forcing_without_a_change() {
    let _gpu_test_guard = lock_gpu_tests();
    let mut driver = deposition_driver(ForwardDepositionOperators::NONE);
    let start = driver.current_time_seconds();
    let zero = ForwardStepForcing::default();
    let slots = |value| ParticleForcingField::PerParticle(vec![value; DEPOSITION_CAPACITY]);
    for (operator, forcing) in [
        ("dry", deposition_forcing(true, false)),
        ("wet", deposition_forcing(false, true)),
        // Explicit slots are a request, even if they are all zero.
        (
            "dry",
            ForwardStepForcing {
                dry_deposition_velocity_m_s: vec![slots(0.0)],
                ..zero.clone()
            },
        ),
        (
            "wet",
            ForwardStepForcing {
                wet_precipitating_fraction: ParticleForcingField::Uniform(0.5),
                ..zero.clone()
            },
        ),
        (
            "wet",
            ForwardStepForcing {
                wet_scavenging_coefficient_s_inv: vec![ParticleForcingField::Uniform(0.3)],
                ..zero.clone()
            },
        ),
    ] {
        let error = deposition_step(&mut driver, &forcing).expect_err("disabled operator");
        assert!(
            matches!(error, TimeLoopError::DepositionOperatorDisabled(name) if name == operator),
            "{operator}: {error}"
        );
        assert_eq!(driver.current_time_seconds(), start);
        assert_eq!(driver.particle_store().active_count(), 0);
    }
    let report = deposition_step(&mut driver, &zero).expect("the refused steps changed nothing");
    assert_eq!(
        (report.step_index, report.released_count),
        (0, DEPOSITION_PARTICLES)
    );
}

#[test]
fn test_forward_timeloop_enabled_deposition_keeps_resources_through_zero_forcing() {
    let _gpu_test_guard = lock_gpu_tests();
    let probability = 0.5 * (1.0 - (-0.3_f32).exp());
    // Uniform zero skips the dispatch. Explicit zero slots run it and report zero probabilities.
    for explicit in [false, true] {
        let mut driver = deposition_driver(ForwardDepositionOperators::default());
        let mut zero = ForwardStepForcing::default();
        if explicit {
            let slots = || ParticleForcingField::PerParticle(vec![0.0; DEPOSITION_CAPACITY]);
            zero.dry_deposition_velocity_m_s = vec![slots()];
            zero.wet_scavenging_coefficient_s_inv = vec![slots()];
            zero.wet_precipitating_fraction = slots();
        }
        let first = deposition_step(&mut driver, &zero).expect("zero forcing");
        assert_eq!(first.dry_deposition_probability.is_empty(), !explicit);
        assert_eq!(first.wet_deposition_probability.is_empty(), !explicit);
        assert!(first
            .dry_deposition_probability
            .iter()
            .chain(&first.wet_deposition_probability)
            .all(|lanes| *lanes == [0.0; 4]));
        let before = device_resources(&driver);

        let second =
            deposition_step(&mut driver, &deposition_forcing(true, true)).expect("active forcing");
        assert_eq!(
            device_resources(&driver),
            before,
            "a step may not add resources"
        );
        for slot in 0..DEPOSITION_PARTICLES {
            assert!(second.dry_deposition_probability[slot][0] > 0.0);
            assert!((second.wet_deposition_probability[slot][0] - probability).abs() < 1.0e-5);
        }
    }
}
