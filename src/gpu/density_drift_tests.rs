//! Density term of the Langevin drift against FLEXPART 11.2 (#625 D). Required adapter.
//!
//! The device prepares density and gradient from the inputs of the original cases, samples the pair at
//! the start height of each pass, checks it in the gate and forms the quotient in the kernel. Nothing
//! returns to the host in between. Rows, bounds and criteria are those of
//! `fixtures/turbulence/density-drift-625-v1`, registered before the first candidate value.
//!
//! Each row is one pass from the original state before it. The four passes of the group `passes` are
//! therefore no evidence for several passes in one step, which #630 owns.
//!
//! The diagnostic kernels differ from the production text in one place: they read the registered
//! random numbers from the mass lanes, which no turbulence kernel reads or writes.

use super::*;
use crate::content_digest::sha256_hex;
use crate::gpu::{
    buffers::wait_for_submitted_work, download_buffer_typed, encode_hanna_params_gpu_with_kernel,
    encode_langevin_fused_gpu,
    encode_update_particles_turbulence_langevin_gpu_with_hanna_output_and_kernel, langevin,
    langevin_fused, render_shader_with_workgroup_size, runtime_workgroup_size, GpuAdapterEvidence,
    GpuCalculationPath, HannaDispatchKernel, HannaParamsOutputBuffer, LangevinDispatchKernel,
    LangevinFusedDispatchKernel, WorkgroupKernel,
};
use crate::meteorology::{temporal::RequestedSampleTime, Calendar};
use crate::particle_identity::LogicalParticlePopulation;
use crate::particles::{Particle, FLAG_ACTIVE};
use crate::pbl::PblState;
use crate::physics::LangevinStep;
use original::{load, Case, Sample};
use rule::{with_fields, SamplingRule, Stencil, DENSITY, GRADIENT};
use serde_json::{json, Value};
use std::collections::{BTreeMap, HashMap};

#[path = "../../tests/support/density_gradient.rs"]
mod original;
#[path = "../../tests/support/density_rule.rs"]
#[allow(dead_code)] // The producer and sampler tests use the other parts.
mod rule;

const FIXTURE: &str = "fixtures/turbulence/density-drift-625-v1";
const DENSITY_CASES: [&str; 4] = ["order", "superadiabatic", "real-lowland", "real-relief"];
const SUBSTEPS: u32 = 4;
/// Rows of one dispatch at most: six heights in four passes.
const CAPACITY: usize = 24;
const KEY: [u32; 2] = [0xDECA_FBAD, 0x1234_5678];

fn fixture(name: &str) -> String {
    let path = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join(FIXTURE);
    std::fs::read_to_string(path.join(name)).expect(name)
}

fn context() -> GpuContext {
    pollster::block_on(GpuContext::new()).expect("#625 requires WGSL execution")
}

