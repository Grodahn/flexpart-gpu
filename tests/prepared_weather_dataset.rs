//! Declarations and files of a native prepared dataset (#579). Host only.
//!
//! The decoder rules have their own test (`prepared_flex_extract.rs`). This one covers what a
//! series of files adds: time, consistency, missing files and the hash of each file.
#![cfg(feature = "eccodes")]

use flexpart_gpu::{
    io::prepared_flex_extract::{
        PreparedAnalysis, PreparedAnalysisError, Preprocessor, SurfaceFluxes, CALC_ETADOT_SHA256,
        FLEX_EXTRACT_COMMIT,
    },
    simulation::weather::{
        dataset_sha256, DeclaredAnalysis, PreparedDatasetError as Error, PreparedDatasetSource,
        WeatherSource,
    },
};
use serde_json::{json, Value};
use std::path::{Path, PathBuf};

const FIXTURE: &str = "fixtures/meteorology/prepared-flex-extract-v1/synthetic";
const INTERVAL: i64 = 10_800;

/// The synthetic file declared `count` times. Only the first declaration fits its content.
fn dataset(count: i64) -> Vec<DeclaredAnalysis> {
    let digests = std::fs::read(format!("{FIXTURE}.json")).expect("digests");
    let digests: Value = serde_json::from_slice(&digests).expect("digests");
    let table = |name: &str| serde_json::from_value(digests[name].clone()).expect("table");
    let epoch = digests["valid_time_epoch_seconds"].as_i64().expect("time");
    let declared = |index: i64| DeclaredAnalysis {
        path: PathBuf::from(format!("{FIXTURE}.grib")),
        declaration: PreparedAnalysis {
            sha256: digests["file_sha256"].as_str().expect("hash").to_string(),
            preprocessor: Preprocessor {
                flex_extract_commit: FLEX_EXTRACT_COMMIT.to_string(),
                calc_etadot_sha256: CALC_ETADOT_SHA256.to_string(),
            },
            valid_time_epoch_seconds: epoch + index * INTERVAL,
            grid: serde_json::from_value(digests["grid"].clone()).expect("grid"),
            hybrid_a_interface_pa: table("hybrid_a_interface_pa"),
            hybrid_b_interface: table("hybrid_b_interface"),
            surface_fluxes: SurfaceFluxes::Absent,
        },
    };
    (0..count).map(declared).collect()
}

fn rejection(change: impl FnOnce(&mut Vec<DeclaredAnalysis>)) -> Error {
    let mut analyses = dataset(4);
    change(&mut analyses);
    PreparedDatasetSource::new(analyses, INTERVAL)
        .err()
        .expect("unusable dataset")
}

#[test]
fn test_prepared_dataset_delivers_declared_analysis_with_lineage() {
    let mut source = PreparedDatasetSource::new(dataset(4), INTERVAL).expect("dataset");
    assert_eq!(source.timeline().epochs().len(), 4);
    assert!(source.provenance().is_empty());
    source.read(0).expect("synthetic analysis");
    let epoch = source.timeline().epochs()[0];
    let hash = &dataset(1)[0].declaration.sha256;
    assert_eq!(&source.provenance()[&epoch].file_sha256, hash);
}

#[test]
fn test_prepared_dataset_rejects_missing_and_misplaced_analyses() {
    assert!(matches!(rejection(Vec::clear), Error::Empty));
    let changes: [fn(&mut Vec<DeclaredAnalysis>); 4] = [
        |a| drop(a.remove(2)),
        |a| a.swap(1, 2),
        |a| a[2] = a[1].clone(),
        |a| a[3].declaration.valid_time_epoch_seconds += 1,
    ];
    for change in changes {
        assert!(matches!(rejection(change), Error::Timeline(_)));
    }
    let error = rejection(|a| a[2].path = PathBuf::from("no-such-analysis.grib"));
    assert!(matches!(error, Error::MissingFile { .. }));
}

