//! Identity checks for frozen FLEXPART direct-routine reports (#118, #186, #120).
//!
//! Each report freezes the output of pinned FLEXPART 11.2 routines executed on
//! a controlled case. Tests and validation tools load it through
//! [`load_report`], which rejects a report of another release, pin or family.

use serde_json::Value;
use thiserror::Error;

/// Release prefix of oracle implementation identities.
pub const RELEASE_LABEL: &str = "FLEXPART-11.2";
/// Release named by every accepted report.
pub const RELEASE_VERSION: &str = "11.2";
const REPORT_SCHEMA_VERSION: u64 = 2;
const RELEASE_MANIFEST: &str = include_str!("../../reference/flexpart-11.2.json");

/// Oracle report that does not carry the pinned release identity.
#[derive(Debug, Clone, Error, PartialEq, Eq)]
#[error("oracle report contradicts the pinned {RELEASE_LABEL} identity: {reason}")]
pub struct ReportIdentityError {
    /// The violated identity rule.
    pub reason: &'static str,
}

/// Pinned commit of the bundled FLEXPART 11.2 release manifest.
///
/// # Panics
/// Panics only if the bundled manifest compiled into the crate is malformed,
/// which is a broken checkout of this repository.
#[must_use]
pub fn pinned_commit() -> String {
    let manifest: Value = serde_json::from_str(RELEASE_MANIFEST)
        .expect("bundled FLEXPART reference manifest is valid JSON");
    manifest["pinned_commit"]
        .as_str()
        .expect("bundled FLEXPART reference manifest has a pinned commit")
        .to_string()
}

/// Reject a report that does not carry the pinned release identity.
///
/// `family` is the inventory family id the report must carry.
///
/// # Errors
/// Returns [`ReportIdentityError`] for a wrong schema version, pin, release,
/// family or an unclean oracle checkout.
pub fn validate_report(report: &Value, family: &str) -> Result<(), ReportIdentityError> {
    let provenance = &report["provenance"];
    let clean = provenance
        .get("checkout_clean")
        .or_else(|| provenance.get("checkout_clean_before_after"));
    for (accepted, reason) in [
        (
            report["schema"]["version"].as_u64() == Some(REPORT_SCHEMA_VERSION),
            "unexpected report schema version",
        ),
        (
            provenance["pinned_commit"].as_str() == Some(pinned_commit().as_str()),
            "oracle pinned commit belongs to another release",
        ),
        (
            clean.and_then(Value::as_bool) == Some(true),
            "oracle checkout was not clean",
        ),
        (
            provenance["reference_version"].as_str() == Some(RELEASE_VERSION)
                && report["family"].as_str() == Some(family),
            "report has the wrong release or family",
        ),
    ] {
        if !accepted {
            return Err(ReportIdentityError { reason });
        }
    }
    Ok(())
}

/// Load a frozen report and verify its release identity.
///
/// # Panics
/// Panics on an unreadable or malformed report or an identity contradiction;
/// this helper serves tests and validation tools that must fail closed.
#[must_use]
pub fn load_report(path: &str, family: &str) -> Value {
    let bytes = std::fs::read(path).unwrap_or_else(|error| panic!("oracle report {path}: {error}"));
    let report: Value = serde_json::from_slice(&bytes).expect("oracle report is JSON");
    validate_report(&report, family).unwrap_or_else(|error| panic!("{path}: {error}"));
    report
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    const FAMILY: &str = "MET-SHH-118-V2";

    fn report() -> Value {
        json!({
            "schema": {"version": REPORT_SCHEMA_VERSION},
            "family": FAMILY,
            "provenance": {"pinned_commit": pinned_commit(), "checkout_clean": true,
                           "reference_version": RELEASE_VERSION},
        })
    }

    #[test]
    fn test_routine_report_pin_is_the_active_reference() {
        assert_eq!(
            pinned_commit(),
            crate::reference::ReferenceManifest::bundled()
                .expect("bundled manifest")
                .pinned_commit
        );
    }

    #[test]
    fn test_routine_report_rejects_every_foreign_identity() {
        assert_eq!(validate_report(&report(), FAMILY), Ok(()));
        assert!(validate_report(&report(), "MET-INTW-186-V2").is_err());
        for (pointer, foreign) in [
            ("/schema/version", json!(1)),
            ("/family", json!(null)),
            ("/provenance/pinned_commit", json!("0".repeat(40))),
            ("/provenance/checkout_clean", json!(false)),
            ("/provenance/reference_version", json!("11.1")),
        ] {
            let mut mixed = report();
            *mixed.pointer_mut(pointer).expect("known field") = foreign;
            assert!(validate_report(&mixed, FAMILY).is_err(), "{pointer}");
        }
    }
}
