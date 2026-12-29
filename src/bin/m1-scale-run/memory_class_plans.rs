//! Offline matrix of cohort and cache plans for the Europe shapes in several memory classes (#664).
//!
//! It uses [`plan_request`], from which [`plan`] of the modes `plan` and `simulate` has its partition,
//! with declared limits instead of an opened device and with a declared number of analyses on the host.
//! A run always has the `phase_aware` plan. The `conservative` lines are the plan of the same request
//! for uploads that can coincide, which runs had before #663 was adopted. There is no second estimator. Only a run can qualify a plan on hardware.
//! `docs/benchmarks/memory-class-plans-664.md` owns the interpretation. To write the file again after
//! an accepted change of the planner, set `FLEXPART_WRITE_MEMORY_CLASS_PLANS=1` for the matrix test.

use super::*;
use flexpart_gpu::simulation::cohort_plan::{
    CohortPlanError, LimitingConstraint, LimitingResource, MemoryEstimate, ResourceLifetime,
    ResourceOwner, ResourcePlace,
};
use std::fmt::Write;

const MATRIX: &str = "fixtures/scale/memory-class-plans-664-v1/matrix.json";
const CAMPAIGN_613: &str = "fixtures/scale/europe-48h-50m-613-v1.json";
const DIAGNOSIS_613: &str = "fixtures/scale/europe-48h-50m-613-v1/diagnosis.json";

const GIB: u64 = 1 << 30;
const GB: u64 = 1_000_000_000;
/// The class of the MX150, and the host budget of #613.
const MX150_GIB: u64 = 2;
const HOST_GB_613: u64 = 12;
const DEVICE_GIB: [u64; 8] = [MX150_GIB, 4, 6, 8, 12, 16, 24, 48];
const HOST_GB: [u64; 4] = [HOST_GB_613, 24, 48, 64];
/// Largest host budget of the list that the computer of #613 can declare. It has 34.1 GB.
const LARGEST_HOST_GB_613: u64 = 24;
/// Classes in which the matrix has caches with the conservative plan too.
const CONSERVATIVE_CACHES_UP_TO_GIB: u64 = 4;
/// Reserves of #613, as a share of each budget.
const DEVICE_RESERVE_PERCENT: u64 = 20;
const HOST_RESERVE_PERCENT: u64 = 10;
const ANALYSIS_INTERVAL_SECONDS: i64 = 10_800;

/// Limits that the device of #613 reported (`device_limits` of its receipts).
const LIMITS_613: CohortDeviceLimits = CohortDeviceLimits {
    max_buffer_size: 4_292_870_144,
    max_storage_buffer_binding_size: 2_147_483_644,
    max_storage_buffers_per_shader_stage: 524_288,
    max_compute_workgroups_per_dimension: 65_535,
};

/// Simulated period on the verified dataset `europe-21d`.
#[derive(Clone, Copy)]
struct Shape {
    name: &'static str,
    seconds: i64,
}

/// The frozen workload of #613.
const HOURS_48: Shape = Shape {
    name: "48h",
    seconds: 172_800,
};
/// The period of #614 with everything else as in #613. It is no frozen workload.
const DAYS_21: Shape = Shape {
    name: "21d",
    seconds: 1_814_400,
};

impl Shape {
    fn weather(self) -> WeatherShape {
        WeatherShape {
            nx: 281,
            ny: 169,
            levels: 137,
            horizon: u32::try_from(self.seconds / ANALYSIS_INTERVAL_SECONDS).expect("analyses") + 1,
            // Every `complete.grib` of the dataset has this size.
            largest_file_bytes: 66_759_798,
        }
    }

    fn analyses(self) -> u64 {
        u64::from(self.weather().horizon)
    }
}

#[derive(Clone, Copy, PartialEq)]
enum Weather {
    None,
    /// First tier (#572), entries on host and device.
    DeviceCache(u64),
    /// Second tier (#662), entries on the host.
    HostCache(u64),
}

#[derive(Clone, Copy)]
struct Case {
    device_gib: u64,
    device_reserve_percent: u64,
    host_gb: u64,
    phase_aware: bool,
    limits: CohortDeviceLimits,
}

impl Case {
    fn new(device_gib: u64, host_gb: u64, phase_aware: bool) -> Self {
        Self {
            device_gib,
            device_reserve_percent: DEVICE_RESERVE_PERCENT,
            host_gb,
            phase_aware,
            limits: LIMITS_613,
        }
    }

