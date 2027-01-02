use super::*;
use crate::particle_identity::MAX_LOGICAL_PARTICLE_POPULATION;
use serde_json::Value;

const GIB: u64 = 1 << 30;
const NO_MARGIN: SafetyMargin = SafetyMargin::Bytes(0);
/// Stage B grid of #466: 121 x 81 columns, 137 model levels and the ground.
const STAGE_B: MeteorologyResidency = MeteorologyResidency::shared_bracket(121, 81, 138);

fn budget(configured_bytes: u64) -> MemoryBudget {
    MemoryBudget {
        configured_bytes,
        reserve: NO_MARGIN,
    }
}

/// Limits and budgets that never bind, so that each test lowers exactly one of them.
fn request(logical_particles: u64) -> CohortPlanRequest {
    CohortPlanRequest {
        logical_particles,
        transport_intervals: 288,
        features: CohortRunFeatures::DETERMINISTIC,
        meteorology: MeteorologyResidency::shared_bracket(4, 4, 4),
        device_limits: CohortDeviceLimits {
            max_buffer_size: u64::MAX,
            max_storage_buffer_binding_size: u64::MAX,
            max_storage_buffers_per_shader_stage: 11,
            max_compute_workgroups_per_dimension: 65_535,
        },
        per_buffer_margin: NO_MARGIN,
        gpu_budget: budget(1 << 50),
        host: HostMemory::default(),
    }
}

/// Smallest device budget that admits `cohorts` resident cohorts of `capacity` slots.
fn budget_for(request: &CohortPlanRequest, capacity: u64, cohorts: u64) -> u64 {
    let plan = CohortPlan::new(&CohortPlanRequest {
        logical_particles: capacity,
        ..*request
    })
    .expect("one cohort");
    assert_eq!(plan.cohort_count, 1);
    plan.gpu.shared_bytes + cohorts * plan.gpu.cohort_peak_bytes
}

/// Checks that cohorts and batches cover every logical particle once and that every batch fits.
fn assert_complete(plan: &CohortPlan) {
    let mut next_particle = 0;
    for index in 0..plan.cohort_count {
        let cohort = plan.cohort(index).expect("cohort");
        assert_eq!(cohort.start, next_particle);
        assert!(!cohort.is_empty() && cohort.end - cohort.start <= plan.cohort_capacity);
        next_particle = cohort.end;
    }
    assert_eq!(next_particle, plan.logical_particles);
    assert_eq!(plan.cohort(plan.cohort_count), None);
    let mut next_cohort = 0;
    let mut largest = 0;
    for index in 0..plan.batch_count {
        let batch = plan.batch(index).expect("batch");
        assert_eq!(batch.start, next_cohort);
        assert!(!batch.is_empty());
        largest = largest.max(batch.end - batch.start);
        next_cohort = batch.end;
    }
    assert_eq!(next_cohort, plan.cohort_count);
    assert_eq!(plan.batch(plan.batch_count), None);
    assert_eq!(largest, plan.max_resident_cohorts);
    for memory in [plan.gpu, plan.host] {
        if let Some(configured) = memory.configured_bytes {
            assert!(memory.batch_peak_bytes <= configured - memory.reserve_bytes);
        }
    }
}

#[test]
fn test_cohort_plan_policy_ceiling_gives_documented_capacities() {
    // Examples of #163: 96-byte records in a decimal 2 GB buffer.
    let mut request = request(40_000_000);
    let plan = CohortPlan::new(&request).expect("plan");
    assert_eq!(plan.cohort_capacity, 20_833_333);
    assert_eq!(
        plan.capacity_limit,
        Some(LimitingConstraint {
            limit: LimitingResource::StorageBinding("particles"),
            required: 2_000_000_064,
            available: 2_000_000_000,
        })
    );
    assert_eq!((plan.cohort_count, plan.batch_count), (2, 1));
    assert_eq!(plan.last_cohort_particles, 19_166_667);
    assert_complete(&plan);

    request.per_buffer_margin = SafetyMargin::DEFAULT_PER_BUFFER;
    let plan = CohortPlan::new(&request).expect("plan");
    assert_eq!(plan.cohort_capacity, 19_791_666);
    assert_eq!(plan.buffer_caps.allocation_bytes, 1_900_000_000);
    assert_eq!(plan.cohort_count, 3);
    assert_complete(&plan);
}

#[test]
fn test_cohort_plan_smaller_device_limits_prevail_over_policy() {
    let mut request = request(10_000);
    request.device_limits.max_storage_buffer_binding_size = 96 * 1_000 + 95;
    let plan = CohortPlan::new(&request).expect("plan");
    assert_eq!(plan.cohort_capacity, 1_000);
    assert_eq!((plan.cohort_count, plan.batch_count), (10, 1));
    assert_eq!(
        plan.buffer_caps.allocation_bytes,
        BUFFER_POLICY_CEILING_BYTES
    );

    // The binding cap also obeys the smaller allocation limit.
    request.device_limits.max_buffer_size = 96 * 500;
    let plan = CohortPlan::new(&request).expect("plan");
    assert_eq!(plan.cohort_capacity, 500);
    assert_eq!(plan.buffer_caps.storage_binding_bytes, 96 * 500);
    assert_complete(&plan);
}

#[test]
fn test_cohort_plan_margin_and_reserve_are_separate() {
    let mut request = request(1_000);
    request.device_limits.max_buffer_size = 100_000;
    request.device_limits.max_storage_buffer_binding_size = 100_000;
    request.per_buffer_margin = SafetyMargin::Bytes(4_000);
    assert_eq!(CohortPlan::new(&request).expect("plan").cohort_count, 1);
    request.per_buffer_margin = SafetyMargin::Bytes(4_001);
    let plan = CohortPlan::new(&request).expect("plan");
    assert_eq!((plan.cohort_capacity, plan.gpu.reserve_bytes), (999, 0));

    request.per_buffer_margin = NO_MARGIN;
    let exact = budget_for(&request, 1_000, 1);
    request.gpu_budget = MemoryBudget {
        configured_bytes: exact + 7,
        reserve: SafetyMargin::Bytes(7),
    };
    let plan = CohortPlan::new(&request).expect("plan");
    assert_eq!((plan.cohort_count, plan.gpu.reserve_bytes), (1, 7));
    assert_eq!(plan.gpu.batch_peak_bytes, exact);
    request.gpu_budget.reserve = SafetyMargin::Bytes(8);
    let plan = CohortPlan::new(&request).expect("plan");
    assert_eq!(plan.cohort_capacity, 999);
    assert_eq!(
        plan.capacity_limit,
        Some(LimitingConstraint {
            limit: LimitingResource::GpuBudget,
            required: exact,
            available: exact - 1,
        })
    );
}