/// Density without a start wind: the turbulence alone has no transport that needs a direction.
fn lanes(density: Option<DensitySource<'_>>) -> LaneFields<'_> {
    LaneFields {
        density,
        ..LaneFields::default()
    }
}

/// One pass of the original with its declared input and its registered bounds.
#[derive(Clone)]
struct Row {
    group: String,
    lane: usize,
    pass: usize,
    regime: usize,
    /// Time \[s\] and position \[cells\] of the pair.
    point: [f64; 3],
    step_seconds: f32,
    eta: [f32; 4],
    sign: i32,
    height: f32,
    w: f32,
    density: f32,
    gradient: f32,
    end_sign: i32,
    end_height: f64,
    end_w: f32,
    bound_w: f64,
    bound_height: f64,
}

struct Registration {
    /// u\*, w\*, 1/L and h.
    regimes: Vec<[f32; 4]>,
    rows: Vec<Row>,
}

fn number(value: &Value) -> f32 {
    #[allow(clippy::cast_possible_truncation)] // The driver of the original reads binary32.
    let number = value.as_f64().expect("number") as f32;
    number
}

/// The rows of a density case in all groups with a gradient.
fn registration(name: &str) -> Registration {
    let text: Value = serde_json::from_str(&fixture("registration.json")).unwrap();
    let is_real = name.starts_with("real-");
    let kind = if is_real { "real" } else { "synthetic" };
    // The reduced real cells follow a column that only defines the common heights.
    let first_cell = f64::from(u8::from(is_real));
    let points: Vec<[f64; 3]> =
        serde_json::from_value(text["density"]["points"][kind].clone()).unwrap();
    let eta: Vec<f32> = text["lanes"]["eta"]
        .as_array()
        .unwrap()
        .iter()
        .map(number)
        .collect();
    let regimes = text["regimes"].as_array().unwrap();
    let heights = regimes[0]["start_heights_m"].as_array().unwrap().len();
    let groups: HashMap<&str, &Value> = text["groups"]
        .as_array()
        .unwrap()
        .iter()
        .map(|group| (group["id"].as_str().unwrap(), group))
        .collect();
    let bounds = fixture(&format!("bounds/{name}.txt"));
    let rows = fixture(&format!("output/{name}.txt"))
        .lines()
        .zip(bounds.lines())
        .map(|(row, bound)| {
            let row: Vec<&str> = row.split_whitespace().collect();
            let bound: Vec<&str> = bound.split_whitespace().collect();
            assert_eq!(row[..3], bound[..3], "{name}: rows and bounds");
            let index = |word: &str| word.parse::<usize>().unwrap() - 1;
            let word = |i: usize| f32::from_bits(u32::from_str_radix(row[i], 16).unwrap());
            let (lane, pass) = (index(row[1]), index(row[2]));
            let [time, x, y] = points[lane / heights % points.len()];
            Row {
                group: row[0].into(),
                lane,
                pass,
                regime: lane / (heights * points.len()),
                point: [time, x + first_cell, y],
                step_seconds: number(&groups[row[0]]["local_step_s"]),
                eta: [0, 1, 2, 3].map(|sub| eta[(5 * lane + 4 * pass + sub) % eta.len()]),
                sign: row[3].parse().unwrap(),
                height: word(6),
                w: word(7),
                density: word(8),
                gradient: word(9),
                end_sign: row[4].parse().unwrap(),
                end_height: f64::from_bits(u64::from_str_radix(row[5], 16).unwrap()),
                end_w: word(14),
                bound_w: bound[3].parse().unwrap(),
                bound_height: bound[4].parse().unwrap(),
            }
        })
        .filter(|row| groups[row.group.as_str()]["gradient"] == json!(true))
        .collect();
    let regimes = regimes
        .iter()
        .map(|r| {
            ["ustar_m_s", "wstar_m_s", "inverse_obukhov_per_m", "h_m"].map(|key| number(&r[key]))
        })
        .collect();
    Registration { regimes, rows }
}

impl Registration {
    /// Rows that one dispatch can carry: one time, one boundary layer and one step length.
    fn dispatches(&self) -> Vec<Vec<Row>> {
        let mut dispatches: BTreeMap<_, Vec<Row>> = BTreeMap::new();
        for row in &self.rows {
            let key = (
                row.regime,
                row.point[0].to_bits(),
                row.step_seconds.to_bits(),
            );
            dispatches.entry(key).or_default().push(row.clone());
        }
        dispatches.into_values().collect()
    }
}

/// The start of a pass. The mass lanes hold the random numbers of the diagnostic kernels.
fn particle(row: &Row) -> Particle {
    let mut particle: Particle = bytemuck::Zeroable::zeroed();
    let [_, x, y] = row.point;
    #[allow(clippy::cast_possible_truncation)] // Small exact cells and quarters.
    {
        (particle.cell_x, particle.cell_y) = (x.floor() as i32, y.floor() as i32);
        (particle.pos_x, particle.pos_y) = (x.fract() as f32, y.fract() as f32);
    }
    particle.pos_z = row.height;
    particle.turb_w = row.w;
    particle.cbt = row.sign;
    particle.mass = row.eta;
    particle.flags = FLAG_ACTIVE;
    particle
}

/// Fill the lanes behind the rows with particles that take no part.
fn population(rows: &[Row]) -> Vec<Particle> {
    let mut particles: Vec<_> = rows.iter().map(particle).collect();
    particles.resize(CAPACITY, bytemuck::Zeroable::zeroed());
    particles
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Path {
    Fused,
    Separated,
}

struct Kernels {
    fused: LangevinFusedDispatchKernel,
    hanna: HannaDispatchKernel,
    langevin: LangevinDispatchKernel,
}

impl Kernels {
    fn production(ctx: &GpuContext) -> Self {
        Self {
            fused: LangevinFusedDispatchKernel::new(ctx),
            hanna: HannaDispatchKernel::new(ctx),
            langevin: LangevinDispatchKernel::new(ctx),
        }
    }

    /// The production kernels with the registered random numbers.
    fn prescribed(ctx: &GpuContext) -> Self {
        let mut kernels = Self::production(ctx);
        let size = runtime_workgroup_size(ctx, WorkgroupKernel::Langevin);
        let pipeline = |name, template: &str, layout: &wgpu::BindGroupLayout| {
            let drawn =
                "select_eta_w(sub,\n                eta_w01.x, eta_w01.y, eta_w23.x, eta_w23.y)";
            let template = template.replace("\r\n", "\n");
            assert_eq!(template.matches(drawn).count(), 1, "changed kernel: {name}");
            let source = template.replace(drawn, "particle.mass[sub]");
            let source = render_shader_with_workgroup_size(&source, size);
            let shader = ctx.load_shader(name, &source);
            ctx.create_compute_pipeline(name, &shader, "main", &[layout])
        };
        kernels.fused.pipeline = pipeline(
            "drift fused",
            langevin_fused::SHADER_TEMPLATE,
            &kernels.fused.bind_group_layout,
        );
        kernels.langevin.pipeline = pipeline(
            "drift separated",
            langevin::SHADER_TEMPLATE,
            &kernels.langevin.bind_group_layout,
        );
        kernels
    }

    /// Record the turbulence of a step with these inputs.
    fn encode(
        &self,
        ctx: &GpuContext,
        (path, seconds): (Path, f32),
        particles: &ParticleBuffers,
        inputs: &TurbulenceInputs<'_>,
        encoder: &mut wgpu::CommandEncoder,
    ) {
        let step = LangevinStep {
            n_substeps: SUBSTEPS,
            ..LangevinStep::legacy(seconds, 0.0)
        };
        match path {
            Path::Fused => {
                encode_langevin_fused_gpu(
                    ctx,
                    particles,
                    inputs,
                    step,
                    KEY,
                    [0; 4],
                    &self.fused,
                    encoder,
                )
                .unwrap();
            }
            Path::Separated => {
                let output = HannaParamsOutputBuffer::new(ctx, particles.capacity()).unwrap();
                encode_hanna_params_gpu_with_kernel(
                    ctx,
                    particles,
                    inputs,
                    &output,
                    &self.hanna,
                    encoder,
                )
                .unwrap();
                encode_update_particles_turbulence_langevin_gpu_with_hanna_output_and_kernel(
                    ctx,
                    particles,
                    &output,
                    step,
                    KEY,
                    [0; 4],
                    &self.langevin,
                    encoder,
                )
                .unwrap();
            }
        }
    }
}

fn read<T: bytemuck::Pod>(ctx: &GpuContext, buffer: &wgpu::Buffer, count: usize) -> Vec<T> {
    pollster::block_on(download_buffer_typed(ctx, buffer, count, "drift test")).unwrap()
}

/// What a sampled step leaves.
struct Sampled {
    particles: Vec<Particle>,
    layers: Vec<[f32; 4]>,
    pairs: Vec<[f32; 2]>,
    permit: Vec<u32>,
    is_fatal: bool,
}

/// The prepared fields of one case with the production sampling of a run.
struct Chain<'a> {
    ctx: &'a GpuContext,
    fields: &'a [CanonicalGpuField<'a>; 2],
    sampling: TurbulenceSampling,
    shape: (usize, usize),
}

