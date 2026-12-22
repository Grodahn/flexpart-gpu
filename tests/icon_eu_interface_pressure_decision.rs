//! Regression lock for the #242 ICON-EU interface-pressure decision.
//!
//! The decision states, per interface class (surface, interior, top), whether
//! DWD ICON-EU regular-lat-lon fields can supply half-level pressure to the
//! FLEXPART 11.1-derived consumers. This test downloads and decodes nothing.
//! It fails closed when the decision, its evidence or the pinned #231 source
//! columns drift apart, when a verdict, reference or consumer classification
//! is lost, and it re-derives the decisive numbers offline from the seven
//! retained #231 columns with the ICON `diag_pres` relations
//! (`mo_nh_diagnose_pres_temp.f90:272-305`, icon-2024.10-public).
//! Research level only: no FLEXPART oracle consumes ICON input.
//! Reproduction: docs/research/icon-eu-interface-pressure-242.md.

use std::collections::{BTreeMap, BTreeSet};

use serde_json::Value;
use sha2::{Digest, Sha256};

const DECISION_PATH: &str = "fixtures/meteorology/icon-eu-interface-pressure-242-v1/decision.json";
const EVIDENCE_PATH: &str = "fixtures/meteorology/icon-eu-interface-pressure-242-v1/evidence.json";
const SOURCE_PATH: &str = "fixtures/meteorology/icon-eu-vertical-231-v1/decoded-evidence.json";
const SOURCE_DECISION_PATH: &str = "fixtures/meteorology/icon-eu-vertical-231-v1/decision.json";
/// Retired FLEXPART 11.1 pin the sealed decision was made against.
const DECISION_FLEXPART_COMMIT: &str = "c70586c2b7f5258850705325881c61f557ea9bd8";
/// Pinned SHA-256 of the canonical LF decision artifact; update deliberately.
const DECISION_SHA256: &str = "6b879516dcc2ffe499deab5c160be3ea2e98cc9953f63f95cec3b52d8bca24cc";
const HALF_LEVELS: usize = 75;
const FULL_LEVELS: usize = 74;
const COLUMNS: usize = 7;
/// ICON icon-2024.10-public `mo_physical_constants.f90:96,108,121`.
const ICON_GRAV: f64 = 9.80665;
const ICON_RD: f64 = 287.04;
const ICON_RV: f64 = 461.51;
/// FLEXPART 11.1 `conv_mod.f90:125-126`.
const CONVECTION_TOP_PA: f64 = 5000.0;
/// Offline recomputation of double-precision derived evidence; allows libm and
/// `serde_json` float parsing differences, not a scientific tolerance.
const RECOMPUTE_ABS_TOL: f64 = 1.0e-6;
const RECOMPUTE_REL_TOL: f64 = 1.0e-10;
const VERDICTS: [&str; 3] = [
    "SUPPORTED_AS_IS",
    "SUPPORTED_WITH_PROVEN_TRANSFORMATION",
    "UNSUPPORTED",
];
const CONSUMER_CATEGORIES: [&str; 3] = [
    "NATIVE_INTERFACE_PRESSURE_REQUIRED",
    "FLEXPART_DEFINED_APPROXIMATION",
    "NO_INTERFACE_PRESSURE_FOR_ICON",
];

fn read_canonical(path: &str) -> String {
    std::fs::read_to_string(path)
        .unwrap_or_else(|error| panic!("{path}: {error}"))
        .replace("\r\n", "\n")
}

fn sha256_hex(text: &str) -> String {
    format!("{:x}", Sha256::digest(text.as_bytes()))
}

fn parse(path: &str) -> Value {
    serde_json::from_str(&read_canonical(path)).unwrap_or_else(|error| panic!("{path}: {error}"))
}

fn number(value: &Value, context: &str) -> f64 {
    value
        .as_f64()
        .unwrap_or_else(|| panic!("{context}: expected a number, got {value}"))
}

fn numbers(value: &Value, context: &str) -> Vec<f64> {
    value
        .as_array()
        .unwrap_or_else(|| panic!("{context}: expected an array"))
        .iter()
        .map(|item| number(item, context))
        .collect()
}