    fn resources(self, weather: Weather) -> Resources {
        let entry_host = HOURS_48.weather().analysis_host_bytes();
        let reserve = |budget: u64, percent: u64| (budget * percent).div_ceil(100);
        let (device, host) = (self.device_gib * GIB, self.host_gb * GB);
        let mut resources = Resources {
            host_budget_bytes: host,
            host_reserve_bytes: reserve(host, HOST_RESERVE_PERCENT),
            gpu_budget_bytes: device,
            gpu_reserve_bytes: reserve(device, self.device_reserve_percent),
            weather_cache: None,
            partition: None,
        };
        if let Weather::DeviceCache(entries) = weather {
            resources.weather_cache = Some(CacheBudget {
                host_bytes: entries * entry_host,
                gpu_bytes: entries * analysis_device_bytes(),
            });
        }
        resources
    }

    fn plan(self, shape: Shape, weather: Weather) -> Result<CohortPlan, CohortPlanError> {
        let resources = self.resources(weather);
        planned(shape, self.limits, &resources, weather, self.phase_aware)
    }

    /// What is known about this plan apart from the calculation.
    fn evidence(self, shape: Shape, weather: Weather) -> &'static str {
        let device_of_613 = shape.name == HOURS_48.name
            && self.device_gib == MX150_GIB
            && self.device_reserve_percent == DEVICE_RESERVE_PERCENT
            && self.limits == LIMITS_613
            && !self.phase_aware;
        // More host memory does not change the device plan that failed.
        if device_of_613 && weather == Weather::DeviceCache(shape.analyses()) {
            "failed_on_hardware"
        } else if self.device_gib != MX150_GIB
            || self.host_gb > LARGEST_HOST_GB_613
            || self.limits != LIMITS_613
        {
            "hypothetical"
        } else if device_of_613 && self.host_gb == HOST_GB_613 && weather == Weather::None {
            "qualified_on_hardware"
        } else {
            "calculated_for_mx150_limits"
        }
    }

    /// One line of the matrix. Shapes of one line must have the same plan.
    fn row(self, shapes: &[Shape], weather: Weather, name: &str) -> Value {
        let mut row = json!({
            "device_gib": self.device_gib,
            "host_gb": self.host_gb,
            "plan": if self.phase_aware { "phase_aware" } else { "conservative" },
            "weather": name,
        });
        let entries = match weather {
            Weather::None => 0,
            Weather::DeviceCache(entries) | Weather::HostCache(entries) => entries,
        };
        row["cache_entries"] = json!(entries);
        let plans: Vec<_> = shapes.iter().map(|s| self.plan(*s, weather)).collect();
        assert!(plans.windows(2).all(|pair| pair[0] == pair[1]));
        match &plans[0] {
            Err(error) => row["infeasible"] = json!(reason(error)),
            Ok(plan) => {
                row["cohort_particles"] = json!(plan.cohort_capacity);
                row["cohorts"] = json!(plan.cohort_count);
                row["resident_cohorts"] = json!(plan.max_resident_cohorts);
                row["batches"] = json!(plan.batch_count);
                row["cohort_limit"] = json!(plan.capacity_limit.as_ref().map(limit));
                row["batch_limit"] = json!(plan.residency_limit.as_ref().map(limit));
                row["device"] = memory(plan, &plan.gpu, |place| place != ResourcePlace::Host);
                row["host"] = memory(plan, &plan.host, |place| {
                    matches!(place, ResourcePlace::Host | ResourcePlace::Staging)
                });
            }
        }
        for shape in shapes {
            let mut result = json!({"evidence": self.evidence(*shape, weather)});
            if let Ok(plan) = &plans[0] {
                let [device, host] = preparations(*shape, weather, plan.batch_count);
                result["device_preparations"] = json!(device);
                result["host_preparations"] = json!(host);
            }
            row[shape.name] = result;
        }
        row
    }

    /// The caches of one budget. With one batch no cache can have a hit, so there are no lines.
    fn cache_rows(self, shape: Shape) -> Vec<Value> {
        let batches = |weather| self.plan(shape, weather).ok().map(|plan| plan.batch_count);
        let Some(without) = batches(Weather::None).filter(|count| *count > 1) else {
            return Vec::new();
        };
        let all = shape.analyses();
        let bounded = (1..all)
            .filter_map(|entries| {
                let weather = Weather::DeviceCache(entries);
                Some((preparations(shape, weather, batches(weather)?)[0], entries))
            })
            .min()
            .map_or(1, |(_, entries)| entries);
        let host = (1..=all)
            .rev()
            .find(|entries| batches(Weather::HostCache(*entries)) == Some(without));
        let row = |weather, name| self.row(&[shape], weather, name);
        let mut rows = vec![
            row(Weather::DeviceCache(bounded), "device_cache_bounded"),
            row(Weather::DeviceCache(all), "device_cache_complete"),
            row(Weather::HostCache(host.unwrap_or(1)), "host_cache"),
        ];
        if host.is_none() {
            rows[2]["more_batches_than_without_cache"] = json!(true);
        }
        rows
    }
}

