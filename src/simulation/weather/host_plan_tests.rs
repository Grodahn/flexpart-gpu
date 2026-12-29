//! Budgets of the common admission, with the real cohort planner on the stage B grid. No device.

use super::super::super::cohort_plan::{
    CohortDeviceLimits, CohortPlanRequest, CohortRunFeatures, HostMemory, LimitingResource,
    MemoryBudget, MeteorologyResidency, SafetyMargin,
};
use super::super::WeatherMemory;
use super::*;
use std::cell::Cell;

/// One analysis of stage B (docs/weather-cache.md) [bytes].
const ANALYSIS: u64 = 59_511_672;
const HORIZON: u32 = 9;
const RESERVE: u64 = 1_000_000_000;
const PARTICLES: u64 = 1_000_000;
const AMPLE: u64 = 1 << 40;

const DEMAND: HostWeatherDemand = HostWeatherDemand {
    analysis_host_bytes: ANALYSIS,
    analyses_per_pass: HORIZON,
    complete_cache_entries: 0,
};

/// A run whose device budget admits `cohort` particles at once.
#[derive(Clone, Copy)]
struct Run {
    cohort: u64,
    host_budget: Option<u64>,
}

impl Run {
    fn plan(self, particles: u64, gpu: u64, weather: u64) -> Result<CohortPlan, CohortPlanError> {
        CohortPlan::new(&self.request(particles, gpu, weather))
    }

    fn request(self, particles: u64, gpu: u64, weather: u64) -> CohortPlanRequest {
        CohortPlanRequest {
            logical_particles: particles,
            transport_intervals: 96,
            features: CohortRunFeatures::DETERMINISTIC,
            meteorology: MeteorologyResidency::shared_bracket(121, 81, 138),
            device_limits: CohortDeviceLimits {
                max_buffer_size: u64::MAX,
                max_storage_buffer_binding_size: u64::MAX,
                max_storage_buffers_per_shader_stage: 16,
                max_compute_workgroups_per_dimension: 65_535,
            },
            per_buffer_margin: SafetyMargin::DEFAULT_PER_BUFFER,
            gpu_budget: MemoryBudget {
                configured_bytes: gpu,
                reserve: SafetyMargin::Bytes(0),
            },
            host: HostMemory {
                declared_fixed_bytes: weather,
                budget: self.host_budget.map(|configured_bytes| MemoryBudget {
                    configured_bytes,
                    reserve: SafetyMargin::Bytes(RESERVE),
                }),
            },
        }
    }

    /// Device budget of exactly one cohort.
    fn device(self) -> u64 {
        let one = Self {
            host_budget: None,
            ..self
        };
        let plan = one.plan(self.cohort, AMPLE, 0).expect("one cohort");
        plan.gpu.batch_peak_bytes
    }

    fn admit(
        self,
        demand: HostWeatherDemand,
    ) -> Result<(CohortPlan, HostWeatherPlan), CohortPlanError> {
        let (gpu, calls) = (self.device(), Cell::new(0));
        let result = HostWeatherPlan::admit(demand, |weather| {
            calls.set(calls.get() + 1);
            self.plan(PARTICLES, gpu, weather)
        });
        assert!(calls.get() <= 3, "the planning is bounded");
        result
    }

    /// Smallest host budget with the lookahead and without any cache.
    fn with_lookahead_only(cohort: u64) -> u64 {
        let run = Self {
            cohort,
            host_budget: None,
        };
        let plan = run
            .plan(PARTICLES, run.device(), 3 * ANALYSIS)
            .expect("plan");
        plan.host.batch_peak_bytes + RESERVE
    }
}

fn admit(cohort: u64, host_budget: u64) -> (CohortPlan, HostWeatherPlan) {
    let run = Run {
        cohort,
        host_budget: Some(host_budget),
    };
    let (plan, weather) = run.admit(DEMAND).expect("plan");
    assert_eq!(weather.planned_host_peak_bytes, plan.host.batch_peak_bytes);
    assert!(plan.host.batch_peak_bytes <= host_budget - RESERVE);
    assert_eq!(weather.host_budget_bytes, Some(host_budget));
    assert_eq!(weather.host_reserve_bytes, RESERVE);
    (plan, weather)
}

/// One batch uses nothing twice, so no budget gives it a cache. The lookahead still works.
#[test]
fn test_weather_host_plan_gives_one_batch_no_cache() {
    let (plan, weather) = admit(PARTICLES, AMPLE);
    assert_eq!((plan.batch_count, weather.batches), (1, 1));
    assert_eq!(
        weather.host_cache.decision,
        HostWeatherDecision::SingleBatch
    );
    assert_eq!(weather.host_cache.entries, 0);
    assert_eq!(weather.host_cache.host_bytes, 0);
    assert_eq!(weather.host_cache.expected_hits, 0);
    assert_eq!(weather.lookahead.decision, HostWeatherDecision::Admitted);
    assert_eq!(weather.lookahead.host_bytes, ANALYSIS);
    assert_eq!(weather.lookahead.expected_analyses, 7);
    assert_eq!(weather.expected_host_preparations, 9);
}

