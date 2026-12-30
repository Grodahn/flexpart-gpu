//! Host-only admission of every analysis of a prepared dataset (#813).
//!
//! A run prepares an analysis when it needs it. One that the canonical contract rejects therefore
//! ends the run hours after its start, as in run 1 of #614. [`DatasetAdmission`] calls the same host
//! preparation, [`prepare_on_host`], for any analysis without a run and without a device.
//!
//! It has no rule of its own. If the contract rejects an analysis, the decoder and the rule of the
//! contract are asked again for all rejected values, because the preparation stops at the first one.
//!
//! An admitted analysis can be uploaded. Nothing here says what a kernel computes from it.

use super::{
    dataset_manifest::DatasetIdentity,
    lookahead::{lock, prepare_on_host, AnalysisSpace, HostTask},
    PreparedDatasetError, PreparedDatasetSource, WeatherError,
};
use crate::io::prepared_flex_extract::{
    decode_unvalidated_analysis, NegativeHumidityProvenance, PreparedAnalysisError,
    PreparedAnalysisProvenance,
};
use crate::meteorology::{vertical::GeometryWorkers, Field, FieldId, Snapshot};
use serde::{Deserialize, Serialize};
use std::{
    path::Path,
    sync::{Arc, Mutex},
};

/// Largest number of rejected values that the report of one analysis lists. The count has no limit.
pub const MAX_LISTED_VIOLATIONS: usize = 10_000;

/// One value of a canonical field and its place.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct FieldSample {
    /// Position from the top, 1 for the uppermost model level. Absent at the surface.
    pub level: Option<usize>,
    /// Column from the western edge.
    pub x: usize,
    /// Row from the southern edge.
    pub y: usize,
    pub value: f32,
}

impl FieldSample {
    fn of(field: &Field, index: usize) -> Self {
        let (nx, ny) = (field.shape[0], field.shape[1]);
        Self {
            level: (field.shape.len() > 2).then_some(index / (nx * ny) + 1),
            x: index % nx,
            y: index / nx % ny,
            value: field.values[index],
        }
    }
}

/// A value that the canonical contract rejects.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct CanonicalViolation {
    pub field: FieldId,
    #[serde(flatten)]
    pub sample: FieldSample,
}

/// Number of values of one canonical field and its extrema.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct FieldRange {
    pub field: FieldId,
    pub values: usize,
    pub minimum: FieldSample,
    pub maximum: FieldSample,
}

impl FieldRange {
    /// `None` without values.
    fn of(field: &Field) -> Option<Self> {
        let values = || field.values.iter().enumerate();
        let (minimum, _) = values().min_by(|a, b| a.1.total_cmp(b.1))?;
        let (maximum, _) = values().max_by(|a, b| a.1.total_cmp(b.1))?;
        Some(Self {
            field: field.id,
            values: field.values.len(),
            minimum: FieldSample::of(field, minimum),
            maximum: FieldSample::of(field, maximum),
        })
    }
}

/// Result for one analysis.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct AnalysisAdmission {
    /// Position in the timeline of the dataset.
    pub index: usize,
    pub valid_time_epoch_seconds: i64,
    /// Declared digest of the file, which the decoder has compared if there are fields.
    pub file_sha256: String,
    /// Identity of the canonical snapshot. Only an admitted analysis has one.
    pub snapshot_sha256: Option<String>,
    /// First cause of a rejection.
    pub error: Option<String>,
    pub decoder_id: Option<String>,
    pub negative_humidity: Option<NegativeHumidityProvenance>,
    /// Only for files with surface fluxes.
    pub clipped_solar_radiation_cells: Option<usize>,
    pub unfilled_zero_stress_cells: Option<usize>,
    /// Empty if the file could not be decoded.
    pub fields: Vec<FieldRange>,
    pub violation_count: usize,
    /// The first [`MAX_LISTED_VIOLATIONS`], by field and position.
    pub violations: Vec<CanonicalViolation>,
}

impl AnalysisAdmission {
    #[must_use]
    pub fn admitted(&self) -> bool {
        self.snapshot_sha256.is_some() && self.error.is_none()
    }

