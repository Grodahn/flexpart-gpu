//! Regression lock for the #211 GRIB2 convective-precipitation units decision.
//!
//! The decision artifact records why the pinned FLEXPART 11.1 GRIB2 CP divisor
//! of 1000 is correct for `flex_extract` 7.1.2 output converted by ecCodes 2.24.2,
//! and which GRIB2 classes #32 must reject. This test does not rerun the
//! original producer or reader; it fails closed when the committed decision,
//! its decoded evidence, the pinned references or the #71 tolerance policy
//! drift apart, and it re-checks the decoded producer/reader rows offline.
//! Reproduction: docs/research/grib2-cp-units-211.md.
//!
//! The v2 decision (#334) re-executes the same producer files through the
//! unmodified FLEXPART 11.2 reader. Its lock tests below keep the 11.2 verdicts
//! derived from the v2 evidence and keep the historical 11.1 decision intact.
//! Reproduction: docs/research/grib2-cp-units-11.2-334.md.
//!
//! The #346 admission decision rejects `fe712-grib2-eccodes-2.24.2` for every
//! 11.2-bound run and comparison. Its lock binds the v2 decision and evidence by
//! SHA-256, re-derives the cited rows, and fails closed through mutation-based
//! negative controls. Note: docs/research/grib2-cp-units-admission-11.2-346.md.

use flexpart_gpu::meteorology::temporal::{DEFAULT_ABS_TOL, DEFAULT_REL_TOL};
use serde_json::Value;
use sha2::{Digest, Sha256};

const DECISION_PATH: &str = "fixtures/accumulation/grib2-cp-units-v1.json";
const EVIDENCE_PATH: &str = "fixtures/accumulation/grib2-cp-units-evidence-v1.json";
/// Pinned SHA-256 of the canonical LF decision artifact; update deliberately.
const DECISION_SHA256: &str = "127be2dec076d3354805c661e31c4d4f63a938dcb0f94ecbbe917fce7c6e6251";
/// Evidence conversion of the accepted GRIB2 class (ecCodes 2.24.2 producer).
const ACCEPTED_GRIB2_CONVERSION: &str = "GRIB2";
/// Evidence conversion of the ecCodes 2.50.0 producer variant.
const VARIANT_CONVERSION: &str = "prepared-grib2-eccodes-2.50.0";
/// ecCodes 2.24.2 `unitsFactor` of the paramId 143 GRIB2 concept, which the
/// pinned reader divisor (`windfields_mod.f90:2147`) compensates.
const ECCODES_CP_UNITS_FACTOR: f64 = 1000.0;
/// Relative parse error bound, in units of `f64::EPSILON`, of `serde_json`'s
/// default float parser, which is not guaranteed to round correctly.
const SERDE_PARSE_ULPS: f64 = 1.0;
/// `gridcheck_ecmwf` stop when no precipitation message is recognised.
const READER_STOP_LOCATION: &str = "windfields_mod.f90:760";

const DECISION_V2_PATH: &str = "fixtures/accumulation/grib2-cp-units-v2.json";
const EVIDENCE_V2_PATH: &str = "fixtures/accumulation/grib2-cp-units-evidence-v2.json";
/// Pinned SHA-256 of the canonical LF 11.2 decision artifact; update deliberately.
const DECISION_V2_SHA256: &str = "68b11288a83922d63876be857902660ee1c4a37f4a1e515bccc25925225984ea";
/// Follow-up issue that owns the #32 admission of the blocked 11.2 GRIB2 class.
const FOLLOW_UP_ISSUE_11_2: &str = "#346";
/// 11.2 stop when a precipitation field is missing (`check_precip_fields`).
const READER_STOP_MESSAGE_11_2: &str = "precipitation fields missing in wind field file";

/// (class id, 11.1 verdict, 11.2 verdict, 11.2 admission) of the v2 decision.
const EXPECTED_CLASSES_11_2: [(&str, &str, &str, &str); 7] = [
    (
        "fe712-grib1",
        "CORRECT_AS_PREPARED",
        "CORRECT_AS_PREPARED",
        "ACCEPT",
    ),
    (
        "fe712-grib2-eccodes-2.24.2",
        "CORRECT_AS_PREPARED",
        "INCORRECT_AS_PREPARED",
        "BLOCKED",
    ),
    (
        "fe712-grib2-eccodes-2.50.0-reader-eccodes-2.24.2",
        "UNRESOLVED",
        "UNRESOLVED",
        "REJECT",
    ),
    (
        "fe712-grib2-eccodes-ge-2.31-reader-eccodes-ge-2.31",
        "UNRESOLVED",
        "UNRESOLVED",
        "REJECT",
    ),
    (
        "fe712-grib2-eccodes-2.25-to-2.30",
        "UNRESOLVED",
        "UNRESOLVED",
        "REJECT",
    ),
    (
        "non-flex-extract-grib2",
        "UNRESOLVED",
        "UNRESOLVED",
        "REJECT",
    ),
    (
        "fe712-grib2-rrint1-numpf3",
        "UNRESOLVED",
        "UNRESOLVED",
        "REJECT",
    ),
];

const EXPECTED_CLASSES: [(&str, &str); 7] = [
    ("fe712-grib1", "CORRECT_AS_PREPARED"),
    ("fe712-grib2-eccodes-2.24.2", "CORRECT_AS_PREPARED"),
    (
        "fe712-grib2-eccodes-2.50.0-reader-eccodes-2.24.2",
        "UNRESOLVED",
    ),
    (
        "fe712-grib2-eccodes-ge-2.31-reader-eccodes-ge-2.31",
        "UNRESOLVED",
    ),
    ("fe712-grib2-eccodes-2.25-to-2.30", "UNRESOLVED"),
    ("non-flex-extract-grib2", "UNRESOLVED"),
    ("fe712-grib2-rrint1-numpf3", "UNRESOLVED"),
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

fn within_policy(candidate: f64, oracle: f64) -> bool {
    (candidate - oracle).abs() <= DEFAULT_ABS_TOL + DEFAULT_REL_TOL * oracle.abs()
}

/// Asserts an exactly representable decoded value, such as a zero rate or an
/// unchanged LSP value, without a tolerance.
#[allow(clippy::float_cmp)]
fn assert_exact(actual: f64, expected: f64, what: &str) {
    assert_eq!(actual, expected, "{what}");
}

fn number(value: &Value, key: &str) -> f64 {
    value[key]
        .as_f64()
        .unwrap_or_else(|| panic!("missing number {key}"))
}

fn integer(value: &Value, key: &str) -> i64 {
    value[key]
        .as_i64()
        .unwrap_or_else(|| panic!("missing integer {key}"))
}

fn pinned_commit(manifest: &str) -> String {
    parse(manifest)["pinned_commit"]
        .as_str()
        .expect("manifest pinned_commit")
        .to_owned()
}

fn conversion<'a>(evidence: &'a Value, label: &str) -> &'a Value {
    let found = &evidence["conversions"][label];
    assert!(found.is_object(), "missing evidence conversion {label}");
    found
}

