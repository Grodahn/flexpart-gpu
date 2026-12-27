//! #625 package C: both fields sampled on the device at the original positions and times.
//!
//! The rule is in `sampling-registration.json`, committed before the first device sample.
use super::{gpu_context, original, prepare, quotient_ends, Rule};
use flexpart_gpu::gpu::{
    download_buffer_typed,
    meteorology::{
        resident::{ResidentQueryBatch, ResidentQueryKernels},
        CanonicalGpuField, MeteorologyCompositionKernels, MeteorologyTimeSelection,
    },
    shared_height::SharedHeightPreparer,
    shared_height_density::SharedHeightDensityPreparer,
    GpuContext, ParticleBuffers,
};
use flexpart_gpu::meteorology::{
    temporal::RequestedSampleTime, vertical::reconstruct_vertical_geometry, Calendar,
    HorizontalGrid,
};
use flexpart_gpu::particles::{Particle, ParticleInit};
use original::{load, Case, Sample, CASES};
use serde_json::{json, Value};
use std::sync::Arc;
use wgpu::util::DeviceExt;

/// Columns of `Node` that hold the two fields.
const DENSITY: usize = 3;
const GRADIENT: usize = 4;

struct SamplingRule {
    nodes: Rule,
    rounding: f64,
    quotient_rounding: f64,
}

/// Stored nodes of one sample with their exact weights.
struct Stencil<'a> {
    case: &'a Case,
    nodes: Vec<([usize; 3], f64)>,
}

impl<'a> Stencil<'a> {
    fn new(case: &'a Case, sample: &Sample) -> Self {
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

    fn value(&self, field: usize) -> f64 {
        let node = |key: &[usize; 3]| f64::from(self.case.nodes[&(key[0], key[1], key[2])][field]);
        let total: f64 = self.nodes.iter().map(|(_, weight)| weight).sum();
        let sum: f64 = self.nodes.iter().map(|(key, w)| w * node(key)).sum();
        sum / total
    }

    /// The same sample without the interpolation along one axis of the node key.
    fn only(mut self, selected: impl Fn(&[usize; 3]) -> bool) -> Self {
        self.nodes.retain(|(key, _)| selected(key));
        self
    }
}

impl SamplingRule {
    fn registered() -> Self {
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
    fn allowed(&self, case: &Case, sample: &Sample) -> [f64; 3] {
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
    fn shares(&self, case: &Case, sample: &Sample, actual: [f64; 3]) -> [f64; 3] {
        let expected = [sample.density, sample.gradient, sample.quotient].map(f64::from);
        let allowed = self.allowed(case, sample);
        [0, 1, 2].map(|i| (actual[i] - expected[i]).abs() / allowed[i])
    }
}

/// The rule accepts the exact interpolation and rejects each wrong one. Original values only.
#[test]
fn test_sampling_rule_rejects_wrong_formulations() {
    let rule = SamplingRule::registered();
    for name in CASES {
        let case = load(name);
        for sample in &case.samples {
            let exact = Stencil::new(&case, sample);
            let [density, gradient] = [DENSITY, GRADIENT].map(|field| exact.value(field));
            let shares = rule.shares(&case, sample, [density, gradient, gradient / density]);
            assert!(shares.iter().all(|s| *s <= 1.0), "{name}: {shares:?}");
        }
    }
    let case = load("order");
    let mut rejected = [0; 4];
    for sample in &case.samples {
        let kept = [sample.density, sample.gradient].map(f64::from);
        let first = [kept[0], kept[1], f64::from(sample.quotient_first)];
        rejected[0] += u32::from(rule.shares(&case, sample, first)[2] > 1.0);
        for axis in 0..3 {
            let stencil = Stencil::new(&case, sample);
            let one = stencil.nodes[0].0[axis];
            let wrong = stencil.only(|key| key[axis] == one);
            let [density, gradient] = [DENSITY, GRADIENT].map(|field| wrong.value(field));
            let shares = rule.shares(&case, sample, [density, gradient, gradient / density]);
            rejected[1 + axis] += u32::from(shares[0] > 1.0 && shares[1] > 1.0);
        }
    }
    println!("DENSITY-625 sampling controls [order, time, column, height] rejected={rejected:?}");
    assert!(rejected.iter().all(|count| *count > 0), "{rejected:?}");
}

/// Reads both resident samples of a particle in one pass. The quotient is formed here only.
const CONSUMER: &str = r"
@group(0) @binding(0) var<storage,read> density:array<f32>;
@group(0) @binding(1) var<storage,read> gradient:array<f32>;
@group(0) @binding(2) var<storage,read> density_status:array<u32>;
@group(0) @binding(3) var<storage,read> gradient_status:array<u32>;
@group(0) @binding(4) var<storage,read_write> output:array<vec4<f32>>;
@compute @workgroup_size(1)
fn main(@builtin(global_invocation_id) id:vec3<u32>) {
 let lane=id.x;
 if(density_status[0]!=0u||gradient_status[0]!=0u){return;}
 if(density_status[lane+1u]!=2u||gradient_status[lane+1u]!=2u){return;}
 output[lane]=vec4<f32>(density[lane],gradient[lane],gradient[lane]/density[lane],1.0);
}";
const UNTOUCHED: [f32; 4] = [-999.0; 4];

struct Sampler<'a> {
    ctx: &'a GpuContext,
    kernels: MeteorologyCompositionKernels<'a>,
    resident: ResidentQueryKernels<'a>,
    consumer: wgpu::ComputePipeline,
}

impl<'a> Sampler<'a> {
    fn new(ctx: &'a GpuContext) -> Self {
        let module = ctx.load_shader("#625 consumer of both samples", CONSUMER);
        let consumer = ctx
            .device
            .create_compute_pipeline(&wgpu::ComputePipelineDescriptor {
                label: None,
                layout: None,
                module: &module,
                entry_point: Some("main"),
                compilation_options: Default::default(),
                cache: None,
            });
        Self {
            ctx,
            kernels: MeteorologyCompositionKernels::new(ctx).unwrap(),
            resident: ResidentQueryKernels::new(ctx).unwrap(),
            consumer,
        }
    }

