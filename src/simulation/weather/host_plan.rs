//! Admission of the lookahead (#573) and the host cache (#662) within one host budget.
//!
//! Both change when and how often the host part of an analysis is prepared, never what it contains.
//! [`HostWeatherPlan::admit`] is the only place that gives host memory to them:
//!
//! 1. The cohorts are planned together with the slot of the lookahead. If the budgets refuse this, they
//!    are planned once more without the slot, and every analysis is prepared synchronously.
//! 2. The host cache gets what this partition leaves free, in whole analyses. It never takes memory from
//!    a cohort, so it cannot add a batch, and the number of batches that justifies it stays fixed.
//!
//! These are at most three calculations and no loop. The slot comes first because one analysis of memory
//! hides up to `B (N - 2)` host preparations of `N` analyses in `B` batches there, and avoids `B - 1` in
//! the cache. `docs/weather-host-plan.md` owns the rule and its evidence.

use super::super::cohort_plan::{CohortPlan, CohortPlanError};
use super::{WeatherSource, WeatherStream};
use serde::Serialize;

/// Analyses that the host needs without any option: the bracket. While an analysis loads, the earlier
/// one of the last bracket is already released.
const BRACKET_ANALYSES: u64 = 2;
/// The one analysis that waits for its bracket during the transport.
const LOOKAHEAD_ANALYSES: u64 = 1;

/// What the admission must know about the weather of a run.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct HostWeatherDemand {
    /// Snapshot and vertical geometry of one analysis [bytes], as
    /// [`PreparedWeather::memory`](super::PreparedWeather::memory) counts them.
    pub analysis_host_bytes: u64,
    /// Analyses of one pass over the horizon.
    pub analyses_per_pass: u32,
    /// Analyses that the cache of complete analyses keeps (#572). The host cache never has them, too.
    pub complete_cache_entries: u32,
}

/// Why an option has its memory or has none. Every value is an ordinary result of the planning.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum HostWeatherDecision {
    /// Everything that the run can use.
    Admitted,
    /// The budget has room for a part of the reusable analyses.
    AdmittedInPart,
    /// The budget has no room for one analysis.
    HostBudget,
    /// One bracket has no coming analysis.
    SingleBracket,
    /// One batch goes through the horizon once and uses nothing again.
    SingleBatch,
    /// The cache of complete analyses keeps the whole horizon already.
    CompleteCache,
}

/// Memory of the lookahead.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct LookaheadAdmission {
    pub decision: HostWeatherDecision,
    /// Memory of the analysis that waits, or zero without a lookahead [bytes].
    pub host_bytes: u64,
    /// Analyses that the worker will prepare in all batches.
    pub expected_analyses: u64,
}

/// Memory of the host cache.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct HostCacheAdmission {
    pub decision: HostWeatherDecision,
    /// Capacity in analyses. Zero creates no cache.
    pub entries: u64,
    /// The same capacity [bytes].
    pub host_bytes: u64,
    /// Analyses of one pass that a later batch could take from this cache.
    pub reusable_analyses: u64,
    /// Expected reuse: host preparations that the capacity avoids in all later batches.
    pub expected_hits: u64,
}

/// Host memory of the weather preparation, for the receipt of a run.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize)]
pub struct HostWeatherPlan {
    pub analysis_host_bytes: u64,
    pub analyses_per_pass: u64,
    pub batches: u64,
    pub lookahead: LookaheadAdmission,
    pub host_cache: HostCacheAdmission,
    /// Host preparations of all batches with this plan. Without both caches it would be
    /// `analyses_per_pass * batches`.
    pub expected_host_preparations: u64,
    /// Declared host budget. Without one there is no host cache, because it would have no limit.
    pub host_budget_bytes: Option<u64>,
    /// Part of the budget that no plan uses.
    pub host_reserve_bytes: u64,
    /// Budget without the reserve that cohorts, bracket and lookahead leave to the cache.
    pub free_before_cache_bytes: u64,
    /// Planned peak of the host with everything that is admitted.
    pub planned_host_peak_bytes: u64,
}

