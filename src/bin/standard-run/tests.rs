//! The complete program on a small dataset (#113 P7). Any adapter, with ecCodes.
//!
//! The dataset is the genuine analysis of #540 at three times, two of them relabelled, with genuine surface
//! fluxes of another time. It shows that the program works and what it refuses. It is no weather evidence.

use super::*;
use eccodes::{CodesFile, FallibleIterator, KeyWrite, ProductKind};
use flexpart_gpu::{simulation::weather::dataset_sha256, validation::mass_ledger::MassInventory};

const FIXTURES: &str = "fixtures/meteorology/prepared-flex-extract-v1";
const FLUX_MANIFEST: &str =
    "fixtures/meteorology/era5-dataset-v1/m1-scale-b-pbl-fluxes.dataset.json";
const WORKLOAD: &str = "fixtures/scale/standard-stage-b-625-v1/workload.json";
const STAMPS: [&str; 3] = ["1994102321", "1994102400", "1994102403"];
/// 1994-10-23 21 UTC.
const FIRST_EPOCH: i64 = 782_946_000;
const CADENCE: i64 = 10_800;
const STEPS: u64 = 24;
const PARTICLES: u64 = 1000;
/// Records of the block of surface fields, which follows the fluxes.
const SURFACE_RECORDS: usize = 5;
/// Columns west and rows north of the small grid in the flux fields of stage B.
const FLUX_OFFSET: [usize; 2] = [8, 28];
const FLUX_COLUMNS: usize = 121;

/// All messages of a file after `change`, each as a consistent GRIB message.
fn edited(bytes: Vec<u8>, mut change: impl FnMut(&mut eccodes::BufMessage)) -> Vec<Vec<u8>> {
    let mut file = CodesFile::new_from_memory(bytes, ProductKind::GRIB).expect("GRIB");
    let mut messages = file.ref_message_iter();
    let folder = tempfile::tempdir().expect("temporary directory");
    let path = folder.path().join("message.grib");
    let mut result = Vec::new();
    while let Some(message) = messages.next().expect("message") {
        let mut copy = message.try_clone().expect("copy");
        change(&mut copy);
        copy.write_to_file(&path, false).expect("write");
        result.push(fs::read(&path).expect("message"));
        // ecCodes overwrites an existing file without shortening it.
        fs::remove_file(&path).expect("message file");
    }
    result
}

fn set(message: &mut eccodes::BufMessage, key: &str, value: i64) {
    message.write_key_unchecked(key, value).expect(key);
}

/// `complete.grib` of one stamp: the genuine records at its time, with cropped fluxes if they are asked for.
fn analysis(stamp: &str, with_fluxes: bool) -> Vec<u8> {
    let date: i64 = stamp[..8].parse().expect("date");
    let time = stamp[8..].parse::<i64>().expect("hour") * 100;
    let read = |name: &str| fs::read(Path::new(FIXTURES).join(name)).expect("fixture");
    let mut messages = edited(read("1994102321.grib"), |message| {
        set(message, "dataDate", date);
        set(message, "dataTime", time);
    });
    if with_fluxes {
        let [nx, ny] = [65_usize, 41];
        let fluxes = edited(read("fluxes-1994102412.grib"), |message| {
            use eccodes::KeyRead;
            let values: Vec<f64> = message.read_key("values").expect("fluxes");
            let cropped: Vec<f64> = (0..ny)
                .flat_map(|row| {
                    let begin = (row + FLUX_OFFSET[1]) * FLUX_COLUMNS + FLUX_OFFSET[0];
                    values[begin..begin + nx].to_vec()
                })
                .collect();
            for (key, value) in [
                ("Ni", 65),
                ("Nj", 41),
                ("latitudeOfFirstGridPoint", 53_000),
                ("latitudeOfLastGridPoint", 43_000),
                ("longitudeOfFirstGridPoint", 352_000),
                ("longitudeOfLastGridPoint", 8_000),
                ("dataDate", date),
                ("dataTime", time),
            ] {
                set(message, key, value);
            }
            message
                .write_key_unchecked("values", cropped.as_slice())
                .expect("cropped fluxes");
        });
        let position = messages.len() - SURFACE_RECORDS;
        messages.splice(position..position, fluxes);
    }
    messages.concat()
}