#[test]
fn test_cohort_plan_margin_share_rounds_up_and_must_leave_bytes() {
    assert_eq!(SafetyMargin::BasisPoints(1).of(10_001, "x"), Ok(2));
    assert_eq!(SafetyMargin::BasisPoints(0).of(10, "x"), Ok(0));
    for margin in [
        SafetyMargin::BasisPoints(10_000),
        SafetyMargin::BasisPoints(u16::MAX),
        SafetyMargin::Bytes(u64::MAX),
    ] {
        assert_eq!(margin.of(u64::MAX, "x"), Err(CohortPlanError::Margin("x")));
    }
}

#[test]
fn test_cohort_plan_exact_multiple_and_single_particle_tail() {
    let mut request = request(3_000);
    request.device_limits.max_buffer_size = 96_000;
    for (particles, cohorts, last) in [(3_000, 3, 1_000), (3_001, 4, 1), (2_999, 3, 999)] {
        request.logical_particles = particles;
        let plan = CohortPlan::new(&request).expect("plan");
        assert_eq!(plan.cohort_capacity, 1_000);
        assert_eq!(
            (plan.cohort_count, plan.last_cohort_particles),
            (cohorts, last)
        );
        assert_complete(&plan);
    }
}

#[test]
fn test_cohort_plan_batches_reuse_the_same_budget() {
    let mut request = request(7_500);
    request.device_limits.max_buffer_size = 96_000;
    let exact = budget_for(&request, 1_000, 3);
    request.gpu_budget = budget(exact);
    let plan = CohortPlan::new(&request).expect("plan");
    assert_eq!((plan.cohort_capacity, plan.cohort_count), (1_000, 8));
    assert_eq!((plan.resident_full_cohorts, plan.batch_count), (3, 3));
    // 0..3, 3..6 and the last full cohort with the tail.
    assert_eq!(plan.batch(2), Some(6..8));
    assert_eq!(plan.gpu.batch_peak_bytes, exact);
    let limit = plan.residency_limit.expect("budget limits the batch");
    assert_eq!(limit.limit, LimitingResource::GpuBudget);
    assert_eq!(limit.available, exact);
    assert!(matches!(
        plan.capacity_limit
            .expect("binding limits the cohort")
            .limit,
        LimitingResource::StorageBinding("particles")
    ));
    assert_complete(&plan);

    request.gpu_budget = budget(exact - 1);
    let plan = CohortPlan::new(&request).expect("plan");
    assert_eq!((plan.resident_full_cohorts, plan.batch_count), (2, 4));
    assert_complete(&plan);
}

#[test]
fn test_cohort_plan_tail_joins_a_full_batch_only_if_it_fits() {
    let mut request = request(2_010);
    request.device_limits.max_buffer_size = 96_000;
    let two = budget_for(&request, 1_000, 2);
    let tail = budget_for(&request, 10, 1) - budget_for(&request, 10, 0);
    request.gpu_budget = budget(two + tail);
    let plan = CohortPlan::new(&request).expect("plan");
    assert_eq!((plan.resident_full_cohorts, plan.batch_count), (2, 1));
    assert_eq!((plan.max_resident_cohorts, plan.residency_limit), (3, None));
    assert_eq!(plan.gpu.batch_peak_bytes, two + tail);
    assert_complete(&plan);

    request.gpu_budget = budget(two + tail - 1);
    let plan = CohortPlan::new(&request).expect("plan");
    assert_eq!((plan.max_resident_cohorts, plan.batch_count), (2, 2));
    assert_eq!(plan.batch(1), Some(2..3));
    assert_eq!(plan.residency_limit.expect("limit").required, two + tail);
    assert_complete(&plan);
}

#[test]
fn test_cohort_plan_every_budget_covers_the_population_and_is_maximal() {
    let mut request = request(977);
    request.device_limits.max_buffer_size = 96 * 100;
    let minimum = budget_for(&request, 1, 1);
    for step in 0..400 {
        let configured = minimum + step * 997;
        request.gpu_budget = budget(configured);
        let plan = CohortPlan::new(&request).expect("plan");
        assert_complete(&plan);
        if plan.cohort_capacity < 100 {
            assert!(
                budget_for(&request_unlimited(&request), plan.cohort_capacity + 1, 1) > configured
            );
        }
    }
}

fn request_unlimited(request: &CohortPlanRequest) -> CohortPlanRequest {
    CohortPlanRequest {
        gpu_budget: budget(1 << 50),
        ..*request
    }
}

#[test]
fn test_cohort_plan_replicated_meteorology_lowers_residency() {
    let mut request = request(8_000);
    request.device_limits.max_buffer_size = 1_000_000;
    request.device_limits.max_storage_buffer_binding_size = 96_000;
    request.meteorology = MeteorologyResidency::shared_bracket(16, 16, 8);
    request.gpu_budget = budget(budget_for(&request, 1_000, 8));
    let shared = CohortPlan::new(&request).expect("plan");
    assert_eq!((shared.resident_full_cohorts, shared.batch_count), (8, 1));

    request.meteorology.ownership = MeteorologyOwnership::ReplicatedPerCohort;
    let replicated = CohortPlan::new(&request).expect("plan");
    assert_eq!(replicated.cohort_capacity, shared.cohort_capacity);
    assert!(replicated.resident_full_cohorts < 8);
    assert_eq!(replicated.gpu.shared_bytes, 0);
    assert_eq!(
        replicated.gpu.cohort_peak_bytes,
        shared.gpu.cohort_peak_bytes + shared.gpu.shared_bytes
    );
    assert_complete(&replicated);
}

#[test]
fn test_cohort_plan_resident_analyses_and_retained_uploads_add_their_bytes() {
    let mut request = request(1_000);
    request.meteorology = STAGE_B;
    let bytes =
        |request: &CohortPlanRequest| CohortPlan::new(request).expect("plan").gpu.shared_bytes;
    let base = bytes(&request);
    let columns = 121 * 81;
    let analysis = 12 * columns * 138 + 8 * columns;
    request.meteorology.resident_analyses = 5;
    assert_eq!(bytes(&request), base + 3 * analysis);
    request.meteorology.native_uploads_retained = true;
    assert_eq!(
        bytes(&request),
        base + 3 * analysis + 5 * 24 * columns * 138
    );
}