/// Bracket and coming analysis, which every line has on the host.
const HOST_ANALYSES: u64 = 3;

/// The plan for the population of #613. Only a refusal of the planner is a result.
fn planned(
    shape: Shape,
    limits: CohortDeviceLimits,
    resources: &Resources,
    weather: Weather,
    phase_aware: bool,
) -> Result<CohortPlan, CohortPlanError> {
    CohortPlan::new(&request(shape, limits, resources, weather, phase_aware))
}

fn request(
    shape: Shape,
    limits: CohortDeviceLimits,
    resources: &Resources,
    weather: Weather,
    phase_aware: bool,
) -> CohortPlanRequest {
    let host_analyses = match weather {
        Weather::HostCache(entries) => HOST_ANALYSES + entries,
        Weather::None | Weather::DeviceCache(_) => HOST_ANALYSES,
    };
    let simulation = population();
    let intervals = (shape.seconds / simulation.dt_seconds).unsigned_abs();
    let mut request = plan_request(
        limits,
        &shape.weather(),
        u64::from(simulation.particles),
        intervals,
        Output::LedgerOnly,
        resources,
        host_analyses * shape.weather().analysis_host_bytes(),
    )
    .expect("request");
    request.meteorology.preparation_between_steps = phase_aware;
    request
}

/// Values of the frozen campaign that this analysis needs.
#[derive(Clone, Copy, Deserialize)]
struct Population {
    particles: u32,
    dt_seconds: i64,
}

fn read(path: &str) -> Value {
    serde_json::from_slice(&fs::read(path).expect(path)).expect(path)
}

fn population() -> Population {
    static POPULATION: std::sync::OnceLock<Population> = std::sync::OnceLock::new();
    *POPULATION.get_or_init(|| {
        Population::deserialize(&read(CAMPAIGN_613)["simulation"]).expect("population")
    })
}

/// Device bytes of one prepared analysis, from the plan of the accepted run.
fn analysis_device_bytes() -> u64 {
    static BYTES: std::sync::OnceLock<u64> = std::sync::OnceLock::new();
    *BYTES.get_or_init(|| {
        let accepted = Case::new(MX150_GIB, HOST_GB_613, false)
            .plan(HOURS_48, Weather::None)
            .expect("plan");
        accepted
            .resources
            .iter()
            .filter(|r| ["loading_winds", "loading_column_status"].contains(&r.name))
            .map(|r| r.buffers * r.bytes_per_buffer)
            .sum()
    })
}

/// Preparations on the device and on the host: N + (B - 1)(N - C) where a tier has C of N analyses.
fn preparations(shape: Shape, weather: Weather, batches: u64) -> [u64; 2] {
    let all = shape.analyses();
    let with = |entries: u64| all + (batches - 1) * (all - entries);
    match weather {
        Weather::None => [with(0); 2],
        Weather::DeviceCache(entries) => [with(entries); 2],
        Weather::HostCache(entries) => [with(0), with(entries)],
    }
}

fn limit(constraint: &LimitingConstraint) -> String {
    match constraint.limit {
        LimitingResource::StorageBinding(name) => format!("storage_binding:{name}"),
        LimitingResource::BufferAllocation(name) => format!("buffer_allocation:{name}"),
        LimitingResource::DispatchWorkgroups => "dispatch_workgroups".into(),
        LimitingResource::GpuBudget => "device_budget".into(),
        LimitingResource::HostBudget => "host_budget".into(),
    }
}

