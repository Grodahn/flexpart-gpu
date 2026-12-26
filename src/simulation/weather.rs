//! Streams analyses through the canonical preparation into brackets for the forward driver (#579).
//!
//! FLEXPART 11.2 keeps two fields in memory and replaces the older one when the simulation passes
//! the newer one (`getfields_mod.f90`, `getfields`). [`WeatherStream`] does the same with prepared
//! analyses. It owns no science: geometry, height target and U/V/W preparation come from their
//! existing owners.
//!
//! A bracket owns its two analyses through shared, immutable [`PreparedWeather`]. Every driver on
//! the same device can adopt the same bracket, so a batch of cohorts needs one preparation. An
//! analysis is released when its last owner is gone. The stream refuses to load another one before
//! that, therefore at most two prepared analyses exist at the same time.
//!
//! The first analysis of the run defines the heights of all others (`verttransform_init` of the
//! original works on the first field, too). [`WeatherStream::restart`] keeps this target.
//!
//! Every failure ends the stream. A caller must then discard the run.

#[cfg(feature = "eccodes")]
mod dataset_manifest;
#[cfg(feature = "eccodes")]
mod prepared_dataset;
#[cfg(feature = "eccodes")]
pub use dataset_manifest::{dataset_sha256, DatasetIdentity};
#[cfg(feature = "eccodes")]
pub use prepared_dataset::{DeclaredAnalysis, PreparedDatasetError, PreparedDatasetSource};

use super::CanonicalMeteorologyBracket;
use crate::gpu::{
    meteorology::MeteorologyCompositionError,
    shared_height::{
        PreparedSharedHeightUv, SharedHeightInitialization, SharedHeightPreparer,
        SharedHeightSource, SharedHeightTarget,
    },
    shared_height_w::{PreparedSharedHeightW, SharedHeightWPreparer, SharedHeightWSource},
    GpuBufferError, GpuContext,
};
use crate::meteorology::{
    vertical::{
        reconstruct_vertical_geometry_with_workers, GeometryWorkers, NativeVerticalMotion,
        VerticalTransformError, VerticalTransformResult,
    },
    HorizontalGrid, IdentifiedSnapshot, Snapshot, VerticalCoordinate,
};
use serde::Serialize;
use std::{
    sync::{Arc, Weak},
    time::Instant,
};
use thiserror::Error;

/// Failure of a source while it reads one analysis.
pub type WeatherReadError = Box<dyn std::error::Error + Send + Sync>;

