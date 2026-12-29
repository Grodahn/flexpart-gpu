//! Declared simulations on a generic prepared dataset, on the production path (#612).
//!
//! The dataset is the one of `native_weather_tests`: a genuine analysis at three times, two of them
//! relabelled. The folder has no `preparation.json` and no `member.f32`. This compares ways through one
//! program and is no weather evidence.

use super::{
    dataset_run::{execute, Request, CANONICAL_BATCHES, INDEXED_ARM_618, WORKLOAD_SCHEMA},
    native_weather_tests::{stage, END_TEXT, STAMPS, START_TEXT, STEPS},
    *,
};
use std::{
    io::{BufRead, BufReader},
    process::{Command, Stdio},
};

const PARTICLES: u64 = 3000;
const INTERVALS: u64 = STEPS as u64;

/// A dataset folder as `prepare_era5_dataset.py` publishes it.
fn dataset() -> tempfile::TempDir {
    let folder = tempfile::tempdir().expect("dataset");
    stage(folder.path());
    for stamp in STAMPS {
        let member = folder.path().join("members").join(stamp);
        fs::remove_file(member.join("member.f32")).expect("bundle");
    }
    assert!(!folder.path().join("preparation.json").exists());
    folder
}

/// A box in the west of the domain, from which particles leave within the period.
fn workload(dataset: &Path) -> Value {
    let manifest = fs::read(dataset.join("dataset.json")).expect("manifest");
    let manifest: Value = serde_json::from_slice(&manifest).expect("manifest");
    let bytes = fs::read("fixtures/scale/deterministic-stage-b-spread-v1.json").expect("workload");
    let mut workload: Value = serde_json::from_slice(&bytes).expect("workload");
    assert_eq!(workload["schema"], WORKLOAD_SCHEMA);
    let simulation = &mut workload["simulation"];
    simulation["dataset"] =
        json!({"id": manifest["id"], "dataset_sha256": manifest["dataset_sha256"]});
    simulation["start_utc"] = json!(START_TEXT);
    simulation["end_utc"] = json!(END_TEXT);
    simulation["release"]["time_utc"] = json!(START_TEXT);
    simulation["particles"] = json!(PARTICLES);
    simulation["release"]["geometry"] = json!({"spread": {"lon_deg": [-7.9, 7.0],
        "lat_deg": [43.1, 52.5], "z_m_agl": [50.0, 9000.0], "sampling_seed": 3}});
    workload
}

struct Outcome {
    folder: tempfile::TempDir,
    result: Result<()>,
}

impl Outcome {
    fn path(&self, name: &str) -> PathBuf {
        self.folder.path().join("run").join(name)
    }

    fn json(&self, name: &str) -> Value {
        serde_json::from_slice(&fs::read(self.path(name)).expect(name)).expect(name)
    }

    fn receipt(&self) -> Value {
        if let Err(error) = &self.result {
            panic!("{error:#}");
        }
        assert!(!self.path("failure.json").exists());
        let receipt = self.json("receipt.json");
        assert_eq!(receipt["state"], "COMPLETE");
        receipt
    }

    /// The error of a run that left no result.
    fn failure(&self) -> String {
        assert!(self.result.is_err(), "the run must fail");
        for name in ["receipt.json", "plan.json", "ledger.json", "particles.bin"] {
            assert!(!self.path(name).exists(), "{name}");
        }
        let failure = self.json("failure.json");
        assert_eq!(failure["state"], "FAILED");
        failure["error"].as_str().expect("error").to_string()
    }
}

fn start(dataset: &Path, workload: &Value, plan_only: bool) -> Outcome {
    start_observed(dataset, workload, plan_only, false)
}

fn start_observed(
    dataset: &Path,
    workload: &Value,
    plan_only: bool,
    observe_allocator: bool,
) -> Outcome {
    let folder = tempfile::tempdir().expect("output");
    let path = folder.path().join("workload.json");
    fs::write(&path, workload.to_string()).expect("workload");
    let request = Request {
        plan_only,
        workload: path,
        dataset: dataset.join("dataset.json"),
        folder: folder.path().join("run"),
        geometry_workers: None,
        observe_allocator,
        hardware_only: false,
    };
    let result = pollster::block_on(execute(&request));
    Outcome { folder, result }
}

fn total(values: &Value) -> u64 {
    let values = values.as_array().expect("counts").iter();
    values.map(|value| value.as_u64().expect("count")).sum()
}

