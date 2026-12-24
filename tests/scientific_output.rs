//! Produced scientific output contract tests (#40).
//!
//! The committed one-cell fixtures are the analytical numerical contract #41
//! must reproduce on the production GPU accumulation path. These tests
//! re-derive every produced value from the declared metadata, prove that a
//! round trip preserves all physics-relevant fields, and prove that missing,
//! inconsistent or unsupported metadata fails closed instead of producing a
//! nominally successful dataset.

use flexpart_gpu::output::{
    cell_area_m2, cell_volume_m3, ProducedQuantity, ScientificOutputDataset,
    ACCUMULATION_CONTRACT_VERSION, LEGACY_ACCUMULATION_CONTRACT_VERSION,
    SCIENTIFIC_OUTPUT_SCHEMA_ID, SCIENTIFIC_OUTPUT_SCHEMA_VERSION,
};
use serde_json::{json, Value};

const AIRBORNE: &str = include_str!("../fixtures/output/one-cell-airborne-v1.json");
const DEPOSITION: &str = include_str!("../fixtures/output/one-cell-deposition-v1.json");
const SCHEMA: &str = include_str!("../schemas/scientific-output-v1.schema.json");
const REFERENCE: &str = include_str!("../fixtures/output/reference-v1.json");

fn parse(document: &Value) -> Result<ScientificOutputDataset, serde_json::Error> {
    serde_json::from_value(document.clone())
}

fn airborne_document() -> Value {
    serde_json::from_str(AIRBORNE).expect("airborne fixture is JSON")
}

fn deposition_document() -> Value {
    serde_json::from_str(DEPOSITION).expect("deposition fixture is JSON")
}

fn rejection_message(document: &Value) -> String {
    parse(document)
        .expect_err("the tampered document must be rejected")
        .to_string()
}

fn relative(left: f64, right: f64) -> f64 {
    let scale = left.abs().max(right.abs());
    if scale == 0.0 {
        0.0
    } else {
        (left - right).abs() / scale
    }
}

/// The one-cell airborne fixture reproduces its analytic values exactly.
#[test]
fn test_scientific_output_one_cell_airborne_matches_analytic_values() {
    let dataset: ScientificOutputDataset =
        serde_json::from_str(AIRBORNE).expect("valid airborne dataset");
    let grid = &dataset.grid;
    let window = dataset.window(0).expect("window 0");
    assert_eq!(window.averaging_duration_s(), 3600);
    assert!((window.sample_weight_total - 4.0).abs() < f64::EPSILON);

    let area = cell_area_m2(0.0, 1.0, 1.0, grid.earth_radius_m);
    let volume = cell_volume_m3(area, 0.0, 100.0);
    assert!(relative(grid.reconstructed_cell_area_m2(0), area) < 1e-15);
    assert!(
        relative(
            grid.reconstructed_cell_volume_m3(0, 0).expect("level 0"),
            volume
        ) < 1e-15
    );

    let residence = dataset
        .variable(ProducedQuantity::AirborneMassResidenceTime, "tracer", 0)
        .expect("residence-time field");
    let concentration = dataset
        .variable(ProducedQuantity::AirborneMassConcentration, "tracer", 0)
        .expect("concentration field");
    let instant = dataset
        .variable(ProducedQuantity::AirborneMassInstant, "tracer", 0)
        .expect("instantaneous field");

    // One kilogram airborne in the single cell over the whole 3600 s window.
    assert!(relative(residence.values[0], 3600.0) < 1e-15);
    assert!(relative(concentration.values[0], 1.0 / volume) < 1e-15);
    assert!(relative(instant.values[0], 1.0) < 1e-15);
    assert!(relative(residence.total() / 3600.0, 1.0) < 1e-15);
}