/// The entries of a cache count once: those of the bracket are no additional ones (#572).
#[test]
fn test_cohort_plan_weather_cache_adds_only_what_the_bracket_does_not_hold() {
    const HORIZON: u32 = 9;
    let columns = 121 * 81;
    let analysis = 12 * columns * 138 + 8 * columns;
    let request = |cache: WeatherMemory| CohortPlanRequest {
        meteorology: STAGE_B.with_weather_cache(cache, HORIZON).expect("size"),
        ..request(1_000)
    };
    let shared = |entries: u64, host_bytes| {
        let cache = WeatherMemory {
            host_bytes,
            gpu_bytes: entries * analysis,
        };
        let plan = CohortPlan::new(&request(cache)).expect("plan");
        (plan.gpu.shared_bytes, plan.host.shared_bytes)
    };
    let (gpu, host) = shared(0, 1_000);
    assert_eq!(
        request(WeatherMemory::NONE).meteorology,
        STAGE_B,
        "no cache"
    );
    assert_eq!(shared(4, 0), (gpu, host), "no host budget admits nothing");
    assert_eq!(shared(4, 1_000), (gpu + 4 * analysis, host + 1_000));
    // Two in the bracket, one that loads and six others are the complete horizon.
    for entries in [6, 8, 9, 100] {
        assert_eq!(shared(entries, 1_000).0, gpu + 6 * analysis, "{entries}");
    }
    let short = STAGE_B.with_weather_cache(
        WeatherMemory {
            host_bytes: 1,
            gpu_bytes: u64::MAX,
        },
        2,
    );
    assert_eq!(short, Ok(STAGE_B));

    // A cache competes with the cohorts for the same budget, and it is never left out of the plan.
    let mut limited = request(WeatherMemory {
        host_bytes: 1_000,
        gpu_bytes: 9 * analysis,
    });
    let peak = CohortPlan::new(&limited)
        .expect("plan")
        .gpu
        .batch_peak_bytes;
    limited.gpu_budget = budget(peak - 1);
    let plan = CohortPlan::new(&limited).expect("plan");
    assert!(plan.cohort_capacity < 1_000);
    assert_complete(&plan);
    limited.host.budget = Some(budget(999));
    assert!(matches!(
        CohortPlan::new(&limited),
        Err(CohortPlanError::NoAdmissibleCohort(_))
    ));
}

#[test]
fn test_cohort_plan_fixed_buffer_above_a_cap_is_refused_by_name() {
    // The native U/V upload is the largest meteorological buffer and larger than one particle.
    let mut request = request(10);
    request.meteorology = STAGE_B;
    request.device_limits.max_storage_buffer_binding_size = 21_640_607;
    assert_eq!(
        CohortPlan::new(&request),
        Err(CohortPlanError::NoAdmissibleCohort(LimitingConstraint {
            limit: LimitingResource::StorageBinding("native_uv_upload"),
            required: 21_640_608,
            available: 21_640_607,
        }))
    );
}

#[test]
fn test_cohort_plan_headers_and_reduction_tree_are_counted() {
    let model = resources(&STAGE_B, TransportSamplingOrder::Slot).expect("inventory");
    let bytes = |name: &str, capacity| {
        model
            .iter()
            .find(|resource| resource.name == name)
            .expect("resource")
            .buffer_bytes(capacity)
            .expect("size")
    };
    assert_eq!(bytes("transport_status", 0), 60);
    assert_eq!(bytes("transport_status", 10), 300);
    // 628 bytes per partial sum: 1 leaf, 2 leaves and a root, 257 leaves and two more levels.
    assert_eq!(bytes("mass_partial_sums", 256), 628);
    assert_eq!(bytes("mass_partial_sums", 257), 3 * 628);
    assert_eq!(bytes("mass_partial_sums", 65_537), (257 + 2 + 1) * 628);
}

/// The stage B run of #574 with the cell index order of the transport sampler (#618).
fn cell_index_request() -> CohortPlanRequest {
    let mut request = CohortPlanRequest {
        transport_intervals: 96,
        meteorology: STAGE_B,
        ..request(1_000_000)
    };
    request.features.sampling_order = TransportSamplingOrder::CellIndex;
    request.device_limits.max_storage_buffers_per_shader_stage = 12;
    request
}

#[test]
fn test_cohort_plan_cell_index_order_adds_exactly_its_buffers() {
    let indexed_request = cell_index_request();
    let mut direct_request = indexed_request;
    direct_request.features.sampling_order = TransportSamplingOrder::Slot;
    let indexed = CohortPlan::new(&indexed_request).expect("indexed");
    let direct = CohortPlan::new(&direct_request).expect("direct");
    let (added, common): (Vec<_>, Vec<_>) = indexed
        .resources
        .iter()
        .copied()
        .partition(|resource| resource.name.starts_with("cell_index"));
    assert_eq!(common, direct.resources);
    // One word per slot, 9801 cells and 256 inactive buckets, and two proof words in both.
    let bytes: Vec<_> = added
        .iter()
        .map(|r| (r.name, r.lifetime, r.bytes_per_buffer))
        .collect();
    let run = ResourceLifetime::Run;
    assert_eq!(
        bytes,
        [
            ("cell_index_slot_order", run, 4_000_008),
            ("cell_index_cursors", run, 40_236),
            ("cell_index_control", run, 16),
        ]
    );
    assert_eq!(
        indexed.gpu.cohort_peak_bytes - direct.gpu.cohort_peak_bytes,
        4_040_260
    );
    assert_eq!(indexed.gpu.shared_bytes, direct.gpu.shared_bytes);
    assert_eq!(indexed.host, direct.host);

    // A budget for the direct order alone does not hold the additional buffers.
    let exact = |bytes| CohortPlanRequest {
        gpu_budget: budget(bytes),
        ..indexed_request
    };
    let whole = CohortPlan::new(&exact(indexed.gpu.batch_peak_bytes)).expect("exact budget");
    assert_eq!(whole.cohort_capacity, 1_000_000);
    for bytes in [
        indexed.gpu.batch_peak_bytes - 1,
        direct.gpu.batch_peak_bytes,
    ] {
        let smaller = CohortPlan::new(&exact(bytes)).expect("smaller cohorts");
        assert!(smaller.cohort_capacity < 1_000_000);
        assert_complete(&smaller);
    }
    let fixed = direct.gpu.shared_bytes + direct.gpu.cohort_fixed_bytes;
    assert!(matches!(
        CohortPlan::new(&exact(fixed)),
        Err(CohortPlanError::NoAdmissibleCohort(_))
    ));
}

#[test]
fn test_cohort_plan_cell_index_order_refuses_every_other_shape() {
    let refusal = |change: fn(&mut CohortPlanRequest)| {
        let mut request = cell_index_request();
        change(&mut request);
        match CohortPlan::new(&request).expect_err("refused") {
            CohortPlanError::CellIndexOrder(reason) => reason,
            other => panic!("{other}"),
        }
    };
    let grid = "only the stage B grid";
    let europe = |r: &mut CohortPlanRequest| (r.meteorology.nx, r.meteorology.ny) = (241, 161);
    assert_eq!(refusal(europe), grid);
    assert_eq!(refusal(|r| r.meteorology.nx = 120), grid);
    assert_eq!(refusal(|r| r.meteorology.ny = 82), grid);
    let levels = refusal(|r| r.meteorology.levels = 137);
    assert_eq!(levels, "only the 138 stage B heights");
    let particles = refusal(|r| r.logical_particles = 1_000_001);
    assert_eq!(particles, "at most 1,000,000 particles");
    let intervals = refusal(|r| r.transport_intervals = 97);
    assert_eq!(intervals, "at most 96 transport intervals");

    let mut request = cell_index_request();
    request.device_limits.max_storage_buffers_per_shader_stage = 11;
    assert_eq!(
        CohortPlan::new(&request),
        Err(CohortPlanError::StorageBuffersPerStage {
            required: 12,
            available: 11,
        })
    );
    request.features.sampling_order = TransportSamplingOrder::Slot;
    CohortPlan::new(&request).expect("the direct order needs 11");
}

