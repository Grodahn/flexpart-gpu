//! Capture the #30 values supplied to the same shared-height preparation as #288.

use super::*;

async fn observe_geometry(report: &mut Value, support: &Value) {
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
    for (index, member) in CASES[..3].iter().enumerate() {
        let view = views[index];
        let surface_pressure = snapshots[index]
            .fields
            .iter()
            .find(|field| field.id == FieldId::SurfacePressure)
            .unwrap();
        let columns: Vec<[usize; 2]> =
            serde_json::from_value(support["members"][member]["geometry_cells"].clone()).unwrap();
        let values = columns.into_iter().map(|[x, y]| {
            let centers = (0..LEVELS - 1).map(|k| {
                let point = view.level(x, y, k).unwrap();
                [point.pressure_pa, point.height_agl_m, point.height_asl_m]
            }).collect::<Vec<_>>();
            let interfaces = (0..LEVELS).map(|k| {
                let point = view.interface(x, y, k).unwrap();
                [point.pressure_pa, point.height_agl_m, point.height_asl_m]
            }).collect::<Vec<_>>();
            json!({"xy": [x, y], "surface_pressure_pa": surface_pressure.values[y * 65 + x],
                   "terrain_asl_m": view.terrain_asl_m(x, y).unwrap(), "centers": centers, "interfaces": interfaces})
        }).collect::<Vec<_>>();
        report["members"][member] = json!({
            "source": uv[index].source_identity(), "w": w[index].source().identity(), "columns": values
        });
    }
}

/// Preregistered support cells of the selected release, admitted by its receipts.
///
/// 11.1 keeps the #293 support v1 supplied by the caller. 11.2 requires exactly
/// the #320 support v2 that the reference handoff binds.
pub(super) fn admit_support(frozen: &FrozenOriginal, bytes: &[u8]) -> Result<Value, String> {
    let support = json_bytes(bytes);
    ensure(
        support["schema"]
            == frozen.reference.select(
                "flexpart-gpu.m1-native-geometry-support.v1",
                "flexpart-gpu.m1-native-geometry-support.v2",
            )
            && support["case_id"] == frozen.reference.case_id(),
        "support schema or case belongs to another release",
    )?;
    if frozen.reference == M1Reference::Target11_2 {
        ensure(
            support["reference_version"] == frozen.reference.version(),
            "support reference version",
        )?;
        frozen
            .reference
            .admit_run(frozen.case, frozen.manifest, frozen.handoff)
            .and_then(|run| run.require_output(("trace", ""), "geometry/support.json", bytes))
            .map_err(|error| error.to_string())?;
    }
    Ok(support)
}

#[test]
fn test_m1_native_geometry_support_is_bound_to_its_release() {
    let historical: &[u8] =
        include_bytes!("../../../fixtures/etex/m1-native-geometry-v1/support.json");
    let target: &[u8] =
        include_bytes!("../../../fixtures/etex/m1-reference-11.2-v1/geometry/support.json");
    for (frozen, bytes, case_id) in [
        (&FROZEN_11_1, historical, "M1-ERA5-DET-277"),
        (&FROZEN_11_2, target, "M1-ERA5-DET-320"),
    ] {
        assert_eq!(admit_support(frozen, bytes).unwrap()["case_id"], case_id);
    }
    assert!(admit_support(&FROZEN_11_1, target).is_err());
    assert!(admit_support(&FROZEN_11_2, historical).is_err());
    let mut changed = json_bytes(target);
    changed["members"]["1994102321"]["geometry_cells"][0] = json!([0, 0]);
    let changed = serde_json::to_vec(&changed).unwrap();
    assert!(admit_support(&FROZEN_11_2, &changed).is_err());
}

#[test]
#[ignore = "requires the archived ERA5 inputs and Vulkan hardware"]
fn test_m1_native_geometry_observation() {
    let support_bytes = fs::read(replay_dir("FLEXPART_293_SUPPORT")).unwrap();
    let support = admit_support(frozen_original(), &support_bytes).unwrap();
    let mut report = json!({
        "schema": "flexpart-gpu.m1-candidate-geometry-observation.v1",
        "support_sha256": sha256_hex(&support_bytes),
        "executable_sha256": sha256_hex(&fs::read(std::env::current_exe().unwrap()).unwrap()),
    });
    pollster::block_on(observe_geometry(&mut report, &support));
    let file = fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(replay_dir("FLEXPART_293_CANDIDATE"))
        .unwrap();
    serde_json::to_writer(file, &report).unwrap();
}