fn rows<'a>(evidence: &'a Value, label: &str, field: &str) -> Vec<&'a Value> {
    let selected: Vec<&Value> = conversion(evidence, label)["rows"]
        .as_array()
        .expect("rows")
        .iter()
        .filter(|row| row["field"] == field)
        .collect();
    assert!(!selected.is_empty(), "{label}: no {field} rows");
    selected
}

fn cases<'a>(evidence: &'a Value, label: &str) -> Vec<&'a Value> {
    conversion(evidence, label)["cases"]
        .as_object()
        .expect("cases")
        .values()
        .collect()
}

/// Rebuilds the decoded value from the simple-packing integer and scale keys,
/// `(R + X * 2^E) / 10^D`. Positive powers keep the scaling exact; `powi`
/// with a negative exponent is not correctly rounded.
fn unpacked(packed: i64, metadata: &Value) -> f64 {
    let binary = i32::try_from(integer(metadata, "binaryScaleFactor")).expect("binary scale");
    let decimal = i32::try_from(integer(metadata, "decimalScaleFactor")).expect("decimal scale");
    #[allow(clippy::cast_precision_loss)]
    let packed = packed as f64;
    let scaled = if binary < 0 {
        packed / 2f64.powi(-binary)
    } else {
        packed * 2f64.powi(binary)
    };
    let reference_plus_scaled = number(metadata, "referenceValue") + scaled;
    if decimal < 0 {
        reference_plus_scaled * 10f64.powi(-decimal)
    } else {
        reference_plus_scaled / 10f64.powi(decimal)
    }
}

#[test]
fn test_grib2_cp_units_decision_digest_is_pinned() {
    assert_eq!(
        sha256_hex(&read_canonical(DECISION_PATH)),
        DECISION_SHA256,
        "decision artifact changed; review and update DECISION_SHA256 deliberately"
    );
}

#[test]
fn test_grib2_cp_units_evidence_digest_matches_decision() {
    let decision = parse(DECISION_PATH);
    assert_eq!(decision["evidence"], EVIDENCE_PATH);
    assert_eq!(
        decision["evidence_sha256"]
            .as_str()
            .expect("evidence_sha256"),
        sha256_hex(&read_canonical(EVIDENCE_PATH))
    );
}

#[test]
fn test_grib2_cp_units_pins_match_reference_manifests() {
    let decision = parse(DECISION_PATH);
    let evidence = parse(EVIDENCE_PATH);
    let flexpart = pinned_commit("reference/flexpart-11.1.json");
    let flex_extract = pinned_commit("reference/flex-extract.json");
    assert_eq!(
        decision["normative_references"]["flexpart"]["pinned_commit"],
        flexpart.as_str()
    );
    assert_eq!(
        decision["normative_references"]["flex_extract"]["pinned_commit"],
        flex_extract.as_str()
    );
    assert_eq!(
        evidence["producer"]["flex_extract"]["pinned_commit"],
        flex_extract.as_str()
    );
    for checkout in evidence["reader_checkout"]
        .as_array()
        .expect("reader_checkout")
    {
        assert_eq!(
            checkout[0],
            flexpart.as_str(),
            "reader checkout before/after"
        );
    }
    assert_eq!(evidence["producer"]["runtime"]["eccodes"], "2.24.2");
}

#[test]
fn test_grib2_cp_units_tolerance_matches_71_policy() {
    let evidence = parse(EVIDENCE_PATH);
    let policy = &evidence["tolerance_policy"];
    assert_exact(
        number(policy, "absolute"),
        DEFAULT_ABS_TOL,
        "absolute tolerance",
    );
    assert_exact(
        number(policy, "relative"),
        DEFAULT_REL_TOL,
        "relative tolerance",
    );
}

#[test]
fn test_grib2_cp_units_input_classes_are_enumerated() {
    let decision = parse(DECISION_PATH);
    let classes = decision["input_classes"].as_array().expect("input_classes");
    let found: Vec<(&str, &str)> = classes
        .iter()
        .map(|class| {
            (
                class["id"].as_str().expect("class id"),
                class["verdict"].as_str().expect("class verdict"),
            )
        })
        .collect();
    assert_eq!(found, EXPECTED_CLASSES);
    let accepted = decision["handoff_32"]["accepted_provider_identities"]
        .as_array()
        .expect("accepted identities");
    let correct = EXPECTED_CLASSES
        .iter()
        .filter(|(_, verdict)| *verdict == "CORRECT_AS_PREPARED");
    assert_eq!(accepted.len(), correct.clone().count());
    for ((id, _), identity) in correct.zip(accepted) {
        assert!(identity.as_str().expect("identity").starts_with(id));
    }
}

