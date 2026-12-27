//! Reader for the manifest of a prepared dataset (#578) as input of the weather stream (#579).
//!
//! `scripts/scale/era5_dataset.py` owns the format `flexpart-gpu.prepared-dataset.v1` and derives
//! requests, times and paths again when it verifies a dataset ([contract](../../../docs/era5-datasets.md#manifest)).
//! This reader checks the identity of the manifest and takes only what the decoder and the stream need.

use super::prepared_dataset::{DeclaredAnalysis, PreparedDatasetError};
use crate::io::prepared_flex_extract::{PreparedAnalysis, Preprocessor, SurfaceFluxes};
use crate::meteorology::HorizontalGrid;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::path::{Component, Path, PathBuf};

const SCHEMA: &str = "flexpart-gpu.prepared-dataset.v1";
/// Keys that the producer leaves out of the identity.
const NOT_IDENTIFIED: [&str; 2] = ["dataset_sha256", "evidence"];

/// Which dataset a run used.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
pub struct DatasetIdentity {
    pub id: String,
    pub dataset_sha256: String,
}

#[derive(Deserialize)]
struct Manifest {
    id: String,
    coverage: Coverage,
    grid: HorizontalGrid,
    hybrid_a_interface_pa: Vec<f64>,
    hybrid_b_interface: Vec<f64>,
    preprocessor: Preprocessor,
    analyses: Vec<Analysis>,
}

#[derive(Deserialize)]
struct Coverage {
    analysis_interval_seconds: i64,
}

#[derive(Deserialize)]
struct Analysis {
    valid_time_epoch_seconds: i64,
    file: PathBuf,
    sha256: String,
}

/// Content of a manifest with the checked identity.
pub(super) struct DeclaredDataset {
    pub(super) identity: DatasetIdentity,
    pub(super) cadence_seconds: i64,
    pub(super) analyses: Vec<DeclaredAnalysis>,
}

/// Read a manifest. Its files lie relative to its own folder and are not opened here.
pub(super) fn read(path: &Path) -> Result<DeclaredDataset, PreparedDatasetError> {
    let invalid = |reason: String| PreparedDatasetError::Manifest {
        path: path.to_path_buf(),
        reason,
    };
    let bytes = std::fs::read(path).map_err(|error| invalid(error.to_string()))?;
    let content: Value =
        serde_json::from_slice(&bytes).map_err(|error| invalid(error.to_string()))?;
    if content["schema"] != SCHEMA {
        return Err(invalid(format!("the schema is not {SCHEMA}")));
    }
    let dataset_sha256 = dataset_sha256(&content);
    if content["dataset_sha256"] != dataset_sha256.as_str() {
        return Err(invalid("dataset_sha256 does not fit the content".into()));
    }
    let surface_fluxes = surface_fluxes(&content).map_err(invalid)?;
    let manifest: Manifest =
        serde_json::from_value(content).map_err(|error| invalid(error.to_string()))?;
    let folder = path.parent().unwrap_or(Path::new(""));
    let mut analyses = Vec::with_capacity(manifest.analyses.len());
    for analysis in manifest.analyses {
        let mut parts = analysis.file.components();
        if !parts.all(|part| matches!(part, Component::Normal(_))) {
            let file = analysis.file.display();
            return Err(invalid(format!("{file} is not inside the dataset")));
        }
        analyses.push(DeclaredAnalysis {
            path: folder.join(&analysis.file),
            declaration: PreparedAnalysis {
                sha256: analysis.sha256,
                preprocessor: manifest.preprocessor.clone(),
                valid_time_epoch_seconds: analysis.valid_time_epoch_seconds,
                grid: manifest.grid.clone(),
                hybrid_a_interface_pa: manifest.hybrid_a_interface_pa.clone(),
                hybrid_b_interface: manifest.hybrid_b_interface.clone(),
                surface_fluxes,
            },
        });
    }
    Ok(DeclaredDataset {
        identity: DatasetIdentity {
            id: manifest.id,
            dataset_sha256,
        },
        cadence_seconds: manifest.coverage.analysis_interval_seconds,
        analyses,
    })
}

/// The surface fluxes that a manifest declares (#623). The preparation proved their equation, so
/// only its exact description admits them as point values.
fn surface_fluxes(manifest: &Value) -> Result<SurfaceFluxes, String> {
    let prepared = json!({
        "og_acc_sl": "LSP/CP/SSHF/EWSS/NSSS/SSR",
        "units": {"146": "W m**-2", "180": "N m**-2", "181": "N m**-2", "176": "W m**-2"},
        "sign": "unchanged from the provider",
        "value": "dapoly of the four hourly means that end 1 h before to 2 h after the analysis",
        "headers": "analysis time with step 0, but the stepType and unit of the provider accumulation"
    });
    match (
        manifest["preparation"].get("surface_fluxes"),
        manifest.get("supplement"),
    ) {
        (None, None) => Ok(SurfaceFluxes::Absent),
        (Some(declared), Some(_)) if *declared == prepared => Ok(SurfaceFluxes::PointValues),
        _ => Err("unknown preparation of the surface fluxes".into()),
    }
}

