//! DIAGNOSTIC (#630): several local steps of FLEXPART 11.2 in one synchronization interval, on the
//! device and with the weather of the run.
//!
//! The registered comparison of #630 has nine fixed arms. An arm is a local step inside the unchanged
//! interval of 300 s. Production makes one local step for each interval. This module has the passes of
//! `diagnostic_local_steps.wgsl` and a variant of the production turbulence kernel; the forward driver
//! puts them around its own samplers and its own transport (`forward/local_steps.rs`).
//!
//! It exists in tests and with the Cargo feature `timestep-diagnostic-630` only. No default, release or
//! workflow build has that feature, so a production program holds neither the code nor an option for it.
//! Rules, alternatives and evidence: `docs/research/timestep-local-steps-630.md`. #685 removes the route
//! when #630 is decided.
//!
//! No formula of the original is written here a second time. The host takes the named lines out of the
//! production texts and changes the kernel at named places. If such a text changes, the route stops with
//! a panic before it has a pipeline.

use super::advection_resident::ResidentTransportStatus;
use super::error_scopes::with_device_errors;
use super::langevin_fused::SHADER_TEMPLATE;
use super::meteorology::{
    resident::{uniform, QueryPass},
    shared_wind::start_wind::{StartWindLanes, StartWindSource},
    MeteorologyCompositionError, SharedHeightTransportBoundary,
};
use super::{render_shader_with_workgroup_size, GpuContext, ParticleBuffers, TurbulenceInputs};
use crate::particle_identity::LogicalParticlePopulation;
use crate::physics::{PhiloxCounter, PhiloxKey};
use bytemuck::{Pod, Zeroable};
use std::fmt::Write as _;

/// Length of the synchronization interval of every arm \[s\].
pub const LOCAL_STEP_INTERVAL_S: u32 = 300;
/// Name of the route in every result.
pub const LOCAL_STEP_ROUTE: &str = "timestep_diagnostic_local_steps_v1";
/// Process of the random numbers, in units of `2^64` behind the counter of the run. Production has 0 to
/// 3 (`ParticlePhiloxProcess`).
const PROCESS: u32 = 4;
/// Bits of a counter for the blocks of one arm.
const ARM_SHIFT: u32 = 48;

/// One registered fixed arm of #630.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct LocalStepArm {
    /// Name in the registration.
    pub id: &'static str,
    /// Length of a local step \[s\].
    pub local_step_s: u32,
    /// Vertical substeps of a local step.
    pub substeps: u32,
}

const fn arm(id: &'static str, local_step_s: u32, substeps: u32) -> LocalStepArm {
    LocalStepArm {
        id,
        local_step_s,
        substeps,
    }
}

/// The nine arms of `docs/research/turbulence-timestep-630-registration.md`. There are no others.
pub const LOCAL_STEP_ARMS: [LocalStepArm; 9] = [
    arm("Baseline", 300, 4),
    arm("A", 300, 10),
    arm("B", 300, 20),
    arm("C", 60, 4),
    arm("D", 20, 4),
    arm("H300", 150, 4),
    arm("H60", 30, 4),
    arm("H20", 10, 4),
    arm("M60", 30, 2),
];

impl LocalStepArm {
    /// The arm with this name, if the registration has it.
    #[must_use]
    pub fn named(id: &str) -> Option<Self> {
        LOCAL_STEP_ARMS.into_iter().find(|arm| arm.id == id)
    }

    /// Local steps of a complete interval.
    #[must_use]
    pub const fn local_steps(&self) -> u32 {
        LOCAL_STEP_INTERVAL_S / self.local_step_s
    }

    /// Philox blocks of a particle in one local step: two horizontal numbers and one for each substep.
    const fn blocks(&self) -> u32 {
        (2 + self.substeps).div_ceil(4)
    }

