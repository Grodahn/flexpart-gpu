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
//! that, therefore at most two prepared analyses exist at the same time, plus those that an
//! optional cache keeps within its budget ([`WeatherStream::set_cache_budget`], #572).
//!
//! The stream reads an analysis when its bracket is requested. With
//! [`WeatherStream::with_host_lookahead`] one thread does the host part of the coming analysis before
//! that (#573). The upload and all device work stay with the caller of `next_bracket`. With
//! [`WeatherStream::with_host_cache`] the host parts stay in memory for later passes (#662).
//! [`HostWeatherPlan`] decides from the host budget which of both a run has.
//!
//! The first analysis of the run defines the heights of all others (`verttransform_init` of the
//! original works on the first field, too). [`WeatherStream::restart`] keeps this target.
//!
//! Every failure ends the stream. A caller must then discard the run.

#[cfg(feature = "eccodes")]
mod admission;
mod cache;
#[cfg(feature = "eccodes")]
mod dataset_manifest;
mod host_cache;
mod host_plan;
mod lookahead;
#[cfg(feature = "eccodes")]
mod prepared_dataset;
#[cfg(feature = "eccodes")]
pub use admission::{
    AnalysisAdmission, CanonicalViolation, DatasetAdmission, FieldRange, FieldSample,
    MAX_LISTED_VIOLATIONS,
};
pub use cache::{WeatherCacheCounts, WeatherCacheStatistics, WeatherMemory};
#[cfg(feature = "eccodes")]
pub use dataset_manifest::{dataset_sha256, DatasetIdentity};
pub use host_cache::{WeatherHostCacheCounts, WeatherHostCacheStatistics};
pub use host_plan::{
    HostCacheAdmission, HostWeatherDecision, HostWeatherDemand, HostWeatherPlan, LookaheadAdmission,
};
pub use lookahead::{WeatherLookaheadStatistics, WeatherLookaheadTimes};
#[cfg(feature = "eccodes")]
pub use prepared_dataset::{DeclaredAnalysis, PreparedDatasetError, PreparedDatasetSource};

use super::CanonicalMeteorologyBracket;
use crate::gpu::{
    error_scopes::{await_with_device_errors, with_device_errors},
    meteorology::{
        pbl_surface::preparation::{PblSurfacePreparer, PblSurfaceSource, PreparedPblSurface},
        MeteorologyCompositionError,
    },
    shared_height::{
        PreparedSharedHeightUv, SharedHeightInitialization, SharedHeightPreparer,
        SharedHeightSource, SharedHeightTarget,
    },
    shared_height_density::{
        PreparedSharedHeightDensity, SharedHeightDensityPreparer, SharedHeightDensitySource,
    },
    shared_height_w::{PreparedSharedHeightW, SharedHeightWPreparer, SharedHeightWSource},
    tropopause::{PreparedTropopause, TropopausePreparer},
    GpuBufferError, GpuContext,
};
use crate::meteorology::{
    vertical::{
        GeometryWorkers, NativeVerticalMotion, VerticalTransformError, VerticalTransformResult,
    },
    IdentifiedSnapshot, Snapshot,
};
use cache::WeatherCache;
use host_cache::{HostCache, HostProduct};
use lookahead::{prepare_on_host, AnalysisSpace, HostAnalysis, HostTask, Lookahead};
use serde::Serialize;
use std::{
    ops::Deref,
    sync::{Arc, Mutex, Weak},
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
    #[error("the analysis at {0} s is still in use, release its bracket and its drivers first")]
    StillInUse(i64),
    /// Every analysis of a run has the same fields, so the request comes before the first one.
    #[error("air density must be requested before the first analysis is prepared")]
    LateDensityRequest,
    /// Every analysis of a run has the same fields, so the request comes before the first one.
    #[error("the PBL derivation must be requested before the first analysis is prepared")]
    LatePblRequest,
    /// Every analysis of a run has the same fields, so the request comes before the first one.
    #[error("the tropopause must be requested before the first analysis is prepared")]
    LateTropopauseRequest,
    /// The lookahead could not start, ended with a panic or exceeded its budget (#573).
    #[error("lookahead for the analysis at {epoch} s: {reason}")]
    Lookahead { epoch: i64, reason: String },
    /// The stream gave up an analysis that it had started ahead. No request returns this.
    #[error("the lookahead for the analysis at {0} s was cancelled")]
    Cancelled(i64),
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
    /// Shared with the host cache only.
    host: Arc<HostProduct>,
    uv: Arc<PreparedSharedHeightUv>,
    w: Arc<PreparedSharedHeightW>,
    density: Option<Arc<PreparedSharedHeightDensity>>,
    pbl: Option<Arc<PreparedPblSurface>>,
    tropopause: Option<Arc<PreparedTropopause>>,
}

