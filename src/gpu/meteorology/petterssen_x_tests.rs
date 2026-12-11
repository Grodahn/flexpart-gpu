//! Fixed-wind replay of the four independent #284 regional X steps.

use super::{json, GridDomain};
use crate::gpu::vertical::sha256_hex;
use serde::Deserialize;
use serde_json::Value;

const REVISION: &str = "c70586c2b7f5258850705325881c61f557ea9bd8";
const TOLERANCE: f64 = 3e-6;
const DT: i64 = 900;

const GRID: GridDomain = GridDomain {
    xlon0: -8.,
    ylat0: 43.,
    dx: 0.25,
    dy: 0.25,
    nx: 65,
    ny: 41,
};

const TRACE: &[u8] = include_bytes!("../../../fixtures/etex/m1-wind-decision-v1/frozen-trace.txt");
const TRACE_MANIFEST: &[u8] =
    include_bytes!("../../../fixtures/etex/m1-wind-decision-v1/run-manifest.json");
const CASE: &[u8] = include_bytes!("../../../fixtures/corpus/cases/M1-ERA5-DET-277.json");
const ORACLE_MANIFEST: &[u8] =
    include_bytes!("../../../fixtures/etex/m1-petterssen-x-v1/run-manifest.json");
const OBSERVATIONS: &[u8] =
    include_bytes!("../../../fixtures/etex/m1-petterssen-x-v1/update-xy.txt");
const OBSERVATION_PROVENANCE: &[u8] =
    include_bytes!("../../../fixtures/etex/m1-petterssen-x-v1/observation-provenance.json");
const OBSERVATIONS_SHA256: &str =
    "3cb969ee7feda5247076268e621fa4cdc1353c0ea086ac91404ee3b847af81ee";

#[derive(Clone, Copy, Deserialize)]
struct Position {
    xlon: f64,
    ylat: f64,
    z: f64,
}

#[derive(Clone, Deserialize, serde::Serialize)]
struct OriginalCall {
    stage: String,
    itime: i64,
    ipart: u32,
    dt_s: i64,
    x_before: f64,
    x_after: f64,
    y_before: f64,
    latitude_operand_radians: f32,
    xchange_m: f32,
    dxconst: f32,
    cosfact: f32,
}

struct FrozenStep {
    current: Position,
    predictor: Position,
    final_position: Position,
    winds: [f32; 6],
}

fn require_hash(bytes: &[u8], expected: &str) -> Result<(), &'static str> {
    (sha256_hex(bytes) == expected)
        .then_some(())
        .ok_or("input SHA-256 mismatch")
}

fn verified_trace() -> Vec<FrozenStep> {
    for manifest in [TRACE_MANIFEST, ORACLE_MANIFEST] {
        let manifest: Value = serde_json::from_slice(manifest).unwrap();
        assert_eq!(manifest["oracle"]["pinned_commit"], REVISION);
        assert_eq!(manifest["oracle"]["worktree_dirty"], false);
        assert_eq!(manifest["cases"][0]["case_id"], "M1-ERA5-DET-277");
        require_hash(
            CASE,
            manifest["cases"][0]["case_manifest_sha256"]
                .as_str()
                .unwrap(),
        )
        .unwrap();
        let trace = manifest["executions"]
            .as_array()
            .unwrap()
            .iter()
            .find(|row| row["realization"]["mode"] == "trace")
            .unwrap();
        assert_eq!(trace["role"], "oracle");
        assert_eq!(trace["attribution"], "VERIFIED");
        assert_eq!(
            trace["oracle_executable_sha256"],
            manifest["oracle"]["executable_sha256"]
        );
        require_hash(
            TRACE,
            trace["outputs_sha256"]["frozen-trace.txt"]
                .as_str()
                .unwrap(),
        )
        .unwrap();
    }
    let rows: Vec<Value> = std::str::from_utf8(TRACE)
        .unwrap()
        .lines()
        .map(|line| serde_json::from_str::<Value>(line).unwrap())
        .filter(|row| {
            row["ipart"] == 1
                && matches!(
                    row["stage"].as_str(),
                    Some("current_pbl" | "endpoint" | "final")
                )
        })
        .collect();
    assert_eq!(rows.len(), 12);
    rows.chunks_exact(3)
        .enumerate()
        .map(|(index, rows)| {
            assert_eq!(
                rows.iter()
                    .map(|row| row["stage"].as_str().unwrap())
                    .collect::<Vec<_>>(),
                ["current_pbl", "endpoint", "final"]
            );
            let itime = index as i64 * DT;
            assert!(rows.iter().all(|row| row["itime"] == itime));
            assert_eq!(rows[1]["sample_time_s"], itime + DT);
            assert_eq!(rows[2]["nstop"], false);
            let position =
                |index: usize| serde_json::from_value(rows[index]["position"].clone()).unwrap();
            let current: [f32; 3] =
                serde_json::from_value(rows[0]["applied_wind_m_s"].clone()).unwrap();
            let endpoint: [f32; 3] =
                serde_json::from_value(rows[1]["applied_wind_m_s"].clone()).unwrap();
            FrozenStep {
                current: position(0),
                predictor: position(1),
                final_position: position(2),
                winds: [
                    current[0],
                    current[1],
                    current[2],
                    endpoint[0],
                    endpoint[1],
                    endpoint[2],
                ],
            }
        })
        .collect()
}