/// The ordinary driver, which knows neither cohorts nor workloads, on the same declaration.
fn ordinary_run(dataset: &Path) -> (String, Value) {
    pollster::block_on(async {
        let ctx = Arc::new(GpuContext::new().await.expect("required WGSL adapter"));
        let source = PreparedDatasetSource::open(&dataset.join("dataset.json")).expect("dataset");
        let grid = source.grid().clone();
        let geometry = BoxRelease {
            id: String::new(),
            lon_deg: [-7.9, 7.0],
            lat_deg: [43.1, 52.5],
            z_m_agl: [50.0, 9000.0],
            sampling_seed: 3,
        };
        let species = "fixtures/corpus/fortran/ADV-ANA-001/SPECIES/SPECIES_024";
        let inputs = RunDeclaration {
            workload_id: "ordinary",
            start: START_TEXT,
            end: END_TEXT,
            dt_seconds: 900,
            release_id: "DOMAIN-BOX",
            release_time: START_TEXT,
            geometry: &geometry.geometry(),
            count: usize::try_from(PARTICLES).expect("count"),
            mass_kg: 100_000.0,
            sync: false,
        }
        .inputs(
            &SpeciesConfig::from_file(Path::new(species)).expect("species"),
            GridDomain {
                xlon0: grid.xlon0_deg,
                ylat0: grid.ylat0_deg,
                dx: grid.dx_deg,
                dy: grid.dy_deg,
                nx: grid.nx,
                ny: grid.ny,
            },
        )
        .expect("inputs");
        let mut driver = ForwardTimeLoopDriver::new_on_context(
            Arc::clone(&ctx),
            inputs.config,
            &inputs.releases,
            &inputs.species,
            inputs.grid,
            usize::try_from(PARTICLES).expect("count"),
            ForwardTimeLoopMode::DeterministicAdvectionOnly,
        )
        .await
        .expect("driver");
        let epoch = |text| ReleaseTime::parse_utc(text).expect("time").unix_seconds();
        let (start, end) = (epoch(START_TEXT), epoch(END_TEXT));
        let stream = WeatherStream::new(ctx, source, start, end).await;
        let mut weather = stream.expect("stream");
        let forcing = ForwardStepForcing::default();
        let mut steps = Vec::new();
        while let Some(bracket) = weather.next_bracket().await.expect("bracket") {
            let second = bracket.analyses()[1].epoch();
            let mut slot = CanonicalMeteorologySlot::default();
            let canonical = bracket.canonical().expect("canonical bracket");
            let prepared = driver
                .prepare_canonical_meteorology(canonical, &mut slot)
                .expect("adoption");
            let resources = Arc::clone(prepared.resources());
            while driver.has_remaining_steps()
                && (second >= end || driver.current_time_seconds() < second)
            {
                let step = driver.run_timestep(resources.as_ref(), &forcing);
                step.await.expect("step");
                steps.push(driver.download_mass_ledger_step().await.expect("ledger"));
            }
        }
        driver.finalize().await.expect("confirmed run");
        driver.sync_particle_store().await.expect("particles");
        let particles = sha256_hex(&state_bytes(driver.particle_store().as_slice()));
        (particles, serde_json::to_value(steps).expect("ledger"))
    })
}

/// The ordinary driver, the automatic plan, a partition and every cache setting give the same final
/// particles and ledger. The ledger-only run gives the same ledger and no particle.
#[test]
fn test_dataset_run_equals_the_ordinary_driver_for_every_partition_and_cache() {
    let dataset = dataset();
    let (particles, steps) = ordinary_run(dataset.path());
    let partition = json!({"max_cohort_particles": 1300, "max_resident_cohorts": 1});
    let all = json!({"host_bytes": 60_000_000, "gpu_bytes": 20_000_000});
    let part = json!({"host_bytes": 17_000_000, "gpu_bytes": 20_000_000});
    let mut identities = Vec::new();
    for (partition, cache, output, batches, preparations) in [
        (&Value::Null, &Value::Null, "final_particles", 1, 3),
        (&partition, &Value::Null, "final_particles", 3, 9),
        (&partition, &part, "final_particles", 3, 7),
        (&partition, &all, "final_particles", 3, 3),
        (&partition, &all, "ledger_only", 3, 3),
        (&Value::Null, &Value::Null, "ledger_only", 1, 3),
    ] {
        let label = format!("{partition} {cache} {output}");
        let mut workload = workload(dataset.path());
        workload["resources"]["partition"] = partition.clone();
        workload["resources"]["weather_cache"] = cache.clone();
        workload["output"] = json!(output);
        let run = start(dataset.path(), &workload, false);
        let receipt = run.receipt();
        if output == "final_particles" {
            assert_eq!(receipt["final_particles"]["sha256"], particles, "{label}");
            let file = fs::read(run.path("particles.bin")).expect("particles");
            assert_eq!(sha256_hex(&file), particles, "{label}");
        } else {
            assert_eq!(receipt["final_particles"], Value::Null, "{label}");
            assert!(!run.path("particles.bin").exists(), "{label}");
        }
        assert_eq!(run.json("ledger.json")["steps"], steps, "{label}");
        let ledger = fs::read(run.path("ledger.json")).expect("ledger");
        assert_eq!(receipt["ledger"]["sha256"], sha256_hex(&ledger), "{label}");
        assert_eq!(receipt["ledger"]["boundaries"], INTERVALS + 1);

        let execution = &receipt["cohort_execution"];
        assert_eq!(execution["batches"], batches, "{label}");
        assert_eq!(execution["cohorts"], batches, "{label}");
        assert_eq!(execution["ledger_readbacks"], batches * (INTERVALS + 1));
        let weather = &receipt["weather"];
        assert_eq!(weather["preparations"], preparations, "{label}");
        let counts = &weather["cache"]["total"];
        assert_eq!(counts["misses"], preparations, "{label}");
        assert_eq!(counts["hits"], 3 * batches - preparations, "{label}");

        let population = &receipt["population"];
        let exits = total(&population["exits_by_interval"]);
        let active = total(&population["active_by_interval"]);
        assert!(exits > 0, "the regression needs exits");
        assert_eq!(population["final_active"], PARTICLES - exits);
        let work = &receipt["particle_steps"];
        assert_eq!(work["active"], active);
        assert_eq!(work["logical"], PARTICLES * INTERVALS);
        assert_eq!(work["dispatched"], PARTICLES * INTERVALS);
        assert!(active < PARTICLES * INTERVALS);
        for part in [
            "timing",
            "memory",
            "unmeasured",
            "adapter",
            "plan",
            "batches",
        ] {
            assert!(!receipt[part].is_null(), "{part}");
        }
        identities.push((
            receipt["workload"]["simulation_sha256"].clone(),
            receipt["ledger"]["sha256"].clone(),
        ));
    }
    assert!(identities.iter().all(|identity| *identity == identities[0]));
}