/// Failures of the weather stream. No run that saw one of them has a result.
#[derive(Debug, Error)]
pub enum WeatherError {
    /// The interval between two analyses must be positive.
    #[error("the interval between analyses is {0} s, not positive")]
    Cadence(i64),
    /// Analyses must be unique, in ascending order and complete.
    #[error("analysis at {found} s follows {previous} s, expected {expected} s")]
    Timeline {
        previous: i64,
        expected: i64,
        found: i64,
    },
    /// The run needs an analysis at or before its start and one at or after its end.
    #[error("the analyses do not cover the run from {start} s to {end} s")]
    Coverage { start: i64, end: i64 },
    /// The source could not deliver a verified analysis.
    #[error("analysis at {epoch} s: {source}")]
    Read {
        epoch: i64,
        source: WeatherReadError,
    },
    /// The delivered data differ from the timeline or from the first analysis.
    #[error(
        "analysis at {epoch} s: another {property} than declared or than in the first analysis"
    )]
    Inconsistent { epoch: i64, property: &'static str },
    /// Identity, vertical geometry or motion is invalid.
    #[error("vertical geometry of the analysis at {epoch} s: {source}")]
    Geometry {
        epoch: i64,
        source: VerticalTransformError,
    },
    /// Upload or device preparation failed.
    #[error("device preparation of the analysis at {epoch} s: {source}")]
    Preparation {
        epoch: i64,
        source: MeteorologyCompositionError,
    },
    /// The device resources of the preparation could not be created.
    #[error("weather preparation is not available: {0}")]
    Device(#[source] MeteorologyCompositionError),
    /// A consumer still owns an analysis that the next bracket does not need.
    #[error("the analysis at {0} s is still in use, release its bracket first")]
    StillInUse(i64),
    /// An earlier failure has ended the stream.
    #[error("the weather stream has failed before")]
    Failed,
    /// The run ended before its last bracket.
    #[error("{0} brackets of the run were not requested")]
    Incomplete(usize),
    /// Heights could not be read.
    #[error("height target: {0}")]
    Heights(#[from] GpuBufferError),
}

/// Validity times of all declared analyses, without a gap.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct WeatherTimeline {
    epochs: Vec<i64>,
}

impl WeatherTimeline {
    /// Check times in seconds since 1970 against the declared interval between analyses.
    ///
    /// # Errors
    /// Rejects a second, a missing or a misplaced analysis.
    pub fn new(epochs: Vec<i64>, cadence_seconds: i64) -> Result<Self, WeatherError> {
        if cadence_seconds <= 0 {
            return Err(WeatherError::Cadence(cadence_seconds));
        }
        for pair in epochs.windows(2) {
            let expected = pair[0].saturating_add(cadence_seconds);
            if pair[1] != expected {
                return Err(WeatherError::Timeline {
                    previous: pair[0],
                    expected,
                    found: pair[1],
                });
            }
        }
        Ok(Self { epochs })
    }

    /// Validity times in ascending order \[s since 1970\].
    #[must_use]
    pub fn epochs(&self) -> &[i64] {
        &self.epochs
    }

    /// First and last analysis that a run from `start` to `end` needs.
    fn cover(&self, start: i64, end: i64) -> Result<(usize, usize), WeatherError> {
        let first = self.epochs.partition_point(|epoch| *epoch <= start);
        let last = self.epochs.partition_point(|epoch| *epoch < end);
        if start >= end || first == 0 || last == self.epochs.len() {
            return Err(WeatherError::Coverage { start, end });
        }
        Ok((first - 1, last))
    }
}

/// Canonical input of one analysis, as a source delivers it.
#[derive(Debug, Clone, PartialEq)]
pub struct WeatherInput {
    /// Surface fields, temperature, humidity and horizontal wind on model levels.
    pub snapshot: Snapshot,
    /// Vertical motion on all interfaces in its native unit.
    pub interface_motion: NativeVerticalMotion,
}

/// Reads verified analyses. The stream asks for one at a time.
pub trait WeatherSource {
    /// All analyses that the source can deliver.
    fn timeline(&self) -> &WeatherTimeline;

    /// Read the analysis at this position of the timeline and verify it completely.
    ///
    /// # Errors
    /// Fails if the data are missing, damaged or not the declared ones.
    fn read(&mut self, index: usize) -> Result<WeatherInput, WeatherReadError>;
}

/// One analysis with its geometry and its resident winds. Nothing in it can change.
pub struct PreparedWeather {
    epoch: i64,
    snapshot: IdentifiedSnapshot,
    geometry: VerticalTransformResult,
    uv: Arc<PreparedSharedHeightUv>,
    w: Arc<PreparedSharedHeightW>,
}

impl PreparedWeather {
    /// Validity time \[s since 1970\].
    #[must_use]
    pub fn epoch(&self) -> i64 {
        self.epoch
    }

    /// Canonical data with their identity.
    #[must_use]
    pub fn snapshot(&self) -> &IdentifiedSnapshot {
        &self.snapshot
    }

    /// Horizontal winds on the heights of the run.
    #[must_use]
    pub fn uv(&self) -> &Arc<PreparedSharedHeightUv> {
        &self.uv
    }

    /// Vertical wind on the heights of the run.
    #[must_use]
    pub fn w(&self) -> &Arc<PreparedSharedHeightW> {
        &self.w
    }
}

/// Two adjacent analyses. Keep it until the last driver has finished its steps in it.
///
/// A clone shares the analyses and prepares nothing.
#[derive(Clone)]
pub struct WeatherBracket {
    analyses: [Arc<PreparedWeather>; 2],
}

impl WeatherBracket {
    /// Earlier and later analysis.
    #[must_use]
    pub fn analyses(&self) -> [&PreparedWeather; 2] {
        self.analyses.each_ref().map(Arc::as_ref)
    }

    /// The bracket as the drivers adopt it. Clone the result for further drivers: they share
    /// the device resources if they adopt it through one slot.
    ///
    /// # Errors
    /// Rejects analyses that do not form a valid canonical bracket.
    pub fn canonical(
        &self,
    ) -> Result<CanonicalMeteorologyBracket<'_>, MeteorologyCompositionError> {
        let [lower, upper] = self.analyses();
        CanonicalMeteorologyBracket::from_shared_height_vector(
            [&lower.snapshot, &upper.snapshot],
            [
                lower.geometry.runtime_view()?,
                upper.geometry.runtime_view()?,
            ],
            [Arc::clone(&lower.uv), Arc::clone(&upper.uv)],
            [Arc::clone(&lower.w), Arc::clone(&upper.w)],
        )
    }
}

