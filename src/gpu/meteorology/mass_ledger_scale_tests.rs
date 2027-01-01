//! #505: the production mass audit must resolve one retired particle in a large population.
//!
//! Every case drives [`ForwardTimeLoopDriver`] on the device. The reference is the exact sum of
//! the particle masses that the driver stored, in 128-bit integers on the host. It shares no
//! code, no number format and no summation order with the audit.
use super::*;
use crate::gpu::{
    compare_finite_values, ComparisonEvidence, ComparisonPolicy, GpuCalculationEvidence,
    GpuCalculationPath, GpuCandidateEvidence, GpuEvidenceSchema, GpuExecutionEvidence,
    GpuExecutionStatus, NumericalVerdict,
};
use crate::particles::Particle;
use crate::simulation::ForwardTimeLoopMode;
use crate::validation::mass_ledger::{
    LedgerObservation, LedgerPhase, LedgerStep, MassLedger, MassLedgerSchema, SpeciesRequest,
    MASS_LEDGER_RELATIVE_TOLERANCE,
};

/// The step that retires particles. The bulk release belongs to step 0.
pub(super) const EXIT_STEP: usize = 1;
pub(super) const TERMINAL_STEP: usize = 2;
/// Two steps of 0.3 cells keep this column inside the grid.
pub(super) const STAYING_LON: f64 = 6.25;
/// Inside the grid after step 0 and beyond its exclusive east edge after step 1.
pub(super) const LEAVING_LON: f64 = 7.65;
/// Largest admitted error of an observed stock or transfer, as a share of what the closure
/// test allows for the transfer of the same step.
const OBSERVATION_SHARE: f64 = 1e-2;
/// Unit of the exact reference: 2^-80 kg. Every tested mass is an integer multiple of it.
const REFERENCE_UNIT_EXPONENT: i32 = -80;

/// Particle masses [kg] of one population, by release and species slot.
pub(super) struct Profile {
    pub(super) name: &'static str,
    pub(super) species: usize,
    pub(super) staying: &'static [[f64; 2]],
    leaving: [f64; 2],
}

/// The population of #487. No power of two, so binary32 sums of it round.
pub(super) const EQUAL: Profile = Profile {
    name: "equal",
    species: 1,
    staying: &[[0.1, 0.0]],
    leaving: [0.1, 0.0],
};
pub(super) const VARIED: Profile = Profile {
    name: "varied",
    species: 2,
    staying: &[
        [0.1, 0.02],
        [2.3, 1.0e-6],
        [1.7e-3, 0.0],
        [5.9e-5, 0.51],
        [0.73, 3.1e-3],
    ],
    leaving: [0.1, 1.7e-3],
};

/// Exact stock per species in units of 2^-80 kg.
pub(super) type ExactStock = [i128; 2];

fn exact_units(mass: f32) -> i128 {
    assert!(mass.is_finite() && mass >= 0.0);
    let bits = mass.to_bits();
    if bits == 0 {
        return 0;
    }
    let exponent = (bits >> 23) as i32;
    assert!(exponent > 0, "no tested mass is subnormal");
    let shift = exponent - 150 - REFERENCE_UNIT_EXPONENT;
    assert!(
        (0..=80).contains(&shift),
        "mass outside the reference format"
    );
    i128::from((bits & 0x007f_ffff) | 0x0080_0000) << shift
}

fn exact_stock<'a>(particles: impl Iterator<Item = &'a Particle>) -> ExactStock {
    particles.fold([0; 2], |sum, particle| {
        [0, 1].map(|slot| sum[slot] + exact_units(particle.mass[slot]))
    })
}

pub(super) fn kilograms(units: i128) -> f64 {
    units as f64 * 2.0_f64.powi(REFERENCE_UNIT_EXPONENT)
}

pub(super) fn alive(particle: &Particle) -> bool {
    particle.flags & crate::particles::FLAG_ACTIVE != 0
}

/// Exact transfers and stocks of one accepted step, from the stored populations around it.
pub(super) struct ExactStep {
    pub(super) before: ExactStock,
    pub(super) released: ExactStock,
    pub(super) exit: ExactStock,
    pub(super) airborne: ExactStock,
}

