//! Refused steps of the path with host winds, forward and backward (#113 P6). Required adapter.
//!
//! This transport keeps every particle inside the grid, so a position alone never refuses a step. The
//! refused steps below find mixing heights of zero instead, as if the diagnosis had not run.
//! `pbl_surface_tests.rs` has the same tests for the path with canonical weather.

use super::*;
use crate::gpu::turbulence_inputs::INVALID_PBL_VALUES;
use crate::gpu::{ConcentrationGridShape, ConcentrationGriddingParams};
use crate::particles::{Particle, FLAG_ACTIVE};
use crate::physics::VelocityToGridScale;
use crate::release::LegacyReleaseConfig;
use crate::simulation::{
    BackwardReceptorConfig, BackwardTimeLoopConfig, BackwardTimeLoopDriver, ForwardStepForcing,
    ForwardTimeLoopConfig, ForwardTimeLoopDriver, MetTimeBracket,
};
use crate::wind::{uniform_wind_field, SurfaceFields, WindField3D, WindFieldGrid};

const NODES: usize = 16;
const LEVELS: usize = 8;
/// Boundaries from 0 s to 8 s.
const STEPS: usize = 9;
/// First step with a particle.
const RELEASE_STEP: usize = 2;
/// Mixing heights of zero.
const NO_DIAGNOSIS: (usize, f32) = (3, 0.0);

struct Weather {
    wind: WindField3D,
    surface: SurfaceFields,
}

impl Weather {
    /// One node to the east in each second.
    fn new() -> Self {
        let levels = (0..LEVELS).map(|level| level as f32).collect();
        let grid = WindFieldGrid::new(
            NODES, NODES, LEVELS, LEVELS, LEVELS, 1.0, 1.0, 0.0, 0.0, levels,
        );
        let mut surface = SurfaceFields::zeros(NODES, NODES);
        surface.surface_pressure_pa.fill(101_325.0);
        surface.u10_ms.fill(1.0);
        surface.temperature_2m_k.fill(290.0);
        surface.dewpoint_2m_k.fill(285.0);
        surface.mixing_height_m.fill(1_000.0);
        Self {
            wind: uniform_wind_field(&grid, 1.0, 0.0, 0.0),
            surface,
        }
    }

    fn bracket(&self, start: i64) -> MetTimeBracket<'_> {
        MetTimeBracket {
            canonical: None,
            wind_t0: &self.wind,
            wind_t1: &self.wind,
            surface_t0: &self.surface,
            surface_t1: &self.surface,
            time_t0_seconds: start,
            time_t1_seconds: start + 60,
        }
    }
}

fn release_grid() -> GridDomain {
    GridDomain {
        xlon0: 0.0,
        ylat0: 0.0,
        dx: 1.0,
        dy: 1.0,
        nx: NODES,
        ny: NODES,
    }
}

/// Release two seconds after the start, so that the first steps have no particle.
fn forward_driver(x: f64, sync_each_step: bool) -> ForwardTimeLoopDriver {
    let releases = [LegacyReleaseConfig {
        name: "edge".into(),
        start_time: "20240101000002".into(),
        end_time: "20240101000002".into(),
        lon: x,
        lat: 7.0,
        z_min: 1.0,
        z_max: 1.0,
        mass_kg: 1.0,
        particle_count: 1,
        species_masses_kg: None,
        raw: Default::default(),
    }];
    let config = ForwardTimeLoopConfig {
        start_timestamp: "20240101000000".into(),
        end_timestamp: "20240101000008".into(),
        timestep_seconds: 1,
        velocity_to_grid_scale: VelocityToGridScale::IDENTITY,
        sync_particle_store_each_step: sync_each_step,
        collect_deposition_probabilities_each_step: false,
        ..Default::default()
    };
    pollster::block_on(ForwardTimeLoopDriver::new_legacy_diagnostic(
        config,
        &releases,
        release_grid(),
        3,
    ))
    .expect("#113 requires WGSL execution")
}

fn words(particles: &[Particle]) -> &[u32] {
    bytemuck::cast_slice(particles)
}

/// What the gate leaves of particles in a refused step: everything except the active flag.
fn stopped(particles: &[Particle]) -> Vec<Particle> {
    let mut stopped = particles.to_vec();
    for particle in &mut stopped {
        particle.flags &= !FLAG_ACTIVE;
    }
    stopped
}