#[test]
fn test_prepared_dataset_rejects_analyses_that_do_not_fit_together() {
    type Change = fn(&mut PreparedAnalysis);
    let changes: [(&str, Change); 5] = [
        ("horizontal grid", |d| d.grid.xlon0_deg += 0.5),
        ("hybrid coefficient table", |d| {
            d.hybrid_a_interface_pa[1] += 1.0;
        }),
        ("hybrid coefficient table", |d| {
            d.hybrid_b_interface.pop();
        }),
        ("surface flux content", |d| {
            d.surface_fluxes = SurfaceFluxes::PointValues;
        }),
        ("preprocessor", |d| {
            d.preprocessor.calc_etadot_sha256 = "0".repeat(64);
        }),
    ];
    for (name, change) in changes {
        let error = rejection(|a| change(&mut a[2].declaration));
        assert!(
            matches!(error, Error::Inconsistent { property, .. } if property == name),
            "{error}"
        );
        // The same change in every analysis is consistent. The decoder rules still apply.
        let all = |a: &mut Vec<DeclaredAnalysis>| {
            a.iter_mut().for_each(|a| change(&mut a.declaration));
        };
        if name == "preprocessor" {
            let error = rejection(all);
            assert!(matches!(error, Error::Declaration { .. }), "{error}");
        }
    }
}

/// Content is checked when a file is read, not from the declaration alone.
#[test]
fn test_prepared_dataset_rejects_wrong_hash_damage_and_foreign_time_at_read() {
    let folder = tempfile::tempdir().expect("temporary directory");
    let cut = folder.path().join("cut.grib");
    let bytes = std::fs::read(format!("{FIXTURE}.grib")).expect("fixture");
    std::fs::write(&cut, &bytes[..bytes.len() - 1]).expect("cut file");
    let mut analyses = dataset(4);
    analyses[1].declaration.sha256 = "0".repeat(64);
    analyses[2].path = cut;
    let mut source = PreparedDatasetSource::new(analyses, INTERVAL).expect("declarations");
    let mut failure = |index| {
        let error = source.read(index).expect_err("unusable file");
        *error.downcast::<PreparedAnalysisError>().expect("decoder")
    };
    for index in [1, 2] {
        assert!(matches!(
            failure(index),
            PreparedAnalysisError::SourceIdentity { .. }
        ));
    }
    assert!(matches!(failure(3), PreparedAnalysisError::Key { .. }));
    assert!(source.provenance().is_empty());
}

const MANIFEST: &str = "fixtures/meteorology/era5-dataset-v1/m1-scale-b.dataset.json";

fn manifest() -> Value {
    serde_json::from_slice(&std::fs::read(MANIFEST).expect("manifest")).expect("manifest")
}

/// Folder with the manifest and an empty file for every analysis.
fn published(manifest: &Value) -> tempfile::TempDir {
    let folder = tempfile::tempdir().expect("temporary directory");
    for analysis in manifest["analyses"].as_array().expect("analyses") {
        let file = folder.path().join(analysis["file"].as_str().expect("file"));
        std::fs::create_dir_all(file.parent().expect("folder")).expect("member folder");
        std::fs::write(file, "").expect("file");
    }
    let path = folder.path().join("dataset.json");
    std::fs::write(path, manifest.to_string()).expect("manifest");
    folder
}

fn open(folder: &Path) -> Result<PreparedDatasetSource, Error> {
    PreparedDatasetSource::open(&folder.join("dataset.json"))
}

/// The identity that Python wrote for the accepted stage B is found again.
#[test]
fn test_prepared_dataset_opens_the_manifest_of_stage_b() {
    let manifest = manifest();
    let folder = published(&manifest);
    let source = open(folder.path()).expect("stage B");
    let identity = source.identity().expect("identity of the manifest");
    assert_eq!(identity.id, "m1-scale-b");
    assert_eq!(identity.dataset_sha256, manifest["dataset_sha256"]);
    assert_eq!(source.timeline().epochs().len(), 11);
    assert_eq!((source.grid().nx, source.grid().ny), (121, 81));
}