impl ExactStep {
    pub(super) fn new(
        before: &[Particle],
        after: &[Particle],
        release: std::ops::Range<usize>,
    ) -> Self {
        let retired =
            |slot: usize| (alive(&before[slot]) || release.contains(&slot)) && !alive(&after[slot]);
        Self {
            before: exact_stock(before.iter().filter(|p| alive(p))),
            released: exact_stock(after[release.clone()].iter()),
            exit: exact_stock((0..after.len()).filter(|s| retired(*s)).map(|s| &after[s])),
            airborne: exact_stock(after.iter().filter(|p| alive(p))),
        }
    }

    /// Exact stocks only. The transfers are taken from the ledger and must explain them.
    fn of_stocks(before: &[Particle], after: &[Particle], step: &LedgerStep) -> Self {
        let transfer = |phase| {
            let mut units = [0; 2];
            for (slot, row) in step.species.iter().enumerate() {
                units[slot] = (observation(row, phase).0 / kilograms(1)) as i128;
            }
            units
        };
        Self {
            before: exact_stock(before.iter().filter(|p| alive(p))),
            released: transfer(LedgerPhase::Release),
            exit: transfer(LedgerPhase::HorizontalExit),
            airborne: exact_stock(after.iter().filter(|p| alive(p))),
        }
    }
}

pub(super) struct Case {
    pub(super) particles: usize,
    pub(super) exits: usize,
    /// One light particle enters while the bulk is airborne.
    pub(super) late_release: bool,
}

/// Start time of a one-minute step of the test run.
fn stamp(step: usize) -> String {
    format!("20240101{:02}{:02}00", step / 60, step % 60)
}

/// One release of `count` particles at the start of `step`, with `mass` [kg] per particle.
pub(super) fn release_line(id: usize, step: usize, lon: f64, count: usize, mass: &[f64]) -> String {
    let masses: Vec<_> = mass
        .iter()
        .map(|m| (m * count as f64).to_string())
        .collect();
    format!(
        "ID=r{id},START={time},END={time},LON={lon},LAT=50.25,Z1=100,Z2=100,VERTICAL_REF=agl,PARTICLES={count},MASS_SPECIES='{}'",
        masses.join(","),
        time = stamp(step),
    )
}

pub(super) fn release_lines(profile: &Profile, case: &Case) -> (String, usize) {
    let mut lines = Vec::new();
    let mut push = |step: usize, lon: f64, count: usize, mass: [f64; 2]| {
        if count > 0 {
            let mass = &mass[..profile.species];
            lines.push(release_line(lines.len(), step, lon, count, mass));
        }
    };
    let staying = case.particles - case.exits;
    let groups = profile.staying.len();
    for (group, mass) in profile.staying.iter().enumerate() {
        let count = staying / groups + usize::from(group < staying % groups);
        push(0, STAYING_LON, count, *mass);
    }
    push(0, LEAVING_LON, case.exits, profile.leaving);
    if case.late_release {
        push(EXIT_STEP, STAYING_LON, 1, profile.leaving);
    }
    let capacity = case.particles + usize::from(case.late_release);
    (lines.join("\n"), capacity)
}

fn observation(row: &[LedgerObservation], wanted: LedgerPhase) -> (f64, f64) {
    row.iter()
        .find(|entry| entry.phase == wanted)
        .map_or((0.0, 0.0), |entry| (entry.transfer_kg, entry.airborne_kg))
}

/// What a check needs besides the driver and its meteorology.
pub(super) struct Setup {
    pub(super) adapter: GpuAdapterEvidence,
    lines: String,
    capacity: usize,
    requested_kg: Vec<f64>,
}