fn concentration(driver: &ForwardTimeLoopDriver) -> Result<(), TimeLoopError> {
    let shape = ConcentrationGridShape {
        nx: NODES,
        ny: NODES,
        nz: 1,
    };
    let params = ConcentrationGriddingParams::default();
    pollster::block_on(driver.accumulate_concentration_grid(shape, params)).map(|_| ())
}

fn assert_refused(result: Result<(), TimeLoopError>, request: &str) {
    let error = result.expect_err(request);
    assert!(
        matches!(error, TimeLoopError::RefusedPblSample),
        "{request}: {error}"
    );
}

/// The transport stops a particle at the edge node and keeps it active, so its lane stays valid.
#[test]
fn test_turbulence_legacy_particle_at_the_edge_is_not_refused() {
    let weather = Weather::new();
    let forcing = ForwardStepForcing::default();
    let mut forward = forward_driver(12.5, false);
    let met = weather.bracket(forward.current_time_seconds());
    let mut columns = Vec::new();
    for step in 0..STEPS {
        pollster::block_on(forward.run_legacy_diagnostic_timestep(&met, &forcing)).unwrap();
        let particle = pollster::block_on(forward.test_raw_particles())[0];
        assert_eq!(particle.is_active(), step >= RELEASE_STEP, "step {step}");
        columns.push((particle.cell_x, particle.pos_x));
    }
    pollster::block_on(forward.finalize()).unwrap();
    println!("TURBULENCE-EDGE-113 forward {columns:?}");
    let edge = i32::try_from(NODES - 1).unwrap();
    assert!(columns.contains(&(edge, 0.0)), "{columns:?}");
    assert!(columns.iter().all(|column| column.0 <= edge));

    let mut backward = backward_driver();
    let met = weather.bracket(backward.current_time_seconds() - 60);
    let mut columns = Vec::new();
    while backward.has_remaining_steps() {
        pollster::block_on(backward.run_legacy_diagnostic_timestep(&met, &forcing)).unwrap();
        let particle = pollster::block_on(backward.test_raw_particles())[0];
        assert!(particle.is_active());
        columns.push((particle.cell_x, particle.pos_x));
    }
    println!("TURBULENCE-EDGE-113 backward {columns:?}");
    assert!(columns.contains(&(0, 0.0)), "{columns:?}");
    assert!(columns.iter().all(|column| column.0 >= 0));
}

/// No interface gives a result after the refused step, and the host copy is emptied (#511).
#[test]
fn test_turbulence_legacy_forward_refused_lane_ends_run_without_result() {
    const REFUSED_STEP: usize = 4;
    let weather = Weather::new();
    let forcing = ForwardStepForcing::default();
    for sync_each_step in [true, false] {
        let mut driver = forward_driver(2.5, sync_each_step);
        let met = weather.bracket(driver.current_time_seconds());
        for _ in 0..REFUSED_STEP {
            pollster::block_on(driver.run_legacy_diagnostic_timestep(&met, &forcing)).unwrap();
        }
        let before = pollster::block_on(driver.test_raw_particles());
        assert!(before[0].is_active() && before[0].turb_u != 0.0);
        assert_eq!(driver.particle_store().active_count(), 1);
        TEST_STEP_GRID_VALUE.set(Some(NO_DIAGNOSIS));
        let mut result =
            pollster::block_on(driver.run_legacy_diagnostic_timestep(&met, &forcing)).map(|_| ());
        if !sync_each_step {
            // Nobody waited for the step. The next one does so before it submits.
            result.expect("the refusal is not known yet");
            result = pollster::block_on(driver.run_legacy_diagnostic_timestep(&met, &forcing))
                .map(|_| ());
        }
        assert_refused(result, "step");
        assert_eq!(
            words(&pollster::block_on(driver.test_raw_particles())),
            words(&stopped(&before)),
            "the refused step changed a particle"
        );
        assert_refused(concentration(&driver), "concentration");
        assert!(pollster::block_on(driver.sync_particle_store()).is_err());
        assert!(pollster::block_on(driver.finalize()).is_err());
        let later = pollster::block_on(driver.run_legacy_diagnostic_timestep(&met, &forcing));
        assert_refused(later.map(|_| ()), "a later step");
        assert_eq!(driver.particle_store().active_count(), 0, "host copy");
    }
}

