//! Admission audit of a complete prepared dataset (#813). Host only.
//!
//! `audit` prepares every analysis with [`DatasetAdmission`], the host preparation of a run, and goes on
//! after a rejected one. It leaves exactly one of two reports, written last:
//!
//! * `admission.json`, `ADMITTED`: every analysis was accepted. This is the receipt.
//! * `rejection.json`, `REJECTED`: at least one was not. The process returns an error.
//!
//! If a part of the work is missing there is no report. The receipt is valid for this dataset and this
//! program only, so `scripts/scale/dataset_admission.py` compares both before a run.
//!
//! `ecCodes` decodes one file at a time in a process, so the work is split over processes. Each of them
//! holds one analysis at a time.

use super::{dataset_run::publish, host_memory, sha256_hex, USAGE};
use anyhow::{ensure, Context, Result};
use flexpart_gpu::{
    meteorology::{vertical::GeometryWorkers, SchemaIdentity},
    simulation::weather::{AnalysisAdmission, DatasetAdmission, FieldRange},
};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{
    collections::{btree_map::Entry, BTreeMap, BTreeSet},
    ffi::c_long,
    fs,
    path::Path,
    process::{Child, Command},
    time::Instant,
};

const SCHEMA: &str = "flexpart-gpu.dataset-admission.v1";
/// More processes than this need more memory than they save time.
const MAX_PROCESSES: usize = 16;

/// What one process has done. All parts of a receipt must have the same identities.
#[derive(Serialize, Deserialize)]
struct Part {
    dataset_sha256: String,
    executable_sha256: String,
    eccodes_api_version: c_long,
    analyses: Vec<AnalysisAdmission>,
    /// Peak resident memory of the process after each of its analyses [bytes].
    peak_resident_bytes: Vec<u64>,
}

fn executable_sha256() -> Result<String> {
    Ok(sha256_hex(&fs::read(std::env::current_exe()?)?))
}

fn eccodes_api_version() -> c_long {
    // SAFETY: the function takes no arguments and returns the library version by value.
    unsafe { eccodes_sys::codes_get_api_version() }
}

/// Admit the analyses `part`, `part + parts`, ... and write them to the new `file`.
pub(super) fn audit_part(
    dataset: &Path,
    file: &Path,
    (part, parts): (usize, usize),
    workers: GeometryWorkers,
) -> Result<()> {
    ensure!(part < parts, "{USAGE}");
    let mut admission = DatasetAdmission::open(dataset, workers)?;
    let mut result = Part {
        dataset_sha256: admission.identity().dataset_sha256.clone(),
        executable_sha256: executable_sha256()?,
        eccodes_api_version: eccodes_api_version(),
        analyses: Vec::new(),
        peak_resident_bytes: Vec::new(),
    };
    for index in (part..admission.declared().len()).step_by(parts) {
        let analysis = admission.admit(index);
        eprintln!(
            "analysis {index} at {} s: {}",
            analysis.valid_time_epoch_seconds,
            analysis.error.as_deref().unwrap_or("admitted")
        );
        result.analyses.push(analysis);
        result
            .peak_resident_bytes
            .push(host_memory::peak_resident_bytes()?);
    }
    publish(file, &serde_json::to_value(result)?)
}

/// The processes of one audit. None of them outlives it.
struct Processes(Vec<Child>);

impl Drop for Processes {
    fn drop(&mut self) {
        for child in &mut self.0 {
            // A child that has ended needs neither. There is no way to report another failure here.
            let _ = child.kill();
            let _ = child.wait();
        }
    }
}

