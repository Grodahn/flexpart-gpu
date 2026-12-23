//! Fixed-wind replay of the four independent #284 regional X steps.

use super::{json, GridDomain};
use crate::gpu::vertical::sha256_hex;
use crate::reference::{
    m1::{self, AdmittedRun},
    routine_report::pinned_commit,
};
use serde::Deserialize;
use serde_json::Value;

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

/// Frozen FLEXPART 11.2 X-displacement evidence.
///
/// #320 records trajectory, traces and update-xy observation in one run manifest.
#[derive(Clone, Copy)]
struct FrozenDisplacement {
    case: &'static [u8],
    trace: &'static [u8],
    manifest: &'static [u8],
    handoff: &'static [u8],
    observations: &'static [u8],
    observation_provenance: &'static [u8],
}

const DISPLACEMENT: FrozenDisplacement = FrozenDisplacement {
    case: include_bytes!("../../../fixtures/corpus/cases/M1-ERA5-DET-320.json"),
    trace: include_bytes!(
        "../../../fixtures/etex/m1-reference-11.2-v1/trajectory/frozen-trace.txt"
    ),
    manifest: include_bytes!("../../../fixtures/etex/m1-reference-11.2-v1/run-manifest.json"),
    handoff: include_bytes!("../../../fixtures/etex/m1-reference-11.2-v1/handoff.json"),
    observations: include_bytes!(
        "../../../fixtures/etex/m1-reference-11.2-v1/petterssen-x/update-xy.txt"
    ),
    observation_provenance: include_bytes!(
        "../../../fixtures/etex/m1-reference-11.2-v1/petterssen-x/observation-provenance.json"
    ),
};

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

fn ensure(condition: bool, reason: &str) -> Result<(), String> {
    condition.then_some(()).ok_or_else(|| reason.to_owned())
}

impl FrozenDisplacement {
    /// Admit the run that owns the trace and the update-xy observation.
    fn admit(&self) -> Result<AdmittedRun, String> {
        let run = m1::admit_run(self.case, self.manifest, self.handoff)
            .map_err(|error| error.to_string())?;
        run.execution("trajectory/trace")
            .map_err(|error| error.to_string())?;
        run.require_output("trajectory/frozen-trace.txt", self.trace)
            .map_err(|error| error.to_string())?;
        self.admit_observation(&run)?;
        Ok(run)
    }

    /// Bind the update-xy text to its observing executable, source and toolchain.
    fn admit_observation(&self, run: &AdmittedRun) -> Result<(), String> {
        let observation: Value = serde_json::from_slice(self.observation_provenance)
            .map_err(|error| error.to_string())?;
        ensure(
            observation["schema"]
                == json!({"id":"flexpart-gpu.update-xy-observation",
                    "version":2}),
            "observation schema",
        )?;
        ensure(
            observation["oracle_revision"] == pinned_commit(),
            "observation pin",
        )?;
        ensure(
            observation["observation_sha256"] == OBSERVATIONS_SHA256,
            "observation digest",
        )?;
        require_hash(self.observations, OBSERVATIONS_SHA256)?;
        for (name, bytes) in [
            ("petterssen-x/update-xy.txt", self.observations),
            (
                "petterssen-x/observation-provenance.json",
                self.observation_provenance,
            ),
        ] {
            run.require_output(name, bytes)
                .map_err(|error| format!("{name}: {error}"))?;
        }
        // #320 observed update_xy with its -O0 -g observation build.
        let observer = run
            .execution("trajectory/update-xy")
            .map_err(|error| error.to_string())?;
        let recorded = &run.manifest()["artifacts"]["outputs"];
        ensure(
            observation["executable_sha256"].is_string()
                && observation["executable_sha256"] == observer["oracle_executable_sha256"],
            "observation executable",
        )?;
        for (field, name) in [
            ("source_tree_sha256", "source.sha256"),
            ("toolchain_sha256", "toolchain.txt"),
        ] {
            ensure(
                observation[field].is_string()
                    && observation[field] == recorded[format!("fixture/provenance/{name}")],
                field,
            )?;
        }
        Ok(())
    }
}

fn verified_trace(frozen: &FrozenDisplacement) -> Vec<FrozenStep> {
    let rows: Vec<Value> = std::str::from_utf8(frozen.trace)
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

fn oracle_inputs(frozen: &FrozenDisplacement) -> (Vec<FrozenStep>, Vec<OriginalCall>) {
    frozen.admit().unwrap();
    let steps = verified_trace(frozen);
    let calls: Vec<OriginalCall> = std::str::from_utf8(frozen.observations)
        .unwrap()
        .lines()
        .map(|line| serde_json::from_str(line.strip_prefix("M1_X ").unwrap()).unwrap())
        .collect();
    verify_calls(&calls, &steps).unwrap();
    (steps, calls)
}

#[test]
fn test_m1_x_frozen_input_controls() {
    let (steps, calls) = oracle_inputs(&DISPLACEMENT);
    assert_eq!(calls.len(), 8);
    assert!(require_hash(b"changed trace", &sha256_hex(DISPLACEMENT.trace)).is_err());
    assert!(verify_calls(&calls[..7], &steps).is_err());
    let mut broken = calls.clone();
    broken[1] = calls[0].clone();
    assert!(verify_calls(&broken, &steps).is_err());
    broken[1] = calls[1].clone();
    broken[1].latitude_operand_radians = broken[0].latitude_operand_radians;
    assert!(verify_calls(&broken, &steps).is_err());
}

#[test]
fn test_m1_x_rejects_changed_receipts() {
    type Mutation = fn(&mut FrozenDisplacement);
    let mutations: [(&str, Mutation); 6] = [
        ("case", |frozen| frozen.case = b"{}"),
        ("manifest", |frozen| frozen.manifest = b"{}"),
        ("handoff", |frozen| frozen.handoff = b"{}"),
        ("trace", |frozen| frozen.trace = &frozen.trace[1..]),
        ("observations", |frozen| {
            frozen.observations = &frozen.observations[1..];
        }),
        ("observation provenance", |frozen| {
            frozen.observation_provenance = b"{}";
        }),
    ];
    for (name, mutate) in mutations {
        let mut changed = DISPLACEMENT;
        mutate(&mut changed);
        assert!(changed.admit().is_err(), "{name} must fail closed");
    }
}

#[cfg(feature = "era5-petterssen-replay")]
#[path = "petterssen_x_hardware.rs"]
mod hardware;