impl<'a> Chain<'a> {
    fn new(ctx: &'a GpuContext, case: &Case, fields: &'a [CanonicalGpuField<'a>; 2]) -> Self {
        let grid = &case.snapshots[0].horizontal_grid;
        Self {
            ctx,
            fields,
            sampling: TurbulenceSampling::new(ctx, grid, CAPACITY, [true, false]).unwrap(),
            shape: (case.nx, case.ny),
        }
    }

    /// Samplers, gate and turbulence of a step in one submission, without a transport.
    fn run(
        &self,
        kernels: &Kernels,
        step: (Path, f32),
        particles: &ParticleBuffers,
        layer: [f32; 4],
        time: i64,
    ) -> Sampled {
        let ctx = self.ctx;
        let mut state = PblState::new(self.shape.0, self.shape.1);
        state.ustar.fill(layer[0]);
        state.wstar.fill(layer[1]);
        state.oli.fill(layer[2]);
        state.hmix.fill(layer[3]);
        let grids = PblBuffers::from_state(ctx, &state).unwrap();
        let run = ResidentTransportStatus::new(ctx, CAPACITY).unwrap();
        let mut encoder = ctx.device.create_command_encoder(&Default::default());
        let density = DensitySource {
            fields: self.fields,
            time: at(time),
        };
        let source = PblSource::StepTime(&grids);
        self.sampling
            .encode(
                ctx,
                particles,
                &source,
                lanes(Some(density)),
                &run,
                &mut encoder,
            )
            .unwrap();
        let inputs = self.sampling.inputs(&run).unwrap();
        kernels.encode(ctx, step, particles, &inputs, &mut encoder);
        ctx.submit(encoder.finish()).unwrap();
        wait_for_submitted_work(ctx).unwrap();
        let fatal = fatal_word(u32::try_from(CAPACITY).unwrap()) as usize;
        Sampled {
            particles: pollster::block_on(particles.download_particles(ctx)).unwrap(),
            layers: read(ctx, self.sampling.samples.values(), CAPACITY),
            pairs: read(ctx, self.sampling.test_density_pairs(), CAPACITY),
            permit: read(ctx, self.sampling.test_permit(), 2),
            is_fatal: read::<u32>(ctx, run.buffer(), fatal + 1)[fatal] != 0,
        }
    }
}

/// The turbulence alone, with a boundary layer and pairs that the host prescribes.
fn run_prescribed(
    ctx: &GpuContext,
    kernels: &Kernels,
    step: (Path, f32),
    rows: &[Row],
    layers: &[[f32; 4]],
    pairs: &[[f32; 2]],
) -> Vec<Particle> {
    let particles: Vec<_> = rows.iter().map(particle).collect();
    let particles = ParticleBuffers::from_particles(ctx, &particles);
    let lanes = PrescribedPblSamples::with_density(ctx, layers, pairs);
    let mut encoder = ctx.device.create_command_encoder(&Default::default());
    kernels.encode(ctx, step, &particles, &lanes.inputs(), &mut encoder);
    ctx.submit(encoder.finish()).unwrap();
    pollster::block_on(particles.download_particles(ctx)).unwrap()
}

fn at(time: i64) -> MeteorologyTimeSelection {
    MeteorologyTimeSelection::Instantaneous(RequestedSampleTime::new(Calendar::Gregorian, time))
}

#[allow(clippy::cast_possible_truncation)] // Declared whole seconds.
fn time_of(row: &Row) -> i64 {
    row.point[0] as i64
}

/// Used shares of the bounds of w/sigw and height, or `None` for another sign.
fn shares(row: &Row, end: &Particle) -> Option<[f64; 2]> {
    let w = (f64::from(end.turb_w) - f64::from(row.end_w)).abs() / row.bound_w;
    let height = (f64::from(end.pos_z) - row.end_height).abs() / row.bound_height;
    (end.cbt == row.end_sign).then_some([w, height])
}

fn is_inside(row: &Row, end: &Particle) -> bool {
    shares(row, end).is_some_and(|shares| shares.iter().all(|share| *share <= 1.0))
}

fn sample(row: &Row) -> Sample {
    Sample {
        time: time_of(row),
        x: row.point[1],
        y: row.point[2],
        height: row.height,
        density: row.density,
        gradient: row.gradient,
        quotient: row.gradient / row.density,
        quotient_first: f32::NAN,
    }
}

/// The quotient formed on the weather grid and then interpolated, which is the wrong order.
fn quotient_on_grid(case: &Case, row: &Row) -> f32 {
    let nodes = Stencil::new(case, &sample(row)).nodes;
    let quotient: f64 = nodes
        .iter()
        .map(|(key, weight)| {
            let node = &case.nodes[&(key[0], key[1], key[2])];
            weight * f64::from(node[GRADIENT]) / f64::from(node[DENSITY])
        })
        .sum();
    #[allow(clippy::cast_possible_truncation)] // The kernels read binary32.
    let quotient = quotient as f32;
    quotient
}

fn bits(particles: &[Particle]) -> &[u8] {
    bytemuck::cast_slice(particles)
}

/// Rejected rows of each negative control: `[control][regime]`.
type Rejected = BTreeMap<&'static str, [usize; 3]>;

/// Replace the right pairs by those of each wrong rule and count the rows that leave their bounds.
fn count_rejections(
    ctx: &GpuContext,
    kernels: &Kernels,
    step: (Path, f32),
    (case, name): (&Case, &str),
    rows: &[Row],
    layer: [f32; 4],
    rejected: &mut Rejected,
) {
    let original: Vec<_> = rows.iter().map(|r| [r.density, r.gradient]).collect();
    let mut controls = vec![("zero_quotient", vec![NO_DENSITY_TERM; rows.len()])];
    let mut neighbours = original.clone();
    neighbours.rotate_left(1);
    controls.push(("pair_of_another_particle", neighbours));
    if name == "order" {
        let quotients = rows.iter().map(|r| [1.0, quotient_on_grid(case, r)]);
        controls.push(("quotient_on_grid", quotients.collect()));
    }
    if rows[0].group == "passes" {
        let first = |row: &Row| {
            let start = rows.iter().find(|r| r.lane == row.lane && r.pass == 0);
            start.map(|r| [r.density, r.gradient]).expect("first pass")
        };
        controls.push(("start_height_only", rows.iter().map(first).collect()));
    }
    for (control, pairs) in controls {
        let layers = vec![layer; rows.len()];
        let ends = run_prescribed(ctx, kernels, step, rows, &layers, &pairs);
        let count = rows
            .iter()
            .zip(&ends)
            .filter(|(row, end)| !is_inside(row, end))
            .count();
        rejected.entry(control).or_default()[rows[0].regime] += count;
    }
}

/// Every registered pass in both forms of the kernel, and each wrong rule outside the bounds.
#[test]
fn test_density_drift_matches_every_original_pass() {
    let ctx = context();
    let kernels = Kernels::prescribed(&ctx);
    let rule = SamplingRule::registered();
    let scope = ctx.device.push_error_scope(wgpu::ErrorFilter::Validation);
    let (mut report, mut failures) = (Vec::new(), Vec::new());
    let (mut compared, mut equal_words) = (0, 0);
    let mut rejected = Rejected::new();
    for name in DENSITY_CASES {
        let case = load(name);
        let registration = registration(name);
        assert_eq!(registration.rows.len(), 36 * (1 + 1 + 4 + 1), "{name}");
        let mut worst = [0.0_f64; 5];
        with_fields(&ctx, &case, |fields| {
            let chain = Chain::new(&ctx, &case, fields);
            for rows in registration.dispatches() {
                let layer = registration.regimes[rows[0].regime];
                let start = population(&rows);
                for path in [Path::Fused, Path::Separated] {
                    let step = (path, rows[0].step_seconds);
                    let particles = ParticleBuffers::from_particles(&ctx, &start);
                    let done = chain.run(&kernels, step, &particles, layer, time_of(&rows[0]));
                    assert_eq!((done.permit[1], done.is_fatal), (0, false), "{name}");
                    let ends = &done.particles[..rows.len()];
                    for ((row, end), pair) in rows.iter().zip(ends).zip(&done.pairs) {
                        let quotient = pair[1] / pair[0];
                        let actual = [pair[0], pair[1], quotient].map(f64::from);
                        let pair_shares = rule.shares(&case, &sample(row), actual);
                        let end_shares = shares(row, end).unwrap_or([f64::INFINITY; 2]);
                        let all = [pair_shares.as_slice(), &end_shares].concat();
                        if !all.iter().all(|share| *share <= 1.0) {
                            failures.push(format!(
                                "{name} {path:?} {} lane {} pass {}: {all:?}",
                                row.group,
                                row.lane + 1,
                                row.pass + 1
                            ));
                        }
                        for (worst, share) in worst.iter_mut().zip(all) {
                            *worst = worst.max(share);
                        }
                        compared += 1;
                        equal_words += usize::from(
                            end.turb_w.to_bits() == row.end_w.to_bits()
                                && f64::from(end.pos_z).to_bits() == row.end_height.to_bits(),
                        );
                    }
                    // The samples, given back by the host, are the same input.
                    let pairs = &done.pairs[..rows.len()];
                    let layers = &done.layers[..rows.len()];
                    let again = run_prescribed(&ctx, &kernels, step, &rows, layers, pairs);
                    assert!(
                        bits(&again) == bits(ends),
                        "{name} {path:?}: another handoff"
                    );
                    if path == Path::Fused {
                        let case = (&case, name);
                        count_rejections(&ctx, &kernels, step, case, &rows, layer, &mut rejected);
                    }
                }
            }
        });
        println!("DENSITY-DRIFT-625 {name}: worst shares {worst:.3?}");
        report.push(json!({"case": name, "passes": registration.rows.len(),
            "largest_share_of_the_rule": {"density": worst[0], "gradient": worst[1],
                "quotient": worst[2], "w_over_sigw": worst[3], "height": worst[4]}}));
    }
    assert!(pollster::block_on(scope.pop()).is_none());
    let adapter = GpuAdapterEvidence::from_context(&ctx);
    println!(
        "DENSITY-DRIFT-625 compared={compared} equal_words={equal_words} rejected={rejected:?} adapter={}",
        json!(adapter)
    );
    let hash = |text: &str| sha256_hex(text.replace("\r\n", "\n").as_bytes());
    let outputs = DENSITY_CASES.map(|name| hash(&fixture(&format!("output/{name}.txt"))));
    let evidence = json!({
        "scope": "device fields, production samplers and gate, both kernels with prescribed random numbers; \
                  single passes from the original state, no transport and no ensemble",
        "execution": {"calculation_path": GpuCalculationPath::WgslDevice, "adapter": adapter},
        "revision": original::revision(),
        "shader_sha256": {"fused": hash(langevin_fused::SHADER_TEMPLATE), "separated": hash(langevin::SHADER_TEMPLATE)},
        "registration_sha256": hash(&fixture("registration.json")),
        "original_output_sha256": outputs,
        "cases": report, "comparisons": compared, "equal_words": equal_words,
        "rejected_rows_of_the_controls": rejected, "failures": failures,
    });
    let directory = std::path::Path::new("target/ci-gate/density-drift-gpu");
    std::fs::create_dir_all(directory).unwrap();
    let text = serde_json::to_vec_pretty(&evidence).unwrap();
    std::fs::write(directory.join("comparison.json"), text).unwrap();
    assert!(
        failures.is_empty(),
        "{} rows: {:#?}",
        failures.len(),
        &failures[..failures.len().min(10)]
    );
    assert_eq!(compared, 2 * 4 * 252);
    assert_eq!(rejected.len(), 4);
    for (control, regimes) in &rejected {
        assert!(
            regimes.iter().all(|count| *count > 0),
            "{control}: {regimes:?}"
        );
    }
}

/// A population over the whole grid, each particle with its own identity and height.
fn scattered(case: &Case, layer: [f32; 4]) -> Vec<Particle> {
    (0_u8..)
        .take(CAPACITY)
        .map(|index| {
            let mut particle: Particle = bytemuck::Zeroable::zeroed();
            let part = f32::from(index) / 24.0;
            particle.cell_x = i32::from(index) % (i32::try_from(case.nx).unwrap() - 1);
            particle.pos_x = part;
            particle.pos_y = 1.0 - part - 1.0 / 64.0;
            particle.pos_z = part * layer[3];
            (particle.turb_u, particle.turb_v, particle.turb_w) = (0.3, -0.2, part - 0.5);
            particle.flags = FLAG_ACTIVE;
            particle.pad0 = u32::from(index) + 1;
            particle
        })
        .collect()
}

/// The unchanged production kernels give each particle the same bits in every slot order.
#[test]
fn test_density_drift_belongs_to_the_particle_and_not_to_its_slot() {
    let ctx = context();
    let kernels = Kernels::production(&ctx);
    let case = load("order");
    let layer = registration("order").regimes[2];
    let start = scattered(&case, layer);
    let ids = LogicalParticlePopulation::new(CAPACITY as u64).unwrap();
    with_fields(&ctx, &case, |fields| {
        let chain = Chain::new(&ctx, &case, fields);
        for path in [Path::Fused, Path::Separated] {
            let run = |slots: &[Particle]| {
                let particles = ParticleBuffers::from_logical_particles(&ctx, slots, ids).unwrap();
                let done = chain.run(&kernels, (path, 300.0), &particles, layer, 900);
                assert!(!done.is_fatal);
                let mut by_id: Vec<_> = done.particles.into_iter().zip(done.pairs).collect();
                by_id.sort_by_key(|(particle, _)| particle.pad0);
                by_id
            };
            let ordered = run(&start);
            let quotients: std::collections::BTreeSet<_> = ordered
                .iter()
                .map(|(_, pair)| (pair[1] / pair[0]).to_bits())
                .collect();
            assert_eq!(quotients.len(), CAPACITY, "one value for each particle");
            let mut reversed = start.clone();
            reversed.reverse();
            let mut mixed = start.clone();
            mixed.sort_by_key(|p| (p.pad0 * 7) % 25);
            for order in [reversed, mixed] {
                for (a, b) in ordered.iter().zip(run(&order)) {
                    assert_eq!(bits(&[a.0]), bits(&[b.0]), "{path:?}, ID {}", b.0.pad0);
                    assert_eq!(a.1.map(f32::to_bits), b.1.map(f32::to_bits));
                }
            }
        }
    });
}

/// Each sampler that did not run refuses the step, although the other one marks every lane as valid.
#[test]
fn test_density_drift_gate_sees_each_missing_sampler() {
    let ctx = context();
    let kernels = Kernels::production(&ctx);
    let case = load("order");
    let layer = registration("order").regimes[0];
    let start = scattered(&case, layer);
    with_fields(&ctx, &case, |fields| {
        let chain = Chain::new(&ctx, &case, fields);
        for path in [Path::Fused, Path::Separated] {
            let run = |skipped| {
                TEST_SKIPPED_SAMPLER.set(skipped);
                let particles = ParticleBuffers::from_particles(&ctx, &start);
                let done = chain.run(&kernels, (path, 300.0), &particles, layer, 900);
                TEST_SKIPPED_SAMPLER.set(None);
                done
            };
            // The valid step leaves its samples in the buffers. They must not serve the next one.
            assert!(!run(None).is_fatal);
            for skipped in [SkippedSampler::Pbl, SkippedSampler::Density] {
                let done = run(Some(skipped));
                assert!(done.is_fatal && done.permit[1] == 1, "{path:?} {skipped:?}");
                for (before, after) in start.iter().zip(&done.particles) {
                    let mut stopped = *before;
                    stopped.flags &= !FLAG_ACTIVE;
                    assert_eq!(bits(&[stopped]), bits(&[*after]), "{path:?} {skipped:?}");
                }
                assert!(!run(None).is_fatal, "a valid step after {skipped:?}");
            }
        }
    });
}

/// A run has one origin of the density term. The other one is refused before anything is submitted.
#[test]
fn test_density_drift_refuses_a_second_or_changed_source() {
    let ctx = context();
    let case = load("order");
    let layer = [0.3, 0.0, 0.0, 900.0];
    let start = scattered(&case, layer);
    let particles = ParticleBuffers::from_particles(&ctx, &start);
    let run = ResidentTransportStatus::new(&ctx, CAPACITY).unwrap();
    let mut state = PblState::new(case.nx, case.ny);
    state.ustar.fill(layer[0]);
    state.hmix.fill(layer[3]);
    let grids = PblBuffers::from_state(&ctx, &state).unwrap();
    let grid = &case.snapshots[0].horizontal_grid;
    with_fields(&ctx, &case, |fields| {
        let source = |time| DensitySource {
            fields,
            time: at(time),
        };
        let encode = |sampling: &TurbulenceSampling, density: Option<DensitySource<'_>>| {
            let mut encoder = ctx.device.create_command_encoder(&Default::default());
            let pbl = PblSource::StepTime(&grids);
            sampling.encode(&ctx, &particles, &pbl, lanes(density), &run, &mut encoder)
        };
        let [without, with] = [false, true]
            .map(|d| TurbulenceSampling::new(&ctx, grid, CAPACITY, [d, false]).unwrap());
        encode(&without, None).unwrap();
        encode(&with, Some(source(900))).unwrap();
        assert!(encode(&without, Some(source(900))).is_err());
        assert!(encode(&with, None).is_err());
        assert!(
            encode(&with, Some(source(case.interval + 1))).is_err(),
            "outside the bracket"
        );

        // A run without density keeps the exact neutral pair, whatever the host prescribes.
        let neutral: Vec<[f32; 2]> = read(&ctx, without.test_density_pairs(), CAPACITY);
        assert!(neutral.iter().all(|pair| *pair == NO_DENSITY_TERM));

        let prescribed = LangevinStep {
            n_substeps: SUBSTEPS,
            ..LangevinStep::legacy(300.0, 1.0e-4)
        };
        for (sampling, is_admitted) in [(&without, true), (&with, false)] {
            let inputs = sampling.inputs(&run).unwrap();
            let kernels = Kernels::production(&ctx);
            let mut encoder = ctx.device.create_command_encoder(&Default::default());
            let fused = encode_langevin_fused_gpu(
                &ctx,
                &particles,
                &inputs,
                prescribed,
                KEY,
                [0; 4],
                &kernels.fused,
                &mut encoder,
            );
            assert_eq!(fused.is_ok(), is_admitted);
            let output = HannaParamsOutputBuffer::new(&ctx, CAPACITY).unwrap();
            encode_hanna_params_gpu_with_kernel(
                &ctx,
                &particles,
                &inputs,
                &output,
                &kernels.hanna,
                &mut encoder,
            )
            .unwrap();
            let separated =
                encode_update_particles_turbulence_langevin_gpu_with_hanna_output_and_kernel(
                    &ctx,
                    &particles,
                    &output,
                    prescribed,
                    KEY,
                    [0; 4],
                    &kernels.langevin,
                    &mut encoder,
                );
            assert_eq!(separated.is_ok(), is_admitted);
        }
    });
    let other = context();
    with_fields(&other, &case, |foreign| {
        let sampling = TurbulenceSampling::new(&ctx, grid, CAPACITY, [true, false]).unwrap();
        let density = DensitySource {
            fields: foreign,
            time: at(900),
        };
        let mut encoder = ctx.device.create_command_encoder(&Default::default());
        let pbl = PblSource::StepTime(&grids);
        let result = sampling.encode(
            &ctx,
            &particles,
            &pbl,
            lanes(Some(density)),
            &run,
            &mut encoder,
        );
        assert!(result.is_err(), "fields of another device");
    });
}

