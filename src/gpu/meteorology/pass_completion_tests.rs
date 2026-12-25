//! #530: a forward step counts only if the device shows that every counted pass ran completely.
//! Required adapter.
//!
//! Without the counters, a transport pass that did not run is accepted: no fatal word is raised,
//! and particles that do not move keep their mass.
use super::mass_ledger_scale_tests::*;
use super::*;
use crate::gpu::advection_resident::{CountedPass, MissingWork, TEST_MISSING_WORK};
use crate::simulation::timeloop::{
    LedgerFault, ProvisionalOutput, TimeLoopError, MASS_WORD, TEST_LEDGER_FAULT, TEST_MISSING_AUDIT,
};

/// More than one inner sum, so that the combined sums also have a workgroup to lose.
const PARTICLES: usize = 70_000;
/// A complete step 0 precedes the fault, so its counters are not empty.
const INCOMPLETE_STEP: usize = 1;
const PASSES: [CountedPass; 8] = [
    CountedPass::ParticleQuery,
    CountedPass::FirstSample,
    CountedPass::Predictor,
    CountedPass::SecondSample,
    CountedPass::Corrector,
    CountedPass::Guard,
    CountedPass::PartialSums,
    CountedPass::CombinedSums,
];

fn check_missing_work(missing: MissingWork) {
    let case = Case {
        particles: PARTICLES,
        exits: 0,
        late_release: false,
    };
    let mut records = Vec::new();
    for (index, pass) in (0_u32..).zip(PASSES) {
        records.push(with_driver(&EQUAL, &case, |driver, met, setup| {
            let forcing = ForwardStepForcing::default();
            let mut verdicts = Vec::new();
            for step in 0..=TERMINAL_STEP {
                if step == INCOMPLETE_STEP {
                    TEST_MISSING_WORK.set(Some((pass, missing)));
                }
                verdicts.push(pollster::block_on(async {
                    driver.run_timestep(met, &forcing).await?;
                    driver.download_mass_ledger_step().await
                }));
                assert_eq!(TEST_MISSING_WORK.get(), None, "{pass:?} was not dispatched");
            }
            assert!(verdicts[0].is_ok(), "{pass:?}: complete step");
            // The later steps are complete, but the run stays refused.
            for verdict in &verdicts[INCOMPLETE_STEP..] {
                assert!(
                    matches!(verdict, Err(TimeLoopError::MassLedgerRejected { code: 5, step, lane })
                        if *step as usize == INCOMPLETE_STEP && *lane == index),
                    "{pass:?} {missing:?}: {verdict:?}"
                );
            }
            assert!(pollster::block_on(driver.finalize()).is_err());
            assert!(pollster::block_on(driver.download_mass_ledger_balance()).is_err());
            json!({"pass": format!("{pass:?}"), "missing": format!("{missing:?}"),
                "refusal_step_code_lane": [INCOMPLETE_STEP, 5, index],
                "evidence": device_evidence(format!("530-{pass:?}-{missing:?}"), setup)})
        }));
    }
    let root = std::path::Path::new("target/ci-gate/forward-mass-ledger");
    std::fs::create_dir_all(root).unwrap();
    let report = json!({"schema": "flexpart-gpu.pass-completion-test.v1", "particles": PARTICLES,
        "candidate_revision": crate_revision(), "cases": records});
    std::fs::write(
        root.join(format!("missing-{missing:?}.json").to_lowercase()),
        serde_json::to_vec_pretty(&report).unwrap(),
    )
    .unwrap();
}

#[test]
fn test_pass_completion_refuses_a_pass_that_did_not_run() {
    check_missing_work(MissingWork::Pass);
}

#[test]
fn test_pass_completion_refuses_a_pass_without_its_last_workgroup() {
    check_missing_work(MissingWork::Workgroup);
}

/// Lane of code 5 for the mass audit, after the counted passes.
const AUDIT_LANE: u32 = PASSES.len() as u32;
/// The run boundary of the audit tests. Steps 1 to 4 have neither a release nor an exit, so their
/// masses close whether the step before was audited or not.
const LAST_STEP: usize = 4;
const MIDDLE_STEP: usize = 1;
const FAULT_SLOT: usize = 300;

/// What the end of a run without intermediate readback must report.
#[derive(Clone, Copy, Debug)]
enum Verdict {
    Accepted,
    /// The device has no verdict on the last step.
    Unavailable,
    /// Code, step and lane of the refusal.
    Refused(u32, usize, u32),
}