/// What the stream did for one analysis. The times are wall times of this process.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct WeatherRecord {
    pub epoch_s: i64,
    pub snapshot_sha256: String,
    pub native_motion_sha256: String,
    /// Host memory of the field values that the bracket keeps.
    pub snapshot_value_bytes: usize,
    pub read_ms: f64,
    pub identity_ms: f64,
    pub geometry_ms: f64,
    pub upload_encode_submit_ms: f64,
    pub device_wait_and_status_ms: f64,
}

/// Loads, prepares and lends the analyses of one run, in ascending time.
pub struct WeatherStream<S> {
    context: Arc<GpuContext>,
    source: S,
    uv: SharedHeightPreparer,
    w: SharedHeightWPreparer,
    geometry_workers: GeometryWorkers,
    target: Option<SharedHeightTarget>,
    /// Grid and coordinate of the first analysis, which all others must have.
    space: Option<(HorizontalGrid, VerticalCoordinate)>,
    first: usize,
    last: usize,
    /// Earlier analysis of the next bracket.
    position: usize,
    /// Later analysis of the last bracket.
    upper: Option<Arc<PreparedWeather>>,
    lent: Vec<Weak<PreparedWeather>>,
    records: Vec<WeatherRecord>,
    failed: bool,
}

impl<S: WeatherSource> WeatherStream<S> {
    /// Check the coverage of a run from `start` to `end` \[s since 1970\] and create the pipelines.
    /// Nothing is read yet.
    ///
    /// # Errors
    /// Rejects a run that the timeline does not cover, and an unusable device.
    pub async fn new(
        context: Arc<GpuContext>,
        source: S,
        start: i64,
        end: i64,
    ) -> Result<Self, WeatherError> {
        let (first, last) = source.timeline().cover(start, end)?;
        let uv = SharedHeightPreparer::new(&context)
            .await
            .map_err(WeatherError::Device)?;
        let w = SharedHeightWPreparer::new(&context)
            .await
            .map_err(WeatherError::Device)?;
        Ok(Self {
            context,
            source,
            uv,
            w,
            geometry_workers: GeometryWorkers::recommended(),
            target: None,
            space: None,
            first,
            last,
            position: first,
            upper: None,
            lent: Vec::new(),
            records: Vec::new(),
            failed: false,
        })
    }

    /// Set how many threads the vertical geometry of one analysis may use (#588).
    ///
    /// The default is [`GeometryWorkers::recommended`]. Results and errors do not depend on it. A caller with other busy threads passes its rest.
    #[must_use]
    pub fn with_geometry_workers(mut self, workers: GeometryWorkers) -> Self {
        self.geometry_workers = workers;
        self
    }

