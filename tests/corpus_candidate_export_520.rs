//! #520, #151: `corpus-run` on the canonical route with the export of its inputs.
//!
//! The program itself runs, so the binding to executable, revision, case, dataset and adapter is that of a
//! real export. `fixtures/corpus/candidate-export-520-v1/registration.json` fixes the content. The controls
//! on changed sources and missing passes are in `src/gpu/meteorology/standard_native_tests.rs`.
//!
//! An export needs a checkout without changed tracked files. The test fails in any other checkout.
#![cfg(feature = "eccodes")]

use serde_json::Value;
use std::{
    path::{Path, PathBuf},
    process::{Command, Output},
};

const REGISTRATION: &str = "fixtures/corpus/candidate-export-520-v1/registration.json";
const CASES: [&str; 3] = [
    "PBL-STABLE-004-R2",
    "PBL-NEUTRAL-005-R2",
    "PBL-UNSTABLE-006-R2",
];
const STEPS: usize = 12;
const STEP_SECONDS: usize = 300;
const RELEASE_HEIGHT_M: f64 = 50.0;

fn dataset(case: &str) -> PathBuf {
    Path::new("fixtures/corpus/regional-weather-520-v1")
        .join(case)
        .join("dataset.json")
}

fn json(path: impl AsRef<Path>) -> Value {
    serde_json::from_slice(&std::fs::read(path).expect("file")).expect("JSON")
}

fn command(case: &str, weather: &Path, out: &Path) -> Command {
    let mut command = Command::new(env!("CARGO_BIN_EXE_corpus-run"));
    command.args(["--case", case, "--seed-index", "0", "--canonical-weather"]);
    command.arg(weather).arg("--out-dir").arg(out);
    command
}

fn run(command: &mut Command) -> Output {
    command.output().expect("corpus-run starts")
}

fn succeed(command: &mut Command) {
    let output = run(command);
    let error = String::from_utf8_lossy(&output.stderr);
    assert!(output.status.success(), "{error}");
}

/// Receipt without the parts that an observation adds.
fn common(receipt: &Value) -> Value {
    let mut receipt = receipt.clone();
    for name in ["observation", "files", "plan"] {
        assert!(receipt
            .as_object_mut()
            .expect("receipt")
            .remove(name)
            .is_some());
    }
    receipt
}

/// Rows of the plan, those of the observer apart.
fn rows(receipt: &Value) -> (Vec<Value>, Vec<Value>) {
    let rows = receipt["plan"]["resources"].as_array().expect("plan");
    rows.iter()
        .cloned()
        .partition(|row| row["name"].as_str().expect("name").starts_with("observer_"))
}