/// Audit the complete dataset with `processes` processes and write the report into the new `folder`.
pub(super) fn audit(
    dataset: &Path,
    folder: &Path,
    processes: usize,
    workers: GeometryWorkers,
) -> Result<()> {
    let start = Instant::now();
    let declared = DatasetAdmission::open(dataset, workers)?;
    let (identity, declared) = (declared.identity().clone(), declared.declared());
    ensure!(
        (1..=MAX_PROCESSES.min(declared.len())).contains(&processes),
        "an audit has 1 to {MAX_PROCESSES} processes and at most one for each analysis"
    );
    fs::create_dir(folder).with_context(|| folder.display().to_string())?;
    let program = std::env::current_exe()?;
    let file = |part: usize| folder.join(format!("part-{part}.json"));
    let mut children = Processes(Vec::new());
    for part in 0..processes {
        let child = Command::new(&program)
            .args(["--geometry-workers", &workers.count().to_string()])
            .arg("audit-part")
            .args([dataset, &file(part)])
            .args([part.to_string(), processes.to_string()])
            .spawn()?;
        children.0.push(child);
    }
    for (part, child) in children.0.iter_mut().enumerate() {
        let status = child.wait()?;
        ensure!(
            status.success(),
            "part {part} of the audit failed: {status}"
        );
    }
    let mut parts = Vec::new();
    for part in 0..processes {
        let bytes = fs::read(file(part)).with_context(|| format!("part {part}"))?;
        parts.push(serde_json::from_slice::<Part>(&bytes)?);
    }
    let program = Program {
        dataset_sha256: &identity.dataset_sha256,
        executable_sha256: &executable_sha256()?,
        eccodes_api_version: eccodes_api_version(),
    };
    let memory: Vec<_> = parts.iter().map(memory).collect();
    let analyses = complete(parts, &program, &declared)?;
    let mut report = report(&analyses);
    let rejected = analyses.iter().filter(|a| !a.admitted()).count();
    report["schema"] = json!(SCHEMA);
    report["state"] = json!(if rejected == 0 {
        "ADMITTED"
    } else {
        "REJECTED"
    });
    report["dataset"] = json!(identity);
    report["program"] = json!({"executable_sha256": program.executable_sha256,
        "crate_version": env!("CARGO_PKG_VERSION"),
        "eccodes_api_version": program.eccodes_api_version, "canonical_schema": SchemaIdentity::v1()});
    report["measurement"] = json!({"processes": processes, "geometry_workers": workers.count(),
        "seconds": start.elapsed().as_secs(), "memory": memory});
    let name = if rejected == 0 {
        "admission.json"
    } else {
        "rejection.json"
    };
    publish(&folder.join(name), &report)?;
    ensure!(
        rejected == 0,
        "{rejected} of {} analyses are rejected, see {name}",
        analyses.len()
    );
    println!("ADMITTED: {} analyses", analyses.len());
    Ok(())
}

fn memory(part: &Part) -> Value {
    let peaks = &part.peak_resident_bytes;
    json!({"analyses": peaks.len(), "peak_resident_bytes_after_three": peaks.get(2),
        "peak_resident_bytes": peaks.last()})
}

/// What every part must have been made with and from.
struct Program<'a> {
    dataset_sha256: &'a str,
    executable_sha256: &'a str,
    eccodes_api_version: c_long,
}

/// Join the parts. Every declared analysis must be there once, and nothing else.
fn complete(
    parts: Vec<Part>,
    program: &Program,
    declared: &[(i64, String)],
) -> Result<Vec<AnalysisAdmission>> {
    let mut analyses = BTreeMap::new();
    for part in parts {
        ensure!(
            part.dataset_sha256 == program.dataset_sha256
                && part.executable_sha256 == program.executable_sha256
                && part.eccodes_api_version == program.eccodes_api_version,
            "the parts of the audit have different datasets or programs"
        );
        for analysis in part.analyses {
            match analyses.entry(analysis.index) {
                Entry::Vacant(entry) => entry.insert(analysis),
                Entry::Occupied(_) => anyhow::bail!("analysis {} is there twice", analysis.index),
            };
        }
    }
    for (index, (epoch, sha256)) in declared.iter().enumerate() {
        ensure!(
            analyses
                .get(&index)
                .is_some_and(|found| found.valid_time_epoch_seconds == *epoch
                    && found.file_sha256 == *sha256),
            "the audit has no result for analysis {index} at {epoch} s"
        );
    }
    ensure!(
        analyses.len() == declared.len(),
        "the audit has results that the dataset does not declare"
    );
    Ok(analyses.into_values().collect())
}

fn report(analyses: &[AnalysisAdmission]) -> Value {
    let decoders: BTreeSet<_> = analyses
        .iter()
        .filter_map(|a| a.decoder_id.as_deref())
        .collect();
    let sum = |part: fn(&AnalysisAdmission) -> Option<usize>| -> Option<usize> {
        analyses.iter().map(part).sum()
    };
    let humidity: Vec<_> = analyses
        .iter()
        .filter_map(|a| Some((a, a.negative_humidity.as_ref()?)))
        .filter(|(_, humidity)| humidity.zeroed_cells > 0)
        .map(|(a, humidity)| {
            json!({"valid_time_epoch_seconds": a.valid_time_epoch_seconds, "changed": humidity})
        })
        .collect();
    json!({
        "decoder_ids": decoders,
        "claims": {
            "files": "every file has its declared digest",
            "values": "every value of every canonical field is in its domain, after the listed normalizations",
            "admission": "the decoder and the host preparation of a run accept every analysis",
            "not_checked": "upload, kernels and derived fields on the device; surface precipitation is verified but not decoded"
        },
        "analysis_count": analyses.len(),
        "rejected_count": analyses.iter().filter(|a| !a.admitted()).count(),
        "violation_count": analyses.iter().map(|a| a.violation_count).sum::<usize>(),
        "normalizations": {
            "negative_humidity_cells": sum(|a| a.negative_humidity.as_ref().map(|h| h.zeroed_cells)),
            "negative_humidity": humidity,
            "clipped_solar_radiation_cells": sum(|a| a.clipped_solar_radiation_cells),
            "unfilled_zero_stress_cells": sum(|a| a.unfilled_zero_stress_cells)
        },
        "fields": ranges(analyses),
        "analyses": analyses.iter().map(|a| json!({
            "valid_time_epoch_seconds": a.valid_time_epoch_seconds, "file_sha256": a.file_sha256,
            "snapshot_sha256": a.snapshot_sha256})).collect::<Vec<_>>(),
        "rejected": analyses.iter().filter(|a| !a.admitted()).map(|a| json!({
            "valid_time_epoch_seconds": a.valid_time_epoch_seconds, "file_sha256": a.file_sha256,
            "error": a.error, "violation_count": a.violation_count, "violations": a.violations
        })).collect::<Vec<_>>(),
    })
}