/// The last step has no successor. Its refusal appears at the first request for a result.
#[test]
fn test_turbulence_legacy_forward_refusal_of_last_step_is_found() {
    let weather = Weather::new();
    let refused_run = || {
        let mut driver = forward_driver(2.5, false);
        let met = weather.bracket(driver.current_time_seconds());
        let forcing = ForwardStepForcing::default();
        for step in 0..STEPS {
            TEST_STEP_GRID_VALUE.set((step == STEPS - 1).then_some(NO_DIAGNOSIS));
            pollster::block_on(driver.run_legacy_diagnostic_timestep(&met, &forcing)).unwrap();
        }
        assert!(!driver.has_remaining_steps());
        driver
    };
    assert_refused(pollster::block_on(refused_run().finalize()), "finalize");
    assert_refused(
        pollster::block_on(refused_run().sync_particle_store()),
        "host copy",
    );
    assert_refused(concentration(&refused_run()), "concentration");
}

/// A run without a refusal ends as before, also with steps before the release.
#[test]
fn test_turbulence_legacy_forward_steps_without_particles_are_accepted() {
    let weather = Weather::new();
    let mut driver = forward_driver(2.5, false);
    let met = weather.bracket(driver.current_time_seconds());
    let forcing = ForwardStepForcing::default();
    pollster::block_on(driver.run_legacy_diagnostic_to_end(&met, &forcing)).unwrap();
    pollster::block_on(driver.sync_particle_store()).unwrap();
    let particle = driver.particle_store().get(0).unwrap();
    assert!(particle.is_active() && particle.grid_x() > 5.0);
}

fn backward_driver() -> BackwardTimeLoopDriver {
    backward_driver_with_step("20240101000008", 1)
}

fn backward_driver_with_step(start: &str, timestep_seconds: i64) -> BackwardTimeLoopDriver {
    let config = BackwardTimeLoopConfig {
        start_timestamp: start.into(),
        end_timestamp: "20240101000000".into(),
        timestep_seconds,
        velocity_to_grid_scale: VelocityToGridScale::IDENTITY,
        receptors: vec![BackwardReceptorConfig {
            species_masses_kg: None,
            name: "edge".into(),
            lon: 2.5,
            lat: 7.0,
            z_m: 1.0,
            particle_count: 1,
            mass_kg: 1.0,
        }],
        ..Default::default()
    };
    pollster::block_on(BackwardTimeLoopDriver::new(config, release_grid(), 3))
        .expect("#113 requires WGSL execution")
}

#[test]
fn test_turbulence_legacy_backward_refused_lane_ends_run_without_result() {
    let mut driver = backward_driver();
    let weather = Weather::new();
    let met = weather.bracket(driver.current_time_seconds() - 60);
    let forcing = ForwardStepForcing::default();
    for _ in 0..3 {
        pollster::block_on(driver.run_legacy_diagnostic_timestep(&met, &forcing)).unwrap();
    }
    let before = pollster::block_on(driver.test_raw_particles());
    assert!(before[0].is_active() && before[0].turb_u != 0.0);
    let host = words(driver.particle_store().as_slice()).to_vec();
    TEST_STEP_GRID_VALUE.set(Some(NO_DIAGNOSIS));
    for request in ["refused step", "later step"] {
        let result = pollster::block_on(driver.run_legacy_diagnostic_timestep(&met, &forcing));
        assert_refused(result.map(|_| ()), request);
        assert_eq!(
            words(&pollster::block_on(driver.test_raw_particles())),
            words(&stopped(&before)),
            "{request}"
        );
        assert_eq!(words(driver.particle_store().as_slice()), host, "{request}");
    }
}

/// Each invalid value ends the step in both drivers, before the turbulence moves a particle (#668).
#[test]
fn test_turbulence_legacy_invalid_values_end_the_step() {
    let weather = Weather::new();
    let forcing = ForwardStepForcing::default();
    for invalid in INVALID_PBL_VALUES {
        let label = format!("{invalid:?}");
        let mut forward = forward_driver(2.5, true);
        let met = weather.bracket(forward.current_time_seconds());
        for _ in 0..=RELEASE_STEP {
            pollster::block_on(forward.run_legacy_diagnostic_timestep(&met, &forcing)).unwrap();
        }
        let before = pollster::block_on(forward.test_raw_particles());
        TEST_STEP_GRID_VALUE.set(Some(invalid));
        let result = pollster::block_on(forward.run_legacy_diagnostic_timestep(&met, &forcing));
        assert_refused(result.map(|_| ()), &label);
        let after = pollster::block_on(forward.test_raw_particles());
        assert_eq!(words(&after), words(&stopped(&before)), "{label}");
        assert_refused(pollster::block_on(forward.finalize()).map(|_| ()), &label);

        let mut backward = backward_driver();
        let met = weather.bracket(backward.current_time_seconds() - 60);
        pollster::block_on(backward.run_legacy_diagnostic_timestep(&met, &forcing)).unwrap();
        let before = pollster::block_on(backward.test_raw_particles());
        TEST_STEP_GRID_VALUE.set(Some(invalid));
        let result = pollster::block_on(backward.run_legacy_diagnostic_timestep(&met, &forcing));
        assert_refused(result.map(|_| ()), &label);
        let after = pollster::block_on(backward.test_raw_particles());
        assert_eq!(words(&after), words(&stopped(&before)), "{label}");
    }
}

