//! Device fields and registered comparison rules of the original density cases (#625).
//!
//! Shared by the tests of producer, samplers and turbulence. The rules are in
//! `device-registration.json` and `sampling-registration.json`, committed before the first device value.
use super::original::{self, Case, Node, Sample};
use flexpart_gpu::gpu::{
    meteorology::CanonicalGpuField, shared_height::*, shared_height_density::*, GpuContext,
};
use flexpart_gpu::meteorology::{vertical::reconstruct_vertical_geometry, Snapshot};
use serde_json::Value;
use std::sync::Arc;

pub struct Rule {
    pub density: f64,
    pub own: f64,
}

impl Rule {
    pub fn registered() -> Self {
        let text = std::fs::read(original::path("device-registration.json")).unwrap();
        let criteria = serde_json::from_slice::<Value>(&text).unwrap()["criteria"].take();
        Self {
            density: criteria["density"]["relative"].as_f64().unwrap(),
            own: criteria["gradient"]["own_relative"].as_f64().unwrap(),
        }
    }

    /// Used share of the allowed density difference.
    pub fn density_share(&self, actual: f32, expected: f32) -> f64 {
        let [actual, expected] = [actual, expected].map(f64::from);
        (actual - expected).abs() / (self.density * expected)
    }

    /// Used share of the allowed gradient difference. `ends` are the rows of the difference quotient.
    pub fn gradient_share(&self, actual: f32, expected: f32, ends: [&Node; 2]) -> f64 {
        let allowed = self.gradient_allowed(expected, ends);
        (f64::from(actual) - f64::from(expected)).abs() / allowed
    }

    pub fn gradient_allowed(&self, expected: f32, ends: [&Node; 2]) -> f64 {
        let [low, high] = ends.map(|row| (f64::from(row[0]), f64::from(row[3])));
        self.density * (low.1 + high.1) / (high.0 - low.0) + self.own * f64::from(expected).abs()
    }
}

/// Rows below and above that the original uses for the gradient of `level`; `None` if not stored.
pub fn quotient_ends(case: &Case, [memory, column, level]: [usize; 3]) -> Option<[&Node; 2]> {
    let centre = level.min(case.levels - 2);
    let row = |k| case.nodes.get(&(memory, column, k));
    Some([row(centre.max(1) - 1)?, row(centre + 1)?])
}

pub struct Prepared {
    pub members: Vec<PreparedSharedHeightDensity>,
}

/// Both analyses of a case against one run target, in one submission.
pub fn prepare(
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

/// Columns of `Node` that hold the two fields.
pub const DENSITY: usize = 3;
pub const GRADIENT: usize = 4;

pub struct SamplingRule {
    pub nodes: Rule,
    pub rounding: f64,
    pub quotient_rounding: f64,
}

/// Stored nodes of one sample with their exact weights.
pub struct Stencil<'a> {
    pub case: &'a Case,
    pub nodes: Vec<([usize; 3], f64)>,
}

impl<'a> Stencil<'a> {
    pub fn new(case: &'a Case, sample: &Sample) -> Self {
        let height = |level| f64::from(case.nodes[&(0, 0, level)][0]);
        let z = f64::from(sample.height);
        let upper = (1..case.levels).find(|k| height(*k) > z);
        let upper = upper.unwrap_or(case.levels - 1);
        let (low, high) = (height(upper - 1), height(upper));
        let axis = |low: usize, upper_weight: f64| {
            [(low, 1.0 - upper_weight), (low + 1, upper_weight)]
                .into_iter()
                .filter(|(_, weight)| *weight != 0.0)
        };
        let cell = |x: f64| axis(x as usize, x.fract());
        let mut nodes = Vec::new();
        for (memory, time) in axis(0, sample.time as f64 / case.interval as f64) {
            for (level, vertical) in axis(upper - 1, (z - low) / (high - low)) {
                for (row, south_north) in cell(sample.y) {
                    for (column, west_east) in cell(sample.x) {
                        let weight = time * vertical * south_north * west_east;
                        nodes.push(([memory, column + case.nx * row, level], weight));
                    }
                }
            }
        }
        Self { case, nodes }
    }

