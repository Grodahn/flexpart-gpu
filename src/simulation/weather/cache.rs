//! Bounded reuse of prepared analyses inside one [`WeatherStream`](super::WeatherStream) (#572).
//!
//! Sequential batches of cohorts pass the same horizon again and again, from its first to its last
//! analysis. A least-recently-used cache that is smaller than the horizon evicts every entry just
//! before its next use. This cache therefore keeps what it has: it admits analyses until a budget
//! is full and replaces none. In every later pass each entry is one hit.
//!
//! The cache belongs to one stream, so device, source, timeline, height target and kernels of all
//! entries are the ones of the stream. [`PreparedWeather::is_reusable`] checks this again for
//! each hit, on the identities that the immutable resources carry. No key contains a cohort.
//! `docs/weather-cache.md` owns the identity, memory and lifetime contract.

use super::{PreparedWeather, WeatherRecord};
use crate::gpu::{shared_height::SharedHeightTarget, GpuContext};
use serde::Serialize;
use std::{collections::BTreeMap, sync::Arc};

/// Requested bytes on the host and on the device. The allocators of both can reserve more.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize)]
pub struct WeatherMemory {
    /// Values of the canonical snapshots and of the vertical geometry.
    pub host_bytes: u64,
    /// Prepared fields and their column status.
    pub gpu_bytes: u64,
}

impl WeatherMemory {
    /// No memory. As a budget it disables the cache.
    pub const NONE: Self = Self {
        host_bytes: 0,
        gpu_bytes: 0,
    };

    fn plus(self, other: Self) -> Self {
        Self {
            host_bytes: self.host_bytes.saturating_add(other.host_bytes),
            gpu_bytes: self.gpu_bytes.saturating_add(other.gpu_bytes),
        }
    }

    fn fits(self, budget: Self) -> bool {
        self.host_bytes <= budget.host_bytes && self.gpu_bytes <= budget.gpu_bytes
    }

    fn max(self, other: Self) -> Self {
        Self {
            host_bytes: self.host_bytes.max(other.host_bytes),
            gpu_bytes: self.gpu_bytes.max(other.gpu_bytes),
        }
    }
}

/// How the requested analyses were served. The adoption of a bracket is not counted here.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize)]
pub struct WeatherCacheCounts {
    /// Requests that an entry served, without reading or preparing anything.
    pub hits: u64,
    /// Requests that needed a preparation. Without a cache these are all.
    pub misses: u64,
    /// Analyses that were prepared completely on the device. Their host part came from the source or
    /// from a host cache (#662).
    pub prepared: u64,
    /// Entries that the cache gave up: for a smaller budget, or because they were not reusable.
    pub evictions: u64,
}

/// State of the cache and its counters.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct WeatherCacheStatistics {
    pub budget: WeatherMemory,
    /// Number of analyses that the cache owns now.
    pub entries: usize,
    /// Memory of these analyses, also of those that a bracket uses at the same time.
    pub held: WeatherMemory,
    /// Largest `held` so far.
    pub peak: WeatherMemory,
    /// Since the start of the stream or the last successful `restart`: one batch of cohorts.
    pub pass: WeatherCacheCounts,
    /// Since the start of the stream.
    pub total: WeatherCacheCounts,
}

impl PreparedWeather {
    /// Requested memory that ends with this analysis. The heights belong to the run. A host cache
    /// (#662) can keep the host part longer. It is the same allocation.
    #[must_use]
    pub fn memory(&self) -> WeatherMemory {
        let density = self.density.iter().flat_map(|density| density.resident());
        let buffers = self.uv.resident().into_iter().chain(self.w.resident());
        let tropopause = self.tropopause.iter().flat_map(|field| field.resident());
        let buffers = buffers.chain(density).chain(tropopause);
        let pbl = self.pbl.iter().map(|pbl| pbl.resident_bytes());
        WeatherMemory {
            host_bytes: self.host.value_bytes(),
            gpu_bytes: buffers
                .map(|buffer| buffer.read_only().size())
                .chain(pbl)
                .sum(),
        }
    }

    /// Whether another preparation of the analysis of `record` could only repeat these resources.
    ///
    /// The snapshot digest covers grid, levels, staggering, time, units and values. The target is
    /// compared as an object: it has one initialization, by one first analysis on one device.
    /// Resources that were lent for unchecked use count as changed.
    pub(super) fn is_reusable(
        &self,
        ctx: &GpuContext,
        target: &SharedHeightTarget,
        record: &WeatherRecord,
    ) -> bool {
        let motion = &self.w.source().identity().normalization;
        self.epoch() == record.epoch_s
            && self.host.snapshot.sha256() == record.snapshot_sha256
            && self.uv.source_identity().snapshot_sha256 == record.snapshot_sha256
            && motion.source_native_motion_sha256 == record.native_motion_sha256
            && self.uv.require_reuse(ctx, self.uv.source(), target).is_ok()
            && std::ptr::eq(self.w.source().uv(), Arc::as_ptr(&self.uv))
            && self.w.vector_is_immutable()
            && self.density.iter().all(|density| {
                density.uses(&self.uv) && density.resident().iter().all(|b| b.is_immutable())
            })
            && self
                .pbl
                .iter()
                .all(|pbl| pbl.uses(&self.uv) && pbl.is_confirmed())
            && self.tropopause.iter().all(|field| {
                field.uses(&self.uv)
                    && field.is_confirmed()
                    && field.resident().iter().all(|b| b.is_immutable())
            })
    }