fn assert_recomputed(actual: f64, expected: f64, context: &str) {
    let tolerance = RECOMPUTE_ABS_TOL.max(RECOMPUTE_REL_TOL * expected.abs());
    assert!(
        (actual - expected).abs() <= tolerance,
        "{context}: recomputed {actual} != evidence {expected}"
    );
}

/// One retained #231 column, top-down (index 0 = model top).
struct Column {
    rule: String,
    hhl: Vec<f64>,
    pressure: Vec<f64>,
    temperature: Vec<f64>,
    qv: Vec<f64>,
    ps: f64,
}

impl Column {
    fn from_json(value: &Value) -> Self {
        let rule = value["rule"].as_str().expect("column rule").to_owned();
        let column = Self {
            hhl: numbers(&value["hhl_m"], &rule),
            pressure: numbers(&value["p_pa"], &rule),
            temperature: numbers(&value["t_k"], &rule),
            qv: numbers(&value["qv_kg_kg"], &rule),
            ps: number(&value["ps_pa"], &rule),
            rule,
        };
        assert_eq!(column.hhl.len(), HALF_LEVELS, "{}", column.rule);
        assert_eq!(column.pressure.len(), FULL_LEVELS, "{}", column.rule);
        column
    }

    fn thickness(&self, k: usize) -> f64 {
        self.hhl[k] - self.hhl[k + 1]
    }

    /// ICON `tempv` without condensate loading (QR/QS/QG are not published).
    fn virtual_temperature(&self, k: usize) -> f64 {
        self.temperature[k] * (1.0 + (ICON_RV / ICON_RD - 1.0) * self.qv[k])
    }

    /// `ln(P(k) / p_upper_interface(k))` under ICON `diag_pres`.
    fn half_layer(&self, k: usize) -> f64 {
        ICON_GRAV * self.thickness(k) / (2.0 * ICON_RD * self.virtual_temperature(k))
    }

    fn estimate_from_below(&self, half: usize) -> f64 {
        self.pressure[half] * (-self.half_layer(half)).exp()
    }

    fn estimate_from_above(&self, half: usize) -> f64 {
        self.pressure[half - 1] * self.half_layer(half - 1).exp()
    }

    fn integrated_from_ps(&self) -> Vec<f64> {
        let mut interfaces = vec![0.0; HALF_LEVELS];
        interfaces[FULL_LEVELS] = self.ps;
        for k in (0..FULL_LEVELS).rev() {
            interfaces[k] = interfaces[k + 1] * (-2.0 * self.half_layer(k)).exp();
        }
        interfaces
    }

    fn geometric_inverse_from_ps(&self) -> Vec<f64> {
        let mut interfaces = vec![0.0; HALF_LEVELS];
        interfaces[FULL_LEVELS] = self.ps;
        for k in (0..FULL_LEVELS).rev() {
            interfaces[k] = self.pressure[k] * self.pressure[k] / interfaces[k + 1];
        }
        interfaces
    }
}

/// GRIB2 packing step 2^E * 10^-D per (variable, level); constant fields are exact.
fn packing_steps(source: &Value) -> BTreeMap<(String, i64), f64> {
    let mut steps = BTreeMap::new();
    for message in source["messages"].as_array().expect("messages") {
        let packing = &message["packing"];
        let bits = packing["bits_per_value"].as_i64().expect("bits_per_value");
        let binary = packing["binary_scale_factor"]
            .as_i64()
            .expect("binary scale");
        let decimal = packing["decimal_scale_factor"]
            .as_i64()
            .expect("decimal scale");
        let step = if bits == 0 {
            0.0
        } else {
            2f64.powi(i32::try_from(binary).expect("binary scale fits"))
                * 10f64.powi(-i32::try_from(decimal).expect("decimal scale fits"))
        };
        let level = message["level"].as_i64().unwrap_or(0);
        let variable = message["variable"].as_str().expect("variable").to_owned();
        steps.insert((variable, level), step);
    }
    steps
}

fn step(steps: &BTreeMap<(String, i64), f64>, variable: &str, level: usize) -> f64 {
    let level = i64::try_from(level).expect("level fits");
    *steps
        .get(&(variable.to_owned(), level))
        .unwrap_or_else(|| panic!("missing packing step for {variable} level {level}"))
}