/// Raise the host reserve until the cohorts, the bracket and the lookahead leave `free` bytes. The
/// budget itself stays, because it also bounds what the whole test process may use.
fn leave_free(dataset: &Path, workload: &mut Value, free: i64) {
    let run = start(dataset, workload, true);
    run.result.as_ref().expect("plan");
    let plan = run.json("plan.json")["host_weather_plan"].clone();
    assert_eq!(plan["lookahead"]["decision"], "admitted");
    let bytes = |value: &Value| value.as_i64().expect("bytes");
    let base = bytes(&plan["planned_host_peak_bytes"]) - bytes(&plan["host_cache"]["host_bytes"]);
    let resources = &mut workload["resources"];
    let reserve = bytes(&resources["host_budget_bytes"]) - base - free;
    assert!(reserve >= bytes(&resources["host_reserve_bytes"]));
    resources["host_reserve_bytes"] = json!(reserve);
}

/// The counters of the run are those that its plan expected.
fn assert_counts_as_planned(receipt: &Value, label: &str) {
    let plan = &receipt["host_weather_plan"];
    let ahead = &plan["lookahead"];
    if ahead["host_bytes"] == 0 {
        assert!(receipt.get("weather_lookahead").is_none(), "{label}");
    } else {
        let state = &receipt["weather_lookahead"]["statistics"];
        assert_eq!(state["started"], ahead["expected_analyses"], "{label}");
        assert_eq!(state["taken"], ahead["expected_analyses"], "{label}");
    }
    let cache = &plan["host_cache"];
    if cache["host_bytes"] == 0 {
        assert!(receipt.get("weather_host_cache").is_none(), "{label}");
        let batches = receipt["batches"].as_array().expect("batches");
        assert!(batches
            .iter()
            .all(|batch| batch.get("weather_host_cache").is_none()));
    } else {
        let state = &receipt["weather_host_cache"]["statistics"];
        let total = &state["total"];
        assert_eq!(state["host_budget_bytes"], cache["host_bytes"], "{label}");
        assert_eq!(state["peak_bytes"], cache["host_bytes"], "{label}");
        assert_eq!(total["admitted"], cache["entries"], "{label}");
        assert_eq!(total["hits"], cache["expected_hits"], "{label}");
        let prepared = &plan["expected_host_preparations"];
        assert_eq!(&total["misses"], prepared, "{label}");
    }
}

