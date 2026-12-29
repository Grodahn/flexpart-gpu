//! #651: the tropopause producer on real ERA5 columns against the 11.2 originals.
//!
//! The isolated preparation from a canonical snapshot, and the same through the weather stream of a run.
//! There is no consumer. The rules are in `device-registration.json`, committed before the first device
//! value. The kernel tests are in `src/gpu/tropopause_tests.rs`.
#[path = "support/gpu_context.rs"]
mod gpu_context;
#[path = "support/tropopause.rs"]
mod original;
#[path = "support/tropopause_stream.rs"]
mod stream;

use flexpart_gpu::gpu::evidence::GpuEvidenceSchema;
use flexpart_gpu::gpu::{
    compare_finite_values, shared_height::*, shared_height_density::*, tropopause::*,
    vertical::sha256_hex, ComparisonPolicy, GpuAdapterEvidence, GpuCalculationEvidence,
    GpuCalculationPath, GpuCandidateEvidence, GpuContext, GpuExecutionEvidence, GpuExecutionStatus,
    PinnedOracleEvidence,
};
use flexpart_gpu::meteorology::{vertical::reconstruct_vertical_geometry, Snapshot};
use flexpart_gpu::reference::routine_report;
use original::Group;
use serde_json::{json, Value};
use std::sync::Arc;

const INTERFACES: &str = "fixtures/meteorology/era5-dataset-v1/m1-scale-b.dataset.json";

fn read_json(path: &std::path::Path) -> Value {
    serde_json::from_slice(&std::fs::read(path).unwrap()).unwrap()
}

/// The 138 hybrid interfaces of the ERA5 levels, top to bottom. Their means must be the stored levels.
fn interfaces(group: &Group) -> [Vec<f32>; 2] {
    let dataset = read_json(std::path::Path::new(INTERFACES));
    let half = ["hybrid_a_interface_pa", "hybrid_b_interface"]
        .map(|key| serde_json::from_value::<Vec<f32>>(dataset[key].clone()).unwrap());
    for (half, centres) in half.iter().zip([&group.a, &group.b]) {
        let means: Vec<u32> = half
            .windows(2)
            .rev()
            .map(|pair| (0.5 * (pair[0] + pair[1])).to_bits())
            .collect();
        let stored: Vec<u32> = centres.iter().map(|value| value.to_bits()).collect();
        assert_eq!(means, stored, "{}: level coefficients", group.name);
    }
    half
}

/// The columns as a canonical snapshot without wind. A single column is repeated to 2 x 2 cells.
fn snapshot(group: &Group) -> Snapshot {
    let [a, b] = interfaces(group);
    let cells: Vec<usize> = match group.columns.len() {
        1 => vec![0; 4],
        count => (0..count).collect(),
    };
    let [nx, ny] = if cells.len() == 4 {
        [2, 2]
    } else {
        [group.nx, group.ny]
    };
    let layers = group.a.len();
    let mut base = read_json(std::path::Path::new(
        "fixtures/vertical/synthetic-column-v1.json",
    ));
    let grid = &mut base["horizontal_grid"];
    grid["nx"] = json!(nx);
    grid["ny"] = json!(ny);
    grid["ylat0_deg"] = json!(group.south_latitude);
    grid["dy_deg"] = json!(group.latitude_step);
    let pressure: Vec<f32> = a.iter().zip(&b).map(|(a, b)| a + b * 100_000.0).collect();
    let coordinate = &mut base["vertical_coordinate"];
    coordinate["level_values"] = json!(pressure
        .windows(2)
        .map(|pair| 0.5 * (pair[0] + pair[1]))
        .collect::<Vec<_>>());
    coordinate["interface_values"] = json!(pressure);
    coordinate["hybrid_a_interface_pa"] = json!(a);
    coordinate["hybrid_b_interface"] = json!(b);
    let templates = base["fields"].as_array().unwrap().clone();
    let columns = || cells.iter().map(|cell| &group.columns[*cell]);
    let surface = |lane: usize| -> Vec<f32> { columns().map(|c| c.surface[lane]).collect() };
    let levels = || (0..layers).rev();
    let temperature: Vec<f32> = levels()
        .flat_map(|k| columns().map(move |c| c.temperature[k]))
        .collect();
    let humidity: Vec<f32> = levels()
        .flat_map(|k| columns().map(move |c| c.humidity[k]))
        .collect();
    let flat = vec![0.0_f32; cells.len()];
    let calm = vec![0.0_f32; cells.len() * layers];
    let [speed, east, north] = [
        "meter_per_second",
        "positive_eastward",
        "positive_northward",
    ];
    let fields = [
        ("surface_pressure", "pascal", "non_negative", surface(0)),
        ("temperature2m", "kelvin", "signed_scalar", surface(1)),
        ("dewpoint2m", "kelvin", "signed_scalar", surface(2)),
        ("temperature", "kelvin", "signed_scalar", temperature),
        (
            "specific_humidity",
            "kilogram_per_kilogram",
            "non_negative",
            humidity,
        ),
        ("orography", "meter", "signed_scalar", flat.clone()),
        ("wind_u", speed, east, calm.clone()),
        ("wind_v", speed, north, calm),
        ("wind_u10m", speed, east, flat.clone()),
        ("wind_v10m", speed, north, flat),
    ]
    .map(|(id, unit, sign, values)| {
        let volume = values.len() > cells.len();
        let mut field = templates[usize::from(volume)].clone();
        field["id"] = json!(id);
        field["unit"] = json!(unit);
        field["sign"] = json!(sign);
        field["shape"] = if volume {
            json!([nx, ny, layers])
        } else {
            json!([nx, ny])
        };
        field["values"] = json!(values);
        if id == "orography" {
            field["time"]["kind"] = json!("static");
        }
        field
    });
    base["fields"] = json!(fields);
    serde_json::from_value(base).unwrap()
}