/// A dataset folder as `prepare_era5_dataset.py` publishes it.
fn dataset(with_fluxes: bool) -> tempfile::TempDir {
    let folder = tempfile::tempdir().expect("dataset");
    let parse = |path: &Path| -> Value {
        serde_json::from_slice(&fs::read(path).expect("fixture")).expect("JSON")
    };
    let mut manifest = parse(Path::new(FLUX_MANIFEST));
    let genuine = parse(&Path::new(FIXTURES).join("1994102321.json"));
    for key in ["grid", "hybrid_a_interface_pa", "hybrid_b_interface"] {
        manifest[key] = genuine[key].clone();
    }
    if !with_fluxes {
        let preparation = manifest["preparation"].as_object_mut().expect("object");
        preparation.remove("surface_fluxes").expect("declaration");
        let manifest = manifest.as_object_mut().expect("object");
        manifest.remove("supplement").expect("supplement");
    }
    manifest["analyses"] = (0_i64..)
        .zip(STAMPS)
        .map(|(index, stamp)| {
            let member = folder.path().join("members").join(stamp);
            fs::create_dir_all(&member).expect("member folder");
            let bytes = analysis(stamp, with_fluxes);
            fs::write(member.join("complete.grib"), &bytes).expect("analysis");
            json!({"valid_time_epoch_seconds": FIRST_EPOCH + index * CADENCE,
                "sha256": sha256_hex(&bytes), "file": format!("members/{stamp}/complete.grib")})
        })
        .collect();
    manifest["dataset_sha256"] = json!(dataset_sha256(&manifest));
    fs::write(folder.path().join("dataset.json"), manifest.to_string()).expect("manifest");
    folder
}

fn registered() -> Value {
    serde_json::from_slice(&fs::read(WORKLOAD).expect("workload")).expect("workload")
}

/// The registered workload on the small dataset.
fn workload(dataset: &Path) -> Value {
    let manifest = fs::read(dataset.join("dataset.json")).expect("manifest");
    let manifest: Value = serde_json::from_slice(&manifest).expect("manifest");
    let mut workload = registered();
    let simulation = &mut workload["simulation"];
    for key in ["id", "dataset_sha256"] {
        simulation["dataset"][key] = manifest[key].clone();
    }
    simulation["start_utc"] = json!("1994-10-23T21:00:00Z");
    simulation["end_utc"] = json!("1994-10-24T03:00:00Z");
    simulation["particles"] = json!(PARTICLES);
    simulation["release"]["lon_deg"] = json!([-6.0, 6.0]);
    simulation["release"]["lat_deg"] = json!([45.0, 51.0]);
    // The test uses relabelled analyses, so the registered 500 m ceiling is not within their PBL.
    simulation["release"]["z_m_agl"] = json!([10.0, 10.0]);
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

    /// The error of a run that left no result.
    fn failure(&self) -> String {
        assert!(self.result.is_err(), "the run must fail");
        for name in ["receipt.json", "plan.json", "ledger.json", "particles.bin"] {
            assert!(!self.path(name).exists(), "{name}");
        }
        let failure = self.json("failure.json");
        assert_eq!(failure["state"], "FAILED");
        assert_eq!(failure["missing_physics"], missing_physics());
        failure["error"].as_str().expect("error").to_string()
    }
}

/// The class of the adapter that the environment selects, so that the tests run on each one.
fn present_adapter() -> Adapter {
    let ctx = pollster::block_on(GpuContext::new()).expect("required WGSL adapter");
    let evidence = GpuAdapterEvidence::from_context(&ctx);
    let found = [Adapter::HardwareVulkan, Adapter::Software]
        .into_iter()
        .find(|adapter| adapter.admits(&evidence));
    found.unwrap_or_else(|| panic!("neither hardware Vulkan nor software: {evidence:?}"))
}

fn start(dataset: &Path, workload: &Value, plan_only: bool, adapter: Adapter) -> Outcome {
    let folder = tempfile::tempdir().expect("output");
    let path = folder.path().join("workload.json");
    fs::write(&path, workload.to_string()).expect("workload");
    let result = pollster::block_on(execute(&Request {
        plan_only,
        workload: path,
        dataset: dataset.join("dataset.json"),
        folder: folder.path().join("run"),
        adapter,
    }));
    Outcome { folder, result }
}