#[test]
fn test_prepared_dataset_rejects_unusable_manifests() {
    type Change = fn(&mut Value);
    let rejected = |change: Change, renew: bool| {
        let mut manifest = manifest();
        let folder = published(&manifest);
        change(&mut manifest);
        if renew {
            manifest["dataset_sha256"] = json!(dataset_sha256(&manifest));
        }
        let path = folder.path().join("dataset.json");
        std::fs::write(path, manifest.to_string()).expect("manifest");
        open(folder.path()).err().expect("unusable manifest")
    };
    let changed: Change = |m| m["analyses"][3]["sha256"] = json!("0".repeat(64));
    assert!(matches!(rejected(changed, false), Error::Manifest { .. }));
    let invalid: [Change; 4] = [
        |m| m["schema"] = json!("flexpart-gpu.prepared-dataset.v2"),
        |m| m["analyses"][3]["file"] = json!("../complete.grib"),
        |m| m["coverage"]["analysis_interval_seconds"] = Value::Null,
        |m| drop(m.as_object_mut().expect("manifest").remove("preprocessor")),
    ];
    for change in invalid {
        assert!(matches!(rejected(change, true), Error::Manifest { .. }));
    }
    let gap: Change = |m| drop(m["analyses"].as_array_mut().expect("analyses").remove(4));
    assert!(matches!(rejected(gap, true), Error::Timeline(_)));
    let foreign: Change = |m| m["preprocessor"]["calc_etadot_sha256"] = json!("0".repeat(64));
    assert!(matches!(rejected(foreign, true), Error::Declaration { .. }));
    let missing = tempfile::tempdir().expect("temporary directory");
    assert!(matches!(
        open(missing.path()).err().expect("no manifest"),
        Error::Manifest { .. }
    ));
}

const FLUX_MANIFEST: &str =
    "fixtures/meteorology/era5-dataset-v1/m1-scale-b-pbl-fluxes.dataset.json";

/// Only the exact description of the qualified preparation declares fluxes (#624).
#[test]
fn test_prepared_dataset_takes_the_flux_declaration_from_the_manifest() {
    let declared = |source: PreparedDatasetSource, fluxes| {
        let analyses = source.analyses().iter();
        assert!(analyses
            .map(|a| a.declaration.surface_fluxes)
            .all(|f| f == fluxes));
    };
    let base = open(published(&manifest()).path()).expect("stage B");
    declared(base, SurfaceFluxes::Absent);
    let bytes = std::fs::read(FLUX_MANIFEST).expect("manifest");
    let extended: Value = serde_json::from_slice(&bytes).expect("manifest");
    let source = open(published(&extended).path()).expect("stage B with fluxes");
    assert_eq!(
        source.identity().expect("identity").id,
        "m1-scale-b-pbl-fluxes"
    );
    declared(source, SurfaceFluxes::PointValues);
    let changes: [fn(&mut Value); 3] = [
        |m| m["preparation"]["surface_fluxes"]["sign"] = json!("positive upward"),
        |m| m["preparation"]["surface_fluxes"]["value"] = json!("hourly mean"),
        |m| drop(m.as_object_mut().expect("manifest").remove("supplement")),
    ];
    for change in changes {
        let mut manifest = extended.clone();
        change(&mut manifest);
        manifest["dataset_sha256"] = json!(dataset_sha256(&manifest));
        let error = open(published(&manifest).path()).err();
        assert!(matches!(error, Some(Error::Manifest { .. })));
    }
}

/// `evidence` is no part of the identity, as #578 defines.
#[test]
fn test_prepared_dataset_identity_ignores_evidence() {
    let mut manifest = manifest();
    manifest["evidence"] = json!({"note": "changed"});
    let folder = published(&manifest);
    open(folder.path()).expect("same dataset");
}
