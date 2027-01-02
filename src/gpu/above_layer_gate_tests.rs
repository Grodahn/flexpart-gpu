//! Turbulent velocity of a step above the boundary layer in the production gate (#643). Required
//! adapter.
//!
//! The gate runs alone on declared lanes: all rows of section R of the original with its prescribed
//! numbers, the production draw against host numbers and its statistics, and the refusals. The rules
//! are those of `above-pbl-643-v1/registration.json` and `above-layer-candidate-643-v1/registration.json`,
//! registered before the first device value.
#![allow(clippy::float_cmp)] // State, marks and the rows of the original are exact values.

use super::*;
use crate::gpu::{
    buffers::wait_for_submitted_work,
    compare_finite_values, download_buffer_typed,
    release_turbulence::tests::{host_numbers, same_numbers},
    ComparisonPolicy, GpuAdapterEvidence, GpuCalculationEvidence, GpuCalculationPath,
    GpuCandidateEvidence, GpuEvidenceSchema, GpuExecutionEvidence, GpuExecutionStatus,
    PinnedOracleEvidence,
};
use crate::particle_identity::LogicalParticleId;
use crate::particles::{Particle, ParticleInit, MAX_SPECIES};
use crate::physics::philox_counter_add;

const INPUT: &str = include_str!("../../fixtures/turbulence/above-pbl-643-v1/input.txt");
const OUTPUT: &str = include_str!("../../fixtures/turbulence/above-pbl-643-v1/output.txt");
const RECEIPT: &str = include_str!("../../fixtures/turbulence/above-pbl-643-v1/oracle.json");

const MIXING_HEIGHT_M: f32 = 100.0;
const COMPLETE: u32 = 2;
/// Turbulent state of the layer, which the gate must keep: along, across \[m/s\] and w/sigw.
const STATE: [f32; 3] = [0.4, -0.3, 0.8];
/// Sampled vertical wind. The gate replaces it only in the lane of a particle above the layer.
const UPWARD_WIND_M_S: f32 = 0.25;
/// Registered velocity rules: absolute \[m/s\] and relative, along the ground and vertical.
const HORIZONTAL_RULE: [f64; 2] = [1e-4, 1e-4];
const VERTICAL_RULE: [f64; 2] = [1e-6, 1e-4];
/// Registered variance share one binary32 step below the upper edge of the band.
const EDGE_VARIANCE_SHARE: f64 = 1e-6;
const D_TROP_M2_S: f64 = 50.0;

/// A call of the gate. Each particle has its own column.
struct Call<'a> {
    heights_m: &'a [f32],
    /// Height \[m\] and status of each column, or none for a run without a tropopause.
    tropopause: Option<&'a [(f32, u32)]>,
    dt_s: f32,
    step: u32,
    key: PhiloxKey,
    /// Logical identity of each slot, counted from zero, in a population of [`PARTICLES`]. Without it
    /// the slots address the numbers.
    identities: Option<&'a [u32]>,
}

struct Outcome {
    /// Velocities for the transport \[m/s\].
    velocities: Vec<[f32; 3]>,
    kept: Vec<[f32; 3]>,
    samples: Vec<[f32; 4]>,
    is_refused: bool,
    is_fatal: bool,
}

/// Columns in one row of the declared grid. The population of the statistics needs several rows.
const COLUMNS: usize = 1_024;

