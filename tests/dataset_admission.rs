//! Admission audit of a prepared dataset (#813), with the real program and its processes. Host only.
//!
//! The datasets are the synthetic file of the decoder at several times. It is no weather.
#![cfg(feature = "eccodes")]

use eccodes::{CodesFile, FallibleIterator, KeyWrite, ProductKind};
use flexpart_gpu::{
    meteorology::{vertical::GeometryWorkers, FieldId, IdentifiedSnapshot},
    simulation::weather::{dataset_sha256, DatasetAdmission, PreparedDatasetSource, WeatherSource},
};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::{
    path::Path,
    process::{Command, Output},
};

const FIXTURE: &str = "fixtures/meteorology/prepared-flex-extract-v1/synthetic";
const MANIFEST: &str = "fixtures/meteorology/era5-dataset-v1/m1-scale-b.dataset.json";
const HOURS: [i64; 5] = [0, 3, 6, 9, 12];
const DAY: i64 = 19_941_024;
/// 1994-10-24 00 UTC.
const FIRST_EPOCH: i64 = 782_956_800;
const CELLS: usize = 20;
const HUMIDITY: i64 = 133;
const TEMPERATURE: i64 = 130;

/// New values of one record: parameter, level, and value by position in the file.
type Change = (i64, i64, &'static [(usize, f64)]);

/// The synthetic file at another time, with changed values in some records.
fn analysis(hour: i64, changes: &[Change]) -> Vec<u8> {
    use eccodes::KeyRead;
    let source = std::fs::read(format!("{FIXTURE}.grib")).expect("synthetic file");
    let mut file = CodesFile::new_from_memory(source, ProductKind::GRIB).expect("GRIB");
    let mut messages = file.ref_message_iter();
    let folder = tempfile::tempdir().expect("temporary folder");
    let path = folder.path().join("complete.grib");
    while let Some(message) = messages.next().expect("message") {
        let parameter: i64 = message.read_key_unchecked("paramId").expect("parameter");
        let level: i64 = message.read_key_unchecked("level").expect("level");
        let mut copy = message.try_clone().expect("copy");
        copy.write_key_unchecked("dataDate", DAY).expect("date");
        copy.write_key_unchecked("dataTime", hour * 100)
            .expect("time");
        for (_, _, values) in changes.iter().filter(|c| (c.0, c.1) == (parameter, level)) {
            let mut samples: Vec<f64> = message.read_key("values").expect("values");
            for (position, value) in *values {
                samples[*position] = *value;
            }
            copy.write_key_unchecked("packingType", "grid_ieee")
                .expect("packing");
            copy.write_key_unchecked("precision", 1).expect("binary32");
            copy.write_key_unchecked("values", samples.as_slice())
                .expect("values");
        }
        copy.write_to_file(&path, true).expect("write");
    }
    std::fs::read(path).expect("analysis")
}

/// A dataset of five analyses. `changes` gives the changed records of an analysis.
fn dataset(changes: impl Fn(usize) -> &'static [Change]) -> tempfile::TempDir {
    let folder = tempfile::tempdir().expect("dataset");
    let read = |path: &str| -> Value {
        serde_json::from_slice(&std::fs::read(path).expect("file")).expect("JSON")
    };
    let digests = read(&format!("{FIXTURE}.json"));
    let mut manifest = read(MANIFEST);
    for name in ["grid", "hybrid_a_interface_pa", "hybrid_b_interface"] {
        manifest[name] = digests[name].clone();
    }
    let mut analyses = Vec::new();
    for (index, hour) in HOURS.into_iter().enumerate() {
        let bytes = analysis(hour, changes(index));
        let file = format!("members/{DAY}{hour:02}/complete.grib");
        let path = folder.path().join(&file);
        std::fs::create_dir_all(path.parent().expect("folder")).expect("folder");
        std::fs::write(path, &bytes).expect("analysis");
        analyses.push(
            json!({"valid_time_epoch_seconds": FIRST_EPOCH + hour * 3600, "file": file,
            "sha256": format!("{:x}", Sha256::digest(&bytes))}),
        );
    }
    manifest["analyses"] = json!(analyses);
    manifest["dataset_sha256"] = json!(dataset_sha256(&manifest));
    std::fs::write(folder.path().join("dataset.json"), manifest.to_string()).expect("manifest");
    folder
}

fn audit(dataset: &Path, processes: &str) -> (Output, tempfile::TempDir) {
    let folder = tempfile::tempdir().expect("output");
    let output = Command::new(env!("CARGO_BIN_EXE_m1-scale-run"))
        .arg("audit")
        .args([dataset.join("dataset.json"), folder.path().join("audit")])
        .arg(processes)
        .output()
        .expect("program");
    (output, folder)
}

fn report(folder: &tempfile::TempDir, name: &str) -> Value {
    let bytes = std::fs::read(folder.path().join("audit").join(name)).expect(name);
    serde_json::from_slice(&bytes).expect(name)
}

fn no_report(folder: &tempfile::TempDir, name: &str) {
    assert!(!folder.path().join("audit").join(name).exists(), "{name}");
}

const NEGATIVE: &[Change] = &[(HUMIDITY, 2, &[(7, -1.0e-6)])];
const SEVERAL: &[Change] = &[
    (HUMIDITY, 1, &[(0, 1.5), (7, -1.0e-6), (19, 2.0)]),
    (TEMPERATURE, 3, &[(4, -3.0)]),
];
const ONE: &[Change] = &[(HUMIDITY, 3, &[(12, 1.25)])];

/// The receipt has the identities of an ordinary read, for every number of processes.
#[test]
fn test_dataset_admission_receipt_has_the_identities_of_a_normal_read() {
    let folder = dataset(|index| if index == 3 { NEGATIVE } else { &[] });
    let mut source =
        PreparedDatasetSource::open(&folder.path().join("dataset.json")).expect("dataset");
    let expected: Vec<_> = (0..HOURS.len())
        .map(|index| {
            let snapshot = source.read(index).expect("analysis").snapshot;
            IdentifiedSnapshot::new(snapshot)
                .expect("identity")
                .sha256()
                .to_string()
        })
        .collect();
    let mut receipts = Vec::new();
    for processes in ["1", "3"] {
        let (output, results) = audit(folder.path(), processes);
        assert!(
            output.status.success(),
            "{}",
            String::from_utf8_lossy(&output.stderr)
        );
        no_report(&results, "rejection.json");
        let mut receipt = report(&results, "admission.json");
        assert_eq!(receipt["state"], "ADMITTED");
        let analyses = receipt["analyses"].as_array().expect("analyses");
        let found: Vec<_> = analyses
            .iter()
            .map(|a| a["snapshot_sha256"].as_str().expect("identity"))
            .collect();
        assert_eq!(found, expected);
        assert_eq!(
            receipt["dataset"]["dataset_sha256"],
            json!(source.identity().expect("identity").dataset_sha256)
        );
        assert_eq!(receipt["normalizations"]["negative_humidity_cells"], 1);
        let changed = &receipt["normalizations"]["negative_humidity"][0];
        assert_eq!(changed["valid_time_epoch_seconds"], FIRST_EPOCH + 9 * 3600);
        let cell = json!({"level": 2, "x": 2, "y": 2, "source_value": -1.0e-6_f32});
        assert_eq!(changed["changed"]["listed_cells"][0], cell);
        let fields = receipt["fields"].as_array().expect("fields");
        let humidity = fields
            .iter()
            .find(|f| f["field"] == "specific_humidity")
            .expect("humidity");
        assert_eq!(humidity["values"], 5 * 3 * CELLS);
        assert_eq!(humidity["minimum"]["value"], 0.0);
        receipt
            .as_object_mut()
            .expect("receipt")
            .remove("measurement");
        receipts.push(receipt);
    }
    assert_eq!(receipts[0], receipts[1]);
}

/// A rejected analysis stops nothing, and every rejected value is in the report.
#[test]
fn test_dataset_admission_lists_all_violations_and_gives_no_receipt() {
    let folder = dataset(|index| match index {
        1 => SEVERAL,
        4 => ONE,
        _ => &[],
    });
    let (output, results) = audit(folder.path(), "2");
    assert!(!output.status.success());
    no_report(&results, "admission.json");
    let report = report(&results, "rejection.json");
    assert_eq!(report["state"], "REJECTED");
    assert_eq!(
        (&report["analysis_count"], &report["rejected_count"]),
        (&json!(5), &json!(2))
    );
    let sample = |field: FieldId, level: usize, x: usize, y: usize, value: f32| json!({"field": field, "level": level, "x": x, "y": y, "value": value});
    let several = json!([
        sample(FieldId::Temperature, 3, 4, 3, -3.0),
        sample(FieldId::SpecificHumidity, 1, 4, 0, 2.0),
        sample(FieldId::SpecificHumidity, 1, 0, 3, 1.5),
    ]);
    let rejected = &report["rejected"];
    assert_eq!(
        rejected[0]["valid_time_epoch_seconds"],
        FIRST_EPOCH + 3 * 3600
    );
    assert_eq!(rejected[0]["violations"], several);
    assert_eq!(
        rejected[1]["violations"],
        json!([sample(FieldId::SpecificHumidity, 3, 2, 1, 1.25)])
    );
    assert_eq!(report["violation_count"], 4);
    // Negative humidity is normalized before the contract, also in a rejected analysis.
    assert_eq!(report["normalizations"]["negative_humidity_cells"], 1);
}

#[test]
fn test_dataset_admission_unreadable_or_missing_analyses_give_no_receipt() {
    let folder = dataset(|_| &[]);
    let member = |hour: i64| {
        folder
            .path()
            .join(format!("members/{DAY}{hour:02}/complete.grib"))
    };
    let mut damaged = std::fs::read(member(6)).expect("analysis");
    let last = damaged.len() - 20;
    damaged[last] ^= 1;
    std::fs::write(member(6), &damaged).expect("damaged file");
    let (output, results) = audit(folder.path(), "2");
    assert!(!output.status.success());
    let report = report(&results, "rejection.json");
    assert_eq!(
        (&report["rejected_count"], &report["violation_count"]),
        (&json!(1), &json!(0))
    );
    let error = report["rejected"][0]["error"].as_str().expect("error");
    assert!(
        error.contains("SHA-256") || error.contains("sha256"),
        "{error}"
    );

    std::fs::remove_file(member(12)).expect("remove");
    let (output, results) = audit(folder.path(), "2");
    assert!(!output.status.success());
    for name in ["admission.json", "rejection.json"] {
        no_report(&results, name);
    }
}

#[test]
fn test_dataset_admission_impossible_process_counts_are_rejected() {
    let folder = dataset(|_| &[]);
    for processes in ["0", "6", "x"] {
        let (output, results) = audit(folder.path(), processes);
        assert!(!output.status.success(), "{processes}");
        assert!(!results.path().join("audit").exists(), "{processes}");
    }
}

/// The library reports what the program writes.
#[test]
fn test_dataset_admission_reports_one_analysis_without_a_device() {
    let folder = dataset(|index| if index == 0 { ONE } else { &[] });
    let manifest = folder.path().join("dataset.json");
    let mut admission =
        DatasetAdmission::open(&manifest, GeometryWorkers::SERIAL).expect("dataset");
    let rejected = admission.admit(0);
    assert!(!rejected.admitted() && rejected.violation_count == 1);
    let admitted = admission.admit(1);
    assert!(admitted.admitted(), "{:?}", admitted.error);
    assert!(admitted.violations.is_empty() && admitted.fields.len() == 10);
}