fn latitude_operand(grid_y: f64) -> f32 {
    // par_mod.f90:61–62 and advance_mod.f90:792, only for validating the captured operand.
    (grid_y as f32 * GRID.dy as f32 + GRID.ylat0 as f32) * (std::f32::consts::PI / 180.)
}

fn verify_calls(calls: &[OriginalCall], steps: &[FrozenStep]) -> Result<(), &'static str> {
    if steps.len() != 4 || calls.len() != 8 {
        return Err("incomplete oracle observations");
    }
    for (index, (step, pair)) in steps.iter().zip(calls.chunks_exact(2)).enumerate() {
        let u0 = step.winds[0];
        let u1 = step.winds[3];
        for (row, (stage, before, x_after, xchange)) in pair.iter().zip([
            (
                "predictor",
                step.current,
                step.predictor.xlon,
                u0 * DT as f32,
            ),
            (
                "corrector",
                step.predictor,
                step.final_position.xlon,
                ((u1 - u0) * 0.5) * DT as f32,
            ),
        ]) {
            if !before.z.is_finite()
                || row.stage != stage
                || row.itime != index as i64 * DT
                || row.ipart != 1
                || row.dt_s != DT
                || row.x_before.to_bits() != before.xlon.to_bits()
                || row.y_before.to_bits() != before.ylat.to_bits()
                || row.x_after.to_bits() != x_after.to_bits()
                || row.xchange_m.to_bits() != xchange.to_bits()
                || row.latitude_operand_radians.to_bits() != latitude_operand(before.ylat).to_bits()
                || !row.cosfact.is_finite()
                || row.cosfact <= 0.
                || !row.dxconst.is_finite()
                || row.dxconst <= 0.
                || (row.x_after - row.x_before).to_bits()
                    != f64::from(row.xchange_m * row.cosfact).to_bits()
            {
                return Err("oracle stage, frozen inputs or update_xy placement disagree");
            }
        }
    }
    Ok(())
}

fn oracle_inputs() -> (Vec<FrozenStep>, Vec<OriginalCall>) {
    let observation: Value = serde_json::from_slice(OBSERVATION_PROVENANCE).unwrap();
    let manifest: Value = serde_json::from_slice(ORACLE_MANIFEST).unwrap();
    assert_eq!(
        observation["schema"],
        json!({"id":"flexpart-gpu.update-xy-observation","version":1})
    );
    assert_eq!(observation["oracle_revision"], REVISION);
    assert_eq!(observation["observation_sha256"], OBSERVATIONS_SHA256);
    assert_eq!(
        observation["executable_sha256"],
        manifest["oracle"]["executable_sha256"]
    );
    for (field, input) in [
        ("source_tree_sha256", "source.sha256"),
        ("toolchain_sha256", "toolchain.txt"),
    ] {
        assert!(observation[field].is_string());
        assert_eq!(observation[field], manifest["artifacts"]["inputs"][input]);
    }
    let steps = verified_trace();
    require_hash(OBSERVATIONS, OBSERVATIONS_SHA256).unwrap();
    let calls: Vec<OriginalCall> = std::str::from_utf8(OBSERVATIONS)
        .unwrap()
        .lines()
        .map(|line| serde_json::from_str(line.strip_prefix("M1_X ").unwrap()).unwrap())
        .collect();
    verify_calls(&calls, &steps).unwrap();
    (steps, calls)
}

#[test]
fn test_m1_x_frozen_input_controls() {
    let (steps, calls) = oracle_inputs();
    assert!(require_hash(b"changed trace", &sha256_hex(TRACE)).is_err());
    assert!(verify_calls(&calls[..7], &steps).is_err());
    let mut broken = calls.clone();
    broken[1] = calls[0].clone();
    assert!(verify_calls(&broken, &steps).is_err());
    broken[1] = calls[1].clone();
    broken[1].latitude_operand_radians = broken[0].latitude_operand_radians;
    assert!(verify_calls(&broken, &steps).is_err());
}

#[cfg(feature = "era5-petterssen-replay")]
#[path = "petterssen_x_hardware.rs"]
mod hardware;