/// A header can decide the capacity although the particle record has more bytes per slot.
#[test]
fn test_cohort_plan_larger_temporary_buffer_than_particle_buffer_limits_capacity() {
    let mut model = model_of(&request(1_000));
    model.resources.push(Resource {
        name: "artificial_temporary",
        owner: ResourceOwner::Cohort,
        lifetime: ResourceLifetime::ParticleReadback,
        place: ResourcePlace::Staging,
        buffers: 1,
        size: inventory::Size::PerParticle {
            bytes: 200,
            header: 100,
        },
    });
    model.caps.allocation_bytes = 100_000;
    model.caps.storage_binding_bytes = 100_000;
    let plan = model.plan(&request(1_000)).expect("plan");
    assert_eq!(plan.cohort_capacity, 499);
    assert_eq!(
        plan.capacity_limit,
        Some(LimitingConstraint {
            limit: LimitingResource::BufferAllocation("artificial_temporary"),
            required: 100_100,
            available: 100_000,
        })
    );
}

fn model_of(request: &CohortPlanRequest) -> MemoryModel {
    MemoryModel {
        resources: resources(&request.meteorology, request.features.sampling_order)
            .expect("inventory"),
        caps: EffectiveBufferCaps::new(request.device_limits, NO_MARGIN).expect("caps"),
        max_workgroups: request.device_limits.max_compute_workgroups_per_dimension,
        preparation_between_steps: request.meteorology.preparation_between_steps,
        gpu: Usable::new(Some(request.gpu_budget), 0, "gpu").expect("budget"),
        host: Usable::new(None, 0, "host").expect("budget"),
    }
}

#[test]
fn test_cohort_plan_dispatch_workgroups_limit_capacity() {
    let mut request = request(1_000);
    request.device_limits.max_compute_workgroups_per_dimension = 3;
    let plan = CohortPlan::new(&request).expect("plan");
    assert_eq!(plan.cohort_capacity, 192);
    assert_eq!(
        plan.capacity_limit,
        Some(LimitingConstraint {
            limit: LimitingResource::DispatchWorkgroups,
            required: 4,
            available: 3,
        })
    );
}

#[test]
fn test_cohort_plan_host_budget_limits_residency_and_capacity() {
    let mut request = request(4_000);
    request.device_limits.max_buffer_size = 96_000;
    let host = CohortPlan::new(&CohortPlanRequest {
        logical_particles: 1_000,
        ..request
    })
    .expect("plan")
    .host;
    assert_eq!(host.configured_bytes, None);
    let declared = 5_000;
    request.host = HostMemory {
        declared_fixed_bytes: declared,
        budget: Some(budget(
            declared + host.shared_bytes + 2 * host.cohort_peak_bytes,
        )),
    };
    let plan = CohortPlan::new(&request).expect("plan");
    assert_eq!((plan.cohort_capacity, plan.batch_count), (1_000, 2));
    assert_eq!(plan.host.shared_bytes, host.shared_bytes + declared);
    assert_eq!(
        plan.residency_limit.expect("limit").limit,
        LimitingResource::HostBudget
    );
    assert_complete(&plan);

    request.host.declared_fixed_bytes += host.cohort_peak_bytes + 1;
    let plan = CohortPlan::new(&request).expect("plan");
    assert_eq!(plan.cohort_capacity, 999);
    assert_eq!(
        plan.capacity_limit.expect("limit").limit,
        LimitingResource::HostBudget
    );
}

#[test]
fn test_cohort_plan_zero_and_insufficient_budgets_are_refused() {
    let mut request = request(10);
    let one = budget_for(&request, 1, 1);
    request.gpu_budget = budget(0);
    assert_eq!(
        CohortPlan::new(&request),
        Err(CohortPlanError::Margin("device memory budget"))
    );
    request.gpu_budget = budget(one - 1);
    assert_eq!(
        CohortPlan::new(&request),
        Err(CohortPlanError::NoAdmissibleCohort(LimitingConstraint {
            limit: LimitingResource::GpuBudget,
            required: one,
            available: one - 1,
        }))
    );
    request.gpu_budget = budget(one);
    assert_eq!(CohortPlan::new(&request).expect("plan").cohort_capacity, 1);
}

#[test]
fn test_cohort_plan_logical_range_is_that_of_the_identity_contract() {
    for particles in [0, MAX_LOGICAL_PARTICLE_POPULATION + 1, u64::MAX] {
        assert!(matches!(
            CohortPlan::new(&request(particles)),
            Err(CohortPlanError::LogicalPopulation(_))
        ));
    }
    let plan = CohortPlan::new(&request(MAX_LOGICAL_PARTICLE_POPULATION)).expect("plan");
    assert_eq!(plan.cohort_count, 104);
    assert_complete(&plan);
}

#[test]
fn test_cohort_plan_overflow_is_refused_and_never_wraps() {
    let mut huge = request(10);
    huge.meteorology.nx = u32::MAX;
    huge.meteorology.ny = u32::MAX;
    assert_eq!(
        CohortPlan::new(&huge),
        Err(CohortPlanError::SizeOverflow("meteorology nodes"))
    );
    let mut declared = request(10);
    declared.host.declared_fixed_bytes = u64::MAX;
    assert_eq!(
        CohortPlan::new(&declared),
        Err(CohortPlanError::SizeOverflow("aggregate memory"))
    );
    let particles = resources(&STAGE_B, TransportSamplingOrder::Slot).expect("inventory")[0];
    assert_eq!(
        particles.buffer_bytes(u64::MAX / 95),
        Err(CohortPlanError::SizeOverflow("particles"))
    );
}

#[test]
fn test_cohort_plan_unsupported_features_are_refused_by_name() {
    let refused = |change: fn(&mut CohortRunFeatures)| {
        let mut request = request(10);
        change(&mut request.features);
        match CohortPlan::new(&request) {
            Err(CohortPlanError::UnsupportedFeature(name)) => name,
            other => panic!("unexpected result {other:?}"),
        }
    };
    let names = [
        refused(|f| f.mode = ForwardTimeLoopMode::Standard),
        refused(|f| f.compaction = true),
        refused(|f| f.separated_turbulence = true),
        refused(|f| f.spatial_sort = true),
        refused(|f| f.deposition_probabilities = true),
        refused(|f| f.concentration_output = true),
    ];
    let distinct: std::collections::BTreeSet<_> = names.iter().collect();
    assert_eq!(distinct.len(), names.len());

    // The default configuration reads probabilities back, so it is not covered either.
    let mode = ForwardTimeLoopMode::DeterministicAdvectionOnly;
    let config = ForwardTimeLoopConfig::default();
    assert!(CohortRunFeatures::of_run(&config, mode, false).deposition_probabilities);
}

