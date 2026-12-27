//! #625: device density and gradient against the 11.2 originals. The samples are in `density_sampling.rs`.
//!
//! The rules are in `device-registration.json`, committed before the first device value.
#[path = "support/gpu_context.rs"]
mod gpu_context;
#[path = "support/density_gradient.rs"]
mod original;
#[path = "support/density_sampling.rs"]
mod sampling;

use flexpart_gpu::gpu::evidence::GpuEvidenceSchema;
use flexpart_gpu::gpu::{
    compare_finite_values, shared_height::*, shared_height_density::*, vertical::sha256_hex,
    ComparisonPolicy, GpuAdapterEvidence, GpuCalculationEvidence, GpuCalculationPath,
    GpuCandidateEvidence, GpuContext, GpuExecutionEvidence, GpuExecutionStatus,
    PinnedOracleEvidence,
};
use flexpart_gpu::meteorology::{
    vertical::{reconstruct_vertical_geometry, VerticalTransformResult},
    FieldId, Snapshot,
};
use flexpart_gpu::reference::routine_report;
use original::{load, Case, Node, CASES};
use serde_json::{json, Value};
use std::sync::Arc;

struct Rule {
    density: f64,
    own: f64,
}

impl Rule {
    fn registered() -> Self {
        let text = std::fs::read(original::path("device-registration.json")).unwrap();
        let criteria = serde_json::from_slice::<Value>(&text).unwrap()["criteria"].take();
        Self {
            density: criteria["density"]["relative"].as_f64().unwrap(),
            own: criteria["gradient"]["own_relative"].as_f64().unwrap(),
        }
    }

    /// Used share of the allowed density difference.
    fn density_share(&self, actual: f32, expected: f32) -> f64 {
        let [actual, expected] = [actual, expected].map(f64::from);
        (actual - expected).abs() / (self.density * expected)
    }

    /// Used share of the allowed gradient difference. `ends` are the rows of the difference quotient.
    fn gradient_share(&self, actual: f32, expected: f32, ends: [&Node; 2]) -> f64 {
        let allowed = self.gradient_allowed(expected, ends);
        (f64::from(actual) - f64::from(expected)).abs() / allowed
    }

    fn gradient_allowed(&self, expected: f32, ends: [&Node; 2]) -> f64 {
        let [low, high] = ends.map(|row| (f64::from(row[0]), f64::from(row[3])));
        self.density * (low.1 + high.1) / (high.0 - low.0) + self.own * f64::from(expected).abs()
    }
}

/// Rows below and above that the original uses for the gradient of `level`; `None` if not stored.
fn quotient_ends(case: &Case, [memory, column, level]: [usize; 3]) -> Option<[&Node; 2]> {
    let centre = level.min(case.levels - 2);
    let row = |k| case.nodes.get(&(memory, column, k));
    Some([row(centre.max(1) - 1)?, row(centre + 1)?])
}

struct Prepared {
    members: Vec<PreparedSharedHeightDensity>,
}

/// Both analyses of a case against one run target, in one submission.
fn prepare(
    ctx: &GpuContext,
    winds: &SharedHeightPreparer,
    densities: &SharedHeightDensityPreparer,
    snapshots: &[Snapshot; 2],
) -> Prepared {
    let geometry = snapshots
        .each_ref()
        .map(|s| reconstruct_vertical_geometry(s).unwrap());
    let sources = [0, 1].map(|m| {
        SharedHeightSource::upload(ctx, &snapshots[m], geometry[m].runtime_view().unwrap()).unwrap()
    });
    let mut encoder = ctx.device.create_command_encoder(&Default::default());
    let mode = SharedHeightInitialization::RegionalMother;
    let target = winds
        .initialize(ctx, &sources[0], mode, &mut encoder)
        .unwrap();
    let members = (0..2)
        .map(|m| {
            let uv = winds
                .prepare(ctx, &sources[m], &target, &mut encoder)
                .unwrap();
            let view = geometry[m].runtime_view().unwrap();
            let source =
                SharedHeightDensitySource::upload(ctx, &snapshots[m], view, Arc::new(uv)).unwrap();
            densities.prepare(ctx, &source, &mut encoder).unwrap()
        })
        .collect();
    ctx.submit(encoder.finish()).unwrap();
    Prepared { members }
}

/// The rules contain no height error, because both sides use the same heights.
#[test]
fn test_column_heights_equal_the_original_words() {
    for name in CASES {
        let case = load(name);
        let geometry = [0, 1].map(|m| reconstruct_vertical_geometry(&case.snapshots[m]).unwrap());
        for (&(memory, column, level), node) in &case.nodes {
            let height = if level == 0 {
                0.0
            } else {
                let view = geometry[memory].runtime_view().unwrap();
                view.level_heights_agl_m(case.levels - 1 - level).unwrap()[column]
            };
            assert_eq!(
                height.to_bits(),
                node[1].to_bits(),
                "{name} analysis {memory} column {column} level {level}"
            );
        }
    }
}