#[allow(clippy::too_many_lines)]
fn run(ctx: &GpuContext, call: &Call<'_>) -> Outcome {
    let lanes = call.heights_m.len();
    let capacity = u32::try_from(lanes).unwrap();
    let grid = HorizontalGrid {
        nx: COLUMNS,
        ny: lanes.div_ceil(COLUMNS).max(2),
        xlon0_deg: 0.0,
        ylat0_deg: 0.0,
        dx_deg: 0.1,
        dy_deg: 0.1,
        longitude_domain: LongitudeDomain::Minus180To180,
    };
    let cells = grid.nx * grid.ny;
    let sampling = TurbulenceSampling::new(ctx, &grid, lanes, [true; 2]).unwrap();
    let particles: Vec<_> = (0..lanes)
        .map(|lane| {
            let init = ParticleInit {
                cell_x: i32::try_from(lane % COLUMNS).unwrap(),
                cell_y: i32::try_from(lane / COLUMNS).unwrap(),
                // Nearer to the next point in both directions. The last column has no next one.
                pos_x: 0.75,
                pos_y: 0.75,
                pos_z: call.heights_m[lane],
                mass: [1.0; MAX_SPECIES],
                release_point: 0,
                class: 0,
                time: 0,
            };
            let mut particle = match call.identities {
                Some(identities) => {
                    let identity = LogicalParticleId::new(u64::from(identities[lane])).unwrap();
                    Particle::new_with_logical_id(&init, identity)
                }
                None => Particle::new(&init),
            };
            [particle.turb_u, particle.turb_v, particle.turb_w] = STATE;
            particle
        })
        .collect();
    let particles = match call.identities {
        Some(_) => {
            let population = LogicalParticlePopulation::new(u64::from(PARTICLES)).unwrap();
            ParticleBuffers::from_logical_particles(ctx, &particles, population).unwrap()
        }
        None => ParticleBuffers::from_particles(ctx, &particles),
    };
    let storage = |words: &[u32]| {
        ctx.device
            .create_buffer_init(&wgpu::util::BufferInitDescriptor {
                label: Some("#643 declared gate input"),
                contents: bytemuck::cast_slice(words),
                usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_SRC,
            })
    };
    let floats = |values: &[f32]| storage(bytemuck::cast_slice(values));
    let mut status = vec![LANE_VALID; lanes + 1];
    status[0] = 0;
    let wind_status = [&status[..], &status, &status, &[sampling.workgroups()]].concat();
    // A wind along neither axis. It may not turn the velocities above the layer.
    let winds = [
        vec![4.0; lanes],
        vec![-2.0; lanes],
        vec![UPWARD_WIND_M_S; lanes],
    ]
    .concat();
    let samples = floats(&[0.5, 0.0, 0.0, MIXING_HEIGHT_M].repeat(lanes));
    let density = floats(&[1.0, 0.0].repeat(lanes));
    let winds = floats(&winds);
    let [status, wind_status] = [storage(&status), storage(&wind_status)];
    let columns = call.tropopause.map(|columns| {
        let mut heights = vec![f32::NAN; cells];
        let mut complete = vec![0; cells];
        for (cell, (height, status)) in columns.iter().enumerate() {
            (heights[cell], complete[cell]) = (*height, *status);
        }
        [floats(&heights), storage(&complete)]
    });
    let tropopause = columns.as_ref().map(|[heights, status]| [heights, status]);
    let run = ResidentTransportStatus::new(ctx, lanes).unwrap();
    let step = AboveLayerStep {
        tropopause,
        dt_seconds: call.dt_s,
        philox_key: call.key,
        philox_counter: [0; 4],
        step: call.step,
    };
    let params = sampling
        .gate_parameters(&particles, capacity, Some(&step))
        .unwrap();
    let [heights, columns] = tropopause.unwrap_or([&sampling.no_tropopause; 2]);
    let mut encoder = ctx
        .device
        .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
    encoder.clear_buffer(&sampling.permit, 0, None);
    sampling.gate.encode(
        ctx,
        &[
            &particles.particle_buffer,
            &status,
            &sampling.permit,
            run.buffer(),
            &samples,
            &density,
            &winds,
            &wind_status,
            heights,
            columns,
            &uniform(ctx, &params),
        ],
        capacity,
        &mut encoder,
    );
    ctx.submit(encoder.finish()).unwrap();
    wait_for_submitted_work(ctx).unwrap();
    let words = |buffer: &wgpu::Buffer, count: usize| -> Vec<u32> {
        pollster::block_on(download_buffer_typed(ctx, buffer, count, "#643")).unwrap()
    };
    let permit = words(&sampling.permit, 2);
    assert_eq!(permit[0], sampling.workgroups());
    let fatal = fatal_word(capacity) as usize;
    let kept = words(&winds, 3 * lanes);
    let samples = words(&samples, 4 * lanes);
    Outcome {
        velocities: pollster::block_on(particles.download_particles(ctx))
            .unwrap()
            .iter()
            .map(|p| [p.turb_u, p.turb_v, p.turb_w])
            .collect(),
        kept: (0..lanes)
            .map(|lane| [0, 1, 2].map(|k| f32::from_bits(kept[k * lanes + lane])))
            .collect(),
        samples: samples
            .chunks(4)
            .map(|lane| [0, 1, 2, 3].map(|k| f32::from_bits(lane[k])))
            .collect(),
        is_refused: permit[1] != 0,
        is_fatal: words(run.buffer(), fatal + 1)[fatal] != 0,
    }
}