/// Identity of a manifest: SHA-256 of its canonical JSON without the identity itself and `evidence`.
///
/// The canonical form is the one of `canonical_sha256` in `scripts/scale/era5_dataset.py`.
#[must_use]
pub fn dataset_sha256(manifest: &Value) -> String {
    let mut content = manifest.clone();
    if let Some(entries) = content.as_object_mut() {
        entries.retain(|key, _| !NOT_IDENTIFIED.contains(&key.as_str()));
    }
    let mut text = String::new();
    write_canonical(&content, &mut text);
    format!("{:x}", Sha256::digest(text))
}

/// JSON as Python writes it with sorted keys, without spaces and in ASCII.
fn write_canonical(value: &Value, text: &mut String) {
    match value {
        Value::Object(entries) => {
            let mut entries: Vec<_> = entries.iter().collect();
            entries.sort_by_key(|(key, _)| *key);
            text.push('{');
            for (index, (key, value)) in entries.into_iter().enumerate() {
                if index > 0 {
                    text.push(',');
                }
                write_string(key, text);
                text.push(':');
                write_canonical(value, text);
            }
            text.push('}');
        }
        Value::Array(values) => {
            text.push('[');
            for (index, value) in values.iter().enumerate() {
                if index > 0 {
                    text.push(',');
                }
                write_canonical(value, text);
            }
            text.push(']');
        }
        Value::String(string) => write_string(string, text),
        Value::Number(number) => match number.as_f64().filter(|_| number.is_f64()) {
            Some(float) => text.push_str(&python_float(float)),
            None => text.push_str(&number.to_string()),
        },
        Value::Bool(_) | Value::Null => text.push_str(&value.to_string()),
    }
}

fn write_string(string: &str, text: &mut String) {
    for character in Value::from(string).to_string().chars() {
        if character <= '~' {
            text.push(character);
        } else {
            for unit in character.encode_utf16(&mut [0; 2]) {
                text.push_str(&format!("\\u{unit:04x}"));
            }
        }
    }
}

/// `repr` of a Python float: the shortest digits, with an exponent below 1e-4 and from 1e16.
///
/// If a value lies exactly between two shortest forms, Python takes the even last digit and
/// `Display` does not. Hybrid coefficients from GRIB (32 bits) have such values. The second
/// format rounds the exact value to the same number of digits, half to even.
fn python_float(value: f64) -> String {
    let shortest = format!("{value:e}");
    let significand = shortest.split('e').next().unwrap_or(&shortest);
    let decimals = significand
        .split_once('.')
        .map_or(0, |(_, part)| part.len());
    let scientific = format!("{value:.decimals$e}");
    let (digits, exponent) = scientific.split_once('e').unwrap_or((&scientific, "0"));
    let exponent: i32 = exponent.parse().unwrap_or(0);
    if (-4..16).contains(&exponent) {
        let places = i32::try_from(decimals).unwrap_or(i32::MAX) - exponent;
        return format!("{value:.*}", usize::try_from(places).unwrap_or(0).max(1));
    }
    let sign = if exponent < 0 { '-' } else { '+' };
    format!("{digits}e{sign}{:02}", exponent.abs())
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    /// Expected text from `json.dumps(value, sort_keys=True, separators=(",", ":"))` of Python 3.12.
    #[test]
    fn test_dataset_manifest_canonical_json_matches_python() {
        let value = json!({"c": [643.339_904_785_156_25, 823.967_834_472_656_25], "b": [0.0, -0.0, 0.25, -10.0, 0.0001, 0.00001, 3.819_999_960_796_849_3e-8,
            1e15, 1e16, 1.5e22, 1e100, 10_800], "a": {"z": null, "é\"\n\u{7f}😀": true}});
        let mut text = String::new();
        write_canonical(&value, &mut text);
        assert_eq!(
            text,
            "{\"a\":{\"z\":null,\"\\u00e9\\\"\\n\\u007f\\ud83d\\ude00\":true},\
             \"b\":[0.0,-0.0,0.25,-10.0,0.0001,1e-05,3.8199999607968493e-08,\
             1000000000000000.0,1e+16,1.5e+22,1e+100,10800],\
             \"c\":[643.3399047851562,823.9678344726562]}"
        );
    }
}