#[test]
fn test_device_density_and_gradient_match_every_original_row() {
    let ctx = gpu_context::open().expect("required device execution cannot skip");
    let winds = pollster::block_on(SharedHeightPreparer::new(&ctx)).unwrap();
    let densities = pollster::block_on(SharedHeightDensityPreparer::new(&ctx)).unwrap();
    let rule = Rule::registered();
    let scope = ctx.device.push_error_scope(wgpu::ErrorFilter::Validation);
    let (mut expected, mut actual) = (Vec::new(), Vec::new());
    let (mut report, mut inputs, mut failures) = (Vec::new(), Vec::new(), Vec::new());
    for name in CASES {
        let case = load(name);
        let columns = case.nx * case.ny;
        let prepared = prepare(&ctx, &winds, &densities, &case.snapshots);
        let mut worst = [0.0_f64; 2];
        let mut gradients = 0;
        for (memory, member) in prepared.members.iter().enumerate() {
            let status = pollster::block_on(member.read_status(&ctx)).unwrap();
            assert_eq!(status, vec![2; columns], "{name}");
            let heights = pollster::block_on(member.uv().target().read_heights(&ctx)).unwrap();
            let [density, gradient] = pollster::block_on(member.read_fields(&ctx)).unwrap();
            assert_eq!([density.len(), gradient.len()], [columns * case.levels; 2]);
            assert!(density.iter().all(|rho| rho.is_finite() && *rho > 0.0));
            for (&(_, column, level), node) in case.nodes.range((memory, 0, 0)..(memory + 1, 0, 0))
            {
                let index = level * columns + column;
                assert_eq!(
                    heights[level].to_bits(),
                    node[0].to_bits(),
                    "{name} common height"
                );
                let mut share = [rule.density_share(density[index], node[3]), 0.0];
                if let Some(ends) = quotient_ends(&case, [memory, column, level]) {
                    share[1] = rule.gradient_share(gradient[index], node[4], ends);
                    gradients += 1;
                }
                if !share.iter().all(|value| *value <= 1.0) {
                    failures.push(format!("{name} {memory}/{column}/{level}: {share:?}"));
                }
                worst = [worst[0].max(share[0]), worst[1].max(share[1])];
                expected.push(f64::from(node[3]));
                actual.push(f64::from(density[index]));
            }
            inputs.push(json!(member.metadata()));
        }
        println!(
            "DENSITY-625 {name}: densities={} gradients={gradients} worst_share={worst:.3?}",
            case.nodes.len()
        );
        report.push(
            json!({"case": name, "densities": case.nodes.len(), "gradients": gradients,
            "largest_share_of_the_rule": {"density": worst[0], "gradient": worst[1]}}),
        );
    }
    assert!(pollster::block_on(scope.pop()).is_none());
    let evidence = GpuCalculationEvidence {
        schema: GpuEvidenceSchema::default(),
        case_id: "AIR-DENSITY-GRADIENT-625".into(),
        candidate: GpuCandidateEvidence {
            implementation_id: DENSITY_ALGORITHM_ID.into(),
            revision: original::revision(),
            shader_sha256: sha256_hex(DENSITY_SHADER.as_bytes()),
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
            implementation_id: format!("{} verttransform_ecmwf", routine_report::RELEASE_LABEL),
            revision: routine_report::pinned_commit(),
            executable_sha256: original::executable_digest(),
            output_sha256: sha256_hex(&original::output_bytes()),
        }),
        comparison: compare_finite_values(
            &expected,
            &actual,
            ComparisonPolicy::new(0.0, rule.density).unwrap(),
        )
        .unwrap(),
    };
    let directory = std::path::Path::new("target/ci-gate/density-gradient-gpu");
    std::fs::create_dir_all(directory).unwrap();
    std::fs::write(
        directory.join("comparison.json"),
        serde_json::to_vec_pretty(
            &json!({"scope": "isolated producer; no consumer, no sampling",
            "gpu_evidence": evidence, "cases": report, "failures": failures}),
        )
        .unwrap(),
    )
    .unwrap();
    println!(
        "DENSITY-625 adapter={} software={}",
        ctx.device_name(),
        ctx.is_software_adapter()
    );
    assert!(
        failures.is_empty(),
        "{} rows: {:#?}",
        failures.len(),
        &failures[..failures.len().min(10)]
    );
    evidence.require_paired_pass().unwrap();
}