/// One row of section R with its input.
#[derive(Clone, Debug)]
struct Row {
    tropopause_m: f32,
    z_m: f32,
    dt_s: f32,
    numbers: [f32; 3],
    original: [f32; 3],
}

impl Row {
    /// One binary32 step below the upper edge: the variance rule applies.
    fn is_below_upper_edge(&self) -> bool {
        self.z_m == (self.tropopause_m + 1_000.0).next_down()
    }
}

fn rows() -> Vec<Row> {
    let mut input = INPUT.lines();
    let count: usize = input.next().unwrap().parse().unwrap();
    let rows: Vec<_> = input
        .take(count)
        .zip(OUTPUT.lines().filter(|line| line.starts_with("R ")))
        .map(|(input, output)| {
            let input: Vec<f32> = input
                .split_whitespace()
                .map(|word| word.parse().unwrap())
                .collect();
            let output: Vec<f32> = output
                .split_whitespace()
                .skip(2)
                .map(|word| word.parse().unwrap())
                .collect();
            Row {
                tropopause_m: input[0],
                z_m: input[1],
                dt_s: input[2],
                numbers: [input[3], input[4], input[5]],
                original: [output[0], output[1], output[2]],
            }
        })
        .collect();
    assert_eq!(rows.len(), 576);
    rows
}

fn is_equal(candidate: f32, original: f32, [absolute, relative]: [f64; 2]) -> bool {
    let [candidate, original] = [candidate, original].map(f64::from);
    let error = (candidate - original).abs();
    error <= absolute || error <= relative * candidate.abs().max(original.abs())
}

/// Whether the registered rules of section R accept the velocities of a row.
fn is_accepted(row: &Row, candidate: [f32; 3]) -> bool {
    if !is_equal(candidate[2], row.original[2], VERTICAL_RULE) {
        return false;
    }
    (0..2).all(|k| {
        if !row.is_below_upper_edge() {
            return is_equal(candidate[k], row.original[k], HORIZONTAL_RULE);
        }
        let [c, o, number] = [candidate[k], row.original[k], row.numbers[k]].map(f64::from);
        let bound = EDGE_VARIANCE_SHARE * number.powi(2) * 2.0 * D_TROP_M2_S / f64::from(row.dt_s);
        (c * c - o * o).abs() <= bound && c * o >= 0.0
    })
}

/// Rows of prescribed numbers in one shader.
const NUMBERS_PER_SHADER: usize = 48;

