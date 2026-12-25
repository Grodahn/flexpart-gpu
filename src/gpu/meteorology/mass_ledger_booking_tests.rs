//! #509: the balance must compare booked transfers with a stock that is observed independently.
//!
//! Every case drives [`ForwardTimeLoopDriver`] on the device. A fault changes the observation,
//! a booking or one particle of a correct step. A refused step must end the run without a result.
use super::mass_ledger_scale_tests::*;
use super::*;
use crate::particles::Particle;
use crate::simulation::timeloop::{
    LedgerFault, TimeLoopError, ALL_SUMS, EXIT_SUM, FLAGS_WORD, MASS_WORD, TEST_LEDGER_FAULT,
};

/// The steps that receive the fault.
#[derive(Clone, Copy)]
enum When {
    Every,
    Only(usize),
}

struct FaultCase {
    name: &'static str,
    exits: usize,
    late_release: bool,
    fault: LedgerFault,
    when: When,
    /// Refused step and rejection code, or `None` if every step must be accepted.
    refusal: Option<(u32, u32)>,
    /// Slot and species that the refusal must name.
    lane: u32,
}

/// All device sums changed by the same share, as by one systematic error of the reduction.
const fn common_bias(shift: u32, add: bool) -> LedgerFault {
    LedgerFault::BiasedSums {
        quantities: ALL_SUMS,
        shift,
        add,
    }
}
const fn exit_credit(add: bool) -> LedgerFault {
    LedgerFault::BiasedSums {
        quantities: EXIT_SUM,
        shift: 0,
        add,
    }
}
const fn particle_word(slot: usize, word: usize, bits: u32) -> LedgerFault {
    LedgerFault::ParticleWord {
        slots: [slot; 2],
        word,
        bits,
    }
}

fn run_fault(profile: &Profile, particles: usize, case: &FaultCase) -> serde_json::Value {
    let population = Case {
        particles,
        exits: case.exits,
        late_release: case.late_release,
    };
    with_driver(profile, &population, |driver, met, setup| {
        let mut refusal = None;
        for step in 0..=TERMINAL_STEP {
            if matches!(case.when, When::Every) || matches!(case.when, When::Only(at) if at == step)
            {
                TEST_LEDGER_FAULT.with(|fault| fault.set(Some(case.fault)));
            }
            let verdict = pollster::block_on(async {
                driver
                    .run_timestep(met, &ForwardStepForcing::default())
                    .await?;
                driver.download_mass_ledger_step().await
            });
            let Err(error) = verdict else { continue };
            let TimeLoopError::MassLedgerRejected { code, step, lane } = error else {
                panic!("{}: {error}", case.name);
            };
            assert_run_has_no_result(driver, met, case.name);
            refusal = Some((step, code, lane));
            break;
        }
        let expected = case.refusal.map(|(step, code)| (step, code, case.lane));
        eprintln!("{} {}: {refusal:?}", profile.name, case.name);
        json!({"case": case.name, "profile": profile.name, "particles": particles,
            "exits": case.exits, "late_release": case.late_release,
            "fault": format!("{:?}", case.fault),
            "refusal_step_code_lane": refusal, "expected": expected,
            "passed": refusal == expected,
            "evidence": device_evidence(format!("509-{}-{}", profile.name, case.name), setup)})
    })
}

/// All cases run before the verdict, so a failure still leaves the complete record.
fn check_faults(report: &str, profile: &Profile, particles: usize, cases: &[FaultCase]) {
    let records: Vec<_> = cases
        .iter()
        .map(|case| run_fault(profile, particles, case))
        .collect();
    write_report(&format!("{report}-{}-{particles}", profile.name), &records);
    let failed: Vec<_> = records.iter().filter(|r| r["passed"] != true).collect();
    assert!(failed.is_empty(), "unexpected verdicts: {failed:#?}");
}

fn write_report(name: &str, cases: &[serde_json::Value]) {
    let root = std::path::Path::new("target/ci-gate/forward-mass-ledger");
    std::fs::create_dir_all(root).unwrap();
    let report = json!({"schema": "flexpart-gpu.forward-mass-ledger-booking-test.v1",
        "candidate_revision": crate_revision(), "cases": cases});
    std::fs::write(
        root.join(format!("{name}.json")),
        serde_json::to_vec_pretty(&report).unwrap(),
    )
    .unwrap();
}

