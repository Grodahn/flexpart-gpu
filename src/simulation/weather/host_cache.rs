//! Bounded reuse of the host part of a preparation between passes over the horizon (#662).
//!
//! [`prepare_on_host`](super::lookahead::prepare_on_host) reads, verifies, decodes, identifies and
//! reconstructs. Its result, one [`HostProduct`], is immutable and depends on no device. This tier
//! keeps it, so a later pass only uploads and prepares on the device. It holds no device memory.
//!
//! Admission is the one of the [cache of complete analyses](super::cache) and for its reason: the
//! passes are linear, so entries are kept until the budget is full and none is replaced.
//! `docs/weather-cache.md` owns the contract.

use super::{lookahead::AnalysisSpace, WeatherRecord};
use crate::meteorology::{
    vertical::{NormalizedVerticalMotion, VerticalTransformResult},
    IdentifiedSnapshot,
};
use serde::Serialize;
use std::{collections::BTreeMap, sync::Arc};

/// Verified host data of one analysis: everything that its device preparation reads.
///
/// The geometry contains the vertical motion in m/s and the digest of the native motion. The native
/// values themselves have no further use and are not kept.
pub(crate) struct HostProduct {
    /// Validity time \[s since 1970\].
    pub(super) epoch: i64,
    pub(super) snapshot: IdentifiedSnapshot,
    pub(super) geometry: VerticalTransformResult,
}

impl HostProduct {
    /// Values of the snapshot and of the vertical geometry [bytes]. Level tables and identities
    /// add a few kilobytes, which are not counted.
    pub(super) fn value_bytes(&self) -> u64 {
        (self.snapshot_value_bytes() + self.geometry.value_bytes()) as u64
    }

    pub(super) fn snapshot_value_bytes(&self) -> usize {
        let fields = self.snapshot.fields.iter();
        fields
            .map(|field| std::mem::size_of_val(field.values.as_slice()))
            .sum()
    }

    /// The snapshot of one product with the geometry of another one, which no preparation gives.
    #[cfg(test)]
    pub(crate) fn mixed(&self, geometry_of: &Self) -> Arc<Self> {
        Arc::new(Self {
            epoch: self.epoch,
            snapshot: self.snapshot.clone(),
            geometry: geometry_of.geometry.clone(),
        })
    }

    /// Whether another host preparation of the analysis of `record` could only repeat this data.
    ///
    /// The digests were computed from the data, which nobody can change since. The geometry carries
    /// those of the snapshot and of the native motion from which it was derived.
    fn is_reusable(&self, record: &WeatherRecord, space: &AnalysisSpace) -> bool {
        let Ok(view) = self.geometry.runtime_view() else {
            return false;
        };
        let motion = view
            .vertical_velocity()
            .map(NormalizedVerticalMotion::provenance);
        self.epoch == record.epoch_s
            && self.snapshot.sha256() == record.snapshot_sha256
            && view.provenance().source_snapshot_sha256 == record.snapshot_sha256
            && motion.is_some_and(|m| m.source_native_motion_sha256 == record.native_motion_sha256)
            && space.is_that_of(&self.snapshot)
    }
}

/// How the host cache served the analyses that needed a device preparation.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize)]
pub struct WeatherHostCacheCounts {
    /// Avoided host preparations: no read, decoding, identity or geometry.
    pub hits: u64,
    /// Complete host preparations, by the caller or by a lookahead.
    pub misses: u64,
    /// Analyses that became entries.
    pub admitted: u64,
    /// Prepared analyses for which the budget had no room.
    pub over_budget: u64,
    /// Entries that the cache gave up: not reusable, or taken over by the cache of complete analyses.
    pub evictions: u64,
}

/// State of the host cache and its counters.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize)]
pub struct WeatherHostCacheStatistics {
    pub host_budget_bytes: u64,
    /// Number of analyses that the cache owns now.
    pub entries: usize,
    /// Memory of these analyses, also of those that a bracket uses at the same time.
    pub held_bytes: u64,
    /// Largest `held_bytes` so far.
    pub peak_bytes: u64,
    /// Since the start of the stream or the last successful `restart`: one batch of cohorts.
    pub pass: WeatherHostCacheCounts,
    /// Since the start of the stream.
    pub total: WeatherHostCacheCounts,
}

/// Host products by their position in the timeline.
pub(super) struct HostCache {
    entries: BTreeMap<usize, Arc<HostProduct>>,
    /// Budget, peak and counters. The state of the entries is filled in on request.
    statistics: WeatherHostCacheStatistics,
}

impl HostCache {
    pub(super) fn new(host_budget_bytes: u64) -> Self {
        Self {
            entries: BTreeMap::new(),
            statistics: WeatherHostCacheStatistics {
                host_budget_bytes,
                ..WeatherHostCacheStatistics::default()
            },
        }
    }

