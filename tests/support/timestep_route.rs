//! Diagnostic route of the #630 timestep comparison: one outer interval with its own local steps.
//!
//! The kernel is the text of the production turbulence kernel with a loop over the local steps of
//! one outer interval. [`route_source`] names every changed line and fails if the production text
//! is another one, so the route cannot keep an old copy of the physics. `timestep_route.wgsl` holds
//! the time levels, the random number address and the record layout.
//!
//! Validation only. It selects no production scheduler and changes no production limit: the
//! production kernel still has four vertical random numbers.

use bytemuck::{Pod, Zeroable};
use flexpart_gpu::gpu::{
    dispatch_1d, download_buffer_typed, render_shader_with_workgroup_size, runtime_workgroup_size,
    GpuContext, ParticleBuffers, TurbulenceInputs, WorkgroupKernel,
};
use flexpart_gpu::particles::Particle;
use flexpart_gpu::physics::PhiloxKey;
use wgpu::util::DeviceExt;

pub const PRODUCTION_SHADERS: &str = concat!(
    include_str!("../../src/shaders/hanna_profiles.wgsl"),
    include_str!("../../src/shaders/langevin_update.wgsl"),
    include_str!("../../src/shaders/turbulence_lane_inputs.wgsl"),
    include_str!("../../src/shaders/langevin_fused.wgsl"),
);
pub const ROUTE_SHADER: &str = include_str!("timestep_route.wgsl");
/// Counter word 3 of the route. Production turbulence and release sampling start at 0.
pub const RANDOM_DOMAIN: u32 = 1;
const PRESCRIBED: u32 = 1;
const TRACE: u32 = 2;
const COMPLETE: u32 = 1;
const EVENT_WORDS: usize = 16;
const LEDGER_WORDS: usize = 8;
const LOCAL_EVENT: u32 = u32::MAX;

/// Time levels of one arm. Whole seconds, as the original clock.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Schedule {
    pub outer_interval_s: u32,
    pub local_step_s: u32,
    pub substeps: u32,
}

#[derive(Debug, PartialEq, Eq)]
pub enum RouteError {
    InvalidSchedule(Schedule),
    AddressRange { population: u32, blocks: u32 },
    PrescribedNumbers { expected: usize, actual: usize },
    Unfinished { slot: usize },
}

impl Schedule {
    fn validate(self) -> Result<(), RouteError> {
        let valid = self.local_step_s > 0
            && self.local_step_s <= self.outer_interval_s
            && self.substeps > 0;
        valid.then_some(()).ok_or(RouteError::InvalidSchedule(self))
    }

    pub fn local_steps(self) -> u32 {
        self.outer_interval_s.div_ceil(self.local_step_s)
    }

    /// Random numbers of one local step: u, v and one per substep.
    pub fn draws(self) -> u32 {
        2 + self.substeps
    }

    /// Philox blocks of one particle and local step.
    pub fn blocks(self) -> u32 {
        self.draws().div_ceil(4)
    }
}

/// Source of the random numbers of one outer interval.
pub enum Random<'a> {
    Philox {
        key: PhiloxKey,
        outer_index: u32,
    },
    /// `[slot][local step][u, v, substep 0, ...]`
    Prescribed(&'a [f32]),
}

/// Time and work of one particle in one outer interval, counted on the device.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Ledger {
    pub logical_id: u32,
    pub outer_index: u32,
    pub elapsed_s: u32,
    pub local_steps: u32,
    pub substeps: u32,
    pub vertical_numbers: u32,
}