/// The registered rules must reject the wrong formulations. This uses original values only.
#[test]
fn test_registered_rules_reject_wrong_formulations() {
    let rule = Rule::registered();
    let [dry, moist, relief] = ["dry", "moist", "relief"].map(load);
    // Both cases have the same temperature and pressure.
    for (key, node) in &moist.nodes {
        let share = rule.density_share(dry.nodes[key][2], node[2]);
        assert!(share > 1.0 || node[2] < 0.5, "{key:?}: {share}");
    }
    let mut rejected = 0;
    for (&(memory, column, level), node) in &relief.nodes {
        if level == 0 || level == relief.levels - 1 {
            continue;
        }
        let row = |k| &relief.nodes[&(memory, column, k)];
        let (low, high) = (row(level - 1), row(level + 1));
        let native = (high[2] - low[2]) / (high[1] - low[1]);
        rejected += u32::from(rule.gradient_share(native, node[4], [low, high]) > 1.0);
    }
    assert!(rejected > 0);
    let ends = quotient_ends(&dry, [0, 0, 1]).unwrap();
    let node = &dry.nodes[&(0, 0, 1)];
    let generic = 1e-5 * f64::from(ends[0][3] + ends[1][3]) / f64::from(ends[1][0] - ends[0][0]);
    assert!(f64::from(node[4] * 0.004).abs() < generic);
    assert!(rule.gradient_share(node[4] * 1.004, node[4], ends) > 1.0);
}

struct Member {
    snapshot: Snapshot,
    geometry: VerticalTransformResult,
    uv: Arc<PreparedSharedHeightUv>,
}

fn member(ctx: &GpuContext, snapshot: Snapshot) -> Member {
    let geometry = reconstruct_vertical_geometry(&snapshot).unwrap();
    let winds = pollster::block_on(SharedHeightPreparer::new(ctx)).unwrap();
    let source =
        SharedHeightSource::upload(ctx, &snapshot, geometry.runtime_view().unwrap()).unwrap();
    let mut encoder = ctx.device.create_command_encoder(&Default::default());
    let mode = SharedHeightInitialization::RegionalMother;
    let target = winds.initialize(ctx, &source, mode, &mut encoder).unwrap();
    let uv = Arc::new(winds.prepare(ctx, &source, &target, &mut encoder).unwrap());
    ctx.submit(encoder.finish()).unwrap();
    Member {
        snapshot,
        geometry,
        uv,
    }
}

impl Member {
    fn upload(
        &self,
        ctx: &GpuContext,
        snapshot: &Snapshot,
    ) -> Result<SharedHeightDensitySource, String> {
        let view = self.geometry.runtime_view().unwrap();
        SharedHeightDensitySource::upload(ctx, snapshot, view, Arc::clone(&self.uv))
            .map_err(|error| error.to_string())
    }
}

#[test]
fn test_foreign_or_missing_input_is_rejected() {
    let ctx = gpu_context::open().unwrap();
    let [first, second] = load("moist").snapshots;
    let member = member(&ctx, first);
    assert!(member.upload(&ctx, &member.snapshot).is_ok());

    let error = member.upload(&ctx, &second).err().unwrap();
    assert!(error.contains("differs from the U/V"), "{error}");
    for id in [FieldId::SpecificHumidity, FieldId::Dewpoint2m] {
        let mut incomplete = member.snapshot.clone();
        incomplete.fields.retain(|field| field.id != id);
        assert!(member.upload(&ctx, &incomplete).is_err(), "{id:?}");
    }
    let mut changed = member.snapshot.clone();
    let humidity = changed
        .fields
        .iter_mut()
        .find(|f| f.id == FieldId::SpecificHumidity);
    humidity.unwrap().values[0] += 1e-4;
    assert!(member.upload(&ctx, &changed).is_err());

    let other = gpu_context::open().unwrap();
    assert!(member.upload(&other, &member.snapshot).is_err());
    let source = member.upload(&ctx, &member.snapshot).unwrap();
    let foreign = pollster::block_on(SharedHeightDensityPreparer::new(&other)).unwrap();
    let mut encoder = other.device.create_command_encoder(&Default::default());
    assert!(foreign.prepare(&other, &source, &mut encoder).is_err());
}

/// Status 0 before execution and status 3 without a valid target can never look complete.
#[test]
fn test_status_shows_execution_and_a_failed_target() {
    let ctx = gpu_context::open().unwrap();
    let densities = pollster::block_on(SharedHeightDensityPreparer::new(&ctx)).unwrap();
    let mut snapshot = load("moist").snapshots[0].clone();
    let valid = member(&ctx, snapshot.clone());
    // Without a column above 100000 Pa the run has no target.
    let pressure = snapshot
        .fields
        .iter_mut()
        .find(|f| f.id == FieldId::SurfacePressure);
    for value in &mut pressure.unwrap().values {
        *value -= 5000.0;
    }
    let failed = member(&ctx, snapshot);
    for (member, submit, expected) in [(&valid, false, 0), (&valid, true, 2), (&failed, true, 3)] {
        let source = member.upload(&ctx, &member.snapshot).unwrap();
        let mut encoder = ctx.device.create_command_encoder(&Default::default());
        let prepared = densities.prepare(&ctx, &source, &mut encoder).unwrap();
        if submit {
            ctx.submit(encoder.finish()).unwrap();
        }
        let status = pollster::block_on(prepared.read_status(&ctx)).unwrap();
        assert_eq!(status, [expected; 4]);
    }
}