    /// Counter of the first particle in a local step of the layer. The kernel adds
    /// `index * blocks + block`.
    ///
    /// # Errors
    /// Rejects a run that is longer than the addresses of one arm.
    pub(crate) fn counter(
        &self,
        initial: PhiloxCounter,
        population: LogicalParticlePopulation,
        interval: u32,
        local_step: u32,
    ) -> Result<PhiloxCounter, MeteorologyCompositionError> {
        let blocks = u128::from(population.count()) * u128::from(self.blocks());
        let step = u128::from(interval) * u128::from(self.local_steps()) + u128::from(local_step);
        if blocks > 1 << 32 || (step + 1) * blocks > 1 << ARM_SHIFT {
            return Err(MeteorologyCompositionError::Unsupported(
                "a diagnostic run beyond the random numbers of its arm",
            ));
        }
        let arm = u128::from(32 * self.local_step_s + self.substeps);
        let offset = (u128::from(PROCESS) << 64) + (arm << ARM_SHIFT) + step * blocks;
        let words = [0, 1, 2, 3].map(|k| u128::from(initial[k]) << (32 * k));
        let counter = words.iter().sum::<u128>().wrapping_add(offset);
        #[allow(clippy::cast_possible_truncation)] // The four words of the counter.
        Ok([0, 32, 64, 96].map(|shift| (counter >> shift) as u32))
    }
}

/// Record of a lane as the device wrote it, `diagnostic_local_step_record.wgsl`.
#[repr(C)]
#[derive(Clone, Copy, Debug, PartialEq, Pod, Zeroable)]
pub(crate) struct LocalStepRecord {
    /// Mean displacement (x, y), turbulent displacement (along, across) \[m\].
    pub(crate) displacement_m: [f32; 4],
    /// Wind of the last local step \[m/s\].
    pub(crate) wind_m_s: [f32; 3],
    /// Mixing height of the interval \[m\].
    pub(crate) mixing_height_m: f32,
    /// State of the layer: along and across velocity \[m/s\] and w/sigw.
    pub(crate) state: [f32; 3],
    /// Height at the start of the interval \[m\].
    pub(crate) start_height_m: f32,
    pub(crate) elapsed_s: u32,
    pub(crate) above_layer_s: u32,
    pub(crate) layer_steps: u32,
    pub(crate) substeps: u32,
    pub(crate) last_step_s: u32,
    progress: u32,
    flags: u32,
    pad: u32,
}

const TAKES_PART: u32 = 1;
const IS_CORRECTED: u32 = 4;

impl LocalStepRecord {
    /// Whether the particle of the lane was active at the start of the interval.
    pub(crate) const fn takes_part(&self) -> bool {
        self.flags & TAKES_PART != 0
    }

    pub(crate) const fn is_corrected(&self) -> bool {
        self.flags & IS_CORRECTED != 0
    }

    /// Whether every pass of the interval took the lane, and the accounts of the arm are complete.
    pub(crate) fn is_complete(&self, arm: LocalStepArm, interval: u32) -> bool {
        self.progress == interval_tag(interval) + 4 * (arm.local_steps() + 1)
            && self.elapsed_s == LOCAL_STEP_INTERVAL_S
            && self.layer_steps * arm.local_step_s + self.above_layer_s == LOCAL_STEP_INTERVAL_S
            && self.substeps == self.layer_steps * arm.substeps
    }
}

/// Progress values of an interval. 4096 is more than 4 phases in the 32 local steps and ends that exist.
const fn interval_tag(interval: u32) -> u32 {
    (interval + 1) * 4096
}

/// Passes of `diagnostic_local_steps.wgsl`, and the kernel, which has no number there.
#[derive(Clone, Copy, Debug)]
#[repr(u32)]
pub(crate) enum LocalStage {
    Begin = 0,
    Admit = 1,
    Advance = 2,
    Finish = 3,
    Predict = 4,
    Correct = 5,
    Close = 6,
    /// Between [`Self::Admit`] and [`Self::Advance`].
    #[cfg(test)]
    Turbulence = 7,
}

/// The part of `source` from the line of `from` up to the one of `to`. Both have to be unique.
fn section(source: &str, from: &str, to: Option<&str>) -> String {
    let source = source.replace("\r\n", "\n");
    let at = |text: &str| {
        assert_eq!(source.matches(text).count(), 1, "production text: {text}");
        source.find(text).expect("counted")
    };
    let end = to.map_or(source.len(), at);
    source[at(from)..end].to_owned()
}