/// One complete run on native files, its receipt, and the same particles from a second run.
#[test]
fn test_standard_run_completes_and_repeats_on_native_files() {
    let (dataset, adapter) = (dataset(true), present_adapter());
    let workload = workload(dataset.path());
    let planned = start(dataset.path(), &workload, true, adapter);
    planned.result.as_ref().expect("plan");
    let plan = planned.json("plan.json");
    assert_eq!(plan["state"], "PLANNED");
    let rows = plan["plan"]["resources"].as_array().expect("resources");
    for name in ["turbulence_queries", "turbulence_density_samples"] {
        assert!(rows.iter().any(|row| row["name"] == name), "{name}");
    }
    assert_eq!(plan["plan"]["cohort_count"], 1);
    assert!(!planned.path("receipt.json").exists());

    let runs = [(); 2].map(|()| start(dataset.path(), &workload, false, adapter));
    let receipts = runs.each_ref().map(|run| {
        run.result.as_ref().expect("complete run");
        assert!(!run.path("failure.json").exists());
        run.json("receipt.json")
    });
    let [receipt, repeated] = &receipts;
    println!(
        "STANDARD-RUN-113 {}",
        json!({"adapter": receipt["adapter"], "memory": receipt["memory"],
            "final_state": receipt["final_state"], "particles": receipt["particles.bin"]})
    );
    assert_eq!(receipt["state"], "COMPLETE");
    assert_eq!(receipt["plan"], plan["plan"], "the plan is the same");
    assert_eq!(receipt["steps"], STEPS);
    assert_eq!(receipt["weather"]["pbl_derivations"], STAMPS.len());
    assert_eq!(receipt["final_state"]["particles"], PARTICLES);
    assert_eq!(receipt["missing_physics"], missing_physics());
    let mean = json!({"part": "particle_above_the_boundary_layer_has_only_its_mean_displacement",
        "owner": "#643", "status": "differs"});
    let parts = receipt["missing_physics"]["parts"].as_array();
    assert!(parts.expect("list").contains(&mean), "the receipt says it");
    for name in ["particles.bin", "ledger.json"] {
        assert_eq!(receipt[name], repeated[name], "{name}");
        let bytes = fs::read(runs[0].path(name)).expect(name);
        assert_eq!(receipt[name]["sha256"], sha256_hex(&bytes), "{name}");
    }
    assert_eq!(
        fs::metadata(runs[0].path("particles.bin"))
            .expect("file")
            .len(),
        PARTICLES * PARTICLE_BYTES
    );

    // The random numbers belong to the declaration, so another key gives other particles.
    let mut other = workload.clone();
    other["simulation"]["physics"]["philox_key"] = json!([1, 2]);
    let other = start(dataset.path(), &other, false, adapter);
    other.result.as_ref().expect("complete run");
    let other = other.json("receipt.json");
    assert_ne!(other["particles.bin"], receipt["particles.bin"]);
}

/// Weather without fluxes, a foreign dataset, another adapter and too little memory end without a result.
#[test]
fn test_standard_run_refuses_incomplete_input() {
    let adapter = present_adapter();
    let (complete, without_fluxes) = (dataset(true), dataset(false));
    let declared = workload(without_fluxes.path());
    let error = start(without_fluxes.path(), &declared, false, adapter).failure();
    assert!(error.contains("no surface fluxes"), "{error}");

    let declared = workload(complete.path());
    let error = start(without_fluxes.path(), &declared, false, adapter).failure();
    assert!(error.contains("the workload declares dataset"), "{error}");

    let other = match adapter {
        Adapter::HardwareVulkan => Adapter::Software,
        Adapter::Software => Adapter::HardwareVulkan,
    };
    let error = start(complete.path(), &declared, false, other).failure();
    assert!(error.contains("required"), "{error}");

    let mut small = declared.clone();
    small["resources"]["gpu_budget_bytes"] = json!(600_001_000_u64);
    let error = start(complete.path(), &small, true, adapter).failure();
    assert!(!error.is_empty());

    // A folder with an earlier report stays as it is.
    let folder = tempfile::tempdir().expect("earlier run");
    let request = Request {
        plan_only: true,
        workload: PathBuf::new(),
        dataset: PathBuf::new(),
        folder: folder.path().to_path_buf(),
        adapter,
    };
    assert!(pollster::block_on(execute(&request)).is_err());
    assert_eq!(fs::read_dir(folder.path()).expect("folder").count(), 0);
}