    fn batch(&self, grid: &HorizontalGrid, capacity: u32, active: u32) -> ResidentQueryBatch<'a> {
        ResidentQueryBatch::new(self.ctx, grid, capacity, active).unwrap()
    }

    /// Sample density and gradient, each at its own time, and consume both in the same submission.
    fn run(
        &self,
        (fields, grid): (&[CanonicalGpuField<'_>; 2], &HorizontalGrid),
        particles: &[Particle],
        active: u32,
        times: [i64; 2],
    ) -> (Vec<[f32; 4]>, [Vec<u32>; 2]) {
        let ctx = self.ctx;
        let capacity = u32::try_from(particles.len()).unwrap();
        let mut input = ParticleBuffers::from_particles(ctx, particles);
        input.set_dispatch_count(active as usize);
        let mut encoder = ctx.device.create_command_encoder(&Default::default());
        let mut batches = [0, 1].map(|_| self.batch(grid, capacity, active));
        let mut buffers = Vec::new();
        for ((field, batch), time) in fields.iter().zip(&mut batches).zip(times) {
            let mut plan = field.prepare_resident(ctx, batch, at(time)).unwrap();
            let sample = plan
                .encode_from_particles(ctx, &input, &self.kernels, &self.resident, &mut encoder)
                .unwrap();
            buffers.push([sample.values.clone(), sample.status.clone()]);
        }
        let contents = vec![UNTOUCHED; particles.len()];
        let output = ctx
            .device
            .create_buffer_init(&wgpu::util::BufferInitDescriptor {
                label: Some("#625 consumed samples"),
                contents: bytemuck::cast_slice(&contents),
                usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_SRC,
            });
        let [density, gradient] = [&buffers[0], &buffers[1]];
        let bound = [
            &density[0],
            &gradient[0],
            &density[1],
            &gradient[1],
            &output,
        ];
        let entries: Vec<_> = (0..)
            .zip(bound)
            .map(|(binding, buffer)| wgpu::BindGroupEntry {
                binding,
                resource: buffer.as_entire_binding(),
            })
            .collect();
        let group = ctx.device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: None,
            layout: &self.consumer.get_bind_group_layout(0),
            entries: &entries,
        });
        let mut pass = encoder.begin_compute_pass(&Default::default());
        pass.set_pipeline(&self.consumer);
        pass.set_bind_group(0, &group, &[]);
        pass.dispatch_workgroups(capacity, 1, 1);
        drop(pass);
        ctx.submit(encoder.finish()).unwrap();
        let read = |buffer, count| {
            pollster::block_on(download_buffer_typed::<u32>(
                ctx,
                buffer,
                count,
                "#625 status",
            ))
        };
        let status = [density, gradient].map(|b| read(&b[1], particles.len() + 1).unwrap());
        let output = download_buffer_typed(ctx, &output, particles.len(), "#625 samples");
        (pollster::block_on(output).unwrap(), status)
    }
}

fn at(time: i64) -> MeteorologyTimeSelection {
    MeteorologyTimeSelection::Instantaneous(RequestedSampleTime::new(Calendar::Gregorian, time))
}

fn particle(x: f64, y: f64, height: f32) -> Particle {
    Particle::new(&ParticleInit {
        cell_x: x as i32,
        cell_y: y as i32,
        pos_x: x.fract() as f32,
        pos_y: y.fract() as f32,
        pos_z: height,
        mass: [1.0, 0.0, 0.0, 0.0],
        release_point: 0,
        class: 0,
        time: 0,
    })
}

fn inactive() -> Particle {
    let mut particle = particle(0.0, 0.0, 10.0);
    particle.flags = 0;
    particle
}

/// Prepare a case and lend its two adopted fields.
fn with_fields<T>(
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

#[test]
fn test_resident_samples_match_every_original_sample() {
    let ctx = gpu_context::open().expect("required device execution cannot skip");
    let sampler = Sampler::new(&ctx);
    let rule = SamplingRule::registered();
    let scope = ctx.device.push_error_scope(wgpu::ErrorFilter::Validation);
    let (mut report, mut failures) = (Vec::new(), Vec::new());
    for name in CASES {
        let case = load(name);
        let mut worst = [0.0_f64; 3];
        let grid = &case.snapshots[0].horizontal_grid;
        with_fields(&ctx, &case, |fields| {
            for samples in case.samples.chunk_by(|a, b| a.time == b.time) {
                // One inactive lane between the samples and one behind the active range.
                let mut particles: Vec<_> = samples
                    .iter()
                    .map(|s| particle(s.x, s.y, s.height))
                    .collect();
                particles.insert(1, inactive());
                let active = u32::try_from(particles.len()).unwrap();
                particles.push(particle(0.0, 0.0, 10.0));
                let (mut output, status) =
                    sampler.run((fields, grid), &particles, active, [samples[0].time; 2]);
                for status in status {
                    let mut expected = vec![2; particles.len() + 1];
                    (expected[0], expected[2], expected[particles.len()]) = (0, 0, 0);
                    assert_eq!(status, expected, "{name}");
                }
                assert_eq!(output.pop(), Some(UNTOUCHED));
                assert_eq!(output.remove(1), UNTOUCHED);
                for (sample, actual) in samples.iter().zip(output) {
                    assert_eq!(actual[3], 1.0);
                    let actual = [actual[0], actual[1], actual[2]].map(f64::from);
                    let shares = rule.shares(&case, sample, actual);
                    if !shares.iter().all(|share| *share <= 1.0) {
                        failures.push(format!(
                            "{name} t={} z={}: {shares:?}",
                            sample.time, sample.height
                        ));
                    }
                    worst = [0, 1, 2].map(|i| worst[i].max(shares[i]));
                }
            }
        });
        let count = case.samples.len();
        println!("DENSITY-625 sampling {name}: samples={count} worst_share={worst:.3?}");
        report.push(
            json!({"case": name, "samples": count, "largest_share_of_the_rule":
            {"density": worst[0], "gradient": worst[1], "quotient_at_the_particle": worst[2]}}),
        );
    }
    assert!(pollster::block_on(scope.pop()).is_none());
    let directory = std::path::Path::new("target/ci-gate/density-gradient-gpu");
    std::fs::create_dir_all(directory).unwrap();
    let document = json!({"scope": "resident sampling of both fields; test consumer, no Langevin step",
        "adapter": ctx.device_name(), "software": ctx.is_software_adapter(),
        "revision": original::revision(), "cases": report, "failures": failures});
    std::fs::write(
        directory.join("sampling.json"),
        serde_json::to_vec_pretty(&document).unwrap(),
    )
    .unwrap();
    println!("DENSITY-625 sampling adapter={}", ctx.device_name());
    assert!(failures.is_empty(), "{failures:#?}");
}

/// Each field has its own time. Heights outside the column take the value of its end.
#[test]
fn test_fields_are_sampled_independently_and_clamped_at_the_ends() {
    let ctx = gpu_context::open().unwrap();
    let sampler = Sampler::new(&ctx);
    let case = load("order");
    let grid = &case.snapshots[0].horizontal_grid;
    let top = case.nodes[&(0, 0, case.levels - 1)][0];
    let heights = [0.0, -1.0, top, top + 1000.0, 300.0];
    let particles = heights.map(|z| particle(0.5, 0.25, z));
    with_fields(&ctx, &case, |fields| {
        let run = |times| sampler.run((fields, grid), &particles, 5, times).0;
        let (early, late) = (run([0, 0]), run([case.interval; 2]));
        let mixed = run([0, case.interval]);
        for lane in 0..particles.len() {
            assert!(early[lane][0] != late[lane][0] && early[lane][1] != late[lane][1]);
            assert_eq!(mixed[lane][..2], [early[lane][0], late[lane][1]]);
        }
        for output in [early, late] {
            assert_eq!(output[1], output[0], "below the ground");
            assert_eq!(output[3], output[2], "above the top");
        }
    });
}

/// A rejected lane stops the consumer for the whole batch, and foreign resources never reach it.
#[test]
fn test_unusable_queries_and_foreign_grids_publish_nothing() {
    const DOMAIN: u32 = 6;
    const NONFINITE: u32 = 5;
    let ctx = gpu_context::open().unwrap();
    let sampler = Sampler::new(&ctx);
    let case = load("relief");
    let grid = &case.snapshots[0].horizontal_grid;
    with_fields(&ctx, &case, |fields| {
        for (bad, reason) in [
            (particle(5.0, 0.0, 10.0), DOMAIN),
            (particle(0.0, 0.0, f32::NAN), NONFINITE),
        ] {
            let particles = [particle(0.5, 0.5, 10.0), bad];
            let (output, status) = sampler.run((fields, grid), &particles, 2, [0; 2]);
            assert_eq!(output, [UNTOUCHED; 2]);
            assert_eq!(status, [[1, 2, reason]; 2].map(Vec::from));
        }
        let mut shifted = grid.clone();
        shifted.xlon0_deg += 0.25;
        let other = gpu_context::open().unwrap();
        for (device, grid) in [(&ctx, &shifted), (&other, grid)] {
            let mut batch = ResidentQueryBatch::new(device, grid, 2, 2).unwrap();
            for field in fields {
                assert!(field.prepare_resident(&ctx, &mut batch, at(0)).is_err());
            }
        }
        let mut batch = sampler.batch(grid, 2, 2);
        let outside = at(case.interval + 1);
        assert!(fields[1]
            .prepare_resident(&ctx, &mut batch, outside)
            .is_err());
    });
}
