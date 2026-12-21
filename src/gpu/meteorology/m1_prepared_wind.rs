//! Observe prepared winds through the ordinary #270/#288 path for #294.

use super::*;
use crate::gpu::shared_height_w::WValidationControl;
use std::io::Write;

async fn observe_winds(report: &mut Value, support: &Value, out: &Path) {
    let (members, reference_heights) = admit_sources(report, frozen_original());
    let ctx = &GpuContext::new().await.unwrap();
    let adapter = GpuAdapterEvidence::from_context(ctx);
    assert_eq!(adapter.adapter_class, GpuAdapterClass::HardwareGpu);
    assert_eq!(adapter.backend, "vulkan");
    let snapshots = members.each_ref().map(|(snapshot, _)| snapshot);
    let views = members
        .each_ref()
        .map(|(_, geometry)| geometry.runtime_view().unwrap());
    let (_, uv, w) =
        prepare_shared_height(ctx, &snapshots, &views, &reference_heights, report).await;
    report["adapter"] = json!(adapter);
    for filter in [
        wgpu::ErrorFilter::Internal,
        wgpu::ErrorFilter::OutOfMemory,
        wgpu::ErrorFilter::Validation,
    ] {
        ctx.device.push_error_scope(filter);
    }
    let preparer = SharedHeightWPreparer::new(ctx).await.unwrap();
    let mut encoder = ctx
        .device
        .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
    let controls = w.each_ref().map(|wind| {
        [
            WValidationControl::Zero,
            WValidationControl::XOnly,
            WValidationControl::YOnly,
        ]
        .map(|control| {
            preparer
                .prepare_validation_control(ctx, wind.source(), control, &mut encoder)
                .unwrap()
        })
    });
    ctx.queue.submit(Some(encoder.finish()));
    for _ in 0..3 {
        assert!(ctx.device.pop_error_scope().await.is_none());
    }
    for (index, member) in CASES[..3].iter().enumerate() {
        let columns: Vec<[usize; 2]> =
            serde_json::from_value(support["members"][member]["bilinear_cells"].clone()).unwrap();
        let geometry = views[index].vertical_velocity().unwrap();
        let mut device_fields = Vec::new();
        for buffer in [uv[index].u(), uv[index].v(), w[index].w()] {
            device_fields.push(readback::<f32>(ctx, buffer, CELLS * LEVELS).await);
        }
        for control in &controls[index] {
            assert!(readback::<u32>(ctx, control.status(), CELLS)
                .await
                .into_iter()
                .all(|word| word == 2));
            device_fields.push(readback::<f32>(ctx, control.w(), CELLS * LEVELS).await);
        }
        let mut bytes = Vec::new();
        for &[x, y] in &columns {
            let cell = y * 65 + x;
            for field in &device_fields {
                for &value in field.iter().skip(cell).step_by(CELLS) {
                    bytes.extend(value.to_le_bytes());
                }
            }
            for &value in geometry.values_ms().iter().skip(cell).step_by(CELLS).rev() {
                bytes.extend(value.to_le_bytes());
            }
        }
        let mut file = fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(out.join(format!("{member}.candidate.f32")))
            .unwrap();
        file.write_all(&bytes).unwrap();
        report["members"][member] = json!({
            "source": uv[index].source_identity(), "w": w[index].source().identity(),
            "columns": columns, "raw_sha256": sha256_hex(&bytes),
            "production_column_status": 2, "control_column_status": 2,
        });
    }
}

/// Support bytes of the selected release plus its verified native-geometry evidence.
///
/// 11.1 uses the #293 handoff. 11.2 takes the #320 support and requires the #325
/// geometry comparison to be `EQUIVALENT` against exactly that support.
fn verified_support(frozen: &FrozenOriginal) -> Vec<u8> {
    let root = Path::new(env!("CARGO_MANIFEST_DIR"));
    let Some(reference_handoff) = frozen.handoff else {
        return historical_support(&root.join("fixtures/etex/m1-native-geometry-v1"));
    };
    let read = |path: &str| fs::read(root.join(path)).unwrap();
    let admitted = frozen
        .reference
        .admit_rebaseline(
            &read("fixtures/etex/m1-rebaseline-11.2-v1/handoff.json"),
            &read("fixtures/etex/m1-rebaseline-11.2-v1/run-manifest.json"),
            reference_handoff,
        )
        .unwrap();
    let comparison =
        read("fixtures/etex/m1-rebaseline-11.2-v1/comparison/native-geometry/comparison.json");
    let points = read("fixtures/etex/m1-rebaseline-11.2-v1/comparison/native-geometry/points.zip");
    for (name, bytes) in [
        ("comparison/native-geometry/comparison.json", &comparison),
        ("comparison/native-geometry/points.zip", &points),
    ] {
        admitted.require_artifact(name, bytes).unwrap();
    }
    let support = read("fixtures/etex/m1-reference-11.2-v1/geometry/support.json");
    let comparison = json_bytes(&comparison);
    assert_eq!(comparison["state"], "EQUIVALENT");
    assert_eq!(comparison["case_id"], frozen.reference.case_id());
    assert_eq!(
        comparison["paired"]["reference_handoff_sha256"],
        sha256_hex(reference_handoff)
    );
    require_hash(&support, &comparison["support_sha256"]).unwrap();
    support
}

fn historical_support(native_geometry: &Path) -> Vec<u8> {
    let handoff = json_bytes(&fs::read(native_geometry.join("handoff.json")).unwrap());
    for name in ["support.json", "comparison.json", "points.zip"] {
        require_hash(
            &fs::read(native_geometry.join(name)).unwrap(),
            &handoff["artifacts"][name],
        )
        .unwrap();
    }
    fs::read(native_geometry.join("support.json")).unwrap()
}

#[test]
fn test_m1_prepared_wind_support_admits_each_release() {
    for (frozen, other, case_id) in [
        (&FROZEN_11_1, &FROZEN_11_2, "M1-ERA5-DET-277"),
        (&FROZEN_11_2, &FROZEN_11_1, "M1-ERA5-DET-320"),
    ] {
        let support = verified_support(frozen);
        let admitted = m1_native_geometry::admit_support(frozen, &support).unwrap();
        assert_eq!(admitted["case_id"], case_id);
        assert!(m1_native_geometry::admit_support(other, &support).is_err());
    }
}

#[test]
#[ignore = "requires the archived ERA5 inputs and Vulkan hardware"]
fn test_m1_prepared_wind_observation() {
    let frozen = frozen_original();
    let support_bytes = verified_support(frozen);
    let support = m1_native_geometry::admit_support(frozen, &support_bytes).unwrap();
    let out = replay_dir("FLEXPART_294_CANDIDATE");
    let mut report = json!({
        "schema": "flexpart-gpu.m1-candidate-prepared-wind.v1",
        "support_sha256": sha256_hex(&support_bytes),
        "executable_sha256": sha256_hex(&fs::read(std::env::current_exe().unwrap()).unwrap()),
        "shader_sha256": shaders(),
    });
    pollster::block_on(observe_winds(&mut report, &support, &out));
    let file = fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(out.join("candidate.json"))
        .unwrap();
    serde_json::to_writer(file, &report).unwrap();
}
