//! The reflection of the vertical turbulence in the production forward driver (#640, #641).
//!
//! The kernel against FLEXPART 11.2 is in `tests/turbulence_boundaries_62.rs`. These tests cover
//! what the driver adds: the release of the sign, its way from one step to the next, and the
//! heights at the ground and at the mixing height. Required adapter.
use super::mass_ledger_scale_tests::alive;
use super::*;
use crate::particles::Particle;
use crate::simulation::timeloop::{LedgerFault, TEST_LEDGER_FAULT};
use crate::simulation::ForwardTimeLoopMode;
use crate::validation::mass_ledger::MASS_LEDGER_RELATIVE_TOLERANCE;

const PARTICLES: usize = 48;
/// Steps with transport.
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

/// What the two test problems declare differently.
struct Problem {
    releases: String,
    particles: usize,
    step_seconds: i64,
    substeps: u32,
    friction_velocity_m_s: f32,
}

/// The particles after each step of one run with the sign problem. The source emits during the
/// first two minutes.
fn run(mode: ForwardTimeLoopMode, replaced: Option<Replaced>) -> Vec<Vec<Particle>> {
    let problem = Problem {
        releases: format!(
            "ID=s640,START=20240101000000,END=20240101000200,LON=6.8,LAT=50.25,Z1=5,Z2=145,\
             VERTICAL_REF=agl,PARTICLES={PARTICLES},MASS_SPECIES='48'"
        ),
        particles: PARTICLES,
        step_seconds: 60,
        // One substep, so that a step applies the sign once and to one complete update.
        substeps: 1,
        friction_velocity_m_s: 0.5,
    };
    run_problem(&problem, mode, replaced)
}

fn run_problem(
    problem: &Problem,
    mode: ForwardTimeLoopMode,
    replaced: Option<Replaced>,
) -> Vec<Vec<Particle>> {
    let mut transport = gas_settling(1);
    transport.species[0].particle_density_kg_m3 = None;
    let species = transport.species.clone();
    let path = std::path::Path::new("s640/RELEASES");
    let declarations = crate::config::ReleaseConfig::parse_many(&problem.releases, path).unwrap();
    let releases =
        crate::config::ReleaseConfig::normalize_forward_mass(&declarations, &species).unwrap();
    let span = problem.step_seconds * STEPS as i64;
    let config = ForwardTimeLoopConfig {
        transport_settling: Some(transport),
        start_timestamp: "20240101000000".into(),
        end_timestamp: format!("2024010100{:02}{:02}", span / 60, span % 60),
        timestep_seconds: problem.step_seconds,
        langevin_vertical_substeps: problem.substeps,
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
        config,
        &releases,
        &species,
        grid,
        problem.particles,
        mode,
    ))
    .expect("required forward WGSL adapter")
    .test_with_prescribed_release();
    let snapshots = [0, span].map(|offset| analytic_snapshot(START_SECONDS + offset, false));
    let runtimes = snapshots
        .each_ref()
        .map(|s| runtime(s, "#640 declared synthetic geometry"));
    let mut slot = CanonicalMeteorologySlot::default();
    let source = bracket_with_density(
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
    surface
        .friction_velocity_ms
        .fill(problem.friction_velocity_m_s);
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

/// Particles at both ends of the layer, in calm air, with four substeps per step (#641).
///
/// Before #641 no height was below 0.01 m and the clamp could place a particle exactly there.
#[test]
fn test_turbulence_reflection_in_the_driver_is_at_the_ground_and_at_the_mixing_height() {
    const FORMER_MINIMUM_M: f32 = 0.01;
    const PER_RELEASE: usize = 512;
    let release = |id: &str, height: f32| {
        format!(
            "ID={id},START=20240101000000,END=20240101000000,LON=6.8,LAT=50.25,Z1={height},\
             Z2={height},VERTICAL_REF=agl,PARTICLES={PER_RELEASE},MASS_SPECIES='{PER_RELEASE}'"
        )
    };
    let problem = Problem {
        releases: [
            release("ground", 0.5),
            release("top", MIXING_HEIGHT_M - 0.5),
        ]
        .join("\n"),
        particles: 2 * PER_RELEASE,
        step_seconds: 20,
        substeps: 4,
        friction_velocity_m_s: 0.1,
    };
    let states = run_problem(&problem, ForwardTimeLoopMode::Standard, None);
    let (mut below, mut at_ground, mut at_top) = (0, 0, 0);
    for (step, particles) in states.iter().enumerate() {
        let airborne: Vec<_> = particles.iter().filter(|p| alive(p)).collect();
        assert_eq!(airborne.len(), 2 * PER_RELEASE, "step {step}");
        for particle in &airborne {
            let z = particle.pos_z;
            assert!((0.0..=MIXING_HEIGHT_M).contains(&z), "step {step}: {z} m");
            assert_ne!(z.to_bits(), FORMER_MINIMUM_M.to_bits(), "step {step}");
            below += usize::from(z < FORMER_MINIMUM_M);
            let reflected = particle.cbt == -1;
            at_ground += usize::from(reflected && z < 0.5 * MIXING_HEIGHT_M);
            at_top += usize::from(reflected && z > 0.5 * MIXING_HEIGHT_M);
        }
        let mass: f64 = airborne.iter().map(|p| f64::from(p.mass[0])).sum();
        let released = 2.0 * PER_RELEASE as f64;
        assert!(
            (mass - released).abs() <= MASS_LEDGER_RELATIVE_TOLERANCE * released,
            "step {step}: {mass} kg"
        );
    }
    println!(
        "TURBULENCE-REFLECTION-641: below_former_minimum={below} last_substep_reflected_at_ground={at_ground} at_top={at_top}"
    );
    // The run reached both boundaries and used the heights that the former minimum excluded.
    assert!(below > 0 && at_ground > 0 && at_top > 0);
}
