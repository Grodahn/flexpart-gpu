//! Admission of the frozen FLEXPART 11.2 evidence behind the M1 test consumers.
//!
//! #320 executed the frozen M1 case `M1-ERA5-DET-320` on FLEXPART 11.2; #325
//! recorded the paired candidate evidence against it. Consumers admit the run
//! identity here before they read an artifact. Reference binding is provenance
//! only: it is not a scientific M1 acceptance.

use serde_json::{json, Value};
use thiserror::Error;

use super::routine_report::pinned_commit;
use crate::gpu::vertical::sha256_hex;

/// Canonical M1 case executed by the original.
pub(crate) const CASE_ID: &str = "M1-ERA5-DET-320";
/// FLEXPART release of the frozen original.
pub(crate) const VERSION: &str = "11.2";

/// Frozen evidence that contradicts the pinned original run.
#[derive(Debug, Clone, Error, PartialEq, Eq)]
#[error("M1 evidence contradicts the pinned FLEXPART {VERSION} run: {0}")]
pub(crate) struct M1ReferenceError(String);

fn require(condition: bool, reason: &str) -> Result<(), M1ReferenceError> {
    condition
        .then_some(())
        .ok_or_else(|| M1ReferenceError(reason.to_string()))
}

fn parse_json(bytes: &[u8], label: &str) -> Result<Value, M1ReferenceError> {
    serde_json::from_slice(bytes)
        .map_err(|error| M1ReferenceError(format!("{label} is not JSON: {error}")))
}

/// Admit a frozen original run: case, pin, clean source and run manifest.
///
/// The #320 handoff must bind the run manifest.
pub(crate) fn admit_run(
    case: &[u8],
    manifest: &[u8],
    handoff: &[u8],
) -> Result<AdmittedRun, M1ReferenceError> {
    let run = parse_json(manifest, "run manifest")?;
    let case_document = parse_json(case, "case")?;
    let declared = &run["cases"][0];
    require(
        run["schema"] == json!({"id":"flexpart-gpu.run-manifest","version":1}),
        "run manifest schema",
    )?;
    require(
        case_document["case_id"] == CASE_ID && declared["case_id"] == CASE_ID,
        "case id belongs to another release",
    )?;
    require(
        declared["case_manifest_sha256"] == sha256_hex(case),
        "case bytes differ from the executed case",
    )?;
    require(
        run["oracle"]["pinned_commit"] == pinned_commit()
            && run["oracle"]["worktree_dirty"] == false,
        "original run pin or source state",
    )?;
    let handoff = parse_json(handoff, "reference handoff")?;
    require(
        handoff["schema"] == "flexpart-gpu.m1-reference-handoff.v1"
            && handoff["reference"]["version"] == VERSION
            && handoff["reference"]["pinned_commit"] == pinned_commit()
            && handoff["case"]["successor_case_id"] == CASE_ID
            && handoff["build"]["oracle_executable_sha256"] == run["oracle"]["executable_sha256"],
        "#320 handoff identity",
    )?;
    require(
        handoff["run_manifest_sha256"] == sha256_hex(manifest),
        "#320 handoff does not bind this run manifest",
    )?;
    Ok(AdmittedRun {
        artifacts: handoff["artifacts"].clone(),
        run,
    })
}

/// Admit the #325 rebaseline handoff and bind it to the #320 handoff.
///
/// Only an unaccepted scientific verdict is admissible: this binding never
/// upgrades the recorded `INPUT_MISMATCH`.
pub(crate) fn admit_rebaseline(
    handoff: &[u8],
    manifest: &[u8],
    reference_handoff: &[u8],
) -> Result<AdmittedRebaseline, M1ReferenceError> {
    let document = parse_json(handoff, "rebaseline handoff")?;
    let run = parse_json(manifest, "rebaseline run manifest")?;
    require(
        document["schema"] == "flexpart-gpu.m1-rebaseline-11.2-handoff.v1"
            && document["case_id"] == CASE_ID
            && document["reference"]["version"] == VERSION
            && document["reference"]["pinned_commit"] == pinned_commit()
            && document["input_equivalence_verdict"] == "INPUT_MISMATCH"
            && document["scientific_m1_verdict"] == "NOT_ACCEPTED",
        "#325 handoff identity or verdict",
    )?;
    require(
        document["artifacts"]["run-manifest.json"] == sha256_hex(manifest)
            && run["cases"][0]["case_id"] == CASE_ID
            && run["oracle"]["pinned_commit"] == pinned_commit(),
        "#325 run manifest",
    )?;
    let expected = json!(sha256_hex(reference_handoff));
    let executions = run["executions"].as_array().cloned().unwrap_or_default();
    let candidates: Vec<_> = executions
        .iter()
        .filter(|row| row["role"] == "candidate")
        .collect();
    require(
        !candidates.is_empty()
            && candidates.iter().all(|row| {
                row["attribution"] == "VERIFIED"
                    && row["inputs_sha256"]["reference/m1-reference-11.2-v1/handoff.json"]
                        == expected
            }),
        "#325 candidate executions do not consume this #320 handoff",
    )?;
    Ok(AdmittedRebaseline {
        artifacts: document["artifacts"].clone(),
    })
}

