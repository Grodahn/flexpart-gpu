//! #520, #151: `corpus-run` on the canonical route with the export of its inputs, and with a height request.
//!
//! The program itself runs, so the binding to executable, revision, case, dataset and adapter is that of a
//! real export. `fixtures/corpus/candidate-export-520-v1/registration.json` fixes the content. The controls
//! on changed sources and missing passes are in `src/gpu/meteorology/standard_native_tests.rs`.
//!
//! A canonical run needs a checkout without changed tracked files. The tests fail in any other checkout.
#![cfg(feature = "eccodes")]

#[path = "support/compiler_report.rs"]
mod compiler_report;

use flexpart_gpu::build_identity::inputs::{digest, is_library_input};
use serde_json::{json, Value};
use std::{
    path::{Path, PathBuf},
    process::{Command, Output},
};

const ROUTE_REGISTRATION: &str = "fixtures/corpus/canonical-route-520-v1/registration.json";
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

/// Hash of every file below `folder`, by relative name.
fn digests(folder: &Path) -> std::collections::BTreeMap<PathBuf, String> {
    let (mut open, mut found) = (
        vec![folder.to_path_buf()],
        std::collections::BTreeMap::new(),
    );
    while let Some(next) = open.pop() {
        for entry in std::fs::read_dir(next).expect("folder") {
            let path = entry.expect("entry").path();
            if path.is_dir() {
                open.push(path);
            } else {
                let data = std::fs::read(&path).expect("file");
                let name = path.strip_prefix(folder).expect("prefix").to_path_buf();
                found.insert(name, flexpart_gpu::content_digest::sha256_hex(&data));
            }
        }
    }
    found
}

/// The release ensembles change no byte of the run. If they fail, the run exits with an error and they have
/// no receipt (#744).
#[test]
fn test_release_ensembles_leave_the_run_as_it_is() {
    let root = tempfile::tempdir().expect("temporary directory");
    let (case, weather) = (CASES[1], dataset(CASES[1]));
    let [plain, with, failed] = ["plain", "with", "failed"].map(|name| root.path().join(name));
    let observed = |out: &Path| {
        let mut command = command(case, &weather, out);
        command.arg("--observe-resolved-inputs");
        command
    };
    succeed(&mut observed(&plain));
    let release = root.path().join("release");
    succeed(observed(&with).arg("--release-ensembles").arg(&release));
    let ordinary = digests(&plain);
    assert_eq!(ordinary.len(), 2 + STEPS);
    assert_eq!(ordinary, digests(&with));

    let receipt = json(release.join("receipt.json"));
    let files = digests(&release);
    assert_eq!(files.len(), 4);
    for entry in [
        &receipt["draws"],
        &receipt["ensembles"]["registered"],
        &receipt["ensembles"]["scored"],
    ] {
        let name = Path::new(entry["file"].as_str().expect("name"));
        assert_eq!(entry["sha256"], files[name]);
    }
    let memory = |name: &str| receipt["memory"][name].as_u64().expect("bytes");
    let run = json(with.join(case).join("run.json"));
    assert_eq!(
        receipt["memory"]["run_peak_bytes"],
        run["plan"]["gpu"]["batch_peak_bytes"]
    );
    assert!(memory("capture_peak_bytes") + memory("run_peak_bytes") <= memory("available_bytes"));

    // The folder cannot be made below a file, which the program finds after both captures.
    let file = root.path().join("file");
    std::fs::write(&file, "").expect("file");
    let below = file.join("release");
    let output = run_failed(observed(&failed).arg("--release-ensembles").arg(&below));
    assert!(output.contains("its release ensembles failed"), "{output}");
    assert!(!below.exists());
    assert_eq!(ordinary, digests(&failed));
}

/// Text of an expected failure.
fn run_failed(command: &mut Command) -> String {
    let output = run(command);
    assert_eq!(output.status.code(), Some(1));
    String::from_utf8_lossy(&output.stderr).into_owned()
}

/// Request for two heights that the registration lacks, as `trajectory_heights.py` forms it from `receipt`.
/// The heights are free here: the program does not derive them.
fn height_request(receipt: &Value, registered: &[f64], added: [f64; 2]) -> Value {
    let procedure = "fixtures/corpus/trajectory-heights-151-v1/registration.json";
    let text = std::fs::read_to_string(procedure).expect("registration");
    let digest = flexpart_gpu::content_digest::sha256_hex(text.replace("\r\n", "\n").as_bytes());
    let mut required = [registered, &added].concat();
    required.sort_by(f64::total_cmp);
    let mut request = json!({"schema": "flexpart-gpu.height-request.v1",
        "procedure_registration_sha256": digest,
        "export_registration_sha256": receipt["registration_sha256"],
        "required_heights_m": required, "additional_heights_m": added});
    for name in [
        "case_id",
        "case_sha256",
        "seed_index",
        "dataset",
        "execution",
        "adapter",
    ] {
        request[name] = receipt[name].clone();
    }
    request
}