/// First-order GRIB2 quantisation bound of ln(interface estimate) for layer k.
fn half_layer_ln_bound(column: &Column, steps: &BTreeMap<(String, i64), f64>, k: usize) -> f64 {
    let level = k + 1;
    let factor = column.half_layer(k);
    let tv = column.virtual_temperature(k);
    let d_tv = (1.0 + (ICON_RV / ICON_RD - 1.0) * column.qv[k]) * step(steps, "T", level) / 2.0
        + column.temperature[k] * (ICON_RV / ICON_RD - 1.0) * step(steps, "QV", level) / 2.0;
    let d_dz = f64::midpoint(step(steps, "HHL", level), step(steps, "HHL", level + 1));
    step(steps, "P", level) / 2.0 / column.pressure[k]
        + factor * d_tv / tv
        + factor * d_dz / column.thickness(k)
}

fn source_columns() -> (Vec<Column>, BTreeMap<(String, i64), f64>) {
    let source = parse(SOURCE_PATH);
    let columns: Vec<Column> = source["columns"]
        .as_array()
        .expect("columns")
        .iter()
        .map(Column::from_json)
        .collect();
    assert_eq!(columns.len(), COLUMNS);
    (columns, packing_steps(&source))
}

#[test]
fn test_icon_eu_interface_pressure_artifacts_are_pinned() {
    let decision_text = read_canonical(DECISION_PATH);
    assert_eq!(
        sha256_hex(&decision_text),
        DECISION_SHA256,
        "decision artifact changed; review and update the pin deliberately"
    );
    let decision = parse(DECISION_PATH);
    assert_eq!(decision["issue"], 242);
    assert_eq!(decision["version"], 1);
    assert_eq!(decision["status"], "DECIDED");
    assert_eq!(
        decision["evidence"]["sha256_lf"].as_str(),
        Some(sha256_hex(&read_canonical(EVIDENCE_PATH)).as_str())
    );
    let source_hash = sha256_hex(&read_canonical(SOURCE_PATH));
    assert_eq!(
        decision["source_evidence"]["sha256_lf"].as_str(),
        Some(source_hash.as_str())
    );
    let source_decision = parse(SOURCE_DECISION_PATH);
    assert_eq!(
        source_decision["evidence"]["decoded_evidence"]["sha256_lf"].as_str(),
        Some(source_hash.as_str()),
        "#242 must consume exactly the columns pinned by the #231 decision"
    );
    let evidence = parse(EVIDENCE_PATH);
    assert_eq!(
        evidence["source"]["sha256_lf"].as_str(),
        Some(source_hash.as_str())
    );
    assert_eq!(
        decision["normative_references"]["flexpart"]["pinned_commit"],
        DECISION_FLEXPART_COMMIT
    );
}