/// Original run whose case, pin and manifest were admitted.
#[derive(Debug, Clone)]
pub(crate) struct AdmittedRun {
    run: Value,
    artifacts: Value,
}

impl AdmittedRun {
    /// The admitted run manifest.
    pub(crate) fn manifest(&self) -> &Value {
        &self.run
    }

    /// Verified execution record of one observation mode.
    ///
    /// The #320 traces come from its `-O0 -g` observation build, which the
    /// manifest records as a `validation` execution with an executable digest
    /// distinct from the pristine original.
    pub(crate) fn execution(&self, mode: &str) -> Result<&Value, M1ReferenceError> {
        let matching: Vec<_> = self
            .executions()
            .filter(|row| row["realization"]["mode"] == mode)
            .collect();
        let [execution] = matching[..] else {
            return Err(M1ReferenceError("missing or duplicate execution".into()));
        };
        require(
            execution["attribution"] == "VERIFIED"
                && execution["case_id"] == CASE_ID
                && execution["oracle_revision"] == pinned_commit()
                && execution["oracle_executable_sha256"].is_string()
                && execution["role"] == "validation"
                && execution["oracle_executable_sha256"] != self.run["oracle"]["executable_sha256"],
            "execution role, attribution or executable",
        )?;
        Ok(execution)
    }

    /// Require an artifact to be bound by the admitted run, through both the
    /// #320 handoff and the publishing execution of the same run manifest.
    pub(crate) fn require_output(&self, name: &str, bytes: &[u8]) -> Result<(), M1ReferenceError> {
        let actual = json!(sha256_hex(bytes));
        let published = format!("fixture/{name}");
        require(
            self.artifacts[name] == actual
                && self.executions().any(|row| {
                    row["realization"]["mode"] == "publish"
                        && row["attribution"] == "VERIFIED"
                        && row["outputs_sha256"][&published] == actual
                }),
            "artifact bytes are not bound by this original run",
        )
    }

    fn executions(&self) -> impl Iterator<Item = &Value> {
        self.run["executions"].as_array().into_iter().flatten()
    }
}

/// #325 candidate evidence bound to the #320 reference.
#[derive(Debug, Clone)]
pub(crate) struct AdmittedRebaseline {
    artifacts: Value,
}

