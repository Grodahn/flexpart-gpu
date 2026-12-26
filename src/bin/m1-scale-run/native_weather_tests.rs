//! The deterministic production path on native files and on bundles (#579).
//!
//! `integrate` runs the ordinary driver on the genuine prepared analysis of #540, so the reader is
//! the only difference. A stage needs three analyses; the second and the third are the first one
//! with later GRIB times. That is enough to compare the paths, and it is no weather evidence.

use super::*;
use eccodes::{CodesFile, FallibleIterator, KeyWrite, ProductKind};
use flexpart_gpu::{
    io::prepared_flex_extract::{
        decode_prepared_analysis, CALC_ETADOT_SHA256, FLEX_EXTRACT_COMMIT,
    },
    simulation::weather::dataset_sha256,
};

const GENUINE: &str = "fixtures/meteorology/prepared-flex-extract-v1/1994102321";
const MANIFEST: &str = "fixtures/meteorology/era5-dataset-v1/m1-scale-b.dataset.json";
pub(super) const STAMPS: [&str; 3] = ["1994102321", "1994102400", "1994102403"];
pub(super) const START_TEXT: &str = "19941023210000";
pub(super) const END_TEXT: &str = "19941024030000";
pub(super) const STEPS: usize = 24;

/// The genuine file with another analysis time in every message.
fn relabelled(source: &[u8], stamp: &str) -> Vec<u8> {
    let date: i64 = stamp[..8].parse().expect("date");
    let time = stamp[8..].parse::<i64>().expect("hour") * 100;
    let mut file = CodesFile::new_from_memory(source.to_vec(), ProductKind::GRIB).expect("GRIB");
    let mut messages = file.ref_message_iter();
    let folder = tempfile::tempdir().expect("temporary directory");
    let path = folder.path().join("relabelled.grib");
    while let Some(message) = messages.next().expect("message") {
        let mut copy = message.try_clone().expect("copy");
        copy.write_key_unchecked("dataDate", date).expect("date");
        copy.write_key_unchecked("dataTime", time).expect("time");
        copy.write_to_file(&path, true).expect("write");
    }
    fs::read(path).expect("relabelled file")
}

/// Prepared folder with both file classes and its manifest. Returns the receipt.
pub(super) fn stage(folder: &Path) -> Vec<u8> {
    let genuine = fs::read(format!("{GENUINE}.grib")).expect("genuine analysis");
    let digests = fs::read(format!("{GENUINE}.json")).expect("digests");
    let digests: Value = serde_json::from_slice(&digests).expect("digests");
    let accepted = fs::read("fixtures/scale/m1-scale-b-466-v1/preparation.json").expect("receipt");
    let mut receipt: Value = serde_json::from_slice(&accepted).expect("receipt");
    receipt["grid"] = digests["grid"].clone();
    for table in ["hybrid_a_interface_pa", "hybrid_b_interface"] {
        receipt[table] = digests[table].clone();
    }
    receipt["preparation"] = json!({"flex_extract_commit": FLEX_EXTRACT_COMMIT,
        "calc_etadot_sha256": CALC_ETADOT_SHA256});
    receipt["members"] = json!({});
    for (index, stamp) in STAMPS.iter().enumerate() {
        let grib = if index == 0 {
            genuine.clone()
        } else {
            relabelled(&genuine, stamp)
        };
        let member = folder.join("members").join(stamp);
        fs::create_dir_all(&member).expect("member folder");
        fs::write(member.join("complete.grib"), &grib).expect("native file");
        let epoch = digests["valid_time_epoch_seconds"].as_i64().expect("time")
            + i64::try_from(index).unwrap() * ANALYSIS_INTERVAL_SECONDS;
        receipt["members"][stamp] =
            json!({"epoch_s": epoch, "sha256": {"complete.grib": sha256_hex(&grib)}});
        // The independent digest of #540 binds the values of the bundle.
        let preparation: Preparation = serde_json::from_value(receipt.clone()).expect("receipt");
        let declared = native_weather::declaration(&receipt, &preparation, stamp).unwrap();
        let decoded = decode_prepared_analysis(&member.join("complete.grib"), &declared)
            .unwrap_or_else(|error| panic!("{stamp}: {error}"));
        let mut bundle = Vec::new();
        for field in &decoded.snapshot.fields {
            bundle.extend_from_slice(bytemuck::cast_slice(&field.values));
        }
        bundle.extend_from_slice(bytemuck::cast_slice(&decoded.interface_motion.values));
        assert_eq!(sha256_hex(&bundle), digests["member_f32_sha256"], "{stamp}");
        fs::write(member.join("member.f32"), &bundle).expect("bundle");
        let hashes = &mut receipt["members"][stamp]["sha256"];
        hashes["member.f32"] = json!(sha256_hex(&bundle));
        hashes["fort.15"] = json!(decoded.provenance.fort15_sha256);
    }
    let accepted = fs::read(MANIFEST).expect("manifest");
    let mut manifest: Value = serde_json::from_slice(&accepted).expect("manifest");
    for table in ["hybrid_a_interface_pa", "hybrid_b_interface"] {
        manifest[table] = digests[table].clone();
    }
    manifest["grid"] = digests["grid"].clone();
    let entry = |stamp: &&str| {
        let member = &receipt["members"][*stamp];
        json!({"valid_time_epoch_seconds": member["epoch_s"], "sha256": member["sha256"]["complete.grib"],
            "file": format!("members/{stamp}/complete.grib")})
    };
    manifest["analyses"] = STAMPS.iter().map(entry).collect();
    write_manifest(folder, &mut manifest);
    serde_json::to_vec(&receipt).expect("receipt")
}