    /// The allowed threads of the vertical geometry.
    #[must_use]
    pub fn geometry_workers(&self) -> GeometryWorkers {
        self.geometry_workers
    }

    /// Prepare the next bracket, or return `None` after the one that contains the end of the run.
    ///
    /// Drop the previous bracket and everything that borrows it first.
    ///
    /// # Errors
    /// [`WeatherError::StillInUse`] changes nothing. Every other error ends the stream, also a
    /// call whose future was dropped before it finished.
    pub async fn next_bracket(&mut self) -> Result<Option<WeatherBracket>, WeatherError> {
        if self.failed {
            return Err(WeatherError::Failed);
        }
        if self.position == self.last {
            return Ok(None);
        }
        self.require_released()?;
        self.failed = true;
        let lower = match self.upper.take() {
            Some(analysis) => analysis,
            None => self.load(self.position).await?,
        };
        let upper = self.load(self.position + 1).await?;
        self.lent = vec![Arc::downgrade(&lower), Arc::downgrade(&upper)];
        self.upper = Some(Arc::clone(&upper));
        self.position += 1;
        self.failed = false;
        Ok(Some(WeatherBracket {
            analyses: [lower, upper],
        }))
    }

    /// Go back to the first bracket, for the next batch of cohorts of the same run.
    ///
    /// The analyses are read and prepared again, for the same heights.
    ///
    /// # Errors
    /// Fails after an earlier failure, and if a bracket is still in use.
    pub fn restart(&mut self) -> Result<(), WeatherError> {
        if self.failed {
            return Err(WeatherError::Failed);
        }
        self.require_released()?;
        if let Some(upper) = &self.upper {
            if Arc::strong_count(upper) > 1 {
                return Err(WeatherError::StillInUse(upper.epoch));
            }
        }
        self.upper = None;
        self.position = self.first;
        Ok(())
    }

    /// Confirm that every bracket of the run was delivered. Call it before a result is published.
    ///
    /// # Errors
    /// Fails after an earlier failure, and if brackets are left.
    pub fn require_complete(&self) -> Result<(), WeatherError> {
        match self.last - self.position {
            _ if self.failed => Err(WeatherError::Failed),
            0 => Ok(()),
            left => Err(WeatherError::Incomplete(left)),
        }
    }

    /// One record for each analysis that was read and prepared, in this order.
    #[must_use]
    pub fn records(&self) -> &[WeatherRecord] {
        &self.records
    }

    /// The source with what it recorded.
    #[must_use]
    pub fn source(&self) -> &S {
        &self.source
    }

    /// Heights of the run \[m AGL\], or `None` before the first bracket.
    ///
    /// # Errors
    /// Returns a failed readback.
    pub async fn heights(&self) -> Result<Option<Vec<f32>>, WeatherError> {
        match &self.target {
            Some(target) => Ok(Some(target.read_heights(&self.context).await?)),
            None => Ok(None),
        }
    }

    /// Only the later analysis of the last bracket may still exist when another one is loaded.
    fn require_released(&self) -> Result<(), WeatherError> {
        let kept = self.upper.as_ref().map(Arc::as_ptr);
        let mut used = self.lent.iter().filter_map(Weak::upgrade);
        match used.find(|analysis| Some(Arc::as_ptr(analysis)) != kept) {
            Some(analysis) => Err(WeatherError::StillInUse(analysis.epoch)),
            None => Ok(()),
        }
    }

