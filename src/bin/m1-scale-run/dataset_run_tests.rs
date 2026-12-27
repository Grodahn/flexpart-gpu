//! Declared simulations on a generic prepared dataset, on the production path (#612).
//!
//! The dataset is the one of `native_weather_tests`: a genuine analysis at three times, two of them
//! relabelled. The folder has no `preparation.json` and no `member.f32`. This compares ways through one
//! program and is no weather evidence.

use super::{
    dataset_run::{execute, Request, WORKLOAD_SCHEMA},
    native_weather_tests::{stage, END_TEXT, STAMPS, START_TEXT, STEPS},
    *,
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
    let folder = tempfile::tempdir().expect("output");
    let path = folder.path().join("workload.json");
    fs::write(&path, workload.to_string()).expect("workload");
    let request = Request {
        plan_only,
        workload: path,
        dataset: dataset.join("dataset.json"),
        folder: folder.path().join("run"),
        geometry_workers: None,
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

/// A lookahead gives the files of the synchronous run, and its receipt says what overlapped (#573).
#[test]
fn test_dataset_run_with_lookahead_equals_the_synchronous_run() {
    let dataset = dataset();
    let run = |lookahead: Value, partition: &Value| {
        let mut workload = workload(dataset.path());
        workload["resources"]["partition"] = partition.clone();
        workload["resources"]["weather_lookahead"] = lookahead;
        workload["output"] = json!("final_particles");
        start(dataset.path(), &workload, false)
    };
    let partition = json!({"max_cohort_particles": 1300, "max_resident_cohorts": 1});
    for (partition, batches) in [(&Value::Null, 1), (&partition, 3)] {
        let synchronous = run(Value::Null, partition);
        let expected = synchronous.receipt();
        assert!(expected.get("weather_lookahead").is_none());
        let ahead = run(json!({"host_bytes": 60_000_000}), partition);
        let receipt = ahead.receipt();
        for file in ["particles.bin", "ledger.json"] {
            let bytes = [&synchronous, &ahead].map(|run| fs::read(run.path(file)).expect(file));
            assert!(bytes[0] == bytes[1], "{file}");
        }
        for part in ["plan", "population", "cohort_execution"] {
            assert_eq!(receipt[part], expected[part], "{part}");
        }
        let name = "simulation_sha256";
        assert_eq!(receipt["workload"][name], expected["workload"][name]);
        let identities = |receipt: &Value| -> Vec<Value> {
            let records = receipt["weather"]["records"].as_array().expect("records");
            let names = ["epoch_s", "snapshot_sha256", "native_motion_sha256"];
            let identity = |record: &Value| json!(names.map(|name| record[name].clone()));
            records.iter().map(identity).collect()
        };
        assert_eq!(identities(&receipt), identities(&expected));
        let state = &receipt["weather_lookahead"]["statistics"];
        assert_eq!(state["started"], batches);
        assert_eq!(state["taken"], batches);
        assert!(receipt["weather_lookahead"]["worker_ms"].as_f64() > Some(0.0));
    }
    let refused = run(json!({"host_bytes": 1}), &Value::Null);
    assert!(refused.failure().contains("the lookahead needs"));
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

    let failed = start(dataset.path(), &workload, false);
    assert!(failed.failure().contains("SHA-256"));
    assert_eq!(failed.json("failure.json")["stage"], "simulation");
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
