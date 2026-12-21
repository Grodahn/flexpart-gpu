//! Explicit FLEXPART reference selection for the frozen M1 test consumers (#374).
//!
//! #320 regenerated the frozen #277 case and its original evidence on FLEXPART
//! 11.2 as the successor case `M1-ERA5-DET-320`; #325 recorded the paired
//! candidate evidence against it. A consumer binds either the immutable 11.1
//! receipts or those 11.2 successors, never a mixture.
//!
//! The selector is the existing `FLEXPART_270_REFERENCE` of the #270 replay, so
//! one variable names one release for the whole M1 chain. Unset replays 11.1
//! until #327 activates the target; every other value than `11.1` or `11.2`,
//! including an empty string, is rejected.
//!
//! Consumers name both fixture paths literally (the reference inventory binds
//! consumers by path). This module chooses one and admits its run identity.
//! Reference binding is provenance only: it is not a scientific M1 acceptance.

use serde_json::{json, Value};
use thiserror::Error;

use super::met_b::MetBReference;
use crate::gpu::vertical::sha256_hex;

/// Environment variable that selects the M1 reference, shared with the #270 replay.
pub(crate) const M1_REFERENCE_ENV: &str = "FLEXPART_270_REFERENCE";

/// FLEXPART release whose frozen M1 evidence a consumer binds.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub(crate) enum M1Reference {
    /// Immutable 11.1 receipts of case `M1-ERA5-DET-277`.
    Historical11_1,
    /// #320/#325 receipts of the successor case `M1-ERA5-DET-320`.
    Target11_2,
}

/// Rejected M1 selection or evidence that contradicts the selected release.
#[derive(Debug, Clone, Error, PartialEq, Eq)]
pub(crate) enum M1ReferenceError {
    /// The selection names no registered M1 reference.
    #[error("unsupported {M1_REFERENCE_ENV} selection {0:?}; expected 11.1 or 11.2")]
    Unsupported(String),
    /// Frozen evidence does not belong to the selected release.
    #[error("M1 evidence contradicts the {version} selection: {reason}")]
    Identity {
        /// Selected release version.
        version: &'static str,
        /// The violated identity rule.
        reason: String,
    },
}

impl M1Reference {
    /// Resolve a selection value; `None` (unset) replays the active 11.1 reference.
    pub(crate) fn resolve(value: Option<&str>) -> Result<Self, M1ReferenceError> {
        match value {
            None | Some("11.1") => Ok(Self::Historical11_1),
            Some("11.2") => Ok(Self::Target11_2),
            Some(other) => Err(M1ReferenceError::Unsupported(other.to_string())),
        }
    }

    /// Resolve the selection from [`M1_REFERENCE_ENV`].
    pub(crate) fn from_env() -> Result<Self, M1ReferenceError> {
        match std::env::var(M1_REFERENCE_ENV) {
            Err(std::env::VarError::NotPresent) => Self::resolve(None),
            Ok(value) => Self::resolve(Some(&value)),
            Err(std::env::VarError::NotUnicode(_)) => {
                Err(M1ReferenceError::Unsupported("<non-unicode>".to_string()))
            }
        }
    }

    /// Choose the historical or the target value for this selection.
    pub(crate) fn select<T>(self, historical: T, target: T) -> T {
        match self {
            Self::Historical11_1 => historical,
            Self::Target11_2 => target,
        }
    }