/// Velocities of all rows, in their order, with the replaced text of the gate if there is one.
fn run_rows(
    ctx: &GpuContext,
    rows: &[Row],
    rule: Option<(&'static str, &'static str)>,
) -> Vec<[f32; 3]> {
    let mut velocities = vec![[f32::NAN; 3]; rows.len()];
    let groups = [1.0_f32, 75.0, 300.0, 900.0].map(|dt_s| {
        let group: Vec<_> = (0..rows.len()).filter(|i| rows[*i].dt_s == dt_s).collect();
        assert_eq!(group.len(), 144);
        (dt_s, group)
    });
    // The numbers are constants of the shader. The compiler of DX12 does not accept 144 rows of them.
    let parts = groups.iter().flat_map(|(dt_s, group)| {
        let parts = group.chunks(NUMBERS_PER_SHADER);
        parts.map(|part| (*dt_s, part.to_vec()))
    });
    for (dt_s, group) in parts {
        let numbers = group.iter().map(|i| {
            let [first, second, third] = rows[*i].numbers;
            [first, second, third, 9.0, 9.0, 9.0, 9.0]
        });
        TEST_STEP_NUMBERS.set(Some(numbers.collect()));
        TEST_GATE_RULE.set(rule);
        let columns: Vec<_> = group
            .iter()
            .map(|i| (rows[*i].tropopause_m, COMPLETE))
            .collect();
        let heights_m: Vec<_> = group.iter().map(|i| rows[*i].z_m).collect();
        let outcome = run(
            ctx,
            &Call {
                heights_m: &heights_m,
                tropopause: Some(&columns),
                dt_s,
                step: 0,
                key: [0; 2],
                identities: None,
            },
        );
        TEST_STEP_NUMBERS.set(None);
        assert!(!outcome.is_refused && !outcome.is_fatal, "{dt_s} s");
        for (lane, i) in group.into_iter().enumerate() {
            assert_eq!(outcome.kept[lane], STATE, "state of row {i}");
            assert_eq!(
                outcome.samples[lane][3], -MIXING_HEIGHT_M,
                "mark of row {i}"
            );
            velocities[i] = outcome.velocities[lane];
        }
    }
    velocities
}

/// The wrong rules of the registration for section R: name, text of the formula, wrong text. Both parts
/// of the velocity mixture stand alone.
const WRONG_RULES: [(&str, &str, &str); 11] = [
    (
        "no-drift",
        "numbers.z * sqrt(vertical * weight) + D_STRAT_M2_S / TRANSITION_DEPTH_M",
        "numbers.z * sqrt(vertical * weight)",
    ),
    (
        "drift-everywhere",
        "above_layer_velocity(p.pos_z, tropopause_m[column], params.dt_s, numbers)",
        "above_layer_velocity(p.pos_z, tropopause_m[column], params.dt_s, numbers) \
         + vec3<f32>(0.0, 0.0, select(1e-4, 0.0, p.pos_z >= tropopause_m[column] \
         && p.pos_z < tropopause_m[column] + 1000.0))",
    ),
    (
        "reversed-weight",
        "let weight = (z - tropopause_m) / TRANSITION_DEPTH_M;",
        "let weight = 1.0 - (z - tropopause_m) / TRANSITION_DEPTH_M;",
    ),
    (
        "velocity-mixture",
        "numbers.xy * sqrt(horizontal * (1.0 - weight))",
        "numbers.xy * sqrt(horizontal) * (1.0 - weight)",
    ),
    (
        "velocity-mixture, vertical",
        "numbers.z * sqrt(vertical * weight)",
        "numbers.z * sqrt(vertical) * weight",
    ),
    (
        "horizontal-noise-in-stratosphere",
        "vec3<f32>(0.0, 0.0, numbers.x * sqrt(vertical))",
        "vec3<f32>(numbers.xy * sqrt(horizontal), numbers.x * sqrt(vertical))",
    ),
    (
        "vertical-noise-in-troposphere",
        "vec3<f32>(numbers.xy * sqrt(horizontal), 0.0)",
        "vec3<f32>(numbers.xy * sqrt(horizontal), numbers.z * sqrt(vertical))",
    ),
    (
        "inclusive-lower-edge",
        "if (z < tropopause_m) {",
        "if (z <= tropopause_m) {",
    ),
    (
        "inclusive-upper-edge",
        "if (z < tropopause_m + TRANSITION_DEPTH_M) {",
        "if (z <= tropopause_m + TRANSITION_DEPTH_M) {",
    ),
    (
        "third-number-in-stratosphere",
        "vec3<f32>(0.0, 0.0, numbers.x * sqrt(vertical))",
        "vec3<f32>(0.0, 0.0, numbers.z * sqrt(vertical))",
    ),
    (
        "fixed-step-300",
        "tropopause_m[column], params.dt_s, numbers)",
        "tropopause_m[column], 300.0, numbers)",
    ),
];

fn context() -> GpuContext {
    pollster::block_on(GpuContext::new()).expect("#643 requires WGSL execution")
}