#[test]
fn test_icon_eu_interface_pressure_verdicts_and_references() {
    let decision = parse(DECISION_PATH);
    let verdicts: BTreeMap<&str, &str> = decision["decisions"]
        .as_array()
        .expect("decisions")
        .iter()
        .map(|entry| {
            let verdict = entry["verdict"].as_str().expect("verdict");
            assert!(VERDICTS.contains(&verdict), "unknown verdict {verdict}");
            (entry["interface_class"].as_str().expect("class"), verdict)
        })
        .collect();
    let expected = BTreeMap::from([
        ("interior", "UNSUPPORTED"),
        ("surface", "SUPPORTED_AS_IS"),
        ("top", "UNSUPPORTED"),
    ]);
    assert_eq!(verdicts, expected);
    for entry in decision["decisions"].as_array().expect("decisions") {
        let class = entry["interface_class"].as_str().expect("class");
        if entry["verdict"] == "UNSUPPORTED" {
            assert!(
                entry["reasons"].as_array().is_some_and(|r| !r.is_empty()),
                "{class}: an UNSUPPORTED verdict needs reasons"
            );
        } else {
            assert!(entry["reference"]
                .as_str()
                .is_some_and(|r| r.contains("pres_ifc")));
        }
    }

    let icon = &decision["normative_references"]["icon"];
    assert_eq!(icon["pinned_commit"].as_str().map(str::len), Some(40));
    let sources = icon["sources"].as_array().expect("icon sources");
    assert!(sources
        .iter()
        .any(|source| source["routine"] == "diag_pres"));
    for source in sources {
        let digest = source["sha256"].as_str().expect("icon source sha256");
        assert!(digest.len() == 64 && digest.chars().all(|c| c.is_ascii_hexdigit()));
    }
    let absent = decision["normative_references"]["provider_listing"]["absent"]
        .as_array()
        .expect("absent provider fields");
    assert!(absent
        .iter()
        .any(|field| field.as_str().is_some_and(|f| f.starts_with("pres_ifc"))));

    let consumers = decision["consumers"].as_array().expect("consumers");
    let mut categories = BTreeSet::new();
    for consumer in consumers {
        let category = consumer["category"].as_str().expect("category");
        assert!(CONSUMER_CATEGORIES.contains(&category), "{category}");
        categories.insert(category);
        if category == "NATIVE_INTERFACE_PRESSURE_REQUIRED" {
            let status = consumer["icon_status"].as_str().expect("icon_status");
            assert!(
                status.starts_with("BLOCKED") || status == "SURFACE_ONLY",
                "{status}"
            );
        }
        if category == "FLEXPART_DEFINED_APPROXIMATION" {
            assert_eq!(consumer["icon_status"], "NOT_ADMITTED");
        }
    }
    assert_eq!(categories.len(), CONSUMER_CATEGORIES.len());
    let required = decision["required_provider_data"]
        .as_array()
        .expect("required data");
    assert!(required[0]["field"]
        .as_str()
        .is_some_and(|f| f.starts_with("pres_ifc")));
    assert_eq!(required[0]["publicly_available"], false);
}

#[test]
fn test_icon_eu_interface_pressure_identity_rederived_offline() {
    let (columns, steps) = source_columns();
    let evidence = parse(EVIDENCE_PATH);
    let decision = parse(DECISION_PATH);
    let mut samples = 0usize;
    let mut within = 0usize;
    let mut flat_samples = 0usize;
    let mut flat_within = 0usize;
    let mut max_abs_residual = 0f64;
    let mut positive_beyond = 0usize;
    for (column, record) in columns
        .iter()
        .zip(evidence["columns"].as_array().expect("columns"))
    {
        assert_eq!(record["rule"].as_str(), Some(column.rule.as_str()));
        let rows = record["diag_pres_identity"]["interior"]
            .as_array()
            .expect("identity rows");
        assert_eq!(rows.len(), FULL_LEVELS - 1);
        for (row, half) in rows.iter().zip(1..FULL_LEVELS) {
            let residual = column.estimate_from_above(half) - column.estimate_from_below(half);
            let residual_ln =
                column.estimate_from_above(half).ln() - column.estimate_from_below(half).ln();
            let bound = half_layer_ln_bound(column, &steps, half - 1)
                + half_layer_ln_bound(column, &steps, half);
            let inside = residual_ln.abs() <= bound;
            assert_recomputed(
                residual,
                number(&row["residual_pa"], &column.rule),
                &column.rule,
            );
            assert_eq!(
                row["within_packing_bound"].as_bool(),
                Some(inside),
                "{}",
                column.rule
            );
            samples += 1;
            within += usize::from(inside);
            // Omitted condensate makes Tv too warm and can only give residual < 0.
            positive_beyond += usize::from(!inside && residual_ln > 0.0);
            if half < 13 {
                flat_samples += 1;
                flat_within += usize::from(inside);
            }
            max_abs_residual = max_abs_residual.max(residual.abs());
        }
        let surface = column.estimate_from_above(FULL_LEVELS) - column.ps;
        assert_recomputed(
            surface,
            number(
                &record["diag_pres_identity"]["surface"]["estimate_minus_ps_pa"],
                &column.rule,
            ),
            &column.rule,
        );
    }
    let findings = &decision["key_findings"];
    assert_eq!(
        findings["identity_interior_samples"].as_u64(),
        Some(samples as u64)
    );
    assert_eq!(
        findings["identity_interior_within_packing_bound"].as_u64(),
        Some(within as u64)
    );
    assert_eq!(
        findings["identity_flat_upper_samples"].as_u64(),
        Some(flat_samples as u64)
    );
    assert_eq!(
        findings["identity_flat_upper_within_packing_bound"].as_u64(),
        Some(flat_within as u64)
    );
    assert_eq!(
        findings["identity_beyond_bound_positive_not_condensate"].as_u64(),
        Some(positive_beyond as u64)
    );
    assert!(
        within < samples,
        "an all-consistent sample would contradict the UNSUPPORTED verdict"
    );
    assert!(
        positive_beyond > 0,
        "a positive excess is required to exclude condensate alone"
    );
    assert!(
        (number(
            &findings["identity_interior_max_abs_residual_pa"],
            "finding"
        ) - max_abs_residual)
            .abs()
            < 0.05
    );
}