    /// FLEXPART release version (`11.1` or `11.2`).
    pub(crate) fn version(self) -> &'static str {
        self.select("11.1", "11.2")
    }

    /// Release prefix used in pinned oracle implementation identities.
    pub(crate) fn release_label(self) -> &'static str {
        self.select("FLEXPART-11.1", "FLEXPART-11.2")
    }

    /// Canonical M1 case of this release.
    pub(crate) fn case_id(self) -> &'static str {
        self.select("M1-ERA5-DET-277", "M1-ERA5-DET-320")
    }

    /// Pinned commit of this release's bundled reference manifest.
    pub(crate) fn pinned_commit(self) -> String {
        self.select(MetBReference::Historical11_1, MetBReference::Target11_2)
            .pinned_commit()
    }

    fn require(self, condition: bool, reason: &str) -> Result<(), M1ReferenceError> {
        if condition {
            Ok(())
        } else {
            Err(M1ReferenceError::Identity {
                version: self.version(),
                reason: reason.to_string(),
            })
        }
    }

    fn parse_json(self, bytes: &[u8], label: &str) -> Result<Value, M1ReferenceError> {
        serde_json::from_slice(bytes).map_err(|error| M1ReferenceError::Identity {
            version: self.version(),
            reason: format!("{label} is not JSON: {error}"),
        })
    }

    /// Admit a frozen original run: case, pin, clean source and run manifest.
    ///
    /// The 11.2 selection additionally requires the #320 handoff that binds the
    /// run manifest; the 11.1 receipts predate it and must not carry one.
    pub(crate) fn admit_run(
        self,
        case: &[u8],
        manifest: &[u8],
        handoff: Option<&[u8]>,
    ) -> Result<AdmittedRun, M1ReferenceError> {
        let run = self.parse_json(manifest, "run manifest")?;
        let case_document = self.parse_json(case, "case")?;
        let declared = &run["cases"][0];
        self.require(
            run["schema"] == json!({"id":"flexpart-gpu.run-manifest","version":1}),
            "run manifest schema",
        )?;
        self.require(
            case_document["case_id"] == self.case_id() && declared["case_id"] == self.case_id(),
            "case id belongs to another release",
        )?;
        self.require(
            declared["case_manifest_sha256"] == sha256_hex(case),
            "case bytes differ from the executed case",
        )?;
        self.require(
            run["oracle"]["pinned_commit"] == self.pinned_commit()
                && run["oracle"]["worktree_dirty"] == false,
            "original run pin or source state",
        )?;
        let artifacts = match (self, handoff) {
            (Self::Historical11_1, None) => Value::Null,
            (Self::Target11_2, Some(bytes)) => {
                let handoff = self.parse_json(bytes, "reference handoff")?;
                self.require(
                    handoff["schema"] == "flexpart-gpu.m1-reference-handoff.v1"
                        && handoff["reference"]["version"] == self.version()
                        && handoff["reference"]["pinned_commit"] == self.pinned_commit()
                        && handoff["case"]["successor_case_id"] == self.case_id()
                        && handoff["build"]["oracle_executable_sha256"]
                            == run["oracle"]["executable_sha256"],
                    "#320 handoff identity",
                )?;
                self.require(
                    handoff["run_manifest_sha256"] == sha256_hex(manifest),
                    "#320 handoff does not bind this run manifest",
                )?;
                handoff["artifacts"].clone()
            }
            _ => return Err(self.identity("reference handoff presence")),
        };
        Ok(AdmittedRun {
            reference: self,
            run,
            artifacts,
        })
    }

    fn identity(self, reason: &str) -> M1ReferenceError {
        M1ReferenceError::Identity {
            version: self.version(),
            reason: reason.to_string(),
        }
    }

    /// Admit the #325 rebaseline handoff and bind it to the selected #320 handoff.
    ///
    /// Only an unaccepted scientific verdict is admissible: this binding never
    /// upgrades the recorded `INPUT_MISMATCH`.
    pub(crate) fn admit_rebaseline(
        self,
        handoff: &[u8],
        manifest: &[u8],
        reference_handoff: &[u8],
    ) -> Result<AdmittedRebaseline, M1ReferenceError> {
        self.require(self == Self::Target11_2, "#325 has no 11.1 rebaseline")?;
        let document = self.parse_json(handoff, "rebaseline handoff")?;
        let run = self.parse_json(manifest, "rebaseline run manifest")?;
        self.require(
            document["schema"] == "flexpart-gpu.m1-rebaseline-11.2-handoff.v1"
                && document["case_id"] == self.case_id()
                && document["reference"]["version"] == self.version()
                && document["reference"]["pinned_commit"] == self.pinned_commit()
                && document["input_equivalence_verdict"] == "INPUT_MISMATCH"
                && document["scientific_m1_verdict"] == "NOT_ACCEPTED",
            "#325 handoff identity or verdict",
        )?;
        self.require(
            document["artifacts"]["run-manifest.json"] == sha256_hex(manifest)
                && run["cases"][0]["case_id"] == self.case_id()
                && run["oracle"]["pinned_commit"] == self.pinned_commit(),
            "#325 run manifest",
        )?;
        let expected = json!(sha256_hex(reference_handoff));
        let executions = run["executions"].as_array().cloned().unwrap_or_default();
        let candidates: Vec<_> = executions
            .iter()
            .filter(|row| row["role"] == "candidate")
            .collect();
        self.require(
            !candidates.is_empty()
                && candidates.iter().all(|row| {
                    row["attribution"] == "VERIFIED"
                        && row["inputs_sha256"]["reference/m1-reference-11.2-v1/handoff.json"]
                            == expected
                }),
            "#325 candidate executions do not consume this #320 handoff",
        )?;
        Ok(AdmittedRebaseline {
            reference: self,
            artifacts: document["artifacts"].clone(),
        })
    }
}

