//! Which route a case takes, and what the registration binds to the canonical one (#520).
//!
//! The revised PBL cases run on the canonical production route. The diagnostic route stays for the cases that have
//! no weather for the canonical one (#682), and for a revised case only if the command names it.

use anyhow::{Context, Result};
use flexpart_gpu::content_digest::sha256_hex;
use serde::Deserialize;
use std::{collections::BTreeMap, fs, path::Path};

/// Cases, datasets and bindings of the canonical route.
pub(super) const REGISTRATION: &str = "fixtures/corpus/canonical-route-520-v1/registration.json";

/// Route names of the option `--route`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum Route {
    Canonical,
    /// `run_legacy_diagnostic_timestep`, or the isolated kernel for the analytical case.
    Diagnostic,
}

impl Route {
    pub(super) fn named(name: &str) -> Result<Self, String> {
        match name {
            "canonical" => Ok(Self::Canonical),
            "legacy-diagnostic" => Ok(Self::Diagnostic),
            other => Err(format!(
                "--route is canonical or legacy-diagnostic, not {other}"
            )),
        }
    }

    /// Route of `case_id`. A registered case never takes the diagnostic route by itself.
    pub(super) fn of_case(
        case_id: &str,
        requested: Option<Self>,
        registration: &Registration,
    ) -> Result<Self, String> {
        let is_registered = registration.cases.contains_key(case_id);
        match requested {
            Some(Self::Canonical) if !is_registered => {
                Err(format!("{case_id} has no registered canonical run"))
            }
            Some(route) => Ok(route),
            None if is_registered => Ok(Self::Canonical),
            None => Ok(Self::Diagnostic),
        }
    }
}

/// What a run on the canonical route has to use.
#[derive(Deserialize)]
#[cfg_attr(not(feature = "eccodes"), allow(dead_code))] // only a build with ecCodes runs this route
pub(super) struct Registration {
    pub(super) route: RouteNames,
    pub(super) cases: BTreeMap<String, RegisteredCase>,
    /// Hash of the registration itself.
    #[serde(skip)]
    pub(super) sha256: String,
}

#[derive(Deserialize)]
#[cfg_attr(not(feature = "eccodes"), allow(dead_code))]
pub(super) struct RouteNames {
    pub(super) execution_path: String,
    pub(super) receipt_schema: String,
}

#[derive(Deserialize)]
#[cfg_attr(not(feature = "eccodes"), allow(dead_code))]
pub(super) struct RegisteredCase {
    pub(super) case_sha256: String,
    pub(super) dataset: RegisteredDataset,
}

#[derive(Deserialize)]
#[cfg_attr(not(feature = "eccodes"), allow(dead_code))]
pub(super) struct RegisteredDataset {
    pub(super) id: String,
    /// Manifest below the repository root.
    pub(super) path: String,
    pub(super) dataset_sha256: String,
}

impl Registration {
    pub(super) fn read(root: &Path) -> Result<Self> {
        let text = fs::read_to_string(root.join(REGISTRATION)).context(REGISTRATION)?;
        let registration: Self = serde_json::from_str(&text).context(REGISTRATION)?;
        Ok(Self {
            sha256: text_sha256(&text),
            ..registration
        })
    }
}

/// Hash of the text with LF line ends, as the evidence gate forms it.
pub(super) fn text_sha256(text: &str) -> String {
    sha256_hex(text.replace("\r\n", "\n").as_bytes())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_registered_case_takes_the_diagnostic_route_only_by_name() {
        let root = Path::new(env!("CARGO_MANIFEST_DIR"));
        let registration = Registration::read(root).expect("registration");
        assert_eq!(registration.cases.len(), 3);
        let of = |case, requested| Route::of_case(case, requested, &registration);
        for case in registration.cases.keys() {
            assert_eq!(of(case, None), Ok(Route::Canonical));
            assert_eq!(of(case, Some(Route::Canonical)), Ok(Route::Canonical));
            assert_eq!(of(case, Some(Route::Diagnostic)), Ok(Route::Diagnostic));
        }
        assert_eq!(of("WIND-UNI-002", None), Ok(Route::Diagnostic));
        let error = of("WIND-UNI-002", Some(Route::Canonical)).expect_err("no dataset");
        assert!(error.contains("no registered canonical run"), "{error}");
        assert_eq!(Route::named("canonical"), Ok(Route::Canonical));
        assert_eq!(Route::named("legacy-diagnostic"), Ok(Route::Diagnostic));
        assert!(Route::named("legacy").is_err());
    }
}