/// The host budget alone decides on the lookahead (#573) and the host cache (#662). Every decision
/// gives the particles and the ledger of the ordinary driver, which has neither of them.
#[test]
fn test_dataset_run_equals_the_ordinary_driver_for_every_host_budget() {
    let dataset = dataset();
    let (particles, steps) = ordinary_run(dataset.path());
    let sequential = json!({"max_cohort_particles": 1300, "max_resident_cohorts": 1});
    let probe = start(dataset.path(), &workload(dataset.path()), true);
    let analysis = &probe.json("plan.json")["host_weather_plan"]["analysis_host_bytes"];
    let analysis = analysis.as_i64().expect("bytes");
    for (partition, free, lookahead, cache, entries, workers) in [
        (&sequential, 3 * analysis, "admitted", "admitted", 3, 1),
        (
            &sequential,
            3 * analysis - 1,
            "admitted",
            "admitted_in_part",
            2,
            3,
        ),
        (&sequential, analysis, "admitted", "admitted_in_part", 1, 3),
        (&sequential, analysis - 1, "admitted", "host_budget", 0, 3),
        (&sequential, 0, "admitted", "host_budget", 0, 3),
        (&sequential, -1, "host_budget", "host_budget", 0, 0),
        (&sequential, -analysis, "host_budget", "host_budget", 0, 0),
        (&Value::Null, 9 * analysis, "admitted", "single_batch", 0, 1),
        (&Value::Null, -analysis, "host_budget", "single_batch", 0, 0),
    ] {
        let label = format!("{partition}, {free} bytes free");
        let mut workload = workload(dataset.path());
        workload["resources"]["partition"] = partition.clone();
        workload["output"] = json!("final_particles");
        leave_free(dataset.path(), &mut workload, free);
        let run = start(dataset.path(), &workload, false);
        let receipt = run.receipt();
        assert_eq!(receipt["final_particles"]["sha256"], particles, "{label}");
        assert_eq!(run.json("ledger.json")["steps"], steps, "{label}");

        let plan = &receipt["host_weather_plan"];
        assert_eq!(plan["lookahead"]["decision"], lookahead, "{label}");
        assert_eq!(plan["lookahead"]["expected_analyses"], workers, "{label}");
        assert_eq!(plan["host_cache"]["decision"], cache, "{label}");
        assert_eq!(plan["host_cache"]["entries"], entries, "{label}");
        let peak = &receipt["plan"]["host"]["batch_peak_bytes"];
        assert_eq!(&plan["planned_host_peak_bytes"], peak, "{label}");
        assert_counts_as_planned(&receipt, &label);
        let batches = if partition.is_null() { 1 } else { 3 };
        assert_eq!(receipt["weather"]["preparations"], 3 * batches, "{label}");
        let records = receipt["weather"]["records"].as_array().expect("records");
        let hits = records.iter().filter(|r| r["from_host_cache"] == true);
        assert_eq!(hits.count(), 2 * entries, "{label}");
    }

    // One byte below the synchronous run nothing is admitted, and nothing runs.
    let mut refused = workload(dataset.path());
    refused["resources"]["partition"] = sequential;
    leave_free(dataset.path(), &mut refused, -analysis - 1);
    let refused = start(dataset.path(), &refused, false);
    let error = refused.failure();
    assert!(error.contains("the budgets admit cohorts of"), "{error}");
    assert_eq!(refused.json("failure.json")["stage"], "plan");
}

/// An analysis that fails on the worker ends the run. The plan stays as it was: no part of the run is
/// repeated without the lookahead or the cache.
#[test]
fn test_dataset_run_with_a_damaged_coming_analysis_fails_without_a_retry() {
    let dataset = dataset();
    let last = dataset.path().join("members").join(STAMPS[2]);
    fs::write(last.join("complete.grib"), b"not a GRIB file").expect("damaged file");
    let mut workload = workload(dataset.path());
    workload["resources"]["partition"] =
        json!({"max_cohort_particles": 1300, "max_resident_cohorts": 1});
    let failed = start(dataset.path(), &workload, false);
    assert!(failed.failure().contains("SHA-256"));
    let failure = failed.json("failure.json");
    assert_eq!(failure["stage"], "simulation");
    assert_eq!(failure["prepared_brackets"], 1);
    let plan = &failure["host_weather_plan"];
    assert_eq!(plan["lookahead"]["decision"], "admitted");
    assert_eq!(plan["host_cache"]["decision"], "admitted");
}

/// Everything of the preparations that does not measure time or say who did the host part.
fn preparations(receipt: &Value) -> Vec<Value> {
    let records = receipt["weather"]["records"].as_array().expect("records");
    let names = ["epoch_s", "snapshot_sha256", "native_motion_sha256"];
    let identity = |record: &Value| json!(names.map(|name| record[name].clone()));
    records.iter().map(identity).collect()
}

/// Both runs have the same particles, ledger, population and device preparations.
fn assert_equal_results(found: &Outcome, expected: &Outcome, label: &str) {
    for file in ["particles.bin", "ledger.json"] {
        let bytes = [found, expected].map(|run| fs::read(run.path(file)).expect(file));
        assert!(bytes[0] == bytes[1], "{label}: {file}");
    }
    let [found, expected] = [found, expected].map(Outcome::receipt);
    for part in ["population", "cohort_execution"] {
        assert_eq!(found[part], expected[part], "{label}: {part}");
    }
    assert_eq!(found["plan"]["gpu"], expected["plan"]["gpu"], "{label}");
    assert_eq!(preparations(&found), preparations(&expected), "{label}");
    let name = "simulation_sha256";
    assert_eq!(found["workload"][name], expected["workload"][name]);
}