#[test]
fn test_icon_eu_interface_pressure_candidates_rederived_offline() {
    let (columns, _) = source_columns();
    let evidence = parse(EVIDENCE_PATH);
    let decision = parse(DECISION_PATH);
    let findings = &decision["key_findings"];
    let mut envelope_max = 0f64;
    let mut top_envelope_max = 0f64;
    let mut arithmetic_lowest_max = 0f64;
    for (column, record) in columns
        .iter()
        .zip(evidence["columns"].as_array().expect("columns"))
    {
        let candidates = &record["candidates_pa"];
        let integrated = column.integrated_from_ps();
        let inverse = column.geometric_inverse_from_ps();
        for half in 0..HALF_LEVELS {
            assert_recomputed(
                integrated[half],
                number(
                    &candidates["icon_integration_from_ps_tv_from_t_qv"][half],
                    "integrated",
                ),
                &column.rule,
            );
            assert_recomputed(
                inverse[half],
                number(
                    &candidates["icon_geometric_mean_inverse_from_ps"][half],
                    "inverse",
                ),
                &column.rule,
            );
            assert!(integrated[half] > 0.0 && inverse[half] > 0.0);
        }
        for half in 0..FULL_LEVELS {
            let mut icon = vec![
                integrated[half],
                inverse[half],
                column.estimate_from_below(half),
            ];
            if half > 0 {
                icon.push(column.estimate_from_above(half));
            }
            let low = icon.iter().copied().fold(f64::INFINITY, f64::min);
            let high = icon.iter().copied().fold(f64::NEG_INFINITY, f64::max);
            envelope_max = envelope_max.max(high - low);
            if half == 0 {
                // log-p-linear extrapolation also defines the top; it lies inside 4.35 Pa.
                top_envelope_max = top_envelope_max.max(high - low);
            }
        }
        // Lowest layer: arithmetic mean of P(73), P(74) as upper bound, PS below.
        let lowest = FULL_LEVELS - 1;
        let arithmetic = f64::midpoint(column.pressure[lowest - 1], column.pressure[lowest]);
        let icon_dp = column.ps - column.estimate_from_below(lowest);
        arithmetic_lowest_max = arithmetic_lowest_max.max((column.ps - arithmetic) / icon_dp - 1.0);
        let top_read = convection_reads_top(column);
        assert!(
            !top_read,
            "{}: convection analogue reads half level 1",
            column.rule
        );
        assert_eq!(
            record["convection_requirement"]["top_interface_1_read"].as_bool(),
            Some(top_read)
        );
    }
    assert!(
        (number(&findings["icon_relation_envelope_max_pa"], "envelope") - envelope_max).abs()
            < 0.05
    );
    assert!(top_envelope_max <= number(&findings["top_interface_envelope_max_pa"], "top"));
    assert!(
        (number(
            &findings["arithmetic_mean_lowest_layer_thickness_relative_max"],
            "arith"
        ) - arithmetic_lowest_max)
            .abs()
            < 5.0e-4
    );
    assert_eq!(findings["convection_reads_top_interface"], false);
}

/// FLEXPART `set_conv_top` analogue (conv_mod.f90:116-133): the highest interface
/// read is the upper interface of real level m*+1, where m* is the first level
/// (bottom-up) below 50 hPa.
fn convection_reads_top(column: &Column) -> bool {
    let first_below = column
        .pressure
        .iter()
        .rev()
        .position(|&pressure| pressure < CONVECTION_TOP_PA)
        .expect("a level below 50 hPa")
        + 1;
    FULL_LEVELS.saturating_sub(first_below + 1) == 0
}