/// This path has no model-top pass. The second stage of the separated kernels raises the fatal word
/// itself, and the verdict of the same step reads it (#668).
#[test]
fn test_turbulence_legacy_backward_overflow_ends_the_step() {
    const TURB_W: usize = 15;
    assert_eq!(std::mem::offset_of!(Particle, turb_w), 4 * TURB_W);
    let mut weather = Weather::new();
    weather.surface.u10_ms.fill(20.0);
    let forcing = ForwardStepForcing::default();
    // Strong turbulence and a substep of 15 s, so that the large value gives an infinite displacement.
    for value in [f32::NAN, 3.0e38] {
        let mut driver = backward_driver_with_step("20240101000200", 60);
        let step = |driver: &mut BackwardTimeLoopDriver| {
            let met = weather.bracket(driver.current_time_seconds() - 60);
            pollster::block_on(driver.run_legacy_diagnostic_timestep(&met, &forcing)).map(|_| ())
        };
        step(&mut driver).unwrap();
        let host = words(driver.particle_store().as_slice()).to_vec();
        driver.test_write_particle_word(0, TURB_W, value.to_bits());
        // This is the last step of the run: no later sample can find the value.
        assert_refused(step(&mut driver), &format!("w/sigw = {value}"));
        assert_eq!(words(driver.particle_store().as_slice()), host, "{value}");
    }
}

/// A density gradient that is not finite is refused before the step changes anything (#668).
#[test]
fn test_turbulence_drivers_refuse_a_nonfinite_density_gradient() {
    let weather = Weather::new();
    for value in [f32::NAN, f32::INFINITY, f32::NEG_INFINITY] {
        let invalid = ForwardStepForcing {
            rho_grad_over_rho: value,
            ..Default::default()
        };
        let valid = ForwardStepForcing::default();
        let mut forward = forward_driver(2.5, true);
        let mut backward = backward_driver();
        let met = weather.bracket(forward.current_time_seconds());
        let back = weather.bracket(backward.current_time_seconds() - 60);
        for _ in 0..=RELEASE_STEP {
            pollster::block_on(forward.run_legacy_diagnostic_timestep(&met, &valid)).unwrap();
            pollster::block_on(backward.run_legacy_diagnostic_timestep(&back, &valid)).unwrap();
        }
        let state = |forward: &ForwardTimeLoopDriver, backward: &BackwardTimeLoopDriver| {
            [
                words(&pollster::block_on(forward.test_raw_particles())).to_vec(),
                words(&pollster::block_on(backward.test_raw_particles())).to_vec(),
            ]
        };
        let before = state(&forward, &backward);
        let results = [
            pollster::block_on(forward.run_legacy_diagnostic_timestep(&met, &invalid)).map(drop),
            pollster::block_on(backward.run_legacy_diagnostic_timestep(&back, &invalid)).map(drop),
        ];
        for result in results {
            assert!(
                matches!(result, Err(TimeLoopError::InvalidDensityGradient { .. })),
                "{value}: {result:?}"
            );
        }
        assert_eq!(state(&forward, &backward), before, "{value}");
        // The refused forcing did not start a step, so both runs go on.
        pollster::block_on(forward.run_legacy_diagnostic_timestep(&met, &valid)).unwrap();
        pollster::block_on(backward.run_legacy_diagnostic_timestep(&back, &valid)).unwrap();
    }
}

