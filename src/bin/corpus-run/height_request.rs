//! Observation heights that the particles of an earlier run made necessary (#151).
//!
//! `scripts/corpus/trajectory_heights.py` writes the request from one run of this program. The heights are
//! additions: the registered ones are sampled in every case. A request counts only for the same case, dataset,
//! realization, executable, revision and adapter, and the receipt keeps it apart from the registration.
//! Form: `schemas/height-request-v1.schema.json`. This program does not derive heights; the selector of the
//! #52 gate does.

use super::text_sha256;
use anyhow::{ensure, Context, Result};
use serde_json::{json, Value};
use std::{fs, path::Path};

const SCHEMA: &str = "flexpart-gpu.height-request.v1";
/// Most heights that a request may add. Each one costs a query of the observer in every step. Both programs store 38
/// heights in the registered cases. With release, highest particle and all midpoints the selector can require 155
/// heights, so a longer request is an error of its maker.
const MAX_ADDED_HEIGHTS: usize = 256;
const PROCEDURE: &str = "fixtures/corpus/trajectory-heights-151-v1/registration.json";

/// A request whose form is checked. It has no effect before [`Self::admit`].
pub(super) struct HeightRequest {
    document: Value,
    sha256: String,
    required_agl_m: Vec<f32>,
    additional_agl_m: Vec<f32>,
}

/// Increasing heights \[m AGL\] that are binary32 numbers.
#[allow(clippy::cast_possible_truncation)] // a number that changes is refused
fn heights(document: &Value, name: &str) -> Result<Vec<f32>> {
    let values: Vec<f64> = serde_json::from_value(document[name].clone())
        .with_context(|| format!("{name} of the height request"))?;
    let heights: Vec<f32> = values.iter().map(|z| *z as f32).collect();
    let is_exact = values
        .iter()
        .zip(&heights)
        .all(|(z, height)| height.is_finite() && *z >= 0.0 && f64::from(*height) == *z);
    ensure!(
        is_exact && heights.windows(2).all(|pair| pair[0] < pair[1]),
        "{name} of the height request are no increasing binary32 heights"
    );
    Ok(heights)
}

impl HeightRequest {
    /// Read a request of the present procedure.
    pub(super) fn read(path: &Path) -> Result<Self> {
        let text = fs::read_to_string(path).with_context(|| path.display().to_string())?;
        let document: Value =
            serde_json::from_str(&text).with_context(|| path.display().to_string())?;
        ensure!(
            document["schema"] == SCHEMA,
            "{} is no height request",
            path.display()
        );
        let procedure = Path::new(env!("CARGO_MANIFEST_DIR")).join(PROCEDURE);
        let procedure = fs::read_to_string(&procedure).context(PROCEDURE)?;
        ensure!(
            document["procedure_registration_sha256"] == text_sha256(&procedure),
            "the height request belongs to another registration of the procedure"
        );
        let additional_agl_m = heights(&document, "additional_heights_m")?;
        ensure!(
            additional_agl_m.len() <= MAX_ADDED_HEIGHTS,
            "the height request adds {} heights, more than {MAX_ADDED_HEIGHTS}",
            additional_agl_m.len()
        );
        Ok(Self {
            required_agl_m: heights(&document, "required_heights_m")?,
            additional_agl_m,
            sha256: text_sha256(&text),
            document,
        })
    }

    /// All heights of the run, if the request was made for a run with exactly this `identity`.
    ///
    /// # Errors
    /// Another value of an entry of `identity`, an addition that is registered or that no check requires, and
    /// a required height that would stay without a sample.
    pub(super) fn admit(
        &self,
        identity: &[(&str, Value)],
        registered_agl_m: &[f32],
    ) -> Result<Vec<f32>> {
        for (name, value) in identity {
            ensure!(
                self.document[*name] == *value,
                "the height request was made for another {name}: {}, this run has {value}",
                self.document[*name]
            );
        }
        for height in &self.additional_agl_m {
            ensure!(
                !registered_agl_m.contains(height) && self.required_agl_m.contains(height),
                "the height request adds {height} m, which is registered or not required"
            );
        }
        let mut all = [registered_agl_m, &self.additional_agl_m].concat();
        all.sort_by(f32::total_cmp);
        if let Some(height) = self.required_agl_m.iter().find(|z| !all.contains(z)) {
            anyhow::bail!("the height request does not add the required height {height} m");
        }
        Ok(all)
    }