fn matches_verdict(result: &Result<(), TimeLoopError>, expected: Verdict) -> bool {
    match (result, expected) {
        (Ok(()), Verdict::Accepted)
        | (Err(TimeLoopError::MassLedgerUnavailable), Verdict::Unavailable) => true,
        (
            Err(TimeLoopError::MassLedgerRejected { code, step, lane }),
            Verdict::Refused(expected_code, expected_step, expected_lane),
        ) => (*code, *step as usize, *lane) == (expected_code, expected_step, expected_lane),
        _ => false,
    }
}

/// The audit is the only pass without a counter of its own: it is the one that reads them.
#[test]
fn test_pass_completion_refuses_a_mass_audit_that_did_not_run() {
    // With compaction, the host reads the verdict in every step and stops at the gap itself.
    let compaction = std::env::var("FLEXPART_GPU_COMPACTION").is_ok_and(|value| value == "1");
    let mass = |kilograms: f32| LedgerFault::ParticleWord {
        slots: [FAULT_SLOT; 2],
        word: MASS_WORD,
        bits: kilograms.to_bits(),
    };
    let after_gap = |step| {
        if compaction {
            Verdict::Unavailable
        } else {
            Verdict::Refused(5, step + 1, AUDIT_LANE)
        }
    };
    let negative = Verdict::Refused(2, MIDDLE_STEP, 4 * FAULT_SLOT as u32);
    let case = Case {
        particles: 1_000,
        exits: 0,
        late_release: false,
    };
    let folder = tempfile::tempdir().unwrap();
    let mut records = Vec::new();
    // The invalid mass exists in the middle step only. The next step has the right mass again.
    for (name, missing, invalid_mass, expected) in [
        ("complete run", None, false, Verdict::Accepted),
        ("last step", Some(LAST_STEP), false, Verdict::Unavailable),
        ("first step", Some(0), false, after_gap(0)),
        (
            "middle step",
            Some(MIDDLE_STEP),
            false,
            after_gap(MIDDLE_STEP),
        ),
        ("audited invalid mass", None, true, negative),
        (
            "unaudited invalid mass",
            Some(MIDDLE_STEP),
            true,
            after_gap(MIDDLE_STEP),
        ),
    ] {
        let releases = release_lines(&EQUAL, &case);
        records.push(with_releases(
            1,
            releases,
            LAST_STEP,
            |driver, met, setup| {
                let path = folder.path().join(name);
                let output = ProvisionalOutput::write(&path, b"output of the run").unwrap();
                for step in 0..=LAST_STEP {
                    TEST_MISSING_AUDIT.set(missing == Some(step));
                    if invalid_mass && step == MIDDLE_STEP {
                        TEST_LEDGER_FAULT.set(Some(mass(-1.0)));
                    }
                    if invalid_mass && step == MIDDLE_STEP + 1 {
                        TEST_LEDGER_FAULT.set(Some(mass(0.1)));
                    }
                    let forcing = ForwardStepForcing::default();
                    let result = pollster::block_on(driver.run_timestep(met, &forcing));
                    assert!(
                        !TEST_MISSING_AUDIT.get(),
                        "{name}: the audit was not encoded"
                    );
                    if result.is_err() {
                        assert!(compaction, "{name}: no step waits for the verdict");
                        break;
                    }
                }
                let verdict = pollster::block_on(output.confirm(driver));
                eprintln!("{name}: {verdict:?}");
                let as_expected = matches_verdict(&verdict, expected);
                assert_eq!(path.exists(), verdict.is_ok(), "{name}: published file");
                if verdict.is_ok() {
                    pollster::block_on(driver.sync_particle_store()).unwrap();
                    let stored = driver.particle_store().as_slice()[FAULT_SLOT].mass[0];
                    assert_eq!(stored.to_bits(), 0.1_f32.to_bits(), "{name}: stored mass");
                } else {
                    assert_run_has_no_result(driver, met, name);
                }
                json!({"case": name, "step_without_audit": missing, "invalid_mass": invalid_mass,
                "expected": format!("{expected:?}"), "verdict": format!("{verdict:?}"),
                "as_expected": as_expected,
                "evidence": device_evidence(format!("530-audit-{name}"), setup)})
            },
        ));
    }
    let root = std::path::Path::new("target/ci-gate/forward-mass-ledger");
    std::fs::create_dir_all(root).unwrap();
    let report = json!({"schema": "flexpart-gpu.missing-audit-test.v1",
        "candidate_revision": crate_revision(), "cases": records});
    std::fs::write(
        root.join("missing-audit.json"),
        serde_json::to_vec_pretty(&report).unwrap(),
    )
    .unwrap();
    let failed: Vec<_> = records
        .iter()
        .filter(|r| r["as_expected"] != true)
        .collect();
    assert!(failed.is_empty(), "{failed:#?}");
}