    /// The entry of this position. One that is not reusable is given up and never returned.
    pub(super) fn get(
        &mut self,
        index: usize,
        record: Option<&WeatherRecord>,
        space: Option<&AnalysisSpace>,
    ) -> Option<Arc<HostProduct>> {
        let entry = self.entries.get(&index).map(Arc::clone);
        let reusable = entry.filter(|entry| {
            let expected = record.zip(space);
            expected.is_some_and(|(record, space)| entry.is_reusable(record, space))
        });
        if reusable.is_some() {
            self.count(|counts| counts.hits += 1);
        } else {
            self.give_up(index);
            self.count(|counts| counts.misses += 1);
        }
        reusable
    }

    /// Keep an analysis that the device has confirmed, if the budget has room for it.
    pub(super) fn offer(&mut self, index: usize, product: &Arc<HostProduct>) {
        if self.contains(index) {
            return;
        }
        let held = self.held_bytes().saturating_add(product.value_bytes());
        if held > self.statistics.host_budget_bytes {
            self.count(|counts| counts.over_budget += 1);
            return;
        }
        self.entries.insert(index, Arc::clone(product));
        self.statistics.peak_bytes = self.statistics.peak_bytes.max(held);
        self.count(|counts| counts.admitted += 1);
    }

    pub(super) fn give_up(&mut self, index: usize) {
        if self.entries.remove(&index).is_some() {
            self.count(|counts| counts.evictions += 1);
        }
    }

    /// Give up all entries after a failure.
    pub(super) fn clear(&mut self) {
        self.entries.clear();
    }

    pub(super) fn contains(&self, index: usize) -> bool {
        self.entries.contains_key(&index)
    }

    pub(super) fn start_pass(&mut self) {
        self.statistics.pass = WeatherHostCacheCounts::default();
    }

    pub(super) fn statistics(&self) -> WeatherHostCacheStatistics {
        WeatherHostCacheStatistics {
            entries: self.entries.len(),
            held_bytes: self.held_bytes(),
            ..self.statistics
        }
    }

    fn held_bytes(&self) -> u64 {
        self.entries.values().map(|entry| entry.value_bytes()).sum()
    }

    fn count(&mut self, add: impl Fn(&mut WeatherHostCacheCounts)) {
        add(&mut self.statistics.pass);
        add(&mut self.statistics.total);
    }

    /// Replace an entry by any product, which the public interface cannot do.
    #[cfg(test)]
    pub(super) fn replace(&mut self, index: usize, product: Arc<HostProduct>) -> Arc<HostProduct> {
        let entry = self.entries.insert(index, product);
        entry.expect("cached analysis")
    }

    #[cfg(test)]
    pub(super) fn entry(&self, index: usize) -> Arc<HostProduct> {
        Arc::clone(&self.entries[&index])
    }
}

#[cfg(test)]
mod tests {
    /// Host preparations of `passes` linear passes with a least-recently-used cache.
    fn preparations_with_lru(analyses: usize, passes: usize, capacity: usize) -> usize {
        let mut recent: Vec<usize> = Vec::new();
        let mut preparations = 0;
        for index in (0..passes).flat_map(|_| 0..analyses) {
            if let Some(place) = recent.iter().position(|kept| *kept == index) {
                recent.remove(place);
            } else {
                preparations += 1;
            }
            recent.push(index);
            if recent.len() > capacity {
                recent.remove(0);
            }
        }
        preparations
    }

    /// Why this tier replaces nothing: a sliding cache below the horizon never has a hit. The
    /// stream tests count the same numbers for the prefix.
    #[test]
    fn test_weather_host_cache_prefix_beats_a_sliding_cache_below_the_horizon() {
        let prefix = |analyses: usize, passes: usize, capacity: usize| {
            analyses + (passes - 1) * (analyses - capacity.min(analyses))
        };
        // Analyses, passes, entries, and preparations without a cache, with LRU and with the prefix:
        // stage B in 3 batches, then Europe in 29 batches for 48 h and for 21 days.
        for (analyses, passes, capacity, none, lru, expected) in [
            (9, 3, 4, 27, 27, 19),
            (9, 3, 9, 27, 9, 9),
            (17, 29, 16, 493, 493, 45),
            (17, 29, 17, 493, 17, 17),
            (169, 29, 16, 4901, 4901, 4453),
            (169, 29, 30, 4901, 4901, 4061),
            (169, 29, 43, 4901, 4901, 3697),
            (169, 29, 169, 4901, 169, 169),
        ] {
            assert_eq!(prefix(analyses, passes, 0), none);
            assert_eq!(preparations_with_lru(analyses, passes, capacity), lru);
            assert_eq!(prefix(analyses, passes, capacity), expected);
        }
    }
}