/// Two species and both removal paths stay separately attributable.
#[test]
fn test_scientific_output_one_cell_deposition_separates_species_and_paths() {
    let dataset: ScientificOutputDataset =
        serde_json::from_str(DEPOSITION).expect("valid deposition dataset");
    let area = dataset.grid.reconstructed_cell_area_m2(0);
    for (species_id, scale, wet, dry, remaining) in [
        ("tracer-a", 1.0, 0.2, 0.1, 0.7),
        ("tracer-b", 2.5, 0.5, 0.25, 1.75),
    ] {
        let residence = dataset
            .variable(ProducedQuantity::AirborneMassResidenceTime, species_id, 0)
            .expect("residence-time field");
        // Half-weighted quadrature of 1.0, 0.8, 0.7, 0.7, 0.7 kg over 900 s samples.
        assert!(relative(residence.values[0], 1.3 * scale * 900.0) < 1e-12);
        assert!(relative(residence.values[1], 1.75 * scale * 900.0) < 1e-12);
        assert!(relative(residence.total() / 3600.0, 0.7625 * scale) < 1e-12);

        let instant = dataset
            .variable(ProducedQuantity::AirborneMassInstant, species_id, 0)
            .expect("instantaneous field");
        assert!(relative(instant.total(), remaining) < 1e-12);

        for (mass_quantity, density_quantity, expected) in [
            (
                ProducedQuantity::WetDepositionMass,
                ProducedQuantity::WetDepositionAreaDensity,
                wet,
            ),
            (
                ProducedQuantity::DryDepositionMass,
                ProducedQuantity::DryDepositionAreaDensity,
                dry,
            ),
        ] {
            let mass = dataset
                .variable(mass_quantity, species_id, 0)
                .expect("deposition mass field");
            let density = dataset
                .variable(density_quantity, species_id, 0)
                .expect("deposition area density field");
            assert_eq!(mass.dimensions.len(), 2, "deposition is a surface field");
            assert!(relative(mass.values[0], expected) < 1e-12);
            assert!(relative(density.values[0], expected / area) < 1e-12);
        }

        // injected = airborne + wet + dry for this window's analytic history.
        assert!(relative(instant.total() + wet + dry, scale) < 1e-12);
    }
}

/// A round trip preserves every physics-relevant metadata field.
#[test]
fn test_scientific_output_round_trip_preserves_physics_metadata() {
    for text in [AIRBORNE, DEPOSITION] {
        let dataset: ScientificOutputDataset = serde_json::from_str(text).expect("valid dataset");
        let encoded = serde_json::to_value(&dataset).expect("serializable dataset");
        let original: Value = serde_json::from_str(text).expect("fixture is JSON");
        assert_eq!(
            encoded, original,
            "a round trip must preserve the complete document"
        );
        let decoded: ScientificOutputDataset =
            serde_json::from_value(encoded).expect("round-tripped dataset");
        assert_eq!(decoded.fields(), dataset.fields());
    }
}

/// The committed JSON Schema and the Rust contract describe the same document.
#[test]
fn test_scientific_output_schema_document_matches_rust_contract() {
    let schema: Value = serde_json::from_str(SCHEMA).expect("schema is JSON");
    assert_eq!(
        schema["properties"]["schema"]["const"],
        json!(SCIENTIFIC_OUTPUT_SCHEMA_ID)
    );
    assert_eq!(
        schema["properties"]["schema_version"]["const"],
        json!(SCIENTIFIC_OUTPUT_SCHEMA_VERSION)
    );
    assert_eq!(
        schema["$defs"]["accumulation_contract"]["properties"]["contract_version"]["enum"],
        json!([
            LEGACY_ACCUMULATION_CONTRACT_VERSION,
            ACCUMULATION_CONTRACT_VERSION
        ])
    );
    for (definition, pointer) in [
        ("dataset", "/dataset"),
        ("provenance", "/dataset/provenance"),
        ("meteorology", "/dataset/provenance/meteorology"),
        ("stochastic", "/dataset/provenance/stochastic"),
        ("adapter", "/dataset/provenance/adapter"),
        ("requested_output", "/dataset/requested_output"),
        ("grid", "/dataset/grid"),
        ("species", "/dataset/species/0"),
        ("window", "/dataset/windows/0"),
        ("variable", "/dataset/variables/0"),
        ("dimension", "/dataset/variables/0/dimensions/0"),
        ("mass_balance", "/dataset/mass_balance/0"),
    ] {
        let declared = schema["$defs"][definition]["properties"]
            .as_object()
            .unwrap_or_else(|| panic!("schema definition {definition} declares properties"));
        let required = schema["$defs"][definition]["required"]
            .as_array()
            .unwrap_or_else(|| panic!("schema definition {definition} declares required keys"));
        assert_eq!(
            declared.len(),
            required.len(),
            "every {definition} property is required by the Rust contract"
        );
        let document = deposition_document();
        let produced = document
            .pointer(pointer)
            .unwrap_or_else(|| panic!("fixture has {pointer}"))
            .as_object()
            .unwrap_or_else(|| panic!("{pointer} is an object"));
        let declared_keys: Vec<&String> = declared.keys().collect();
        let produced_keys: Vec<&String> = produced.keys().collect();
        assert_eq!(
            declared_keys, produced_keys,
            "{definition} keys must match the produced document at {pointer}"
        );
    }
}