/// The canonical workload with three batches on the complete stage B data and on whatever adapter the
/// environment selects, beside its synchronous plan. It proves equality and counters, never a time.
#[test]
#[ignore = "complete stage B dataset, needs FLEXPART_GPU_662_DATASET (its folder) and an adapter"]
fn test_dataset_run_canonical_batches_equal_the_synchronous_plan_on_stage_b() {
    let dataset = PathBuf::from(std::env::var("FLEXPART_GPU_662_DATASET").expect("dataset"));
    let workload = fs::read(CANONICAL_BATCHES).expect(CANONICAL_BATCHES);
    let mut workload: Value = serde_json::from_slice(&workload).expect(CANONICAL_BATCHES);
    let admitted = start(&dataset, &workload, false);
    leave_free(&dataset, &mut workload, -59_511_672);
    let synchronous = start(&dataset, &workload, false);
    for (run, entries, workers) in [(&admitted, 9, 7), (&synchronous, 0, 0)] {
        let receipt = run.receipt();
        println!(
            "STAGE-B-WEATHER-PLAN {}",
            json!({"adapter": receipt["adapter"]["name"], "plan": receipt["host_weather_plan"],
                "particles": receipt["final_particles"]["sha256"],
                "ledger": receipt["ledger"]["sha256"], "memory": receipt["memory"]})
        );
        let plan = &receipt["host_weather_plan"];
        assert_eq!(plan["host_cache"]["entries"], entries);
        assert_eq!(plan["lookahead"]["expected_analyses"], workers);
        assert_counts_as_planned(&receipt, "stage B");
        assert_eq!(receipt["cohort_execution"]["batches"], 3);
        assert_eq!(receipt["weather"]["preparations"], 27);
    }
    assert_equal_results(&admitted, &synchronous, "stage B");
}

/// The phase-aware plan gives the files of the conservative one, for a release at the start and one in
/// the last bracket, with every cache and with and without the lookahead (#663). Its receipt names the
/// option.
#[test]
fn test_dataset_run_with_phase_aware_plan_equals_the_conservative_plan() {
    let dataset = dataset();
    // Bytes that the partition leaves to the host cache: all, none, or not even the lookahead.
    let (all, synchronous) = (60_000_000, -1);
    let device_cache = |host_bytes: u64| json!({"host_bytes": host_bytes, "gpu_bytes": 20_000_000});
    let options = [
        (Value::Null, synchronous),
        (Value::Null, 0),
        (Value::Null, all),
        (device_cache(60_000_000), 0),
        (device_cache(17_000_000), all),
    ];
    for release in [START_TEXT, "19941024003000"] {
        let run = |(cache, free): &(Value, i64), phase_aware: bool| {
            let mut workload = workload(dataset.path());
            workload["simulation"]["release"]["time_utc"] = json!(release);
            workload["output"] = json!("final_particles");
            let resources = &mut workload["resources"];
            resources["partition"] =
                json!({"max_cohort_particles": 1300, "max_resident_cohorts": 1});
            resources["weather_cache"] = cache.clone();
            if phase_aware {
                resources["preparation_between_steps"] = json!(true);
            }
            leave_free(dataset.path(), &mut workload, *free);
            start(dataset.path(), &workload, false)
        };
        let conservative = run(&options[0], false);
        for options in &options {
            let phased = run(options, true);
            assert_equal_phases(&phased, &conservative, &format!("{release} {options:?}"));
        }
    }
}

/// Equal results of two plans whose device budgets differ. The caches of a run are its own.
fn assert_equal_phases(phased: &Outcome, conservative: &Outcome, label: &str) {
    for file in ["particles.bin", "ledger.json"] {
        let bytes = [phased, conservative].map(|run| fs::read(run.path(file)).expect(file));
        assert!(bytes[0] == bytes[1], "{label}: {file}");
    }
    let [phased, conservative] = [phased, conservative].map(Outcome::receipt);
    for part in ["population", "cohort_execution"] {
        assert_eq!(phased[part], conservative[part], "{label}: {part}");
    }
    let option = "preparation_between_steps";
    assert_eq!(phased["workload"]["resources"][option], true, "{label}");
    assert_eq!(phased["plan"]["meteorology"][option], true, "{label}");
    assert!(conservative["workload"]["resources"].get(option).is_none());
    assert!(conservative["plan"]["meteorology"].get(option).is_none());
}

/// Several resident cohorts in two batches, with the conservative and with the phase-aware plan.
#[test]
fn test_dataset_run_with_phase_aware_plan_keeps_resident_cohorts() {
    let dataset = dataset();
    let runs = [false, true].map(|phase_aware| {
        let mut workload = workload(dataset.path());
        workload["simulation"]["particles"] = json!(180_000);
        workload["output"] = json!("final_particles");
        let resources = &mut workload["resources"];
        resources["partition"] = json!({"max_cohort_particles": 70_000, "max_resident_cohorts": 2});
        resources["preparation_between_steps"] = json!(phase_aware);
        start(dataset.path(), &workload, false)
    });
    assert_equal_phases(&runs[1], &runs[0], "resident cohorts");
    let receipt = runs[1].receipt();
    assert_counts_as_planned(&receipt, "resident cohorts");
    assert_eq!(receipt["host_weather_plan"]["host_cache"]["entries"], 3);
    let execution = &receipt["cohort_execution"];
    assert_eq!(
        (&execution["cohorts"], &execution["batches"]),
        (&json!(3), &json!(2))
    );
}

