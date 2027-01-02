//! Turbulence on canonical weather alone (#113 P7). Required adapter.
//!
//! The reference is the same driver with a [`MetTimeBracket`] around the same bracket. Its host fields are
//! foreign values, which no canonical step may read (#667). Both inputs must give equal bits in every step.
//! This is a test of the composition on synthetic weather, and no comparison with FLEXPART 11.2.

#[allow(clippy::wildcard_imports)]
use super::*;
use crate::simulation::{
    ForwardFieldSample, ForwardInputObserver, ForwardStepMeteorology, ForwardStepReport,
    ForwardWeatherObservation,
};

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
    let input = format!(
        "ID=s113p7,START=20240101000000,END=20240101000000,LON=6.8,LAT=50.25,Z1=5,Z2=145,\
         VERTICAL_REF=agl,PARTICLES={PARTICLES},MASS_SPECIES='48'"
    );
    driver_with_release(ctx, mode, &input, no_horizontal_motion())
}

fn driver_with_release(
    ctx: &Arc<GpuContext>,
    mode: ForwardTimeLoopMode,
    input: &str,
    velocity_to_grid_scale: crate::physics::VelocityToGridScale,
) -> ForwardTimeLoopDriver {
    let mut transport = gas_settling(1);
    transport.species[0].particle_density_kg_m3 = None;
    let species = transport.species.clone();
    let path = std::path::Path::new("s113p7/RELEASES");
    let declared = crate::config::ReleaseConfig::parse_many(input, path).unwrap();
    let releases =
        crate::config::ReleaseConfig::normalize_forward_mass(&declared, &species).unwrap();
    let config = ForwardTimeLoopConfig {
        transport_settling: Some(transport),
        start_timestamp: timestamp(0),
        end_timestamp: timestamp(TRANSPORT_STEPS * STEP),
        timestep_seconds: STEP,
        velocity_to_grid_scale,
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
    let mut observer = None;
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
                let observer = observer.get_or_insert_with(|| self::observer(&ctx, &owners));
                let step = driver.run_timestep_observing_inputs(&owners, &forcing, observer);
                let (report, observation) =
                    pollster::block_on(step).expect("read actual production inputs");
                pollster::block_on(driver.observe_weather(&owners)).expect("prepared weather");
                if driver.has_remaining_steps() {
                    let observation = observation.expect("transport inputs");
                    let heights = observation.samples.iter().map(|s| s.height_agl_m);
                    assert!(heights.eq(OBSERVED_HEIGHTS));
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
    lanes: &[crate::simulation::ForwardLaneObservation],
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
fn test_standard_native_input_observer_is_neutral() {
    assert!(run(Input::CanonicalOnly) == run(Input::Observed));
}

/// Ground, between the heights of the particles, and above the highest level.
const OBSERVED_HEIGHTS: [f32; 5] = [0.0, 20.0, 75.0, 700.0, 90_000.0];

fn observer(ctx: &GpuContext, met: &CanonicalMeteorologyResources<'_>) -> ForwardInputObserver {
    let grid = met.bracket().horizontal_grid();
    ForwardInputObserver::new(ctx, grid, PARTICLES, &OBSERVED_HEIGHTS).expect("observer")
}

/// Weather whose wind differs between all cells, levels and analyses.
fn varying_snapshots() -> Vec<Snapshot> {
    let mut snapshots = snapshots();
    for (analysis, snapshot) in snapshots.iter_mut().enumerate() {
        for (id, [offset, x, level]) in [
            (FieldId::WindU, [2.0, 0.25, 0.75]),
            (FieldId::WindV, [-1.0, -0.125, 0.5]),
        ] {
            for (index, value) in field_mut(snapshot, id).values.iter_mut().enumerate() {
                let steps = [index % CELLS, index / CELLS, analysis].map(|n| n as f32);
                *value = offset + x * steps[0] + level * steps[1] + steps[2];
            }
        }
    }
    snapshots
}

/// Both transport steps of a new run, with what an observation needs afterwards.
struct Observed<'a> {
    ctx: &'a Arc<GpuContext>,
    driver: &'a ForwardTimeLoopDriver,
    met: &'a CanonicalMeteorologyResources<'a>,
    /// Report of the first and of the second step.
    reports: [ForwardStepReport; 2],
    observer: ForwardInputObserver,
}

impl Observed<'_> {
    fn samples(
        &self,
        met: &CanonicalMeteorologyResources<'_>,
        step: usize,
    ) -> Result<Vec<ForwardFieldSample>, TimeLoopError> {
        let report = &self.reports[step];
        let observed = self
            .driver
            .observe_accepted_step(met, report, &self.observer);
        pollster::block_on(observed).map(|found| found.expect("a transport step").samples)
    }

    fn weather(&self) -> ForwardWeatherObservation {
        pollster::block_on(self.driver.observe_weather(self.met)).expect("prepared weather")
    }
}

/// Run two steps on the first bracket of `snapshots`, then `check`.
fn after_two_steps<T>(snapshots: Vec<Snapshot>, check: impl FnOnce(&Observed<'_>) -> T) -> T {
    let ctx = device();
    let mut driver = driver(&ctx, ForwardTimeLoopMode::Standard);
    let stream = stream(&ctx, snapshots).with_pbl_surface().unwrap();
    let mut stream = pollster::block_on(stream.with_air_density()).unwrap();
    let bracket = pollster::block_on(stream.next_bracket()).unwrap().unwrap();
    let mut slot = CanonicalMeteorologySlot::default();
    let prepared = driver
        .prepare_canonical_meteorology(bracket.canonical().unwrap(), &mut slot)
        .unwrap();
    let met = Arc::clone(prepared.resources());
    drop(prepared);
    let forcing = ForwardStepForcing::default();
    let reports =
        [0, 1].map(|_| pollster::block_on(driver.run_timestep(met.as_ref(), &forcing)).unwrap());
    let observer = observer(&ctx, &met);
    check(&Observed {
        ctx: &ctx,
        driver: &driver,
        met: &met,
        reports,
        observer,
    })
}

/// In every particle lane the pass of the observer has the U, V and W that the transport sampled first and
/// the density pair of the turbulence. All of them differ between lanes, heights and times.
#[test]
fn test_input_observer_reads_the_buffers_of_the_step() {
    after_two_steps(varying_snapshots(), |run| {
        let samples = run.samples(run.met, 1).expect("equal words");
        let changes = |value: fn(&ForwardFieldSample) -> f32| {
            // Below the ground level and above the highest one the samplers clamp.
            samples[..4]
                .windows(2)
                .all(|s| value(&s[0]).to_bits() != value(&s[1]).to_bits())
        };
        assert!(changes(|s| s.wind_m_s[0]) && changes(|s| s.wind_m_s[1]));
        assert!(changes(|s| s.wind_m_s[2]) && changes(|s| s.air_density_kg_m3));

        let sampling = run.driver.test_turbulence_sampling().expect("lanes");
        let queries = sampling.observation_query_buffer(run.ctx).unwrap();
        let at = |step: usize| {
            let seconds = run.reports[step].simulation_time_seconds;
            let times = run.met.bracket().resolve_step_times(seconds, STEP).unwrap();
            let lanes = run
                .observer
                .sample(run.ctx, run.met, times.current, &queries);
            pollster::block_on(lanes).expect("samples")
        };
        let (_, _, _, transport, _) = pollster::block_on(run.driver.test_advection_state());
        let lanes = at(1);
        assert_eq!(lanes.len(), PARTICLES + OBSERVED_HEIGHTS.len());
        for (slot, lane) in lanes[..PARTICLES].iter().enumerate() {
            let expected = [0, 1, 2].map(|k| transport[k * PARTICLES + slot].to_bits());
            assert_eq!(lane.expect("active").wind_m_s.map(f32::to_bits), expected);
        }
        // Another analysis time gives other values at the same lanes.
        assert!(at(0).iter().zip(&lanes).all(|(a, b)| a != b));

        // The PBL lanes that the turbulence kernel bound lie inside the ranges of the grids.
        let found = run
            .driver
            .observe_accepted_step(run.met, &run.reports[1], &run.observer);
        let found = pollster::block_on(found)
            .unwrap()
            .expect("a transport step");
        let [ustar, _, wstar, hmix] = run.weather().surface;
        for lane in &found.lanes {
            for (value, field) in [
                (lane.ustar_m_s, &ustar),
                (lane.wstar_m_s, &wstar),
                (lane.mixing_height_m, &hmix),
            ] {
                assert!(field.min[0] <= value && value <= field.max[0], "{value}");
            }
        }
    });
}

/// Each change of a source changes the quantities of this source in the observation and no other.
#[test]
fn test_input_observer_follows_each_changed_source() {
    let observe = |snapshots| {
        after_two_steps(snapshots, |run| {
            (run.weather(), run.samples(run.met, 1).expect("samples"))
        })
    };
    let (weather, samples) = observe(varying_snapshots());
    assert_eq!(
        weather.surface.each_ref().map(|field| field.cells),
        [2 * CELLS; 4]
    );
    assert_eq!(
        weather.levels.each_ref().map(|field| field.cells),
        [2 * CELLS; 5]
    );
    assert_eq!(
        weather.levels[0].min.len(),
        weather.model_heights_agl_m.len()
    );

    // One cell of the second analysis, far from the particles: the ranges show it, the samples do not.
    let mut changed = varying_snapshots();
    field_mut(&mut changed[1], FieldId::WindU).values[CELLS - 1] += 500.0;
    let (other, unchanged) = observe(changed);
    assert_ne!(other.levels[0].max, weather.levels[0].max);
    for k in [1, 3, 4] {
        assert_eq!(other.levels[k], weather.levels[k]);
    }
    assert_eq!(unchanged, samples);
    let mut changed = varying_snapshots();
    field_mut(&mut changed[1], FieldId::SensibleHeatFlux).values[CELLS - 1] = -900.0;
    let (other, _) = observe(changed);
    assert_ne!(other.surface[1], weather.surface[1]);
    assert_eq!(other.levels, weather.levels);

    // The complete second analysis: only the time between both analyses can show it.
    let mut changed = varying_snapshots();
    for value in &mut field_mut(&mut changed[1], FieldId::WindV).values {
        *value += 3.0;
    }
    let (_, other) = observe(changed);
    for (a, b) in other.iter().zip(&samples).skip(1) {
        assert_eq!(a.wind_m_s[0].to_bits(), b.wind_m_s[0].to_bits());
        assert!(a.wind_m_s[1] > b.wind_m_s[1]);
        assert_eq!(a.air_density_kg_m3.to_bits(), b.air_density_kg_m3.to_bits());
    }

    // U and V exchanged.
    let mut changed = varying_snapshots();
    for snapshot in &mut changed {
        for [east, north] in [
            [FieldId::WindU, FieldId::WindV],
            [FieldId::WindU10m, FieldId::WindV10m],
        ] {
            let values = field_mut(snapshot, east).values.clone();
            let values = std::mem::replace(&mut field_mut(snapshot, north).values, values);
            field_mut(snapshot, east).values = values;
        }
    }
    let (other, exchanged) = observe(changed);
    assert_eq!(
        [&other.levels[0], &other.levels[1]],
        [&weather.levels[1], &weather.levels[0]]
    );
    for (a, b) in exchanged.iter().zip(&samples) {
        assert_eq!(a.wind_m_s[..2], [b.wind_m_s[1], b.wind_m_s[0]]);
    }
}

/// An observation that is not the one of the step, or that misses a pass, is an error.
#[test]
fn test_input_observer_refuses_foreign_and_missing_samples() {
    use crate::gpu::meteorology::shared_wind::start_wind::TEST_WIND_LANES;
    use crate::simulation::timeloop::TEST_WITHOUT_DENSITY;
    let refusal = |result: Result<Vec<ForwardFieldSample>, TimeLoopError>| match result {
        Err(TimeLoopError::CanonicalMeteorology(MeteorologyCompositionError::Incompatible(
            text,
        ))) => text,
        other => panic!("not refused: {other:?}"),
    };
    let mut warmer = varying_snapshots();
    for value in &mut field_mut(&mut warmer[0], FieldId::Temperature).values {
        *value += 1.0;
    }
    after_two_steps(varying_snapshots(), |run| {
        run.samples(run.met, 1).expect("the observation itself");
        TEST_WIND_LANES.set(Some(0));
        assert!(refusal(run.samples(run.met, 1)).contains("did not complete"));
        TEST_WITHOUT_DENSITY.set(true);
        assert!(refusal(run.samples(run.met, 1)).contains("no valid sample"));
        // The time of the step before.
        assert!(refusal(run.samples(run.met, 0)).contains("other values than the step"));

        // Another bracket on the same device.
        let stream = stream(run.ctx, warmer).with_pbl_surface().unwrap();
        let mut stream = pollster::block_on(stream.with_air_density()).unwrap();
        let bracket = pollster::block_on(stream.next_bracket()).unwrap().unwrap();
        let mut slot = CanonicalMeteorologySlot::default();
        let mut foreign = driver(run.ctx, ForwardTimeLoopMode::Standard);
        let prepared = foreign
            .prepare_canonical_meteorology(bracket.canonical().unwrap(), &mut slot)
            .unwrap();
        let foreign_met = Arc::clone(prepared.resources());
        drop(prepared);
        pollster::block_on(
            foreign.run_timestep(foreign_met.as_ref(), &ForwardStepForcing::default()),
        )
        .unwrap();
        assert!(refusal(run.samples(&foreign_met, 1)).contains("other values than the step"));
        run.samples(run.met, 1)
            .expect("the refusals changed nothing");

        let lanes = (PARTICLES + OBSERVED_HEIGHTS.len()) as u64;
        assert_eq!(run.observer.device_bytes(), 68 * lanes + 20);
        let grid = run.met.bracket().horizontal_grid();
        for heights in [&[][..], &[-1.0], &[f32::NAN]] {
            assert!(ForwardInputObserver::new(run.ctx, grid, PARTICLES, heights).is_err());
        }
        let other = ForwardInputObserver::new(run.ctx, grid, PARTICLES + 1, &[1.0]).unwrap();
        let forcing = ForwardStepForcing::default();
        let step = foreign.run_timestep_observing_inputs(&foreign_met, &forcing, &other);
        assert!(pollster::block_on(step).is_err(), "another population");
        assert_eq!(
            foreign.current_time_seconds(),
            START_SECONDS + STEP,
            "refused before the step"
        );
    });
}

/// The gate marks a particle above the layer with the sign of its mixing height (#642). An observation
/// has the height itself, equal to the one of a particle in the layer at the same place.
#[test]
fn test_input_observer_reports_the_mixing_height_above_the_layer() {
    const IN_LAYER_M: f32 = 20.0;
    let ctx = device();
    // Every second particle at `height_m`, the others in the layer. The lanes lie in different cells.
    let observe = |height_m: f32| {
        let mut driver = driver(&ctx, ForwardTimeLoopMode::Standard);
        let stream = stream(&ctx, snapshots()).with_pbl_surface().unwrap();
        let mut stream = pollster::block_on(stream.with_air_density()).unwrap();
        let bracket = pollster::block_on(stream.next_bracket()).unwrap().unwrap();
        let mut slot = CanonicalMeteorologySlot::default();
        // This synthetic air has no tropopause, which a particle above the layer needs (#643).
        let columns = (&[12_000.0; CELLS][..], &[2; CELLS][..]);
        let canonical = bracket.canonical().unwrap();
        let canonical = canonical.with_test_tropopause(&ctx, [columns; 2]);
        let prepared = driver
            .prepare_canonical_meteorology(canonical, &mut slot)
            .unwrap();
        let met = Arc::clone(prepared.resources());
        drop(prepared);
        let forcing = ForwardStepForcing::default();
        // The first step releases the particles.
        pollster::block_on(driver.run_timestep(met.as_ref(), &forcing)).unwrap();
        let mut particles = pollster::block_on(driver.test_raw_particles());
        for (slot, particle) in particles.iter_mut().enumerate() {
            let [x, y] = [slot % (SHAPE.0 - 1), slot / (SHAPE.0 - 1) % (SHAPE.1 - 1)];
            [particle.cell_x, particle.cell_y] = [x, y].map(|cell| i32::try_from(cell).unwrap());
            particle.pos_z = if slot % 2 == 0 { height_m } else { IN_LAYER_M };
        }
        driver.test_prescribe_particles(&particles);
        let observer = observer(&ctx, &met);
        let step = driver.run_timestep_observing_inputs(&met, &forcing, &observer);
        let (_, observation) = pollster::block_on(step).unwrap();
        let marks: Vec<[f32; 4]> = pollster::block_on(crate::gpu::download_buffer_typed(
            driver.meteorology_context(),
            driver.test_turbulence_sampling().unwrap().test_pbl_values(),
            PARTICLES,
            "marked mixing heights",
        ))
        .unwrap();
        (observation.expect("a transport step"), marks)
    };
    let (inside, unmarked) = observe(IN_LAYER_M);
    let heights: Vec<f32> = inside.lanes.iter().map(|l| l.mixing_height_m).collect();
    assert_eq!(heights.len(), PARTICLES);
    assert!(unmarked.iter().all(|lane| lane[3] > 0.0));
    assert!(heights.iter().all(|h| *h > IN_LAYER_M), "{heights:?}");
    let different: std::collections::BTreeSet<u32> = heights.iter().map(|h| h.to_bits()).collect();
    assert!(different.len() > 2, "a mix-up of lanes has to show");

    let layer_m = heights.iter().copied().fold(0.0, f32::max);
    let top_m = *inside.wind_model_heights_agl_m.last().unwrap();
    assert!(layer_m < top_m, "{layer_m} m, {top_m} m");
    let (observed, marks) = observe(f32::midpoint(layer_m, top_m));
    assert_eq!(observed.lanes.len(), PARTICLES);
    for (lane, expected_m) in observed.lanes.iter().zip(&heights) {
        let is_above = lane.slot % 2 == 0;
        assert_eq!(marks[lane.slot][3] < 0.0, is_above, "mark of the gate");
        // Both runs use the same observer, so only the buffer of the step can show a mix-up of lanes.
        assert_eq!(
            marks[lane.slot][3].abs().to_bits(),
            lane.mixing_height_m.to_bits(),
            "own lane"
        );
        assert_eq!(
            lane.mixing_height_m.to_bits(),
            expected_m.to_bits(),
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

/// Weather with 3 m/s to the east and 4 m/s to the north.
fn uniform_wind_snapshots() -> Vec<Snapshot> {
    let mut snapshots = snapshots();
    for snapshot in &mut snapshots {
        for (field, speed) in [
            (FieldId::WindU, 3.0),
            (FieldId::WindU10m, 3.0),
            (FieldId::WindV, 4.0),
            (FieldId::WindV10m, 4.0),
        ] {
            field_mut(snapshot, field).values.fill(speed);
        }
    }
    snapshots
}

/// Compare motion driven by both newly initialized and carried pairs over two weather brackets.
#[test]
fn test_standard_native_release_turbulence_precedes_first_displacement() {
    const HORIZONTAL_SCALE: f32 = 1.0e-6;
    let ctx = device();
    let inputs = [0, STEP, SPAN_SECONDS].map(|offset| {
        let instant = timestamp(offset);
        format!(
            "ID=r{offset},START={instant},END={instant},LON=6.8,LAT=50.25,Z1=50,Z2=55,\
             VERTICAL_REF=agl,PARTICLES=16,MASS_SPECIES='16'"
        )
    });
    let mut driver = driver_with_release(
        &ctx,
        ForwardTimeLoopMode::Standard,
        &inputs.join("\n"),
        crate::physics::VelocityToGridScale {
            x_grid_per_meter: HORIZONTAL_SCALE,
            y_grid_per_meter: HORIZONTAL_SCALE,
            ..crate::physics::VelocityToGridScale::IDENTITY
        },
    );
    let stream = stream(&ctx, uniform_wind_snapshots())
        .with_pbl_surface()
        .unwrap();
    let mut stream = pollster::block_on(stream.with_air_density()).unwrap();
    let forcing = ForwardStepForcing::default();
    let mut prior = vec![<crate::particles::Particle as bytemuck::Zeroable>::zeroed(); PARTICLES];
    let mut released = 0;
    let mut continued = 0;
    while let Some(bracket) = pollster::block_on(stream.next_bracket()).unwrap() {
        let later = bracket.analyses()[1].epoch();
        let mut slot = CanonicalMeteorologySlot::default();
        let prepared = driver
            .prepare_canonical_meteorology(bracket.canonical().unwrap(), &mut slot)
            .unwrap();
        let owners = Arc::clone(prepared.resources());
        drop(prepared);
        while driver.current_time_seconds() < later {
            let time = driver.current_time_seconds() - START_SECONDS;
            let report =
                pollster::block_on(driver.run_timestep(owners.as_ref(), &forcing)).unwrap();
            let payload = pollster::block_on(driver.download_last_release()).unwrap();
            let expected = if [0, STEP, SPAN_SECONDS].contains(&time) {
                16
            } else {
                0
            };
            assert_eq!(report.released_count, expected);
            assert_eq!(payload.len(), expected);
            let final_particles = pollster::block_on(driver.test_raw_particles());
            let mut saw_initialized_displacement = false;
            for (slot, (before, after)) in prior.iter().zip(&final_particles).enumerate() {
                let fresh = report.released_slots.iter().position(|&s| s == slot);
                let before = fresh.map_or(before, |member| &payload[member]);
                if !before.is_active() || !after.is_active() {
                    continue;
                }
                if fresh.is_some() {
                    assert_eq!(before.cbt, 1);
                    assert!(before.turb_w.abs() <= 3.0);
                } else {
                    continued += 1;
                }
                let offset = STEP as f32 * HORIZONTAL_SCALE;
                let x = 3.0 + 0.6 * before.turb_u - 0.8 * before.turb_v;
                let y = 4.0 + 0.8 * before.turb_u + 0.6 * before.turb_v;
                let actual = [
                    (after.cell_x - before.cell_x) as f32 + after.pos_x - before.pos_x,
                    (after.cell_y - before.cell_y) as f32 + after.pos_y - before.pos_y,
                ];
                assert!(
                    (actual[0] - x * offset).abs() <= 3e-6,
                    "step {time}, slot {slot}: {actual:?}, expected {:?}",
                    [x * offset, y * offset]
                );
                assert!(
                    (actual[1] - y * offset).abs() <= 3e-6,
                    "step {time}, slot {slot}: {actual:?}, expected {:?}",
                    [x * offset, y * offset]
                );
                if fresh.is_some() && (actual[0] - 3.0 * offset).abs() > 3e-6 {
                    saw_initialized_displacement = true;
                }
            }
            if expected != 0 {
                assert!(
                    saw_initialized_displacement,
                    "step {time} used the zero-state displacement"
                );
            }
            released += payload.len();
            prior = final_particles;
        }
    }
    assert_eq!(released, PARTICLES);
    assert!(
        continued > PARTICLES,
        "continued lanes across the bracket transition"
    );
    println!("RELEASE-650 production first displacement: {released} releases, {continued} continuations, {:?}", GpuAdapterEvidence::from_context(&ctx));
}

/// Releases of 16 particles each at these offsets from the start [s], 50 to 55 m above ground.
fn staggered_releases(offsets: &[i64]) -> String {
    let lines: Vec<_> = offsets
        .iter()
        .map(|&offset| release_line("r", [offset; 2], [50, 55]))
        .collect();
    lines.join("\n")
}

fn release_line(id: &str, [start, end]: [i64; 2], [bottom_m, top_m]: [i64; 2]) -> String {
    format!(
        "ID={id}{start},START={},END={},LON=6.8,LAT=50.25,Z1={bottom_m},Z2={top_m},\
         VERTICAL_REF=agl,PARTICLES=16,MASS_SPECIES='16'",
        timestamp(start),
        timestamp(end)
    )
}

/// What a step released, its slots at the start of the step, and the population after the step.
struct DrivenStep {
    index: i64,
    slots: Vec<usize>,
    payload: Vec<crate::particles::Particle>,
    particles: Vec<crate::particles::Particle>,
}

/// The complete run on the weather stream with a declared tropopause, and the closing boundary.
fn drive(
    driver: &mut ForwardTimeLoopDriver,
    ctx: &Arc<GpuContext>,
    weather: Vec<Snapshot>,
    mut each: impl FnMut(&ForwardTimeLoopDriver, DrivenStep),
) {
    let stream = stream(ctx, weather).with_pbl_surface().unwrap();
    let mut stream = pollster::block_on(stream.with_air_density()).unwrap();
    let forcing = ForwardStepForcing::default();
    while let Some(bracket) = pollster::block_on(stream.next_bracket()).unwrap() {
        let last = bracket.analyses()[1].epoch();
        let mut slot = CanonicalMeteorologySlot::default();
        // The synthetic columns have none.
        let tropopause = (&[8_000.0_f32; CELLS][..], &[2_u32; CELLS][..]);
        let source = bracket.canonical().unwrap();
        let source = source.with_test_tropopause(ctx, [tropopause; 2]);
        let prepared = driver
            .prepare_canonical_meteorology(source, &mut slot)
            .unwrap();
        let owners = Arc::clone(prepared.resources());
        drop(prepared);
        while driver.has_remaining_steps()
            && (driver.current_time_seconds() < last || stream.require_complete().is_ok())
        {
            let index = (driver.current_time_seconds() - START_SECONDS) / STEP;
            let report =
                pollster::block_on(driver.run_timestep(owners.as_ref(), &forcing)).unwrap();
            let step = DrivenStep {
                index,
                slots: report.released_slots,
                payload: pollster::block_on(driver.download_last_release()).unwrap(),
                particles: pollster::block_on(driver.test_raw_particles()),
            };
            each(driver, step);
        }
        if !driver.has_remaining_steps() {
            let error = pollster::block_on(driver.run_timestep(owners.as_ref(), &forcing));
            assert!(matches!(error, Err(TimeLoopError::SimulationComplete)));
        }
    }
    pollster::block_on(driver.finalize()).unwrap();
}

/// The driver gives the release stage the analyses, time weights, key and block of the release, and the
/// transport of each step consumes the block of that step.
///
/// The host calculates both from the address contract and from the boundary-layer values that the
/// transport samples at the same place and time. The transport numbers are visible in the fused kernel
/// only, so a run with separated kernels checks the release alone.
#[test]
fn test_standard_native_release_turbulence_uses_its_analyses_and_addresses() {
    use crate::gpu::release_turbulence::tests::{
        host_numbers, same_numbers, NUMBER_BOUND, OBSERVE_TRANSPORT_NUMBERS,
    };
    use crate::gpu::turbulence_inputs::TEST_LANE_RULE;
    use crate::physics::hanna::{compute_hanna_params, HannaInputs};
    use crate::physics::{LogicalPhiloxLayout, ParticlePhiloxProcess};
    /// Share of a standard deviation, the registered profile rule of #500.
    const PROFILE_BOUND: f32 = 1e-4;

    let ctx = device();
    let config = ForwardTimeLoopConfig::default();
    let (key, base) = (config.philox_key, config.initial_philox_counter);
    let population =
        crate::particle_identity::LogicalParticlePopulation::new(PARTICLES as u64).unwrap();
    let layout = |process| LogicalPhiloxLayout::new(population, process).unwrap();
    let release = layout(ParticlePhiloxProcess::ReleaseTurbulence);
    let transport = layout(ParticlePhiloxProcess::Turbulence {
        vertical_substeps: config.langevin_vertical_substeps,
    });
    let numbers = |layout: LogicalPhiloxLayout, step: i64, p: &crate::particles::Particle| {
        let id = p.logical_identity().unwrap();
        let step = u32::try_from(step).unwrap();
        host_numbers(layout.counter(base, step, id, 0).unwrap(), key)
    };
    let run = |is_observed: bool| {
        TEST_LANE_RULE.set(is_observed.then_some(OBSERVE_TRANSPORT_NUMBERS));
        let mut driver = driver_with_release(
            &ctx,
            ForwardTimeLoopMode::Standard,
            &staggered_releases(&[0, STEP, SPAN_SECONDS]),
            no_horizontal_motion(),
        );
        TEST_LANE_RULE.set(None);
        let (mut states, mut released, mut transported) = (Vec::new(), 0, 0);
        let mut has_fused_kernel = true;
        drive(&mut driver, &ctx, snapshots(), |driver, step| {
            states.extend(step.particles.iter().map(|p| {
                let floats = [p.pos_x, p.pos_y, p.pos_z, p.turb_u, p.turb_v, p.turb_w];
                (floats.map(f32::to_bits), p.cbt, p.logical_identity())
            }));
            if step.index == TRANSPORT_STEPS {
                return;
            }
            has_fused_kernel &= driver
                .test_operator_trace()
                .contains(&"fused-hanna-langevin");
            let lanes: Vec<[f32; 4]> = pollster::block_on(crate::gpu::download_buffer_typed(
                driver.meteorology_context(),
                driver.test_turbulence_sampling().unwrap().test_pbl_values(),
                PARTICLES,
                "boundary-layer values at the start of the step",
            ))
            .unwrap();
            for (particle, slot) in step.payload.iter().zip(&step.slots) {
                let [ust, wst, oli, h] = lanes[*slot];
                let hanna = compute_hanna_params(HannaInputs {
                    ust,
                    wst,
                    ol: 1.0 / oli,
                    h: h.abs(),
                    z: particle.pos_z,
                });
                let [u, v, w] = numbers(release, 0, particle);
                for (value, expected, sigma) in [
                    (particle.turb_u, u * hanna.sigu, hanna.sigu),
                    (particle.turb_v, v * hanna.sigv, hanna.sigv),
                ] {
                    assert!(
                        (value - expected).abs() <= PROFILE_BOUND * sigma,
                        "step {}, slot {slot}: {value} m/s instead of {expected} m/s",
                        step.index
                    );
                }
                assert!((particle.turb_w - w).abs() <= NUMBER_BOUND);
                assert_eq!(particle.cbt, 1);
                released += 1;
            }
            if !is_observed {
                return;
            }
            for particle in step.particles.iter().filter(|p| p.is_active()) {
                let seen = [particle.vel_u, particle.vel_v, particle.vel_w];
                assert!(
                    same_numbers(seen, numbers(transport, step.index, particle)),
                    "step {}: {seen:?}",
                    step.index
                );
                for (name, wrong) in [
                    ("next step", numbers(transport, step.index + 1, particle)),
                    ("release", numbers(release, 0, particle)),
                ] {
                    assert!(!same_numbers(seen, wrong), "block of the {name}");
                }
                transported += 1;
            }
        });
        assert_eq!(released, PARTICLES);
        (states, transported, has_fused_kernel)
    };
    let (plain, _, has_fused_kernel) = run(false);
    if has_fused_kernel {
        let (observed, transported, _) = run(true);
        assert!(plain == observed, "the observation changed the run");
        // 16 particles in all steps, 16 without the first one, 16 in the second bracket.
        assert_eq!(transported, 16 * (8 + 7 + 4));
        println!("RELEASE-650 driver addresses: {transported} transport lanes");
    } else {
        println!("RELEASE-650 driver addresses: release only, the kernels are separated");
    }
}

/// A release at the last boundary is placed and booked, and stays without a turbulent start state:
/// the original leaves its loop before `init_particle` (`timemanager_mod.f90:353, 418, 477`).
#[test]
fn test_standard_native_release_turbulence_leaves_the_last_boundary_uninitialized() {
    let ctx = device();
    let end = TRANSPORT_STEPS * STEP;
    let mut driver = driver_with_release(
        &ctx,
        ForwardTimeLoopMode::Standard,
        &release_line("window", [0, end], [50, 55]),
        no_horizontal_motion(),
    );
    let (mut released, mut at_the_end) = (0, 0);
    drive(&mut driver, &ctx, snapshots(), |driver, step| {
        released += step.payload.len();
        for particle in &step.payload {
            let velocity = [particle.turb_u, particle.turb_v, particle.turb_w];
            assert_eq!(particle.cbt, 1);
            if step.index == TRANSPORT_STEPS {
                assert_eq!(velocity.map(f32::to_bits), [0; 3]);
                // The criterion by which a continued original run would initialize it (477).
                assert_eq!(i64::from(particle.time_mem), START_SECONDS + end);
                let same = |p: &&crate::particles::Particle| {
                    p.logical_identity() == particle.logical_identity()
                };
                let resident = step.particles.iter().find(same).unwrap();
                assert!(resident.is_active());
                assert_eq!(bytemuck::bytes_of(resident), bytemuck::bytes_of(particle));
                at_the_end += 1;
            } else {
                assert!(velocity.iter().all(|value| *value != 0.0), "{velocity:?}");
            }
        }
        if step.index == TRANSPORT_STEPS {
            let closed = pollster::block_on(driver.test_ledger_closes_without_residual()).unwrap();
            assert!(closed.into_iter().all(|species| species));
        }
    });
    assert_eq!(released, 16, "every particle of the window");
    assert!(at_the_end > 0, "no release at the last boundary");
}

/// Missing inputs of the release stage are an error before anything is released.
#[test]
fn test_standard_native_release_turbulence_refuses_missing_inputs() {
    use MeteorologyCompositionError::{Missing, Unsupported};
    let ctx = device();
    let weather = Weather::new();
    let forcing = ForwardStepForcing::default();
    let (wind, surfaces) = (unused_wind(), [foreign_surface(), foreign_surface()]);

    // Host fields give the transport its grids, but not the release.
    let mut driver = self::driver(&ctx, ForwardTimeLoopMode::Standard);
    let (uv, w) = winds(&ctx, &weather);
    let density = weather.density(&ctx, &uv);
    let bracket = weather
        .plain_bracket(uv, w)
        .with_air_density(density)
        .unwrap();
    let mut slot = CanonicalMeteorologySlot::default();
    let prepared = driver
        .prepare_canonical_meteorology(bracket, &mut slot)
        .unwrap();
    let owners = Arc::clone(prepared.resources());
    drop(prepared);
    let met = with_host_fields(&owners, &wind, &surfaces);
    match pollster::block_on(driver.run_timestep(&met, &forcing)) {
        Err(TimeLoopError::CanonicalMeteorology(Missing(name))) => {
            assert!(name.contains("analysis PBL grids"), "{name}");
        }
        other => panic!("release without PBL grids: {other:?}"),
    }
    assert_untouched(&driver, "no analysis PBL grids");

    // Particles without logical identities have no random address.
    let driver = self::driver(&ctx, ForwardTimeLoopMode::Standard);
    let mut slot = CanonicalMeteorologySlot::default();
    let prepared = driver
        .prepare_canonical_meteorology(weather.bracket(&ctx), &mut slot)
        .unwrap();
    let owners = Arc::clone(prepared.resources());
    drop(prepared);
    let time = owners
        .bracket()
        .resolve_step_times(START_SECONDS, STEP)
        .unwrap();
    let crate::gpu::meteorology::MeteorologyTimeSelection::Instantaneous(time) = time.current
    else {
        panic!("start of a step");
    };
    let store = crate::particles::ParticleStore::with_capacity(PARTICLES);
    let anonymous = crate::gpu::ParticleBuffers::from_store(&ctx, &store);
    let error = crate::gpu::release::ReleaseProducer::new(&ctx, [0; 4])
        .prepare_turbulence(
            &ctx,
            owners.pbl_surface().unwrap(),
            time,
            &anonymous,
            0..PARTICLES,
            [1, 2],
            [0; 4],
        )
        .unwrap_err();
    assert!(matches!(error, Missing(name) if name.contains("logical particle IDs")));

    // Backward receptors are releases too (#113).
    let mut backward = backward_driver_with_production_start();
    let mut slot = CanonicalMeteorologySlot::default();
    let source = weather.bracket(backward.meteorology_context());
    let prepared = backward
        .prepare_canonical_meteorology(source, &mut slot)
        .unwrap();
    let owners = Arc::clone(prepared.resources());
    drop(prepared);
    let met = with_host_fields(&owners, &wind, &surfaces);
    match pollster::block_on(backward.run_timestep(&met, &forcing)) {
        Err(TimeLoopError::CanonicalMeteorology(Unsupported(name))) => {
            assert!(name.contains("backward receptors"), "{name}");
        }
        other => panic!("backward release: {other:?}"),
    }
    let particles = pollster::block_on(backward.test_raw_particles());
    assert!(particles.iter().all(|particle| !particle.is_active()));
}

/// One release box reaches over the mixing height. In the driver, each of its particles gets the rule of
/// its place, with the numbers of its own release block. The first step of a particle above the layer
/// takes the block of that step and leaves the released state as it is.
#[test]
fn test_standard_native_release_covers_both_sides_of_the_mixing_height() {
    use crate::gpu::release_turbulence::tests::{host_numbers, NUMBER_BOUND};
    use crate::physics::hanna::{compute_hanna_params, HannaInputs};
    use crate::physics::{LogicalPhiloxLayout, ParticlePhiloxProcess};
    const HORIZONTAL_SCALE: f32 = 1.0e-6;
    const PROFILE_BOUND: f32 = 1e-4;
    let ctx = device();
    let config = ForwardTimeLoopConfig::default();
    let (key, base) = (config.philox_key, config.initial_philox_counter);
    let population =
        crate::particle_identity::LogicalParticlePopulation::new(PARTICLES as u64).unwrap();
    let numbers = |process, step: i64, p: &crate::particles::Particle| {
        let layout = LogicalPhiloxLayout::new(population, process).unwrap();
        let (step, id) = (u32::try_from(step).unwrap(), p.logical_identity().unwrap());
        host_numbers(layout.counter(base, step, id, 0).unwrap(), key)
    };
    let releases: Vec<_> = [0, STEP, SPAN_SECONDS]
        .map(|offset| release_line("box", [offset; 2], [10, 200]))
        .into();
    let mut driver = driver_with_release(
        &ctx,
        ForwardTimeLoopMode::Standard,
        &releases.join(
            "
",
        ),
        crate::physics::VelocityToGridScale {
            x_grid_per_meter: HORIZONTAL_SCALE,
            y_grid_per_meter: HORIZONTAL_SCALE,
            ..crate::physics::VelocityToGridScale::IDENTITY
        },
    );
    let (mut in_layer, mut above, mut next_block) = (0, 0, 0);
    let mut layer_m = [f32::INFINITY, 0.0];
    drive(
        &mut driver,
        &ctx,
        uniform_wind_snapshots(),
        |driver, step| {
            if step.index == TRANSPORT_STEPS {
                return;
            }
            let lanes: Vec<[f32; 4]> = pollster::block_on(crate::gpu::download_buffer_typed(
                driver.meteorology_context(),
                driver.test_turbulence_sampling().unwrap().test_pbl_values(),
                PARTICLES,
                "boundary-layer values at the start of the step",
            ))
            .unwrap();
            for (released, slot) in step.payload.iter().zip(&step.slots) {
                let [ust, wst, oli, h] = lanes[*slot];
                let [u, v, w] = numbers(ParticlePhiloxProcess::ReleaseTurbulence, 0, released);
                assert_eq!(released.cbt, 1);
                layer_m = [layer_m[0].min(h.abs()), layer_m[1].max(h.abs())];
                if released.pos_z <= h.abs() {
                    let hanna = compute_hanna_params(HannaInputs {
                        ust,
                        wst,
                        ol: 1.0 / oli,
                        h: h.abs(),
                        z: released.pos_z,
                    });
                    assert!((released.turb_u - u * hanna.sigu).abs() <= PROFILE_BOUND * hanna.sigu);
                    assert!((released.turb_v - v * hanna.sigv).abs() <= PROFILE_BOUND * hanna.sigv);
                    assert!((released.turb_w - w).abs() <= NUMBER_BOUND);
                    in_layer += 1;
                    continue;
                }
                assert!(
                    h < 0.0,
                    "the step treats the particle as one above the layer"
                );
                assert!((released.turb_u / 0.3 - u).abs() <= NUMBER_BOUND);
                assert!((released.turb_v / 0.3 - v).abs() <= NUMBER_BOUND);
                assert_eq!(released.turb_w.to_bits(), 0);
                let moved = &step.particles[*slot];
                let state = |p: &crate::particles::Particle| {
                    let velocity = [p.turb_u, p.turb_v, p.turb_w].map(f32::to_bits);
                    (velocity, p.cbt, p.logical_identity())
                };
                assert_eq!(state(moved), state(released));
                let offset = STEP as f32 * HORIZONTAL_SCALE;
                let actual = [
                    (moved.cell_x - released.cell_x) as f32 + moved.pos_x - released.pos_x,
                    (moved.cell_y - released.cell_y) as f32 + moved.pos_y - released.pos_y,
                ];
                // 2 * 50 m2/s over the step, below the tropopause.
                let scale = (100.0 / STEP as f32).sqrt();
                let follows = |index: i64| {
                    let noise =
                        numbers(ParticlePhiloxProcess::AboveLayerTurbulence, index, released);
                    let pairs = actual.into_iter().zip([3.0, 4.0]).zip(noise);
                    pairs
                        .into_iter()
                        .all(|((a, wind), n)| (a - (wind + scale * n) * offset).abs() <= 3e-6)
                };
                assert!(follows(step.index), "step {}: {actual:?}", step.index);
                next_block += usize::from(follows(step.index + 1));
                above += 1;
            }
        },
    );
    println!(
        "RELEASE-ABOVE-650 driver: {in_layer} releases in the layer, {above} above it, heights \
         {layer_m:?} m, {next_block} first steps agree with the next block"
    );
    assert_eq!(in_layer + above, PARTICLES);
    assert!(in_layer > 0 && above > 0);
    assert_eq!(next_block, 0);
}

/// The device refuses the first step of a release above the mixing height without a tropopause. The run
/// ends, no resident particle moves, and the error names the step with its release.
#[test]
fn test_standard_native_release_turbulence_names_a_refused_first_step() {
    let ctx = device();
    let input = [
        release_line("inside", [0; 2], [50, 55]),
        release_line("above", [STEP; 2], [3_000, 3_000]),
    ]
    .join("\n");
    let mut driver = driver_with_release(
        &ctx,
        ForwardTimeLoopMode::Standard,
        &input,
        no_horizontal_motion(),
    );
    let weather = Weather::new();
    let mut slot = CanonicalMeteorologySlot::default();
    // Only the brackets of a stream have a tropopause.
    let prepared = driver
        .prepare_canonical_meteorology(weather.bracket(&ctx), &mut slot)
        .unwrap();
    let owners = Arc::clone(prepared.resources());
    drop(prepared);
    let forcing = ForwardStepForcing::default();
    pollster::block_on(driver.run_timestep(owners.as_ref(), &forcing)).unwrap();
    let before = pollster::block_on(driver.test_raw_particles());
    let assert_named = |error: TimeLoopError| {
        assert!(
            matches!(
                error,
                TimeLoopError::TurbulentReleaseStepRejected { step: 1 }
            ),
            "{error:?}"
        );
        let text = error.to_string();
        assert!(
            text.contains("initialized a turbulent release")
                && text.contains("without a tropopause"),
            "{text}"
        );
    };
    // Without a readback the device refuses the step after the host has reported it. With
    // compaction the step itself returns the error, and no release boundary is left to read.
    let is_queued = match pollster::block_on(driver.run_timestep(owners.as_ref(), &forcing)) {
        Ok(queued) => {
            assert_eq!(queued.released_count, 16);
            true
        }
        Err(error) => {
            assert_named(error);
            false
        }
    };
    let after = pollster::block_on(driver.test_raw_particles());
    let mut residents = 0;
    for old in before.iter().filter(|particle| particle.is_active()) {
        let new = after
            .iter()
            .find(|particle| particle.logical_identity() == old.logical_identity())
            .unwrap();
        let state = |p: &crate::particles::Particle| {
            (
                [p.pos_x, p.pos_y, p.pos_z, p.turb_w, p.mass[0]].map(f32::to_bits),
                [p.cell_x, p.cell_y],
            )
        };
        assert_eq!(state(old), state(new));
        residents += 1;
    }
    assert_eq!(residents, 16);
    // The step report is the first reader of the verdict in `standard-run`.
    let no_report = pollster::block_on(driver.download_mass_ledger_step()).unwrap_err();
    let no_release = pollster::block_on(driver.download_last_release()).unwrap_err();
    if is_queued {
        assert_named(no_report);
        assert_named(no_release);
    }
    assert_named(pollster::block_on(driver.finalize()).unwrap_err());
}