/// The frozen source crosswalk names the active reference and is well formed.
#[test]
fn test_scientific_output_reference_crosswalk_is_bound_to_the_active_reference() {
    let reference: Value = serde_json::from_str(REFERENCE).expect("crosswalk is JSON");
    assert_eq!(
        reference["revision"],
        json!("d511c8cf8877a7fd1e57c48308706d0930687a62")
    );
    assert_eq!(
        reference["output_schema"],
        json!(SCIENTIFIC_OUTPUT_SCHEMA_ID)
    );
    assert_eq!(
        reference["output_schema_version"],
        json!(SCIENTIFIC_OUTPUT_SCHEMA_VERSION)
    );
    let anchors = reference["reference_anchors"]
        .as_array()
        .expect("anchor list");
    assert!(anchors.len() >= 30, "the contract needs its source anchors");
    let mut semantics: Vec<&str> = anchors
        .iter()
        .map(|anchor| anchor["semantic"].as_str().expect("semantic label"))
        .collect();
    semantics.sort_unstable();
    let total = semantics.len();
    semantics.dedup();
    assert_eq!(total, semantics.len(), "anchor semantics must be unique");
    for name in [
        "endpoint sample half weight",
        "cell area",
        "layer volume",
        "wet deposition grid has no vertical dimension",
        "forward concentration normalization",
        "output levels are above ground",
    ] {
        assert!(
            anchors
                .iter()
                .any(|anchor| anchor["semantic"] == json!(name)),
            "missing anchor for `{name}`"
        );
    }
}

/// Output configurations the project has not proven fail before use.
#[test]
fn test_scientific_output_rejects_unsupported_output_configurations() {
    for (pointer, value, expected) in [
        (
            "/dataset/mode",
            json!("backward_residence_time_v1"),
            "unknown variant",
        ),
        (
            "/dataset/mode",
            json!("forward_nested_grid_v1"),
            "unknown variant",
        ),
        (
            "/dataset/requested_output/requested_quantity",
            json!("mass_mixing_ratio_pptv"),
            "unknown variant",
        ),
        (
            "/dataset/grid/vertical_reference",
            json!("asl"),
            "above-sea-level",
        ),
        (
            "/dataset/representation",
            json!("device_fixed_point_v1"),
            "unknown variant",
        ),
    ] {
        let mut document = airborne_document();
        *document.pointer_mut(pointer).expect("pointer exists") = value;
        let message = rejection_message(&document);
        assert!(
            message.contains(expected),
            "rejection of {pointer} must name the cause: {message}"
        );
    }

    // An unknown field cannot be ignored, so a nested-grid or receptor block
    // can never be smuggled into a version 1 document.
    let mut document = airborne_document();
    document["dataset"]["nested_grid"] = json!({ "nx": 2 });
    assert!(rejection_message(&document).contains("nested_grid"));

    // A missing mandatory metadata field is an error, never an inferred default.
    for field in ["unit", "species_id", "dimensions"] {
        let mut document = airborne_document();
        document["dataset"]["variables"][0]
            .as_object_mut()
            .expect("variable object")
            .remove(field);
        assert!(
            rejection_message(&document).contains(field),
            "removing `{field}` must be reported"
        );
    }
}

/// Window, sampling and deposition-interval metadata must stay consistent.
#[test]
fn test_scientific_output_rejects_inconsistent_window_metadata() {
    for (pointer, value, expected) in [
        ("/dataset/windows/0/center_s", json!(1200), "centered"),
        (
            "/dataset/windows/0/sample_weight_total",
            json!(3.0),
            "half-weighted quadrature",
        ),
        ("/dataset/windows/0/end_s", json!(3000), "averaging window"),
        (
            "/dataset/requested_output/sampling_interval_s",
            json!(7200),
            "LOUTSAMPLE <= LOUTAVER",
        ),
        (
            "/dataset/requested_output/averaging_window_s",
            json!(1000),
            "whole number of samples",
        ),
    ] {
        let mut document = airborne_document();
        *document.pointer_mut(pointer).expect("pointer exists") = value;
        let message = rejection_message(&document);
        assert!(
            message.contains(expected),
            "rejection of {pointer} must name the cause: {message}"
        );
    }
}