fn text_sha256(text: &str) -> String {
    crate::content_digest::sha256_hex(text.replace("\r\n", "\n").as_bytes())
}

/// Digest of the program that wrote the stored rows `output` of the fixture file `name`.
///
/// It is the driver that links the original routines. The complete original program of the same build has
/// its own digest in the receipt and did not write these rows.
pub(crate) fn rows_program_sha256(receipt: &str, name: &str, output: &str) -> String {
    let receipt: serde_json::Value = serde_json::from_str(receipt).unwrap();
    let digests = receipt["driver_executable_sha256"].as_array().unwrap();
    assert!(digests.len() == 2 && digests[0] == digests[1], "{name}");
    assert_ne!(
        digests[0], receipt["view"]["build"]["oracle_executable_sha256"],
        "{name}"
    );
    assert_eq!(receipt["sha256"][name], text_sha256(output), "{name}");
    digests[0].as_str().unwrap().into()
}

/// The record of one component of all rows that the generic rule can compare.
fn write_evidence(ctx: &GpuContext, component: usize, rows: &[Row], velocities: &[[f32; 3]]) {
    let (name, rule) = [
        ("ux", HORIZONTAL_RULE),
        ("vy", HORIZONTAL_RULE),
        ("wp", VERTICAL_RULE),
    ][component];
    let compared = || {
        rows.iter()
            .zip(velocities)
            .filter(move |(row, _)| component == 2 || !row.is_below_upper_edge())
    };
    let original: Vec<_> = compared()
        .map(|(row, _)| f64::from(row.original[component]))
        .collect();
    let candidate: Vec<_> = compared()
        .map(|(_, velocity)| f64::from(velocity[component]))
        .collect();
    let rows_file = "fixtures/turbulence/above-pbl-643-v1/output.txt";
    let revision = std::process::Command::new("git")
        .args(["rev-parse", "HEAD"])
        .output()
        .expect("candidate revision");
    let evidence = GpuCalculationEvidence {
        schema: GpuEvidenceSchema::default(),
        case_id: format!("ABOVE-LAYER-643-R-{name}"),
        candidate: GpuCandidateEvidence {
            implementation_id: "TurbulenceSampling gate".into(),
            revision: String::from_utf8(revision.stdout).unwrap().trim().into(),
            shader_sha256: text_sha256(PBL_SAMPLE_GATE_SHADER),
            input_sha256: text_sha256(INPUT),
        },
        execution: GpuExecutionEvidence {
            status: GpuExecutionStatus::Passed,
            calculation_path: GpuCalculationPath::WgslDevice,
            adapter: Some(GpuAdapterEvidence::from_context(ctx)),
            failure: None,
            skip_reason: None,
        },
        oracle: Some(PinnedOracleEvidence {
            implementation_id: "FLEXPART 11.2 turbulence_above_pbl".into(),
            revision: "d511c8cf8877a7fd1e57c48308706d0930687a62".into(),
            executable_sha256: rows_program_sha256(RECEIPT, rows_file, OUTPUT),
            output_sha256: text_sha256(OUTPUT),
        }),
        comparison: compare_finite_values(
            &original,
            &candidate,
            ComparisonPolicy::new(rule[0], rule[1]).unwrap(),
        )
        .unwrap(),
    };
    println!(
        "ABOVE-LAYER-643-EVIDENCE: {}",
        serde_json::to_string(&evidence).unwrap()
    );
    evidence.require_paired_pass().unwrap();
}

/// All rows of `turbulence_above_pbl`, and each wrong rule on the same rows.
#[test]
fn test_above_layer_gate_matches_the_original_velocities() {
    let ctx = context();
    let rows = rows();
    let velocities = run_rows(&ctx, &rows, None);
    for (number, (row, velocity)) in rows.iter().zip(&velocities).enumerate() {
        assert!(
            is_accepted(row, *velocity),
            "row {}: {velocity:?}, {row:?}",
            number + 1
        );
    }
    let equal = |k: usize| {
        let pairs = rows.iter().zip(&velocities);
        pairs
            .filter(|(row, v)| row.original[k].to_bits() == v[k].to_bits())
            .count()
    };
    println!(
        "ABOVE-LAYER-643 R: {} rows accepted, {:?} with the bits of the original",
        rows.len(),
        [0, 1, 2].map(equal)
    );
    for component in 0..3 {
        write_evidence(&ctx, component, &rows, &velocities);
    }
    for (name, right, wrong) in WRONG_RULES {
        let found = run_rows(&ctx, &rows, Some((right, wrong)));
        let pairs = rows.iter().zip(found);
        let rejected = pairs.filter(|(row, v)| !is_accepted(row, *v)).count();
        println!("ABOVE-LAYER-643 R wrong rule {name}: {rejected} rows rejected");
        assert!(rejected > 0, "{name}");
    }
}