/// One cohort with turbulence on the stage B grid.
fn turbulence_request(particles: u64) -> CohortPlanRequest {
    CohortPlanRequest {
        features: CohortRunFeatures::STANDARD,
        meteorology: STAGE_B.with_pbl_surface().with_air_density(),
        ..request(particles)
    }
}

/// The plan with turbulence is the deterministic one of the same weather and seven rows more (#113 P7, #625, #757).
#[test]
fn test_cohort_plan_turbulence_adds_exactly_its_resources() {
    for particles in [1, 1_000_000] {
        let standard = turbulence_request(particles);
        let deterministic = CohortPlanRequest {
            features: CohortRunFeatures::DETERMINISTIC,
            ..standard
        };
        let [plan, base] = [standard, deterministic].map(|r| CohortPlan::new(&r).expect("plan"));
        let (added, kept): (Vec<_>, Vec<_>) = plan
            .resources
            .iter()
            .copied()
            .partition(|resource| resource.name.starts_with("turbulence_"));
        assert_eq!(kept, base.resources);
        let rows: Vec<_> = added
            .iter()
            .map(|r| {
                assert_eq!(r.owner, ResourceOwner::Cohort, "{}", r.name);
                assert_eq!(r.lifetime, ResourceLifetime::Run, "{}", r.name);
                (r.name, r.place, r.buffers * r.bytes_per_buffer)
            })
            .collect();
        let storage = ResourcePlace::DeviceStorage;
        assert_eq!(
            rows,
            [
                ("turbulence_queries", storage, 32 * particles),
                ("turbulence_lane_status", storage, 4 * particles + 4),
                ("turbulence_pbl_samples", storage, 16 * particles),
                ("turbulence_density_samples", storage, 8 * particles),
                ("turbulence_start_winds", storage, 12 * particles),
                ("turbulence_start_wind_status", storage, 12 * particles + 16),
                ("turbulence_control", ResourcePlace::DeviceControl, 1_024),
            ]
        );
        // 84 bytes for each slot. They count in every phase, on the device only.
        let bytes = 84 * particles + 20 + 1_024;
        let peak = |plan: &CohortPlan| plan.gpu.batch_peak_bytes;
        assert_eq!(peak(&plan) - peak(&base), bytes);
        assert_eq!(
            plan.gpu.cohort_resident_bytes - base.gpu.cohort_resident_bytes,
            bytes
        );
        assert_eq!(plan.host, base.host);
        assert_eq!((plan.cohort_count, plan.batch_count), (1, 1));

        // The report states what it does not say.
        assert_eq!(plan.assumptions[..ASSUMPTIONS.len()], base.assumptions);
        assert!(plan
            .assumptions
            .last()
            .is_some_and(|text| text.contains("not scientifically complete")));
    }
}

/// The input observer adds its own rows and changes no other (#520). `ForwardInputObserver::device_bytes`
/// states the same sum for the real buffers (`standard_native_tests.rs`).
#[test]
fn test_cohort_plan_input_observer_adds_exactly_its_resources() {
    let (particles, heights) = (1_000, 43);
    let base = turbulence_request(particles);
    let observed = CohortPlanRequest {
        features: CohortRunFeatures::STANDARD.with_input_observer(heights),
        ..base
    };
    let [plan, base] = [observed, base].map(|r| CohortPlan::new(&r).expect("plan"));
    let (added, kept): (Vec<_>, Vec<_>) = plan
        .resources
        .iter()
        .copied()
        .partition(|resource| resource.name.starts_with("observer_"));
    assert_eq!(kept, base.resources);
    let lanes = particles + u64::from(heights);
    let [storage, staging] = [ResourcePlace::DeviceStorage, ResourcePlace::Staging];
    let field = 4 * u64::from(STAGE_B.nx * STAGE_B.ny * STAGE_B.levels);
    let rows: Vec<_> = added
        .iter()
        .map(|r| (r.name, r.place, r.buffers * r.bytes_per_buffer))
        .collect();
    assert_eq!(
        rows,
        [
            ("observer_queries", storage, 32 * lanes),
            ("observer_lane_status", storage, 4 * lanes + 4),
            ("observer_density_samples", storage, 8 * lanes),
            ("observer_winds", storage, 12 * lanes),
            ("observer_wind_status", storage, 12 * lanes + 16),
            ("observer_control", ResourcePlace::DeviceControl, 1_024),
            ("observer_lane_readback", staging, 32 * lanes),
            ("observer_field_readback", staging, field),
        ]
    );
    let bytes = 68 * lanes + 20 + 1_024 + 32 * lanes + field;
    assert_eq!(plan.gpu.batch_peak_bytes - base.gpu.batch_peak_bytes, bytes);

    let deterministic = CohortPlanRequest {
        features: CohortRunFeatures::DETERMINISTIC.with_input_observer(heights),
        ..request(particles)
    };
    assert_eq!(
        CohortPlan::new(&deterministic),
        Err(CohortPlanError::UnsupportedFeature(
            "input observer without turbulence"
        ))
    );
}

/// Every run with turbulence that the plan leaves out is refused by its own name (#113 P7).
#[test]
fn test_cohort_plan_turbulence_refuses_what_it_does_not_count() {
    type Change = fn(&mut CohortPlanRequest);
    let refused = |change: Change| {
        let mut request = turbulence_request(10);
        change(&mut request);
        CohortPlan::new(&request).expect_err("refused").to_string()
    };
    let cases: [(Change, &str); 12] = [
        (|r| r.features.compaction = true, "particle compaction"),
        (
            |r| r.features.separated_turbulence = true,
            "separated turbulence kernels",
        ),
        (|r| r.features.spatial_sort = true, "host spatial sort"),
        (
            |r| r.features.deposition_probabilities = true,
            "deposition probability output",
        ),
        (
            |r| r.features.concentration_output = true,
            "concentration output",
        ),
        (|r| r.features.deposition.dry = true, "dry deposition"),
        (|r| r.features.deposition.wet = true, "wet deposition"),
        (
            |r| r.features.sampling_order = TransportSamplingOrder::CellIndex,
            "only deterministic forward advection",
        ),
        (
            |r| r.meteorology.pbl_surface = false,
            "turbulence without the PBL grids of the weather stream",
        ),
        (
            |r| r.meteorology.tropopause = false,
            "turbulence without the tropopause of the weather stream",
        ),
        (
            |r| r.meteorology.air_density = false,
            "turbulence without the air density of the weather stream",
        ),
        (
            |r| r.meteorology.preparation_between_steps = true,
            "turbulence with a preparation between two steps",
        ),
    ];
    for (change, name) in cases {
        let error = refused(change);
        assert!(error.ends_with(name), "{name}: {error}");
    }

    // The driver has both deposition operators unless the configuration disables them.
    let config = ForwardTimeLoopConfig::default();
    let features = |mode| CohortRunFeatures::of_run(&config, mode, false).deposition;
    assert_eq!(features(ForwardTimeLoopMode::Standard), config.deposition);
    assert!(config.deposition.dry && config.deposition.wet);
    assert_eq!(
        features(ForwardTimeLoopMode::DeterministicAdvectionOnly),
        ForwardDepositionOperators::NONE
    );

    // The scheduler of the cohorts still runs deterministic advection only.
    assert_eq!(
        CohortRunFeatures::STANDARD.require_supported(),
        Err(CohortPlanError::UnsupportedFeature(
            "forward physics beyond deterministic advection"
        ))
    );
    assert_eq!(CohortRunFeatures::DETERMINISTIC.require_supported(), Ok(()));
}