/// Count and extrema of each field over all analyses, with their times and places.
fn ranges(analyses: &[AnalysisAdmission]) -> Value {
    let mut fields: BTreeMap<_, (FieldRange, i64, i64)> = BTreeMap::new();
    for analysis in analyses {
        let epoch = analysis.valid_time_epoch_seconds;
        for range in &analysis.fields {
            match fields.entry(range.field) {
                Entry::Vacant(entry) => {
                    entry.insert((*range, epoch, epoch));
                }
                Entry::Occupied(mut entry) => {
                    let (total, minimum_epoch, maximum_epoch) = entry.get_mut();
                    total.values += range.values;
                    if range.minimum.value < total.minimum.value {
                        (total.minimum, *minimum_epoch) = (range.minimum, epoch);
                    }
                    if range.maximum.value > total.maximum.value {
                        (total.maximum, *maximum_epoch) = (range.maximum, epoch);
                    }
                }
            }
        }
    }
    let entry = |(range, minimum_epoch, maximum_epoch): (FieldRange, i64, i64)| {
        json!({"field": range.field, "values": range.values,
            "minimum": range.minimum, "minimum_epoch_seconds": minimum_epoch,
            "maximum": range.maximum, "maximum_epoch_seconds": maximum_epoch})
    };
    fields.into_values().map(entry).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    const DATASET: &str = "d";
    const EXECUTABLE: &str = "e";

    fn declared() -> Vec<(i64, String)> {
        (0..3)
            .map(|index| (index * 10_800, format!("file-{index}")))
            .collect()
    }

    fn part(indices: &[usize]) -> Part {
        let analysis = |&index: &usize| {
            let (epoch, sha256) = declared().swap_remove(index);
            serde_json::from_value(json!({"index": index, "valid_time_epoch_seconds": epoch,
                "file_sha256": sha256, "snapshot_sha256": "s", "error": null, "decoder_id": "v",
                "negative_humidity": null, "clipped_solar_radiation_cells": null,
                "unfilled_zero_stress_cells": null, "fields": [], "violation_count": 0,
                "violations": []}))
            .expect("analysis")
        };
        Part {
            dataset_sha256: DATASET.into(),
            executable_sha256: EXECUTABLE.into(),
            eccodes_api_version: 1,
            analyses: indices.iter().map(analysis).collect(),
            peak_resident_bytes: vec![1; indices.len()],
        }
    }

    fn join(parts: Vec<Part>) -> Result<Vec<AnalysisAdmission>> {
        let program = Program {
            dataset_sha256: DATASET,
            executable_sha256: EXECUTABLE,
            eccodes_api_version: 1,
        };
        complete(parts, &program, &declared())
    }

    #[test]
    fn test_dataset_audit_parts_join_in_the_order_of_time() {
        let analyses = join(vec![part(&[0, 2]), part(&[1])]).expect("complete audit");
        let found: Vec<_> = analyses.iter().map(|a| a.index).collect();
        assert_eq!(found, [0, 1, 2]);
    }

    #[test]
    fn test_dataset_audit_incomplete_or_foreign_parts_are_rejected() {
        assert!(join(vec![part(&[0, 2])]).is_err(), "missing part");
        assert!(join(vec![part(&[0, 1, 2]), part(&[1])]).is_err(), "twice");
        for change in [
            |part: &mut Part| part.dataset_sha256.push('x'),
            |part: &mut Part| part.executable_sha256.push('x'),
            |part: &mut Part| part.eccodes_api_version += 1,
            |part: &mut Part| part.analyses[0].file_sha256.push('x'),
            |part: &mut Part| part.analyses[0].valid_time_epoch_seconds += 1,
            |part: &mut Part| part.analyses[0].index = 3,
        ] {
            let mut foreign = part(&[1]);
            change(&mut foreign);
            assert!(join(vec![part(&[0, 2]), foreign]).is_err());
        }
    }
}
