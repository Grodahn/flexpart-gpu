//! The sign of the vertical turbulence update in the production forward driver (#640).
//!
//! The kernel against FLEXPART 11.2 is in `tests/turbulence_boundaries_62.rs`. These tests cover
//! what the driver adds: the release of the sign and its way from one step to the next. Required
//! adapter.
use super::mass_ledger_scale_tests::alive;
use super::*;
use crate::particles::Particle;
use crate::simulation::timeloop::{LedgerFault, TEST_LEDGER_FAULT};
use crate::simulation::ForwardTimeLoopMode;

const PARTICLES: usize = 48;
/// Steps of 60 s with transport. The source emits during the first two minutes.
const STEPS: usize = 5;
/// Word of `cbt` in a particle record.
const SIGN_WORD: usize = 22;
/// Low enough that many particles reach a boundary in each step.
const MIXING_HEIGHT_M: f32 = 150.0;

/// Replace the sign of two slots at the end of a step, after its turbulence.
#[derive(Clone, Copy)]
struct Replaced {
    step: usize,
    slots: [usize; 2],
    sign: i32,
}

/// The particles after each step of one run.
fn run(mode: ForwardTimeLoopMode, replaced: Option<Replaced>) -> Vec<Vec<Particle>> {
    let mut transport = gas_settling(1);
    transport.species[0].particle_density_kg_m3 = None;
    let species = transport.species.clone();
    let input = format!(
        "ID=s640,START=20240101000000,END=20240101000200,LON=6.8,LAT=50.25,Z1=5,Z2=145,\
         VERTICAL_REF=agl,PARTICLES={PARTICLES},MASS_SPECIES='48'"
    );
    let path = std::path::Path::new("s640/RELEASES");
    let declarations = crate::config::ReleaseConfig::parse_many(&input, path).unwrap();
    let releases =
        crate::config::ReleaseConfig::normalize_forward_mass(&declarations, &species).unwrap();
    let config = ForwardTimeLoopConfig {
        transport_settling: Some(transport),
        start_timestamp: "20240101000000".into(),
        end_timestamp: format!("2024010100{STEPS:02}00"),
        timestep_seconds: 60,
        // One substep, so that a step applies the sign once and to one complete update.
        langevin_vertical_substeps: 1,
        // No horizontal motion: every particle stays in the domain.
        velocity_to_grid_scale: crate::physics::VelocityToGridScale {
            x_grid_per_meter: 0.0,
            y_grid_per_meter: 0.0,
            ..crate::physics::VelocityToGridScale::IDENTITY
        },
        sync_particle_store_each_step: false,
        collect_deposition_probabilities_each_step: false,
        ..Default::default()
    };
    let grid = GridDomain {
        xlon0: 6.0,
        ylat0: 50.0,
        dx: 0.25,
        dy: 0.25,
        nx: 8,
        ny: 4,
    };
    let mut driver = pollster::block_on(ForwardTimeLoopDriver::new_with_mode(
        config, &releases, &species, grid, PARTICLES, mode,
    ))
    .expect("required forward WGSL adapter");
    let span = 60 * STEPS as i64;
    let snapshots = [0, span].map(|offset| analytic_snapshot(START_SECONDS + offset, false));
    let runtimes = snapshots
        .each_ref()
        .map(|s| runtime(s, "#640 declared synthetic geometry"));
    let mut slot = CanonicalMeteorologySlot::default();
    let source = bracket(
        driver.meteorology_context(),
        snapshots.each_ref(),
        runtimes.each_ref(),
    );
    let prepared = driver
        .prepare_canonical_meteorology(source, &mut slot)
        .unwrap();
    let owners = Arc::clone(prepared.resources());
    drop(prepared);
    let levels = ndarray::Array1::from_vec(vec![0.0, 1.0, 2.0]);
    let wind_grid = WindFieldGrid::new(8, 4, 3, 3, 3, 0.25, 0.25, 6.0, 50.0, levels);
    let wind = uniform_wind_field(&wind_grid, 0.0, 0.0, 0.0);
    let mut surface = SurfaceFields::zeros(8, 4);
    surface.surface_pressure_pa.fill(101_325.0);
    surface.temperature_2m_k.fill(290.0);
    surface.dewpoint_2m_k.fill(285.0);
    surface.friction_velocity_ms.fill(0.5);
    surface.mixing_height_m.fill(MIXING_HEIGHT_M);
    let met = MetTimeBracket {
        canonical: Some(&owners),
        wind_t0: &wind,
        wind_t1: &wind,
        surface_t0: &surface,
        surface_t1: &surface,
        time_t0_seconds: START_SECONDS,
        time_t1_seconds: START_SECONDS + span,
    };
    let forcing = ForwardStepForcing::default();
    let states = (0..STEPS)
        .map(|step| {
            if let Some(Replaced { slots, sign, .. }) = replaced.filter(|r| r.step == step) {
                TEST_LEDGER_FAULT.set(Some(LedgerFault::ParticleWord {
                    slots,
                    word: SIGN_WORD,
                    bits: u32::from_ne_bytes(sign.to_ne_bytes()),
                }));
            }
            // The deterministic mode takes the canonical resources only.
            if mode == ForwardTimeLoopMode::Standard {
                pollster::block_on(driver.run_timestep(&met, &forcing)).unwrap();
                let trace = driver.test_operator_trace();
                assert!(trace.iter().any(|name| name.ends_with("langevin")));
            } else {
                pollster::block_on(driver.run_timestep(owners.as_ref(), &forcing)).unwrap();
            }
            pollster::block_on(driver.test_raw_particles())
        })
        .collect();
    // The terminal boundary audits the masses without a transport.
    if mode == ForwardTimeLoopMode::Standard {
        pollster::block_on(driver.run_timestep(&met, &forcing)).unwrap();
    } else {
        pollster::block_on(driver.run_timestep(owners.as_ref(), &forcing)).unwrap();
    }
    pollster::block_on(driver.finalize()).unwrap();
    println!(
        "TURBULENCE-SIGN-640: {}",
        json!(GpuAdapterEvidence::from_context(
            driver.meteorology_context()
        ))
    );
    states
}