fn replaced(source: String, changes: &[(&str, &str)]) -> String {
    changes.iter().fold(source, |source, (from, to)| {
        assert_eq!(source.matches(from).count(), 1, "production text: {from}");
        source.replace(from, to)
    })
}

const RECORD: &str = include_str!("../shaders/diagnostic_local_step_record.wgsl");

/// Record, the three owners of production rules, then the passes.
fn pass_source() -> String {
    let gate = include_str!("../shaders/pbl_sample_gate.wgsl");
    let height = include_str!("../shaders/above_layer_height.wgsl");
    let sources = [
        section(RECORD, "// DIAGNOSTIC", None),
        section(
            gate,
            "// Smallest wind with a direction",
            Some("fn is_finite("),
        ),
        section(height, "const BELOW_MIXING_HEIGHT", Some("@group(0)")),
        section(
            height,
            "fn mirrored_at_ground(",
            Some("fn predicted_height("),
        ),
        section(
            include_str!("../shaders/diagnostic_local_steps.wgsl"),
            "// DIAGNOSTIC (#630): several",
            None,
        ),
    ];
    with_test_rules(sources.concat())
}

const DRAWS_FROM: &str = "    let block0 = philox4x32_10(";
const DRAWS_TO: &str = "    // --- Horizontal turbulence: one full-dt update ---";
/// Pair `2 k, 2 k + 1` of the draws of a particle. The first two blocks are those of production.
const DRAW_PAIR: &str = "
fn draw_pair(counter: vec4<u32>, offset: u32, pair: u32, key: vec2<u32>) -> vec2<f32> {
    let block = philox4x32_10(counter_add(counter, offset + pair / 2u), key);
    let words = select(block.zw, block.xy, (pair & 1u) == 0u);
    return limited_normals(u32_to_uniform01(words.x), u32_to_uniform01(words.y));
}
";

/// The production kernel with any number of substeps and the record of the lane.
///
/// Profile, update, reflection, substep loop and the use of the lane inputs stay as they are. The
/// production kernel reserves numbers for four substeps.
fn kernel_source() -> String {
    let source = SHADER_TEMPLATE.replace("\r\n", "\n");
    let draws = section(&source, DRAWS_FROM, Some(DRAWS_TO));
    let source = replaced(
        source,
        &[
            (
                &draws,
                "    let draws = stream_index * blocks_needed;
    let eta_uv = draw_pair(base_counter, draws, 0u, key);
    var eta_pair = vec2<f32>(0.0, 0.0);

",
            ),
            (
                "            let eta = select_eta_w(sub,
                eta_w01.x, eta_w01.y, eta_w23.x, eta_w23.y);",
                "            if ((sub & 1u) == 0u) { eta_pair = draw_pair(base_counter, draws, 1u + sub / 2u, key); }
            let eta = select(eta_pair.y, eta_pair.x, (sub & 1u) == 0u);",
            ),
            // The branch without substeps, which no arm has.
            ("rho_grad_over_rho, eta_w01.x);", "rho_grad_over_rho, eta_pair.x);"),
            (
                "@group(0) @binding(7)\nvar<uniform> params: FusedLangevinParams;",
                "@group(0) @binding(7) var<storage, read_write> local_steps: array<LocalStep>;
@group(0) @binding(UNIFORM_BINDING) var<uniform> params: FusedLangevinParams;",
            ),
            (
                "    if (!admit_lane(particle_id, params.gate_workgroups, params.fatal_word)) { return; }",
                "    if (!admit_lane(particle_id, params.gate_workgroups, params.fatal_word)) { return; }
    if (local_steps[particle_id].progress != params._pad1) { refuse_step(params.fatal_word); return; }",
            ),
            (
                "    particles[particle_id].cbt = particle.cbt;",
                "    particles[particle_id].cbt = particle.cbt;
    local_steps[particle_id].progress = params._pad1 + 1u;",
            ),
        ],
    );
    let source = with_test_rules(source);
    let (draw_pair, bindings) = draw_pair_source();
    let mut shader = section(RECORD, "// DIAGNOSTIC", None);
    write!(
        shader,
        "const UNIFORM_BINDING: u32 = {bindings}u;\n{source}{draw_pair}"
    )
    .expect("writing to a string");
    render_shader_with_workgroup_size(&shader, WORKGROUP)
}