/// Original run whose case, pin and manifest match the selected release.
#[derive(Debug, Clone)]
pub(crate) struct AdmittedRun {
    reference: M1Reference,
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
    /// The 11.1 traces came from the pristine executable. #320 traces come from
    /// its `-O0 -g` observation build, which the manifest records as a
    /// `validation` execution with a distinct executable digest.
    pub(crate) fn execution(
        &self,
        historical_mode: &str,
        target_mode: &str,
    ) -> Result<&Value, M1ReferenceError> {
        let mode = self.reference.select(historical_mode, target_mode);
        let matching: Vec<_> = self.run["executions"]
            .as_array()
            .into_iter()
            .flatten()
            .filter(|row| row["realization"]["mode"] == mode)
            .collect();
        let [execution] = matching[..] else {
            return Err(self.reference.identity("missing or duplicate execution"));
        };
        let same_executable =
            execution["oracle_executable_sha256"] == self.run["oracle"]["executable_sha256"];
        self.reference.require(
            execution["attribution"] == "VERIFIED"
                && execution["case_id"] == self.reference.case_id()
                && execution["oracle_revision"] == self.reference.pinned_commit()
                && execution["oracle_executable_sha256"].is_string()
                && execution["role"] == self.reference.select("oracle", "validation")
                && same_executable == self.reference.select(true, false),
            "execution role, attribution or executable",
        )?;
        Ok(execution)
    }

    /// Require an artifact to be bound by the admitted run.
    ///
    /// 11.1 binds it as output of the named execution, 11.2 through both the
    /// #320 handoff and the publishing execution of the same run manifest.
    pub(crate) fn require_output(
        &self,
        historical: (&str, &str),
        target: &str,
        bytes: &[u8],
    ) -> Result<(), M1ReferenceError> {
        let actual = json!(sha256_hex(bytes));
        let bound = match self.reference {
            M1Reference::Historical11_1 => {
                let (mode, name) = historical;
                self.execution(mode, "")?["outputs_sha256"][name] == actual
            }
            M1Reference::Target11_2 => {
                let published = format!("fixture/{target}");
                self.artifacts[target] == actual
                    && self.run["executions"]
                        .as_array()
                        .into_iter()
                        .flatten()
                        .any(|row| {
                            row["realization"]["mode"] == "publish"
                                && row["attribution"] == "VERIFIED"
                                && row["outputs_sha256"][&published] == actual
                        })
            }
        };
        self.reference
            .require(bound, "artifact bytes are not bound by this original run")
    }
}

/// #325 candidate evidence bound to the selected #320 reference.
#[derive(Debug, Clone)]
pub(crate) struct AdmittedRebaseline {
    reference: M1Reference,
    artifacts: Value,
}

