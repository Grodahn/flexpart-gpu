//! Predeclared displacement sequences and the retained original operands of #405.

use anyhow::{ensure, Context, Result};
use serde_json::Value;
use std::path::Path;

pub const M1_HEIGHTS: &str = "fixtures/etex/m1-reference-11.2-v1/initializer/heights.json";
pub const M1_TRACE: &str = "fixtures/etex/m1-reference-11.2-v1/trajectory/frozen-trace.txt";
pub const SCENARIO_8: &str = "docs/research/transport-precision-11.2-375/scenario-8.json";
/// Initial heights that #405 names [m].
pub const STARTS_M: [f32; 4] = [10.0, 1000.0, 8500.75, 20000.0];
/// 48 h of 900 s steps.
pub const HORIZON_48_H: usize = 192;
const STRESS_STEPS: usize = 10_000;
const CROSSING_STEPS: usize = 64;
const M1_STEP_S: f32 = 900.0;
const SCENARIO_8_STEP_S: f32 = 600.0;
/// Median |w| of the 11.2 M1 trace [m/s].
const M1_MEDIAN_W_M_S: f32 = 1.527_611_9e-5;
/// Mixing height of the first M1 step [m], an ordinary reflection boundary.
const M1_MIXING_HEIGHT_M: f32 = 704.857_54;

/// One start height, one inclusive threshold and all displacements of one particle.
pub struct Case {
    pub id: String,
    pub family: &'static str,
    pub start_m: f64,
    pub threshold_m: f32,
    pub displacements_m: Vec<f32>,
    /// Original binary64 heights after every displacement; empty for analytic cases.
    pub original_m: Vec<f64>,
}

fn spacing(value: f32) -> f32 {
    value.next_up() - value
}

/// Deterministic uniform values in [-1, 1) from a 64-bit linear congruential generator.
struct Uniform(u64);

impl Uniform {
    fn next(&mut self) -> f32 {
        self.0 = self
            .0
            .wrapping_mul(6_364_136_223_846_793_005)
            .wrapping_add(1_442_695_040_888_963_407);
        (self.0 >> 40) as f32 / 8_388_608.0 - 1.0
    }
}

/// Random displacements; a step that would leave 1 m to 25 km changes its sign.
fn random(start: f32, amplitude_m: f32, seed: u64) -> Vec<f32> {
    let mut uniform = Uniform(seed);
    let mut height = f64::from(start);
    (0..STRESS_STEPS)
        .map(|_| {
            let mut dz = uniform.next() * amplitude_m;
            if !(1.0..25_000.0).contains(&(height + f64::from(dz))) {
                dz = -dz;
            }
            height += f64::from(dz);
            dz
        })
        .collect()
}

fn alternating(up: f32, down: f32) -> Vec<f32> {
    (0..STRESS_STEPS)
        .map(|step| if step % 2 == 0 { up } else { down })
        .collect()
}

/// Steps of one sign that turn after 1000 steps, so the height stays near its start.
fn turning(dz: f32) -> Vec<f32> {
    (0..STRESS_STEPS)
        .map(|step| if step / 1000 % 2 == 0 { dz } else { -dz })
        .collect()
}

fn accumulation(levels: &[f32]) -> Vec<Case> {
    let mut cases = Vec::new();
    for start in STARTS_M {
        let ulp = spacing(start);
        let threshold_m = *levels
            .iter()
            .find(|&&level| level > start)
            .unwrap_or(&start);
        let edge = start.floor();
        for (family, start_m, displacements_m) in [
            ("quarter_ulp_up", start, vec![0.25 * ulp; STRESS_STEPS]),
            ("quarter_ulp_down", start, vec![-0.25 * ulp; STRESS_STEPS]),
            (
                "asymmetric_sub_ulp",
                start,
                alternating(0.75 * ulp, -0.25 * ulp),
            ),
            (
                "m1_median_w_constant",
                start,
                vec![M1_MEDIAN_W_M_S * M1_STEP_S; STRESS_STEPS],
            ),
            ("m1_scale_random", start, random(start, 0.03, 405)),
            ("steady_metres_turning", start, turning(1.7)),
            ("ordinary_random", start, random(start, 5.0, 406)),
            ("multi_band_random", start, random(start, 150.0, 407)),
            ("representable_control", start, alternating(0.5, -0.25)),
            (
                "band_edge_tie",
                edge,
                alternating(-(2.0_f32.powi(-25)), 2.0_f32.powi(-25)),
            ),
        ] {
            cases.push(Case {
                id: format!("{family}/{start}"),
                family,
                start_m: f64::from(start_m),
                threshold_m,
                displacements_m,
                original_m: Vec::new(),
            });
        }
    }
    cases
}