/// Text of an infeasible case. Any other error is a wrong input of this analysis and no case.
fn reason(error: &CohortPlanError) -> String {
    match error {
        CohortPlanError::NoAdmissibleCohort(constraint) => format!(
            "{} needs {} bytes for one particle and has {}",
            limit(constraint),
            constraint.required,
            constraint.available
        ),
        CohortPlanError::StorageBuffersPerStage { .. } => error.to_string(),
        other => panic!("not a resource limit: {other}"),
    }
}

/// Requested bytes. A cohort is a full one. With the phase-aware plan the parts do not add up to the
/// peak, because the transient ones of weather and cohort never meet on the device.
fn memory(
    plan: &CohortPlan,
    estimate: &MemoryEstimate,
    counts: impl Fn(ResourcePlace) -> bool,
) -> Value {
    let shared_transient: u64 = plan
        .resources
        .iter()
        .filter(|r| {
            r.owner == ResourceOwner::Shared
                && r.lifetime != ResourceLifetime::Run
                && counts(r.place)
        })
        .map(|r| r.buffers * r.bytes_per_buffer)
        .sum();
    json!({
        "peak": estimate.batch_peak_bytes,
        "shared_persistent": estimate.shared_bytes - shared_transient,
        "shared_transient": shared_transient,
        "cohort_persistent": estimate.cohort_resident_bytes,
        "cohort_transient": estimate.cohort_peak_bytes - estimate.cohort_resident_bytes,
    })
}

const BOTH: [Shape; 2] = [HOURS_48, DAYS_21];

fn plan_rows() -> Vec<Value> {
    let mut rows = Vec::new();
    for device_gib in DEVICE_GIB {
        for host_gb in HOST_GB {
            for phase_aware in [false, true] {
                let case = Case::new(device_gib, host_gb, phase_aware);
                rows.push(case.row(&BOTH, Weather::None, "none"));
                if phase_aware || device_gib <= CONSERVATIVE_CACHES_UP_TO_GIB {
                    rows.extend(BOTH.iter().flat_map(|shape| case.cache_rows(*shape)));
                }
            }
        }
    }
    rows
}

/// A host budget that the computer of #613 can keep free, for #614.
fn mx150_host_rows() -> Vec<Value> {
    [false, true]
        .into_iter()
        .flat_map(|phase_aware| {
            let case = Case::new(MX150_GIB, 16, phase_aware);
            BOTH.map(|shape| case.cache_rows(shape).pop().expect("host cache"))
        })
        .collect()
}

fn reserve_rows() -> Vec<Value> {
    let mut rows = Vec::new();
    for device_gib in [MX150_GIB, 4, 8, 24] {
        for percent in [10, 15, 20, 25, 30] {
            for phase_aware in [false, true] {
                let mut case = Case::new(device_gib, 64, phase_aware);
                case.device_reserve_percent = percent;
                let mut row = case.row(&BOTH, Weather::None, "none");
                row["device_reserve_percent"] = json!(percent);
                rows.push(row);
            }
        }
    }
    rows
}

/// Memory for entries instead of particles, with the entries of the plans recorded in #613.
fn cache_split_rows() -> Vec<Value> {
    [
        (MX150_GIB, HOST_GB_613, false),
        (MX150_GIB, HOST_GB_613, true),
        (4, 64, true),
        (8, 64, true),
    ]
    .into_iter()
    .flat_map(|(device_gib, host_gb, phase_aware)| {
        [1, 2, 3, 4, 6, 8, 10, 12, 14, 15, 16, 17].map(|entries| {
            let name = if entries == HOURS_48.analyses() {
                "device_cache_complete"
            } else {
                "device_cache_bounded"
            };
            Case::new(device_gib, host_gb, phase_aware).row(
                &[HOURS_48],
                Weather::DeviceCache(entries),
                name,
            )
        })
    })
    .collect()
}

fn buffer_limit_rows() -> Vec<Value> {
    let default = CohortDeviceLimits::from(&wgpu::Limits::default());
    let mut rows = Vec::new();
    for (name, limits) in [
        ("recorded_in_613", LIMITS_613),
        (
            "binding_of_1_gib",
            CohortDeviceLimits {
                max_storage_buffer_binding_size: GIB,
                ..LIMITS_613
            },
        ),
        (
            "webgpu_default_with_16_storage_buffers",
            CohortDeviceLimits {
                max_storage_buffers_per_shader_stage: 16,
                ..default
            },
        ),
        ("webgpu_default", default),
    ] {
        for device_gib in [MX150_GIB, 8, 24, 48] {
            let mut case = Case::new(device_gib, 64, true);
            case.limits = limits;
            let mut row = case.row(&BOTH, Weather::None, "none");
            row["limits"] = json!(name);
            row["device_limits"] = json!(limits);
            rows.push(row);
        }
    }
    rows
}