    /// Whether somebody else owns prepared fields, for example a driver those of the first analysis.
    fn fields_are_shared(&self) -> bool {
        // U/V belong to this analysis, to the source of its W and to the native temperature and
        // humidity, which density, PBL grids and tropopause share.
        let has_columns = self.density.is_some() || self.pbl.is_some() || self.tropopause.is_some();
        let owners = 2 + usize::from(has_columns);
        Arc::strong_count(&self.uv) > owners
            || Arc::strong_count(&self.w) > 1
            || self.density.iter().any(|d| Arc::strong_count(d) > 1)
            || self.pbl.iter().any(|pbl| Arc::strong_count(pbl) > 1)
            || self.tropopause.iter().any(|t| Arc::strong_count(t) > 1)
    }
}

/// Complete analyses by their position in the timeline.
#[derive(Default)]
pub(super) struct WeatherCache {
    budget: WeatherMemory,
    entries: BTreeMap<usize, Arc<PreparedWeather>>,
    peak: WeatherMemory,
    pass: WeatherCacheCounts,
    total: WeatherCacheCounts,
}

impl WeatherCache {
    /// The entry of this position. One that is not reusable is given up and never returned.
    pub(super) fn get(
        &mut self,
        index: usize,
        is_reusable: impl FnOnce(&PreparedWeather) -> bool,
    ) -> Option<Arc<PreparedWeather>> {
        let entry = self.entries.get(&index).map(Arc::clone);
        let reusable = entry.filter(|entry| is_reusable(entry));
        if reusable.is_some() {
            self.count(|counts| counts.hits += 1);
        } else {
            self.evict(index);
            self.count(|counts| counts.misses += 1);
        }
        reusable
    }

    /// Keep a completely prepared analysis if both budgets have room for it.
    pub(super) fn offer(&mut self, index: usize, analysis: &Arc<PreparedWeather>) {
        self.count(|counts| counts.prepared += 1);
        let held = self.held().plus(analysis.memory());
        if held.fits(self.budget) {
            self.entries.insert(index, Arc::clone(analysis));
            self.peak = self.peak.max(held);
        }
    }

    /// Set the budget. Entries that exceed it are evicted from the end of the horizon.
    ///
    /// Only entries without another owner count, because the eviction of others frees nothing.
    /// If they are not enough, nothing changes and the time of an entry in use is returned.
    pub(super) fn set_budget(&mut self, budget: WeatherMemory) -> Result<(), i64> {
        let mut kept = WeatherMemory::NONE;
        let (used, idle): (Vec<_>, Vec<_>) = self
            .entries
            .iter()
            .partition(|(_, entry)| Arc::strong_count(entry) > 1 || entry.fields_are_shared());
        for (_, entry) in used {
            kept = kept.plus(entry.memory());
            if !kept.fits(budget) {
                return Err(entry.epoch());
            }
        }
        let mut evicted = Vec::new();
        for (index, entry) in idle {
            let with_entry = kept.plus(entry.memory());
            if evicted.is_empty() && with_entry.fits(budget) {
                kept = with_entry;
            } else {
                evicted.push(*index);
            }
        }
        for index in evicted {
            self.evict(index);
        }
        self.budget = budget;
        Ok(())
    }

    /// Give up all entries after a failure. A bracket in use keeps its own analyses.
    pub(super) fn clear(&mut self) {
        self.entries.clear();
    }

    pub(super) fn contains(&self, index: usize) -> bool {
        self.entries.contains_key(&index)
    }

    pub(super) fn start_pass(&mut self) {
        self.pass = WeatherCacheCounts::default();
    }

    /// Owners of this analysis inside the cache: one or none.
    pub(super) fn owners_of(&self, analysis: &Arc<PreparedWeather>) -> usize {
        let mut entries = self.entries.values();
        usize::from(entries.any(|entry| Arc::ptr_eq(entry, analysis)))
    }

    pub(super) fn statistics(&self) -> WeatherCacheStatistics {
        WeatherCacheStatistics {
            budget: self.budget,
            entries: self.entries.len(),
            held: self.held(),
            peak: self.peak,
            pass: self.pass,
            total: self.total,
        }
    }

    fn held(&self) -> WeatherMemory {
        let entries = self.entries.values().map(|entry| entry.memory());
        entries.fold(WeatherMemory::NONE, WeatherMemory::plus)
    }

    fn evict(&mut self, index: usize) {
        if self.entries.remove(&index).is_some() {
            self.count(|counts| counts.evictions += 1);
        }
    }

    fn count(&mut self, add: impl Fn(&mut WeatherCacheCounts)) {
        add(&mut self.pass);
        add(&mut self.total);
    }

    /// Replace an entry by any analysis, which the public interface cannot do.
    #[cfg(test)]
    pub(super) fn replace(
        &mut self,
        index: usize,
        analysis: Arc<PreparedWeather>,
    ) -> Arc<PreparedWeather> {
        let entry = self.entries.insert(index, analysis);
        entry.expect("cached analysis")
    }

    #[cfg(test)]
    pub(super) fn entry(&self, index: usize) -> Arc<PreparedWeather> {
        Arc::clone(&self.entries[&index])
    }
}
