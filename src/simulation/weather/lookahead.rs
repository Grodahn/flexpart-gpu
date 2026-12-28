//! Bounded lookahead: the host part of the coming analysis runs during the transport (#573).
//!
//! The preparation of an analysis has a host part (read, verify, decode, identity, geometry) and a
//! device part. [`prepare_on_host`] is the host part, for the synchronous path and for the
//! lookahead. It gets no device, so a lookahead can neither submit nor wait there.
//!
//! One [`Worker`] is one thread for one analysis. It starts after a bracket was delivered and ends
//! with its analysis. The stream starts the next one only after it has taken the result, so at most
//! one finished analysis waits. `docs/weather-lookahead.md` owns the contract.

use super::{host_cache::HostProduct, milliseconds, WeatherError, WeatherSource};
use crate::meteorology::{
    vertical::{reconstruct_vertical_geometry_with_workers, GeometryWorkers},
    HorizontalGrid, IdentifiedSnapshot, Snapshot, VerticalCoordinate,
};
use serde::Serialize;
use std::{
    any::Any,
    io,
    sync::{
        atomic::{AtomicBool, Ordering},
        Arc, Mutex, MutexGuard, PoisonError,
    },
    thread::{self, JoinHandle},
    time::Instant,
};

/// What the lookahead of a stream did. No count depends on the speed of the worker.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize)]
pub struct WeatherLookaheadStatistics {
    /// Limit for the analysis that waits for the stream [bytes].
    pub host_budget_bytes: u64,
    /// Largest such analysis so far: snapshot and vertical geometry [bytes].
    pub peak_host_bytes: u64,
    /// Analyses that a worker started.
    pub started: u64,
    /// Analyses that the stream took from a worker, also failed ones.
    pub taken: u64,
    /// Analyses that were started and then given up.
    pub cancelled: u64,
    /// Analyses that were left to the synchronous path, because they do not fit into the budget.
    pub over_budget: u64,
}

/// Wall times of an analysis that was prepared ahead. The worker overlapped the caller for the
/// difference of both.
#[derive(Debug, Clone, Copy, PartialEq, Serialize)]
pub struct WeatherLookaheadTimes {
    /// Complete host part on the worker.
    pub worker_ms: f64,
    /// How long the stream had to wait for the worker.
    pub wait_ms: f64,
}

/// Grid and coordinate of the first analysis, which all others must have.
pub(super) struct AnalysisSpace {
    grid: HorizontalGrid,
    vertical: VerticalCoordinate,
}

impl AnalysisSpace {
    pub(super) fn of(snapshot: &Snapshot) -> Self {
        Self {
            grid: snapshot.horizontal_grid.clone(),
            vertical: snapshot.vertical_coordinate.clone(),
        }
    }

    pub(super) fn is_that_of(&self, snapshot: &Snapshot) -> bool {
        self.grid == snapshot.horizontal_grid && self.vertical == snapshot.vertical_coordinate
    }
}

/// Everything that the host part of one analysis depends on, except the source.
pub(super) struct HostTask {
    /// Position in the timeline.
    pub(super) index: usize,
    /// Declared validity time \[s since 1970\].
    pub(super) epoch: i64,
    /// `None` for the first analysis.
    pub(super) space: Option<Arc<AnalysisSpace>>,
    pub(super) geometry_workers: GeometryWorkers,
}

/// Result of the host part, and how it was obtained.
pub(super) struct HostAnalysis {
    pub(super) product: Arc<HostProduct>,
    /// An earlier pass prepared it. Then all times are zero.
    pub(super) from_host_cache: bool,
    pub(super) read_ms: f64,
    pub(super) identity_ms: f64,
    pub(super) geometry_ms: f64,
    pub(super) lookahead: Option<WeatherLookaheadTimes>,
}

impl HostAnalysis {
    /// A product that the host cache kept.
    pub(super) fn reused(product: Arc<HostProduct>) -> Self {
        Self {
            product,
            from_host_cache: true,
            read_ms: 0.0,
            identity_ms: 0.0,
            geometry_ms: 0.0,
            lookahead: None,
        }
    }
}

/// The source, also after a panic of an earlier reader. Such a stream has failed anyway.
pub(super) fn lock<S>(source: &Mutex<S>) -> MutexGuard<'_, S> {
    source.lock().unwrap_or_else(PoisonError::into_inner)
}