/// Workgroup size of [`QueryPass`].
const WORKGROUP: u32 = 64;
/// Storage bindings of the kernel: those of production and the record.
const KERNEL_BINDINGS: [bool; 8] = [false, true, true, true, false, true, true, false];
/// Storage bindings of the passes.
const PASS_BINDINGS: [bool; 9] = [false, false, true, true, false, false, false, true, true];

/// The function that draws the numbers, and the number of the storage bindings of the kernel.
fn draw_pair_source() -> (String, usize) {
    #[cfg(test)]
    if let Some(table) = TEST_LOCAL_NUMBERS.get() {
        return (test_draw_pair(table), KERNEL_BINDINGS.len() + 1);
    }
    (DRAW_PAIR.to_owned(), KERNEL_BINDINGS.len())
}

#[cfg(not(test))]
fn with_test_rules(source: String) -> String {
    source
}

/// Buffers of a step that the passes share with production.
#[derive(Clone, Copy)]
pub(crate) struct LocalStepBuffers<'a> {
    pub(crate) particles: &'a ParticleBuffers,
    pub(crate) run: &'a ResidentTransportStatus,
    /// Heights and status of the run target, number of levels and margin at the model top.
    pub(crate) boundary: &'a SharedHeightTransportBoundary,
    /// Number of the interval in the run.
    pub(crate) interval: u32,
}

/// Random identity of the run.
#[derive(Clone, Copy)]
pub(crate) struct LocalStepRandom {
    pub(crate) key: PhiloxKey,
    pub(crate) initial_counter: PhiloxCounter,
}

/// Lanes and pipelines of the diagnostic route of one run.
///
/// Memory: 104 bytes for each particle slot (record 80, wind 12, its status 12) and a few words.
pub(crate) struct LocalStepRoute {
    arm: LocalStepArm,
    passes: QueryPass,
    kernel: QueryPass,
    records: wgpu::Buffer,
    wind: StartWindLanes,
    /// Stand-in for a buffer that a pass does not use.
    unused: wgpu::Buffer,
    capacity: u32,
    #[cfg(test)]
    test: TestLocalSteps,
}

impl LocalStepRoute {
    /// Allocate the lanes of `capacity` particle slots and build the pipelines.
    /// # Errors
    /// Rejects an arm without a registration, an adapter without the bindings, sizes beyond the device
    /// limits and every device error.
    pub(crate) fn new(
        ctx: &GpuContext,
        capacity: usize,
        arm: LocalStepArm,
    ) -> Result<Self, MeteorologyCompositionError> {
        if !LOCAL_STEP_ARMS.contains(&arm) {
            return Err(MeteorologyCompositionError::Unsupported(
                "a local step that is no registered arm of #630",
            ));
        }
        let capacity = u32::try_from(capacity).map_err(|_| {
            MeteorologyCompositionError::Incompatible(
                "particle slots of the diagnostic local steps",
            )
        })?;
        let words = u64::from(capacity) * (size_of::<LocalStepRecord>() / 4) as u64;
        #[cfg(test)]
        let test = TestLocalSteps::new(ctx, capacity);
        #[cfg(test)]
        let kernel_bindings = [&KERNEL_BINDINGS[..], &vec![true; test.storages()]].concat();
        #[cfg(not(test))]
        let kernel_bindings = KERNEL_BINDINGS;
        let [passes, kernel] = with_device_errors(&ctx.device, || {
            [
                ("diagnostic local steps", pass_source(), &PASS_BINDINGS[..]),
                (
                    "diagnostic local turbulence",
                    kernel_source(),
                    &kernel_bindings[..],
                ),
            ]
            .map(|(label, source, bindings)| QueryPass::new(ctx, label, &source, bindings))
        })
        .map_err(MeteorologyCompositionError::ResidentDevice)?;
        let storage = |words: u64, label| {
            let bytes = words * 4;
            let limits = ctx.device.limits();
            if bytes
                > limits
                    .max_storage_buffer_binding_size
                    .min(limits.max_buffer_size)
            {
                return Err(MeteorologyCompositionError::Unsupported(
                    "particle slots beyond the device limits of the diagnostic local steps",
                ));
            }
            Ok(ctx.device.create_buffer(&wgpu::BufferDescriptor {
                label: Some(label),
                size: bytes,
                usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_SRC,
                mapped_at_creation: false,
            }))
        };
        Ok(Self {
            arm,
            passes,
            kernel,
            records: storage(words.max(1), "diagnostic local step records")?,
            wind: StartWindLanes::new(ctx, capacity, true)?,
            unused: storage(4, "diagnostic local steps without this input")?,
            capacity,
            #[cfg(test)]
            test,
        })
    }