/// The observed run has the results of the plain one and names the allocator peak of every phase (#663).
/// The transients that the plan lists for a phase are inside of its peak, so none was missed.
#[test]
fn test_dataset_run_with_allocator_observation_shows_the_transients_of_each_phase() {
    let dataset = dataset();
    let runs = [false, true].map(|observe| {
        let mut workload = workload(dataset.path());
        workload["simulation"]["particles"] = json!(180_000);
        // In the last bracket, so that steps with all analyses surround the release.
        workload["simulation"]["release"]["time_utc"] = json!("19941024003000");
        workload["output"] = json!("final_particles");
        let resources = &mut workload["resources"];
        resources["partition"] = json!({"max_cohort_particles": 70_000, "max_resident_cohorts": 2});
        resources["preparation_between_steps"] = json!(true);
        start_observed(dataset.path(), &workload, false, observe)
    });
    for file in ["particles.bin", "ledger.json"] {
        let bytes = runs
            .each_ref()
            .map(|run| fs::read(run.path(file)).expect(file));
        assert!(bytes[0] == bytes[1], "{file}");
    }
    let [plain, observed] = runs.map(|run| run.receipt());
    let key = "device_allocator_by_phase";
    let batches = |receipt: &Value| receipt["batches"].as_array().expect("batches").clone();
    assert!(batches(&plain).iter().all(|batch| batch.get(key).is_none()));
    assert!(plain["unmeasured"].get("undisturbed_times").is_none());
    assert!(observed["unmeasured"].get("undisturbed_times").is_some());
    assert_eq!(preparations(&observed), preparations(&plain));

    let planned = |lifetime: &str, cohorts: u64| -> u64 {
        let resources = observed["plan"]["resources"].as_array().expect("resources");
        let bytes = |r: &Value| {
            let owners = if r["owner"] == "cohort" { cohorts } else { 1 };
            let count = |name: &str| r[name].as_u64().expect("count");
            owners * count("buffers") * count("bytes_per_buffer")
        };
        let on_device = |r: &&Value| r["lifetime"] == lifetime && r["place"] != "host";
        resources.iter().filter(on_device).map(bytes).sum()
    };
    let run = &observed["memory"]["device_allocator_peak"];
    let batches = batches(&observed);
    println!(
        "ALLOCATOR-663: {run} {:?}",
        batches.iter().map(|b| &b[key]).collect::<Vec<_>>()
    );
    assert_eq!(batches.len(), 2);
    for batch in &batches {
        let peak = |phase: &str, value: &str| batch[key][phase][value].as_u64().expect("peak");
        for phase in [
            "cohort_allocation",
            "first_preparation",
            "release",
            "transport",
            "later_preparations",
            "confirmation",
        ] {
            assert!(peak(phase, "samples") > 0, "{phase}");
            let [used, reserved] = ["allocated_bytes", "reserved_bytes"].map(|v| peak(phase, v));
            assert!(
                0 < used && used <= reserved,
                "{phase}: {used} of {reserved}"
            );
            assert!(used <= run["allocated_bytes"].as_u64().expect("peak"));
            assert!(reserved <= run["reserved_bytes"].as_u64().expect("peak"));
        }
        // The plan counts full cohorts. Only the first batch has them.
        if batch["cohorts"].as_array().expect("cohorts").len() == 2 {
            let above = peak("release", "allocated_bytes") - peak("transport", "allocated_bytes");
            assert!(
                above >= planned("release", 2),
                "{above} above the other steps"
            );
        }
        let uploads = planned("preparation", 1);
        assert!(peak("first_preparation", "allocated_bytes") > uploads);
        assert!(peak("later_preparations", "allocated_bytes") > uploads);
    }
}

/// Both workloads of the hardware check of #663 on the complete stage B data and on whatever adapter
/// the environment selects. It proves equality and the partition, no memory of a graphics card.
#[test]
#[ignore = "complete stage B dataset, needs FLEXPART_GPU_662_DATASET (its folder) and an adapter"]
fn test_dataset_run_arms_of_663_are_equal_on_stage_b() {
    let dataset = PathBuf::from(std::env::var("FLEXPART_GPU_662_DATASET").expect("dataset"));
    let runs = ["conservative", "phase-aware"].map(|arm| {
        let path = format!("fixtures/scale/deterministic-stage-b-spread-663-{arm}-v1.json");
        let workload = serde_json::from_slice(&fs::read(path).expect(arm)).expect(arm);
        let run = start(&dataset, &workload, false);
        let receipt = run.receipt();
        println!(
            "STAGE-B-663 {arm}: {}",
            json!({"adapter": receipt["adapter"]["name"], "batches": receipt["cohort_execution"]["batches"],
                "particles": receipt["final_particles"]["sha256"], "ledger": receipt["ledger"]["sha256"],
                "memory": receipt["memory"]})
        );
        run
    });
    for file in ["particles.bin", "ledger.json"] {
        let bytes = runs
            .each_ref()
            .map(|run| fs::read(run.path(file)).expect(file));
        assert!(bytes[0] == bytes[1], "{file}");
    }
}

