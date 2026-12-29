//! Boundary-layer values at particle lanes on the device (#113 P6). Required adapter.
//!
//! The expected values are words of the unmodified routines of FLEXPART 11.2. The allowed
//! difference of each query is in `device-registration.json`, committed before the first device
//! value. `scripts/turbulence/particle_pbl.py check` derives it again.

#![allow(
    clippy::cast_possible_truncation,
    clippy::cast_precision_loss,
    clippy::default_trait_access,
    clippy::float_cmp
)]

use super::*;
use crate::gpu::{
    buffers::wait_for_submitted_work, download_buffer_typed, evidence::GpuAdapterEvidence,
    meteorology::resident::ResidentQueryKernels, ParticleBuffers,
};
use crate::meteorology::{
    temporal::{
        InstantaneousSamplingBasis, RequestedSampleTime, SourceTimestamps, TemporalApplication,
        TemporalWeights,
    },
    Calendar, FieldId, LongitudeDomain,
};
use crate::particles::{Particle, ParticleInit, MAX_SPECIES};
use crate::pbl::PblState;
use serde::Deserialize;
use std::collections::BTreeMap;
use std::path::Path;

/// Valid time of the earlier analysis in every test.
const START_SECONDS: i64 = 1_700_000_000;
const VALID: u32 = 2;
const FRACTION: u32 = 4;
const NONFINITE_QUERY: u32 = 5;
const SIGNED_CELL: u32 = 3;
const DOMAIN: u32 = 6;
const UNUSABLE_CORNER: u32 = 8;
const NONFINITE_RESULT: u32 = 9;
/// Fixture columns u*, w*, 1/L and mixing height.
type Node = [f32; 4];

#[derive(Deserialize)]
struct DeviceRegistration {
    cases: BTreeMap<String, DeviceCase>,
}

#[derive(Deserialize)]
struct DeviceCase {
    inverse_obukhov_per_m: Vec<f64>,
    bounds: Vec<[f64; 3]>,
}

fn fixture(name: &str) -> String {
    let folder = "fixtures/turbulence/particle-pbl-113-v1";
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join(folder)
        .join(name);
    std::fs::read_to_string(path).unwrap()
}

/// Grids of two analyses on the host, in the index order of `PblBuffers`.
#[derive(Clone)]
struct Analyses {
    shape: (usize, usize),
    interval_s: i64,
    nodes: [Vec<Node>; 2],
}

impl Analyses {
    /// Other values in every node, all of them usable.
    fn distinct(shape: (usize, usize)) -> Self {
        let nodes = [0.0_f32, 1.0].map(|analysis| {
            (0..shape.0 * shape.1)
                .map(|cell| {
                    let step = cell as f32 + 40.0 * analysis;
                    let sign = if cell % 2 == 0 { 1.0 } else { -1.0 };
                    [
                        0.1 + 0.013 * step,
                        0.02 * step,
                        sign * 0.001 * (step + 1.0),
                        300.0 + 11.0 * step,
                    ]
                })
                .collect()
        });
        Self {
            shape,
            interval_s: 3_600,
            nodes,
        }
    }

    fn cell(&self, x: usize, y: usize) -> usize {
        x * self.shape.1 + y
    }

    fn upload(&self, ctx: &GpuContext) -> [PblBuffers; 2] {
        self.nodes.each_ref().map(|nodes| {
            let mut state = PblState::new(self.shape.0, self.shape.1);
            let grids = [
                &mut state.ustar,
                &mut state.wstar,
                &mut state.oli,
                &mut state.hmix,
            ];
            for (field, grid) in grids.into_iter().enumerate() {
                for (value, node) in grid.iter_mut().zip(nodes) {
                    *value = node[field];
                }
            }
            PblBuffers::from_state(ctx, &state).unwrap()
        })
    }