/// A population that needs a second cohort is refused with the limit, at exactly one byte (#113 P7).
#[test]
fn test_cohort_plan_turbulence_needs_one_cohort() {
    let mut request = turbulence_request(1_000_000);
    let peak = CohortPlan::new(&request)
        .expect("plan")
        .gpu
        .batch_peak_bytes;
    request.gpu_budget = budget(peak);
    assert_eq!(CohortPlan::new(&request).expect("fits").cohort_count, 1);
    request.gpu_budget = budget(peak - 1);
    let error = CohortPlan::new(&request).expect_err("two cohorts");
    assert_eq!(
        error,
        CohortPlanError::SeveralCohorts {
            cohorts: 2,
            limit: LimitingConstraint {
                limit: LimitingResource::GpuBudget,
                required: peak,
                available: peak - 1,
            },
        }
    );
    // The same run without turbulence is divided.
    request.features = CohortRunFeatures::DETERMINISTIC;
    request.gpu_budget = budget(peak * 2 / 3);
    assert!(CohortPlan::new(&request).expect("plan").cohort_count > 1);
}

#[test]
fn test_cohort_plan_invalid_device_steps_and_meteorology_are_refused() {
    let mut few_bindings = request(10);
    few_bindings.device_limits = CohortDeviceLimits::from(&wgpu::Limits::default());
    assert_eq!(
        CohortPlan::new(&few_bindings),
        Err(CohortPlanError::StorageBuffersPerStage {
            required: 11,
            available: 8
        })
    );
    let mut steps = request(10);
    steps.transport_intervals = RetirementRecords::MAX_STEPS as u64;
    assert!(matches!(
        CohortPlan::new(&steps),
        Err(CohortPlanError::StepRange { .. })
    ));
    for change in [
        |m: &mut MeteorologyResidency| m.nx = 0,
        |m: &mut MeteorologyResidency| m.levels = 2,
        |m: &mut MeteorologyResidency| m.resident_analyses = 1,
        |m: &mut MeteorologyResidency| (m.nx, m.ny) = (65_536, 128),
    ] {
        let mut request = request(10);
        change(&mut request.meteorology);
        assert!(matches!(
            CohortPlan::new(&request),
            Err(CohortPlanError::Meteorology(_))
        ));
    }
}

#[test]
fn test_cohort_plan_report_is_deterministic_and_serializable() {
    let request = request(50_000_000);
    let plan = CohortPlan::new(&request).expect("plan");
    assert_eq!(plan, CohortPlan::new(&request).expect("plan"));
    let json: Value = serde_json::to_value(&plan).expect("JSON");
    assert_eq!(json["schema"], "flexpart-gpu.cohort-plan.v1");
    assert_eq!(json["capacity_limit"]["limit"]["kind"], "storage_binding");
    assert_eq!(json["capacity_limit"]["limit"]["resource"], "particles");
    assert_eq!(json["resources"][0]["owner"], "cohort");
}

/// Requested buffer sizes that #546 and #542 recorded from the stage B run of #466.
#[test]
fn test_cohort_plan_stage_b_sizes_match_retained_receipts() {
    let mut request = request(1_000_000);
    request.meteorology = STAGE_B;
    let plan = CohortPlan::new(&request).expect("plan");
    let planned = |name: &str| {
        plan.resources
            .iter()
            .find(|resource| resource.name == name)
            .expect("planned resource")
            .bytes_per_buffer
    };
    let receipt: Value = serde_json::from_str(include_str!(
        "../../../../fixtures/scale/native-uploads-542-v1/receipt.json"
    ))
    .expect("receipt");
    let recorded = receipt["requested_gpu_buffers_from_64_kib"]["after"]["once_or_per_bracket"]
        .as_array()
        .expect("recorded buffers");
    // `pbl_*`, column status and readback staging have 39,204 bytes each.
    let mut compared = 0;
    for (label, name) in [
        ("particles_storage", "particles"),
        ("admitted release particle templates", "release_templates"),
        ("release sampling geometry", "release_sampling"),
        ("Petterssen run status", "transport_status"),
        ("retirement records of the run", "retirement_records"),
        ("forward mass partial sums", "mass_partial_sums"),
        ("shared-height explicit native upload", "native_uv_upload"),
        ("explicit normalized W interface upload", "native_w_upload"),
        ("prepared shared U m/s", "prepared_winds"),
        ("prepared shared W m/s", "prepared_winds"),
        ("pbl_surface_input", "pbl_surface_input"),
        ("pbl_hmix", "pbl_fields"),
        ("shared U/V column status", "wind_column_status"),
    ] {
        let entry = recorded
            .iter()
            .find(|entry| entry["name"] == label)
            .expect("recorded buffer");
        assert_eq!(entry["bytes"].as_u64(), Some(planned(name)), "{label}");
        compared += 1;
    }
    assert_eq!(compared, 13);
    // Scratch of #548: 48, 32 and 24 bytes per particle.
    assert_eq!(planned("transport_predictor_state"), 48_000_000);
    assert_eq!(planned("transport_queries"), 32_000_000);
    assert_eq!(planned("transport_winds"), 24_000_000);
}