/// Upload the native columns of a snapshot, as the preparation of one analysis does.
fn upload(ctx: &GpuContext, snapshot: &Snapshot) -> SharedHeightDensitySource {
    let geometry = reconstruct_vertical_geometry(snapshot).unwrap();
    let view = geometry.runtime_view().unwrap();
    let winds = pollster::block_on(SharedHeightPreparer::new(ctx)).unwrap();
    let source = SharedHeightSource::upload(ctx, snapshot, view).unwrap();
    let mut encoder = ctx.device.create_command_encoder(&Default::default());
    let mode = SharedHeightInitialization::RegionalMother;
    let target = winds.initialize(ctx, &source, mode, &mut encoder).unwrap();
    let uv = winds.prepare(ctx, &source, &target, &mut encoder).unwrap();
    ctx.submit(encoder.finish()).unwrap();
    SharedHeightDensitySource::upload(ctx, snapshot, view, Arc::new(uv)).unwrap()
}

#[test]
fn test_real_columns_have_the_tropopause_of_the_original() {
    let ctx = gpu_context::open().expect("required device execution cannot skip");
    let preparer = TropopausePreparer::new(&ctx).unwrap();
    let scope = ctx.device.push_error_scope(wgpu::ErrorFilter::Validation);
    let (mut expected, mut actual, mut inputs) = (Vec::new(), Vec::new(), Vec::new());
    let mut different = Vec::new();
    for group in original::load("real-columns.txt") {
        let source = upload(&ctx, &snapshot(&group));
        let mut encoder = ctx.device.create_command_encoder(&Default::default());
        let prepared = preparer.prepare(&ctx, &source, &mut encoder).unwrap();
        ctx.submit(encoder.finish()).unwrap();
        assert_eq!(pollster::block_on(prepared.confirm(&ctx)).unwrap(), 0);
        let heights = pollster::block_on(prepared.read_heights(&ctx)).unwrap();
        for (index, column) in group.columns.iter().enumerate() {
            let height = column.tropopause.unwrap();
            if heights[index].to_bits() != height.to_bits() {
                different.push(format!(
                    "{} {index}: {} {height}",
                    group.name, heights[index]
                ));
            }
            expected.push(f64::from(height));
            actual.push(f64::from(heights[index]));
        }
        // Content only. The complete metadata also name the device context of this process.
        let metadata = prepared.metadata();
        let source = metadata.prepared_uv.source;
        inputs.push(json!([
            source.snapshot_sha256,
            source.geometry_identity,
            source.input_sha256,
            metadata.source.thermodynamics_sha256,
        ]));
    }
    assert!(pollster::block_on(scope.pop()).is_none());
    assert_eq!(expected.len(), 117);
    let receipt = read_json(&original::path("oracle.json"));
    let output = std::fs::read(original::path("output.txt")).unwrap();
    let evidence = GpuCalculationEvidence {
        schema: GpuEvidenceSchema::default(),
        case_id: "TROPOPAUSE-HEIGHT-651".into(),
        candidate: GpuCandidateEvidence {
            implementation_id: TROPOPAUSE_ALGORITHM_ID.into(),
            revision: revision(),
            shader_sha256: sha256_hex(TROPOPAUSE_SHADER.as_bytes()),
            input_sha256: sha256_hex(&serde_json::to_vec(&inputs).unwrap()),
        },
        execution: GpuExecutionEvidence {
            status: GpuExecutionStatus::Passed,
            calculation_path: GpuCalculationPath::WgslDevice,
            adapter: Some(GpuAdapterEvidence::from_context(&ctx)),
            failure: None,
            skip_reason: None,
        },
        oracle: Some(PinnedOracleEvidence {
            implementation_id: format!("{} calcpar", routine_report::RELEASE_LABEL),
            revision: routine_report::pinned_commit(),
            executable_sha256: receipt["view"]["build"]["oracle_executable_sha256"]
                .as_str()
                .unwrap()
                .into(),
            output_sha256: sha256_hex(&output),
        }),
        comparison: compare_finite_values(
            &expected,
            &actual,
            ComparisonPolicy::new(0.0, 0.0).unwrap(),
        )
        .unwrap(),
    };
    let directory = std::path::Path::new("target/ci-gate/tropopause-651");
    std::fs::create_dir_all(directory).unwrap();
    let report = json!({"scope": "isolated preparation; no weather stream, no consumer",
        "columns": expected.len(), "gpu_evidence": evidence, "different": different});
    std::fs::write(
        directory.join("device.json"),
        serde_json::to_vec_pretty(&report).unwrap(),
    )
    .unwrap();
    println!(
        "TROPOPAUSE-651 columns={} different={} adapter={} software={}",
        expected.len(),
        different.len(),
        ctx.device_name(),
        ctx.is_software_adapter()
    );
    assert!(different.is_empty(), "{different:#?}");
    evidence.require_paired_pass().unwrap();
}