/// Device resources of one analysis. All of them belong to the same `uv`.
struct Preparations {
    uv: Arc<PreparedSharedHeightUv>,
    w: Arc<PreparedSharedHeightW>,
    density: Option<Arc<PreparedSharedHeightDensity>>,
    pbl: Option<Arc<PreparedPblSurface>>,
    tropopause: Option<Arc<PreparedTropopause>>,
}

impl PreparedWeather {
    /// Validity time \[s since 1970\].
    #[must_use]
    pub fn epoch(&self) -> i64 {
        self.host.epoch
    }

    /// Canonical data with their identity.
    #[must_use]
    pub fn snapshot(&self) -> &IdentifiedSnapshot {
        &self.host.snapshot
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

    /// Air density and its gradient, if the stream was asked for them
    /// ([`WeatherStream::with_air_density`]).
    #[must_use]
    pub fn density(&self) -> Option<&Arc<PreparedSharedHeightDensity>> {
        self.density.as_ref()
    }

    /// PBL grids at the time of the analysis, if the stream was asked for them
    /// ([`WeatherStream::with_pbl_surface`]).
    #[must_use]
    pub fn pbl_surface(&self) -> Option<&Arc<PreparedPblSurface>> {
        self.pbl.as_ref()
    }

    /// Tropopause height of each column at the time of the analysis, if the stream was asked for it
    /// ([`WeatherStream::with_tropopause`]). A column can have none, see its status.
    #[must_use]
    pub fn tropopause(&self) -> Option<&Arc<PreparedTropopause>> {
        self.tropopause.as_ref()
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
        let bracket = CanonicalMeteorologyBracket::from_shared_height_vector(
            [lower.snapshot(), upper.snapshot()],
            [
                lower.host.geometry.runtime_view()?,
                upper.host.geometry.runtime_view()?,
            ],
            [Arc::clone(&lower.uv), Arc::clone(&upper.uv)],
            [Arc::clone(&lower.w), Arc::clone(&upper.w)],
        )?;
        let bracket = match (&lower.density, &upper.density) {
            (None, None) => bracket,
            (Some(lower), Some(upper)) => {
                bracket.with_air_density([Arc::clone(lower), Arc::clone(upper)])?
            }
            _ => {
                return Err(MeteorologyCompositionError::Missing(
                    "air density of one analysis",
                ))
            }
        };
        let bracket = match (&lower.tropopause, &upper.tropopause) {
            (None, None) => bracket,
            (Some(lower), Some(upper)) => {
                bracket.with_tropopause([Arc::clone(lower), Arc::clone(upper)])?
            }
            _ => {
                return Err(MeteorologyCompositionError::Missing(
                    "tropopause of one analysis",
                ))
            }
        };
        match (&lower.pbl, &upper.pbl) {
            (None, None) => Ok(bracket),
            (Some(lower), Some(upper)) => {
                bracket.with_pbl_surface([Arc::clone(lower), Arc::clone(upper)])
            }
            _ => Err(MeteorologyCompositionError::Missing(
                "PBL grids of one analysis",
            )),
        }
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
    /// Present only if the host part ran ahead. Then the first three times are inside of
    /// `worker_ms` and overlap the work of the caller.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub lookahead: Option<WeatherLookaheadTimes>,
    /// The host cache had the host part (#662), so the first three times are zero. Present only if
    /// this is true.
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub from_host_cache: bool,
}

/// Loads, prepares and lends the analyses of one run, in ascending time.
pub struct WeatherStream<S> {
    context: Arc<GpuContext>,
    /// Shared with the worker of the lookahead only.
    source: Arc<Mutex<S>>,
    timeline: WeatherTimeline,
    uv: SharedHeightPreparer,
    w: SharedHeightWPreparer,
    /// Present only if the physics of the run reads the density.
    density: Option<SharedHeightDensityPreparer>,
    /// Present only if the run has turbulence.
    pbl: Option<PblSurfacePreparer>,
    /// Present only if the run needs the turbulence above the mixing height.
    tropopause: Option<TropopausePreparer>,
    geometry_workers: GeometryWorkers,
    target: Option<SharedHeightTarget>,
    /// `None` before the first analysis.
    space: Option<Arc<AnalysisSpace>>,
    first: usize,
    last: usize,
    /// Earlier analysis of the next bracket.
    position: usize,
    /// Later analysis of the last bracket.
    upper: Option<Arc<PreparedWeather>>,
    lent: Vec<Weak<PreparedWeather>>,
    cache: WeatherCache,
    /// `None`: every device preparation has its own host part.
    host_cache: Option<HostCache>,
    /// `None` is the synchronous reference path.
    lookahead: Option<Lookahead<S>>,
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
        let timeline = source.timeline().clone();
        let (first, last) = timeline.cover(start, end)?;
        let uv = SharedHeightPreparer::new(&context)
            .await
            .map_err(WeatherError::Device)?;
        let w = SharedHeightWPreparer::new(&context)
            .await
            .map_err(WeatherError::Device)?;
        Ok(Self {
            context,
            source: Arc::new(Mutex::new(source)),
            timeline,
            uv,
            w,
            density: None,
            pbl: None,
            tropopause: None,
            geometry_workers: GeometryWorkers::recommended(),
            target: None,
            space: None,
            first,
            last,
            position: first,
            upper: None,
            lent: Vec::new(),
            cache: WeatherCache::default(),
            host_cache: None,
            lookahead: None,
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

    /// Prepare the host part of the coming analysis on one thread, while the caller uses the last
    /// bracket (#573).
    ///
    /// Reading, verification, identity and geometry of exactly one analysis run ahead. Without this
    /// call they run inside of [`Self::next_bracket`], which is the reference: results, their order
    /// and errors are the same. `host_budget_bytes` limits the finished analysis that waits
    /// ([`PreparedWeather::memory`]). One that does not fit is prepared without a lookahead.
    ///
    /// The device work does not change, and no analysis more exists on the device. The host holds
    /// three analyses during the transport instead of two. The memory of the reader comes on top.
    #[must_use]
    pub fn with_host_lookahead(mut self, host_budget_bytes: u64) -> Self
    where
        S: Send + 'static,
    {
        self.lookahead = Some(Lookahead::new(host_budget_bytes));
        self
    }

    /// Counters of the lookahead, or `None` without one.
    #[must_use]
    pub fn lookahead_statistics(&self) -> Option<WeatherLookaheadStatistics> {
        self.lookahead.as_ref().map(Lookahead::statistics)
    }

    /// Keep the host part of prepared analyses for later passes over the horizon (#662).
    ///
    /// A hit reads, decodes, identifies and reconstructs nothing. The ordinary device preparation
    /// follows, so the device holds no analysis more. Results do not depend on the budget. An analysis
    /// that does not fit is read again when it is needed. An analysis that the cache of
    /// [`Self::set_cache_budget`] keeps complete is not kept here, too.
    ///
    /// The budget counts the host bytes of [`PreparedWeather::memory`] of all entries, also of those
    /// in the current bracket. The plan of the cohorts must contain all of it, in
    /// [`HostMemory::declared_fixed_bytes`](super::cohort_plan::HostMemory::declared_fixed_bytes). A second
    /// call starts with no entries.
    #[must_use]
    pub fn with_host_cache(mut self, host_budget_bytes: u64) -> Self {
        self.host_cache = Some(HostCache::new(host_budget_bytes));
        self
    }

    /// Hits, that is avoided host preparations, and memory of the host cache, or `None` without one.
    #[must_use]
    pub fn host_cache_statistics(&self) -> Option<WeatherHostCacheStatistics> {
        self.host_cache.as_ref().map(HostCache::statistics)
    }

    /// Also prepare air density and its vertical gradient for each analysis (#625).
    ///
    /// Only turbulence with a density drift reads them. Without this call the stream creates no
    /// pipeline, upload, buffer or dispatch for them and requires nothing more of the analyses. The
    /// plan of the cohorts must contain them, see
    /// [`MeteorologyResidency::with_air_density`](super::cohort_plan::MeteorologyResidency::with_air_density).
    ///
    /// # Errors
    /// Rejects a stream that has already prepared an analysis, and an unusable device.
    pub async fn with_air_density(mut self) -> Result<Self, WeatherError> {
        if !self.records.is_empty() || self.failed {
            return Err(WeatherError::LateDensityRequest);
        }
        let density = SharedHeightDensityPreparer::new(&self.context).await;
        self.density = Some(density.map_err(WeatherError::Device)?);
        Ok(self)
    }

    /// Also derive u\*, 1/L, w\*, the mixing height and the tropopause of each analysis as FLEXPART 11.2
    /// does (#667, #651).
    ///
    /// Only turbulence reads them. It also needs the tropopause, because any particle can get above the
    /// mixing height (#643), so this includes [`Self::with_tropopause`]. The derivation runs once for each prepared analysis, on its native
    /// columns. Without this call the stream creates no pipeline, upload, buffer or dispatch for it and
    /// requires nothing more of the analyses. The plan of the cohorts must contain it, see
    /// [`MeteorologyResidency::with_pbl_surface`](super::cohort_plan::MeteorologyResidency::with_pbl_surface).
    ///
    /// # Errors
    /// Rejects a stream that has already prepared an analysis, and an unusable device.
    pub fn with_pbl_surface(self) -> Result<Self, WeatherError> {
        if !self.records.is_empty() || self.failed {
            return Err(WeatherError::LatePblRequest);
        }
        let mut this = self.with_tropopause()?;
        let context = &this.context;
        let preparer = with_device_errors(&context.device, || PblSurfacePreparer::new(context));
        this.pbl = Some(
            preparer
                .map_err(MeteorologyCompositionError::ResidentDevice)
                .map_err(WeatherError::Device)?,
        );
        Ok(this)
    }

    /// Also derive the tropopause height of each analysis as FLEXPART 11.2 does (#651).
    ///
    /// Only the turbulence above the mixing height reads it (#643). The derivation runs once for each
    /// prepared analysis, on its native columns. Without this call the stream creates no pipeline, upload,
    /// buffer or dispatch for it. The plan of the cohorts must contain it, see
    /// [`MeteorologyResidency::with_tropopause`](super::cohort_plan::MeteorologyResidency::with_tropopause).
    ///
    /// A column without a tropopause does not end the stream. It has a status and no height, and whoever
    /// reads a height must check the status of its column.
    ///
    /// # Errors
    /// Rejects a stream that has already prepared an analysis, and an unusable device.
    pub fn with_tropopause(mut self) -> Result<Self, WeatherError> {
        if !self.records.is_empty() || self.failed {
            return Err(WeatherError::LateTropopauseRequest);
        }
        let preparer = TropopausePreparer::new(&self.context);
        self.tropopause = Some(preparer.map_err(WeatherError::Device)?);
        Ok(self)
    }

    /// The allowed threads of the vertical geometry.
    #[must_use]
    pub fn geometry_workers(&self) -> GeometryWorkers {
        self.geometry_workers
    }

    /// Set how much memory prepared analyses may keep for later passes over the horizon (#572).
    ///
    /// The default is [`WeatherMemory::NONE`]: every pass reads and prepares everything. Results do
    /// not depend on the budget. An analysis that does not fit is prepared again when it is needed.
    /// The budget comes on top of the current bracket. The plan of the cohorts must contain it, see
    /// [`MeteorologyResidency::with_weather_cache`](super::cohort_plan::MeteorologyResidency::with_weather_cache).
    ///
    /// # Errors
    /// Fails after an earlier failure. [`WeatherError::StillInUse`] changes nothing: a smaller
    /// budget needs entries that a bracket or a driver still uses.
    pub fn set_cache_budget(&mut self, budget: WeatherMemory) -> Result<(), WeatherError> {
        self.require_usable()?;
        let result = self.cache.set_budget(budget);
        result.map_err(WeatherError::StillInUse)
    }

    /// Hits, preparations and memory of the cache. Without a budget it counts the preparations.
    #[must_use]
    pub fn cache_statistics(&self) -> WeatherCacheStatistics {
        self.cache.statistics()
    }

    /// Number of analyses that one pass over the run needs.
    #[must_use]
    pub fn analyses_per_pass(&self) -> usize {
        self.last - self.first + 1
    }

    /// Prepare the next bracket, or return `None` after the one that contains the end of the run.
    ///
    /// Drop the previous bracket and everything that borrows it first.
    ///
    /// # Errors
    /// [`WeatherError::StillInUse`] changes nothing. Every other error ends the stream, also a
    /// call whose future was dropped before it finished.
    pub async fn next_bracket(&mut self) -> Result<Option<WeatherBracket>, WeatherError> {
        self.require_usable()?;
        if self.position == self.last {
            return Ok(None);
        }
        self.require_released()?;
        self.failed = true;
        let analyses = self.advance().await;
        let started = analyses.and_then(|analyses| self.look_ahead().map(|()| analyses));
        if started.is_err() {
            self.release_all();
        }
        let analyses = started?;
        self.failed = false;
        Ok(Some(WeatherBracket { analyses }))
    }

    /// Start the host part of the analysis that the next bracket adds, unless a cache has it.
    fn look_ahead(&mut self) -> Result<(), WeatherError> {
        let index = self.position + 1;
        let on_host = self.host_cache.as_ref();
        let cached = self.cache.contains(index) || on_host.is_some_and(|host| host.contains(index));
        if index > self.last || cached {
            return Ok(());
        }
        let task = self.host_task(index);
        // All analyses of a run have one grid and one coordinate, therefore also one size.
        let expected = self.upper.as_ref().map(|upper| upper.memory().host_bytes);
        match (&mut self.lookahead, expected) {
            (Some(lookahead), Some(bytes)) => lookahead.start(&self.source, task, bytes),
            _ => Ok(()),
        }
    }

    async fn advance(&mut self) -> Result<[Arc<PreparedWeather>; 2], WeatherError> {
        let lower = match self.upper.take() {
            Some(analysis) => analysis,
            None => self.obtain(self.position).await?,
        };
        let upper = self.obtain(self.position + 1).await?;
        self.lent = vec![Arc::downgrade(&lower), Arc::downgrade(&upper)];
        self.upper = Some(Arc::clone(&upper));
        self.position += 1;
        Ok([lower, upper])
    }

    /// Go back to the first bracket, for the next batch of cohorts of the same run.
    ///
    /// The analyses are read and prepared again, for the same heights, except those that a cache
    /// still has.
    ///
    /// # Errors
    /// Fails after an earlier failure, and if a bracket is still in use.
    pub fn restart(&mut self) -> Result<(), WeatherError> {
        self.require_usable()?;
        self.require_released()?;
        if let Some(upper) = &self.upper {
            if Arc::strong_count(upper) > 1 + self.cache.owners_of(upper) {
                return Err(WeatherError::StillInUse(upper.epoch()));
            }
        }
        if let Some(lookahead) = &mut self.lookahead {
            lookahead.cancel();
        }
        self.upper = None;
        self.position = self.first;
        self.cache.start_pass();
        if let Some(host_cache) = &mut self.host_cache {
            host_cache.start_pass();
        }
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

    /// One record for each analysis that was prepared on the device, in this order. A hit of the cache
    /// of complete analyses adds none. A hit of the host cache does
    /// ([`WeatherRecord::from_host_cache`]).
    #[must_use]
    pub fn records(&self) -> &[WeatherRecord] {
        &self.records
    }

    /// The source with what it recorded. While a lookahead reads, this waits for the end of the read.
    #[must_use]
    pub fn source(&self) -> impl Deref<Target = S> + '_ {
        lookahead::lock(&self.source)
    }

    /// Heights of the run \[m AGL\], or `None` before the first bracket.
    ///
    /// # Errors
    /// Returns a failed readback.
    pub async fn heights(&self) -> Result<Option<Vec<f32>>, WeatherError> {
        match &self.target {
            Some(target) => {
                let heights = target.read_heights(&self.context);
                let heights = await_with_device_errors(&self.context.device, heights).await;
                let device_error = MeteorologyCompositionError::ResidentDevice;
                Ok(Some(heights.map_err(|error| {
                    WeatherError::Device(device_error(error))
                })??))
            }
            None => Ok(None),
        }
    }

    /// A failed stream lends nothing again, so it also keeps nothing.
    fn require_usable(&mut self) -> Result<(), WeatherError> {
        if self.failed {
            self.release_all();
            return Err(WeatherError::Failed);
        }
        Ok(())
    }

    fn release_all(&mut self) {
        self.cache.clear();
        if let Some(host_cache) = &mut self.host_cache {
            host_cache.clear();
        }
        if let Some(lookahead) = &mut self.lookahead {
            lookahead.cancel();
        }
    }

    /// Only the later analysis of the last bracket may still have an owner outside of the stream
    /// when another one is loaded.
    fn require_released(&self) -> Result<(), WeatherError> {
        let kept = self.upper.as_ref().map(Arc::as_ptr);
        let mut lent = self.lent.iter().filter_map(Weak::upgrade);
        // The upgrade itself is one owner.
        let in_use = |analysis: &Arc<PreparedWeather>| {
            Arc::strong_count(analysis) > 1 + self.cache.owners_of(analysis)
        };
        match lent.find(|analysis| Some(Arc::as_ptr(analysis)) != kept && in_use(analysis)) {
            Some(analysis) => Err(WeatherError::StillInUse(analysis.epoch())),
            None => Ok(()),
        }
    }

    /// The analysis from the cache, or from the source if the cache has none that is reusable.
    async fn obtain(&mut self, index: usize) -> Result<Arc<PreparedWeather>, WeatherError> {
        let record = last_record(&self.records, self.timeline.epochs()[index]);
        let (context, target) = (&self.context, self.target.as_ref());
        let has_density = self.density.is_some();
        let has_pbl = self.pbl.is_some();
        let has_tropopause = self.tropopause.is_some();
        let cached = self.cache.get(index, |analysis| {
            analysis.density.is_some() == has_density
                && analysis.pbl.is_some() == has_pbl
                && analysis.tropopause.is_some() == has_tropopause
                && target
                    .zip(record)
                    .is_some_and(|(target, record)| analysis.is_reusable(context, target, record))
        });
        if let Some(analysis) = cached {
            return Ok(analysis);
        }
        // Only a preparation that the device has confirmed completely reaches the cache.
        let analysis = self.load(index).await?;
        self.cache.offer(index, &analysis);
        if let Some(host_cache) = &mut self.host_cache {
            // One owner between the passes, so that no budget counts an analysis of the other one.
            if self.cache.contains(index) {
                host_cache.give_up(index);
            } else {
                host_cache.offer(index, &analysis.host);
            }
        }
        Ok(analysis)
    }

    fn host_task(&self, index: usize) -> HostTask {
        HostTask {
            index,
            epoch: self.timeline.epochs()[index],
            space: self.space.clone(),
            geometry_workers: self.geometry_workers,
        }
    }

    /// The host part of an analysis, from the host cache, from the lookahead or, if both have none,
    /// computed now.
    fn host_part(&mut self, index: usize) -> Result<HostAnalysis, WeatherError> {
        if let Some(host_cache) = &mut self.host_cache {
            let record = last_record(&self.records, self.timeline.epochs()[index]);
            if let Some(product) = host_cache.get(index, record, self.space.as_deref()) {
                return Ok(HostAnalysis::reused(product));
            }
        }
        let ahead = match &mut self.lookahead {
            Some(lookahead) => lookahead.take(index)?,
            None => None,
        };
        let analysis = match ahead {
            Some(analysis) => analysis,
            None => prepare_on_host(&self.source, &self.host_task(index), || false)?,
        };
        self.space
            .get_or_insert_with(|| Arc::new(AnalysisSpace::of(&analysis.product.snapshot)));
        Ok(analysis)
    }

    async fn load(&mut self, index: usize) -> Result<Arc<PreparedWeather>, WeatherError> {
        let epoch = self.timeline.epochs()[index];
        let HostAnalysis {
            product: host,
            from_host_cache,
            read_ms,
            identity_ms,
            geometry_ms,
            lookahead,
        } = self.host_part(index)?;

        let preparation_error = |source| WeatherError::Preparation { epoch, source };
        let timer = Instant::now();
        let context = Arc::clone(&self.context);
        // `wgpu` ends the process when nobody takes an error of the device.
        let submitted = with_device_errors(&context.device, || {
            self.submit_preparation(&host.snapshot, &host.geometry)
        });
        let Preparations {
            uv,
            w,
            density,
            pbl,
            tropopause,
        } = submitted
            .map_err(MeteorologyCompositionError::ResidentDevice)
            .and_then(|result| result)
            .map_err(preparation_error)?;
        let upload_encode_submit_ms = milliseconds(timer);
        let timer = Instant::now();
        // This small readback of the statuses also waits for the preparation on the device.
        let confirmed = await_with_device_errors(&context.device, async {
            // It releases nothing yet, because the others read the same uploads.
            if let Some(tropopause) = &tropopause {
                tropopause.confirm(&context).await?;
            }
            w.release_native_uploads(&context).await?;
            if let Some(density) = &density {
                density.release_native_uploads(&context).await?;
            }
            if let Some(pbl) = &pbl {
                pbl.release_native_uploads(&context).await?;
            }
            if let Some(tropopause) = &tropopause {
                tropopause.release_native_uploads()?;
            }
            Ok(())
        });
        confirmed
            .await
            .map_err(MeteorologyCompositionError::ResidentDevice)
            .and_then(|result| result)
            .map_err(preparation_error)?;

        self.records.push(WeatherRecord {
            epoch_s: epoch,
            snapshot_sha256: host.snapshot.sha256().to_string(),
            native_motion_sha256: w
                .source()
                .identity()
                .normalization
                .source_native_motion_sha256
                .clone(),
            snapshot_value_bytes: host.snapshot_value_bytes(),
            read_ms,
            identity_ms,
            geometry_ms,
            upload_encode_submit_ms,
            device_wait_and_status_ms: milliseconds(timer),
            lookahead,
            from_host_cache,
        });
        Ok(Arc::new(PreparedWeather {
            host,
            uv,
            w,
            density,
            pbl,
            tropopause,
        }))
    }

    /// Prepare the fields of the run against the height target, in one submission. The first analysis of the run defines it.
    fn submit_preparation(
        &mut self,
        snapshot: &IdentifiedSnapshot,
        geometry: &VerticalTransformResult,
    ) -> Result<Preparations, MeteorologyCompositionError> {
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
        // All of them read the same native temperature and humidity, so one upload serves them.
        let requested = self.density.is_some() || self.pbl.is_some() || self.tropopause.is_some();
        let thermodynamics = if requested {
            let owner = Arc::clone(&uv);
            let upload = SharedHeightDensitySource::upload(context, snapshot, view, owner)?;
            Some(upload)
        } else {
            None
        };
        let mut density = None;
        let mut pbl = None;
        let mut tropopause = None;
        if let Some(columns) = &thermodynamics {
            if let Some(preparer) = &self.density {
                density = Some(Arc::new(preparer.prepare(
                    context,
                    columns,
                    &mut encoder,
                )?));
            }
            if let Some(preparer) = &self.pbl {
                let source = PblSurfaceSource::upload(context, snapshot, columns)?;
                pbl = Some(Arc::new(preparer.prepare(context, source, &mut encoder)?));
            }
            if let Some(preparer) = &self.tropopause {
                let prepared = preparer.prepare(context, columns, &mut encoder)?;
                tropopause = Some(Arc::new(prepared));
            }
        }
        context.submit(encoder.finish())?;
        Ok(Preparations {
            uv,
            w,
            density,
            pbl,
            tropopause,
        })
    }
}

#[cfg(test)]
impl<S: WeatherSource> WeatherStream<S> {
    /// Put a foreign analysis into the cache, to test the checks of a hit.
    pub(crate) fn replace_cached(
        &mut self,
        index: usize,
        analysis: Arc<PreparedWeather>,
    ) -> Arc<PreparedWeather> {
        self.cache.replace(index, analysis)
    }

    pub(crate) fn cached(&self, index: usize) -> Arc<PreparedWeather> {
        self.cache.entry(index)
    }

    /// The entry of the host cache at this position.
    pub(crate) fn cached_on_host(&self, index: usize) -> Arc<HostProduct> {
        self.host_cache.as_ref().expect("host cache").entry(index)
    }

    /// Put any host product into the host cache, to test the checks of a hit.
    pub(crate) fn replace_on_host(&mut self, index: usize, product: Arc<HostProduct>) {
        let host_cache = self.host_cache.as_mut().expect("host cache");
        drop(host_cache.replace(index, product));
    }
}

/// What a stream found when it last prepared the analysis of this time.
fn last_record(records: &[WeatherRecord], epoch: i64) -> Option<&WeatherRecord> {
    records.iter().rev().find(|record| record.epoch_s == epoch)
}

fn milliseconds(since: Instant) -> f64 {
    since.elapsed().as_secs_f64() * 1000.0
}