    fn grid(&self) -> HorizontalGrid {
        HorizontalGrid {
            nx: self.shape.0,
            ny: self.shape.1,
            xlon0_deg: 5.0,
            ylat0_deg: 45.0,
            dx_deg: 0.25,
            dy_deg: 0.25,
            longitude_domain: LongitudeDomain::Minus180To180,
        }
    }

    fn valid_epoch_seconds(&self) -> [i64; 2] {
        [START_SECONDS, START_SECONDS + self.interval_s]
    }
}

/// Resolved time `after` seconds behind the earlier analysis.
fn bracket(analyses: &Analyses, after: i64) -> TemporalBracket {
    let [lower, upper] = analyses.valid_epoch_seconds();
    let (dt1, dt2) = (after as f64, (analyses.interval_s - after) as f64);
    TemporalBracket {
        field_id: FieldId::SurfacePressure,
        sampling_basis: InstantaneousSamplingBasis::InstantaneousState,
        request: RequestedSampleTime::new(Calendar::Gregorian, lower + after),
        application: TemporalApplication::LinearInterior,
        source_timestamps: SourceTimestamps {
            lower_epoch_seconds: lower,
            upper_epoch_seconds: upper,
        },
        weights: TemporalWeights {
            dt1_seconds: dt1,
            dt2_seconds: dt2,
            inverse_span_per_second: 1.0 / (dt1 + dt2),
        },
        lower_index: 0,
        upper_index: 1,
        calendar: Calendar::Gregorian,
        element_count: analyses.nodes[0].len(),
        series_timestamps_epoch_seconds: vec![lower, upper],
    }
}

fn particle(cell: [i32; 2], fraction: [f32; 2]) -> Particle {
    Particle::new(&ParticleInit {
        cell_x: cell[0],
        cell_y: cell[1],
        pos_x: fraction[0],
        pos_y: fraction[1],
        pos_z: 50.0,
        mass: [1.0; MAX_SPECIES],
        release_point: 0,
        class: 0,
        time: 0,
    })
}

/// Everything that one context keeps.
struct Bench<'ctx> {
    ctx: &'ctx GpuContext,
    queries: ResidentQueryKernels<'ctx>,
    sampler: PblSampler,
}

/// Shared word, reason and values of each lane.
#[derive(Debug, PartialEq)]
struct Sampled {
    fatal: u32,
    reasons: Vec<u32>,
    values: Vec<Node>,
}

impl<'ctx> Bench<'ctx> {
    fn new(ctx: &'ctx GpuContext) -> Self {
        Self {
            ctx,
            queries: ResidentQueryKernels::new(ctx).unwrap(),
            sampler: PblSampler::new(ctx).unwrap(),
        }
    }

    /// Particles -> #171 lanes -> sampler, in one encoder.
    fn sample(&self, analyses: &Analyses, after: i64, particles: &[Particle]) -> Sampled {
        self.sample_grids(analyses, &analyses.upload(self.ctx), after, particles)
    }

    fn sample_grids(
        &self,
        analyses: &Analyses,
        grids: &[PblBuffers; 2],
        after: i64,
        particles: &[Particle],
    ) -> Sampled {
        let ctx = self.ctx;
        let count = u32::try_from(particles.len()).unwrap();
        let grid = analyses.grid();
        let batch = ResidentQueryBatch::new(ctx, &grid, count, count).unwrap();
        let output = PblSamples::new(ctx, count).unwrap();
        let population = ParticleBuffers::from_particles(ctx, particles);
        let mut encoder = ctx.device.create_command_encoder(&Default::default());
        batch
            .encode_particles(ctx, &population, &self.queries, &mut encoder)
            .unwrap();
        let encoded = self
            .sampler
            .encode(
                ctx,
                PblAnalyses {
                    values: grids.each_ref(),
                    grid: &grid,
                    valid_epoch_seconds: analyses.valid_epoch_seconds(),
                },
                &bracket(analyses, after),
                &batch,
                &output,
                &mut encoder,
            )
            .unwrap();
        ctx.submit(encoder.finish()).unwrap();
        wait_for_submitted_work(ctx).unwrap();
        let lanes = particles.len();
        let words: Vec<u32> = pollster::block_on(download_buffer_typed(
            ctx,
            encoded.status,
            lanes + 1,
            "reasons",
        ))
        .unwrap();
        let values = pollster::block_on(download_buffer_typed(
            ctx,
            encoded.values,
            lanes,
            "PBL samples",
        ))
        .unwrap();
        Sampled {
            fatal: words[0],
            reasons: words[1..].to_vec(),
            values,
        }
    }
}