/// Bytes that the order of #618 adds to a cohort of 1,000,000 particles on the stage B grid.
fn cell_index_order() -> Value {
    let stage_b = WeatherShape {
        nx: 121,
        ny: 81,
        levels: 137,
        horizon: 9,
        largest_file_bytes: 0,
    };
    let resources = Case::new(8, 64, false).resources(Weather::None);
    let order = TransportSamplingOrder::CellIndex;
    let (plan, _) = plan(
        LIMITS_613,
        &stage_b,
        1_000_000,
        96,
        Output::LedgerOnly,
        &resources,
        order,
    )
    .expect("stage B");
    let added: Map<_, _> = plan
        .resources
        .iter()
        .filter(|r| r.name.starts_with("cell_index"))
        .map(|r| (r.name.to_owned(), json!(r.bytes_per_buffer)))
        .collect();
    let mut europe = request(HOURS_48, LIMITS_613, &resources, Weather::None, false);
    europe.features.sampling_order = order;
    let europe = CohortPlan::new(&europe).expect_err("stage B only");
    assert!(matches!(europe, CohortPlanError::CellIndexOrder(_)));
    json!({"stage_b_1m_particles_bytes": added, "europe": europe.to_string()})
}

/// Digests of the sources whose plans the file has. A comment changes them but no plan, so the
/// check compares the plans, and the digests change only when the file is written again.
fn planner_sources() -> Value {
    let mut sources = Map::new();
    for (path, text) in [
        (
            "src/simulation/timeloop/cohort_plan.rs",
            include_str!("../../simulation/timeloop/cohort_plan.rs"),
        ),
        (
            "src/simulation/timeloop/cohort_plan/inventory.rs",
            include_str!("../../simulation/timeloop/cohort_plan/inventory.rs"),
        ),
        (
            "src/bin/m1-scale-run/dataset_run.rs",
            include_str!("dataset_run.rs"),
        ),
    ] {
        let digest = sha256_hex(text.replace("\r\n", "\n").as_bytes());
        sources.insert(path.into(), json!(digest));
    }
    Value::Object(sources)
}

fn matrix(sources: &Value) -> Value {
    let population = population();
    let shape = HOURS_48.weather();
    json!({
        "schema": "flexpart-gpu.memory-class-plans.v1",
        "issue": 664,
        "evidence_class": "CALCULATED",
        "evidence_labels": {
            "qualified_on_hardware": "This partition finished on the MX150 (#613).",
            "failed_on_hardware": "This device plan ran out of device memory on the MX150 (#613).",
            "calculated_for_mx150_limits": "Limits and a host budget that the computer of #613 has. No run of this plan.",
            "hypothetical": "Declared limits without a device.",
        },
        "identity": {
            "campaign": {"file": CAMPAIGN_613,
                "sha256": sha256_hex(&fs::read(CAMPAIGN_613).expect("campaign"))},
            "dataset": {"id": "europe-21d",
                "dataset_sha256": read(DIAGNOSIS_613)["dataset"]["dataset_sha256"]},
            "planner_sources_sha256": sources,
        },
        "inputs": {
            "particles": population.particles,
            "output": Output::LedgerOnly,
            "shapes": BOTH.map(|s| json!({"name": s.name, "analyses": s.analyses(),
                "transport_intervals": s.seconds / population.dt_seconds,
                "status": if s.name == HOURS_48.name { "frozen workload of #613" }
                    else { "period of #614, analysis only, no frozen workload" }})),
            "weather": {"nx": shape.nx, "ny": shape.ny, "model_levels": shape.levels,
                "largest_file_bytes": shape.largest_file_bytes,
                "analysis_host_bytes": shape.analysis_host_bytes(),
                "analysis_device_bytes": analysis_device_bytes()},
            "device_limits": LIMITS_613,
            "per_buffer_margin": SafetyMargin::DEFAULT_PER_BUFFER,
            "device_reserve_percent": DEVICE_RESERVE_PERCENT,
            "host_reserve_percent": HOST_RESERVE_PERCENT,
            "bytes_per_gib": GIB,
            "bytes_per_gb": GB,
        },
        "assumptions": [
            "All bytes are requested bytes of the planner. Nothing is measured.",
            "Every class has the buffer limits that the MX150 reported, unless a line names others.",
            "A device budget is dedicated memory. Shared memory of an integrated device would also count against the host.",
            "device_cache_bounded has the number of entries below all with the fewest preparations; the smallest one if several are equal.",
            "host_cache has the most entries that add no batch; one entry if every entry adds one.",
            "Cache lines are left out where the plan without a cache has one batch, because then no analysis is used twice.",
            "A lookahead (#573) changes no plan. It needs analysis_host_bytes, which every plan contains.",
        ],
        "cell_index_order": cell_index_order(),
        "plans": plan_rows(),
        "mx150_with_16_gb_host": mx150_host_rows(),
        "sensitivity_reserve": reserve_rows(),
        "sensitivity_cache_split": cache_split_rows(),
        "sensitivity_buffer_limits": buffer_limit_rows(),
    })
}

