//! Bounded CPU workers for the host geometry (#588).
//!
//! No column of the geometry needs another one, so the rows of a grid can be calculated at the same
//! time (#570). This file only distributes complete columns. The arithmetic, its order inside a
//! column and all checks stay with their owners, and one worker runs the same code.
//!
//! * **Threads:** each pass starts at most `count - 1` threads and joins them before it returns. The
//!   calling thread takes the first rows itself. There is no global pool and no hidden default, so
//!   a caller that also hashes or loads ahead can divide its processor budget.
//! * **Memory:** the workers write into the result itself, into rows that no other worker can reach.
//!   Only a slice for each level and worker is added.
//! * **Failure:** a worker stops at its first bad column. The error of the first failed rows is
//!   returned, which is the error that one worker finds. The unfinished result is dropped.

use super::VerticalTransformError;
use std::{
    num::NonZeroUsize,
    ops::Range,
    panic::resume_unwind,
    thread::{self, available_parallelism},
};

/// Grid points (columns times model levels) for each worker. With fewer points, starting the threads
/// costs more than they save (`docs/benchmarks/geometry-workers-588-v1.md`).
const POINTS_PER_WORKER: usize = 20_000;

/// How many threads one geometry reconstruction may use, the calling one included.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct GeometryWorkers {
    count: usize,
    points_per_worker: usize,
}

impl GeometryWorkers {
    /// The calling thread alone. The reference for every other count.
    pub const SERIAL: Self = Self {
        count: 1,
        points_per_worker: POINTS_PER_WORKER,
    };
    /// Largest accepted count.
    pub const MAX: usize = 16;
    /// Largest count that [`recommended`](Self::recommended) returns.
    pub const RECOMMENDED: usize = 4;

    /// An explicit processor budget. A small grid uses fewer workers than allowed.
    ///
    /// # Errors
    /// Rejects zero and more than [`MAX`](Self::MAX).
    pub const fn new(count: usize) -> Result<Self, VerticalTransformError> {
        if count == 0 || count > Self::MAX {
            return Err(VerticalTransformError::InvalidWorkerCount { count });
        }
        Ok(Self {
            count,
            ..Self::SERIAL
        })
    }

    /// At most four workers, and at most half of the logical processors of this machine.
    #[must_use]
    pub fn recommended() -> Self {
        let processors = available_parallelism().map_or(1, NonZeroUsize::get);
        Self {
            count: (processors / 2).clamp(1, Self::RECOMMENDED),
            ..Self::SERIAL
        }
    }

    /// Use all workers on small grids, too. It costs time there, so it is for tests and measurements.
    #[must_use]
    pub const fn on_any_grid(self) -> Self {
        Self {
            points_per_worker: 1,
            ..self
        }
    }

    /// The allowed number of threads.
    #[must_use]
    pub const fn count(self) -> usize {
        self.count
    }

    /// The threads that a grid of this size really uses.
    #[must_use]
    pub fn used_for(self, nx: usize, ny: usize, levels: usize) -> usize {
        let points = nx.saturating_mul(ny).saturating_mul(levels);
        let worthwhile = points / self.points_per_worker;
        self.count.min(ny).min(worthwhile).max(1)
    }
}

/// The rows of one worker in a field that is stored X-fastest, then Y, then level.
pub(super) struct Rows<'a> {
    nx: usize,
    first: usize,
    levels: Vec<&'a mut [f32]>,
}

impl Rows<'_> {
    #[inline]
    pub(super) fn get(&self, x: usize, y: usize, level: usize) -> f32 {
        self.levels[level][x + self.nx * (y - self.first)]
    }

    #[inline]
    pub(super) fn set(&mut self, x: usize, y: usize, level: usize, value: f32) {
        self.levels[level][x + self.nx * (y - self.first)] = value;
    }
}

/// Divide a field between the workers. Each one gets its rows of every level.
fn split<'a>(field: &'a mut [f32], nx: usize, ny: usize, bands: &[Range<usize>]) -> Vec<Rows<'a>> {
    let levels = field.len() / (nx * ny);
    let mut parts: Vec<_> = bands
        .iter()
        .map(|rows| Rows {
            nx,
            first: rows.start,
            levels: Vec::with_capacity(levels),
        })
        .collect();
    for mut level in field.chunks_exact_mut(nx * ny) {
        for (part, rows) in parts.iter_mut().zip(bands) {
            let (own, others) = std::mem::take(&mut level).split_at_mut(rows.len() * nx);
            part.levels.push(own);
            level = others;
        }
    }
    parts
}

/// Call `column(x, y, fields)` once for every column, in ascending order inside each worker.
///
/// `fields` are complete output fields. After an error their content is undefined, and the caller
/// must drop them.
pub(super) fn for_each_column<const N: usize>(
    workers: GeometryWorkers,
    [nx, ny, levels]: [usize; 3],
    fields: [&mut [f32]; N],
    column: impl Fn(usize, usize, &mut [Rows<'_>; N]) -> Result<(), VerticalTransformError> + Sync,
) -> Result<(), VerticalTransformError> {
    if nx == 0 || ny == 0 {
        return Ok(());
    }
    let count = workers.used_for(nx, ny, levels);
    let bands: Vec<_> = (0..count)
        .map(|index| index * ny / count..(index + 1) * ny / count)
        .collect();
    let mut parts = fields.map(|field| split(field, nx, ny, &bands).into_iter());
    let mut work = bands.into_iter().map(|rows| {
        let own = parts.each_mut().map(Iterator::next);
        (rows, own.map(|part| part.expect("one part for each band")))
    });
    let run =
        |(rows, mut fields): (Range<usize>, [Rows<'_>; N])| -> Result<(), VerticalTransformError> {
            for y in rows {
                for x in 0..nx {
                    column(x, y, &mut fields)?;
                }
            }
            Ok(())
        };

    let first = work.next().expect("at least one band");
    let (first, others) = thread::scope(|scope| {
        let run = &run;
        let threads: Vec<_> = work
            .map(|part| {
                let name = thread::Builder::new().name("vertical-geometry".into());
                name.spawn_scoped(scope, move || run(part))
            })
            .collect();
        let first = run(first);
        // Join every thread before any result counts, so that the outcome depends on no timing.
        let others: Vec<_> = threads
            .into_iter()
            .map(|thread| thread.map(thread::ScopedJoinHandle::join))
            .collect();
        (first, others)
    });
    first?;
    for outcome in others {
        match outcome {
            Ok(Ok(result)) => result?,
            Ok(Err(panic)) => resume_unwind(panic),
            Err(error) => {
                return Err(VerticalTransformError::WorkerNotStarted { kind: error.kind() })
            }
        }
    }
    Ok(())
}

#[cfg(test)]
#[path = "tests/workers.rs"]
mod tests;