#[test]
fn test_grib2_cp_units_accepted_message_identity() {
    let decision = parse(DECISION_PATH);
    let evidence = parse(EVIDENCE_PATH);
    let required = &decision["handoff_32"]["required_grib2_keys"];
    for case in cases(&evidence, ACCEPTED_GRIB2_CONVERSION) {
        assert_eq!(case["reader_grib2_outcome"], "STORED");
        for (param, field) in [("143", "cp"), ("142", "lsp")] {
            let metadata = &case["grib2_metadata"][param];
            for key in [
                "discipline",
                "parameterCategory",
                "parameterNumber",
                "productDefinitionTemplateNumber",
                "typeOfStatisticalProcessing",
                "typeOfFirstFixedSurface",
                "stepRange",
            ] {
                assert_eq!(metadata[key], required[field][key], "{field} {key}");
            }
            assert_eq!(
                metadata["paramId"],
                required[field]["paramId_decoded_by_ecCodes_2.24.2"]
            );
            assert_eq!(
                integer(metadata, "decimalScaleFactor"),
                0,
                "{field} decimal scale"
            );
        }
        assert_eq!(case["grib2_metadata"]["143"]["units"], "kg m**-2");
        assert_eq!(case["grib2_metadata"]["142"]["units"], "m");
        let diagnostics = case["reader_grib2_log_diagnostics"].to_string();
        assert!(
            diagnostics.contains("parId 3063 is6 143"),
            "reader saw CP as 3063"
        );
    }
}

#[test]
fn test_grib2_cp_units_divisor_compensates_eccodes_scaling() {
    let evidence = parse(EVIDENCE_PATH);
    let cp = rows(&evidence, ACCEPTED_GRIB2_CONVERSION, "cp");
    let mut zero = 0;
    let mut scaled = 0;
    for row in &cp {
        let declared = number(row, "declared_mm_per_h");
        let stored = number(row, "reader_grib2_mm_per_h");
        if row["zero"].as_bool().expect("zero flag") {
            zero += 1;
            assert_exact(number(row, "grib2_decoded"), 0.0, "zero CP decoded");
            assert_exact(stored, 0.0, "zero CP stored");
            continue;
        }
        assert!(within_policy(
            number(row, "grib2_decoded"),
            ECCODES_CP_UNITS_FACTOR * declared
        ));
        assert!(within_policy(stored, declared), "GRIB2 CP stored in mm/h");
        assert!(within_policy(stored, number(row, "reader_grib1_mm_per_h")));
        if row.get("grib2_decoded_power_of_1000").is_some() {
            scaled += 1;
            assert_eq!(integer(row, "grib2_decoded_power_of_1000"), 1);
            assert_eq!(integer(row, "reader_grib2_power_of_1000"), 0);
        }
    }
    assert!(
        zero > 0 && scaled > 0,
        "zero and factor-exposing CP rows required"
    );
}

#[test]
fn test_grib2_cp_units_lsp_control_is_unscaled() {
    let evidence = parse(EVIDENCE_PATH);
    let lsp = rows(&evidence, ACCEPTED_GRIB2_CONVERSION, "lsp");
    assert!(lsp.iter().any(|row| number(row, "declared_mm_per_h") > 0.0));
    for row in lsp {
        assert_exact(
            number(row, "grib2_decoded"),
            number(row, "grib1_decoded"),
            "LSP GRIB2 decode",
        );
        assert_exact(
            number(row, "reader_grib2_mm_per_h"),
            number(row, "reader_grib1_mm_per_h"),
            "LSP reader store",
        );
        assert!(within_policy(
            number(row, "reader_grib1_mm_per_h"),
            number(row, "declared_mm_per_h")
        ));
    }
}

#[test]
fn test_grib2_cp_units_packed_integers_rebuild_decoded_values() {
    let evidence = parse(EVIDENCE_PATH);
    for case in cases(&evidence, ACCEPTED_GRIB2_CONVERSION) {
        let stamp = case["member_stamp"].as_str().expect("stamp");
        for (param, field) in [("143", "cp"), ("142", "lsp")] {
            for row in rows(&evidence, ACCEPTED_GRIB2_CONVERSION, field) {
                if !row["case"].as_str().expect("case").ends_with(stamp) {
                    continue;
                }
                for (edition, prefix) in [("grib1_metadata", "grib1"), ("grib2_metadata", "grib2")]
                {
                    let packed = integer(row, &format!("{prefix}_packed"));
                    let rebuilt = unpacked(packed, &case[edition][param]);
                    let decoded = number(row, &format!("{prefix}_decoded"));
                    // The trace already proved exact equality; this allows only the
                    // one-ulp error of serde_json's default (not correctly rounded) parser.
                    assert!(
                        (rebuilt - decoded).abs()
                            <= SERDE_PARSE_ULPS * f64::EPSILON * decoded.abs(),
                        "simple-packing reconstruction: {rebuilt} vs {decoded}"
                    );
                }
            }
        }
    }
}

#[test]
fn test_grib2_cp_units_newer_eccodes_is_rejected_by_reader() {
    let evidence = parse(EVIDENCE_PATH);
    let variant = conversion(&evidence, VARIANT_CONVERSION);
    assert_eq!(variant["producer_eccodes"], "2.50.0");
    assert_eq!(variant["reader_outcome"], "STOP");
    assert!(variant["rows"].as_array().expect("rows").is_empty());
    for case in cases(&evidence, VARIANT_CONVERSION) {
        assert_eq!(integer(case, "reader_grib2_exit_status"), 1);
        assert!(case["reader_grib2_log_diagnostics"]
            .to_string()
            .contains(READER_STOP_LOCATION));
        for (param, number_expected) in [("143", 195), ("142", 196)] {
            let metadata = &case["grib2_metadata"][param];
            assert_eq!(integer(metadata, "discipline"), 0);
            assert_eq!(integer(metadata, "parameterCategory"), 1);
            assert_eq!(integer(metadata, "parameterNumber"), number_expected);
            assert_eq!(metadata["units"], "m");
        }
    }
}

#[test]
fn test_grib2_cp_units_11_2_decision_digest_is_pinned() {
    assert_eq!(
        sha256_hex(&read_canonical(DECISION_V2_PATH)),
        DECISION_V2_SHA256,
        "11.2 decision artifact changed; review and update DECISION_V2_SHA256 deliberately"
    );
}