/// Input of one original case: grids and `[time, x, y]` of each query.
fn original_input(case: &str) -> (Analyses, Vec<(i64, [f32; 2])>) {
    let text = fixture(&format!("input/{case}.txt"));
    let rows: Vec<Vec<&str>> = text
        .lines()
        .map(|line| line.split_whitespace().collect())
        .collect();
    let number = |word: &str| word.parse::<usize>().unwrap();
    let shape = (number(rows[0][0]), number(rows[0][1]));
    let cells = shape.0 * shape.1;
    let mut analyses = Analyses {
        shape,
        interval_s: rows[0][2].parse().unwrap(),
        nodes: [vec![[0.0; 4]; cells], vec![[0.0; 4]; cells]],
    };
    for (index, row) in rows[1..=2 * cells].iter().enumerate() {
        // The file runs x fastest.
        let (memory, cell) = (index / cells, index % cells);
        let target = analyses.cell(cell % shape.0, cell / shape.0);
        for (value, word) in analyses.nodes[memory][target].iter_mut().zip(row) {
            *value = word.parse().unwrap();
        }
    }
    let points = &rows[2 * cells + 2..];
    assert_eq!(points.len(), number(rows[2 * cells + 1][0]));
    let queries = points
        .iter()
        .map(|row| {
            let position = [row[1].parse().unwrap(), row[2].parse().unwrap()];
            (row[0].parse().unwrap(), position)
        })
        .collect();
    (analyses, queries)
}

/// u*, w*, L and mixing height of each query, as the original returned them.
fn original_output(case: &str) -> Vec<Node> {
    fixture(&format!("output/{case}.txt"))
        .lines()
        .map(|line| {
            let words: Vec<&str> = line.split_whitespace().skip(5).collect();
            let words: [&str; 4] = words.try_into().unwrap();
            words.map(|word| f32::from_bits(u32::from_str_radix(word, 16).unwrap()))
        })
        .collect()
}

/// The registered criterion of P6a.
#[test]
fn test_pbl_sample_original_queries_meet_registered_rule() {
    let ctx = pollster::block_on(GpuContext::new()).expect("#113 requires WGSL execution");
    let bench = Bench::new(&ctx);
    let registration: DeviceRegistration =
        serde_json::from_str(&fixture("device-registration.json")).unwrap();
    assert_eq!(registration.cases.len(), 6);
    let mut compared = 0;
    for (case, rule) in &registration.cases {
        let (analyses, queries) = original_input(case);
        let original = original_output(case);
        assert_eq!(original.len(), queries.len());
        assert_eq!(rule.bounds.len(), queries.len());
        let mut times: Vec<i64> = queries.iter().map(|query| query.0).collect();
        times.sort_unstable();
        times.dedup();
        let mut largest_share = [0.0_f64; 3];
        for time in times {
            let numbers: Vec<usize> = (0..queries.len())
                .filter(|&n| queries[n].0 == time)
                .collect();
            let particles: Vec<Particle> = numbers
                .iter()
                .map(|&n| {
                    let position = queries[n].1;
                    particle(
                        position.map(|p| p as i32),
                        position.map(|p| p - (p as i32) as f32),
                    )
                })
                .collect();
            let device = bench.sample(&analyses, time, &particles);
            assert_eq!(device.fatal, 0, "{case} at {time} s");
            for (lane, &n) in numbers.iter().enumerate() {
                let label = format!("{case}, query {}", n + 1);
                assert_eq!(device.reasons[lane], VALID, "{label}");
                let (sampled, original) = (device.values[lane], original[n]);
                let expected = [
                    f64::from(original[0]),
                    f64::from(original[1]),
                    rule.inverse_obukhov_per_m[n],
                ];
                for field in 0..3 {
                    let difference = (f64::from(sampled[field]) - expected[field]).abs();
                    let bound = rule.bounds[n][field];
                    assert!(
                        difference <= bound,
                        "{label}, field {field}: {sampled:?} against {expected:?}"
                    );
                    if bound > 0.0 {
                        largest_share[field] = largest_share[field].max(difference / bound);
                    }
                }
                assert_eq!(sampled[3].to_bits(), original[3].to_bits(), "{label}");
                compared += 1;
            }
        }
        println!("{case}: largest share of the bound for u*, w*, 1/L: {largest_share:.3?}");
    }
    assert_eq!(compared, 162);
    println!(
        "PBL-SAMPLE-113: {}",
        serde_json::json!(GpuAdapterEvidence::from_context(&ctx))
    );
}