/// Key, step and size of the registered sample.
const KEY: PhiloxKey = [3_737_180_555, 305_419_896];
const PARTICLES: u32 = 65_536;
const STEP: u32 = 7;
const DT_S: f32 = 300.0;
const TROPOPAUSE_M: f32 = 10_000.0;

fn layout(process: ParticlePhiloxProcess) -> LogicalPhiloxLayout {
    let population = LogicalParticlePopulation::new(u64::from(PARTICLES)).unwrap();
    LogicalPhiloxLayout::new(population, process).unwrap()
}

/// Three numbers of each particle from the host, in the order of the identities.
fn host_sample(process: ParticlePhiloxProcess) -> Vec<[f32; 3]> {
    let layout = layout(process);
    let base = layout.step_counter([0; 4], STEP);
    let blocks = layout.blocks_per_step() / u64::from(PARTICLES);
    (0..u64::from(PARTICLES))
        .map(|index| host_numbers(philox_counter_add(base, index * blocks), KEY))
        .collect()
}

/// Each identity once, in another order than the slots. The factor is odd.
fn shuffled() -> Vec<u32> {
    (0..PARTICLES)
        .map(|slot| slot.wrapping_mul(40_503).wrapping_add(11) % PARTICLES)
        .collect()
}

/// Velocities in the middle of the band for the particles `identities` of the population.
fn sample_velocities(ctx: &GpuContext, identities: &[u32]) -> Vec<[f32; 3]> {
    let slots = identities.len();
    let outcome = run(
        ctx,
        &Call {
            heights_m: &vec![TROPOPAUSE_M + 500.0; slots],
            tropopause: Some(&vec![(TROPOPAUSE_M, COMPLETE); slots]),
            dt_s: DT_S,
            step: STEP,
            key: KEY,
            identities: Some(identities),
        },
    );
    assert!(!outcome.is_refused);
    outcome.velocities
}

/// The numbers of the gate, recovered from its velocities, in the order of the identities.
fn gate_sample(ctx: &GpuContext, rule: Option<(&'static str, &'static str)>) -> Vec<[f32; 3]> {
    TEST_GATE_RULE.set(rule);
    let identities = shuffled();
    let velocities = sample_velocities(ctx, &identities);
    let horizontal = (2.0 * 50.0 / DT_S * 0.5).sqrt();
    let vertical = (2.0 * 0.1 / DT_S * 0.5).sqrt();
    let mut numbers = vec![[f32::NAN; 3]; velocities.len()];
    for (identity, [u, v, w]) in identities.iter().zip(velocities) {
        numbers[*identity as usize] = [u / horizontal, v / horizontal, (w - 1e-4) / vertical];
    }
    numbers
}

/// Largest distance of a mean from its expectation in standard errors that the sample gives.
pub(crate) fn standard_errors(values: impl Iterator<Item = f64> + Clone, expected: f64) -> f64 {
    let count = f64::from(PARTICLES);
    let mean = values.clone().sum::<f64>() / count;
    let variance = values.map(|value| (value - mean).powi(2)).sum::<f64>() / (count - 1.0);
    (mean - expected).abs() / (variance / count).sqrt()
}

/// Variance of a normal number that is limited to three standard deviations.
pub(crate) fn limited_variance() -> f64 {
    let density = (-4.5_f64).exp() / (2.0 * std::f64::consts::PI).sqrt();
    // 1 - Phi(3).
    let tail = 1.349_898_031_630_094_5e-3;
    1.0 - 2.0 * 3.0 * density + 2.0 * (9.0 - 1.0) * tail
}