    pub fn value(&self, field: usize) -> f64 {
        let node = |key: &[usize; 3]| f64::from(self.case.nodes[&(key[0], key[1], key[2])][field]);
        let total: f64 = self.nodes.iter().map(|(_, weight)| weight).sum();
        let sum: f64 = self.nodes.iter().map(|(key, w)| w * node(key)).sum();
        sum / total
    }

    /// The same sample without the interpolation along one axis of the node key.
    pub fn only(mut self, selected: impl Fn(&[usize; 3]) -> bool) -> Self {
        self.nodes.retain(|(key, _)| selected(key));
        self
    }
}

impl SamplingRule {
    pub fn registered() -> Self {
        let text = std::fs::read(original::path("sampling-registration.json")).unwrap();
        let criteria = serde_json::from_slice::<Value>(&text).unwrap()["criteria"].take();
        let rounding = |name: &str| criteria[name]["rounding_relative"].as_f64().unwrap();
        Self {
            nodes: Rule::registered(),
            rounding: rounding("sample"),
            quotient_rounding: rounding("quotient"),
        }
    }

    /// Allowed differences of density, gradient and the quotient at the particle.
    pub fn allowed(&self, case: &Case, sample: &Sample) -> [f64; 3] {
        let mut allowed = [0.0; 3];
        for (key, weight) in Stencil::new(case, sample).nodes {
            let node = &case.nodes[&(key[0], key[1], key[2])];
            let ends = quotient_ends(case, key).expect("stored rows of the gradient");
            let tolerances = [
                self.nodes.density * f64::from(node[DENSITY]),
                self.nodes.gradient_allowed(node[GRADIENT], ends),
            ];
            for (field, tolerance) in tolerances.into_iter().enumerate() {
                let value = f64::from(node[DENSITY + field]).abs();
                allowed[field] += weight * (tolerance + self.rounding * value);
            }
        }
        let density = f64::from(sample.density);
        let quotient = f64::from(sample.quotient).abs();
        allowed[2] = (allowed[1] + quotient * allowed[0]) / (density - allowed[0])
            + self.quotient_rounding * quotient;
        allowed
    }

    /// Used shares of the allowed differences.
    pub fn shares(&self, case: &Case, sample: &Sample, actual: [f64; 3]) -> [f64; 3] {
        let expected = [sample.density, sample.gradient, sample.quotient].map(f64::from);
        let allowed = self.allowed(case, sample);
        [0, 1, 2].map(|i| (actual[i] - expected[i]).abs() / allowed[i])
    }
}

/// Prepare a case and lend its two adopted fields.
pub fn with_fields<T>(
    ctx: &GpuContext,
    case: &Case,
    action: impl FnOnce(&[CanonicalGpuField<'_>; 2]) -> T,
) -> T {
    let winds = pollster::block_on(SharedHeightPreparer::new(ctx)).unwrap();
    let densities = pollster::block_on(SharedHeightDensityPreparer::new(ctx)).unwrap();
    let prepared = prepare(ctx, &winds, &densities, &case.snapshots);
    let geometry = case
        .snapshots
        .each_ref()
        .map(|s| reconstruct_vertical_geometry(s).unwrap());
    let views: Vec<_> = geometry.iter().map(|g| g.runtime_view().unwrap()).collect();
    let snapshots: Vec<_> = case.snapshots.iter().collect();
    let density: Vec<_> = prepared.members.into_iter().map(Arc::new).collect();
    let uv: Vec<_> = density.iter().map(|d| Arc::clone(d.uv())).collect();
    let fields =
        CanonicalGpuField::from_shared_height_density(ctx, &snapshots, &views, &uv, &density);
    action(&fields.unwrap())
}