    pub(crate) const fn arm(&self) -> LocalStepArm {
        self.arm
    }

    pub(crate) const fn records(&self) -> &wgpu::Buffer {
        &self.records
    }

    /// Record the wind of a local step at the lanes of the production samplers. The gate replaces the
    /// values of the production pass, and the mean displacement needs them.
    /// # Errors
    /// All errors of the sampler.
    pub(crate) fn encode_wind(
        &self,
        ctx: &GpuContext,
        source: &StartWindSource<'_>,
        queries: &wgpu::Buffer,
        active_count: u32,
        encoder: &mut wgpu::CommandEncoder,
    ) -> Result<(), MeteorologyCompositionError> {
        self.wind
            .encode(ctx, Some(source), queries, active_count, encoder)
    }

    /// Record one pass. `samples` are the boundary-layer values of the gate, `transport` the six wind
    /// components of the transport; only the passes that need them get them.
    #[allow(clippy::too_many_arguments)]
    pub(crate) fn encode_pass(
        &self,
        ctx: &GpuContext,
        stage: LocalStage,
        local_step: u32,
        buffers: LocalStepBuffers<'_>,
        samples: Option<&wgpu::Buffer>,
        transport: Option<&wgpu::Buffer>,
        encoder: &mut wgpu::CommandEncoder,
    ) -> Result<(), MeteorologyCompositionError> {
        let LocalStepBuffers {
            particles,
            run,
            boundary,
            interval,
        } = buffers;
        #[cfg(test)]
        if TestLocalSteps::is_skipped(stage, local_step) {
            return Ok(());
        }
        let params = uniform(
            ctx,
            &[
                self.capacity,
                self.active_count(particles)?,
                super::turbulence_inputs::fatal_word(self.capacity),
                self.workgroups(),
                stage as u32,
                local_step,
                self.arm.local_steps(),
                self.arm.local_step_s,
                LOCAL_STEP_INTERVAL_S,
                self.arm.substeps,
                boundary.levels,
                boundary.top_margin_m.to_bits(),
                interval_tag(interval),
                0,
                0,
                0,
            ],
        );
        let [heights, status] = boundary
            .target
            .resident()
            .map(super::shared_height::PreparedBuffer::read_only);
        self.passes.encode(
            ctx,
            &[
                &particles.particle_buffer,
                &self.records,
                self.wind.winds(),
                self.wind.status(),
                samples.unwrap_or(&self.unused),
                run.buffer(),
                transport.unwrap_or(&self.unused),
                heights,
                status,
                &params,
            ],
            self.capacity,
            encoder,
        );
        #[cfg(test)]
        self.test.trace(ctx, stage, particles, encoder);
        Ok(())
    }

