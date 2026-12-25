//! #530: a forward step counts only if the device shows that every counted pass ran completely.
//! Required adapter.
//!
//! Without the counters, a transport pass that did not run is accepted: no fatal word is raised,
//! and particles that do not move keep their mass.
use super::mass_ledger_scale_tests::*;
use super::*;
use crate::gpu::advection_resident::{CountedPass, MissingWork, TEST_MISSING_WORK};
use crate::simulation::timeloop::TimeLoopError;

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