/// A lane on a node takes the bits of the analysis at its time.
#[test]
fn test_pbl_sample_node_at_analysis_time_keeps_bits() {
    let ctx = pollster::block_on(GpuContext::new()).expect("#113 requires WGSL execution");
    let bench = Bench::new(&ctx);
    let analyses = Analyses::distinct((3, 4));
    let particles: Vec<Particle> = (0..12)
        .map(|n| particle([n / 4, n % 4], [0.0, 0.0]))
        .collect();
    for (analysis, after) in [(0, 0), (1, analyses.interval_s)] {
        let device = bench.sample(&analyses, after, &particles);
        assert_eq!((device.fatal, &device.reasons), (0, &vec![VALID; 12]));
        for (sampled, node) in device.values.iter().zip(&analyses.nodes[analysis]) {
            assert_eq!(sampled[..3], node[..3]);
        }
    }
}

/// Every refusal has its reason, sets the shared word and leaves the other lanes as they are.
#[test]
fn test_pbl_sample_invalid_lane_fails_batch() {
    let ctx = pollster::block_on(GpuContext::new()).expect("#113 requires WGSL execution");
    let bench = Bench::new(&ctx);
    let analyses = Analyses::distinct((3, 4));
    let mut good = [
        particle([0, 0], [0.25, 0.5]),
        particle([1, 2], [0.75, 0.125]),
        particle([2, 3], [0.0, 0.0]),
    ];
    // An ended particle may hold anything. It is no error.
    let mut ended = particle([-7, 90], [f32::NAN, 2.0]);
    ended.deactivate();
    let clean = bench.sample(&analyses, 900, &[&good[..1], &[ended], &good[1..]].concat());
    assert_eq!(
        (clean.fatal, &clean.reasons),
        (0, &vec![VALID, 0, VALID, VALID])
    );
    assert_eq!(clean.values[1], [0.0; 4]);

    let mut infinite_height = particle([0, 0], [0.5, 0.5]);
    infinite_height.pos_z = f32::INFINITY;
    for (bad, reason) in [
        (particle([0, 0], [f32::NAN, 0.5]), NONFINITE_QUERY),
        (particle([0, 0], [0.5, f32::INFINITY]), NONFINITE_QUERY),
        (infinite_height, NONFINITE_QUERY),
        (particle([-1, 0], [0.5, 0.5]), SIGNED_CELL),
        (particle([0, -1], [0.5, 0.5]), SIGNED_CELL),
        (particle([0, 0], [1.0, 0.5]), FRACTION),
        (particle([0, 0], [0.5, -0.25]), FRACTION),
        (particle([3, 0], [0.0, 0.0]), DOMAIN),
        (particle([0, 4], [0.0, 0.0]), DOMAIN),
        (particle([2, 0], [0.25, 0.0]), DOMAIN),
        (particle([0, 3], [0.0, 0.25]), DOMAIN),
    ] {
        let device = bench.sample(&analyses, 900, &[&good[..1], &[bad], &good[1..]].concat());
        assert_ne!(device.fatal, 0, "reason {reason}");
        assert_eq!(device.reasons, [VALID, reason, VALID, VALID]);
        assert_eq!(device.values[1], [0.0; 4]);
        for lane in [0, 2, 3] {
            assert_eq!(device.values[lane], clean.values[lane]);
        }
    }

    // A batch without any active lane has nothing to refuse.
    good.iter_mut().for_each(Particle::deactivate);
    let empty = bench.sample(&analyses, 900, &good);
    assert_eq!((empty.fatal, empty.reasons), (0, vec![0; 3]));
}