/// A prescribed value beside neutral lanes is the same input as the pair (1, value) of a lane.
#[test]
fn test_density_drift_keeps_the_prescribed_value_exactly() {
    let ctx = context();
    let kernels = Kernels::production(&ctx);
    let registration = registration("real-relief");
    let rows = &registration.dispatches()[0];
    let layer = registration.regimes[rows[0].regime];
    let value = -1.0e-4;
    for path in [Path::Fused, Path::Separated] {
        let step = (path, rows[0].step_seconds);
        let pairs = vec![[1.0, value]; rows.len()];
        let layers = vec![layer; rows.len()];
        let from_lanes = run_prescribed(&ctx, &kernels, step, rows, &layers, &pairs);
        let particles: Vec<_> = rows.iter().map(particle).collect();
        let particles = ParticleBuffers::from_particles(&ctx, &particles);
        let lanes = PrescribedPblSamples::new(&ctx, &layers);
        let uniform = LangevinStep {
            n_substeps: SUBSTEPS,
            ..LangevinStep::legacy(step.1, value)
        };
        let mut encoder = ctx.device.create_command_encoder(&Default::default());
        if path == Path::Fused {
            encode_langevin_fused_gpu(
                &ctx,
                &particles,
                &lanes.inputs(),
                uniform,
                KEY,
                [0; 4],
                &kernels.fused,
                &mut encoder,
            )
            .unwrap();
        } else {
            let output = HannaParamsOutputBuffer::new(&ctx, rows.len()).unwrap();
            encode_hanna_params_gpu_with_kernel(
                &ctx,
                &particles,
                &lanes.inputs(),
                &output,
                &kernels.hanna,
                &mut encoder,
            )
            .unwrap();
            encode_update_particles_turbulence_langevin_gpu_with_hanna_output_and_kernel(
                &ctx,
                &particles,
                &output,
                uniform,
                KEY,
                [0; 4],
                &kernels.langevin,
                &mut encoder,
            )
            .unwrap();
        }
        ctx.submit(encoder.finish()).unwrap();
        let from_uniform = pollster::block_on(particles.download_particles(&ctx)).unwrap();
        assert!(bits(&from_lanes) == bits(&from_uniform), "{path:?}");
    }
}