impl HostWeatherPlan {
    /// Plan the cohorts and the host memory of their weather together.
    ///
    /// `plan_cohorts` calculates the partition for a number of host bytes that analyses occupy during the
    /// whole run: bracket, lookahead and cache. It must add them to the other
    /// [`HostMemory::declared_fixed_bytes`](super::super::cohort_plan::HostMemory::declared_fixed_bytes)
    /// and change nothing else.
    ///
    /// # Errors
    /// Returns the refusal of `plan_cohorts` if the budgets do not admit the synchronous run either, and
    /// rejects sizes that overflow.
    pub fn admit<E: From<CohortPlanError>>(
        demand: HostWeatherDemand,
        plan_cohorts: impl Fn(u64) -> Result<CohortPlan, E>,
    ) -> Result<(CohortPlan, Self), E> {
        let analysis = demand.analysis_host_bytes;
        let horizon = u64::from(demand.analyses_per_pass);
        let bracket = bytes_of(BRACKET_ANALYSES, analysis)?;
        let with_slot = bytes_of(BRACKET_ANALYSES + LOOKAHEAD_ANALYSES, analysis)?;

        let (partition, weather_bytes, ahead) = if horizon <= BRACKET_ANALYSES {
            let decision = HostWeatherDecision::SingleBracket;
            (plan_cohorts(bracket)?, bracket, decision)
        } else if let Ok(partition) = plan_cohorts(with_slot) {
            (partition, with_slot, HostWeatherDecision::Admitted)
        } else {
            // Any other cause refuses this plan, too, and is its error.
            let decision = HostWeatherDecision::HostBudget;
            (plan_cohorts(bracket)?, bracket, decision)
        };

        let batches = partition.batch_count;
        let on_device = u64::from(demand.complete_cache_entries).min(horizon);
        let reusable = horizon - on_device;
        let free = partition.host.configured_bytes.map_or(0, |configured| {
            (configured - partition.host.reserve_bytes)
                .saturating_sub(partition.host.batch_peak_bytes)
        });
        let affordable = free.checked_div(analysis).unwrap_or(0).min(reusable);
        let (cached, entries) = match affordable {
            _ if batches < 2 => (HostWeatherDecision::SingleBatch, 0),
            _ if reusable == 0 => (HostWeatherDecision::CompleteCache, 0),
            0 => (HostWeatherDecision::HostBudget, 0),
            all if all == reusable => (HostWeatherDecision::Admitted, all),
            part => (HostWeatherDecision::AdmittedInPart, part),
        };
        let cache_bytes = bytes_of(entries, analysis)?;
        let plan = if entries == 0 {
            partition
        } else {
            let total = weather_bytes.checked_add(cache_bytes).ok_or(OVERFLOW)?;
            let plan = plan_cohorts(total)?;
            require_same_partition(&plan, &partition)?;
            plan
        };

        let later = batches.saturating_sub(1);
        // The kept analyses are the first ones of the horizon. A worker starts from the third one on.
        let prepared_again = horizon - on_device - entries;
        let ahead_again =
            horizon - (on_device + entries).clamp(BRACKET_ANALYSES.min(horizon), horizon);
        let is_ahead = ahead == HostWeatherDecision::Admitted;
        let times = |passes: u64, count: u64| passes.checked_mul(count).ok_or(OVERFLOW);
        let host_plan = Self {
            analysis_host_bytes: analysis,
            analyses_per_pass: horizon,
            batches,
            lookahead: LookaheadAdmission {
                decision: ahead,
                host_bytes: if is_ahead { analysis } else { 0 },
                expected_analyses: if is_ahead {
                    horizon - BRACKET_ANALYSES + times(later, ahead_again)?
                } else {
                    0
                },
            },
            host_cache: HostCacheAdmission {
                decision: cached,
                entries,
                host_bytes: cache_bytes,
                reusable_analyses: reusable,
                expected_hits: times(later, entries)?,
            },
            expected_host_preparations: horizon + times(later, prepared_again)?,
            host_budget_bytes: plan.host.configured_bytes,
            host_reserve_bytes: plan.host.reserve_bytes,
            free_before_cache_bytes: free,
            planned_host_peak_bytes: plan.host.batch_peak_bytes,
        };
        Ok((plan, host_plan))
    }
}

impl<S: WeatherSource + Send + 'static> WeatherStream<S> {
    /// Prepare the analyses as `plan` admits it. An option without memory does not exist in the stream.
    ///
    /// The plan of the cohorts that belongs to `plan` already contains all of this memory.
    #[must_use]
    pub fn with_host_plan(mut self, plan: &HostWeatherPlan) -> Self {
        if plan.lookahead.host_bytes > 0 {
            self = self.with_host_lookahead(plan.lookahead.host_bytes);
        }
        if plan.host_cache.host_bytes > 0 {
            self = self.with_host_cache(plan.host_cache.host_bytes);
        }
        self
    }
}

const OVERFLOW: CohortPlanError = CohortPlanError::SizeOverflow("host weather");

fn bytes_of(analyses: u64, analysis_host_bytes: u64) -> Result<u64, CohortPlanError> {
    analyses.checked_mul(analysis_host_bytes).ok_or(OVERFLOW)
}

/// The cache uses only free memory, so its bytes cannot move a particle to another cohort or batch.
fn require_same_partition(plan: &CohortPlan, before: &CohortPlan) -> Result<(), CohortPlanError> {
    let partition = |plan: &CohortPlan| {
        (
            plan.cohort_capacity,
            plan.cohort_count,
            plan.resident_full_cohorts,
            plan.batch_count,
            plan.gpu,
        )
    };
    if partition(plan) == partition(before) {
        Ok(())
    } else {
        Err(CohortPlanError::HostCachePartition)
    }
}

#[cfg(test)]
#[path = "host_plan_tests.rs"]
mod tests;