#[test]
fn test_grib2_cp_units_11_2_decision_binds_evidence_and_history() {
    let decision = parse(DECISION_V2_PATH);
    assert_eq!(
        decision["schema"],
        "flexpart-gpu/grib2-cp-units-decision/v2"
    );
    assert_eq!(decision["issue"], 334);
    assert_eq!(decision["evidence"], EVIDENCE_V2_PATH);
    assert_eq!(
        decision["evidence_sha256"]
            .as_str()
            .expect("evidence_sha256"),
        sha256_hex(&read_canonical(EVIDENCE_V2_PATH))
    );
    assert_eq!(decision["historical_decision"]["path"], DECISION_PATH);
    assert_eq!(
        decision["historical_decision"]["sha256"], DECISION_SHA256,
        "the 11.1 decision must stay unchanged"
    );
}

#[test]
fn test_grib2_cp_units_11_2_pins_match_reference_manifests() {
    let decision = parse(DECISION_V2_PATH);
    let evidence = parse(EVIDENCE_V2_PATH);
    let flexpart = pinned_commit("reference/flexpart-11.2.json");
    assert_ne!(flexpart, pinned_commit("reference/flexpart-11.1.json"));
    assert_eq!(
        decision["normative_references"]["flexpart"]["manifest"],
        "reference/flexpart-11.2.json"
    );
    assert_eq!(
        decision["normative_references"]["flexpart"]["pinned_commit"],
        flexpart.as_str()
    );
    assert_eq!(
        decision["normative_references"]["flex_extract"]["pinned_commit"],
        pinned_commit("reference/flex-extract.json").as_str()
    );
    for checkout in evidence["reader_checkout"]
        .as_array()
        .expect("reader_checkout")
    {
        assert_eq!(
            checkout[0],
            flexpart.as_str(),
            "reader checkout before/after"
        );
    }
    assert_eq!(evidence["producer"]["runtime"]["eccodes"], "2.24.2");
}

#[test]
fn test_grib2_cp_units_11_2_classes_and_admissions_are_enumerated() {
    let decision = parse(DECISION_V2_PATH);
    let classes = decision["input_classes"].as_array().expect("input_classes");
    let found: Vec<(&str, &str, &str, &str)> = classes
        .iter()
        .map(|class| {
            (
                class["id"].as_str().expect("class id"),
                class["verdict_11_1"].as_str().expect("11.1 verdict"),
                class["verdict"].as_str().expect("11.2 verdict"),
                class["admission_11_2"].as_str().expect("11.2 admission"),
            )
        })
        .collect();
    assert_eq!(found, EXPECTED_CLASSES_11_2);
    let historical: Vec<(&str, &str)> = found.iter().map(|class| (class.0, class.1)).collect();
    assert_eq!(
        historical, EXPECTED_CLASSES,
        "11.1 verdicts are carried over"
    );
    for class in classes {
        if class["admission_11_2"] == "BLOCKED" {
            assert_eq!(class["blocked_by"], FOLLOW_UP_ISSUE_11_2);
        }
    }
    let handoff = &decision["handoff_32_11_2"];
    let accepted = handoff["accepted_provider_identities"]
        .as_array()
        .expect("accepted identities");
    assert_eq!(
        accepted.len(),
        1,
        "only the GRIB1 class is admitted for 11.2"
    );
    assert!(accepted[0]
        .as_str()
        .expect("identity")
        .starts_with("fe712-grib1 "));
    assert_eq!(
        handoff["blocked_provider_identities"]["fe712-grib2-eccodes-2.24.2"],
        FOLLOW_UP_ISSUE_11_2
    );
    assert!(handoff["fail_closed_rejections"]
        .as_array()
        .expect("rejections")
        .iter()
        .any(|rejection| rejection == "grib2_cp_class_blocked_for_flexpart_11_2"));
}

#[test]
fn test_grib2_cp_units_11_2_reader_stores_eccodes_scaled_cp() {
    let evidence = parse(EVIDENCE_V2_PATH);
    let cp = rows(&evidence, ACCEPTED_GRIB2_CONVERSION, "cp");
    let mut zero = 0;
    let mut scaled = 0;
    for row in &cp {
        let declared = number(row, "declared_mm_per_h");
        let stored = number(row, "reader_grib2_mm_per_h");
        if row["zero"].as_bool().expect("zero flag") {
            zero += 1;
            assert_exact(stored, 0.0, "zero CP stored");
            continue;
        }
        assert!(
            within_policy(stored, ECCODES_CP_UNITS_FACTOR * declared),
            "11.2 stores GRIB2 CP at 1000 x mm/h"
        );
        assert!(
            within_policy(number(row, "reader_grib1_mm_per_h"), declared),
            "11.2 GRIB1 CP stays in mm/h"
        );
        assert!(
            !within_policy(stored, declared),
            "GRIB2 CP must not be mm/h"
        );
        if row.get("grib2_decoded_power_of_1000").is_some() {
            scaled += 1;
            assert_eq!(integer(row, "reader_grib2_power_of_1000"), 1);
        }
    }
    assert!(
        zero > 0 && scaled > 0,
        "zero and factor-exposing CP rows required"
    );
    for row in rows(&evidence, ACCEPTED_GRIB2_CONVERSION, "lsp") {
        assert_exact(
            number(row, "reader_grib2_mm_per_h"),
            number(row, "reader_grib1_mm_per_h"),
            "11.2 LSP reader store",
        );
    }
}

#[test]
fn test_grib2_cp_units_11_2_newer_eccodes_is_rejected_by_reader() {
    let evidence = parse(EVIDENCE_V2_PATH);
    let variant = conversion(&evidence, VARIANT_CONVERSION);
    assert_eq!(variant["producer_eccodes"], "2.50.0");
    assert_eq!(variant["reader_outcome"], "STOP");
    assert!(variant["rows"].as_array().expect("rows").is_empty());
    for case in cases(&evidence, VARIANT_CONVERSION) {
        assert_eq!(integer(case, "reader_grib2_exit_status"), 1);
        assert!(case["reader_grib2_log_diagnostics"]
            .to_string()
            .contains(READER_STOP_MESSAGE_11_2));
    }
}

// #346: versioned 11.2 admission decision for `fe712-grib2-eccodes-2.24.2`.

const ADMISSION_11_2_PATH: &str = "fixtures/accumulation/grib2-cp-units-admission-11.2-v1.json";
/// Pinned SHA-256 of the canonical LF #346 admission decision; update deliberately.
const ADMISSION_11_2_SHA256: &str =
    "a8d711c106c04d131b79697ee02b79ddb7e7bb54d0b14944d334b884c03d65e8";