/// Several windows must follow the requested cadence and deposition chaining.
#[test]
fn test_scientific_output_multiple_windows_follow_the_requested_cadence() {
    let mut document = airborne_document();
    let windows = document["dataset"]["windows"]
        .as_array_mut()
        .expect("window list");
    windows.push(json!({
        "index": 1,
        "center_s": 5400,
        "start_s": 3600,
        "end_s": 7200,
        "sample_weight_total": 4.0,
        "deposition_accumulation_start_s": 3600
    }));
    let variables = document["dataset"]["variables"]
        .as_array_mut()
        .expect("variable list");
    let mut second = variables[0].clone();
    second["name"] = json!("tracer_airborne_mass_residence_time_window_1");
    second["window_index"] = json!(1);
    second["values"] = json!([1800.0]);
    variables.push(second);
    let balances = document["dataset"]["mass_balance"]
        .as_array_mut()
        .expect("balance list");
    let mut balance = balances[0].clone();
    balance["window_index"] = json!(1);
    balance["ledger_airborne_window_mean_kg"] = json!(0.5);
    balances.push(balance);
    parse(&document).expect("a consistent two-window dataset is valid");

    let mut drifted = document.clone();
    drifted["dataset"]["windows"][1]["center_s"] = json!(9000);
    drifted["dataset"]["windows"][1]["start_s"] = json!(7200);
    drifted["dataset"]["windows"][1]["end_s"] = json!(10800);
    drifted["dataset"]["windows"][1]["deposition_accumulation_start_s"] = json!(7200);
    assert!(rejection_message(&drifted).contains("output interval"));

    let mut gapped = document;
    gapped["dataset"]["windows"][1]["deposition_accumulation_start_s"] = json!(1800);
    assert!(rejection_message(&gapped).contains("previous one ended"));
}

/// A normalized field may not disagree with the raw field it derives from.
#[test]
fn test_scientific_output_rejects_derived_field_disagreement() {
    let mut document = deposition_document();
    let original = document["dataset"]["variables"][1]["values"][0]
        .as_f64()
        .expect("concentration value");
    document["dataset"]["variables"][1]["values"][0] = json!(original * 1.01);
    let message = rejection_message(&document);
    assert!(message.contains("disagrees with"), "unexpected: {message}");

    let mut document = deposition_document();
    let original = document["dataset"]["variables"][4]["values"][0]
        .as_f64()
        .expect("area density value");
    document["dataset"]["variables"][4]["values"][0] = json!(original * 1.01);
    assert!(rejection_message(&document).contains("disagrees with"));
}

/// Stored cell geometry is audited against the metadata reconstruction.
#[test]
fn test_scientific_output_rejects_stored_geometry_that_contradicts_metadata() {
    let mut document = deposition_document();
    let area = document["dataset"]["grid"]["cell_area_m2"][0]
        .as_f64()
        .expect("stored area");
    document["dataset"]["grid"]["cell_area_m2"][0] = json!(area * 1.000_01);
    assert!(rejection_message(&document).contains("metadata reconstruction"));

    let mut document = deposition_document();
    let volumes = document["dataset"]["grid"]["cell_volume_m3"]
        .as_array_mut()
        .expect("stored volumes");
    volumes.pop();
    assert!(rejection_message(&document).contains("ny*nz"));

    let mut document = deposition_document();
    document["dataset"]["grid"]["level_upper_bounds_m"] = json!([500.0, 100.0]);
    assert!(rejection_message(&document).contains("strictly increasing"));
}

/// Gridded totals must reconcile with the authoritative #38 ledger.
#[test]
fn test_scientific_output_rejects_ledger_reconciliation_failures() {
    let mut document = deposition_document();
    document["dataset"]["mass_balance"][0]["ledger_wet_deposited_kg"] = json!(0.3);
    let message = rejection_message(&document);
    assert!(message.contains("does not close"), "unexpected: {message}");

    let mut document = deposition_document();
    document["dataset"]["mass_balance"][0]["relative_tolerance"] = json!(1e-2);
    assert!(rejection_message(&document).contains("relative_tolerance"));

    let mut document = deposition_document();
    document["dataset"]["mass_balance"]
        .as_array_mut()
        .expect("balance list")
        .pop();
    assert!(rejection_message(&document).contains("ledger reconciliation"));

    // Partial coverage accepts gridded totals below the ledger value but never
    // above it: mass can leave the output grid without leaving the model.
    let mut document = deposition_document();
    document["dataset"]["mass_balance"][0]["domain_coverage"] = json!("partial");
    document["dataset"]["mass_balance"][0]["ledger_wet_deposited_kg"] = json!(0.3);
    parse(&document).expect("partial coverage may hold less than the ledger");
    document["dataset"]["mass_balance"][0]["ledger_wet_deposited_kg"] = json!(0.1);
    assert!(rejection_message(&document).contains("exceeds the ledger value"));
}

/// Radioactive species and projected deposited fields fail closed pending #39.
#[test]
fn test_scientific_output_rejects_semantics_owned_by_other_issues() {
    let mut document = airborne_document();
    document["dataset"]["species"][0]["decay_constant_per_s"] = json!(1e-6);
    assert!(rejection_message(&document).contains("#39"));

    let mut document = airborne_document();
    document["dataset"]["species"][0]["deposited_field_time_reference"] =
        json!("window_center_projected_v1");
    assert!(rejection_message(&document).contains("#39"));
}