    /// Entry of the receipt, apart from the registered heights.
    pub(super) fn receipt(&self) -> Value {
        let heights: Vec<f64> = self
            .additional_agl_m
            .iter()
            .copied()
            .map(f64::from)
            .collect();
        json!({"sha256": self.sha256, "additional_heights_m": heights})
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const REGISTERED: [f32; 3] = [0.0, 50.0, 100.0];

    fn request(change: impl Fn(&mut Value)) -> Result<HeightRequest> {
        let procedure = Path::new(env!("CARGO_MANIFEST_DIR")).join(PROCEDURE);
        let procedure = fs::read_to_string(procedure).expect("registration");
        let mut document = json!({"schema": SCHEMA, "procedure_registration_sha256": text_sha256(&procedure),
            "seed_index": 0, "execution": {"revision": "a"},
            "required_heights_m": [0.0, 50.0, 62.5, 75.0], "additional_heights_m": [62.5, 75.0]});
        change(&mut document);
        let folder = tempfile::tempdir().expect("folder");
        let path = folder.path().join("request.json");
        fs::write(&path, document.to_string()).expect("request");
        HeightRequest::read(&path)
    }

    fn identity() -> Vec<(&'static str, Value)> {
        vec![
            ("seed_index", json!(0)),
            ("execution", json!({"revision": "a"})),
        ]
    }

    fn refusal(change: impl Fn(&mut Value)) -> String {
        let outcome = request(change).and_then(|r| r.admit(&identity(), &REGISTERED));
        format!("{:#}", outcome.expect_err("refused"))
    }

    #[test]
    fn test_request_adds_to_the_registered_heights() {
        let request = request(|_| ()).expect("request");
        let all = request.admit(&identity(), &REGISTERED).expect("admitted");
        assert_eq!(all, [0.0, 50.0, 62.5, 75.0, 100.0]);
        let receipt = request.receipt();
        assert_eq!(receipt["additional_heights_m"], json!([62.5, 75.0]));
        assert_eq!(receipt["sha256"], request.sha256);
    }

    #[test]
    fn test_request_has_a_largest_number_of_additions() {
        let with = |count: u16| {
            let added: Vec<f32> = (0..count).map(|index| 200.0 + f32::from(index)).collect();
            request(|document| {
                document["additional_heights_m"] = json!(added);
                document["required_heights_m"] = json!(added);
            })
        };
        let largest = with(256).expect("request");
        let all = largest.admit(&identity(), &REGISTERED).expect("admitted");
        assert_eq!(all.len(), REGISTERED.len() + MAX_ADDED_HEIGHTS);
        let error = with(257).err().expect("refused").to_string();
        assert!(error.contains("adds 257 heights, more than 256"), "{error}");
    }

    #[test]
    fn test_request_of_another_run_or_with_other_heights_is_refused() {
        let set = |name: &'static str, value: Value| move |d: &mut Value| d[name] = value.clone();
        for (change, reason) in [
            (set("schema", json!("registration")), "no height request"),
            (
                set("procedure_registration_sha256", json!("0")),
                "another registration",
            ),
            (set("seed_index", json!(1)), "another seed_index"),
            (
                set("execution", json!({"revision": "b"})),
                "another execution",
            ),
            (
                set("additional_heights_m", json!([75.0])),
                "required height 62.5",
            ),
            (
                set("additional_heights_m", json!([50.0, 62.5, 75.0])),
                "adds 50",
            ),
            (
                set("additional_heights_m", json!([62.5, 75.0, 80.0])),
                "adds 80",
            ),
            (
                set("additional_heights_m", json!([75.0, 62.5])),
                "no increasing",
            ),
            (
                set("additional_heights_m", json!([62.5, 75.1])),
                "binary32 heights",
            ),
            (
                set("additional_heights_m", Value::Null),
                "additional_heights_m",
            ),
            (set("required_heights_m", json!([-1.0])), "binary32 heights"),
        ] {
            let error = refusal(change);
            assert!(error.contains(reason), "{reason}: {error}");
        }
    }
}