const ADMISSION_11_2_SCHEMA: &str = "flexpart-gpu/grib2-cp-units-admission/v1";
/// Class whose 11.2 admission #346 decides.
const ADMISSION_CLASS_11_2: &str = "fe712-grib2-eccodes-2.24.2";
/// The only class accepted for 11.2-bound CP.
const ACCEPTED_CLASS_11_2: &str = "fe712-grib1";
/// Maintainer decision recorded by #346.
const ADMISSION_OUTCOME_11_2: &str = "REJECT";
const ADMISSION_ALLOWED_OUTCOMES: [&str; 2] = ["REJECT", "ADMIT_WITH_DOCUMENTED_DEVIATION"];
const REJECTION_CODE_11_2: &str = "grib2_cp_class_rejected_for_flexpart_11_2";
const BLOCKED_CODE_11_2: &str = "grib2_cp_class_blocked_for_flexpart_11_2";
/// Owner of the GRIB2 classes that stay UNRESOLVED.
const UNRESOLVED_OWNER_11_2: &str = "#357";
/// #326 regression plan audited for GRIB2 CP comparisons.
const REGRESSION_PLAN_326: &str = "docs/regression-326/plan-344.json";
/// 11.2 source anchors the admission must carry, keyed as in the v2 crosswalk.
const ADMISSION_ANCHOR_KEYS: [&str; 6] = [
    "declared_units",
    "cp_store",
    "grib2_to_grib1_param",
    "grib2_lsp_cp_sd_match",
    "wetdepo_units",
    "wetdepo_rate_conversion",
];

/// Inputs of the admission lock, so that negative controls can mutate them.
struct AdmissionInputs {
    admission: Value,
    decision: Value,
    evidence: Value,
    plan_326: String,
}

fn admission_inputs() -> AdmissionInputs {
    AdmissionInputs {
        admission: parse(ADMISSION_11_2_PATH),
        decision: parse(DECISION_V2_PATH),
        evidence: parse(EVIDENCE_V2_PATH),
        plan_326: read_canonical(REGRESSION_PLAN_326),
    }
}

fn require(condition: bool, message: &str) -> Result<(), String> {
    if condition {
        Ok(())
    } else {
        Err(message.to_owned())
    }
}

fn strings(value: &Value) -> Vec<&str> {
    value
        .as_array()
        .map(|items| items.iter().filter_map(Value::as_str).collect())
        .unwrap_or_default()
}

fn validate_admission_bindings(inputs: &AdmissionInputs) -> Result<(), String> {
    let admission = &inputs.admission;
    let binds = &admission["binds"];
    require(
        admission["schema"] == ADMISSION_11_2_SCHEMA && admission["issue"] == 346,
        "schema/issue",
    )?;
    require(
        binds["decision"]["path"] == DECISION_V2_PATH
            && binds["decision"]["sha256"] == DECISION_V2_SHA256
            && binds["decision"]["sha256"].as_str()
                == Some(sha256_hex(&read_canonical(DECISION_V2_PATH)).as_str()),
        "admission must bind the unchanged v2 decision by SHA-256",
    )?;
    require(
        binds["evidence"]["path"] == EVIDENCE_V2_PATH
            && binds["evidence"]["sha256"] == inputs.decision["evidence_sha256"],
        "admission must bind the v2 evidence by SHA-256",
    )?;
    require(
        binds["historical_decision"]["path"] == DECISION_PATH
            && binds["historical_decision"]["sha256"] == DECISION_SHA256,
        "the 11.1 decision must stay unchanged",
    )?;
    require(
        admission["normative_reference"]["pinned_commit"]
            == inputs.decision["normative_references"]["flexpart"]["pinned_commit"]
            && admission["normative_reference"]["pinned_commit"].as_str()
                == Some(pinned_commit("reference/flexpart-11.2.json").as_str())
            && admission["historical_reference"]["pinned_commit"].as_str()
                == Some(pinned_commit("reference/flexpart-11.1.json").as_str()),
        "admission must name the 11.2 pin and keep 11.1 historical",
    )?;
    let anchors = &admission["source_anchors_11_2"];
    for key in ADMISSION_ANCHOR_KEYS {
        require(
            anchors[key].is_string()
                && anchors[key] == inputs.decision["reader_crosswalk_11_2"]["anchors"][key],
            &format!("11.2 anchor {key} must match the v2 crosswalk"),
        )?;
    }
    Ok(())
}

fn validate_admission_outcome(inputs: &AdmissionInputs) -> Result<(), String> {
    let admission = &inputs.admission;
    require(
        strings(&admission["allowed_outcomes"]) == ADMISSION_ALLOWED_OUTCOMES,
        "allowed outcomes are the two of #346",
    )?;
    require(
        admission["outcome"] == ADMISSION_OUTCOME_11_2,
        "the maintainer decision is REJECT",
    )?;
    require(
        admission["class_id"] == ADMISSION_CLASS_11_2,
        "the decision covers only fe712-grib2-eccodes-2.24.2",
    )?;
    let class = inputs.decision["input_classes"]
        .as_array()
        .and_then(|classes| classes.iter().find(|c| c["id"] == ADMISSION_CLASS_11_2))
        .ok_or("class missing from the v2 decision")?;
    require(
        class["verdict"] == "INCORRECT_AS_PREPARED"
            && class["admission_11_2"] == "BLOCKED"
            && class["blocked_by"] == FOLLOW_UP_ISSUE_11_2
            && admission["binds"]["decision"]["class_verdict_11_2"] == class["verdict"]
            && admission["binds"]["decision"]["class_admission_11_2_before"]
                == class["admission_11_2"],
        "the decided class must be the v2 class blocked on #346",
    )?;
    validate_admission_evidence_basis(inputs)
}