    fn describe(&mut self, snapshot: &Snapshot, provenance: &PreparedAnalysisProvenance) {
        self.decoder_id = Some(provenance.decoder_id.to_string());
        self.negative_humidity = Some(provenance.negative_humidity.clone());
        if let Some(fluxes) = &provenance.surface_fluxes {
            self.clipped_solar_radiation_cells = Some(fluxes.clipped_solar_radiation_cells);
            self.unfilled_zero_stress_cells = Some(fluxes.unfilled_zero_stress_cells);
        }
        for field in &snapshot.fields {
            self.fields.extend(FieldRange::of(field));
            for index in field.domain_violations() {
                self.violation_count += 1;
                if self.violations.len() < MAX_LISTED_VIOLATIONS {
                    self.violations.push(CanonicalViolation {
                        field: field.id,
                        sample: FieldSample::of(field, index),
                    });
                }
            }
        }
    }
}

/// Prepares single analyses of a dataset on the host and keeps none of them.
pub struct DatasetAdmission {
    source: Mutex<PreparedDatasetSource>,
    identity: DatasetIdentity,
    /// Grid and levels of the first admitted analysis. All others must have the same.
    space: Option<Arc<AnalysisSpace>>,
    geometry_workers: GeometryWorkers,
}

impl DatasetAdmission {
    /// Open a `flexpart-gpu.prepared-dataset.v1` manifest.
    ///
    /// # Errors
    /// Returns every error of [`PreparedDatasetSource::open`].
    pub fn open(
        manifest: &Path,
        geometry_workers: GeometryWorkers,
    ) -> Result<Self, PreparedDatasetError> {
        let source = PreparedDatasetSource::open(manifest)?;
        let identity = source.identity().cloned();
        Ok(Self {
            identity: identity.ok_or(PreparedDatasetError::Empty)?,
            source: Mutex::new(source),
            space: None,
            geometry_workers,
        })
    }

    #[must_use]
    pub fn identity(&self) -> &DatasetIdentity {
        &self.identity
    }

    /// Validity time \[s since 1970\] and declared file digest of every analysis.
    #[must_use]
    pub fn declared(&self) -> Vec<(i64, String)> {
        let source = lock(&self.source);
        let analyses = source.analyses().iter().map(|analysis| {
            let declaration = &analysis.declaration;
            (
                declaration.valid_time_epoch_seconds,
                declaration.sha256.clone(),
            )
        });
        analyses.collect()
    }

    /// Do the complete host preparation of one analysis and report it. A rejection is a report, too.
    ///
    /// # Panics
    /// Panics if the dataset has no analysis `index`.
    pub fn admit(&mut self, index: usize) -> AnalysisAdmission {
        let declared = lock(&self.source).analyses()[index].clone();
        let epoch = declared.declaration.valid_time_epoch_seconds;
        let mut report = AnalysisAdmission {
            index,
            valid_time_epoch_seconds: epoch,
            file_sha256: declared.declaration.sha256.clone(),
            snapshot_sha256: None,
            error: None,
            decoder_id: None,
            negative_humidity: None,
            clipped_solar_radiation_cells: None,
            unfilled_zero_stress_cells: None,
            fields: Vec::new(),
            violation_count: 0,
            violations: Vec::new(),
        };
        let task = HostTask {
            index,
            epoch,
            space: self.space.clone(),
            geometry_workers: self.geometry_workers,
        };
        let prepared = prepare_on_host(&self.source, &task, || false);
        match prepared {
            Ok(analysis) => {
                let snapshot = &analysis.product.snapshot;
                if let Some(provenance) = lock(&self.source).provenance().get(&epoch) {
                    report.describe(snapshot, provenance);
                }
                report.snapshot_sha256 = Some(snapshot.sha256().to_string());
                self.space
                    .get_or_insert_with(|| Arc::new(AnalysisSpace::of(snapshot)));
            }
            Err(error) => {
                report.error = Some(error.to_string());
                if is_canonical_rejection(&error) {
                    match decode_unvalidated_analysis(&declared.path, &declared.declaration) {
                        Ok(decoded) => report.describe(&decoded.snapshot, &decoded.provenance),
                        Err(second) => report.error = Some(format!("{error}; then {second}")),
                    }
                }
            }
        }
        report
    }
}

/// Whether the file was decoded, but its values break the canonical contract.
fn is_canonical_rejection(error: &WeatherError) -> bool {
    let WeatherError::Read { source, .. } = error else {
        return false;
    };
    matches!(
        source.downcast_ref(),
        Some(PreparedAnalysisError::Canonical(_))
    )
}