/// Counts of the registered arm with both options of #662: 18 hits, 9 misses, 7 workers.
#[test]
fn test_weather_host_plan_admits_both_options_with_the_registered_counts() {
    let (plan, weather) = admit(400_000, AMPLE);
    assert_eq!(plan.batch_count, 3);
    assert_eq!(weather.host_cache.decision, HostWeatherDecision::Admitted);
    assert_eq!(weather.host_cache.entries, 9);
    assert_eq!(weather.host_cache.host_bytes, 535_605_048);
    assert_eq!(weather.host_cache.expected_hits, 18);
    assert_eq!(weather.lookahead.expected_analyses, 7);
    assert_eq!(weather.expected_host_preparations, 9);
}

/// Every limit is exact to one byte, and no budget moves a particle to another cohort.
#[test]
fn test_weather_host_plan_limits_are_exact() {
    use HostWeatherDecision::{Admitted, AdmittedInPart, HostBudget};
    let base = Run::with_lookahead_only(400_000);
    let (reference, _) = admit(400_000, AMPLE);
    for (budget, entries, cache) in [
        (base, 0, HostBudget),
        (base + ANALYSIS - 1, 0, HostBudget),
        (base + ANALYSIS, 1, AdmittedInPart),
        (base + 9 * ANALYSIS - 1, 8, AdmittedInPart),
        (base + 9 * ANALYSIS, 9, Admitted),
        (base + 20 * ANALYSIS, 9, Admitted),
    ] {
        let (plan, weather) = admit(400_000, budget);
        assert_eq!(weather.lookahead.decision, Admitted, "{budget}");
        assert_eq!(weather.host_cache.decision, cache, "{budget}");
        assert_eq!(weather.host_cache.entries, entries, "{budget}");
        assert_eq!(weather.host_cache.host_bytes, entries * ANALYSIS);
        assert_eq!(weather.free_before_cache_bytes, budget - base);
        assert_eq!(weather.expected_host_preparations, 27 - 2 * entries);
        // Of the seven analyses that a later batch could prepare ahead, the cache has those from the third.
        let ahead = 7 + 2 * (9 - entries.max(2));
        assert_eq!(weather.lookahead.expected_analyses, ahead);
        assert_eq!(
            plan.host.batch_peak_bytes + RESERVE,
            base + entries * ANALYSIS
        );
        assert_eq!(plan.cohort_capacity, reference.cohort_capacity);
        assert_eq!(plan.batch_count, reference.batch_count);
        assert_eq!(plan.gpu, reference.gpu);
    }
}

/// Without room for the slot the same cohorts prepare synchronously. Below that the run is refused.
#[test]
fn test_weather_host_plan_without_the_slot_is_synchronous() {
    // The host of one particle, so that no smaller cohort can make room.
    let run = Run {
        cohort: PARTICLES,
        host_budget: None,
    };
    let smallest = run.plan(1, AMPLE, 2 * ANALYSIS).expect("plan");
    let smallest = smallest.host.batch_peak_bytes + RESERVE;
    for (budget, decision) in [
        (smallest + ANALYSIS, HostWeatherDecision::Admitted),
        (smallest + ANALYSIS - 1, HostWeatherDecision::HostBudget),
        (smallest, HostWeatherDecision::HostBudget),
    ] {
        let (gpu, few) = (run.device(), 3);
        let limited = Run {
            host_budget: Some(budget),
            ..run
        };
        let result = HostWeatherPlan::admit(DEMAND, |weather| limited.plan(few, gpu, weather));
        let (_, weather) = result.expect("plan");
        assert_eq!(weather.lookahead.decision, decision, "{budget}");
        assert_eq!(weather.host_cache.entries, 0, "{budget}");
        let is_ahead = decision == HostWeatherDecision::Admitted;
        assert_eq!(weather.lookahead.host_bytes > 0, is_ahead);
        assert_eq!(weather.lookahead.expected_analyses > 0, is_ahead);
    }
    let refused = Run {
        host_budget: Some(smallest - 1),
        ..run
    };
    let error = refused.admit(DEMAND).expect_err("no particle fits");
    assert!(
        matches!(error, CohortPlanError::NoAdmissibleCohort(limit) if limit.limit == LimitingResource::HostBudget),
        "{error}"
    );
}

/// A run without a declared budget has no limit for a cache and therefore gets none.
#[test]
fn test_weather_host_plan_needs_a_budget_for_a_cache() {
    let run = Run {
        cohort: 400_000,
        host_budget: None,
    };
    let (plan, weather) = run.admit(DEMAND).expect("plan");
    assert_eq!(plan.batch_count, 3);
    assert_eq!(weather.host_cache.decision, HostWeatherDecision::HostBudget);
    assert_eq!(weather.host_cache.entries, 0);
}