fn write_manifest(folder: &Path, manifest: &mut Value) {
    manifest["dataset_sha256"] = json!(dataset_sha256(manifest));
    fs::write(folder.join("dataset.json"), manifest.to_string()).expect("manifest");
}

fn workload() -> Workload {
    let bytes = fs::read("fixtures/scale/m1-scale-b-v1.json").expect("workload");
    let mut workload: Workload = serde_json::from_slice(&bytes).expect("workload");
    workload.start = START_TEXT.to_string();
    workload.end = END_TEXT.to_string();
    // Two releases of the registered workload that lie inside this smaller domain.
    let inside = ["ETEX-1000", "ETEX-3000"];
    workload
        .science
        .retain(|release| inside.contains(&release.id.as_str()));
    assert_eq!(workload.science.len(), inside.len());
    workload
}

struct Outcome {
    report: Value,
    records: Vec<WeatherRecord>,
}

async fn simulate(
    ctx: &Arc<GpuContext>,
    receipt: &[u8],
    stage: &Path,
    native: bool,
    output: Output,
    folder: &Path,
) -> Result<Outcome> {
    let workload = workload();
    let preparation: Preparation = serde_json::from_slice(receipt)?;
    let source = if native {
        native_source(receipt, &preparation, stage)?
    } else {
        StageSource::Bundle(BundleSource::new(&preparation, stage)?)
    };
    let epoch = |text: &str| ReleaseTime::parse_utc(text).map(ReleaseTime::unix_seconds);
    let (start, end) = (epoch(&workload.start)?, epoch(&workload.end)?);
    let session = Session {
        workload: &workload,
        preparation: &preparation,
        species: SpeciesConfig::from_file(&workload.species_file)?,
        ctx: Arc::clone(ctx),
    };
    // Mode `science` adopts one bracket for several drivers, as a batch of cohorts does.
    let (mode, counts) = match output {
        Output::Report => ("science", vec![]),
        _ => ("performance", vec![String::new(), "64".to_string()]),
    };
    let mut runs = session.runs(mode, output, &counts).await?;
    let mut weather = WeatherStream::new(Arc::clone(ctx), source, start, end).await?;
    let mut report = integrate(&session, &mut weather, &mut runs, output, folder).await?;
    report["checkpoints"] = json!(runs.iter().map(|run| &run.checkpoints).collect::<Vec<_>>());
    Ok(Outcome {
        report,
        records: weather.records().to_vec(),
    })
}

fn context() -> Arc<GpuContext> {
    Arc::new(pollster::block_on(GpuContext::new()).expect("required WGSL adapter"))
}