/// The counterexample of #509. The same relative error in all device sums cancels in every
/// clause that compares only device sums. The allowance is 1e-4; 2^-10 is 9.8e-4.
#[test]
fn test_forward_mass_ledger_production_detects_a_common_bias_of_all_sums() {
    let case = |name, fault, when, refusal| FaultCase {
        name,
        exits: 10,
        late_release: false,
        fault,
        when,
        refusal,
        lane: 0,
    };
    let first = Some((0, 3));
    let mut cases = vec![
        case("low-every-step", common_bias(10, false), When::Every, first),
        case("high-every-step", common_bias(10, true), When::Every, first),
        case(
            "low-release-step",
            common_bias(10, false),
            When::Only(0),
            first,
        ),
        case(
            "low-exit-step",
            common_bias(10, false),
            When::Only(EXIT_STEP),
            Some((1, 3)),
        ),
        // 2^-14 is 6.1e-5, below the allowance of a transfer. The stock may not differ from the
        // bookings in a step without an exit, so not even the first step is accepted (#511).
        case(
            "small-every-step",
            common_bias(14, false),
            When::Every,
            first,
        ),
        // The allowance itself has its old meaning. The error stays in the bookings, and the next
        // step without an exit refuses it.
        case(
            "small-exit-credit",
            LedgerFault::BiasedSums {
                quantities: EXIT_SUM,
                shift: 14,
                add: false,
            },
            When::Only(EXIT_STEP),
            Some((2, 3)),
        ),
    ];
    let particles = population();
    if particles == 100_000 {
        // One thousandth of the slots. They fit into the last workgroup of the reduction.
        cases.push(case(
            "omitted-slots",
            LedgerFault::OmittedSlots(100),
            When::Every,
            first,
        ));
    }
    check_faults("systematic", &VARIED, particles, &cases);
}

/// One light transfer next to the whole population, booked never or twice.
#[test]
fn test_forward_mass_ledger_production_rejects_missing_and_double_bookings() {
    let case = |name, exits, late_release, fault, step: usize, code| FaultCase {
        name,
        exits,
        late_release,
        fault,
        when: When::Only(step),
        refusal: Some((u32::try_from(step).unwrap(), code)),
        lane: 0,
    };
    let (missing, double) = (LedgerFault::MissingBooking, LedgerFault::DoubleBooking);
    let mut cases = vec![
        case("bulk-release-missing", 0, false, missing, 0, 3),
        case("bulk-release-double", 0, false, double, 0, 3),
        case("late-release-missing", 0, true, missing, EXIT_STEP, 3),
        case("late-release-double", 0, true, double, EXIT_STEP, 3),
        case("exit-missing", 1, false, exit_credit(false), EXIT_STEP, 3),
        case("exit-double", 1, false, exit_credit(true), EXIT_STEP, 3),
        case("live-exit", 0, false, LedgerFault::CreditLiveExit, 0, 2),
    ];
    let particles = population();
    let stop = case(
        "exit-class-missing",
        1,
        false,
        LedgerFault::ClearRecords,
        1,
        2,
    );
    // The last slot of the population is the one that leaves.
    cases.push(FaultCase {
        lane: 4 * u32::try_from(particles - 1).unwrap(),
        ..stop
    });
    check_faults("bookings", &VARIED, particles, &cases);
}