/// JSON with one plan on each line.
fn text(matrix: &Value) -> String {
    let mut out = String::from("{\n");
    let entries = matrix.as_object().expect("object");
    for (index, (key, value)) in entries.iter().enumerate() {
        let end = if index + 1 == entries.len() { "" } else { "," };
        match value.as_array() {
            Some(rows) => {
                let rows: Vec<_> = rows.iter().map(|row| format!("  {row}")).collect();
                writeln!(out, " \"{key}\": [\n{}\n ]{end}", rows.join(",\n"))
            }
            None => writeln!(out, " \"{key}\": {value}{end}"),
        }
        .expect("text");
    }
    out + "}\n"
}

#[test]
fn test_memory_class_plans_equal_the_committed_matrix() {
    if std::env::var("FLEXPART_WRITE_MEMORY_CLASS_PLANS").is_ok_and(|value| value == "1") {
        fs::create_dir_all(Path::new(MATRIX).parent().expect("folder")).expect("folder");
        fs::write(MATRIX, text(&matrix(&planner_sources()))).expect("matrix");
    }
    let committed = read(MATRIX);
    let sources = &committed["identity"]["planner_sources_sha256"];
    let same_files = |value: &Value| -> Vec<String> {
        let files = value.as_object().expect("planner sources");
        files.keys().cloned().collect()
    };
    assert_eq!(same_files(sources), same_files(&planner_sources()));
    let calculated = matrix(sources);
    let keys = |value: &Value| -> Vec<String> {
        value.as_object().expect("matrix").keys().cloned().collect()
    };
    assert_eq!(keys(&committed), keys(&calculated));
    for (key, expected) in calculated.as_object().expect("matrix") {
        let found = &committed[key];
        if let (Some(expected), Some(found)) = (expected.as_array(), found.as_array()) {
            for (index, (expected, found)) in expected.iter().zip(found).enumerate() {
                assert_eq!(found, expected, "{key}, line {index} differs");
            }
            assert_eq!(found.len(), expected.len(), "{key}");
        }
        assert_eq!(found, expected, "{key}");
    }
}

/// The 2 GiB class is #613: same budgets, partition and peaks as its receipts, and the same batches as
/// the cache plans that its program calculated.
#[test]
fn test_memory_class_plans_reproduce_the_accepted_run() {
    let budget = &read(CAMPAIGN_613)["budget"];
    let case = Case::new(MX150_GIB, HOST_GB_613, false);
    let resources = case.resources(Weather::None);
    for (name, bytes) in [
        ("host_budget_bytes", resources.host_budget_bytes),
        ("host_reserve_bytes", resources.host_reserve_bytes),
        ("gpu_budget_bytes", resources.gpu_budget_bytes),
        ("gpu_reserve_bytes", resources.gpu_reserve_bytes),
    ] {
        assert_eq!(budget[name], bytes, "{name}");
    }
    for shape in BOTH {
        let plan = case.plan(shape, Weather::None).expect("plan");
        assert_eq!(
            [
                plan.cohort_capacity,
                plan.batch_count,
                plan.last_cohort_particles,
                plan.gpu.batch_peak_bytes,
                plan.gpu.shared_bytes,
                plan.gpu.cohort_peak_bytes,
                plan.host.batch_peak_bytes,
            ],
            [
                1_756_555,
                29,
                816_460,
                1_717_986_784,
                631_038_480,
                1_086_948_304,
                2_146_891_062
            ]
        );
    }
    assert_eq!(preparations(HOURS_48, Weather::None, 29), [493; 2]);

    let diagnosis = read(DIAGNOSIS_613);
    let recorded = diagnosis["cached"]["cache_plans"].as_array();
    for expected in recorded.expect("cache plans of #613") {
        let weather = Weather::DeviceCache(expected["cache_entries"].as_u64().expect("entries"));
        let plan = case.plan(HOURS_48, weather).expect("plan");
        assert_eq!(expected["batches"], plan.batch_count);
        assert_eq!(expected["cohort_capacity"], plan.cohort_capacity);
        assert_eq!(
            expected["preparations_calculated"],
            preparations(HOURS_48, weather, plan.batch_count)[0]
        );
    }
}