/// Re-derives the cited counts from the v2 rows instead of trusting the prose.
fn validate_admission_evidence_basis(inputs: &AdmissionInputs) -> Result<(), String> {
    let basis = &inputs.admission["evidence_basis"];
    let cp = rows(&inputs.evidence, ACCEPTED_GRIB2_CONVERSION, "cp");
    let mut zero_rows = 0_u64;
    let mut scaled_rows = 0_u64;
    for row in &cp {
        let stored = number(row, "reader_grib2_mm_per_h");
        if row["zero"].as_bool().expect("zero flag") {
            zero_rows += 1;
            require(stored == 0.0, "zero CP rows stay zero")?;
        } else {
            let declared = number(row, "declared_mm_per_h");
            require(
                within_policy(stored, ECCODES_CP_UNITS_FACTOR * declared),
                "nonzero CP stored at 1000 x mm/h",
            )?;
            scaled_rows += 1;
        }
    }
    let total = u64::try_from(cp.len()).expect("row count");
    require(
        basis["cp_rows"] == total
            && basis["cp_zero_rows"] == zero_rows
            && basis["cp_nonzero_rows"] == scaled_rows
            && scaled_rows > 0
            && basis["cp_stored_over_prepared_power_of_1000"] == 1
            && basis["lsp_stored_over_prepared_power_of_1000"] == 0,
        "evidence basis must equal the v2 rows",
    )
}

fn validate_admission_handoff_32(inputs: &AdmissionInputs) -> Result<(), String> {
    let handoff = &inputs.admission["handoff_32_11_2"];
    let v2 = &inputs.decision["handoff_32_11_2"];
    require(
        handoff["accepted_provider_identities"] == v2["accepted_provider_identities"]
            && strings(&handoff["accepted_provider_identities"]).len() == 1
            && strings(&handoff["accepted_provider_identities"])[0]
                .starts_with(&format!("{ACCEPTED_CLASS_11_2} ")),
        "GRIB1 stays the only accepted identity",
    )?;
    let rejected = handoff["rejected_provider_identities"]
        .as_object()
        .ok_or("rejected identities")?;
    require(
        rejected.len() == 1
            && rejected.get(ADMISSION_CLASS_11_2) == Some(&REJECTION_CODE_11_2.into()),
        "fe712-grib2-eccodes-2.24.2 is rejected with the #346 code",
    )?;
    require(
        handoff["permitted_conversions"]
            .as_array()
            .is_some_and(Vec::is_empty),
        "REJECT permits no conversion",
    )?;
    let codes = strings(&handoff["fail_closed_rejections"]);
    let inherited: Vec<&str> = strings(&v2["fail_closed_rejections"])
        .into_iter()
        .map(|code| {
            if code == BLOCKED_CODE_11_2 {
                REJECTION_CODE_11_2
            } else {
                code
            }
        })
        .collect();
    require(
        codes == inherited && !codes.contains(&BLOCKED_CODE_11_2),
        "rejection codes are the v2 codes with blocked replaced by rejected",
    )?;
    require(
        handoff["superseded_rejections"][BLOCKED_CODE_11_2] == REJECTION_CODE_11_2,
        "the superseded blocked code is recorded",
    )?;
    validate_unresolved_classes(inputs)
}

/// Other GRIB2 classes must stay exactly as the v2 decision left them (#357).
fn validate_unresolved_classes(inputs: &AdmissionInputs) -> Result<(), String> {
    let unresolved = &inputs.admission["handoff_32_11_2"]["unresolved_provider_identities"];
    let unresolved_classes: Vec<&Value> = inputs.decision["input_classes"]
        .as_array()
        .expect("input_classes")
        .iter()
        .filter(|class| class["verdict"] == "UNRESOLVED")
        .collect();
    require(
        unresolved_classes
            .iter()
            .all(|class| class["admission_11_2"] == "REJECT"),
        "unresolved v2 classes must keep the admission REJECT",
    )?;
    let expected: Vec<&str> = unresolved_classes
        .iter()
        .filter_map(|class| class["id"].as_str())
        .collect();
    require(
        unresolved["owner"] == UNRESOLVED_OWNER_11_2
            && unresolved["admission_11_2"] == "REJECT"
            && strings(&unresolved["classes"]) == expected,
        "other GRIB2 classes stay UNRESOLVED/REJECT and are owned by #357",
    )
}

fn validate_admission_handoff_326(inputs: &AdmissionInputs) -> Result<(), String> {
    let routing = &inputs.admission["handoff_326"];
    require(routing["routing"] == "EXCLUDE", "#326 routing must exclude")?;
    require(
        routing["permitted_conversions"]
            .as_array()
            .is_some_and(Vec::is_empty),
        "no 11.2 comparison may convert the class",
    )?;
    let excluded = strings(&routing["excluded_classes"]);
    for class in inputs.decision["input_classes"]
        .as_array()
        .expect("classes")
    {
        let id = class["id"].as_str().expect("class id");
        let is_accepted = id == ACCEPTED_CLASS_11_2;
        require(
            excluded.contains(&id) != is_accepted,
            &format!("{id}: only GRIB1 may enter an 11.2 paired comparison"),
        )?;
    }
    require(
        routing["audited_plan"] == REGRESSION_PLAN_326,
        "the #326 plan is audited",
    )?;
    let plan = inputs.plan_326.to_ascii_lowercase();
    for needle in excluded
        .iter()
        .copied()
        .chain(["grib2-cp-units", "grib2_cp"])
    {
        require(
            !plan.contains(needle),
            &format!("#326 plan pairs excluded GRIB2 CP input: {needle}"),
        )?;
    }
    Ok(())
}

fn validate_admission(inputs: &AdmissionInputs) -> Result<(), String> {
    validate_admission_bindings(inputs)?;
    validate_admission_outcome(inputs)?;
    validate_admission_handoff_32(inputs)?;
    validate_admission_handoff_326(inputs)
}

fn assert_admission_rejected(mutate: impl FnOnce(&mut AdmissionInputs), expected: &str) {
    let mut inputs = admission_inputs();
    mutate(&mut inputs);
    let error = validate_admission(&inputs).expect_err("mutated admission must fail closed");
    assert!(error.contains(expected), "unexpected failure: {error}");
}

#[test]
fn test_grib2_cp_units_admission_11_2_digest_is_pinned() {
    assert_eq!(
        sha256_hex(&read_canonical(ADMISSION_11_2_PATH)),
        ADMISSION_11_2_SHA256,
        "#346 admission changed; review and update ADMISSION_11_2_SHA256 deliberately"
    );
}