    async fn load(&mut self, index: usize) -> Result<Arc<PreparedWeather>, WeatherError> {
        let epoch = self.source.timeline().epochs()[index];
        let timer = Instant::now();
        let input = self
            .source
            .read(index)
            .map_err(|source| WeatherError::Read { epoch, source })?;
        let read_ms = milliseconds(timer);
        self.require_consistent(epoch, &input.snapshot)?;

        let geometry_error = |source| WeatherError::Geometry { epoch, source };
        let timer = Instant::now();
        // The one identity of this analysis. Every bracket that adopts it uses this value.
        let snapshot = IdentifiedSnapshot::new(input.snapshot).map_err(geometry_error)?;
        let identity_ms = milliseconds(timer);
        let timer = Instant::now();
        let geometry = reconstruct_vertical_geometry_with_workers(
            &snapshot,
            &input.interface_motion,
            self.geometry_workers,
        )
        .map_err(geometry_error)?;
        let geometry_ms = milliseconds(timer);

        let preparation_error = |source| WeatherError::Preparation { epoch, source };
        let timer = Instant::now();
        let (uv, w) = self
            .submit_preparation(&snapshot, &geometry)
            .map_err(preparation_error)?;
        let upload_encode_submit_ms = milliseconds(timer);
        let timer = Instant::now();
        // This small readback of the statuses also waits for the preparation on the device.
        w.release_native_uploads(&self.context)
            .await
            .map_err(preparation_error)?;

        self.records.push(WeatherRecord {
            epoch_s: epoch,
            snapshot_sha256: snapshot.sha256().to_string(),
            native_motion_sha256: w
                .source()
                .identity()
                .normalization
                .source_native_motion_sha256
                .clone(),
            snapshot_value_bytes: snapshot
                .fields
                .iter()
                .map(|field| std::mem::size_of_val(field.values.as_slice()))
                .sum(),
            read_ms,
            identity_ms,
            geometry_ms,
            upload_encode_submit_ms,
            device_wait_and_status_ms: milliseconds(timer),
        });
        Ok(Arc::new(PreparedWeather {
            epoch,
            snapshot,
            geometry,
            uv,
            w,
        }))
    }

    /// Prepare U, V and W against the height target. The first analysis of the run defines it.
    fn submit_preparation(
        &mut self,
        snapshot: &IdentifiedSnapshot,
        geometry: &VerticalTransformResult,
    ) -> Result<
        (Arc<PreparedSharedHeightUv>, Arc<PreparedSharedHeightW>),
        MeteorologyCompositionError,
    > {
        let context = &self.context;
        let view = geometry.runtime_view()?;
        let source = SharedHeightSource::upload(context, snapshot, view)?;
        let mut encoder = context
            .device
            .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
        let target = match self.target.take() {
            Some(target) => target,
            None => self.uv.initialize(
                context,
                &source,
                SharedHeightInitialization::RegionalMother,
                &mut encoder,
            )?,
        };
        let target = self.target.insert(target);
        let uv = Arc::new(self.uv.prepare(context, &source, target, &mut encoder)?);
        let motion = SharedHeightWSource::upload(context, snapshot, view, Arc::clone(&uv))?;
        let w = Arc::new(self.w.prepare(context, &motion, &mut encoder)?);
        context.queue.submit(Some(encoder.finish()));
        Ok((uv, w))
    }

    fn require_consistent(&mut self, epoch: i64, snapshot: &Snapshot) -> Result<(), WeatherError> {
        let error = |property| Err(WeatherError::Inconsistent { epoch, property });
        let mut times = snapshot.fields.iter().map(|field| &field.time);
        if !times.all(|time| time.valid_time_epoch_seconds == epoch) {
            return error("validity time");
        }
        let (grid, vertical) = self.space.get_or_insert_with(|| {
            (
                snapshot.horizontal_grid.clone(),
                snapshot.vertical_coordinate.clone(),
            )
        });
        if *grid != snapshot.horizontal_grid {
            return error("horizontal grid");
        }
        if *vertical != snapshot.vertical_coordinate {
            return error("vertical coordinate");
        }
        Ok(())
    }
}

fn milliseconds(since: Instant) -> f64 {
    since.elapsed().as_secs_f64() * 1000.0
}