/// One bracket has nothing to prepare ahead, so its slot is not planned. Its two analyses are reusable.
#[test]
fn test_weather_host_plan_of_one_bracket_has_no_lookahead() {
    let demand = HostWeatherDemand {
        analyses_per_pass: 2,
        ..DEMAND
    };
    let base = Run::with_lookahead_only(400_000) - ANALYSIS;
    let run = Run {
        cohort: 400_000,
        host_budget: Some(base + 2 * ANALYSIS),
    };
    let (_, weather) = run.admit(demand).expect("plan");
    assert_eq!(
        weather.lookahead.decision,
        HostWeatherDecision::SingleBracket
    );
    assert_eq!(weather.lookahead.host_bytes, 0);
    assert_eq!(weather.host_cache.entries, 2);
    assert_eq!(weather.expected_host_preparations, 2);
}

/// What the cache of complete analyses keeps gets no second place on the host.
#[test]
fn test_weather_host_plan_leaves_out_complete_entries() {
    for (complete, entries, decision) in [
        (0, 9, HostWeatherDecision::Admitted),
        (4, 5, HostWeatherDecision::Admitted),
        (9, 0, HostWeatherDecision::CompleteCache),
        (u32::MAX, 0, HostWeatherDecision::CompleteCache),
    ] {
        let run = Run {
            cohort: 400_000,
            host_budget: Some(AMPLE),
        };
        let demand = HostWeatherDemand {
            complete_cache_entries: complete,
            ..DEMAND
        };
        let (_, weather) = run.admit(demand).expect("plan");
        assert_eq!(weather.host_cache.decision, decision, "{complete}");
        assert_eq!(weather.host_cache.entries, entries, "{complete}");
        assert_eq!(weather.expected_host_preparations, 9, "{complete}");
    }
    let met = MeteorologyResidency::shared_bracket(121, 81, 138);
    let on_device = 121 * 81 * 4 * (3 * 138 + 2);
    for (host_bytes, gpu_bytes, entries) in [
        (0, 0, 0),
        (4 * ANALYSIS, 4 * on_device, 4),
        (4 * ANALYSIS - 1, 4 * on_device, 3),
        (4 * ANALYSIS, 4 * on_device - 1, 3),
        (u64::MAX, u64::MAX, HORIZON),
    ] {
        let budget = WeatherMemory {
            host_bytes,
            gpu_bytes,
        };
        let found = met.complete_cache_entries(budget, ANALYSIS, HORIZON);
        assert_eq!(found, Ok(entries), "{budget:?}");
    }
}

/// The lifetimes of the device plan decide on the batches first, and the cache follows them (#663). One
/// budget admits one batch if release and preparation exclude each other. One byte less, or uploads that
/// can coincide, need two batches, whose cache then leaves the partition as it is.
#[test]
fn test_weather_host_plan_follows_the_lifetimes_of_the_device_plan() {
    let run = Run {
        cohort: PARTICLES,
        host_budget: Some(AMPLE),
    };
    let request = |between, gpu, weather| {
        let mut request = run.request(PARTICLES, gpu, weather);
        request.meteorology.preparation_between_steps = between;
        request
    };
    let alone = CohortPlan::new(&request(true, AMPLE, 0)).expect("one cohort");
    let exact = alone.gpu.batch_peak_bytes;
    for (between, gpu, batches, entries) in [
        (true, exact, 1, 0),
        (true, exact - 1, 2, 9),
        (false, exact, 2, 9),
    ] {
        let (plan, weather) = HostWeatherPlan::admit(DEMAND, |weather| {
            CohortPlan::new(&request(between, gpu, weather))
        })
        .expect("plan");
        assert_eq!(plan.batch_count, batches, "{between} {gpu}");
        assert!(plan.gpu.batch_peak_bytes <= gpu, "{between} {gpu}");
        assert_eq!(weather.batches, batches, "{between} {gpu}");
        assert_eq!(weather.host_cache.entries, entries, "{between} {gpu}");
        assert_eq!(weather.lookahead.decision, HostWeatherDecision::Admitted);
    }
}

/// Sizes beyond 64 bits are refused and never wrap around to a small plan.
#[test]
fn test_weather_host_plan_refuses_overflow() {
    let run = Run {
        cohort: 400_000,
        host_budget: Some(u64::MAX),
    };
    for analysis_host_bytes in [u64::MAX, u64::MAX / 2] {
        let demand = HostWeatherDemand {
            analysis_host_bytes,
            ..DEMAND
        };
        let error = run.admit(demand).expect_err("overflow");
        assert!(
            matches!(error, CohortPlanError::SizeOverflow(_)),
            "{analysis_host_bytes}: {error}"
        );
    }
}

/// A planner that moves particles when the cache takes free memory breaks its contract.
#[test]
fn test_weather_host_plan_refuses_a_changed_partition() {
    let run = Run {
        cohort: 400_000,
        host_budget: Some(AMPLE),
    };
    let gpu = run.device();
    let result = HostWeatherPlan::admit(DEMAND, |weather| {
        let smaller = if weather > 3 * ANALYSIS { 1_000_000 } else { 0 };
        run.plan(PARTICLES, gpu - smaller, weather)
    });
    assert_eq!(result.err(), Some(CohortPlanError::HostCachePartition));
}