/// Names and distances of all registered statistics.
fn statistics(numbers: &[[f32; 3]], transport: &[[f32; 3]]) -> Vec<(String, f64)> {
    let column = |k: usize| numbers.iter().map(move |row| f64::from(row[k]));
    let other = |k: usize| transport.iter().map(move |row| f64::from(row[k]));
    let product = |(a, b): (f64, f64)| a * b;
    let mut found = Vec::new();
    for k in 0..3 {
        found.push((format!("mean {k}"), standard_errors(column(k), 0.0)));
        let squares = column(k).map(|value| value * value);
        let distance = standard_errors(squares, limited_variance());
        found.push((format!("second moment {k}"), distance));
        for other_k in 0..2 {
            let products = column(k).zip(other(other_k)).map(product);
            let distance = standard_errors(products, 0.0);
            found.push((format!("number {k} with transport {other_k}"), distance));
        }
    }
    for (a, b) in [(0, 1), (0, 2), (1, 2)] {
        let products = column(a).zip(column(b)).map(product);
        found.push((format!("product {a} {b}"), standard_errors(products, 0.0)));
    }
    found
}

/// The production draw: the registered address, whatever the slot, and the registered statistics.
#[test]
fn test_above_layer_gate_draws_the_registered_numbers() {
    const BOUND: f64 = 5.0;
    let ctx = context();
    let expected = host_sample(ParticlePhiloxProcess::AboveLayerTurbulence);
    let transport = host_sample(ParticlePhiloxProcess::Turbulence {
        vertical_substeps: 4,
    });
    let scale = [1.0 / 6.0_f32, 1.0 / 6.0, 1.0 / 3_000.0].map(f32::sqrt);
    let agreeing = |numbers: &[[f32; 3]], expected: &[[f32; 3]]| {
        let rules = [HORIZONTAL_RULE, HORIZONTAL_RULE, VERTICAL_RULE];
        let pairs = numbers.iter().zip(expected);
        // The registered rules belong to the velocities.
        let agrees = |(found, host): &(&[f32; 3], &[f32; 3])| {
            (0..3).all(|k| is_equal(found[k] * scale[k], host[k] * scale[k], rules[k]))
        };
        pairs.filter(agrees).count()
    };
    let numbers = gate_sample(&ctx, None);
    assert_eq!(agreeing(&numbers, &expected), PARTICLES as usize);
    let close = numbers.iter().zip(&expected);
    println!(
        "ABOVE-LAYER-643 draw: {PARTICLES} particles agree, {} of them within the #650 bound; {}",
        close.filter(|(a, b)| same_numbers(**a, **b)).count(),
        serde_json::to_string(&GpuAdapterEvidence::from_context(&ctx)).unwrap()
    );
    let found = statistics(&numbers, &transport);
    assert_eq!(found.len(), 15);
    for (name, distance) in &found {
        println!("ABOVE-LAYER-643 statistics {name}: {distance:.2} standard errors");
    }
    assert!(found.iter().all(|(_, distance)| *distance <= BOUND));

    // The first transport block of the same particle and step, and the slot instead of the identity.
    let words = "let words = philox4x32_10(counter, key);";
    let reused = gate_sample(
        &ctx,
        Some((
            words,
            "let words = philox4x32_10(vec4<u32>(2u * counter.x, counter.y, counter.z - 3u, counter.w), key);",
        )),
    );
    assert_eq!(agreeing(&reused, &transport), PARTICLES as usize);
    assert!(agreeing(&reused, &expected) < 10);
    let worst = |found: &[(String, f64)]| found.iter().map(|(_, d)| *d).fold(0.0, f64::max);
    let distance = worst(&statistics(&reused, &transport));
    println!("ABOVE-LAYER-643 reused transport draw: {distance:.0} standard errors");
    assert!(distance > BOUND);
    let by_slot = gate_sample(
        &ctx,
        Some((
            "select(lane, p.logical_id - 1u, params.logical_population != 0u)",
            "lane",
        )),
    );
    assert!(agreeing(&by_slot, &expected) < 10);
    // A wrong scale of the noise, which only the second moments show.
    let scaled = gate_sample(
        &ctx,
        Some((
            "const D_TROP_M2_S: f32 = 50.0;",
            "const D_TROP_M2_S: f32 = 52.0;",
        )),
    );
    assert!(worst(&statistics(&scaled, &transport)) > BOUND);
}

