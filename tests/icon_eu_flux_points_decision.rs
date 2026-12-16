//! Regression lock for the #244 ICON-EU `dapoly` point-reconstruction decision.
//!
//! The decision states, per canonical `SurfaceFluxRate` field and temporal
//! boundary class, whether pinned `flex_extract` `dapoly` applied to #233
//! `IntervalMean` inputs may be labelled `Instantaneous`. This test does not
//! decode GRIB2, run the oracle or download data. It fails closed when the
//! decision drifts from `FIELD_SPECS` or #233, admits any boundary class other
//! than the uniform interior, loses its evidence binding, disagrees with the
//! admission rule recomputed from the observed schedule, or leaves a #230
//! derived field blocked by #244.
//! Reproduction and evidence: docs/research/icon-eu-flux-point-reconstruction-244.md.

use flexpart_gpu::meteorology::{TemporalPolicy, FIELD_SPECS};
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::collections::BTreeSet;

const DECISION_PATH: &str = "fixtures/meteorology/icon-eu-flux-points-244-v1/decision.json";
const EVIDENCE_PATH: &str = "fixtures/meteorology/icon-eu-flux-points-244-v1/evidence.json";
const FLUX_MANIFEST_PATH: &str =
    "fixtures/meteorology/icon-eu-flux-points-244-v1/retrieval-manifest.json";
const COORDINATE_MANIFEST_PATH: &str =
    "fixtures/meteorology/icon-eu-flux-points-244-v1/coordinates-manifest.json";
const DECISION_233_PATH: &str = "fixtures/meteorology/icon-eu-flux-233-v1/decision.json";
/// Pinned SHA-256 of the canonical LF decision; update deliberately.
const DECISION_SHA256: &str = "27491c073519ced060458c0bc6070b0040064797bd523f02c97c42a6bbb9f91b";
const OWNING_ISSUE: u64 = 244;
const ADMITTED_CLASS: &str = "interior_uniform";
const ADMITTED_PREFIX: &str = "ADMISSIBLE";
const REQUIRED_CLASSES: [&str; 8] = [
    "run_start",
    "first_boundary",
    "interior_uniform",
    "last_boundaries",
    "cadence_change",
    "unpublished_lead",
    "missing_or_rejected_interval",
    "cross_cycle",
];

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

fn snake_case<T: serde::Serialize>(value: T) -> String {
    serde_json::to_value(value)
        .expect("serializable enum")
        .as_str()
        .expect("unit variant")
        .to_owned()
}

fn integers(value: &Value) -> Vec<u64> {
    value
        .as_array()
        .unwrap_or_else(|| panic!("expected an array, got {value}"))
        .iter()
        .map(|item| item.as_u64().expect("non-negative integer"))
        .collect()
}

/// Independent restatement of the #244 rule: a boundary is admitted when it is
/// neither the run start nor within two published leads of either end, and its
/// four stencil intervals have one common length.
fn admitted_boundaries(steps: &[u64]) -> Vec<u64> {
    let mut admitted = Vec::new();
    for index in 2..steps.len().saturating_sub(2) {
        let window = &steps[index - 2..=index + 2];
        let lengths: BTreeSet<u64> = window.windows(2).map(|pair| pair[1] - pair[0]).collect();
        if steps[0] == 0 && lengths.len() == 1 {
            admitted.push(steps[index]);
        }
    }
    admitted
}

#[test]
fn test_icon_eu_flux_points_decision_is_pinned() {
    assert_eq!(
        canonical_sha256(DECISION_PATH),
        DECISION_SHA256,
        "decision changed without updating the pin"
    );
}

#[test]
fn test_icon_eu_flux_points_decision_binds_its_evidence() {
    let decision = parse(DECISION_PATH);
    let evidence = &decision["evidence"];
    assert_eq!(
        canonical_sha256(EVIDENCE_PATH),
        text(evidence, "evidence_sha256")
    );
    assert_eq!(
        canonical_sha256(FLUX_MANIFEST_PATH),
        text(evidence, "flux_manifest_sha256")
    );
    assert_eq!(
        canonical_sha256(COORDINATE_MANIFEST_PATH),
        text(evidence, "coordinates_manifest_sha256")
    );
    assert_eq!(
        canonical_sha256(DECISION_233_PATH),
        text(&decision["inputs_from_233"], "decision_sha256")
    );
    let recorded = parse(EVIDENCE_PATH);
    assert_eq!(
        text(&recorded["flex_extract"], "pinned_commit"),
        text(&decision["oracle"], "flex_extract_commit")
    );
    assert_eq!(
        text(&recorded["environment"], "image_id"),
        text(&decision["oracle"], "image_id")
    );
}

