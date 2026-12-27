//! Native prepared `flex_extract` files as a weather source (#579).
//!
//! The manifest of #578 ([`PreparedDatasetSource::open`]) or the caller declares every file. Nothing is inferred from a file name, a directory or a GRIB
//! header. In particular, parameter 77 is a pressure velocity only because the declaration names
//! the qualified preprocessor and the hash of the file
//! ([decoder](crate::io::prepared_flex_extract)).
//!
//! Only the deterministic transport is supported. Rain is verified, but not decoded. Surface fluxes
//! are decoded if the manifest declares them (#624). The transport does not upload them.

use super::{
    dataset_manifest::{self, DatasetIdentity},
    WeatherError, WeatherInput, WeatherReadError, WeatherSource, WeatherTimeline,
};
use crate::io::prepared_flex_extract::{
    decode_prepared_analysis, PreparedAnalysis, PreparedAnalysisError, PreparedAnalysisProvenance,
};
use crate::meteorology::HorizontalGrid;
use std::{
    collections::BTreeMap,
    path::{Path, PathBuf},
};
use thiserror::Error;

/// One `complete.grib` and everything that its producer declared about it.
#[derive(Debug, Clone, PartialEq)]
pub struct DeclaredAnalysis {
    pub path: PathBuf,
    pub declaration: PreparedAnalysis,
}

/// Unusable declarations. They are found before the first file is decoded.
#[derive(Debug, Error)]
pub enum PreparedDatasetError {
    #[error("dataset manifest {}: {reason}", path.display())]
    Manifest { path: PathBuf, reason: String },
    #[error("the dataset declares no analysis")]
    Empty,
    #[error(transparent)]
    Timeline(#[from] WeatherError),
    #[error("analysis at {epoch} s: {source}")]
    Declaration {
        epoch: i64,
        source: PreparedAnalysisError,
    },
    #[error("analysis at {epoch} s declares another {property} than the first one")]
    Inconsistent { epoch: i64, property: &'static str },
    #[error("analysis at {epoch} s: no file {}", path.display())]
    MissingFile { epoch: i64, path: PathBuf },
}

/// Decodes the declared files one by one. It keeps no decoded data.
pub struct PreparedDatasetSource {
    timeline: WeatherTimeline,
    analyses: Vec<DeclaredAnalysis>,
    identity: Option<DatasetIdentity>,
    provenance: BTreeMap<i64, PreparedAnalysisProvenance>,
}

impl PreparedDatasetSource {
    /// Take all declarations from a `flexpart-gpu.prepared-dataset.v1` manifest (#578).
    ///
    /// # Errors
    /// Rejects another schema, content that does not fit `dataset_sha256`, files outside the folder
    /// of the manifest, and everything that [`new`](Self::new) rejects.
    pub fn open(manifest: &Path) -> Result<Self, PreparedDatasetError> {
        let dataset = dataset_manifest::read(manifest)?;
        let mut source = Self::new(dataset.analyses, dataset.cadence_seconds)?;
        source.identity = Some(dataset.identity);
        Ok(source)
    }

    /// Check all declarations against each other and against the rules of the decoder.
    ///
    /// The content of each file is verified when it is read, before any of its values is used.
    ///
    /// # Errors
    /// Rejects gaps, duplicates and disorder in time, missing files, a preprocessor or grid that
    /// the decoder does not support, and analyses that differ in grid, levels or preprocessor.
    pub fn new(
        analyses: Vec<DeclaredAnalysis>,
        cadence_seconds: i64,
    ) -> Result<Self, PreparedDatasetError> {
        let first = &analyses
            .first()
            .ok_or(PreparedDatasetError::Empty)?
            .declaration;
        let epochs = analyses
            .iter()
            .map(|analysis| analysis.declaration.valid_time_epoch_seconds)
            .collect();
        let timeline = WeatherTimeline::new(epochs, cadence_seconds)?;
        for DeclaredAnalysis { path, declaration } in &analyses {
            let epoch = declaration.valid_time_epoch_seconds;
            for (property, equal) in [
                (
                    "preprocessor",
                    declaration.preprocessor == first.preprocessor,
                ),
                ("horizontal grid", declaration.grid == first.grid),
                (
                    "hybrid coefficient table",
                    declaration.hybrid_a_interface_pa == first.hybrid_a_interface_pa
                        && declaration.hybrid_b_interface == first.hybrid_b_interface,
                ),
                (
                    "surface flux content",
                    declaration.surface_fluxes == first.surface_fluxes,
                ),
            ] {
                if !equal {
                    return Err(PreparedDatasetError::Inconsistent { epoch, property });
                }
            }
            declaration
                .check()
                .map_err(|source| PreparedDatasetError::Declaration { epoch, source })?;
            if !path.is_file() {
                return Err(PreparedDatasetError::MissingFile {
                    epoch,
                    path: path.clone(),
                });
            }
        }
        Ok(Self {
            timeline,
            analyses,
            identity: None,
            provenance: BTreeMap::new(),
        })
    }

    /// The dataset of the manifest, or `None` if the caller declared the files.
    #[must_use]
    pub fn identity(&self) -> Option<&DatasetIdentity> {
        self.identity.as_ref()
    }

    /// All declared analyses, in the order of their times.
    #[must_use]
    pub fn analyses(&self) -> &[DeclaredAnalysis] {
        &self.analyses
    }

    /// Grid of all analyses. It is also the domain of the run.
    #[must_use]
    pub fn grid(&self) -> &HorizontalGrid {
        &self.analyses[0].declaration.grid
    }

    /// Lineage of every analysis that was decoded so far, by validity time.
    #[must_use]
    pub fn provenance(&self) -> &BTreeMap<i64, PreparedAnalysisProvenance> {
        &self.provenance
    }
}

impl WeatherSource for PreparedDatasetSource {
    fn timeline(&self) -> &WeatherTimeline {
        &self.timeline
    }

    fn read(&mut self, index: usize) -> Result<WeatherInput, WeatherReadError> {
        let DeclaredAnalysis { path, declaration } = &self.analyses[index];
        let decoded = decode_prepared_analysis(path, declaration)?;
        self.provenance
            .insert(declaration.valid_time_epoch_seconds, decoded.provenance);
        Ok(WeatherInput {
            snapshot: decoded.snapshot,
            interface_motion: decoded.interface_motion,
        })
    }
}