/// A request adds its heights, changes nothing else, and counts for the run that it was made for only.
#[test]
fn test_height_request_adds_samples_and_changes_nothing_else() {
    let root = tempfile::tempdir().expect("temporary directory");
    let (case, weather) = (CASES[0], dataset(CASES[0]));
    let [first, second, refused] = ["first", "second", "refused"].map(|n| root.path().join(n));
    succeed(command(case, &weather, &first).arg("--observe-resolved-inputs"));
    let before = json(first.join(case).join("run.json"));
    assert!(before["observation"]["height_request"].is_null());
    let registered: Vec<f64> =
        serde_json::from_value(json(REGISTRATION)["cases"][case]["sample_heights_m"].clone())
            .expect("heights");
    let added = [60.0, 480.5];
    let request = height_request(&before, &registered, added);
    let path = root.path().join("request.json");
    let with_request = |request: &Value, seed: &str, out: &Path| {
        std::fs::write(&path, request.to_string()).expect("request");
        let mut command = Command::new(env!("CARGO_BIN_EXE_corpus-run"));
        command.args(["--case", case, "--seed-index", seed, "--canonical-weather"]);
        command.arg(&weather).arg("--out-dir").arg(out);
        command.arg("--observe-resolved-inputs");
        command.arg("--height-request").arg(&path);
        command
    };

    succeed(&mut with_request(&request, "0", &second));
    let after = json(second.join(case).join("run.json"));
    assert_eq!(common(&before), common(&after));
    assert_eq!(rows(&before).1, rows(&after).1);
    assert_eq!(
        before["files"]["seed_000.json"],
        after["files"]["seed_000.json"]
    );
    let positions = &before["observation"]["step_positions_sha256"];
    assert_eq!(positions.as_array().expect("digests").len(), STEPS);
    assert_eq!(*positions, after["observation"]["step_positions_sha256"]);
    assert_eq!(
        after["observation"]["height_request"]["additional_heights_m"],
        json!(added)
    );
    for step in 0..STEPS {
        let name = format!("resolved_inputs/step_{step:03}.json");
        let [mut plain, mut more] =
            [&first, &second].map(|folder| json(folder.join(case).join(&name)));
        let samples: Vec<Value> = more["samples"].as_array().expect("samples").clone();
        let (new, old): (Vec<_>, Vec<_>) = samples
            .into_iter()
            .partition(|s| added.contains(&s["height_m"].as_f64().expect("height")));
        assert_eq!(new.len(), added.len());
        assert_eq!(plain["samples"], Value::from(old), "step {step}");
        plain["samples"] = Value::Null;
        more["samples"] = Value::Null;
        assert_eq!(plain, more, "step {step}");
    }

    // The real program refuses the request of any other run before it writes a file.
    let other = |name: &str, entry: &str, value: &str| {
        let mut request = request.clone();
        request[name][entry] = value.into();
        request
    };
    let mut short = request.clone();
    short["additional_heights_m"] = json!([480.5]);
    for (request, seed, reason) in [
        (request.clone(), "1", "another seed_index"),
        (
            other("execution", "executable_sha256", "0"),
            "0",
            "another execution",
        ),
        (
            other("execution", "revision", "0"),
            "0",
            "another execution",
        ),
        (other("adapter", "driver_info", "0"), "0", "another adapter"),
        (
            other("dataset", "dataset_sha256", "0"),
            "0",
            "another dataset",
        ),
        (short, "0", "required height 60"),
    ] {
        let output = run(&mut with_request(&request, seed, &refused));
        let error = String::from_utf8_lossy(&output.stderr);
        assert_eq!(output.status.code(), Some(1), "{reason}: {error}");
        assert!(error.contains(reason), "{reason}: {error}");
        assert!(!refused.exists(), "{reason}");
    }
    // Without observation a request would have no effect.
    let output = run(command(case, &weather, &refused)
        .arg("--height-request")
        .arg(&path));
    assert_eq!(output.status.code(), Some(2));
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

/// Several realizations of one process are those of separate processes, with the registered dataset.
#[test]
fn test_realizations_of_one_process_are_those_of_separate_processes() {
    let root = tempfile::tempdir().expect("temporary directory");
    let (case, shared) = (CASES[0], root.path().join("shared"));
    let start = |selection: [&str; 2], out: &Path| {
        let mut command = Command::new(env!("CARGO_BIN_EXE_corpus-run"));
        command.args(["--case", case]).args(selection);
        succeed(command.arg("--out-dir").arg(out));
    };
    start(["--seeds", "3"], &shared);
    let mut results = std::collections::BTreeSet::new();
    for seed in 0..3 {
        let separate = root.path().join(format!("separate-{seed}"));
        start(["--seed-index", &seed.to_string()], &separate);
        let [one, other] = [&shared, &separate].map(|folder| folder.join(case));
        let name = format!("seed_{seed:03}.json");
        let bytes = [&one, &other].map(|folder| std::fs::read(folder.join(&name)).expect("seed"));
        assert_eq!(bytes[0], bytes[1], "{name}");
        let receipt = json(one.join(format!("run_{seed:03}.json")));
        assert_eq!(receipt, json(other.join("run.json")), "{name}");
        assert_eq!(receipt["seed_index"], seed);
        assert_eq!(
            receipt["files"][&name],
            flexpart_gpu::content_digest::sha256_hex(&bytes[0])
        );
        assert!(results.insert(receipt["particle_words_sha256"].to_string()));
    }
    assert_eq!(
        std::fs::read_dir(shared.join(case))
            .expect("folder")
            .count(),
        6
    );
}

/// The receipt binds route, dataset, build and integration, and the program states the same build.
#[test]
fn test_receipt_names_route_build_and_integration() {
    let root = tempfile::tempdir().expect("temporary directory");
    let case = CASES[2];
    succeed(&mut command(case, &dataset(case), root.path()));
    let receipt = json(root.path().join(case).join("run.json"));
    let registration = json(ROUTE_REGISTRATION);
    let (route, entry) = (&registration["route"], &registration["cases"][case]);
    assert_eq!(receipt["schema"], route["receipt_schema"]);
    assert_eq!(receipt["execution_path"], route["execution_path"]);
    assert_eq!(receipt["case_sha256"], entry["case_sha256"]);
    for name in ["id", "dataset_sha256"] {
        assert_eq!(receipt["dataset"][name], entry["dataset"][name]);
    }
    let text = std::fs::read_to_string(ROUTE_REGISTRATION).expect("registration");
    let digest = flexpart_gpu::content_digest::sha256_hex(text.replace("\r\n", "\n").as_bytes());
    assert_eq!(receipt["route_registration_sha256"], digest);
    let manifest = json(format!("fixtures/corpus/cases/{case}.json"));
    let profile = json(
        manifest["candidate_physics_profile"]["manifest_path"]
            .as_str()
            .expect("profile"),
    );
    assert_eq!(
        receipt["integration"],
        json!({"timestep_s": STEP_SECONDS, "steps": STEPS,
            "vertical_substeps": profile["langevin"]["vertical_substeps_per_timestep"]})
    );
    let output = run(Command::new(env!("CARGO_BIN_EXE_corpus-run")).arg("--build-identity"));
    assert!(output.status.success());
    let program: Value = serde_json::from_slice(&output.stdout).expect("identity");
    assert_eq!(program["build"], receipt["build"]);
    for name in ["revision", "executable_sha256"] {
        assert_eq!(program[name], receipt["execution"][name]);
    }
    assert!(program["build"]["features"]
        .as_array()
        .expect("features")
        .contains(&json!("eccodes")));
}

/// Every file of the repository that the compiler read for this program is part of its identity.
#[test]
fn test_build_identity_covers_what_the_compiler_read() {
    let executable = Path::new(env!("CARGO_BIN_EXE_corpus-run"));
    let output = run(Command::new(executable).arg("--build-identity"));
    assert!(output.status.success());
    let stated: Value = serde_json::from_slice(&output.stdout).expect("identity");
    let root = Path::new(env!("CARGO_MANIFEST_DIR"));
    let (program, library) =
        compiler_report::compiled_sources(root, PACKAGE, executable, &stated["build"])
            .expect("the reports of this build");
    // The digest in the identity of the program covers each of these, or no library report would fit.
    assert!(
        program.contains("src/bin/corpus-run/canonical.rs"),
        "{program:?}"
    );
    for name in &library {
        assert!(
            is_library_input(name),
            "{name} is compiled, but not part of the identity"
        );
    }
    assert!(library.len() > 200, "only {} files", library.len());
}

const PACKAGE: &str = env!("CARGO_PKG_NAME");

/// A repository with a target folder in one of the two layouts of Cargo.
struct Target {
    folder: tempfile::TempDir,
    has_folder_for_each_unit: bool,
}

impl Target {
    fn new(has_folder_for_each_unit: bool) -> Self {
        let target = Self {
            folder: tempfile::tempdir().expect("folder"),
            has_folder_for_each_unit,
        };
        for name in ["src/lib.rs", "src/new.json", "src/bin/corpus-run.rs"] {
            target.write(name, name);
        }
        target.write("target/debug/build/other/output", "");
        target.write("target/debug/corpus-run.exe", "the program");
        target
    }

    fn root(&self) -> &Path {
        self.folder.path()
    }

    fn write(&self, name: &str, text: &str) {
        let path = self.root().join(name);
        std::fs::create_dir_all(path.parent().expect("parent")).expect("folder");
        std::fs::write(path, text).expect("file");
    }

    /// One unit: its output, and the report that names `sources` and the digest of the library.
    fn unit(&self, hash: &str, output: &str, content: &str, sources: &str, sha256: &str) {
        let folder = if self.has_folder_for_each_unit {
            format!("target/debug/build/{PACKAGE}/{hash}/out")
        } else {
            "target/debug/deps".into()
        };
        self.write(&format!("{folder}/{output}"), content);
        let variables = [
            ("SOURCES_SHA256", sha256),
            ("PROFILE", "debug"),
            ("OPT_LEVEL", "0"),
            ("TARGET", "test"),
            ("FEATURES", "eccodes"),
            ("RUSTFLAGS", ""),
            ("RUSTC", "rustc test"),
        ]
        .map(|(name, value)| format!("# env-dep:FLEXPART_BUILD_{name}={value}\n"));
        let report = format!("D:\\old\\{output}: {sources}\n\n{}", variables.concat());
        self.write(&format!("{folder}/{hash}.d"), &report);
    }

    /// The report of the program, and what the library and the program of this state say about themselves.
    fn program(&self) -> Value {
        let source = "src/bin/corpus-run.rs";
        self.unit("p", "corpus_run.exe", "the program", source, "");
        let own = digest([(source, source.as_bytes())]);
        json!({"sources_sha256": digest([("library", &b"new"[..]), ("program", own.as_bytes())]),
            "profile": "debug", "opt_level": "0", "target": "test", "features": ["eccodes"],
            "rustflags": "", "rustc": "rustc test"})
    }

    fn read(&self, stated: &Value) -> Result<(Vec<String>, Vec<String>), String> {
        let executable = self.root().join("target/debug/corpus-run.exe");
        let found = compiler_report::compiled_sources(self.root(), PACKAGE, &executable, stated)?;
        Ok((found.0.into_iter().collect(), found.1.into_iter().collect()))
    }
}

/// A report of another build is never used, whatever its name and its time, and a missing one is no success.
#[test]
fn test_reports_are_those_of_the_program_and_its_library() {
    const LIBRARY: &str = "libflexpart_gpu-1.rlib";
    for has_folder_for_each_unit in [false, true] {
        let target = Target::new(has_folder_for_each_unit);
        let stated = target.program();
        let refused = |target: &Target, reason: &str| {
            let error = target.read(&stated).expect_err(reason);
            assert!(error.contains(reason), "{error}");
        };
        refused(&target, "no report describes the library");
        target.unit("l", LIBRARY, "library", "src/lib.rs src/new.json", "new");
        let sources = ["src/lib.rs", "src/new.json"].map(String::from).to_vec();
        let expected = (vec!["src/bin/corpus-run.rs".to_string()], sources);
        assert_eq!(target.read(&stated), Ok(expected.clone()));

        // Later reports of an older program, an older library and the same library for other tests.
        target.unit("q", "corpus_run-2.exe", "old program", "src/lib.rs", "");
        target.unit("m", "libflexpart_gpu-2.rlib", "old", "src/lib.rs", "old");
        target.unit(
            "n",
            "libflexpart_gpu-3.rlib",
            "x",
            "src/lib.rs src/new.json",
            "new",
        );
        assert_eq!(target.read(&stated), Ok(expected));

        // The program read a file that it does not list, so it states another digest.
        let list = "src/bin/corpus-run.rs src/new.json";
        target.unit("p", "corpus_run.exe", "the program", list, "");
        refused(&target, "the program lists other sources");
        target.program();
        target.unit("o", "libflexpart_gpu-4.rlib", "y", "src/lib.rs", "new");
        refused(&target, "disagree");
        target.unit("r", "corpus_run-3.exe", "the program", list, "");
        refused(&target, "2 reports describe the program");
        for name in ["corpus_run-3.exe", "corpus_run.exe"] {
            let hash = if name == "corpus_run.exe" { "p" } else { "r" };
            target.unit(hash, name, "another program", list, "");
        }
        refused(&target, "0 reports describe the program");
    }
}