#[test]
fn test_grib2_cp_units_admission_11_2_rejects_eccodes_2_24_2_class() {
    validate_admission(&admission_inputs()).expect("committed #346 admission");
}

#[test]
fn test_grib2_cp_units_admission_11_2_negative_controls_fail_closed() {
    assert_admission_rejected(
        |i| i.admission["binds"]["decision"]["sha256"] = DECISION_SHA256.into(),
        "unchanged v2 decision",
    );
    assert_admission_rejected(
        |i| i.admission["binds"]["historical_decision"]["sha256"] = DECISION_V2_SHA256.into(),
        "11.1 decision",
    );
    assert_admission_rejected(
        |i| {
            i.admission["normative_reference"]["pinned_commit"] =
                pinned_commit("reference/flexpart-11.1.json").into();
        },
        "11.2 pin",
    );
    assert_admission_rejected(
        |i| i.admission["source_anchors_11_2"]["cp_store"] = "windfields_mod.f90:2140-2147".into(),
        "anchor cp_store",
    );
    assert_admission_rejected(
        |i| i.admission["outcome"] = "ADMIT_WITH_DOCUMENTED_DEVIATION".into(),
        "REJECT",
    );
    assert_admission_rejected(
        |i| i.admission["class_id"] = "fe712-grib2-eccodes-2.25-to-2.30".into(),
        "only fe712-grib2-eccodes-2.24.2",
    );
    assert_admission_rejected(
        |i| i.admission["evidence_basis"]["cp_nonzero_rows"] = 11.into(),
        "evidence basis",
    );
    assert_admission_rejected(
        |i| {
            let rows = i.evidence["conversions"][ACCEPTED_GRIB2_CONVERSION]["rows"]
                .as_array_mut()
                .expect("rows");
            for row in rows
                .iter_mut()
                .filter(|r| r["field"] == "cp" && r["zero"] == false)
            {
                let stored = number(row, "reader_grib2_mm_per_h");
                row["reader_grib2_mm_per_h"] = (stored / ECCODES_CP_UNITS_FACTOR).into();
            }
        },
        "1000 x mm/h",
    );
}

#[test]
fn test_grib2_cp_units_admission_11_2_handoff_negative_controls_fail_closed() {
    assert_admission_rejected(
        |i| {
            i.admission["handoff_32_11_2"]["accepted_provider_identities"]
                .as_array_mut()
                .expect("accepted")
                .push(ADMISSION_CLASS_11_2.into());
        },
        "GRIB1 stays",
    );
    assert_admission_rejected(
        |i| i.admission["handoff_32_11_2"]["accepted_provider_identities"] = Value::Array(vec![]),
        "GRIB1 stays",
    );
    assert_admission_rejected(
        |i| {
            i.admission["handoff_32_11_2"]["permitted_conversions"] =
                serde_json::json!(["cp / 1000"]);
        },
        "no conversion",
    );
    assert_admission_rejected(
        |i| {
            let codes = i.admission["handoff_32_11_2"]["fail_closed_rejections"]
                .as_array_mut()
                .expect("codes");
            codes.retain(|code| code != REJECTION_CODE_11_2);
            codes.push(BLOCKED_CODE_11_2.into());
        },
        "rejection codes",
    );
    assert_admission_rejected(
        |i| {
            i.admission["handoff_32_11_2"]["unresolved_provider_identities"]["classes"]
                .as_array_mut()
                .expect("classes")
                .pop();
        },
        "#357",
    );
    assert_admission_rejected(
        |i| i.admission["handoff_326"]["routing"] = "CONVERT".into(),
        "exclude",
    );
    assert_admission_rejected(
        |i| {
            i.admission["handoff_326"]["excluded_classes"]
                .as_array_mut()
                .expect("excluded")
                .retain(|class| class != ADMISSION_CLASS_11_2);
        },
        "only GRIB1",
    );
    assert_admission_rejected(
        |i| i.plan_326.push_str(ADMISSION_CLASS_11_2),
        "#326 plan pairs excluded GRIB2 CP input",
    );
}

// #372 (#326 MET-C): consumer adoption of the selected GRIB2 CP reference.

/// Admission of one GRIB2/GRIB1 CP class for a selected FLEXPART release.
#[derive(Debug, Clone, PartialEq, Eq)]
enum CpAdmission {
    /// Accepted unscaled.
    Accept,
    /// Accepted only with the #211 producer-inverse `/1000` (11.1-bound only).
    AcceptWithProducerInverse,
    /// Rejected fail-closed with the recorded rejection code or state.
    Reject(String),
}

/// Effective CP admission table of the explicitly selected MET-C release.
///
/// 11.1 binds the #211 `handoff_32`; 11.2 binds the #334 v2 decision as
/// resolved by the #346 `REJECT`, so its `BLOCKED` class is rejected.
fn selected_cp_admissions(
    reference: flexpart_gpu::reference::met_c::MetCReference,
) -> Vec<(String, CpAdmission)> {
    use flexpart_gpu::reference::met_c::MetCReference;
    let decision = parse(reference.select(DECISION_PATH, DECISION_V2_PATH));
    let classes = decision["input_classes"].as_array().expect("classes");
    match reference {
        MetCReference::Historical11_1 => {
            let accepted = strings(&decision["handoff_32"]["accepted_provider_identities"]);
            classes
                .iter()
                .map(|class| {
                    let id = class["id"].as_str().expect("class id").to_owned();
                    let admitted = accepted
                        .iter()
                        .any(|identity| identity.starts_with(&format!("{id} ")));
                    let admission = match (admitted, id.starts_with("fe712-grib2")) {
                        (true, false) => CpAdmission::Accept,
                        (true, true) => CpAdmission::AcceptWithProducerInverse,
                        (false, _) => CpAdmission::Reject("not_accepted_for_11_1".into()),
                    };
                    (id, admission)
                })
                .collect()
        }
        MetCReference::Target11_2 => {
            let admission = parse(ADMISSION_11_2_PATH);
            assert_eq!(admission["outcome"], ADMISSION_OUTCOME_11_2);
            assert!(admission["handoff_32_11_2"]["permitted_conversions"]
                .as_array()
                .is_some_and(Vec::is_empty));
            let rejected = &admission["handoff_32_11_2"]["rejected_provider_identities"];
            classes
                .iter()
                .map(|class| {
                    let id = class["id"].as_str().expect("class id").to_owned();
                    let state = class["admission_11_2"].as_str().expect("admission");
                    let resolved = match state {
                        "ACCEPT" => CpAdmission::Accept,
                        "BLOCKED" => CpAdmission::Reject(
                            rejected[&id]
                                .as_str()
                                .expect("#346 resolves BLOCKED")
                                .into(),
                        ),
                        other => CpAdmission::Reject(other.into()),
                    };
                    (id, resolved)
                })
                .collect()
        }
    }
}