/// A particle gets the same bits in every partition into cohorts and in every slot.
#[test]
fn test_above_layer_gate_does_not_depend_on_cohort_or_slot() {
    let ctx = context();
    let ordered: Vec<_> = (0..PARTICLES).collect();
    let bits = |velocities: Vec<[f32; 3]>| -> Vec<[u32; 3]> {
        velocities.iter().map(|v| v.map(f32::to_bits)).collect()
    };
    let expected = bits(sample_velocities(&ctx, &ordered));
    let partitions: [(Vec<u32>, usize); 3] = [
        (shuffled(), PARTICLES as usize),
        (ordered, 30_011),
        (shuffled(), 7_001),
    ];
    for (identities, cohort) in partitions {
        let mut compared = 0;
        for cohort in identities.chunks(cohort) {
            for (identity, found) in cohort.iter().zip(bits(sample_velocities(&ctx, cohort))) {
                assert_eq!(found, expected[*identity as usize], "particle {identity}");
                compared += 1;
            }
        }
        assert_eq!(compared, PARTICLES);
    }
}

/// Without a usable tropopause in its column a particle above the layer ends the run. One in the layer
/// does not read the column.
#[test]
fn test_above_layer_gate_refuses_a_column_without_tropopause() {
    const LANES: usize = 70;
    const BAD: usize = 66;
    let ctx = context();
    let refused = |bad_height_m: f32, column: Option<(f32, u32)>, rule| {
        TEST_GATE_RULE.set(rule);
        let mut heights_m = vec![900.0; LANES];
        heights_m[BAD] = bad_height_m;
        let columns = column.map(|bad| {
            let mut columns = vec![(TROPOPAUSE_M, COMPLETE); LANES];
            columns[BAD] = bad;
            columns
        });
        if column.is_none() {
            // Only this particle needs a tropopause.
            heights_m.fill(50.0);
            heights_m[BAD] = bad_height_m;
        }
        let call = Call {
            heights_m: &heights_m,
            tropopause: columns.as_deref(),
            dt_s: DT_S,
            step: 1,
            key: KEY,
            identities: None,
        };
        let outcome = run(&ctx, &call);
        assert_eq!(outcome.is_refused, outcome.is_fatal);
        // The state of the layer is kept in each case, also that of a refused particle.
        for (kept, height_m) in outcome.kept.iter().zip(&heights_m) {
            let is_above = *height_m > MIXING_HEIGHT_M;
            let third = if is_above { STATE[2] } else { UPWARD_WIND_M_S };
            assert_eq!(*kept, [STATE[0], STATE[1], third]);
        }
        outcome.is_refused
    };
    let usable = Some((TROPOPAUSE_M, COMPLETE));
    assert!(!refused(900.0, usable, None));
    let unusable = [
        None,
        Some((TROPOPAUSE_M, 0)),
        Some((TROPOPAUSE_M, 1)),
        Some((TROPOPAUSE_M, 3)),
        Some((TROPOPAUSE_M, 4)),
        Some((f32::NAN, COMPLETE)),
        Some((f32::INFINITY, COMPLETE)),
        Some((f32::NEG_INFINITY, COMPLETE)),
    ];
    for column in unusable {
        assert!(refused(900.0, column, None), "{column:?}");
        assert!(!refused(50.0, column, None), "in the layer, {column:?}");
        // At the mixing height the particle still belongs to the layer.
        assert!(!refused(MIXING_HEIGHT_M, column, None), "{column:?}");
    }
    let ignored_status = Some(("tropopause_status[column] != COLUMN_COMPLETE || ", ""));
    assert!(!refused(900.0, Some((TROPOPAUSE_M, 3)), ignored_status));
}