/// Each of the four values must be usable at all eight nodes, whatever its weight is.
#[test]
fn test_pbl_sample_unusable_corner_is_refused() {
    let ctx = pollster::block_on(GpuContext::new()).expect("#113 requires WGSL execution");
    let bench = Bench::new(&ctx);
    let analyses = Analyses::distinct((3, 4));
    // Lane 0 uses the changed nodes, lane 1 does not.
    let particles = [particle([0, 0], [0.0, 0.0]), particle([1, 2], [0.5, 0.5])];
    let unusable = [
        (0, f32::NAN),
        (0, 0.0),
        (0, -0.1),
        (1, f32::INFINITY),
        (1, -0.1),
        (2, f32::NAN),
        (2, f32::NEG_INFINITY),
        (3, f32::NAN),
        (3, 0.0),
        (3, -1.0),
    ];
    for analysis in 0..2 {
        for [x, y] in [[0, 0], [1, 0], [0, 1], [1, 1]] {
            for (field, value) in unusable {
                let mut changed = analyses.clone();
                let cell = changed.cell(x, y);
                changed.nodes[analysis][cell][field] = value;
                // At this time and place only one node has a weight.
                let device = bench.sample(&changed, 0, &particles);
                let label = format!("analysis {analysis}, node {x} {y}, field {field}: {value}");
                assert_ne!(device.fatal, 0, "{label}");
                assert_eq!(device.reasons, [UNUSABLE_CORNER, VALID], "{label}");
                assert_eq!(device.values[0], [0.0; 4], "{label}");
            }
        }
    }

    // Zero is a value of w* and of 1/L.
    let mut neutral = analyses.clone();
    for node in neutral.nodes.iter_mut().flatten() {
        [node[1], node[2]] = [0.0; 2];
    }
    let device = bench.sample(&neutral, 900, &particles);
    assert_eq!((device.fatal, device.reasons), (0, vec![VALID; 2]));
    assert!(device.values.iter().all(|v| v[1..3] == [0.0; 2]));

    // Grids that nobody derived hold zeros.
    let unwritten = [0, 1].map(|_| PblBuffers::from_state(&ctx, &PblState::new(3, 4)).unwrap());
    let device = bench.sample_grids(&analyses, &unwritten, 900, &particles);
    assert_ne!(device.fatal, 0);
    assert_eq!(device.reasons, [UNUSABLE_CORNER; 2]);
}

/// Finite nodes whose blend leaves binary32.
#[test]
fn test_pbl_sample_nonfinite_result_is_refused() {
    let ctx = pollster::block_on(GpuContext::new()).expect("#113 requires WGSL execution");
    let bench = Bench::new(&ctx);
    let mut analyses = Analyses::distinct((2, 2));
    for node in analyses.nodes.iter_mut().flatten() {
        node[1] = f32::MAX;
    }
    let device = bench.sample(&analyses, 900, &[particle([0, 0], [0.5, 0.5])]);
    assert_ne!(device.fatal, 0);
    assert_eq!(device.reasons, [NONFINITE_RESULT]);
}