/// Both arms of the hardware comparison of #618 on the complete stage B data, and the order in the
/// three batches of the canonical workload, whose plan admits host cache and lookahead, with the
/// conservative and with the phase-aware plan. It runs on whatever adapter the environment selects and
/// proves equality, never a time.
#[test]
#[ignore = "complete stage B dataset, needs FLEXPART_GPU_618_DATASET (its folder) and an adapter"]
fn test_dataset_run_arms_of_618_are_equal_on_stage_b() {
    let dataset = PathBuf::from(std::env::var("FLEXPART_GPU_618_DATASET").expect("dataset"));
    let read =
        |path: &str| -> Value { serde_json::from_slice(&fs::read(path).expect(path)).expect(path) };
    let batched = |phase_aware: bool| {
        let mut workload = read(CANONICAL_BATCHES);
        workload["resources"]["transport_order"] = json!("cell_index");
        workload["resources"]["preparation_between_steps"] = json!(phase_aware);
        workload
    };
    let arms = [
        read("fixtures/scale/deterministic-stage-b-spread-v1.json"),
        read(INDEXED_ARM_618),
        batched(false),
        batched(true),
    ];
    let runs = arms.map(|workload| {
        let run = start(&dataset, &workload, false);
        let receipt = run.receipt();
        println!(
            "STAGE-B-618 {}: {}",
            workload["resources"],
            json!({"adapter": receipt["adapter"], "executable": receipt["executable_sha256"],
                "simulation": receipt["workload"]["simulation_sha256"],
                "batches": receipt["cohort_execution"]["batches"],
                "particles": receipt["final_particles"]["sha256"],
                "ledger": receipt["ledger"], "population": receipt["population"],
                "planned": receipt["plan"]["gpu"], "memory": receipt["memory"]})
        );
        run
    });
    for file in ["particles.bin", "ledger.json"] {
        let bytes = runs
            .each_ref()
            .map(|run| fs::read(run.path(file)).expect(file));
        assert!(bytes.iter().all(|other| *other == bytes[0]), "{file}");
    }
    let [direct, indexed, combined @ ..] = runs.map(|run| run.receipt());
    for receipt in combined.iter().chain([&indexed]) {
        assert_eq!(receipt["population"], direct["population"]);
        let name = "simulation_sha256";
        assert_eq!(receipt["workload"][name], direct["workload"][name]);
    }
    assert_eq!(indexed["cohort_execution"], direct["cohort_execution"]);
    assert_eq!(preparations(&indexed), preparations(&direct));
    for (receipt, phase_aware) in combined.iter().zip([false, true]) {
        assert_eq!(receipt["cohort_execution"]["batches"], 3, "{phase_aware}");
        assert_eq!(receipt["host_weather_plan"]["host_cache"]["entries"], 9);
        assert_counts_as_planned(receipt, "all options");
        let option = receipt["plan"]["meteorology"].get("preparation_between_steps");
        assert_eq!(option.is_some(), phase_aware);
    }
}

/// `plan` checks the complete declaration and reads no weather.
#[test]
fn test_dataset_run_plan_reads_no_weather() {
    let dataset = dataset();
    let damaged = dataset.path().join("members/1994102321/complete.grib");
    fs::write(damaged, b"not a GRIB file").expect("damaged file");
    let mut workload = workload(dataset.path());
    workload["output"] = json!("ledger_only");
    let planned = start(dataset.path(), &workload, true);
    planned.result.as_ref().expect("plan");
    assert!(!planned.path("receipt.json").exists());
    let plan = planned.json("plan.json");
    assert_eq!(plan["state"], "PLANNED");
    assert_eq!(plan["plan"]["logical_particles"], PARTICLES);
    assert_eq!(plan["dataset"]["analyses_per_pass"], 3);
    assert_eq!(plan["host_weather_plan"]["analyses_per_pass"], 3);

    let failed = start(dataset.path(), &workload, false);
    assert!(failed.failure().contains("SHA-256"));
    let failure = failed.json("failure.json");
    assert_eq!(failure["stage"], "simulation");
    assert_eq!(failure["prepared_brackets"], 0);
    assert_eq!(failure["workload"]["resources"], workload["resources"]);
    for name in [
        "dataset",
        "executable_sha256",
        "adapter",
        "plan",
        "host_memory_before_run",
    ] {
        assert!(!failure[name].is_null(), "{name}");
    }
}

/// A second run cannot replace the result of an earlier one, or leave a failure beside it.
#[test]
fn test_dataset_run_keeps_the_folder_of_an_earlier_run() {
    let folder = tempfile::tempdir().expect("output");
    let receipt = folder.path().join("receipt.json");
    fs::write(&receipt, b"earlier").expect("receipt");
    let request = Request {
        plan_only: false,
        workload: PathBuf::from("absent"),
        dataset: PathBuf::from("absent"),
        folder: folder.path().to_path_buf(),
        geometry_workers: None,
        observe_allocator: false,
        hardware_only: false,
    };
    assert!(pollster::block_on(execute(&request)).is_err());
    assert_eq!(fs::read(&receipt).expect("receipt"), b"earlier");
    assert_eq!(fs::read_dir(folder.path()).expect("folder").count(), 1);
}

const KILLED_FOLDER: &str = "DATASET_RUN_KILLED_FOLDER";