/// Faults of one particle need no tolerance and name their slot.
#[test]
fn test_forward_mass_ledger_production_rejects_invalid_entries_and_lost_particles() {
    const PARTICLES: usize = 100_000;
    const SLOT: usize = 70_001;
    let case = |name, step: usize, slot, word, bits| FaultCase {
        name,
        exits: 1,
        late_release: false,
        fault: particle_word(slot, word, bits),
        when: When::Only(step),
        refusal: Some((u32::try_from(step).unwrap(), 2)),
        lane: 4 * u32::try_from(slot).unwrap(),
    };
    let mass = |name, value: f32| case(name, 0, SLOT, MASS_WORD, value.to_bits());
    check_faults(
        "entries",
        &EQUAL,
        PARTICLES,
        &[
            mass("negative", -0.1),
            mass("infinite", f32::INFINITY),
            mass("not-a-number", f32::NAN),
            mass("changed", 0.100_000_01),
            case("lost-on-release", 0, SLOT, FLAGS_WORD, 0),
            case("lost-in-exit-step", EXIT_STEP, SLOT, FLAGS_WORD, 0),
            // The leaving particle has the last slot and is retired before this step.
            case("resurrected", TERMINAL_STEP, PARTICLES - 1, FLAGS_WORD, 1),
        ],
    );
}

/// Releases and exits in nearly every step of a long run. The inventory follows from bookings
/// only, so a drift between it and the observed stock could only grow.
#[test]
fn test_forward_mass_ledger_production_has_no_drift_over_a_long_run() {
    const STEPS: usize = 240;
    const GROUPS: [(f64, usize); 2] = [(STAYING_LON, 40), (LEAVING_LON, 7)];
    let per_step: usize = GROUPS.iter().map(|(_, count)| count).sum();
    let mut lines = Vec::new();
    for step in 0..STEPS {
        for (group, (lon, count)) in GROUPS.into_iter().enumerate() {
            let mass = &VARIED.staying[(step + group) % VARIED.staying.len()];
            lines.push(release_line(lines.len(), step, lon, count, mass));
        }
    }
    let compacted = std::env::var("FLEXPART_GPU_COMPACTION").is_ok_and(|value| value == "1");
    let releases = (lines.join("\n"), STEPS * per_step);
    with_releases(2, releases, STEPS, |driver, met, setup| {
        let active = |particles: &[Particle]| particles.iter().filter(|p| alive(p)).count();
        let mut accepted = pollster::block_on(driver.test_raw_particles());
        let (mut injected, mut exited): (ExactStock, ExactStock) = ([0; 2], [0; 2]);
        let (mut exits, mut exit_steps) = (0, 0);
        for step in 0..=STEPS {
            pollster::block_on(driver.run_timestep(met, &ForwardStepForcing::default())).unwrap();
            let exact = pollster::block_on(driver.test_ledger_closes_without_residual()).unwrap();
            assert_eq!(exact, [true; 2], "step {step}");
            let after = pollster::block_on(driver.test_raw_particles());
            let released = if step < STEPS { per_step } else { 0 };
            let left = active(&accepted) + released - active(&after);
            exits += left;
            exit_steps += usize::from(left > 0);
            if !compacted {
                let slots = step * per_step..step * per_step + released;
                let reference = ExactStep::new(&accepted, &after, slots);
                let balance = pollster::block_on(driver.download_mass_ledger_balance()).unwrap();
                for (species, inventory) in balance.species.iter().enumerate() {
                    injected[species] += reference.released[species];
                    exited[species] += reference.exit[species];
                    assert_eq!(
                        injected[species],
                        reference.airborne[species] + exited[species]
                    );
                    for (units, value) in [
                        (injected[species], inventory.injected_kg),
                        (exited[species], inventory.horizontal_exit_kg),
                        (reference.airborne[species], inventory.airborne_kg),
                    ] {
                        let expected = kilograms(units);
                        assert!((expected - value).abs() <= 1e-15 * expected, "step {step}");
                    }
                }
            }
            accepted = after;
        }
        pollster::block_on(driver.finalize()).unwrap();
        assert!(
            exits > 100 && exit_steps > STEPS / 2,
            "{exits} {exit_steps}"
        );
        let record = json!({"case": "long-run", "steps": STEPS + 1,
            "released": STEPS * per_step, "exits": exits, "steps_with_exits": exit_steps,
            "compaction": compacted, "residual_digits": 0, "passed": true,
            "evidence": device_evidence("509-long-run".into(), setup)});
        eprintln!("long run: {exits} exits in {exit_steps} of {STEPS} steps, no residual");
        write_report("long-run", &[record]);
    });
}