#[test]
fn test_icon_eu_flux_points_decision_matches_field_specs_and_233() {
    let decision = parse(DECISION_PATH);
    let decision_233 = parse(DECISION_233_PATH);
    let flux_specs: Vec<_> = FIELD_SPECS
        .iter()
        .filter(|spec| spec.temporal_policy == TemporalPolicy::SurfaceFluxRate)
        .collect();
    let fields = decision["fields"].as_array().expect("fields");
    assert_eq!(fields.len(), flux_specs.len());
    for spec in flux_specs {
        let id = snake_case(spec.id);
        let item = fields
            .iter()
            .find(|item| item["canonical_id"] == id.as_str())
            .unwrap_or_else(|| panic!("{id} missing"));
        let earlier = decision_233["fields"]
            .as_array()
            .expect("#233 fields")
            .iter()
            .find(|item| item["canonical_id"] == id.as_str())
            .unwrap_or_else(|| panic!("{id} missing from #233"));
        assert_eq!(text(item, "canonical_unit"), snake_case(spec.unit), "{id}");
        assert_eq!(text(item, "canonical_sign"), snake_case(spec.sign), "{id}");
        assert_eq!(text(item, "source"), text(earlier, "source"), "{id}");
        assert_eq!(
            text(item, "interval_mean_verdict"),
            text(earlier, "interval_mean_verdict"),
            "{id}"
        );
    }
}

#[test]
fn test_icon_eu_flux_points_only_uniform_interior_is_instantaneous() {
    let decision = parse(DECISION_PATH);
    for item in decision["fields"].as_array().expect("fields") {
        let id = text(item, "canonical_id");
        let verdicts = item["instantaneous_by_class"]
            .as_object()
            .expect("instantaneous_by_class");
        let classes: BTreeSet<&str> = verdicts.keys().map(String::as_str).collect();
        assert_eq!(classes, REQUIRED_CLASSES.into_iter().collect(), "{id}");
        for (class, verdict) in verdicts {
            let verdict = verdict.as_str().expect("verdict");
            assert_eq!(
                verdict.starts_with(ADMITTED_PREFIX),
                class == ADMITTED_CLASS,
                "{id}: {class} -> {verdict}"
            );
        }
    }
}

#[test]
fn test_icon_eu_flux_points_admitted_boundaries_follow_the_schedule() {
    let decision = parse(DECISION_PATH);
    let evidence = parse(EVIDENCE_PATH);
    let schedule = integers(&evidence["real"]["schedules"]["2026121500"]);
    assert_eq!(
        integers(&decision["observed_schedules"]["2026121500"]),
        schedule
    );
    let admitted = admitted_boundaries(&schedule);
    assert_eq!(
        integers(&decision["main_cycle_admitted_boundaries_h"]),
        admitted
    );
    for rejected in [0, 1, 77, 78, 81, 117, 120] {
        assert!(!admitted.contains(&rejected), "{rejected} h admitted");
    }
    assert_eq!(admitted.first(), Some(&2));
    assert!(admitted.contains(&76) && admitted.contains(&84) && admitted.contains(&114));
}

#[test]
fn test_icon_eu_flux_points_hand_off_every_derived_field() {
    let decision = parse(DECISION_PATH);
    let follow_ups: BTreeSet<u64> = integers(&decision["follow_up_issues"])
        .into_iter()
        .collect();
    assert!(!follow_ups.is_empty());
    let derived = decision["derived_fields"].as_array().expect("derived");
    let ids: BTreeSet<&str> = derived
        .iter()
        .map(|item| text(item, "canonical_id"))
        .collect();
    let decision_233 = parse(DECISION_233_PATH);
    let expected: BTreeSet<&str> = decision_233["derived_fields"]
        .as_array()
        .expect("#233 derived")
        .iter()
        .map(|item| text(item, "canonical_id"))
        .collect();
    assert_eq!(ids, expected);
    for item in derived {
        let blockers: BTreeSet<u64> = integers(&item["blocker_issues"]).into_iter().collect();
        assert!(!blockers.contains(&OWNING_ISSUE), "{item}");
        assert!(!blockers.is_disjoint(&follow_ups), "{item}");
    }
}