    /// Record the turbulence of a local step for the lanes that the gate left in the layer.
    /// # Errors
    /// Particles without logical identities, and a run beyond the addresses of its arm.
    pub(crate) fn encode_turbulence(
        &self,
        ctx: &GpuContext,
        local_step: u32,
        buffers: LocalStepBuffers<'_>,
        inputs: &TurbulenceInputs<'_>,
        random: LocalStepRandom,
        encoder: &mut wgpu::CommandEncoder,
    ) -> Result<(), MeteorologyCompositionError> {
        let LocalStepBuffers {
            particles,
            interval,
            ..
        } = buffers;
        #[cfg(test)]
        if TestLocalSteps::is_skipped(LocalStage::Turbulence, local_step) {
            return Ok(());
        }
        let population =
            particles
                .logical_population()
                .ok_or(MeteorologyCompositionError::Missing(
                    "logical identities of the particles for the diagnostic local steps",
                ))?;
        let counter = self
            .arm
            .counter(random.initial_counter, population, interval, local_step)?;
        #[cfg(test)]
        let counter = self
            .test
            .counter(random.initial_counter, population, interval)
            .unwrap_or(counter);
        #[allow(clippy::cast_precision_loss)] // At most 300.
        let dt_seconds = self.arm.local_step_s as f32;
        // `FusedLangevinParams` of the production kernel, with the progress of the lanes in a free word.
        let params = uniform(
            ctx,
            &[
                random.key[0],
                random.key[1],
                counter[0],
                counter[1],
                counter[2],
                counter[3],
                self.active_count(particles)?,
                self.arm.substeps,
                dt_seconds.to_bits(),
                0.0_f32.to_bits(),
                inputs.gate_workgroups(),
                inputs.fatal_word(),
                inputs.pair_stride(),
                population.count(),
                interval_tag(interval) + 4 * local_step + 1,
                0,
            ],
        );
        let mut bound = vec![&particles.particle_buffer];
        bound.extend(inputs.bindings());
        bound.push(&self.records);
        #[cfg(test)]
        bound.extend(self.test.numbers());
        bound.push(&params);
        self.kernel.encode(ctx, &bound, self.capacity, encoder);
        Ok(())
    }

    fn active_count(
        &self,
        particles: &ParticleBuffers,
    ) -> Result<u32, MeteorologyCompositionError> {
        u32::try_from(particles.particle_count())
            .ok()
            .filter(|_| particles.capacity() == self.capacity as usize)
            .ok_or(MeteorologyCompositionError::Incompatible(
                "particles of another diagnostic run",
            ))
    }

    /// Workgroups of a complete wind sample.
    fn workgroups(&self) -> u32 {
        let [columns, rows] = super::workgroups_1d(self.capacity, WORKGROUP);
        columns * rows
    }
}

/// What the transport of production borrows in an interval with local steps.
#[derive(Clone, Copy)]
pub(crate) struct LocalStepTransport<'a> {
    pub(crate) route: &'a LocalStepRoute,
    pub(crate) buffers: LocalStepBuffers<'a>,
}

impl LocalStepTransport<'_> {
    /// Record [`LocalStage::Predict`] or [`LocalStage::Correct`] between the stages of the transport.
    /// # Errors
    /// Particles of another run.
    pub(crate) fn encode(
        &self,
        ctx: &GpuContext,
        stage: LocalStage,
        pbl_samples: &wgpu::Buffer,
        transport_winds: &wgpu::Buffer,
        encoder: &mut wgpu::CommandEncoder,
    ) -> Result<(), MeteorologyCompositionError> {
        self.route.encode_pass(
            ctx,
            stage,
            self.route.arm.local_steps(),
            self.buffers,
            Some(pbl_samples),
            Some(transport_winds),
            encoder,
        )
    }
}

#[cfg(test)]
#[path = "timestep_local_steps_test_support.rs"]
mod test_support;
#[cfg(test)]
use test_support::{test_draw_pair, with_test_rules, TestLocalSteps};
#[cfg(test)]
pub(crate) use test_support::{
    TestRule, TEST_LOCAL_NUMBERS, TEST_LOCAL_RULES, TEST_PRODUCTION_COUNTER, TEST_SKIPPED_STAGE,
};

#[cfg(test)]
mod tests {
    use super::*;
    use crate::physics::{LogicalPhiloxLayout, ParticlePhiloxProcess};

    fn value(counter: PhiloxCounter) -> u128 {
        (0..4).fold(0, |sum, k| sum | (u128::from(counter[k]) << (32 * k)))
    }