/// Address and raw words behind one random number.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Draw {
    pub counter: [u32; 4],
    pub words: [u32; 2],
    pub component: u32,
    pub normal: f32,
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Event {
    /// Start of a local step. `v` uses the same words as `u`.
    Local {
        elapsed_s: u32,
        used_s: u32,
        u: Draw,
        v_normal: f32,
        height_m: f32,
        sigma_w: f32,
    },
    Substep {
        index: u32,
        duration_s: f32,
        draw: Draw,
        height_before_m: f32,
        height_after_m: f32,
        w_over_sigw: f32,
    },
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub struct TracedEvent {
    pub logical_id: u32,
    pub outer_index: u32,
    pub local_index: u32,
    pub event: Event,
}

pub struct IntervalRun {
    pub ledger: Vec<Ledger>,
    /// Empty without a trace.
    pub events: Vec<TracedEvent>,
}

/// Same layout as `FusedLangevinParams` of the production kernel.
#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
struct KernelParams {
    key: [u32; 2],
    counter: [u32; 4],
    particle_count: u32,
    n_substeps: u32,
    /// The production step length. The route never reads it.
    unused_dt_seconds: f32,
    rho_grad_over_rho: f32,
    gate_workgroups: u32,
    fatal_word: u32,
    pair_stride: u32,
    logical_population: u32,
    pad: [u32; 2],
}

#[repr(C)]
#[derive(Clone, Copy, Pod, Zeroable)]
struct RouteParams {
    outer_interval_s: u32,
    local_step_s: u32,
    outer_index: u32,
    flags: u32,
}

/// The production text with exactly these changes.
pub fn route_source() -> String {
    let mut source = PRODUCTION_SHADERS.replace("\r\n", "\n");
    let mut change = |count: usize, from: &str, to: &str| {
        let found = source.matches(from).count();
        assert_eq!(found, count, "production source changed: {from}");
        source = source.replace(from, to);
    };
    // The local clock around the complete production body, from the Hanna profile on.
    change(
        1,
        "    var hanna = compute_hanna(ust, wst, ol, h_pbl, particle.pos_z);\n",
        "    var elapsed_s = 0u;
    var local_index = 0u;
    var vertical_numbers = 0u;
    while (elapsed_s < route.outer_interval_s) {
    let used_s = min(route.local_step_s, route.outer_interval_s - elapsed_s);
    let dt_local = f32(used_s);
    var hanna = compute_hanna(ust, wst, ol, h_pbl, particle.pos_z);\n",
    );
    change(5, "params.dt_seconds", "dt_local");
    // One new random number per draw instead of two fixed blocks.
    change(
        1,
        "    // --- Horizontal turbulence: one full-dt update ---\n",
        "    let route_u = route_draw(particle_id, stream_index, local_index, 0u);
    let route_v = route_draw(particle_id, stream_index, local_index, 1u);
    route_record(particle_id, local_index, 0u, array<u32, ROUTE_EVENT_WORDS>(
        particle.logical_id, route.outer_index, local_index, ROUTE_LOCAL_EVENT, elapsed_s, used_s,
        route_u.counter.x, route_u.counter.y, route_u.counter.z, route_u.counter.w,
        route_u.words.x, route_u.words.y, bitcast<u32>(route_u.normal), bitcast<u32>(route_v.normal),
        bitcast<u32>(particle.pos_z), bitcast<u32>(hanna.sigw)));\n",
    );
    change(1, "dt_local, eta_uv.x);", "dt_local, route_u.normal);");
    change(1, "dt_local, eta_uv.y);", "dt_local, route_v.normal);");
    change(
        1,
        "            let eta = select_eta_w(sub,\n                eta_w01.x, eta_w01.y, eta_w23.x, eta_w23.y);\n",
        "            let route_w = route_draw(particle_id, stream_index, local_index, 2u + sub);
            let eta = route_w.normal;
            vertical_numbers = vertical_numbers + 1u;\n",
    );
    change(
        1,
        "            particle.cbt = position.sign;\n",
        "            particle.cbt = position.sign;
            route_record(particle_id, local_index, 1u + sub, array<u32, ROUTE_EVENT_WORDS>(
                particle.logical_id, route.outer_index, local_index, sub, bitcast<u32>(dt_sub), route_w.component,
                route_w.counter.x, route_w.counter.y, route_w.counter.z, route_w.counter.w,
                route_w.words.x, route_w.words.y, bitcast<u32>(route_w.normal), bitcast<u32>(z_before),
                bitcast<u32>(particle.pos_z), bitcast<u32>(particle.turb_w)));\n",
    );
    change(
        1,
        "    // Only the changed fields.",
        "    elapsed_s = elapsed_s + used_s;
    local_index = local_index + 1u;
    }
    let route_row = particle_id * ROUTE_LEDGER_WORDS;
    route_ledger[route_row] = particle.logical_id;
    route_ledger[route_row + 1u] = route.outer_index;
    route_ledger[route_row + 2u] = elapsed_s;
    route_ledger[route_row + 3u] = local_index;
    route_ledger[route_row + 4u] = local_index * params.n_substeps;
    route_ledger[route_row + 5u] = vertical_numbers;
    route_ledger[route_row + 6u] = ROUTE_COMPLETE;

    // Only the changed fields.",
    );
    source + &ROUTE_SHADER.replace("\r\n", "\n")
}

pub struct TimestepRoute {
    layout: wgpu::BindGroupLayout,
    pipeline: wgpu::ComputePipeline,
    workgroup_size: u32,
}

impl TimestepRoute {
    pub fn new(ctx: &GpuContext) -> Self {
        let workgroup_size = runtime_workgroup_size(ctx, WorkgroupKernel::Langevin);
        let source = render_shader_with_workgroup_size(&route_source(), workgroup_size);
        let shader = ctx.load_shader("timestep_route_630", &source);
        let entry = |(binding, ty): (u32, wgpu::BufferBindingType)| wgpu::BindGroupLayoutEntry {
            binding,
            visibility: wgpu::ShaderStages::COMPUTE,
            ty: wgpu::BindingType::Buffer {
                ty,
                has_dynamic_offset: false,
                min_binding_size: None,
            },
            count: None,
        };
        let read = wgpu::BufferBindingType::Storage { read_only: true };
        let write = wgpu::BufferBindingType::Storage { read_only: false };
        let uniform = wgpu::BufferBindingType::Uniform;
        // Ten storage buffers. The production samplers need more, so the context already asks for them.
        let types = [
            write, read, read, read, write, read, read, uniform, uniform, read, write, write,
        ];
        let entries: Vec<_> = (0..).zip(types).map(entry).collect();
        let layout = ctx
            .device
            .create_bind_group_layout(&wgpu::BindGroupLayoutDescriptor {
                label: Some("timestep_route_630"),
                entries: &entries,
            });
        let pipeline =
            ctx.create_compute_pipeline("timestep_route_630", &shader, "main", &[&layout]);
        Self {
            layout,
            pipeline,
            workgroup_size,
        }
    }

    /// Advances every particle by one outer interval and returns the time accounting of the device.
    ///
    /// `population` is the complete number of logical IDs, also if the buffer holds a cohort.
    #[allow(clippy::too_many_arguments)]
    pub fn run_interval(
        &self,
        ctx: &GpuContext,
        particles: &ParticleBuffers,
        population: u32,
        pbl: &TurbulenceInputs<'_>,
        schedule: Schedule,
        random: &Random<'_>,
        trace: bool,
    ) -> Result<IntervalRun, RouteError> {
        schedule.validate()?;
        let blocks = schedule.blocks();
        if population.checked_mul(blocks).is_none() {
            return Err(RouteError::AddressRange { population, blocks });
        }
        let slots = particles.particle_count();
        let locals = slots * schedule.local_steps() as usize;
        let expected = locals * schedule.draws() as usize;
        let (key, outer_index, numbers, mut flags) = match *random {
            Random::Philox { key, outer_index } => (key, outer_index, [0.0].as_slice(), 0),
            Random::Prescribed(numbers) if numbers.len() == expected => {
                ([0; 2], 0, numbers, PRESCRIBED)
            }
            Random::Prescribed(numbers) => {
                return Err(RouteError::PrescribedNumbers {
                    expected,
                    actual: numbers.len(),
                })
            }
        };
        if trace {
            flags |= TRACE;
        }
        let events = if trace {
            locals * (1 + schedule.substeps as usize)
        } else {
            0
        };
        let kernel = KernelParams {
            key,
            counter: [0, 0, outer_index, RANDOM_DOMAIN],
            particle_count: u32::try_from(slots).expect("slot count"),
            n_substeps: schedule.substeps,
            unused_dt_seconds: 0.0,
            rho_grad_over_rho: 0.0,
            gate_workgroups: pbl.gate_workgroups(),
            fatal_word: pbl.fatal_word(),
            pair_stride: pbl.pair_stride(),
            logical_population: 1,
            pad: [0; 2],
        };
        let route = RouteParams {
            outer_interval_s: schedule.outer_interval_s,
            local_step_s: schedule.local_step_s,
            outer_index,
            flags,
        };
        let ledger = zeroed(ctx, slots * LEDGER_WORDS);
        let event_buffer = zeroed(ctx, (events * EVENT_WORDS).max(1));
        self.dispatch(
            ctx,
            particles,
            pbl,
            [
                &uniform(ctx, bytemuck::bytes_of(&kernel)),
                &uniform(ctx, bytemuck::bytes_of(&route)),
                &storage(ctx, bytemuck::cast_slice(numbers)),
                &ledger,
                &event_buffer,
            ],
        );
        Ok(IntervalRun {
            ledger: decode_ledger(&read_words(ctx, &ledger, slots * LEDGER_WORDS))?,
            events: if trace {
                read_words(ctx, &event_buffer, events * EVENT_WORDS)
                    .chunks_exact(EVENT_WORDS)
                    .map(decode_event)
                    .collect()
            } else {
                Vec::new()
            },
        })
    }

    fn dispatch(
        &self,
        ctx: &GpuContext,
        particles: &ParticleBuffers,
        pbl: &TurbulenceInputs<'_>,
        own: [&wgpu::Buffer; 5],
    ) {
        assert!(pbl.lanes() >= particles.particle_count(), "PBL lanes");
        let production = [&particles.particle_buffer]
            .into_iter()
            .chain(pbl.bindings());
        let entries: Vec<_> = (0..)
            .zip(production.chain(own))
            .map(|(binding, buffer)| wgpu::BindGroupEntry {
                binding,
                resource: buffer.as_entire_binding(),
            })
            .collect();
        let group = ctx.device.create_bind_group(&wgpu::BindGroupDescriptor {
            label: Some("timestep_route_630"),
            layout: &self.layout,
            entries: &entries,
        });
        let mut encoder = ctx
            .device
            .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
        {
            let mut pass = encoder.begin_compute_pass(&wgpu::ComputePassDescriptor::default());
            pass.set_pipeline(&self.pipeline);
            pass.set_bind_group(0, &group, &[]);
            let count = u32::try_from(particles.particle_count()).expect("slot count");
            dispatch_1d(&mut pass, count, self.workgroup_size);
        }
        ctx.submit_and_wait(encoder.finish()).expect("submission");
    }
}

fn storage(ctx: &GpuContext, contents: &[u8]) -> wgpu::Buffer {
    ctx.device
        .create_buffer_init(&wgpu::util::BufferInitDescriptor {
            label: Some("timestep_route_630"),
            contents,
            usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_SRC,
        })
}

fn uniform(ctx: &GpuContext, contents: &[u8]) -> wgpu::Buffer {
    ctx.device
        .create_buffer_init(&wgpu::util::BufferInitDescriptor {
            label: Some("timestep_route_630"),
            contents,
            usage: wgpu::BufferUsages::UNIFORM,
        })
}

fn zeroed(ctx: &GpuContext, words: usize) -> wgpu::Buffer {
    storage(ctx, bytemuck::cast_slice(&vec![0_u32; words]))
}

fn read_words(ctx: &GpuContext, buffer: &wgpu::Buffer, words: usize) -> Vec<u32> {
    pollster::block_on(download_buffer_typed(ctx, buffer, words, "timestep route"))
        .expect("readback")
}

/// Rejects a slot that the kernel did not finish, for example an inactive one.
pub fn decode_ledger(words: &[u32]) -> Result<Vec<Ledger>, RouteError> {
    words
        .chunks_exact(LEDGER_WORDS)
        .enumerate()
        .map(|(slot, row)| {
            if row[6] != COMPLETE {
                return Err(RouteError::Unfinished { slot });
            }
            Ok(Ledger {
                logical_id: row[0],
                outer_index: row[1],
                elapsed_s: row[2],
                local_steps: row[3],
                substeps: row[4],
                vertical_numbers: row[5],
            })
        })
        .collect()
}

fn decode_event(row: &[u32]) -> TracedEvent {
    let counter = [row[6], row[7], row[8], row[9]];
    let words = [row[10], row[11]];
    let event = if row[3] == LOCAL_EVENT {
        Event::Local {
            elapsed_s: row[4],
            used_s: row[5],
            u: Draw {
                counter,
                words,
                component: 0,
                normal: f32::from_bits(row[12]),
            },
            v_normal: f32::from_bits(row[13]),
            height_m: f32::from_bits(row[14]),
            sigma_w: f32::from_bits(row[15]),
        }
    } else {
        Event::Substep {
            index: row[3],
            duration_s: f32::from_bits(row[4]),
            draw: Draw {
                counter,
                words,
                component: row[5],
                normal: f32::from_bits(row[12]),
            },
            height_before_m: f32::from_bits(row[13]),
            height_after_m: f32::from_bits(row[14]),
            w_over_sigw: f32::from_bits(row[15]),
        }
    };
    TracedEvent {
        logical_id: row[0],
        outer_index: row[1],
        local_index: row[2],
        event,
    }
}

pub fn read_particles(ctx: &GpuContext, buffers: &ParticleBuffers) -> Vec<Particle> {
    pollster::block_on(buffers.download_particles(ctx)).expect("readback")
}