#[test]
fn test_canonical_run_exports_its_inputs_and_stays_the_same() {
    let root = tempfile::tempdir().expect("temporary directory");
    let [observed, plain] = ["observed", "plain"].map(|name| root.path().join(name));
    let registration = json(REGISTRATION);
    let mut at_release = Vec::new();
    for case in CASES {
        let weather = dataset(case);
        succeed(command(case, &weather, &observed).arg("--observe-resolved-inputs"));
        succeed(&mut command(case, &weather, &plain));
        let [observed, plain] = [&observed, &plain].map(|folder| folder.join(case));

        // Passive: equal particles, ledger, random stream and plan of everything else.
        let seeds =
            [&observed, &plain].map(|f| std::fs::read(f.join("seed_000.json")).expect("seed"));
        assert_eq!(seeds[0], seeds[1], "{case}");
        let [receipt, reference] = [&observed, &plain].map(|folder| json(folder.join("run.json")));
        assert_eq!(common(&receipt), common(&reference), "{case}");
        let ((own, others), (none, all)) = (rows(&receipt), rows(&reference));
        assert_eq!((own.len(), none.len()), (8, 0), "{case}");
        assert_eq!(others, all, "{case}");
        assert!(reference["observation"].is_null());
        assert!(!plain.join("resolved_inputs").exists());

        // The lanes of the plan are those that exist on the device.
        let storage = own.iter().filter(|row| row["place"] == "device_storage");
        let planned: u64 = storage
            .map(|row| row["bytes_per_buffer"].as_u64().expect("bytes"))
            .sum();
        assert_eq!(receipt["observation"]["device_bytes"], planned, "{case}");

        let heights = &registration["cases"][case]["sample_heights_m"];
        let steps = receipt["observation"]["steps"].as_array().expect("steps");
        assert_eq!(steps.len(), STEPS);
        let first = json(observed.join("resolved_inputs/step_000.json"));
        for (index, step) in steps.iter().enumerate() {
            assert_eq!(step["time_s"], index * STEP_SECONDS);
            let document = json(observed.join(format!("resolved_inputs/step_{index:03}.json")));
            assert_eq!(document["execution"], receipt["execution"]);
            let samples = document["samples"].as_array().expect("samples");
            let sampled: Vec<_> = samples.iter().map(|sample| &sample["height_m"]).collect();
            assert_eq!(
                sampled,
                heights
                    .as_array()
                    .expect("heights")
                    .iter()
                    .collect::<Vec<_>>()
            );
            for (name, value) in document.as_object().expect("document") {
                assert!(
                    name == "samples" || *value == first[name],
                    "{case} step {index}: {name}"
                );
            }
        }
        let samples = first["samples"].as_array().expect("samples");
        let release = samples
            .iter()
            .find(|sample| sample["height_m"] == RELEASE_HEIGHT_M);
        at_release.push(release.expect("release height").clone());

        // A folder is written once.
        let again =
            run(command(case, &weather, &root.path().join("plain"))
                .arg("--observe-resolved-inputs"));
        assert!(!again.status.success());
        assert!(String::from_utf8_lossy(&again.stderr).contains("needs a new folder"));
    }
    // The dataset of another case gives another export. The wind is the same in all three.
    for (a, b) in [(0, 1), (0, 2), (1, 2)] {
        for name in ["air_density_kg_m3", "density_gradient_kg_m4"] {
            assert_ne!(
                at_release[a][name], at_release[b][name],
                "{name} of cases {a} and {b}"
            );
        }
    }
}

#[test]
fn test_canonical_run_refuses_foreign_inputs_and_a_missing_adapter() {
    let root = tempfile::tempdir().expect("temporary directory");
    let out = root.path().join("must-not-exist");
    let case = CASES[0];
    let refused = |command: &mut Command, expected: &str| {
        let output = run(command.arg("--observe-resolved-inputs"));
        let error = String::from_utf8_lossy(&output.stderr);
        assert_eq!(output.status.code(), Some(1), "{error}");
        assert!(error.contains(expected), "{expected}: {error}");
        assert!(!out.exists(), "{expected}");
    };
    refused(
        &mut command(case, &dataset(CASES[1]), &out),
        "needs dataset",
    );
    refused(
        &mut command(case, &root.path().join("missing.json"), &out),
        "missing.json",
    );
    refused(
        &mut command("WIND-UNI-002", &dataset(case), &out),
        "no registered canonical run",
    );

    // Another version of the case, which is valid by itself.
    let text = std::fs::read_to_string(format!("fixtures/corpus/cases/{case}.json")).expect("case");
    let changed = text.replacen("\"description\": \"", "\"description\": \"Changed. ", 1);
    assert_ne!(text, changed);
    std::fs::write(root.path().join(format!("{case}.json")), changed).expect("case");
    refused(
        command(case, &dataset(case), &out)
            .arg("--fixtures")
            .arg(root.path()),
        "another version of the case",
    );

    // Metal exists on neither Windows nor Linux.
    refused(
        command(case, &dataset(case), &out).env("WGPU_BACKEND", "metal"),
        "no WGSL adapter",
    );
}