/// The stage B example of `docs/cohort-planning.md`.
#[test]
fn test_cohort_plan_stage_b_example_is_the_documented_one() {
    let mut request = request(100_000_000);
    request.meteorology = STAGE_B;
    request.device_limits.max_buffer_size = i32::MAX as u64;
    request.device_limits.max_storage_buffer_binding_size = i32::MAX as u64;
    request.per_buffer_margin = SafetyMargin::DEFAULT_PER_BUFFER;
    let documented = [
        (2, 2_607_928, 39, 1, 39, 1_717_986_864),
        (8, 10_995_680, 10, 1, 10, 6_871_947_264),
        (24, 19_791_666, 6, 2, 5, 12_918_402_504_u64),
    ];
    for (gib, capacity, cohorts, resident, batches, peak) in documented {
        request.gpu_budget = MemoryBudget {
            configured_bytes: gib * GIB,
            reserve: SafetyMargin::BasisPoints(2_000),
        };
        let plan = CohortPlan::new(&request).expect("plan");
        assert_complete(&plan);
        assert_eq!(
            (
                plan.cohort_capacity,
                plan.cohort_count,
                plan.max_resident_cohorts,
                plan.batch_count,
                plan.gpu.batch_peak_bytes
            ),
            (capacity, cohorts, resident, batches, peak)
        );
    }
    request.logical_particles = 1_000_000;
    let plan = CohortPlan::new(&request).expect("plan");
    assert_eq!(plan.gpu.shared_bytes, 113_931_472);
    assert_eq!(plan.gpu.cohort_resident_bytes, 327_495_060);
    assert_eq!(plan.gpu.batch_peak_bytes, 729_975_388);
    assert_eq!(plan.host.batch_peak_bytes, 561_549_088);
}

/// Bytes of the planned device resources of these lifetimes, one owner of each.
fn device_bytes(plan: &CohortPlan, lifetimes: &[ResourceLifetime]) -> u64 {
    let resources = plan.resources.iter();
    let selected =
        resources.filter(|r| r.place != ResourcePlace::Host && lifetimes.contains(&r.lifetime));
    selected.map(|r| r.buffers * r.bytes_per_buffer).sum()
}

/// The excluded coincidence lowers the device peak to the larger phase and nothing else (#663).
#[test]
fn test_cohort_plan_preparation_between_steps_uses_the_larger_phase() {
    use ResourceLifetime::{Construction, Preparation, Release, Run};
    let plans = |particles, meteorology: MeteorologyResidency| {
        [meteorology, meteorology.with_preparation_between_steps()].map(|meteorology| {
            let mut request = request(particles);
            request.meteorology = meteorology;
            CohortPlan::new(&request).expect("plan")
        })
    };
    let cache = WeatherMemory {
        host_bytes: 1_000,
        gpu_bytes: u64::MAX,
    };
    let variants = [
        STAGE_B,
        STAGE_B.with_air_density(),
        STAGE_B.with_weather_cache(cache, 9).expect("cache"),
    ];
    // The release is the larger phase of many particles, the preparation that of a few.
    for (particles, release_is_larger) in [(1_000_000, true), (100, false)] {
        for meteorology in variants {
            let [sum, phased] = plans(particles, meteorology);
            let release = device_bytes(&phased, &[Run, Construction, Release]);
            let preparation = device_bytes(&phased, &[Run, Construction, Preparation]);
            assert_eq!(release > preparation, release_is_larger);
            assert_eq!(phased.gpu.batch_peak_bytes, release.max(preparation));
            assert_eq!(
                sum.gpu.batch_peak_bytes,
                device_bytes(&sum, &[Run, Construction, Preparation, Release])
            );
            // The parts, the resources and the host estimate stay the same.
            assert_eq!(phased.resources, sum.resources);
            assert_eq!(phased.host, sum.host);
            let parts = MemoryEstimate {
                batch_peak_bytes: sum.gpu.batch_peak_bytes,
                ..phased.gpu
            };
            assert_eq!(parts, sum.gpu);
        }
    }
    // A run without the statement has the report of before.
    let json = serde_json::to_value(plans(10, STAGE_B)[0].meteorology).expect("JSON");
    assert!(json.get("preparation_between_steps").is_none());
}

/// U and V of the first analysis and the last entry of a complete cache exist during a release.
#[test]
fn test_cohort_plan_third_analysis_stays_in_the_transport_phase() {
    let nodes = 121 * 81 * 138_u64;
    let analysis = 12 * nodes + 8 * 121 * 81;
    let shared = |meteorology: MeteorologyResidency| {
        let mut request = request(1_000_000);
        request.meteorology = meteorology.with_preparation_between_steps();
        let plan = CohortPlan::new(&request).expect("plan");
        plan.gpu.batch_peak_bytes - plan.gpu.cohort_peak_bytes
    };
    let small = 4 * 138 + 4_096;
    assert_eq!(shared(STAGE_B), 3 * analysis + small);
    let complete = WeatherMemory {
        host_bytes: 1,
        gpu_bytes: 9 * analysis,
    };
    let cached = STAGE_B.with_weather_cache(complete, 9).expect("cache");
    assert_eq!(shared(cached), 9 * analysis + small);
}

#[test]
fn test_cohort_plan_preparation_between_steps_keeps_exact_budgets() {
    let mut request = request(5_000);
    request.device_limits.max_buffer_size = 1 << 30;
    request.device_limits.max_storage_buffer_binding_size = 96_000;
    request.meteorology =
        MeteorologyResidency::shared_bracket(16, 16, 8).with_preparation_between_steps();
    let peak = |particles| {
        let alone = CohortPlanRequest {
            logical_particles: particles,
            ..request
        };
        CohortPlan::new(&alone).expect("plan").gpu.batch_peak_bytes
    };
    let (exact, smallest) = (peak(3_000), peak(1));
    let within = |bytes| {
        CohortPlan::new(&CohortPlanRequest {
            gpu_budget: budget(bytes),
            ..request
        })
    };
    let plan = within(exact).expect("plan");
    assert_eq!((plan.resident_full_cohorts, plan.batch_count), (3, 2));
    assert_eq!(plan.gpu.batch_peak_bytes, exact);
    assert_complete(&plan);
    let plan = within(exact - 1).expect("plan");
    assert_eq!((plan.resident_full_cohorts, plan.batch_count), (2, 3));
    assert_complete(&plan);
    for bytes in (smallest..exact).step_by(9_973) {
        assert_complete(&within(bytes).expect("plan"));
    }
    assert_eq!(
        within(smallest - 1),
        Err(CohortPlanError::NoAdmissibleCohort(LimitingConstraint {
            limit: LimitingResource::GpuBudget,
            required: smallest,
            available: smallest - 1,
        }))
    );
}

#[test]
fn test_cohort_plan_preparation_between_steps_needs_the_bracket_of_a_stream() {
    for change in [
        |m: &mut MeteorologyResidency| m.ownership = MeteorologyOwnership::ReplicatedPerCohort,
        |m: &mut MeteorologyResidency| m.native_uploads_retained = true,
        |m: &mut MeteorologyResidency| m.loading_analyses = 0,
    ] {
        let mut request = request(10);
        change(&mut request.meteorology);
        CohortPlan::new(&request).expect("unordered plan");
        request.meteorology.preparation_between_steps = true;
        assert!(matches!(
            CohortPlan::new(&request),
            Err(CohortPlanError::Meteorology(_))
        ));
    }
}