#[test]
fn test_grib2_cp_units_selected_reference_admits_only_declared_classes() {
    use flexpart_gpu::reference::met_c::MetCReference;
    let reference =
        MetCReference::from_env().expect("FLEXPART_GPU_MET_C_REFERENCE must be 11.1 or 11.2");
    let admissions = selected_cp_admissions(reference);
    assert_eq!(admissions.len(), EXPECTED_CLASSES_11_2.len());
    let accepted: Vec<&str> = admissions
        .iter()
        .filter(|(_, admission)| !matches!(admission, CpAdmission::Reject(_)))
        .map(|(id, _)| id.as_str())
        .collect();
    match reference {
        MetCReference::Historical11_1 => {
            assert_eq!(accepted, [ACCEPTED_CLASS_11_2, ADMISSION_CLASS_11_2]);
        }
        MetCReference::Target11_2 => {
            assert_eq!(accepted, [ACCEPTED_CLASS_11_2]);
            let class = admissions
                .iter()
                .find(|(id, _)| id == ADMISSION_CLASS_11_2)
                .expect("#346 class");
            assert_eq!(class.1, CpAdmission::Reject(REJECTION_CODE_11_2.into()));
        }
    }
}

#[test]
fn test_grib2_cp_units_releases_differ_only_where_346_decided() {
    use flexpart_gpu::reference::met_c::MetCReference;
    let historical = selected_cp_admissions(MetCReference::Historical11_1);
    let target = selected_cp_admissions(MetCReference::Target11_2);
    assert_eq!(
        historical[1],
        (
            ADMISSION_CLASS_11_2.to_owned(),
            CpAdmission::AcceptWithProducerInverse
        )
    );
    assert_eq!(
        target[1],
        (
            ADMISSION_CLASS_11_2.to_owned(),
            CpAdmission::Reject(REJECTION_CODE_11_2.into())
        )
    );
    assert_eq!(
        historical[0],
        (ACCEPTED_CLASS_11_2.into(), CpAdmission::Accept)
    );
    assert_eq!(target[0], historical[0]);
    assert!(target[2..]
        .iter()
        .all(|(_, admission)| matches!(admission, CpAdmission::Reject(_))));
}

/// Validation levels that pair candidate or original CP values.
const PAIRED_LEVELS: [&str; 3] = ["paired_original", "isolated_gpu", "production_path"];

/// #346 comparison safety over every #326 package plan, not only the audited #344 plan:
/// no obligation names an excluded class, and GRIB2 CP appears only in offline locks.
fn validate_326_plans(plans: &[(String, Value)], excluded: &[&str]) -> Result<(), String> {
    for (name, plan) in plans {
        for obligation in plan["obligations"].as_array().expect("obligations") {
            let rendered = obligation.to_string().to_ascii_lowercase();
            for class in excluded {
                require(
                    !rendered.contains(class),
                    &format!("{name}: obligation names excluded class {class}"),
                )?;
            }
            let mentions_cp = rendered.contains("grib2-cp-units")
                || rendered.contains("grib2_cp")
                || obligation["family"] == "MET-CP-211-V2";
            let level = obligation["level"].as_str().unwrap_or_default();
            require(
                !mentions_cp || !PAIRED_LEVELS.contains(&level),
                &format!("{name}: GRIB2 CP obligation at paired level {level}"),
            )?;
        }
    }
    Ok(())
}

fn plans_326() -> Vec<(String, Value)> {
    let mut plans: Vec<(String, Value)> = std::fs::read_dir("docs/regression-326")
        .expect("ledger directory")
        .map(|entry| entry.expect("entry").path())
        .filter(|path| {
            path.file_name()
                .and_then(|name| name.to_str())
                .is_some_and(|name| name.starts_with("plan-") && name.ends_with(".json"))
        })
        .map(|path| {
            let name = path.to_string_lossy().replace('\\', "/");
            let value = parse(&name);
            (name, value)
        })
        .collect();
    plans.sort_by(|a, b| a.0.cmp(&b.0));
    plans
}

#[test]
fn test_grib2_cp_units_no_326_package_pairs_excluded_grib2_cp() {
    let admission = parse(ADMISSION_11_2_PATH);
    let excluded = strings(&admission["handoff_326"]["excluded_classes"]);
    let plans = plans_326();
    assert!(plans.len() >= 2, "#326 package plans");
    validate_326_plans(&plans, &excluded).expect("#346 routing over all #326 plans");

    let mut paired = plans.clone();
    paired[0].1["obligations"]
        .as_array_mut()
        .expect("obligations")
        .push(
            serde_json::json!({"family": "MET-CP-211-V2", "consumer": "tests/grib2_cp_units.rs",
            "check": "paired", "level": "paired_original", "policy": "x"}),
        );
    let error = validate_326_plans(&paired, &excluded).expect_err("paired CP must fail closed");
    assert!(error.contains("paired level"), "{error}");

    let mut named = plans;
    named[0].1["obligations"]
        .as_array_mut()
        .expect("obligations")
        .push(
            serde_json::json!({"family": "MET-PRECIP-TIME-119-V2", "consumer": "x",
            "check": ADMISSION_CLASS_11_2, "level": "source_contract", "policy": "x"}),
        );
    let error = validate_326_plans(&named, &excluded).expect_err("excluded class must fail closed");
    assert!(error.contains("excluded class"), "{error}");
}