fn live(particles: &[Particle]) -> usize {
    particles.iter().filter(|particle| alive(particle)).count()
}

/// No turbulence runs in this mode, so the device still holds the released words.
#[test]
fn test_turbulence_sign_of_a_release_is_one_on_the_device() {
    let states = run(ForwardTimeLoopMode::DeterministicAdvectionOnly, None);
    let counts: Vec<_> = states.iter().map(|particles| live(particles)).collect();
    let releasing = counts.windows(2).filter(|pair| pair[1] > pair[0]).count();
    assert!(releasing > 1, "a release in several steps: {counts:?}");
    assert_eq!(counts[STEPS - 1], PARTICLES);
    for particles in &states {
        for particle in particles.iter().filter(|particle| alive(particle)) {
            assert_eq!(particle.cbt, 1);
        }
    }
}

/// The sign after step n multiplies the complete update of step n + 1, and nothing else.
///
/// Two further runs replace the sign of one reflected and one other particle after step n. The
/// transport of the next step does not read the sign. With one substep the next `turb_w` must
/// therefore keep its bits if the sign is the observed one, and change only its sign bit if not.
#[test]
fn test_turbulence_sign_after_a_step_is_consumed_by_the_next() {
    let observed = run(ForwardTimeLoopMode::Standard, None);
    for particles in &observed {
        for particle in particles.iter().filter(|particle| alive(particle)) {
            assert!(matches!(particle.cbt, -1 | 1));
            // A released sign of zero would erase the first update.
            assert!(particle.turb_w != 0.0 && particle.turb_w.is_finite());
        }
    }
    for step in [2, 3] {
        let slot = |sign: i32| {
            let wanted = |p: &Particle| alive(p) && p.cbt == sign;
            let found = observed[step].iter().position(wanted);
            found.expect("a particle of each sign")
        };
        let slots = [slot(-1), slot(1)];
        for sign in [-1, 1] {
            let replaced = Replaced { step, slots, sign };
            let other = run(ForwardTimeLoopMode::Standard, Some(replaced));
            let [expected, found] = [&observed[step + 1], &other[step + 1]];
            for lane in 0..PARTICLES {
                let label = format!("step {step} sign {sign} slot {lane}");
                let changed = slots.contains(&lane) && observed[step][lane].cbt != sign;
                if changed {
                    let bits = |p: &Particle| [p.turb_u, p.turb_v, p.turb_w].map(f32::to_bits);
                    let mut reversed = expected[lane];
                    reversed.turb_w = -reversed.turb_w;
                    assert_eq!(bits(&found[lane]), bits(&reversed), "{label}");
                } else {
                    assert_eq!(
                        bytemuck::bytes_of(&found[lane]),
                        bytemuck::bytes_of(&expected[lane]),
                        "{label}"
                    );
                }
            }
        }
    }
}