/// Plans of the Europe runs of #613 (48 h) and #614 (21 days), with the limits of the receipt.
/// The first one must stay the recorded plan. The others are calculations and no capacity.
#[test]
fn test_cohort_plan_europe_partition_changes_only_on_request() {
    let plan = |intervals, meteorology| {
        let mut request = request(50_000_000);
        request.transport_intervals = intervals;
        request.meteorology = meteorology;
        request.device_limits.max_buffer_size = 4_292_870_144;
        request.device_limits.max_storage_buffer_binding_size = 2_147_483_644;
        request.per_buffer_margin = SafetyMargin::DEFAULT_PER_BUFFER;
        request.gpu_budget = MemoryBudget {
            configured_bytes: 2_147_483_648,
            reserve: SafetyMargin::Bytes(429_496_730),
        };
        let plan = CohortPlan::new(&request).expect("plan");
        assert_complete(&plan);
        (
            plan.cohort_capacity,
            plan.batch_count,
            plan.gpu.batch_peak_bytes,
        )
    };
    let bracket = MeteorologyResidency::shared_bracket(281, 169, 138);
    // `m1-scale-run` declares the winds that the drivers keep as a third resident analysis.
    let runner = MeteorologyResidency {
        resident_analyses: 3,
        ..bracket
    };
    for intervals in [192, 2_016] {
        assert_eq!(plan(intervals, runner), (1_756_555, 29, 1_717_986_784));
        assert_eq!(
            plan(intervals, runner.with_preparation_between_steps()),
            (2_269_112, 23, 1_717_986_900)
        );
        assert_eq!(
            plan(intervals, bracket.with_preparation_between_steps()),
            (2_397_714, 21, 1_717_986_768)
        );
    }
}

/// A run without density has the plan of before; stage B sizes of both fields (#625).
#[test]
fn test_cohort_plan_counts_air_density_only_on_request() {
    let plan = |meteorology| {
        let mut request = request(1_000_000);
        request.meteorology = meteorology;
        CohortPlan::new(&request).expect("plan")
    };
    let without = serde_json::to_value(plan(STAGE_B)).expect("JSON");
    assert!(!without.to_string().contains("density"));
    let nodes = 121 * 81 * 138_u64;
    let columns = 121 * 81_u64;
    let density = plan(STAGE_B.with_air_density());
    let bytes = |plan: &CohortPlan, name: &str| {
        let mut resources = plan.resources.iter();
        let resource = resources.find(|resource| resource.name == name);
        resource.map_or(0, |r| r.buffers * r.bytes_per_buffer)
    };
    let added = |name| bytes(&density, name) - bytes(&plan(STAGE_B), name);
    assert_eq!(added("prepared_winds"), 2 * 2 * 4 * nodes);
    assert_eq!(added("loading_winds"), 2 * 4 * nodes);
    assert_eq!(added("wind_column_status"), 2 * 4 * columns);
    assert_eq!(added("native_density_upload"), 8 * (nodes + 138));
    assert_eq!(added("native_density_staging"), 8 * (nodes + 138));
    assert_eq!(added("native_density_retained"), 0);
}

/// A run without PBL grids has the plan of before; stage B sizes of the derivation (#667).
#[test]
fn test_cohort_plan_counts_pbl_grids_only_on_request() {
    let plan = |meteorology| {
        let mut request = request(1_000_000);
        request.meteorology = meteorology;
        CohortPlan::new(&request).expect("plan")
    };
    let base = plan(STAGE_B);
    let text = serde_json::to_string(&base).expect("JSON");
    for name in ["\"pbl_surface\"", "derived_pbl", "native_surface"] {
        assert!(!text.contains(name), "{name}");
    }
    let columns = 121 * 81_u64;
    let lanes = 8 * (121 * 81 * 138 + 138);
    let bytes = |plan: &CohortPlan, name: &str| {
        let mut resources = plan.resources.iter();
        let resource = resources.find(|resource| resource.name == name);
        resource.map_or(0, |r| r.buffers * r.bytes_per_buffer)
    };
    let pbl = plan(STAGE_B.with_pbl_surface());
    for (name, expected) in [
        // Two analyses, each with seven grids and the selection.
        ("derived_pbl_grids", 2 * 8 * 4 * columns),
        ("loading_pbl_grids", 8 * 4 * columns),
        ("pbl_derivation_output", 8 * 4 * columns),
        ("pbl_grids_staging", 8 * 4 * columns),
        ("pbl_selection_readback", 4 * columns),
        ("native_surface_upload", 4 * 4 * columns),
        ("native_surface_staging", 4 * 4 * columns),
        ("host_native_surface_lanes", 4 * 4 * columns),
        ("native_surface_retained", 0),
        ("native_density_upload", lanes),
        ("native_density_staging", lanes),
    ] {
        assert_eq!(bytes(&pbl, name), expected, "{name}");
    }
    // Everything else stays, and both requests share one upload of temperature and humidity.
    for resource in &base.resources {
        assert_eq!(bytes(&pbl, resource.name), bytes(&base, resource.name));
    }
    let both = plan(STAGE_B.with_air_density().with_pbl_surface());
    assert_eq!(bytes(&both, "native_density_upload"), lanes);
}

/// A run without the tropopause has the plan of before; stage B sizes of the field (#651). The PBL
/// grids include it, because turbulence needs both (#643).
#[test]
fn test_cohort_plan_counts_the_tropopause_only_on_request() {
    let plan = |meteorology| {
        let mut request = request(1_000_000);
        request.meteorology = meteorology;
        CohortPlan::new(&request).expect("plan")
    };
    let bytes = |plan: &CohortPlan, name: &str| {
        let mut resources = plan.resources.iter();
        let resource = resources.find(|resource| resource.name == name);
        resource.map_or(0, |r| r.buffers * r.bytes_per_buffer)
    };
    let columns = 121 * 81_u64;
    let lanes = 8 * (121 * 81 * 138 + 138);
    let everything = STAGE_B.with_air_density().with_pbl_surface();
    assert!(everything.tropopause);
    let everything = MeteorologyResidency {
        tropopause: false,
        ..everything
    };
    for without in [STAGE_B, everything] {
        let base = plan(without);
        let text = serde_json::to_string(&base).expect("JSON");
        assert!(!text.contains("tropopause"));
        let requested = plan(without.with_tropopause());
        for (name, expected) in [
            // Two analyses, each with height and status.
            ("tropopause_fields", 2 * 2 * 4 * columns),
            ("loading_tropopause_fields", 2 * 4 * columns),
            ("tropopause_status_readback", 4 * columns),
            // One upload serves all requests.
            ("native_density_upload", lanes),
            ("native_density_staging", lanes),
            ("host_native_density_lanes", lanes),
        ] {
            assert_eq!(bytes(&requested, name), expected, "{name}");
        }
        for resource in &base.resources {
            let (after, before) = (&requested, bytes(&base, resource.name));
            assert_eq!(bytes(after, resource.name), before, "{}", resource.name);
        }
        let added = requested.resources.len() - base.resources.len();
        assert_eq!(added, if without == STAGE_B { 6 } else { 3 });
    }
}