/// A process that is ended from outside cannot report. It must not look like a result or a failure.
#[test]
fn test_dataset_run_killed_process_leaves_no_report() {
    let folder = tempfile::tempdir().expect("output");
    let child = "dataset_run_tests::run_until_killed";
    let mut process = Command::new(std::env::current_exe().expect("test program"))
        .args(["--exact", child, "--ignored", "--nocapture"])
        .env(KILLED_FOLDER, folder.path())
        // The killed child cannot remove its dataset. The parent does it with the folder.
        .envs(["TMPDIR", "TMP", "TEMP"].map(|name| (name, folder.path())))
        .stdout(Stdio::null())
        .stderr(Stdio::piped())
        .spawn()
        .expect("child process");
    let mut log = BufReader::new(process.stderr.take().expect("log")).lines();
    let started = log.any(|line| line.expect("line").starts_with("bracket 1 of"));
    process.kill().expect("the run was still going on");
    let status = process.wait().expect("exit status");
    assert!(started, "the transport did not start");
    assert!(!status.success());
    let run = folder.path().join("run");
    assert!(run.is_dir());
    for name in ["receipt.json", "failure.json", "plan.json", "ledger.json"] {
        assert!(!run.join(name).exists(), "{name}");
    }
}

/// The child of the test above. Steps of 10 s make the run much longer than the time to end it.
#[test]
#[ignore = "child process of test_dataset_run_killed_process_leaves_no_report"]
fn run_until_killed() {
    let folder = PathBuf::from(std::env::var_os(KILLED_FOLDER).expect("started by the parent"));
    let dataset = dataset();
    let mut declaration = workload(dataset.path());
    declaration["simulation"]["dt_seconds"] = json!(10);
    declaration["output"] = json!("ledger_only");
    let path = folder.join("workload.json");
    fs::write(&path, declaration.to_string()).expect("workload");
    let request = Request {
        plan_only: false,
        workload: path,
        dataset: dataset.path().join("dataset.json"),
        folder: folder.join("run"),
        geometry_workers: None,
        observe_allocator: false,
        hardware_only: false,
    };
    pollster::block_on(execute(&request)).expect("run");
}

/// Every declaration that does not fit the dataset, the physics or the budgets has no result.
#[test]
fn test_dataset_run_refuses_what_it_cannot_run() {
    let dataset = dataset();
    let neutral = "fixtures/corpus/fortran/ADV-ANA-001/SPECIES/SPECIES_024";
    let cases: [(&str, Value, &str); 9] = [
        (
            "/simulation/dataset/dataset_sha256",
            json!("0".repeat(64)),
            "the workload declares dataset",
        ),
        (
            "/simulation/dataset/id",
            json!("other"),
            "the workload declares dataset",
        ),
        (
            "/simulation/end_utc",
            json!("19941024060000"),
            "do not cover the run",
        ),
        ("/simulation/dt_seconds", json!(7200), "at a time step"),
        (
            "/simulation/physics",
            json!("turbulence"),
            "unknown variant",
        ),
        (
            "/simulation/species/sha256",
            json!("0".repeat(64)),
            "species file differs",
        ),
        (
            "/simulation/release/geometry",
            json!({"point": {"lon_deg": 60.0, "lat_deg": 48.0, "z_m_agl": 100.0}}),
            "inside the grid",
        ),
        (
            "/resources/gpu_budget_bytes",
            json!(620_000_000),
            "no cohort fits",
        ),
        (
            "/resources/host_budget_bytes",
            json!(u64::MAX / 2),
            "exceeds the physical memory",
        ),
    ];
    for (pointer, value, expected) in cases {
        let mut changed = workload(dataset.path());
        *changed.pointer_mut(pointer).expect(pointer) = value;
        let error = start(dataset.path(), &changed, false).failure();
        assert!(error.contains(expected), "{pointer}: {error}");
    }

    // The budgets decide on both options. A workload that still selects one is refused.
    for name in ["weather_lookahead", "weather_host_cache"] {
        for value in [Value::Null, json!({"host_bytes": 60_000_000})] {
            let mut changed = workload(dataset.path());
            changed["resources"][name] = value;
            let error = start(dataset.path(), &changed, false).failure();
            assert!(error.contains("unknown field"), "{name}: {error}");
        }
    }

    // This small dataset is not stage B.
    let mut changed = workload(dataset.path());
    changed["resources"]["transport_order"] = json!("cell_index");
    let error = start(dataset.path(), &changed, false).failure();
    assert!(error.contains("only the stage B grid"), "{error}");

    // The same species with a density would settle.
    let settling = dataset.path().join("SPECIES_SETTLING");
    let text = fs::read_to_string(neutral).expect("species");
    let text = text
        .replace("PDENSITY=-0.9E+9", "PDENSITY=2000.0")
        .replace("PDIA=0.0", "PDIA=1.0E-5")
        .replace("PDSIGMA=0.0", "PDSIGMA=1.5");
    fs::write(&settling, &text).expect("species");
    let mut changed = workload(dataset.path());
    changed["simulation"]["species"] =
        json!({"file": settling, "sha256": sha256_hex(text.as_bytes())});
    let error = start(dataset.path(), &changed, false).failure();
    assert!(
        error.contains("ettling") || error.contains("species"),
        "{error}"
    );
}