impl AdmittedRebaseline {
    /// Require a rebaseline artifact to match the digest in the #325 handoff.
    pub(crate) fn require_artifact(
        &self,
        name: &str,
        bytes: &[u8],
    ) -> Result<(), M1ReferenceError> {
        require(
            self.artifacts[name] == sha256_hex(bytes),
            "artifact bytes are not bound by the #325 handoff",
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const TRACE_MODE: &str = "trajectory/trace";

    struct Synthetic {
        case: Vec<u8>,
        manifest: Value,
        handoff: Value,
    }

    impl Synthetic {
        fn new() -> Self {
            let case = serde_json::to_vec(&json!({"case_id": CASE_ID})).unwrap();
            let execution = |mode: &str, executable: &str, outputs: Value| {
                json!({"realization":{"mode":mode},"role":"validation","attribution":"VERIFIED",
                    "case_id":CASE_ID,"oracle_revision":pinned_commit(),
                    "oracle_executable_sha256":executable,"outputs_sha256":outputs})
            };
            let digest = sha256_hex(b"trace");
            let manifest = json!({"schema":{"id":"flexpart-gpu.run-manifest","version":1},
            "cases":[{"case_id":CASE_ID,"case_manifest_sha256":sha256_hex(&case)}],
            "oracle":{"pinned_commit":pinned_commit(),"worktree_dirty":false,
                "executable_sha256":"pristine"},
            "executions":[
                execution(TRACE_MODE, "observer", json!({})),
                execution("publish", "none", json!({"fixture/trajectory/frozen-trace.txt":digest})),
            ]});
            let handoff = json!({"schema":"flexpart-gpu.m1-reference-handoff.v1",
                "reference":{"version":VERSION,"pinned_commit":pinned_commit()},
                "case":{"successor_case_id":CASE_ID},
                "build":{"oracle_executable_sha256":"pristine"},
                "artifacts":{"trajectory/frozen-trace.txt":digest}});
            Self {
                case,
                manifest,
                handoff,
            }
        }

        fn admit(&self) -> Result<AdmittedRun, M1ReferenceError> {
            let manifest = serde_json::to_vec(&self.manifest).unwrap();
            let mut handoff = self.handoff.clone();
            if handoff.get("run_manifest_sha256").is_none() {
                handoff["run_manifest_sha256"] = json!(sha256_hex(&manifest));
            }
            admit_run(
                &self.case,
                &manifest,
                &serde_json::to_vec(&handoff).unwrap(),
            )
        }
    }

    fn trace_bound(run: &AdmittedRun, bytes: &[u8]) -> bool {
        run.require_output("trajectory/frozen-trace.txt", bytes)
            .is_ok()
    }

    #[test]
    fn test_m1_reference_admits_only_bound_bytes() {
        let run = Synthetic::new().admit().unwrap();
        run.execution(TRACE_MODE).unwrap();
        assert!(run.execution("missing").is_err());
        assert!(trace_bound(&run, b"trace"));
        assert!(!trace_bound(&run, b"other"));
    }

    #[test]
    fn test_m1_reference_rejects_tampered_run_identity() {
        for (pointer, wrong) in [
            ("/oracle/pinned_commit", json!("0")),
            ("/oracle/worktree_dirty", json!(true)),
            ("/cases/0/case_id", json!("M1-ERA5-DET-000")),
            ("/cases/0/case_manifest_sha256", json!("0")),
            ("/schema/version", json!(2)),
        ] {
            let mut evidence = Synthetic::new();
            *evidence.manifest.pointer_mut(pointer).unwrap() = wrong;
            assert!(evidence.admit().is_err(), "{pointer}");
        }
        for (field, wrong) in [
            ("attribution", json!("PARTIAL")),
            ("role", json!("candidate")),
            ("oracle_revision", json!("0")),
            ("oracle_executable_sha256", Value::Null),
            ("oracle_executable_sha256", json!("pristine")),
            ("case_id", json!("M1-ERA5-DET-000")),
        ] {
            let mut evidence = Synthetic::new();
            evidence.manifest["executions"][0][field] = wrong;
            let run = evidence.admit().unwrap();
            assert!(run.execution(TRACE_MODE).is_err(), "{field}");
        }
    }

    #[test]
    fn test_m1_reference_requires_the_handoff_receipt() {
        for (pointer, wrong) in [
            ("/schema", json!("other")),
            ("/reference/version", json!("11.1")),
            ("/reference/pinned_commit", json!("0")),
            ("/case/successor_case_id", json!("M1-ERA5-DET-000")),
            ("/build/oracle_executable_sha256", json!("0")),
        ] {
            let mut foreign = Synthetic::new();
            *foreign.handoff.pointer_mut(pointer).unwrap() = wrong;
            assert!(foreign.admit().is_err(), "{pointer}");
        }
        let mut unbound = Synthetic::new();
        unbound.handoff["run_manifest_sha256"] = json!("0");
        assert!(unbound.admit().is_err());
        let mut unpublished = Synthetic::new();
        unpublished.manifest["executions"][1]["outputs_sha256"] = json!({});
        assert!(!trace_bound(&unpublished.admit().unwrap(), b"trace"));
    }

    #[test]
    fn test_m1_reference_keeps_the_rebaseline_unaccepted_and_bound() {
        let reference_handoff = b"reference handoff";
        let manifest = json!({"cases":[{"case_id":CASE_ID}],
            "oracle":{"pinned_commit":pinned_commit()},
            "executions":[{"role":"candidate","attribution":"VERIFIED","inputs_sha256":
                {"reference/m1-reference-11.2-v1/handoff.json":sha256_hex(reference_handoff)}}]});
        let manifest = serde_json::to_vec(&manifest).unwrap();
        let handoff = json!({"schema":"flexpart-gpu.m1-rebaseline-11.2-handoff.v1",
            "case_id":CASE_ID,
            "reference":{"version":"11.2","pinned_commit":pinned_commit()},
            "input_equivalence_verdict":"INPUT_MISMATCH","scientific_m1_verdict":"NOT_ACCEPTED",
            "artifacts":{"run-manifest.json":sha256_hex(&manifest),"a":sha256_hex(b"a")}});
        let admit = |handoff: &Value, bound: &[u8]| {
            admit_rebaseline(&serde_json::to_vec(handoff).unwrap(), &manifest, bound)
        };
        let admitted = admit(&handoff, reference_handoff).unwrap();
        admitted.require_artifact("a", b"a").unwrap();
        assert!(admitted.require_artifact("a", b"b").is_err());
        assert!(admitted.require_artifact("missing", b"a").is_err());
        assert!(admit(&handoff, b"another handoff").is_err());
        for (field, wrong) in [
            ("input_equivalence_verdict", "EQUIVALENT"),
            ("scientific_m1_verdict", "ACCEPTED"),
            ("case_id", "M1-ERA5-DET-000"),
        ] {
            let mut changed = handoff.clone();
            changed[field] = json!(wrong);
            assert!(admit(&changed, reference_handoff).is_err(), "{field}");
        }
    }
}