/// The profile kernel on the lanes that a step of the forward driver sampled, for the surface fields of
/// the three PBL corpus cases (#668). The regime is read from relations that only one branch gives.
#[test]
fn test_turbulence_corpus_cases_select_their_regime_in_the_forward_driver() {
    use crate::gpu::advection_resident::ResidentTransportStatus;
    use crate::gpu::{compute_hanna_params_gpu, GpuAdapterEvidence, ParticleBuffers};
    use crate::pbl::HannaParams;
    use crate::validation::candidate_physics::CandidatePhysicsProfile;
    use crate::validation::case::ValidationCaseManifest;
    const PARTICLES: usize = 64;
    let regime = |p: &HannaParams| {
        let is_stable_slope = (p.dsigwdz * p.h / (-1.3 * p.ust) - 1.0).abs() < 1.0e-5;
        match (p.sigu == p.sigv, p.sigv == p.sigw, is_stable_slope) {
            (true, false, false) => "unstable",
            (false, true, true) => "stable",
            (false, true, false) => "neutral",
            _ => panic!("no profile of one branch: {p:?}"),
        }
    };
    for (id, expected) in [
        ("PBL-STABLE-004-R2", "stable"),
        ("PBL-NEUTRAL-005-R2", "neutral"),
        ("PBL-UNSTABLE-006-R2", "unstable"),
    ] {
        let path = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join(format!("fixtures/corpus/cases/{id}.json"));
        let case = ValidationCaseManifest::load_from_file(&path).expect(id);
        let spec = case.surface.as_ref().expect("surface fields");
        let mut weather = Weather::new();
        let surface = &mut weather.surface;
        surface.surface_pressure_pa.fill(spec.surface_pressure_pa);
        surface.u10_ms.fill(spec.u10_m_s);
        surface.v10_ms.fill(spec.v10_m_s);
        surface.temperature_2m_k.fill(spec.temperature_2m_k);
        surface.dewpoint_2m_k.fill(spec.dewpoint_2m_k);
        surface
            .sensible_heat_flux_w_m2
            .fill(spec.sensible_heat_flux_w_m2);
        surface.solar_radiation_w_m2.fill(spec.solar_radiation_w_m2);
        surface.surface_stress_n_m2.fill(spec.surface_stress_n_m2);
        surface
            .friction_velocity_ms
            .fill(spec.friction_velocity_m_s);
        surface
            .convective_velocity_scale_ms
            .fill(spec.convective_velocity_scale_m_s);
        surface.mixing_height_m.fill(spec.mixing_height_m);
        surface
            .inv_obukhov_length_per_m
            .fill(spec.inv_obukhov_length_per_m);
        let releases = [LegacyReleaseConfig {
            name: id.into(),
            start_time: "20240101000000".into(),
            end_time: "20240101000000".into(),
            lon: 2.5,
            lat: 7.0,
            z_min: 50.0,
            z_max: 50.0,
            mass_kg: 1.0,
            particle_count: PARTICLES as u64,
            species_masses_kg: None,
            raw: Default::default(),
        }];
        let profile = CandidatePhysicsProfile::load(&case.candidate_physics_profile).unwrap();
        let config = ForwardTimeLoopConfig {
            start_timestamp: "20240101000000".into(),
            end_timestamp: "20240101000008".into(),
            timestep_seconds: 1,
            velocity_to_grid_scale: VelocityToGridScale::IDENTITY,
            pbl_options: profile.pbl_options(),
            sync_particle_store_each_step: false,
            collect_deposition_probabilities_each_step: false,
            ..Default::default()
        };
        let mut driver = pollster::block_on(ForwardTimeLoopDriver::new_legacy_diagnostic(
            config,
            &releases,
            release_grid(),
            PARTICLES,
        ))
        .expect("#668 requires WGSL execution");
        let met = weather.bracket(driver.current_time_seconds());
        let forcing = ForwardStepForcing::default();
        for _ in 0..2 {
            pollster::block_on(driver.run_legacy_diagnostic_timestep(&met, &forcing)).unwrap();
        }
        let particles = pollster::block_on(driver.test_raw_particles());
        assert!(particles.iter().all(|p| p.is_active() && p.turb_u != 0.0));
        let ctx = driver.meteorology_context();
        let run = ResidentTransportStatus::new(ctx, PARTICLES).unwrap();
        let sampling = driver.test_turbulence_sampling().expect("sampled lanes");
        let profiles = pollster::block_on(compute_hanna_params_gpu(
            ctx,
            &ParticleBuffers::from_particles(ctx, &particles),
            &sampling.inputs(&run).unwrap(),
        ))
        .unwrap();
        println!(
            "TURBULENCE-CONTROL-668 {id}: {expected}, {:?}, {}",
            profiles[0],
            serde_json::json!(GpuAdapterEvidence::from_context(ctx))
        );
        assert_eq!(profiles.len(), PARTICLES);
        assert!(profiles.iter().all(|p| regime(p) == expected), "{id}");
    }
}