/// Read, verify and identify one analysis and reconstruct its vertical geometry.
///
/// `is_cancelled` is asked before each step. A step itself always runs to its end.
pub(super) fn prepare_on_host<S: WeatherSource>(
    source: &Mutex<S>,
    task: &HostTask,
    is_cancelled: impl Fn() -> bool,
) -> Result<HostAnalysis, WeatherError> {
    let epoch = task.epoch;
    let go_on = || {
        if is_cancelled() {
            return Err(WeatherError::Cancelled(epoch));
        }
        Ok(())
    };
    go_on()?;
    let timer = Instant::now();
    let input = lock(source)
        .read(task.index)
        .map_err(|source| WeatherError::Read { epoch, source })?;
    let read_ms = milliseconds(timer);
    go_on()?;
    require_consistent(epoch, &input.snapshot, task.space.as_deref())?;

    let geometry_error = |source| WeatherError::Geometry { epoch, source };
    let timer = Instant::now();
    // The one identity of this analysis. Every bracket that adopts it uses this value.
    let snapshot = IdentifiedSnapshot::new(input.snapshot).map_err(geometry_error)?;
    let identity_ms = milliseconds(timer);
    go_on()?;
    let timer = Instant::now();
    let geometry = reconstruct_vertical_geometry_with_workers(
        &snapshot,
        &input.interface_motion,
        task.geometry_workers,
    )
    .map_err(geometry_error)?;
    Ok(HostAnalysis {
        product: Arc::new(HostProduct {
            epoch,
            snapshot,
            geometry,
        }),
        from_host_cache: false,
        read_ms,
        identity_ms,
        geometry_ms: milliseconds(timer),
        lookahead: None,
    })
}

fn require_consistent(
    epoch: i64,
    snapshot: &Snapshot,
    space: Option<&AnalysisSpace>,
) -> Result<(), WeatherError> {
    let error = |property| Err(WeatherError::Inconsistent { epoch, property });
    let mut times = snapshot.fields.iter().map(|field| &field.time);
    if !times.all(|time| time.valid_time_epoch_seconds == epoch) {
        return error("validity time");
    }
    let Some(space) = space else { return Ok(()) };
    if space.grid != snapshot.horizontal_grid {
        return error("horizontal grid");
    }
    if space.vertical != snapshot.vertical_coordinate {
        return error("vertical coordinate");
    }
    Ok(())
}

/// One thread with the host part of one analysis. Whoever drops it cancels it and waits for its end,
/// so no thread and no open file outlives the stream.
struct Worker {
    index: usize,
    epoch: i64,
    cancelled: Arc<AtomicBool>,
    /// `None` only after the end of the thread.
    thread: Option<JoinHandle<Result<HostAnalysis, WeatherError>>>,
}

impl Worker {
    fn spawn<S: WeatherSource + Send + 'static>(
        source: &Arc<Mutex<S>>,
        task: HostTask,
    ) -> io::Result<Self> {
        let (index, epoch) = (task.index, task.epoch);
        let cancelled = Arc::new(AtomicBool::new(false));
        let (source, flag) = (Arc::clone(source), Arc::clone(&cancelled));
        let thread = thread::Builder::new()
            .name("weather-lookahead".into())
            .spawn(move || {
                let timer = Instant::now();
                let is_cancelled = || flag.load(Ordering::Relaxed);
                let mut analysis = prepare_on_host(&source, &task, is_cancelled)?;
                analysis.lookahead = Some(WeatherLookaheadTimes {
                    worker_ms: milliseconds(timer),
                    wait_ms: 0.0,
                });
                Ok(analysis)
            })?;
        Ok(Self {
            index,
            epoch,
            cancelled,
            thread: Some(thread),
        })
    }

    /// Wait for the thread and return its result.
    fn finish(mut self) -> Result<HostAnalysis, WeatherError> {
        let epoch = self.epoch;
        let timer = Instant::now();
        let Some(thread) = self.thread.take() else {
            return Err(WeatherError::Cancelled(epoch));
        };
        let result = thread.join().map_err(|panic| WeatherError::Lookahead {
            epoch,
            reason: panic_text(panic.as_ref()),
        })?;
        let mut analysis = result?;
        if let Some(times) = &mut analysis.lookahead {
            times.wait_ms = milliseconds(timer);
        }
        Ok(analysis)
    }
}

impl Drop for Worker {
    fn drop(&mut self) {
        self.cancelled.store(true, Ordering::Relaxed);
        if let Some(thread) = self.thread.take() {
            // Nobody asked for this analysis, so its result and its failure have no meaning.
            drop(thread.join());
        }
    }
}

fn panic_text(panic: &(dyn Any + Send)) -> String {
    let text = panic.downcast_ref::<&str>().map(ToString::to_string);
    text.or_else(|| panic.downcast_ref::<String>().cloned())
        .unwrap_or_else(|| "panic without a message".into())
}

type SpawnWorker<S> = fn(&Arc<Mutex<S>>, HostTask) -> io::Result<Worker>;

/// The lookahead of one stream: one slot for one analysis.
pub(super) struct Lookahead<S> {
    /// Chosen where `S` is known to be `Send`, so that the synchronous path does not require it.
    spawn: SpawnWorker<S>,
    slot: Option<Worker>,
    statistics: WeatherLookaheadStatistics,
}

impl<S: WeatherSource> Lookahead<S> {
    pub(super) fn new(host_budget_bytes: u64) -> Self
    where
        S: Send + 'static,
    {
        Self {
            spawn: Worker::spawn::<S>,
            slot: None,
            statistics: WeatherLookaheadStatistics {
                host_budget_bytes,
                ..WeatherLookaheadStatistics::default()
            },
        }
    }