    /// The registered address, its end, and its distance from every process of production.
    #[test]
    fn test_local_step_addresses_are_disjoint() {
        const INTERVALS: u32 = 12;
        let population = LogicalParticlePopulation::new(1_000).unwrap();
        let initial = [7, u32::MAX, 3, 0];
        let base = value(initial);
        let mut ranges = Vec::new();
        for arm in LOCAL_STEP_ARMS {
            let blocks = u128::from(1_000 * arm.blocks());
            let mut next = None;
            for interval in 0..INTERVALS {
                for local_step in 0..arm.local_steps() {
                    let first = value(
                        arm.counter(initial, population, interval, local_step)
                            .unwrap(),
                    );
                    assert!(next.is_none_or(|next| next == first), "a gap or an overlap");
                    next = Some(first + blocks);
                    if (interval, local_step) == (0, 0) {
                        let tag = u128::from(32 * arm.local_step_s + arm.substeps);
                        assert_eq!(first - base, (4_u128 << 64) + (tag << 48));
                        ranges.push(first..u128::MAX);
                    }
                }
            }
            let range = ranges.last_mut().unwrap();
            range.end = next.unwrap();
            assert!(range.end - range.start <= 1 << 48);
        }
        for process in [
            ParticlePhiloxProcess::Turbulence {
                vertical_substeps: 4,
            },
            ParticlePhiloxProcess::ReleaseSampling,
            ParticlePhiloxProcess::ReleaseTurbulence,
            ParticlePhiloxProcess::AboveLayerTurbulence,
        ] {
            let layout = LogicalPhiloxLayout::new(population, process).unwrap();
            let first = value(layout.step_counter(initial, 0));
            ranges.push(first..first + u128::from(layout.blocks_per_step() * 1_000));
        }
        ranges.sort_by_key(|range| range.start);
        assert!(ranges.windows(2).all(|pair| pair[0].end <= pair[1].start));

        let large = LogicalParticlePopulation::new(1 << 31).unwrap();
        assert!(LOCAL_STEP_ARMS[0].counter(initial, large, 0, 0).is_ok());
        assert!(LOCAL_STEP_ARMS[0]
            .counter(initial, large, 1 << 16, 0)
            .is_err());
        assert!(LOCAL_STEP_ARMS[1].counter(initial, large, 0, 0).is_err());
    }

    /// The names and numbers of the registration, and nothing else.
    #[test]
    fn test_local_step_arms_are_the_registered_ones() {
        let registration: serde_json::Value = serde_json::from_str(include_str!(
            "../../fixtures/turbulence/timestep-local-steps-630-v1/registration.json"
        ))
        .unwrap();
        assert_eq!(registration["interval_s"], LOCAL_STEP_INTERVAL_S);
        let registered = registration["arms"].as_array().unwrap();
        assert_eq!(registered.len(), LOCAL_STEP_ARMS.len());
        for (registered, arm) in registered.iter().zip(LOCAL_STEP_ARMS) {
            assert_eq!(registered["id"], arm.id);
            assert_eq!(registered["local_step_s"], arm.local_step_s);
            assert_eq!(registered["substeps"], arm.substeps);
            assert_eq!(arm.local_steps() * arm.local_step_s, LOCAL_STEP_INTERVAL_S);
            assert_eq!(LocalStepArm::named(arm.id), Some(arm));
        }
        assert_eq!(LocalStepArm::named("adaptive"), None);
    }

    /// Both shaders are built from the production texts without a device.
    #[test]
    fn test_local_step_sources_keep_the_production_rules() {
        let passes = pass_source();
        for rule in ["fn has_wind(", "fn turned(", "fn mirrored_at_ground("] {
            assert_eq!(passes.matches(rule).count(), 1, "{rule}");
        }
        let kernel = kernel_source();
        for rule in [
            "compute_hanna(ust, wst, ol, h_pbl, particle.pos_z)",
            "displace_in_layer(z_before",
            "params.rho_grad_over_rho + density_quotient(particle_id)",
        ] {
            assert_eq!(kernel.matches(rule).count(), 1, "{rule}");
        }
        assert!(!kernel.contains("= select_eta_w("));
        for shader in [passes, kernel] {
            let module = wgpu::naga::front::wgsl::parse_str(&shader).expect("valid WGSL syntax");
            wgpu::naga::valid::Validator::new(
                wgpu::naga::valid::ValidationFlags::all(),
                wgpu::naga::valid::Capabilities::empty(),
            )
            .validate(&module)
            .expect("valid WGSL");
        }
    }
}