/// Resources that do not belong together are refused before anything is encoded.
#[test]
fn test_pbl_sample_foreign_resources_are_refused() {
    let ctx = pollster::block_on(GpuContext::new()).expect("#113 requires WGSL execution");
    let other = pollster::block_on(GpuContext::new()).expect("#113 requires WGSL execution");
    let analyses = Analyses::distinct((3, 4));
    let grid = analyses.grid();
    let own = analyses.upload(&ctx);
    let foreign = analyses.upload(&other);
    let transposed = Analyses::distinct((4, 3)).upload(&ctx);
    let samplers = [&ctx, &other].map(|c| PblSampler::new(c).unwrap());
    let outputs = [&ctx, &other].map(|c| PblSamples::new(c, 2).unwrap());
    let batches = [&ctx, &other].map(|c| ResidentQueryBatch::new(c, &grid, 2, 2).unwrap());
    let time = bracket(&analyses, 900);
    let valid = PblAnalyses {
        values: own.each_ref(),
        grid: &grid,
        valid_epoch_seconds: analyses.valid_epoch_seconds(),
    };
    let encode = |sampler: &PblSampler, analyses, time: &TemporalBracket, batch, output| {
        let mut encoder = ctx.device.create_command_encoder(&Default::default());
        sampler
            .encode(&ctx, analyses, time, batch, output, &mut encoder)
            .map(|_| ())
            .map_err(|error| error.to_string())
    };
    let refused = |result: Result<(), String>, reason: &str| {
        let error = result.expect_err(reason);
        assert!(error.contains(reason), "{error}");
    };
    encode(&samplers[0], valid, &time, &batches[0], &outputs[0]).unwrap();

    let device = "device ownership";
    refused(
        encode(&samplers[1], valid, &time, &batches[0], &outputs[0]),
        device,
    );
    refused(
        encode(&samplers[0], valid, &time, &batches[1], &outputs[0]),
        device,
    );
    refused(
        encode(&samplers[0], valid, &time, &batches[0], &outputs[1]),
        device,
    );
    for values in [[&foreign[0], &own[1]], [&own[0], &foreign[1]]] {
        let mixed = PblAnalyses { values, ..valid };
        refused(
            encode(&samplers[0], mixed, &time, &batches[0], &outputs[0]),
            device,
        );
    }

    let mut shifted = grid.clone();
    shifted.xlon0_deg += 0.25;
    let moved = PblAnalyses {
        grid: &shifted,
        ..valid
    };
    let turned = PblAnalyses {
        values: [&own[0], &transposed[1]],
        ..valid
    };
    for other_grid in [moved, turned] {
        refused(
            encode(&samplers[0], other_grid, &time, &batches[0], &outputs[0]),
            "query grid",
        );
    }

    let small = PblSamples::new(&ctx, 1).unwrap();
    refused(
        encode(&samplers[0], valid, &time, &batches[0], &small),
        "sample capacity",
    );
    assert!(PblSamples::new(&ctx, 0).is_err());

    let [first, second] = valid.valid_epoch_seconds;
    for valid_epoch_seconds in [[first, second + 1], [first - 1, second], [second, first]] {
        let later = PblAnalyses {
            valid_epoch_seconds,
            ..valid
        };
        refused(
            encode(&samplers[0], later, &time, &batches[0], &outputs[0]),
            "other analyses",
        );
    }

    let mut global = grid.clone();
    global.dx_deg = 120.0;
    let periodic = ResidentQueryBatch::new(&ctx, &global, 2, 2).unwrap();
    let around = PblAnalyses {
        grid: &global,
        ..valid
    };
    refused(
        encode(&samplers[0], around, &time, &periodic, &outputs[0]),
        "no wrap in x",
    );
}