    /// Start the analysis of `task`, if one of `expected_bytes` fits into the budget.
    pub(super) fn start(
        &mut self,
        source: &Arc<Mutex<S>>,
        task: HostTask,
        expected_bytes: u64,
    ) -> Result<(), WeatherError> {
        self.cancel();
        if expected_bytes > self.statistics.host_budget_bytes {
            self.statistics.over_budget += 1;
            return Ok(());
        }
        let epoch = task.epoch;
        let worker = (self.spawn)(source, task).map_err(|error| WeatherError::Lookahead {
            epoch,
            reason: error.to_string(),
        })?;
        self.slot = Some(worker);
        self.statistics.started += 1;
        Ok(())
    }

    /// Take this analysis out of the slot, or return `None` if no worker has it.
    ///
    /// A failure is the one that the synchronous path would have found, at the same request.
    pub(super) fn take(&mut self, index: usize) -> Result<Option<HostAnalysis>, WeatherError> {
        let Some(worker) = self.slot.take_if(|worker| worker.index == index) else {
            return Ok(None);
        };
        self.statistics.taken += 1;
        let epoch = worker.epoch;
        let analysis = worker.finish()?;
        let bytes = analysis.product.value_bytes();
        self.statistics.peak_host_bytes = self.statistics.peak_host_bytes.max(bytes);
        let budget = self.statistics.host_budget_bytes;
        if bytes > budget {
            let reason = format!("it needs {bytes} bytes on the host, the budget is {budget}");
            return Err(WeatherError::Lookahead { epoch, reason });
        }
        Ok(Some(analysis))
    }

    /// Give up the analysis in the slot. Waits until the current step of its worker has ended.
    pub(super) fn cancel(&mut self) {
        if self.slot.take().is_some() {
            self.statistics.cancelled += 1;
        }
    }

    pub(super) fn statistics(&self) -> WeatherLookaheadStatistics {
        self.statistics
    }
}

#[cfg(test)]
mod tests {
    use super::super::{WeatherInput, WeatherReadError, WeatherTimeline};
    use super::*;
    use crate::meteorology::vertical::{
        NativeVerticalMotion, NativeVerticalMotionKind, NativeVerticalMotionProvenance,
        NativeVerticalMotionSign, NativeVerticalMotionUnit,
    };
    use crate::meteorology::{
        LongitudeDomain, SchemaIdentity, VerticalCoordinateKind, VerticalOrdering,
        VerticalReference, VerticalStaggering,
    };
    use std::cell::Cell;

    /// Counts its reads and delivers an analysis without any field.
    struct Empty(WeatherTimeline, usize);

    impl WeatherSource for Empty {
        fn timeline(&self) -> &WeatherTimeline {
            &self.0
        }

        fn read(&mut self, _: usize) -> Result<WeatherInput, WeatherReadError> {
            self.1 += 1;
            let snapshot = Snapshot {
                schema: SchemaIdentity::default(),
                horizontal_grid: HorizontalGrid {
                    nx: 1,
                    ny: 1,
                    xlon0_deg: 0.0,
                    ylat0_deg: 0.0,
                    dx_deg: 1.0,
                    dy_deg: 1.0,
                    longitude_domain: LongitudeDomain::Minus180To180,
                },
                vertical_coordinate: VerticalCoordinate {
                    kind: VerticalCoordinateKind::HybridSigmaPressure,
                    reference: VerticalReference::ModelNative,
                    ordering: VerticalOrdering::Increasing,
                    level_values: Vec::new(),
                    interface_values: None,
                    hybrid_a_interface_pa: None,
                    hybrid_b_interface: None,
                    reference_surface_pressure_pa: None,
                    surface_pressure_dependency: None,
                    terrain_following: None,
                },
                fields: Vec::new(),
            };
            Ok(WeatherInput {
                snapshot,
                interface_motion: NativeVerticalMotion {
                    kind: NativeVerticalMotionKind::PressureVelocityOmega,
                    unit: NativeVerticalMotionUnit::PascalPerSecond,
                    sign: NativeVerticalMotionSign::PositivePressureIncreasing,
                    vertical_staggering: VerticalStaggering::LevelInterface,
                    values: Vec::new(),
                    provenance: NativeVerticalMotionProvenance {
                        source_id: String::new(),
                    },
                },
            })
        }
    }

    /// A cancelled worker does no further step. Without a cancellation the empty analysis fails.
    #[test]
    fn test_weather_lookahead_stops_before_the_next_step() {
        for (cancelled_after, reads) in [(0, 0), (1, 1), (usize::MAX, 1)] {
            let timeline = WeatherTimeline::new(vec![7], 1).expect("timeline");
            let source = Mutex::new(Empty(timeline, 0));
            let task = HostTask {
                index: 0,
                epoch: 7,
                space: None,
                geometry_workers: GeometryWorkers::SERIAL,
            };
            let asked = Cell::new(0);
            let is_cancelled = || asked.replace(asked.get() + 1) >= cancelled_after;
            let error = prepare_on_host(&source, &task, is_cancelled).err();
            let cancelled = matches!(error, Some(WeatherError::Cancelled(7)));
            assert_eq!(cancelled, cancelled_after < 2, "{error:?}");
            assert!(cancelled || matches!(error, Some(WeatherError::Geometry { .. })));
            assert_eq!(lock(&source).1, reads);
        }
    }
}