fn revision() -> String {
    std::env::var("FLEXPART_GPU_CANDIDATE_REVISION").unwrap_or_else(|_| {
        let git = std::process::Command::new("git")
            .args(["rev-parse", "HEAD"])
            .output()
            .unwrap();
        String::from_utf8(git.stdout).unwrap().trim().into()
    })
}

#[test]
fn test_foreign_device_released_columns_and_missing_execution_fail() {
    let ctx = gpu_context::open().unwrap();
    let group = &original::load("real-columns.txt")[0];
    let source = upload(&ctx, &snapshot(group));
    let preparer = TropopausePreparer::new(&ctx).unwrap();
    let mut encoder = ctx.device.create_command_encoder(&Default::default());

    let other = gpu_context::open().unwrap();
    let foreign = TropopausePreparer::new(&other).unwrap();
    assert!(foreign.prepare(&other, &source, &mut encoder).is_err());

    // The density preparation shares the upload. Its release ends every later preparation.
    let densities = pollster::block_on(SharedHeightDensityPreparer::new(&ctx)).unwrap();
    let density = densities.prepare(&ctx, &source, &mut encoder).unwrap();
    let first = preparer.prepare(&ctx, &source, &mut encoder).unwrap();
    let unsubmitted = pollster::block_on(first.confirm(&ctx));
    assert!(unsubmitted.is_err());
    let status = pollster::block_on(first.read_status(&ctx)).unwrap();
    assert_eq!(status, vec![0; group.columns.len()]);
    ctx.submit(encoder.finish()).unwrap();
    assert_eq!(pollster::block_on(first.confirm(&ctx)).unwrap(), 0);
    pollster::block_on(density.release_native_uploads(&ctx)).unwrap();
    let mut encoder = ctx.device.create_command_encoder(&Default::default());
    assert!(preparer.prepare(&ctx, &source, &mut encoder).is_err());
}