#[test]
fn test_memory_class_plans_refuse_invalid_limits() {
    let case = Case::new(8, 64, true);
    let valid = case.resources(Weather::None);
    let with = |change: fn(&mut Resources, &mut CohortDeviceLimits)| {
        let (mut resources, mut limits) = (valid, LIMITS_613);
        change(&mut resources, &mut limits);
        planned(HOURS_48, limits, &resources, Weather::None, true)
    };
    assert!(with(|_, _| {}).is_ok());
    for (name, refused) in [
        ("no device budget", with(|r, _| r.gpu_budget_bytes = 0)),
        ("no host budget", with(|r, _| r.host_budget_bytes = 0)),
        (
            "device reserve",
            with(|r, _| r.gpu_reserve_bytes = r.gpu_budget_bytes),
        ),
        (
            "host reserve",
            with(|r, _| r.host_reserve_bytes = r.host_budget_bytes),
        ),
        ("buffer", with(|_, l| l.max_buffer_size = 0)),
        (
            "binding below the weather",
            with(|_, l| l.max_storage_buffer_binding_size = 100_000_000),
        ),
        (
            "bindings per stage",
            with(|_, l| l.max_storage_buffers_per_shader_stage = 10),
        ),
        (
            "workgroups",
            with(|_, l| l.max_compute_workgroups_per_dimension = 1),
        ),
        (
            "device budget below the weather",
            with(|r, _| r.gpu_budget_bytes = r.gpu_reserve_bytes + 100_000_000),
        ),
        (
            "host budget below the weather",
            with(|r, _| r.host_budget_bytes = r.host_reserve_bytes + GB),
        ),
    ] {
        assert!(refused.is_err(), "{name}");
    }

    // A refused case has a reason and neither batches nor preparations.
    let row = case.row(&[DAYS_21], Weather::DeviceCache(169), "complete");
    assert!(row["infeasible"].is_string(), "{row}");
    assert_eq!(row.get("batches"), None);
    assert_eq!(row["21d"].get("device_preparations"), None);
}

/// The canonical plan of every class has the partition of the `phase_aware` line without a cache, the
/// lookahead and as many entries as this partition leaves room for. So these lines show what a run gets.
#[test]
fn test_memory_class_plans_have_the_partition_of_the_canonical_plan() {
    for device_gib in DEVICE_GIB {
        for host_gb in HOST_GB {
            for shape in BOTH {
                let case = Case::new(device_gib, host_gb, true);
                let line = case.plan(shape, Weather::None).expect("plan");
                let (found, weather) = plan(
                    case.limits,
                    &shape.weather(),
                    u64::from(population().particles),
                    (shape.seconds / population().dt_seconds).unsigned_abs(),
                    Output::LedgerOnly,
                    &case.resources(Weather::None),
                    TransportSamplingOrder::Slot,
                )
                .expect("plan");
                assert_eq!(found.cohort_capacity, line.cohort_capacity);
                assert_eq!(found.batch_count, line.batch_count);
                assert_eq!(found.gpu, line.gpu);
                let bytes = weather.analysis_host_bytes;
                assert_eq!(weather.lookahead.host_bytes, bytes);
                let free = weather.free_before_cache_bytes;
                let expected = if line.batch_count > 1 {
                    (free / bytes).min(shape.analyses())
                } else {
                    0
                };
                assert_eq!(weather.host_cache.entries, expected);
                assert_eq!(
                    found.host.batch_peak_bytes,
                    line.host.batch_peak_bytes + expected * bytes
                );
            }
        }
    }
}