/// Build the production driver of one case and hand it to `check`.
pub(super) fn with_driver<R>(
    profile: &Profile,
    case: &Case,
    check: impl FnOnce(&mut ForwardTimeLoopDriver, &MetTimeBracket<'_>, &Setup) -> R,
) -> R {
    with_driver_in(ForwardTimeLoopMode::Standard, profile, case, check)
}

/// [`with_driver`] for a driver with or without turbulence.
pub(super) fn with_driver_in<R>(
    mode: ForwardTimeLoopMode,
    profile: &Profile,
    case: &Case,
    check: impl FnOnce(&mut ForwardTimeLoopDriver, &MetTimeBracket<'_>, &Setup) -> R,
) -> R {
    let releases = release_lines(profile, case);
    with_releases_in(mode, profile.species, releases, TERMINAL_STEP, check)
}

/// Build the production driver for release lines and their particle capacity. The run ends with
/// the boundary of `terminal_step`.
pub(super) fn with_releases<R>(
    species: usize,
    releases: (String, usize),
    terminal_step: usize,
    check: impl FnOnce(&mut ForwardTimeLoopDriver, &MetTimeBracket<'_>, &Setup) -> R,
) -> R {
    let mode = ForwardTimeLoopMode::Standard;
    with_releases_in(mode, species, releases, terminal_step, check)
}

fn with_releases_in<R>(
    mode: ForwardTimeLoopMode,
    species: usize,
    (lines, capacity): (String, usize),
    terminal_step: usize,
    check: impl FnOnce(&mut ForwardTimeLoopDriver, &MetTimeBracket<'_>, &Setup) -> R,
) -> R {
    let mut transport = gas_settling(species);
    for carrier in &mut transport.species {
        carrier.particle_density_kg_m3 = None;
    }
    let species_table = transport.species.clone();
    let declarations = crate::config::ReleaseConfig::parse_many(
        &lines,
        std::path::Path::new("mass-ledger-scale/RELEASES"),
    )
    .unwrap();
    let releases =
        crate::config::ReleaseConfig::normalize_forward_mass(&declarations, &species_table)
            .unwrap();
    let [s0, s1] = &[0, 60 * terminal_step as i64]
        .map(|offset| analytic_snapshot(START_SECONDS + offset, false));
    let r0 = runtime(s0, "#505 ledger scale geometry");
    let r1 = runtime(s1, "#505 ledger scale geometry");
    let config = ForwardTimeLoopConfig {
        transport_settling: Some(transport),
        start_timestamp: stamp(0),
        end_timestamp: stamp(terminal_step),
        timestep_seconds: 60,
        velocity_to_grid_scale: crate::physics::VelocityToGridScale {
            x_grid_per_meter: 0.01,
            y_grid_per_meter: 0.0,
            z_grid_per_meter: 1.0,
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
        &species_table,
        grid,
        capacity,
        mode,
    ))
    .expect("required production WGSL adapter")
    .test_with_prescribed_release();
    let mut slot = CanonicalMeteorologySlot::default();
    let prepared = driver
        .prepare_canonical_meteorology(
            bracket_with_density(driver.meteorology_context(), [s0, s1], [&r0, &r1]),
            &mut slot,
        )
        .unwrap();
    let adapter = GpuAdapterEvidence::from_context(prepared.context());
    let owners = Arc::clone(prepared.resources());
    drop(prepared);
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
    let mut surface = SurfaceFields::zeros(8, 4);
    surface.surface_pressure_pa.fill(101_325.0);
    surface.temperature_2m_k.fill(290.0);
    surface.dewpoint_2m_k.fill(285.0);
    surface.mixing_height_m.fill(1000.0);
    let met = MetTimeBracket {
        canonical: Some(&owners),
        wind_t0: &wind,
        wind_t1: &wind,
        surface_t0: &surface,
        surface_t1: &surface,
        time_t0_seconds: START_SECONDS,
        time_t1_seconds: START_SECONDS + 60 * terminal_step as i64,
    };
    let requested = |slot: usize| {
        let inventories = releases.iter().flat_map(|release| &release.inventories);
        inventories
            .filter(|inventory| usize::from(inventory.mass_slot) == slot)
            .map(|inventory| match inventory.quantity {
                crate::release::ReleaseQuantity::Mass { kg } => kg,
                crate::release::ReleaseQuantity::Activity { .. } => unreachable!("mass releases"),
            })
            .sum::<f64>()
    };
    let setup = Setup {
        adapter,
        lines,
        capacity,
        requested_kg: (0..species).map(requested).collect(),
    };
    check(&mut driver, &met, &setup)
}

/// Run one case. The record says whether the device accepted every correct step.
fn run_case(profile: &Profile, case: &Case) -> serde_json::Value {
    with_driver(profile, case, |driver, met, setup| {
        observe_case(profile, case, driver, met, setup)
    })
}

fn observe_case(
    profile: &Profile,
    case: &Case,
    driver: &mut ForwardTimeLoopDriver,
    met: &MetTimeBracket<'_>,
    setup: &Setup,
) -> serde_json::Value {
    let Setup {
        adapter,
        capacity,
        requested_kg,
        ..
    } = setup;
    // Compaction moves records after the audit, so only stocks keep an exact reference there.
    let compacted = std::env::var("FLEXPART_GPU_COMPACTION").is_ok_and(|value| value == "1");
    let (workgroups, partial_bytes) = driver.test_ledger_dispatches();
    let mut record = json!({"profile": profile.name, "particles": case.particles,
        "exits": case.exits, "late_release": case.late_release, "adapter": adapter,
        "compaction": compacted, "audit_workgroups": workgroups, "partial_sum_bytes": partial_bytes});
    let mut accepted = pollster::block_on(driver.test_raw_particles());
    let (mut steps, mut rows, mut dispatches) = (Vec::new(), Vec::new(), Vec::new());
    let (mut exact, mut observed) = (Vec::new(), Vec::new());
    let mut largest_share = 0.0_f64;
    // Injected and exited mass of the run per species.
    let mut totals = [[0_i128; 2]; 2];
    for index in 0..=TERMINAL_STEP {
        let verdict = pollster::block_on(driver.run_timestep(met, &ForwardStepForcing::default()))
            .and_then(|_| pollster::block_on(driver.download_mass_ledger_step()));
        dispatches.push(json!(driver.test_operator_trace()));
        let step = match verdict {
            Ok(step) => step,
            Err(error) => {
                record["rejected"] = json!({"step": index, "error": error.to_string()});
                return record;
            }
        };
        let after = pollster::block_on(driver.test_raw_particles());
        let release = match index {
            0 => 0..case.particles,
            EXIT_STEP => case.particles..*capacity,
            _ => 0..0,
        };
        let alive_now = after.iter().filter(|p| alive(p)).count();
        let released_now = if index == 0 {
            case.particles
        } else {
            release.len()
        };
        let expected_exits = if index == EXIT_STEP { case.exits } else { 0 };
        let alive_before = accepted.iter().filter(|p| alive(p)).count();
        assert_eq!(
            alive_before
                + if index == TERMINAL_STEP {
                    0
                } else {
                    released_now
                },
            alive_now + expected_exits,
            "the case must retire exactly its leaving release"
        );
        let reference = if compacted {
            ExactStep::of_stocks(&accepted, &after, &step)
        } else {
            ExactStep::new(&accepted, &after, release)
        };
        for (species, row) in step.species.iter().enumerate() {
            let sample = reference.before[species] + reference.released[species];
            totals[species][0] += reference.released[species];
            totals[species][1] += reference.exit[species];
            let pairs = [
                (
                    reference.before[species],
                    observation(row, LedgerPhase::Wet).1,
                ),
                (
                    reference.released[species],
                    observation(row, LedgerPhase::Release).0,
                ),
                (sample, observation(row, LedgerPhase::Sample).1),
                (
                    reference.exit[species],
                    observation(row, LedgerPhase::HorizontalExit).0,
                ),
                (
                    reference.airborne[species],
                    observation(row, LedgerPhase::Close).1,
                ),
            ];
            // The two differences that the closure clauses compare with a transfer.
            let differences = [
                (reference.released[species], pairs[2].1 - pairs[0].1),
                (reference.exit[species], pairs[2].1 - pairs[4].1),
            ];
            // The smallest transfer of the step decides the absolute accuracy that every
            // observed stock needs. Without a transfer the stock error has no allowance.
            let transfer = [reference.released[species], reference.exit[species]]
                .into_iter()
                .filter(|units| *units != 0)
                .min()
                .map(kilograms);
            let error = pairs
                .iter()
                .chain(&differences)
                .map(|(units, value)| (kilograms(*units) - value).abs())
                .fold(0.0, f64::max);
            let share = transfer.map(|kg| error / (MASS_LEDGER_RELATIVE_TOLERANCE * kg));
            largest_share = largest_share.max(share.unwrap_or(0.0));
            exact.extend(pairs.iter().map(|(units, _)| kilograms(*units)));
            observed.extend(pairs.iter().map(|(_, value)| *value));
            rows.push(json!({"step": index, "species": species,
                "exact_kg": pairs.map(|(units, _)| kilograms(units)),
                "observed_kg": pairs.map(|(_, value)| value),
                "quantities": ["before", "released", "sample", "horizontal_exit", "airborne"],
                "largest_error_kg": error, "share_of_allowance": share}));
        }
        accepted = after;
        steps.push(step);
    }
    // The run reservoirs are carried on the device and must hold the exact run totals.
    let balance = pollster::block_on(driver.download_mass_ledger_balance()).unwrap();
    for (species, inventory) in balance.species.iter().enumerate() {
        exact.extend(totals[species].map(kilograms));
        observed.extend([inventory.injected_kg, inventory.horizontal_exit_kg]);
    }
    let ledger = MassLedger {
        schema: MassLedgerSchema::ForwardStableV1,
        species: requested_kg
            .iter()
            .enumerate()
            .map(|(slot, &requested_kg)| SpeciesRequest {
                id: format!("species-{slot}"),
                requested_kg,
            })
            .collect(),
        sync_interval_seconds: 60,
        end_seconds: 60 * TERMINAL_STEP as u64,
        steps,
    };
    record["host_audit"] = match ledger.audit() {
        Ok(_) => json!("closed"),
        Err(error) => json!(error.to_string()),
    };
    // Relative error of every observed stock and transfer against its exact sum.
    let policy =
        ComparisonPolicy::new(0.0, OBSERVATION_SHARE * MASS_LEDGER_RELATIVE_TOLERANCE).unwrap();
    let comparison = compare_finite_values(&exact, &observed, policy).unwrap();
    record["comparison"] = json!(comparison);
    record["passed"] = json!(
        comparison.verdict == NumericalVerdict::Passed
            && largest_share <= OBSERVATION_SHARE
            && record["host_audit"] == "closed"
    );
    record["largest_share_of_allowance"] = json!(largest_share);
    record["rows"] = json!(rows);
    record["operators"] = json!(dispatches);
    record["evidence"] = json!(device_evidence(
        format!(
            "505-{}-{}-exits-{}-late-{}",
            profile.name, case.particles, case.exits, case.late_release
        ),
        setup
    ));
    record
}

/// Proof of the device execution of one case.
pub(super) fn device_evidence(case_id: String, setup: &Setup) -> GpuCalculationEvidence {
    let shader = concat!(
        include_str!("../../shaders/exact_mass_sum.wgsl"),
        include_str!("../../shaders/forward_mass_partial.wgsl"),
        include_str!("../../shaders/forward_mass_combine.wgsl"),
        include_str!("../../shaders/forward_mass_ledger.wgsl")
    );
    let evidence = GpuCalculationEvidence {
        schema: GpuEvidenceSchema::default(),
        case_id,
        candidate: GpuCandidateEvidence {
            implementation_id: "forward-mass-ledger".into(),
            revision: crate_revision(),
            shader_sha256: format!("{:x}", Sha256::digest(shader)),
            input_sha256: format!("{:x}", Sha256::digest(setup.lines.as_bytes())),
        },
        execution: GpuExecutionEvidence {
            status: GpuExecutionStatus::Passed,
            calculation_path: GpuCalculationPath::WgslDevice,
            adapter: Some(setup.adapter.clone()),
            failure: None,
            skip_reason: None,
        },
        // The exact host sum is no pinned FLEXPART oracle; its comparison is recorded beside this.
        oracle: None,
        comparison: ComparisonEvidence::not_evaluated(),
    };
    evidence.validate().unwrap();
    evidence
}

pub(super) fn crate_revision() -> String {
    let output = std::process::Command::new("git")
        .args(["rev-parse", "HEAD"])
        .output()
        .unwrap();
    assert!(output.status.success());
    String::from_utf8(output.stdout).unwrap().trim().to_owned()
}

/// Production-path evidence of #505. All cases run before the verdict, so a failure still
/// leaves the complete record in `target/ci-gate/forward-mass-ledger/`.
fn check_population(profile: &Profile, particles: usize) {
    let mut records = Vec::new();
    for (exits, late_release) in [
        (0, false),
        (0, true),
        (1, false),
        (10, false),
        (10, true),
        (10_000, false),
        (particles, false),
    ] {
        let case = Case {
            particles,
            exits,
            late_release,
        };
        let record = run_case(profile, &case);
        eprintln!(
            "{} {particles} exits {exits} late {late_release}: passed {} rejected {} share {} host {}",
            profile.name,
            record["passed"],
            record["rejected"],
            record["largest_share_of_allowance"],
            record["host_audit"]
        );
        records.push(record);
    }
    let root = std::path::Path::new("target/ci-gate/forward-mass-ledger");
    std::fs::create_dir_all(root).unwrap();
    let report = json!({"schema": "flexpart-gpu.forward-mass-ledger-scale-test.v1",
        "candidate_revision": crate_revision(), "observation_share": OBSERVATION_SHARE,
        "relative_tolerance": MASS_LEDGER_RELATIVE_TOLERANCE, "cases": records});
    std::fs::write(
        root.join(format!("scale-{}-{particles}.json", profile.name)),
        serde_json::to_vec_pretty(&report).unwrap(),
    )
    .unwrap();
    let failed: Vec<_> = records
        .iter()
        .filter(|record| record["passed"] != true)
        .map(|r| {
            json!([
                r["profile"],
                r["exits"],
                r["late_release"],
                r["rejected"],
                r["host_audit"]
            ])
        })
        .collect();
    assert!(
        failed.is_empty(),
        "correct steps refused or misobserved: {failed:?}"
    );
}

/// Particles of the accuracy cases. The software adapters of the CI take 100,000;
/// `FLEXPART_GPU_LEDGER_PARTICLES=1000000` selects the large population on hardware.
pub(super) fn population() -> usize {
    std::env::var("FLEXPART_GPU_LEDGER_PARTICLES").map_or(100_000, |count| {
        count.parse().expect("a particle count in decimal digits")
    })
}

#[test]
fn test_forward_mass_ledger_production_resolves_equal_masses() {
    check_population(&EQUAL, population());
}

#[test]
fn test_forward_mass_ledger_production_resolves_varied_masses() {
    check_population(&VARIED, population());
}

/// The first fault is the lowest slot of the whole population, not of the first workgroup
/// that finishes. Slot 70,001 belongs to another inner sum than slot 300.
#[test]
fn test_forward_mass_ledger_production_reports_the_lowest_fault_of_all_partial_sums() {
    use crate::simulation::timeloop::{LedgerFault, MASS_WORD, TEST_LEDGER_FAULT};
    let case = Case {
        particles: 100_000,
        exits: 1,
        late_release: false,
    };
    for (slots, first) in [
        ([70_001, 300], 300),
        ([300, 70_001], 300),
        ([99_998, 70_001], 70_001),
    ] {
        with_driver(&EQUAL, &case, |driver, met, _| {
            let forcing = ForwardStepForcing::default();
            let negative = LedgerFault::ParticleWord {
                slots,
                word: MASS_WORD,
                bits: (-1.0_f32).to_bits(),
            };
            TEST_LEDGER_FAULT.with(|fault| fault.set(Some(negative)));
            let error = pollster::block_on(async {
                driver.run_timestep(met, &forcing).await?;
                driver.finalize().await
            })
            .expect_err("a negative mass must reject the step");
            let lane = u32::try_from(first * 4).unwrap();
            assert!(
                matches!(error, crate::simulation::TimeLoopError::MassLedgerRejected {
                    code: 2, step: 0, lane: reported } if reported == lane),
                "{slots:?}: {error}"
            );
            assert_run_has_no_result(driver, met, "negative mass");
        });
    }
}