/// Each declaration that the program does not support is refused when it is read.
#[test]
fn test_standard_run_workload_accepts_the_declared_physics_only() {
    let parse = |value: &Value| -> Result<Period> {
        serde_json::from_value::<Workload>(value.clone())?.period()
    };
    let period = parse(&registered()).expect("registered workload");
    assert_eq!(period.intervals(), STEPS);
    for (pointer, value) in [
        ("/schema", json!("flexpart-gpu.deterministic-workload.v1")),
        ("/id", json!("a b")),
        ("/simulation/dt_seconds", json!(0)),
        ("/simulation/dt_seconds", json!(7)),
        ("/simulation/end_utc", json!("1994-10-24T09:00:00Z")),
        ("/simulation/particles", json!(0)),
        ("/simulation/mass_kg", json!(-1.0)),
        ("/simulation/physics/model", json!("skewed_pbl_turbulence")),
        // The declaration of the runs before the density drift, for example of #113.
        ("/simulation/physics/density_drift", json!("none")),
        ("/simulation/physics/density_drift", json!(0.0)),
        (
            "/simulation/physics/x_displacement_scaling",
            json!("fixed_run_scale"),
        ),
        ("/simulation/physics/vertical_substeps", json!(0)),
        ("/simulation/physics/philox_key", json!([1])),
    ] {
        let mut changed = registered();
        *changed.pointer_mut(pointer).expect(pointer) = value;
        assert!(parse(&changed).is_err(), "{pointer}");
    }
    for object in ["/simulation", "/simulation/physics", "/resources"] {
        let mut changed = registered();
        changed.pointer_mut(object).expect(object)["convection"] = json!(true);
        assert!(parse(&changed).is_err(), "unknown key in {object}");
    }
    for key in ["density_drift", "x_displacement_scaling", "model"] {
        let mut changed = registered();
        let physics = changed.pointer_mut("/simulation/physics").expect("physics");
        physics.as_object_mut().expect("object").remove(key);
        assert!(parse(&changed).is_err(), "missing {key}");
    }
}

/// A state that the ledger or the domain contradicts gives no receipt.
#[test]
fn test_standard_run_state_check_refuses_wrong_particles() {
    let grid: HorizontalGrid = serde_json::from_value(json!({"nx": 11, "ny": 9, "xlon0_deg": 0.0,
        "ylat0_deg": 40.0, "dx_deg": 0.25, "dy_deg": 0.25, "longitude_domain": "minus180_to180"}))
    .expect("grid");
    let mut particle: Particle = bytemuck::Zeroable::zeroed();
    particle.cell_x = 3;
    particle.cell_y = 4;
    particle.pos_z = 100.0;
    particle.mass[0] = 0.5;
    particle.turb_w = 0.25;
    particle.flags = flexpart_gpu::particles::FLAG_ACTIVE;
    let balance = LedgerBalance {
        species: Vec::new(),
        total: MassInventory {
            injected_kg: 1.0,
            airborne_kg: 1.0,
            ..MassInventory::default()
        },
    };
    let check = |change: fn(&mut Particle)| {
        let mut particles = [particle; 2];
        change(&mut particles[1]);
        check_particles(&particles, &balance, 1000.0, &grid)
    };
    let state = check(|_| {}).expect("valid state");
    assert_eq!(state["active"], 2);
    let wrong: [fn(&mut Particle); 7] = [
        |p| p.pos_z = f32::NAN,
        |p| p.turb_u = f32::INFINITY,
        |p| p.pos_z = -1.0,
        |p| p.pos_z = 1001.0,
        |p| p.cell_x = 11,
        |p| p.mass[0] = 0.25,
        |p| p.flags = 0,
    ];
    for (index, change) in wrong.into_iter().enumerate() {
        assert!(check(change).is_err(), "case {index}");
    }
    let still = [Particle {
        turb_w: 0.0,
        ..particle
    }; 2];
    assert!(check_particles(&still, &balance, 1000.0, &grid).is_err());
}