/// Equal identities, prepared winds, particles and complete ledgers.
#[test]
fn test_native_weather_equals_bundles_on_the_production_path() {
    let prepared = tempfile::tempdir().expect("stage");
    let receipt = stage(prepared.path());
    let ctx = context();
    for output in [Output::Report, Output::FilesWhenDue] {
        let [bundle, native] = [false, true].map(|native| {
            let folder = tempfile::tempdir().expect("output");
            let run = simulate(
                &ctx,
                &receipt,
                prepared.path(),
                native,
                output,
                folder.path(),
            );
            let outcome = pollster::block_on(run).expect("complete run");
            assert_eq!(
                folder.path().join("particles.bin").is_file(),
                output != Output::Report
            );
            outcome
        });
        assert_eq!(native.records.len(), STAMPS.len(), "each analysis once");
        for (a, b) in bundle.records.iter().zip(&native.records) {
            assert_eq!(a.epoch_s, b.epoch_s);
            assert_eq!(a.snapshot_sha256, b.snapshot_sha256);
            assert_eq!(a.native_motion_sha256, b.native_motion_sha256);
        }
        for part in [
            "prepared_winds",
            "checkpoints",
            "last_checkpoint",
            "mass_ledgers",
        ] {
            assert_eq!(bundle.report[part], native.report[part], "{part}");
        }
        assert_eq!(native.report["steps"].as_array().map(Vec::len), Some(STEPS));
        if output == Output::Report {
            let tracks = native.report["checkpoints"].as_array().expect("tracks");
            assert!(tracks.iter().all(|track| track[0] != track[1]), "no motion");
        }
    }
}

/// A manifest with valid identity that names other weather than the receipt is no input.
#[test]
fn test_native_weather_rejects_manifest_of_another_stage() {
    let prepared = tempfile::tempdir().expect("stage");
    let receipt = stage(prepared.path());
    let path = prepared.path().join("dataset.json");
    let mut manifest: Value =
        serde_json::from_slice(&fs::read(path).expect("manifest")).expect("manifest");
    manifest["analyses"][1]["sha256"] = json!("0".repeat(64));
    write_manifest(prepared.path(), &mut manifest);
    let preparation: Preparation = serde_json::from_slice(&receipt).expect("receipt");
    let error = native_source(&receipt, &preparation, prepared.path())
        .err()
        .expect("other weather");
    assert!(format!("{error:#}").contains("other analyses"), "{error:#}");
}

/// The last file is damaged after the start of the run. No confirmed particle file remains.
#[test]
fn test_native_weather_damaged_file_publishes_no_result() {
    let prepared = tempfile::tempdir().expect("stage");
    let receipt = stage(prepared.path());
    let path = prepared.path().join("members/1994102403/complete.grib");
    let mut bytes = fs::read(&path).expect("native file");
    let middle = bytes.len() / 2;
    bytes[middle] ^= 1;
    fs::write(&path, bytes).expect("damaged file");
    let folder = tempfile::tempdir().expect("output");
    let ctx = context();
    let run = simulate(
        &ctx,
        &receipt,
        prepared.path(),
        true,
        Output::FilesWhenDue,
        folder.path(),
    );
    let error = pollster::block_on(run).err().expect("damaged stage");
    assert!(format!("{error:#}").contains("SHA-256"), "{error:#}");
    assert!(!folder.path().join("particles.bin").exists());
}

/// A cached analysis of either file class needs no file, and both classes prepare the same (#572).
#[test]
fn test_native_weather_and_bundles_share_the_cache_of_the_stream() {
    let ctx = context();
    let epoch = |text| ReleaseTime::parse_utc(text).map(ReleaseTime::unix_seconds);
    let (start, end) = (epoch(START_TEXT).unwrap(), epoch(END_TEXT).unwrap());
    let winds = [false, true].map(|native| {
        let prepared = tempfile::tempdir().expect("stage");
        let receipt = stage(prepared.path());
        let preparation: Preparation = serde_json::from_slice(&receipt).expect("receipt");
        let source = if native {
            native_source(&receipt, &preparation, prepared.path()).expect("native source")
        } else {
            StageSource::Bundle(BundleSource::new(&preparation, prepared.path()).expect("bundles"))
        };
        pollster::block_on(async {
            let stream = WeatherStream::new(Arc::clone(&ctx), source, start, end);
            let mut weather = stream.await.expect("stream");
            let unlimited = WeatherMemory {
                host_bytes: u64::MAX,
                gpu_bytes: u64::MAX,
            };
            weather.set_cache_budget(unlimited).expect("budget");
            let mut passes = Vec::new();
            for _ in 0..2 {
                let mut pass = Vec::new();
                while let Some(bracket) = weather.next_bracket().await.expect("bracket") {
                    for analysis in bracket.analyses() {
                        pass.push(prepared_winds(&ctx, analysis).await.expect("winds"));
                    }
                }
                passes.push(pass);
                weather.restart().expect("released brackets");
                fs::remove_dir_all(prepared.path().join("members")).ok();
            }
            assert!(passes[0] == passes[1], "native {native}: the second pass");
            let total = weather.cache_statistics().total;
            assert_eq!((total.prepared, total.hits), (3, 3), "native {native}");
            passes.swap_remove(0)
        })
    });
    assert!(winds[0] == winds[1], "the file classes differ");
}