/// Upward crossings of layer interfaces, the mixing height and the model top, and the three
/// binary32 neighbours of every threshold.
fn predicates(levels: &[f32]) -> Vec<Case> {
    let mut thresholds = vec![M1_MIXING_HEIGHT_M, levels[levels.len() - 1]];
    thresholds.extend(
        STARTS_M
            .iter()
            .filter_map(|start| levels.iter().find(|level| *level > start)),
    );
    let mut cases = Vec::new();
    for threshold_m in thresholds {
        let ulp = spacing(threshold_m);
        for (family, relative) in [
            ("crossing_0.1_ulp", 0.1),
            ("crossing_0.7_ulp", 0.7),
            ("crossing_10.3_ulp", 10.3),
            ("crossing_1000.3_ulp", 1000.3),
        ] {
            let dz = relative * ulp;
            let start_m = (f64::from(threshold_m) - 32.0 * f64::from(dz)) as f32;
            cases.push(Case {
                id: format!("{family}/{threshold_m}"),
                family,
                start_m: f64::from(start_m),
                threshold_m,
                displacements_m: vec![dz; CROSSING_STEPS],
                original_m: Vec::new(),
            });
        }
        for (family, start) in [
            ("neighbour_below", threshold_m.next_down()),
            ("neighbour_equal", threshold_m),
            ("neighbour_above", threshold_m.next_up()),
        ] {
            cases.push(Case {
                id: format!("{family}/{threshold_m}"),
                family,
                start_m: f64::from(start),
                threshold_m,
                displacements_m: vec![0.0],
                original_m: Vec::new(),
            });
        }
    }
    cases
}

/// Predictor and corrector displacement [m] in the operation order of the original
/// (`advance_mod.f90:279-284,751-772`) from its two stage winds.
fn stage_displacements(current: f32, endpoint: f32, step_s: f32) -> [f32; 2] {
    [current * step_s, ((endpoint - current) * 0.5) * step_s]
}

fn number(value: &Value, pointer: &str) -> Result<f64> {
    value
        .pointer(pointer)
        .and_then(Value::as_f64)
        .with_context(|| format!("missing number {pointer}"))
}

/// The genuine 11.2 M1 heights: 16 particles, four 900 s steps.
fn m1_trajectories(root: &Path) -> Result<Vec<Case>> {
    let mut cases: Vec<Case> = Vec::new();
    let mut predictor = (0.0_f32, 0.0_f64);
    for line in std::fs::read_to_string(root.join(M1_TRACE))?.lines() {
        let row: Value = serde_json::from_str(line)?;
        let height = number(&row, "/position/z")?;
        let particle = number(&row, "/ipart")?;
        match row["stage"].as_str() {
            Some("current_pbl") => {
                predictor.0 = number(&row, "/applied_wind_m_s/2")? as f32;
                let id = format!("m1_original/{particle}");
                if cases.iter().all(|case| case.id != id) {
                    cases.push(Case {
                        id,
                        family: "m1_original",
                        start_m: height,
                        // The upper interface of the first layer; the original crosses it.
                        threshold_m: number(&row, "/levels/1")? as f32,
                        displacements_m: Vec::new(),
                        original_m: Vec::new(),
                    });
                }
            }
            Some("endpoint") => {
                predictor.1 = height;
                let endpoint = number(&row, "/applied_wind_m_s/2")? as f32;
                let id = format!("m1_original/{particle}");
                let case = cases
                    .iter_mut()
                    .find(|case| case.id == id)
                    .context("endpoint without a start")?;
                case.displacements_m
                    .extend(stage_displacements(predictor.0, endpoint, M1_STEP_S));
            }
            Some("final") => {
                let id = format!("m1_original/{particle}");
                let case = cases
                    .iter_mut()
                    .find(|case| case.id == id)
                    .context("final without a start")?;
                case.original_m.extend([predictor.1, height]);
            }
            _ => {}
        }
    }
    ensure!(
        cases.len() == 16 && cases.iter().all(|case| case.original_m.len() == 8),
        "incomplete M1 trace"
    );
    Ok(cases)
}

/// The eight Scenario 8 rows of `PHYS-PREC-204-V2`, one 600 s step each.
fn scenario_8(root: &Path, levels: &[f32]) -> Result<Vec<Case>> {
    let record: Value = serde_json::from_str(&std::fs::read_to_string(root.join(SCENARIO_8))?)?;
    record["original"]["rows"]
        .as_array()
        .context("missing Scenario 8 rows")?
        .iter()
        .map(|row| {
            let wind = |stage| number(row, &format!("/w_f32/{stage}/value"));
            let height = |stage| number(row, &format!("/position_f64/{stage}/2/value"));
            let step_s = number(row, "/direction")? as f32 * SCENARIO_8_STEP_S;
            Ok(Case {
                id: format!("scenario_8_original/{}", number(row, "/id")?),
                family: "scenario_8_original",
                start_m: height("current")?,
                threshold_m: levels[levels.len() - 1],
                displacements_m: stage_displacements(
                    wind("current")? as f32,
                    wind("endpoint")? as f32,
                    step_s,
                )
                .to_vec(),
                original_m: vec![height("predictor_raw")?, height("corrector_raw")?],
            })
        })
        .collect()
}

/// The 11.2 M1 model level heights above ground [m].
pub fn m1_levels(root: &Path) -> Result<Vec<f32>> {
    let document: Value = serde_json::from_str(&std::fs::read_to_string(root.join(M1_HEIGHTS))?)?;
    let levels: Vec<f32> = document["heights_agl_m"]
        .as_array()
        .context("missing heights")?
        .iter()
        .filter_map(Value::as_f64)
        .map(|height| height as f32)
        .collect();
    ensure!(
        levels.len() == 138 && levels.windows(2).all(|pair| pair[0] < pair[1]),
        "unexpected M1 level heights"
    );
    Ok(levels)
}

/// Every case of the numerical comparison, in report order.
pub fn all(root: &Path, levels: &[f32]) -> Result<Vec<Case>> {
    let mut cases = accumulation(levels);
    cases.extend(predicates(levels));
    cases.extend(m1_trajectories(root)?);
    cases.extend(scenario_8(root, levels)?);
    Ok(cases)
}
