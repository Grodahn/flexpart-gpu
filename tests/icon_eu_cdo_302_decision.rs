//! Regression lock for the #302 external CDO qualification of native ICON-EU.
//!
//! The decision qualifies a pinned external CDO nearest-neighbour profile that
//! maps DWD's native ICON-EU grid 62 to the regular 0.0625 degree grid of the
//! withdrawn lat-lon export, and records which earlier ICON-EU evidence carries
//! over. This test does not decode GRIB2 or NetCDF, run CDO or download data.
//! It fails closed when the decision drifts from its pinned hash, loses an
//! artifact binding, leaves a carry-over issue without a verdict, admits an
//! operator other than nearest neighbour, or when the target grid no longer
//! equals the canonical #230 regional grid.
//! Reproduction and evidence: docs/research/icon-eu-cdo-regridding-302.md.

use flexpart_gpu::meteorology::HorizontalGrid;
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::collections::BTreeSet;

const DECISION_PATH: &str = "fixtures/meteorology/icon-eu-cdo-302-v1/decision.json";
const MATRIX_PATH: &str = "fixtures/meteorology/icon-eu-cdo-302-v1/field-operator-matrix.json";
const PROVIDER_230_PATH: &str = "fixtures/meteorology/icon-eu-audit-v1/provider-contract.json";
/// Pinned SHA-256 of the canonical LF decision; update deliberately.
const DECISION_SHA256: &str = "4eaa7e8af2349606d2b4a0f774263a82867418128181c2d26998fcb7f25c83db";
const CARRY_OVER_ISSUES: [u64; 11] = [230, 231, 232, 233, 234, 235, 240, 242, 243, 244, 303];
const VERDICTS: [&str; 3] = ["CARRIES_OVER", "REQUIRES_RE_EVIDENCE", "SUPERSEDED"];
const STILL_OPEN: [u64; 5] = [240, 243, 303, 32, 12];

fn read_canonical(path: &str) -> String {
    std::fs::read_to_string(path)
        .unwrap_or_else(|error| panic!("{path}: {error}"))
        .replace("\r\n", "\n")
}

fn canonical_sha256(path: &str) -> String {
    format!("{:x}", Sha256::digest(read_canonical(path).as_bytes()))
}

fn parse(path: &str) -> Value {
    serde_json::from_str(&read_canonical(path)).unwrap_or_else(|error| panic!("{path}: {error}"))
}

fn text<'a>(value: &'a Value, key: &str) -> &'a str {
    value[key]
        .as_str()
        .unwrap_or_else(|| panic!("missing string `{key}` in {value}"))
}

#[test]
fn test_icon_eu_cdo_302_decision_is_pinned_and_bound() {
    assert_eq!(canonical_sha256(DECISION_PATH), DECISION_SHA256);
    let decision = parse(DECISION_PATH);
    assert_eq!(decision["issue"], 302);
    let bindings = decision["bindings"].as_object().expect("bindings");
    assert!(bindings.contains_key(MATRIX_PATH));
    for (path, digest) in bindings {
        assert_eq!(
            &canonical_sha256(path),
            digest.as_str().expect("hash"),
            "{path}"
        );
    }
}

#[test]
fn test_icon_eu_cdo_302_carry_over_is_complete() {
    let decision = parse(DECISION_PATH);
    let rows = decision["carry_over"].as_array().expect("carry_over");
    let issues: BTreeSet<u64> = rows
        .iter()
        .map(|row| row["issue"].as_u64().expect("issue"))
        .collect();
    assert_eq!(issues, CARRY_OVER_ISSUES.into_iter().collect());
    assert_eq!(rows.len(), CARRY_OVER_ISSUES.len());
    for row in rows {
        assert!(VERDICTS.contains(&text(row, "verdict")), "{row}");
    }
    let open: BTreeSet<u64> = decision["remain_open"]
        .as_array()
        .expect("remain_open")
        .iter()
        .map(|issue| issue.as_u64().expect("issue"))
        .collect();
    assert!(STILL_OPEN.iter().all(|issue| open.contains(issue)));
    assert_eq!(decision["closes"], serde_json::json!([302]));
}

#[test]
fn test_icon_eu_cdo_302_admits_only_nearest_neighbour() {
    let matrix = parse(MATRIX_PATH);
    let operators = matrix["operators"].as_object().expect("operators");
    let admitted: Vec<&String> = operators
        .iter()
        .filter(|(_, operator)| operator["status"] == "ADMITTED")
        .map(|(name, _)| name)
        .collect();
    assert_eq!(admitted, vec!["nn"]);
    for class in matrix["classes"].as_array().expect("classes") {
        if let Some(operator) = class["operator"].as_str() {
            assert_eq!(operator, "nn", "{class}");
        }
    }
}

#[test]
fn test_icon_eu_cdo_302_target_is_the_230_canonical_grid() {
    let decision = parse(DECISION_PATH);
    let provider = parse(PROVIDER_230_PATH);
    let target: HorizontalGrid =
        serde_json::from_value(decision["target_grid"]["canonical_horizontal_grid"].clone())
            .expect("target grid");
    let legacy: HorizontalGrid =
        serde_json::from_value(provider["grid"]["canonical_horizontal_grid"].clone())
            .expect("#230 grid");
    assert_eq!(target, legacy);
    assert!(!target.is_periodic_x());
}
