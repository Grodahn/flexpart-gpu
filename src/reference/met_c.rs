//! Explicit FLEXPART reference selection for the MET-C precipitation references (#372).
//!
//! #334 re-executed the #202 member mapping, the #119 precipitation time
//! sampling and the #211 GRIB2 CP reader harness on FLEXPART 11.2 and froze
//! the results as new versioned artifacts; #346 then rejected the
//! `fe712-grib2-eccodes-2.24.2` GRIB2 CP class for every 11.2-bound run and
//! comparison. The 11.1 artifacts stay byte-identical. A consumer binds either
//! the 11.1 artifacts or their 11.2 successors, never a mixture.
//!
//! The repository's active legacy validation reference remains 11.1 until #327
//! activates the target (`docs/reference-environment.md`), so an unset
//! selection replays 11.1. The target is selected explicitly with
//! `FLEXPART_GPU_MET_C_REFERENCE=11.2`. Every other value, including an empty
//! string, is rejected rather than defaulted. Consumers name their v1 and v2
//! artifacts themselves so that the #319 inventory scan attributes them.

use thiserror::Error;

/// Environment variable that explicitly selects the MET-C reference artifacts.
pub const MET_C_REFERENCE_ENV: &str = "FLEXPART_GPU_MET_C_REFERENCE";

/// 11.2 location of the precipitation reader negative-value clip that the
/// frozen #216 decision cites for 11.1 as `src/windfields_mod.f90:2335-2348`.
///
/// FLEXPART 11.2 `readwind_ecmwf` keeps the same clip (`lt.0. -> 0.`) for
/// LSP (line 2160) and CP (line 2171); only `mark_precip_field` was added and
/// the 11.1 CP divisor was removed (#334/#346). The #216 artifact is not
/// regenerated; this crosswalk is its 11.2 consumer binding.
pub const PRECIPITATION_READER_CLIP_11_2: &str = "src/windfields_mod.f90:2152-2173";
/// Git blob of `src/windfields_mod.f90` at the 11.2 pin, as recorded by the
/// #334 confirmation, to which [`PRECIPITATION_READER_CLIP_11_2`] refers.
pub const WINDFIELDS_MOD_BLOB_11_2: &str = "2bcb60895dabd2aa4cdc416927005f55504d212d";

/// FLEXPART release whose MET-C oracle artifacts a consumer binds.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum MetCReference {
    /// Immutable FLEXPART 11.1 artifacts (`precipitation-temporal-v1`, ...).
    Historical11_1,
    /// FLEXPART 11.2 successors frozen by #334 and the #346 admission.
    Target11_2,
}

/// Rejected MET-C reference selection.
#[derive(Debug, Clone, Error, PartialEq, Eq)]
pub enum MetCReferenceError {
    /// The selection names no registered MET-C reference.
    #[error("unsupported {MET_C_REFERENCE_ENV} selection {value:?}; expected 11.1 or 11.2")]
    Unsupported {
        /// The rejected selection value.
        value: String,
    },
}

impl MetCReference {
    /// Parse an explicit selection value (`11.1` or `11.2`).
    ///
    /// # Errors
    /// Returns [`MetCReferenceError::Unsupported`] for any other value.
    pub fn parse(value: &str) -> Result<Self, MetCReferenceError> {
        match value {
            "11.1" => Ok(Self::Historical11_1),
            "11.2" => Ok(Self::Target11_2),
            other => Err(MetCReferenceError::Unsupported {
                value: other.to_string(),
            }),
        }
    }

    /// Resolve the selection from [`MET_C_REFERENCE_ENV`].
    ///
    /// An unset variable selects the active legacy reference 11.1.
    ///
    /// # Errors
    /// Returns [`MetCReferenceError::Unsupported`] for an invalid or
    /// non-Unicode value.
    pub fn from_env() -> Result<Self, MetCReferenceError> {
        match std::env::var(MET_C_REFERENCE_ENV) {
            Err(std::env::VarError::NotPresent) => Ok(Self::Historical11_1),
            Ok(value) => Self::parse(&value),
            Err(std::env::VarError::NotUnicode(_)) => Err(MetCReferenceError::Unsupported {
                value: "<non-unicode>".to_string(),
            }),
        }
    }

    /// FLEXPART release version (`11.1` or `11.2`).
    #[must_use]
    pub const fn version(self) -> &'static str {
        match self {
            Self::Historical11_1 => "11.1",
            Self::Target11_2 => "11.2",
        }
    }

    /// Bundled pin manifest of the selected FLEXPART release.
    #[must_use]
    pub const fn manifest_path(self) -> &'static str {
        match self {
            Self::Historical11_1 => "reference/flexpart-11.1.json",
            Self::Target11_2 => "reference/flexpart-11.2.json",
        }
    }

    /// Pinned oracle identity of the `numpf=1` `interpol_rain` replay.
    #[must_use]
    pub const fn interpol_rain_implementation_id(self) -> &'static str {
        match self {
            Self::Historical11_1 => "FLEXPART-11.1 interpol_rain numpf=1",
            Self::Target11_2 => "FLEXPART-11.2 interpol_rain numpf=1",
        }
    }

    /// Choose the historical or the target value for this selection.
    #[must_use]
    pub fn select<T>(self, historical: T, target: T) -> T {
        match self {
            Self::Historical11_1 => historical,
            Self::Target11_2 => target,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_met_c_reference_parse_accepts_only_registered_releases() {
        assert_eq!(
            MetCReference::parse("11.1"),
            Ok(MetCReference::Historical11_1)
        );
        assert_eq!(MetCReference::parse("11.2"), Ok(MetCReference::Target11_2));
        for rejected in ["", "11", "11.3", " 11.2", "11.2 ", "target", "latest"] {
            assert!(
                MetCReference::parse(rejected).is_err(),
                "{rejected:?} must fail closed"
            );
        }
    }

    #[test]
    fn test_met_c_reference_binds_one_release_per_selection() {
        let historical = MetCReference::Historical11_1;
        let target = MetCReference::Target11_2;
        assert_eq!(historical.version(), "11.1");
        assert_eq!(target.version(), "11.2");
        assert!(historical.manifest_path().ends_with("flexpart-11.1.json"));
        assert!(target.manifest_path().ends_with("flexpart-11.2.json"));
        assert!(target
            .interpol_rain_implementation_id()
            .starts_with("FLEXPART-11.2 "));
        assert_eq!(historical.select(1, 2), 1);
        assert_eq!(target.select(1, 2), 2);
    }
}
