//! Turbulence on canonical weather alone (#113 P7). Required adapter.
//!
//! The reference is the same driver with a [`MetTimeBracket`] around the same bracket. Its host fields are
//! foreign values, which no canonical step may read (#667). Both inputs must give equal bits in every step.
//! This is a test of the composition on synthetic weather, and no comparison with FLEXPART 11.2.

#[allow(clippy::wildcard_imports)]
use super::*;
use crate::simulation::ForwardStepMeteorology;

/// Four steps for each bracket.
const STEP: i64 = SPAN_SECONDS / 4;
const ANALYSES: usize = 3;
const TRANSPORT_STEPS: i64 = STEP_COUNT as i64;
const STEP_COUNT: usize = 4 * (ANALYSES - 1);

#[derive(Clone, Copy, PartialEq, Debug)]
enum Input {
    CanonicalOnly,
    WithHostFields,
    Observed,
}

/// What one run leaves: particles and PBL words after each step, its ledger and its final particles.
#[derive(PartialEq)]
struct Record {
    states: States,
    ledger: String,
    host_particles: Vec<u8>,
    step_contracts: Vec<(Vec<&'static str>, crate::physics::PhiloxCounter)>,
}

/// The driver of `forward_driver`, with all particles in the first step and steps over two brackets.
fn driver(ctx: &Arc<GpuContext>, mode: ForwardTimeLoopMode) -> ForwardTimeLoopDriver {
    let mut transport = gas_settling(1);
    transport.species[0].particle_density_kg_m3 = None;
    let species = transport.species.clone();
    let input = format!(
        "ID=s113p7,START=20240101000000,END=20240101000000,LON=6.8,LAT=50.25,Z1=5,Z2=145,\
         VERTICAL_REF=agl,PARTICLES={PARTICLES},MASS_SPECIES='48'"
    );
    let path = std::path::Path::new("s113p7/RELEASES");
    let declared = crate::config::ReleaseConfig::parse_many(&input, path).unwrap();
    let releases =
        crate::config::ReleaseConfig::normalize_forward_mass(&declared, &species).unwrap();
    let config = ForwardTimeLoopConfig {
        transport_settling: Some(transport),
        start_timestamp: timestamp(0),
        end_timestamp: timestamp(TRANSPORT_STEPS * STEP),
        timestep_seconds: STEP,
        velocity_to_grid_scale: no_horizontal_motion(),
        sync_particle_store_each_step: false,
        collect_deposition_probabilities_each_step: false,
        ..Default::default()
    };
    pollster::block_on(ForwardTimeLoopDriver::new_on_context(
        Arc::clone(ctx),
        config,
        &releases,
        &species,
        grid(),
        PARTICLES,
        mode,
    ))
    .expect("required forward WGSL adapter")
}

fn device() -> Arc<GpuContext> {
    Arc::new(pollster::block_on(GpuContext::new()).expect("required WGSL adapter"))
}

fn snapshots() -> Vec<Snapshot> {
    (0..ANALYSES).map(pbl_snapshot).collect()
}

/// One complete run on the weather stream, as a runner does it.
fn run(input: Input) -> Record {
    let ctx = device();
    let mut driver = driver(&ctx, ForwardTimeLoopMode::Standard);
    let stream = stream(&ctx, snapshots()).with_pbl_surface().unwrap();
    let mut stream = pollster::block_on(stream.with_air_density()).unwrap();
    let (wind, foreign) = (unused_wind(), [foreign_surface(), foreign_surface()]);
    let forcing = ForwardStepForcing::default();
    let mut record = Record {
        states: Vec::new(),
        ledger: String::new(),
        host_particles: Vec::new(),
        step_contracts: Vec::new(),
    };
    let mut ledger = Vec::new();
    let mut previous_particles = Vec::<crate::particles::Particle>::new();
    let mut checked_analyses = 0;
    while let Some(bracket) = pollster::block_on(stream.next_bracket()).unwrap() {
        let [first, last] = bracket
            .analyses()
            .map(crate::simulation::weather::PreparedWeather::epoch);
        let mut slot = CanonicalMeteorologySlot::default();
        let prepared = driver
            .prepare_canonical_meteorology(bracket.canonical().unwrap(), &mut slot)
            .unwrap();
        let owners = Arc::clone(prepared.resources());
        drop(prepared);
        let host = MetTimeBracket {
            time_t0_seconds: first,
            time_t1_seconds: last,
            ..with_host_fields(&owners, &wind, &foreign)
        };
        // The last bracket also has the closing boundary of the run.
        while driver.has_remaining_steps()
            && (driver.current_time_seconds() < last || stream.require_complete().is_ok())
        {
            let mut observed_lanes = None;
            let report = if input == Input::Observed {
                let (report, observation) =
                    pollster::block_on(driver.run_timestep_observing_pbl(&owners, &forcing))
                        .expect("read actual production PBL inputs");
                if driver.has_remaining_steps() {
                    let observation = observation.expect("transport PBL inputs");
                    assert_eq!(observation.step_index, record.states.len());
                    assert_eq!(
                        observation.sample_epoch_seconds,
                        report.simulation_time_seconds
                    );
                    assert_eq!(
                        observation
                            .meteorology
                            .source_times
                            .map(|time| time.epoch_seconds),
                        [first, last]
                    );
                    assert_eq!(&observation.grid, owners.bracket().horizontal_grid());
                    assert!(observation
                        .wind_model_heights_agl_m
                        .windows(2)
                        .all(|pair| pair[0] < pair[1]));
                    assert!(observation.wind_model_heights_agl_m.len() >= 2);
                    assert_eq!(observation.lanes.len(), PARTICLES);
                    for lane in &observation.lanes {
                        assert!(lane.ustar_m_s.is_finite() && lane.ustar_m_s > 0.0);
                        assert!(lane.wstar_m_s.is_finite());
                        assert!(lane.inverse_obukhov_length_m_inv.is_finite());
                        assert!(lane.mixing_height_m.is_finite() && lane.mixing_height_m > 0.0);
                        if previous_particles.is_empty() {
                            assert!((5.0..=145.0).contains(&lane.height_agl_m));
                        } else {
                            let prior = &previous_particles[lane.slot];
                            assert_eq!(lane.cells_xy, [prior.cell_x, prior.cell_y]);
                            assert_eq!(
                                lane.fractions_xy.map(f32::to_bits),
                                [prior.pos_x.to_bits(), prior.pos_y.to_bits()]
                            );
                            assert_eq!(lane.height_agl_m.to_bits(), prior.pos_z.to_bits());
                        }
                    }
                    if observation.sample_epoch_seconds == first {
                        observed_lanes = Some(observation.lanes);
                    }
                } else {
                    assert!(
                        observation.is_none(),
                        "ledger-only boundary reused stale samples"
                    );
                }
                report
            } else {
                let met = match input {
                    Input::CanonicalOnly => ForwardStepMeteorology::from(owners.as_ref()),
                    Input::WithHostFields => ForwardStepMeteorology::from(&host),
                    Input::Observed => unreachable!(),
                };
                pollster::block_on(driver.run_timestep(met, &forcing)).unwrap()
            };
            let step = pollster::block_on(driver.download_mass_ledger_step()).unwrap();
            ledger.push(step);
            let trace = driver.test_operator_trace();
            if driver.has_remaining_steps() {
                assert!(trace.contains(&"pbl-diagnostics"), "{trace:?}");
                assert!(trace.contains(&"pbl-particle-sample"), "{trace:?}");
                assert_density_was_sampled(&driver);
                assert!(trace.iter().any(|name| name.ends_with("langevin")));
            } else {
                assert!(!trace.contains(&"resident-petterssen"), "{trace:?}");
            }
            let particles = pollster::block_on(driver.test_raw_particles());
            let pbl = pollster::block_on(driver.test_pbl_state());
            if let Some(lanes) = observed_lanes {
                assert_lanes_match_analysis(&lanes, &pbl);
                checked_analyses += 1;
            }
            previous_particles = particles.clone();
            record
                .step_contracts
                .push((trace, report.next_philox_counter));
            record
                .states
                .push((bytemuck::cast_slice(&particles).to_vec(), bits(&pbl)));
        }
    }
    if input == Input::Observed {
        assert_eq!(
            checked_analyses,
            ANALYSES - 1,
            "analyses with checked lanes"
        );
    }
    stream.require_complete().unwrap();
    pollster::block_on(driver.finalize()).unwrap();
    pollster::block_on(driver.sync_particle_store()).unwrap();
    let live = driver.particle_store().as_slice();
    assert!(live.iter().all(|p| p.is_active() && p.pos_z.is_finite()));
    assert!(live.iter().any(|p| p.turb_w != 0.0), "no turbulence");
    record.host_particles = bytemuck::cast_slice(live).to_vec();
    record.ledger = serde_json::to_string(&ledger).unwrap();
    println!(
        "STANDARD-NATIVE-113 {input:?}: {}",
        json!({"adapter": GpuAdapterEvidence::from_context(&ctx), "steps": record.states.len(),
               "analyses": stream.records().len(),
               "particles_sha256": crate::content_digest::sha256_hex(&record.host_particles)})
    );
    record
}

/// At the time of an analysis the sampler interpolates its grids only horizontally, so each named
/// value of a lane follows from the grid of the same quantity. The mixing height is the largest
/// corner of both analyses and has at least the corners of this one.
fn assert_lanes_match_analysis(
    lanes: &[crate::simulation::timeloop::ForwardPblLaneObservation],
    grids: &PblState,
) {
    let bilinear = |grid: &ndarray::Array2<f32>, [x, y]: [usize; 2], [fx, fy]: [f32; 2]| {
        let row = |x: usize| grid[[x, y]] * (1.0 - fy) + grid[[x, y + 1]] * fy;
        row(x) * (1.0 - fx) + row(x + 1) * fx
    };
    for lane in lanes {
        let cell = lane.cells_xy.map(|cell| usize::try_from(cell).unwrap());
        for (name, observed, grid) in [
            ("u*", lane.ustar_m_s, &grids.ustar),
            ("w*", lane.wstar_m_s, &grids.wstar),
            ("1/L", lane.inverse_obukhov_length_m_inv, &grids.oli),
        ] {
            let expected = bilinear(grid, cell, lane.fractions_xy);
            assert!(
                (observed - expected).abs() <= 1.0e-5 * expected.abs().max(1.0e-3),
                "{name}: {observed} instead of {expected}"
            );
        }
        let [x, y] = cell;
        let corners = [[x, y], [x + 1, y], [x, y + 1], [x + 1, y + 1]].map(|i| grids.hmix[i]);
        assert!(corners.iter().all(|&corner| lane.mixing_height_m >= corner));
    }
}

/// Every slot has a positive density and its gradient after a step with turbulence.
fn assert_density_was_sampled(driver: &ForwardTimeLoopDriver) {
    let sampling = driver.test_turbulence_sampling().expect("lanes");
    let pairs: Vec<[f32; 2]> = pollster::block_on(crate::gpu::download_buffer_typed(
        driver.meteorology_context(),
        sampling.test_density_pairs(),
        PARTICLES,
        "density pairs",
    ))
    .unwrap();
    assert!(pairs.iter().all(|p| p[0] > 0.0 && p[1].is_finite()));
    assert!(pairs.iter().any(|p| p[1] < 0.0), "no gradient: {pairs:?}");
}

/// Canonical weather alone gives the bits of the run that also carries host fields, over two brackets,
/// and a repeated run gives them again.
#[test]
fn test_standard_native_run_equals_the_run_with_host_fields() {
    let canonical = run(Input::CanonicalOnly);
    assert_eq!(canonical.states.len(), STEP_COUNT + 1);
    for steps in canonical.states[..STEP_COUNT].windows(2) {
        assert_ne!(steps[0].0, steps[1].0, "every transport step moves");
    }
    for (other, name) in [
        (run(Input::WithHostFields), "host fields"),
        (run(Input::CanonicalOnly), "repeated run"),
    ] {
        for (step, (a, b)) in canonical.states.iter().zip(&other.states).enumerate() {
            assert!(a.0 == b.0, "{name}: particles after step {step}");
            assert!(a.1 == b.1, "{name}: PBL grids of step {step}");
        }
        assert!(canonical == other, "{name}: ledger and final particles");
    }
}

/// The observer must preserve every particle word, operator order, RNG counter and ledger boundary.
#[test]
fn test_standard_native_pbl_observer_is_neutral() {
    assert!(run(Input::CanonicalOnly) == run(Input::Observed));
}

/// The gate marks a particle above the layer with the sign of its mixing height (#642). An observation
/// has the height itself, equal to the one of a particle in the layer at the same place.
#[test]
fn test_standard_native_observer_reports_the_mixing_height_above_the_layer() {
    let ctx = device();
    let observe = |above_m: Option<f32>| {
        let mut driver = driver(&ctx, ForwardTimeLoopMode::Standard);
        let stream = stream(&ctx, snapshots()).with_pbl_surface().unwrap();
        let mut stream = pollster::block_on(stream.with_air_density()).unwrap();
        let bracket = pollster::block_on(stream.next_bracket()).unwrap().unwrap();
        let mut slot = CanonicalMeteorologySlot::default();
        let prepared = driver
            .prepare_canonical_meteorology(bracket.canonical().unwrap(), &mut slot)
            .unwrap();
        let owners = Arc::clone(prepared.resources());
        drop(prepared);
        let forcing = ForwardStepForcing::default();
        // The first step releases the particles.
        pollster::block_on(driver.run_timestep_observing_pbl(&owners, &forcing)).unwrap();
        if let Some(height_m) = above_m {
            let mut particles = pollster::block_on(driver.test_raw_particles());
            for particle in particles.iter_mut().step_by(2) {
                particle.pos_z = height_m;
            }
            driver.test_prescribe_particles(&particles);
        }
        let (_, observation) =
            pollster::block_on(driver.run_timestep_observing_pbl(&owners, &forcing)).unwrap();
        let marks: Vec<[f32; 4]> = pollster::block_on(crate::gpu::download_buffer_typed(
            driver.meteorology_context(),
            driver.test_turbulence_sampling().unwrap().test_pbl_values(),
            PARTICLES,
            "marked mixing heights",
        ))
        .unwrap();
        (observation.expect("a transport step"), marks)
    };
    let (inside, _) = observe(None);
    let heights = inside.lanes.iter().map(|lane| lane.mixing_height_m);
    let layer_m = heights.fold(0.0, f32::max);
    let top_m = *inside.wind_model_heights_agl_m.last().unwrap();
    assert!(layer_m < top_m, "{layer_m} m, {top_m} m");
    let (observed, marks) = observe(Some(f32::midpoint(layer_m, top_m)));
    assert_eq!(observed.lanes.len(), PARTICLES);
    for (lane, reference) in observed.lanes.iter().zip(&inside.lanes) {
        let is_above = lane.slot % 2 == 0;
        assert_eq!(marks[lane.slot][3] < 0.0, is_above, "mark of the gate");
        assert_eq!(
            lane.mixing_height_m.to_bits(),
            reference.mixing_height_m.to_bits(),
            "slot {}: {} m",
            lane.slot,
            lane.mixing_height_m
        );
        assert_eq!(lane.height_agl_m > lane.mixing_height_m, is_above);
    }
}

/// Nothing was released, moved or recorded.
fn assert_untouched(driver: &ForwardTimeLoopDriver, name: &str) {
    assert!(driver.test_operator_trace().is_empty(), "{name}");
    assert_eq!(driver.current_time_seconds(), START_SECONDS, "{name}");
    let particles = pollster::block_on(driver.test_raw_particles());
    let bytes: &[u8] = bytemuck::cast_slice(&particles);
    assert!(bytes.iter().all(|byte| *byte == 0), "{name}: released");
    assert!(driver.test_turbulence_sampling().is_none(), "{name}");
}

/// Each missing or foreign input is refused before the release, and the run can still start correctly.
#[test]
fn test_standard_native_step_refuses_incomplete_input_before_the_release() {
    use MeteorologyCompositionError::{Incompatible, Missing, Unsupported};
    let ctx = device();
    let weather = Weather::new();
    let mut driver = driver(&ctx, ForwardTimeLoopMode::Standard);
    let step = |driver: &mut ForwardTimeLoopDriver,
                owners: &CanonicalMeteorologyResources<'_>,
                forcing: &ForwardStepForcing| {
        pollster::block_on(driver.run_timestep(owners, forcing)).map(|_| ())
    };
    let refusal = |result: Result<(), TimeLoopError>| match result {
        Err(TimeLoopError::CanonicalMeteorology(error)) => error,
        other => panic!("not refused as weather: {other:?}"),
    };
    let neutral = ForwardStepForcing::default();

    let (uv, w) = winds(&ctx, &weather);
    let mut slot = CanonicalMeteorologySlot::default();
    let prepared = driver
        .prepare_canonical_meteorology(weather.plain_bracket(uv, w), &mut slot)
        .unwrap();
    let without_grids = Arc::clone(prepared.resources());
    drop(prepared);
    let error = refusal(step(&mut driver, &without_grids, &neutral));
    assert!(matches!(error, Missing(name) if name.contains("PBL grids")));
    assert_untouched(&driver, "no PBL grids");
    drop((without_grids, slot));

    // A new driver each, because the run above has fixed the common heights of its first bracket.
    let mut driver = self::driver(&ctx, ForwardTimeLoopMode::Standard);
    let (uv, w) = winds(&ctx, &weather);
    let mut slot = CanonicalMeteorologySlot::default();
    let bracket = weather.bracket_without_density(&ctx, uv, w);
    let prepared = driver
        .prepare_canonical_meteorology(bracket, &mut slot)
        .unwrap();
    let without_density = Arc::clone(prepared.resources());
    drop(prepared);
    let error = refusal(step(&mut driver, &without_density, &neutral));
    assert!(
        matches!(error, Missing(name) if name.contains("density")),
        "{error}"
    );
    assert_untouched(&driver, "no air density");
    drop((without_density, slot));

    let mut driver = self::driver(&ctx, ForwardTimeLoopMode::Standard);
    let mut slot = CanonicalMeteorologySlot::default();
    let prepared = driver
        .prepare_canonical_meteorology(weather.bracket(&ctx), &mut slot)
        .unwrap();
    let owners = Arc::clone(prepared.resources());
    drop(prepared);
    for value in [0.01, f32::MIN_POSITIVE, f32::NAN] {
        let forcing = ForwardStepForcing {
            rho_grad_over_rho: value,
            ..ForwardStepForcing::default()
        };
        let result = step(&mut driver, &owners, &forcing);
        if value.is_finite() {
            let error = refusal(result);
            assert!(matches!(error, Unsupported(name) if name.contains("beside the density pair")));
        } else {
            result.expect_err("not finite");
        }
        assert_untouched(&driver, "density value for the domain");
    }

    // A bracket that another driver adopted, with other common heights.
    let mut foreign_driver = self::driver(&ctx, ForwardTimeLoopMode::Standard);
    let mut foreign_slot = CanonicalMeteorologySlot::default();
    let prepared = foreign_driver
        .prepare_canonical_meteorology(weather.bracket(&ctx), &mut foreign_slot)
        .unwrap();
    let foreign = Arc::clone(prepared.resources());
    drop(prepared);
    let error = refusal(step(&mut driver, &foreign, &neutral));
    assert!(matches!(error, Incompatible(name) if name.contains("run target")));
    assert_untouched(&driver, "foreign heights");

    // The refusals changed nothing: the run gives the particles of an unused driver.
    step(&mut driver, &owners, &neutral).unwrap();
    step(&mut foreign_driver, &foreign, &neutral).unwrap();
    let states = [&driver, &foreign_driver].map(|driver| {
        let particles = pollster::block_on(driver.test_raw_particles());
        bytemuck::cast_slice::<_, u8>(&particles).to_vec()
    });
    assert!(states[0] == states[1] && states[0].iter().any(|byte| *byte != 0));
}

/// A deterministic run on the same weather still reads no PBL grid and allocates nothing for turbulence.
#[test]
fn test_standard_native_admission_leaves_the_deterministic_run_unchanged() {
    let ctx = device();
    let weather = Weather::new();
    let states = [true, false].map(|with_grids| {
        let mut driver = driver(&ctx, ForwardTimeLoopMode::DeterministicAdvectionOnly);
        let bracket = if with_grids {
            weather.bracket(&ctx)
        } else {
            let (uv, w) = winds(&ctx, &weather);
            weather.plain_bracket(uv, w)
        };
        let mut slot = CanonicalMeteorologySlot::default();
        let prepared = driver
            .prepare_canonical_meteorology(bracket, &mut slot)
            .unwrap();
        let owners = Arc::clone(prepared.resources());
        drop(prepared);
        let forcing = ForwardStepForcing::default();
        pollster::block_on(driver.run_timestep(owners.as_ref(), &forcing)).unwrap();
        let trace = driver.test_operator_trace();
        assert!(trace.contains(&"resident-petterssen"), "{trace:?}");
        assert!(!trace.iter().any(|name| name.starts_with("pbl")));
        assert!(!trace.iter().any(|name| name.ends_with("langevin")));
        assert!(driver.test_turbulence_sampling().is_none());
        let particles = pollster::block_on(driver.test_raw_particles());
        bytemuck::cast_slice::<_, u8>(&particles).to_vec()
    });
    let equal = states[0] == states[1];
    assert!(equal, "the particles differ");
}