impl AdmittedRebaseline {
    /// Require a rebaseline artifact to match the digest in the #325 handoff.
    pub(crate) fn require_artifact(
        &self,
        name: &str,
        bytes: &[u8],
    ) -> Result<(), M1ReferenceError> {
        self.reference.require(
            self.artifacts[name] == sha256_hex(bytes),
            "artifact bytes are not bound by the #325 handoff",
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const BOTH: [M1Reference; 2] = [M1Reference::Historical11_1, M1Reference::Target11_2];

    struct Synthetic {
        case: Vec<u8>,
        manifest: Value,
        handoff: Option<Value>,
    }

    impl Synthetic {
        fn new(reference: M1Reference) -> Self {
            let case = serde_json::to_vec(&json!({"case_id": reference.case_id()})).unwrap();
            let execution = |mode: &str, role: &str, executable: &str, outputs: Value| {
                json!({"realization":{"mode":mode},"role":role,"attribution":"VERIFIED",
                    "case_id":reference.case_id(),"oracle_revision":reference.pinned_commit(),
                    "oracle_executable_sha256":executable,"outputs_sha256":outputs})
            };
            let digest = sha256_hex(b"trace");
            let executions = reference.select(
                vec![execution(
                    "trace",
                    "oracle",
                    "pristine",
                    json!({"frozen-trace.txt":digest}),
                )],
                vec![
                    execution("trajectory/trace", "validation", "observer", json!({})),
                    execution(
                        "publish",
                        "validation",
                        "none",
                        json!({"fixture/trajectory/frozen-trace.txt":digest}),
                    ),
                ],
            );
            let manifest = json!({"schema":{"id":"flexpart-gpu.run-manifest","version":1},
                "cases":[{"case_id":reference.case_id(),"case_manifest_sha256":sha256_hex(&case)}],
                "oracle":{"pinned_commit":reference.pinned_commit(),"worktree_dirty":false,
                    "executable_sha256":"pristine"},
                "executions":executions});
            let handoff = (reference == M1Reference::Target11_2).then(|| {
                json!({"schema":"flexpart-gpu.m1-reference-handoff.v1",
                    "reference":{"version":"11.2","pinned_commit":reference.pinned_commit()},
                    "case":{"successor_case_id":reference.case_id()},
                    "build":{"oracle_executable_sha256":"pristine"},
                    "artifacts":{"trajectory/frozen-trace.txt":digest}})
            });
            Self {
                case,
                manifest,
                handoff,
            }
        }

        fn admit(&self, reference: M1Reference) -> Result<AdmittedRun, M1ReferenceError> {
            let manifest = serde_json::to_vec(&self.manifest).unwrap();
            let handoff = self.handoff.clone().map(|mut handoff| {
                if handoff.get("run_manifest_sha256").is_none() {
                    handoff["run_manifest_sha256"] = json!(sha256_hex(&manifest));
                }
                serde_json::to_vec(&handoff).unwrap()
            });
            reference.admit_run(&self.case, &manifest, handoff.as_deref())
        }
    }

    fn trace_bound(run: &AdmittedRun, bytes: &[u8]) -> bool {
        run.require_output(
            ("trace", "frozen-trace.txt"),
            "trajectory/frozen-trace.txt",
            bytes,
        )
        .is_ok()
    }

    #[test]
    fn test_m1_reference_unset_is_historical_and_invalid_fails_closed() {
        assert_eq!(M1Reference::resolve(None), Ok(M1Reference::Historical11_1));
        for reference in BOTH {
            assert_eq!(
                M1Reference::resolve(Some(reference.version())),
                Ok(reference)
            );
        }
        for rejected in ["", "11", "11.2 ", "v11.2", "11.3", "target"] {
            assert_eq!(
                M1Reference::resolve(Some(rejected)),
                Err(M1ReferenceError::Unsupported(rejected.to_string()))
            );
        }
        assert_ne!(BOTH[0].pinned_commit(), BOTH[1].pinned_commit());
    }

    #[test]
    fn test_m1_reference_admits_only_its_own_release() {
        for reference in BOTH {
            let evidence = Synthetic::new(reference);
            let run = evidence.admit(reference).unwrap();
            run.execution("trace", "trajectory/trace").unwrap();
            assert!(trace_bound(&run, b"trace"));
            assert!(!trace_bound(&run, b"other"));
            let other = BOTH[usize::from(reference == BOTH[0])];
            assert!(evidence.admit(other).is_err());
        }
    }

    #[test]
    fn test_m1_reference_rejects_tampered_run_identity() {
        for reference in BOTH {
            for (pointer, wrong) in [
                ("/oracle/pinned_commit", json!("0")),
                ("/oracle/worktree_dirty", json!(true)),
                ("/cases/0/case_id", json!("M1-ERA5-DET-000")),
                ("/cases/0/case_manifest_sha256", json!("0")),
                ("/schema/version", json!(2)),
            ] {
                let mut evidence = Synthetic::new(reference);
                *evidence.manifest.pointer_mut(pointer).unwrap() = wrong;
                assert!(evidence.admit(reference).is_err(), "{pointer}");
            }
            for (field, wrong) in [
                ("attribution", json!("PARTIAL")),
                ("role", json!("candidate")),
                ("oracle_revision", json!("0")),
                ("oracle_executable_sha256", Value::Null),
                ("case_id", json!("M1-ERA5-DET-000")),
            ] {
                let mut evidence = Synthetic::new(reference);
                evidence.manifest["executions"][0][field] = wrong;
                let run = evidence.admit(reference).unwrap();
                assert!(
                    run.execution("trace", "trajectory/trace").is_err(),
                    "{field}"
                );
            }
        }
    }

    #[test]
    fn test_m1_reference_requires_the_handoff_receipt() {
        let target = M1Reference::Target11_2;
        let mut missing = Synthetic::new(target);
        missing.handoff = None;
        assert!(missing.admit(target).is_err());
        let mut foreign = Synthetic::new(target);
        foreign.handoff.as_mut().unwrap()["run_manifest_sha256"] = json!("0");
        assert!(foreign.admit(target).is_err());
        let mut unpublished = Synthetic::new(target);
        unpublished.manifest["executions"][1]["outputs_sha256"] = json!({});
        assert!(!trace_bound(&unpublished.admit(target).unwrap(), b"trace"));
        let mut historical = Synthetic::new(M1Reference::Historical11_1);
        historical.handoff = Synthetic::new(target).handoff;
        assert!(historical.admit(M1Reference::Historical11_1).is_err());
    }

    #[test]
    fn test_m1_reference_keeps_the_rebaseline_unaccepted_and_bound() {
        let target = M1Reference::Target11_2;
        let reference_handoff = b"reference handoff";
        let manifest = json!({"cases":[{"case_id":target.case_id()}],
            "oracle":{"pinned_commit":target.pinned_commit()},
            "executions":[{"role":"candidate","attribution":"VERIFIED","inputs_sha256":
                {"reference/m1-reference-11.2-v1/handoff.json":sha256_hex(reference_handoff)}}]});
        let manifest = serde_json::to_vec(&manifest).unwrap();
        let handoff = json!({"schema":"flexpart-gpu.m1-rebaseline-11.2-handoff.v1",
            "case_id":target.case_id(),
            "reference":{"version":"11.2","pinned_commit":target.pinned_commit()},
            "input_equivalence_verdict":"INPUT_MISMATCH","scientific_m1_verdict":"NOT_ACCEPTED",
            "artifacts":{"run-manifest.json":sha256_hex(&manifest),"a":sha256_hex(b"a")}});
        let admit = |handoff: &Value, reference: M1Reference, bound: &[u8]| {
            reference.admit_rebaseline(&serde_json::to_vec(handoff).unwrap(), &manifest, bound)
        };
        let admitted = admit(&handoff, target, reference_handoff).unwrap();
        admitted.require_artifact("a", b"a").unwrap();
        assert!(admitted.require_artifact("a", b"b").is_err());
        assert!(admitted.require_artifact("missing", b"a").is_err());
        assert!(admit(&handoff, target, b"another handoff").is_err());
        assert!(admit(&handoff, M1Reference::Historical11_1, reference_handoff).is_err());
        for (field, wrong) in [
            ("input_equivalence_verdict", "EQUIVALENT"),
            ("scientific_m1_verdict", "ACCEPTED"),
            ("case_id", "M1-ERA5-DET-277"),
        ] {
            let mut changed = handoff.clone();
            changed[field] = json!(wrong);
            assert!(
                admit(&changed, target, reference_handoff).is_err(),
                "{field}"
            );
        }
    }
}
