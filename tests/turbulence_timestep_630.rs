//! Diagnostic timestep route against the original FLEXPART 11.2 `advance` (#630).
//!
//! The route runs one outer interval with its own local steps, see `support/timestep_route.rs`. This
//! target applies the rules of `fixtures/turbulence/timestep-route-630-v1/registration.json` to the
//! nine fixed arms: local steps against the original with the same random numbers, time accounting,
//! random number addresses, observation times and partition independence.
//!
//! Validation only. No arm is compared with another one and no timestep is decided.

#[path = "support/gpu_context.rs"]
mod gpu_context;
#[path = "support/prescribed_pbl.rs"]
mod prescribed_pbl;
#[path = "support/timestep_route.rs"]
mod timestep_route;

use std::collections::{HashMap, HashSet};
use std::path::Path;

use flexpart_gpu::content_digest::sha256_hex;
use flexpart_gpu::gpu::evidence::{
    GpuAdapterEvidence, GpuCalculationPath, GpuExecutionEvidence, GpuExecutionStatus,
};
use flexpart_gpu::gpu::{
    compute_hanna_params_gpu, encode_langevin_fused_gpu, GpuContext, LangevinFusedDispatchKernel,
    ParticleBuffers,
};
use flexpart_gpu::particle_identity::LogicalParticlePopulation;
use flexpart_gpu::particles::{Particle, ParticleInit, MAX_SPECIES};
use flexpart_gpu::pbl::PblState;
use flexpart_gpu::physics::{philox4x32, philox_counter_add, u32_to_uniform01, LangevinStep};
use prescribed_pbl::prescribed_pbl;
use serde_json::{json, Value};
use timestep_route::{
    decode_ledger, read_particles, Draw, Event, IntervalRun, Ledger, Random, RouteError, Schedule,
    TimestepRoute, TracedEvent, PRODUCTION_SHADERS, RANDOM_DOMAIN, ROUTE_SHADER,
};

const FIXTURE: &str = "fixtures/turbulence/timestep-route-630-v1";
const REPORT: &str = "target/ci-gate/timestep-route-630/device.json";
/// Registered #62 tolerances, checked against the registration when it is read.
const HEIGHT_M: f64 = 1.0e-3;
const VELOCITY_M_S: f64 = 1.0e-4;
const RELATIVE: f64 = 1.0e-4;

struct Arm {
    id: String,
    schedule: Schedule,
}

/// One particle state of the original: height, u, v, w/sigw and reflection sign.
#[derive(Debug, Clone, Copy, PartialEq)]
struct State {
    height_m: f32,
    u: f32,
    v: f32,
    w_over_sigw: f32,
    sign: i32,
}

/// One local step of the original.
struct OriginalStep {
    start: State,
    end: State,
    /// `sigw` of the next `hanna` call; turns the carried w/sigw into a velocity [m/s].
    sigw_next: f32,
    numbers: Vec<f32>,
}

struct Registered {
    registration: Value,
    key: [u32; 2],
    outer_interval_s: u32,
    observed_intervals: u32,
    original_intervals: u32,
    /// ust, wst, L, h
    profiles: Vec<[f32; 4]>,
    cells: Vec<usize>,
    declared: Vec<State>,
    canonical: Vec<String>,
    arms: Vec<Arm>,
    /// Arm, ID and interval from one: the local steps in time order.
    original: HashMap<(String, u32, u32), Vec<OriginalStep>>,
}

fn read(path: &str) -> Vec<u8> {
    let path = Path::new(env!("CARGO_MANIFEST_DIR")).join(path);
    std::fs::read(&path).unwrap_or_else(|error| panic!("{}: {error}", path.display()))
}

fn read_json(path: &str) -> Value {
    serde_json::from_slice(&read(path)).expect("JSON")
}

fn integer(value: &Value) -> u32 {
    u32::try_from(value.as_u64().expect("integer")).expect("u32")
}

fn number(value: &Value) -> f32 {
    value.as_f64().expect("number") as f32
}

fn parse<T: std::str::FromStr>(field: &str) -> T {
    field.parse().unwrap_or_else(|_| panic!("number: {field}"))
}

fn state(fields: &[&str], sign: &str) -> State {
    State {
        height_m: parse(fields[0]),
        u: parse(fields[1]),
        v: parse(fields[2]),
        w_over_sigw: parse(fields[3]),
        sign: parse(sign),
    }
}

impl Registered {
    fn load() -> Self {
        let registration = read_json(&format!("{FIXTURE}/registration.json"));
        let rule = read_json(registration["rules"]["tolerance_from"].as_str().unwrap());
        let rule = &rule["comparison"];
        assert_eq!(rule["absolute_height_m"], HEIGHT_M);
        assert_eq!(rule["absolute_velocity_m_s"], VELOCITY_M_S);
        assert_eq!(rule["relative"], RELATIVE);

        let handoff = read_json(registration["start_state"].as_str().unwrap());
        let profiles = handoff["profiles"].as_object().expect("profiles");
        let names: Vec<&String> = profiles.keys().collect();
        let particles = handoff["particles"].as_array().expect("particles");
        let outer_interval_s = integer(&registration["outer_interval_s"]);
        let key = &registration["random_numbers"]["philox_key"];
        let mut registered = Self {
            key: [integer(&key[0]), integer(&key[1])],
            outer_interval_s,
            observed_intervals: integer(&registration["observed_intervals"]),
            original_intervals: integer(&registration["original_intervals"]),
            profiles: profiles
                .values()
                .map(|p| ["ust", "wst", "ol", "h"].map(|name| number(&p[name])))
                .collect(),
            cells: particles
                .iter()
                .map(|p| {
                    names
                        .iter()
                        .position(|n| **n == *p["profile"].as_str().unwrap())
                })
                .map(|cell| cell.expect("declared profile"))
                .collect(),
            declared: particles
                .iter()
                .map(|p| State {
                    height_m: number(&p["height_agl"]),
                    u: number(&p["turb_u"]),
                    v: number(&p["turb_v"]),
                    w_over_sigw: number(&p["w_over_sigw"]),
                    sign: i32::try_from(p["reflection_sign"].as_i64().unwrap()).unwrap(),
                })
                .collect(),
            canonical: handoff["canonical"]
                .as_array()
                .expect("canonical records")
                .iter()
                .map(|row| row.as_str().unwrap().to_string())
                .collect(),
            arms: registration["arms"]
                .as_array()
                .expect("arms")
                .iter()
                .filter(|arm| integer(&arm["local_step_s"]) > 0)
                .map(|arm| Arm {
                    id: arm["id"].as_str().unwrap().to_string(),
                    schedule: Schedule {
                        outer_interval_s,
                        local_step_s: integer(&arm["local_step_s"]),
                        substeps: integer(&arm["substeps"]),
                    },
                })
                .collect(),
            original: HashMap::new(),
            registration,
        };
        registered.read_original();
        registered
    }

    fn read_original(&mut self) {
        let text = String::from_utf8(read(&format!("{FIXTURE}/output.txt"))).expect("text");
        let mut last: HashMap<(String, u32), State> = HashMap::new();
        for line in text.lines() {
            let fields: Vec<&str> = line.split_whitespace().collect();
            let arm = fields[1].to_string();
            if arm == "Original" || fields[0] == "C" {
                continue;
            }
            let id: u32 = parse(fields[2]);
            if fields[0] == "S" {
                last.insert((arm, id), state(&fields[3..7], fields[7]));
                continue;
            }
            let steps = self
                .original
                .entry((arm.clone(), id, parse(fields[3])))
                .or_default();
            if fields[0] == "L" {
                assert_eq!(parse::<usize>(fields[4]), steps.len() + 1, "{line}");
                let end = state(&fields[7..11], fields[12]);
                let start = last.insert((arm, id), end).expect("start record");
                steps.push(OriginalStep {
                    start,
                    end,
                    sigw_next: parse(fields[11]),
                    numbers: Vec::new(),
                });
            } else {
                assert_eq!(parse::<usize>(fields[4]), steps.len(), "{line}");
                steps.last_mut().unwrap().numbers =
                    fields[5..].iter().map(|field| parse(field)).collect();
            }
        }
        for arm in &self.arms {
            for interval in self.intervals() {
                let steps = self.steps(arm, interval);
                assert_eq!(steps.len(), arm.schedule.local_steps() as usize);
                for step in steps {
                    assert_eq!(step.numbers.len(), arm.schedule.draws() as usize);
                }
            }
        }
    }

    /// ID and interval from one, in the order of the original.
    fn intervals(&self) -> Vec<(u32, u32)> {
        let population = self.population();
        (1..=self.original_intervals)
            .flat_map(|interval| (1..=population).map(move |id| (id, interval)))
            .collect()
    }

    fn steps(&self, arm: &Arm, (id, interval): (u32, u32)) -> &[OriginalStep] {
        &self.original[&(arm.id.clone(), id, interval)]
    }

    fn population(&self) -> u32 {
        u32::try_from(self.declared.len()).unwrap()
    }

    fn cell(&self, id: u32) -> usize {
        self.cells[id as usize - 1]
    }

    fn boundary_layer(&self) -> PblState {
        let mut fields = PblState::new(self.profiles.len(), 1);
        for (index, [ust, wst, ol, h]) in self.profiles.iter().enumerate() {
            fields.ustar[[index, 0]] = *ust;
            fields.wstar[[index, 0]] = *wst;
            fields.oli[[index, 0]] = 1.0 / ol;
            fields.hmix[[index, 0]] = *h;
        }
        fields
    }

    /// The nine declared start records of #635.
    fn release(&self) -> Vec<Particle> {
        (1..)
            .zip(&self.declared)
            .map(|(id, start)| particle(id, self.cell(id), start))
            .collect()
    }
}

fn particle(logical_id: u32, cell: usize, start: &State) -> Particle {
    let mut particle = Particle::new(&ParticleInit {
        cell_x: i32::try_from(cell).unwrap(),
        cell_y: 0,
        pos_x: 0.0,
        pos_y: 0.0,
        pos_z: start.height_m,
        mass: [1.0; MAX_SPECIES],
        release_point: 0,
        class: 0,
        time: 0,
    });
    particle.pad0 = logical_id;
    particle.turb_u = start.u;
    particle.turb_v = start.v;
    particle.turb_w = start.w_over_sigw;
    particle.cbt = start.sign;
    particle
}

fn state_of(particle: &Particle) -> State {
    State {
        height_m: particle.pos_z,
        u: particle.turb_u,
        v: particle.turb_v,
        w_over_sigw: particle.turb_w,
        sign: particle.cbt,
    }
}

fn state_bits(state: &State) -> [u32; 5] {
    [
        state.height_m.to_bits(),
        state.u.to_bits(),
        state.v.to_bits(),
        state.w_over_sigw.to_bits(),
        state.sign.cast_unsigned(),
    ]
}

/// The canonical start record of the #635 handoff.
fn canonical(particle: &Particle) -> String {
    format!(
        "{} {} {:08x} {:08x} {:08x} {:08x} {}",
        particle.pad0,
        particle.time_mem,
        particle.pos_z.to_bits(),
        particle.turb_u.to_bits(),
        particle.turb_v.to_bits(),
        particle.turb_w.to_bits(),
        particle.cbt
    )
}

fn upload(ctx: &GpuContext, particles: &[Particle], population: u32) -> ParticleBuffers {
    let population = LogicalParticlePopulation::new(u64::from(population)).expect("population");
    ParticleBuffers::from_logical_particles(ctx, particles, population).expect("logical particles")
}

// ------------------------------------------------------------------------------- comparison rule

/// Compared values, how many violate the registered rule, and the largest used share of it.
#[derive(Default)]
struct Comparison {
    values: usize,
    rows_outside: usize,
    rows: usize,
    different_bits: usize,
    largest_share: f64,
    largest_height_m: f64,
    largest_velocity_m_s: f64,
}

impl Comparison {
    /// Height, u, v, vertical velocity memory (w/sigw times `sigw`) and reflection sign.
    fn add(&mut self, candidate: &State, reference: &State, sigw: f32) {
        let velocity = |w: f32| f64::from(w) * f64::from(sigw);
        let pairs = [
            (
                f64::from(candidate.height_m),
                f64::from(reference.height_m),
                HEIGHT_M,
            ),
            (f64::from(candidate.u), f64::from(reference.u), VELOCITY_M_S),
            (f64::from(candidate.v), f64::from(reference.v), VELOCITY_M_S),
            (
                velocity(candidate.w_over_sigw),
                velocity(reference.w_over_sigw),
                VELOCITY_M_S,
            ),
        ];
        let mut outside = candidate.sign != reference.sign;
        for (index, (value, expected, absolute)) in pairs.into_iter().enumerate() {
            let error = (value - expected).abs();
            let allowed = absolute.max(RELATIVE * value.abs().max(expected.abs()));
            let share = error / allowed;
            // A nonfinite value fails this comparison as well.
            outside |= !matches!(
                share.partial_cmp(&1.0),
                Some(std::cmp::Ordering::Less | std::cmp::Ordering::Equal)
            );
            self.largest_share = self.largest_share.max(share);
            if index == 0 {
                self.largest_height_m = self.largest_height_m.max(error);
            } else {
                self.largest_velocity_m_s = self.largest_velocity_m_s.max(error);
            }
        }
        let bits = state_bits(candidate)
            .iter()
            .zip(state_bits(reference))
            .filter(|(a, b)| **a != *b)
            .count();
        self.values += 5;
        self.rows += 1;
        self.rows_outside += usize::from(outside);
        self.different_bits += bits;
    }

    fn pair_report(&self) -> Value {
        json!({"values": self.values, "outside": self.rows_outside,
               "different_bits": self.different_bits, "largest_share_of_rule": self.largest_share})
    }
}

// --------------------------------------------------------------------- one step, loop, production

/// Every local step of the arm from the original state before it. `change` edits the numbers.
fn one_step(
    ctx: &GpuContext,
    route: &TimestepRoute,
    pbl: &PblState,
    registered: &Registered,
    arm: &Arm,
    change: fn(&mut [f32]),
) -> Comparison {
    let rows: Vec<(u32, &OriginalStep)> = registered
        .intervals()
        .into_iter()
        .flat_map(|at| {
            registered
                .steps(arm, at)
                .iter()
                .map(move |step| (at.0, step))
        })
        .collect();
    let particles: Vec<Particle> = (1..)
        .zip(&rows)
        .map(|(slot, (id, step))| particle(slot, registered.cell(*id), &step.start))
        .collect();
    let mut numbers: Vec<f32> = Vec::new();
    for (_, step) in &rows {
        let mut own = step.numbers.clone();
        change(&mut own);
        numbers.extend(own);
    }
    let count = u32::try_from(rows.len()).unwrap();
    let buffers = upload(ctx, &particles, count);
    let schedule = Schedule {
        outer_interval_s: arm.schedule.local_step_s,
        ..arm.schedule
    };
    let random = Random::Prescribed(&numbers);
    route
        .run_interval(
            ctx,
            &buffers,
            count,
            &prescribed_pbl(ctx, pbl, &particles).inputs(),
            schedule,
            &random,
            false,
        )
        .expect("one local step");
    let mut comparison = Comparison::default();
    for (result, (_, step)) in read_particles(ctx, &buffers).iter().zip(&rows) {
        comparison.add(&state_of(result), &step.end, step.sigw_next);
    }
    comparison
}

/// One dispatch for the interval against one dispatch per local step, and against the original.
fn whole_interval(
    ctx: &GpuContext,
    route: &TimestepRoute,
    pbl: &PblState,
    registered: &Registered,
    arm: &Arm,
) -> (Comparison, Comparison) {
    let intervals = registered.intervals();
    let count = u32::try_from(intervals.len()).unwrap();
    let particles: Vec<Particle> = (1..)
        .zip(&intervals)
        .map(|(slot, at)| {
            let start = &registered.steps(arm, *at)[0].start;
            particle(slot, registered.cell(at.0), start)
        })
        .collect();
    let numbers: Vec<f32> = intervals
        .iter()
        .flat_map(|at| registered.steps(arm, *at))
        .flat_map(|step| step.numbers.iter().copied())
        .collect();
    let looped = upload(ctx, &particles, count);
    let lanes = prescribed_pbl(ctx, pbl, &particles);
    let random = Random::Prescribed(&numbers);
    route
        .run_interval(
            ctx,
            &looped,
            count,
            &lanes.inputs(),
            arm.schedule,
            &random,
            false,
        )
        .expect("complete interval");

    let separate = upload(ctx, &particles, count);
    let single = Schedule {
        outer_interval_s: arm.schedule.local_step_s,
        ..arm.schedule
    };
    for local in 0..arm.schedule.local_steps() as usize {
        let numbers: Vec<f32> = intervals
            .iter()
            .flat_map(|at| registered.steps(arm, *at)[local].numbers.iter().copied())
            .collect();
        let random = Random::Prescribed(&numbers);
        route
            .run_interval(
                ctx,
                &separate,
                count,
                &lanes.inputs(),
                single,
                &random,
                false,
            )
            .expect("one local step");
    }
    let (looped, separate) = (read_particles(ctx, &looped), read_particles(ctx, &separate));
    let (mut loop_rule, mut original) = (Comparison::default(), Comparison::default());
    for (slot, at) in intervals.iter().enumerate() {
        let end = registered.steps(arm, *at).last().expect("steps");
        let state = state_of(&looped[slot]);
        loop_rule.add(&state, &state_of(&separate[slot]), end.sigw_next);
        original.add(&state, &end.end, end.sigw_next);
    }
    (loop_rule, original)
}

/// The unchanged production kernel, once per local step with the counters of the route.
fn production_interval(
    ctx: &GpuContext,
    kernel: &LangevinFusedDispatchKernel,
    pbl: &PblState,
    registered: &Registered,
    schedule: Schedule,
    outer_index: u32,
    start: &[Particle],
) -> Vec<Particle> {
    assert_eq!(schedule.outer_interval_s % schedule.local_step_s, 0);
    let buffers = upload(ctx, start, registered.population());
    let lanes = prescribed_pbl(ctx, pbl, start);
    let step = LangevinStep {
        dt_seconds: schedule.local_step_s as f32,
        rho_grad_over_rho: 0.0,
        n_substeps: schedule.substeps,
    };
    for local in 0..schedule.local_steps() {
        let mut encoder = ctx
            .device
            .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
        encode_langevin_fused_gpu(
            ctx,
            &buffers,
            &lanes.inputs(),
            step,
            registered.key,
            [0, local, outer_index, RANDOM_DOMAIN],
            kernel,
            &mut encoder,
        )
        .expect("production dispatch");
        ctx.submit_and_wait(encoder.finish()).expect("submission");
    }
    read_particles(ctx, &buffers)
}

// -------------------------------------------------------------------------------- event audit

fn close(value: f32, expected: f64) -> bool {
    let error = (f64::from(value) - expected).abs();
    error <= VELOCITY_M_S || error <= RELATIVE * expected.abs().max(f64::from(value).abs())
}

/// Standard normal of the reference words, with the limits of the production Box-Muller step.
fn reference_normal(words: [u32; 2], component: u32) -> f64 {
    let radius = f64::from(u32_to_uniform01(words[0])).clamp(f64::from(f32::MIN_POSITIVE), 1.0);
    let angle = std::f64::consts::TAU * f64::from(u32_to_uniform01(words[1]));
    let radius = (-2.0 * radius.ln()).sqrt();
    radius
        * if component == 0 {
            angle.cos()
        } else {
            angle.sin()
        }
}

/// The random numbers that were already used, by address and by value.
#[derive(Default)]
struct UsedNumbers {
    addresses: HashSet<([u32; 4], u32, u32)>,
    word_pairs: HashSet<[u32; 2]>,
}

impl UsedNumbers {
    /// Accepts draw `index` of one local step only at its declared, unused address.
    fn accept(
        &mut self,
        key: [u32; 2],
        schedule: Schedule,
        at: &TracedEvent,
        index: u32,
        draw: &Draw,
    ) -> Result<(), String> {
        let offset =
            u64::from(at.logical_id - 1) * u64::from(schedule.blocks()) + u64::from(index / 4);
        let base = [0, at.local_index, at.outer_index, RANDOM_DOMAIN];
        let counter = philox_counter_add(base, offset);
        let pair = (index / 2) % 2;
        if draw.counter != counter || draw.component != index % 2 {
            return Err(format!("other random address: {at:?}"));
        }
        let block = philox4x32(counter, key);
        let first = 2 * pair as usize;
        if draw.words != [block[first], block[first + 1]] {
            return Err(format!("other random words: {at:?}"));
        }
        if !self.addresses.insert((counter, pair, draw.component)) {
            return Err(format!("repeated random address: {at:?}"));
        }
        // Two numbers share one pair of words; only the first one brings a new pair.
        if draw.component == 0 && !self.word_pairs.insert(draw.words) {
            return Err(format!("repeated random words: {at:?}"));
        }
        if !close(draw.normal, reference_normal(draw.words, draw.component)) {
            return Err(format!("other normal number: {at:?}"));
        }
        Ok(())
    }
}

/// Complete and gapless local time of every slot, with new random numbers in every substep.
fn audit_events(
    key: [u32; 2],
    schedule: Schedule,
    run: &IntervalRun,
    used: &mut UsedNumbers,
) -> Result<Vec<Vec<u32>>, String> {
    let per_step = 1 + schedule.substeps as usize;
    let per_slot = per_step * schedule.local_steps() as usize;
    if run.events.len() != per_slot * run.ledger.len() {
        return Err("incomplete event trace".into());
    }
    let mut steps_of_slots = Vec::new();
    for (ledger, events) in run.ledger.iter().zip(run.events.chunks_exact(per_slot)) {
        let (mut elapsed, mut height, mut steps) = (0, None, Vec::new());
        for (local, rows) in (0..).zip(events.chunks_exact(per_step)) {
            let owner = (ledger.logical_id, ledger.outer_index, local);
            for (row, expected) in rows.iter().zip(0..) {
                if (row.logical_id, row.outer_index, row.local_index) != owner {
                    return Err(format!("event of another local step: {row:?}"));
                }
                match row.event {
                    Event::Local {
                        elapsed_s,
                        used_s,
                        u,
                        v_normal,
                        height_m,
                        sigma_w,
                    } if expected == 0 => {
                        let remaining = schedule.outer_interval_s - elapsed;
                        if elapsed_s != elapsed || used_s != schedule.local_step_s.min(remaining) {
                            return Err(format!("gap or overlap in time: {row:?}"));
                        }
                        if height.is_some_and(|before| before != height_m) || sigma_w <= 0.0 {
                            return Err(format!("start of the local step: {row:?}"));
                        }
                        let v = Draw {
                            component: 1,
                            normal: v_normal,
                            ..u
                        };
                        used.accept(key, schedule, row, 0, &u)?;
                        used.accept(key, schedule, row, 1, &v)?;
                        height = Some(height_m);
                        steps.push(used_s);
                        elapsed += used_s;
                    }
                    Event::Substep {
                        index,
                        duration_s,
                        draw,
                        height_before_m,
                        height_after_m,
                        w_over_sigw,
                    } if expected == index + 1 => {
                        let used_s = f64::from(*steps.last().ok_or("no local step")?);
                        let duration = used_s / f64::from(schedule.substeps);
                        if (f64::from(duration_s) - duration).abs() > 1.0e-6 * duration {
                            return Err(format!("other substep duration: {row:?}"));
                        }
                        if height != Some(height_before_m) || !w_over_sigw.is_finite() {
                            return Err(format!("substep does not continue the height: {row:?}"));
                        }
                        used.accept(key, schedule, row, 2 + index, &draw)?;
                        height = Some(height_after_m);
                    }
                    _ => return Err(format!("event out of order: {row:?}")),
                }
            }
        }
        let vertical = schedule.local_steps() * schedule.substeps;
        let complete = Ledger {
            elapsed_s: schedule.outer_interval_s,
            local_steps: schedule.local_steps(),
            substeps: vertical,
            vertical_numbers: vertical,
            ..*ledger
        };
        if elapsed != schedule.outer_interval_s || *ledger != complete {
            return Err(format!("incomplete time accounting: {ledger:?}"));
        }
        steps_of_slots.push(steps);
    }
    Ok(steps_of_slots)
}

// ------------------------------------------------------------------------------- observation run

struct Observation {
    times_s: Vec<u32>,
    ledger: Vec<Ledger>,
    word_pairs: usize,
    production: Comparison,
}

/// The declared release state over all observation times, with the random numbers of the route.
fn observe(
    ctx: &GpuContext,
    route: &TimestepRoute,
    pbl: &PblState,
    registered: &Registered,
    schedule: Schedule,
) -> Observation {
    let kernel = LangevinFusedDispatchKernel::new(ctx);
    let population = registered.population();
    let buffers = upload(ctx, &registered.release(), population);
    let mut start = read_particles(ctx, &buffers);
    let lanes = prescribed_pbl(ctx, pbl, &start);
    let records: Vec<String> = start.iter().map(canonical).collect();
    assert_eq!(records, registered.canonical, "start records");
    let mut used = UsedNumbers::default();
    let mut result = Observation {
        times_s: Vec::new(),
        ledger: Vec::new(),
        word_pairs: 0,
        production: Comparison::default(),
    };
    for outer_index in 0..registered.observed_intervals {
        let random = Random::Philox {
            key: registered.key,
            outer_index,
        };
        let run = route
            .run_interval(
                ctx,
                &buffers,
                population,
                &lanes.inputs(),
                schedule,
                &random,
                true,
            )
            .expect("outer interval");
        audit_events(registered.key, schedule, &run, &mut used).expect("event trace");
        let end = read_particles(ctx, &buffers);
        if schedule.substeps <= 4 {
            let profile =
                pollster::block_on(compute_hanna_params_gpu(ctx, &buffers, &lanes.inputs()))
                    .expect("Hanna profile");
            let production =
                production_interval(ctx, &kernel, pbl, registered, schedule, outer_index, &start);
            for ((candidate, reference), row) in end.iter().zip(&production).zip(&profile) {
                result
                    .production
                    .add(&state_of(candidate), &state_of(reference), row.sigw);
            }
        }
        for (before, after) in start.iter().zip(&end) {
            assert_ne!(state_of(before), state_of(after), "no turbulence");
        }
        result
            .times_s
            .push((outer_index + 1) * schedule.outer_interval_s);
        result.ledger.extend(run.ledger);
        start = end;
    }
    result.word_pairs = used.word_pairs.len();
    result
}

/// State, ledger and events of each logical ID after one interval of the given cohorts.
type Results = Vec<(u32, [u32; 5], Ledger, Vec<TracedEvent>)>;

fn run_cohorts(
    ctx: &GpuContext,
    route: &TimestepRoute,
    pbl: &PblState,
    registered: &Registered,
    schedule: Schedule,
    cohorts: &[Vec<Particle>],
) -> Results {
    let random = Random::Philox {
        key: registered.key,
        outer_index: 3,
    };
    let mut results = Results::new();
    for cohort in cohorts {
        let population = registered.population();
        let buffers = upload(ctx, cohort, population);
        let run = route
            .run_interval(
                ctx,
                &buffers,
                population,
                &prescribed_pbl(ctx, pbl, cohort).inputs(),
                schedule,
                &random,
                true,
            )
            .expect("cohort");
        let events = run.events.chunks_exact(run.events.len() / cohort.len());
        for ((particle, ledger), events) in read_particles(ctx, &buffers)
            .iter()
            .zip(&run.ledger)
            .zip(events)
        {
            let bits = state_bits(&state_of(particle));
            results.push((particle.pad0, bits, *ledger, events.to_vec()));
        }
    }
    results.sort_by_key(|row| row.0);
    results
}

fn partition_equal(
    ctx: &GpuContext,
    route: &TimestepRoute,
    pbl: &PblState,
    registered: &Registered,
) -> bool {
    let ordered = registered.release();
    let reversed: Vec<Particle> = ordered.iter().rev().copied().collect();
    let split = [ordered[4..].to_vec(), ordered[..4].to_vec()];
    registered.arms.iter().all(|arm| {
        let run = |cohorts: &[Vec<Particle>]| {
            run_cohorts(ctx, route, pbl, registered, arm.schedule, cohorts)
        };
        let expected = run(std::slice::from_ref(&ordered));
        expected.len() == ordered.len()
            && expected == run(std::slice::from_ref(&reversed))
            && expected == run(&split)
    })
}

fn remainder_steps(
    ctx: &GpuContext,
    route: &TimestepRoute,
    pbl: &PblState,
    registered: &Registered,
) -> Vec<u32> {
    let schedule = Schedule {
        outer_interval_s: registered.outer_interval_s,
        local_step_s: 70,
        substeps: 4,
    };
    let random = Random::Philox {
        key: registered.key,
        outer_index: 0,
    };
    let population = registered.population();
    let buffers = upload(ctx, &registered.release(), population);
    let run = route
        .run_interval(
            ctx,
            &buffers,
            population,
            &prescribed_pbl(ctx, pbl, &registered.release()).inputs(),
            schedule,
            &random,
            true,
        )
        .expect("remainder");
    let mut steps = audit_events(registered.key, schedule, &run, &mut UsedNumbers::default())
        .expect("event trace");
    steps.dedup();
    assert_eq!(steps.len(), 1, "every particle has the same clock");
    steps.remove(0)
}

/// Every later substep reads the fourth vertical number, as a loop over four draws would.
fn reuse_fourth_number(numbers: &mut [f32]) {
    let fourth = numbers[5];
    numbers[6..].fill(fourth);
}

fn write_report(ctx: &GpuContext, registered: &Registered, fields: &Value) {
    let execution = GpuExecutionEvidence {
        status: GpuExecutionStatus::Passed,
        calculation_path: GpuCalculationPath::WgslDevice,
        adapter: Some(GpuAdapterEvidence::from_context(ctx)),
        failure: None,
        skip_reason: None,
    };
    let shaders = [PRODUCTION_SHADERS, ROUTE_SHADER]
        .concat()
        .replace("\r\n", "\n");
    let start_state = registered.registration["start_state"].as_str().unwrap();
    let mut report = json!({
        "schema": "flexpart-gpu.timestep-route-device.v1",
        "scope": "qualification of the diagnostic route; no comparison between arms, no parity verdict and no timestep decision",
        "handoff_sha256": sha256_hex(&read(start_state)),
        "registration_sha256": sha256_hex(&read(&format!("{FIXTURE}/registration.json"))),
        "original_output_sha256": sha256_hex(&read(&format!("{FIXTURE}/output.txt"))),
        "shader_sha256": sha256_hex(shaders.as_bytes()),
        "execution": execution,
    });
    let own = report.as_object_mut().unwrap();
    own.extend(fields.as_object().unwrap().clone());
    let path = Path::new(env!("CARGO_MANIFEST_DIR")).join(REPORT);
    std::fs::create_dir_all(path.parent().unwrap()).expect("report directory");
    let mut bytes = serde_json::to_vec_pretty(&report).expect("report");
    bytes.push(b'\n');
    std::fs::write(path, bytes).expect("report");
}

// ------------------------------------------------------------------------------------------ tests

fn arm_report(
    ctx: &GpuContext,
    route: &TimestepRoute,
    pbl: &PblState,
    registered: &Registered,
    arm: &Arm,
) -> (Value, Vec<u32>, bool) {
    let single = one_step(ctx, route, pbl, registered, arm, |_| {});
    let (looped, original) = whole_interval(ctx, route, pbl, registered, arm);
    let observed = observe(ctx, route, pbl, registered, arm.schedule);
    let sum = |field: fn(&Ledger) -> u32| observed.ledger.iter().map(field).sum::<u32>();
    let many = arm.schedule.substeps > 4;
    let control = many.then(|| one_step(ctx, route, pbl, registered, arm, reuse_fourth_number));
    println!(
        "TIMESTEP-ROUTE-630: {} one_step={}/{} outside, share {:.3}; loop {} outside, {} other bits; \
         production {}/{} outside, {} other bits; interval against the original: {:.2e} m, {:.2e} m/s, sign rows {}",
        arm.id, single.rows_outside, single.rows, single.largest_share, looped.rows_outside,
        looped.different_bits, observed.production.rows_outside, observed.production.rows,
        observed.production.different_bits, original.largest_height_m, original.largest_velocity_m_s,
        original.rows
    );
    let passed = single.rows_outside == 0
        && looped.rows_outside == 0
        && observed.production.rows_outside == 0
        && control
            .as_ref()
            .is_none_or(|control| control.rows_outside > 0);
    let report = json!({
        "id": arm.id, "local_step_s": arm.schedule.local_step_s, "substeps": arm.schedule.substeps,
        "start_records_equal": registered.canonical.len(),
        "one_step": {"rows": single.rows, "outside": single.rows_outside,
                     "largest_share_of_rule": single.largest_share},
        "loop": looped.pair_report(),
        "production": (!many).then(|| observed.production.pair_report()),
        "reused_number_control": control.map(|c| json!({"rows": c.rows, "outside": c.rows_outside})),
        "whole_interval_against_original": {"intervals": original.rows,
            "largest_height_m": original.largest_height_m,
            "largest_velocity_m_s": original.largest_velocity_m_s},
        "ledger": {"records": observed.ledger.len(), "elapsed_s": sum(|l| l.elapsed_s),
                   "local_steps": sum(|l| l.local_steps), "substeps": sum(|l| l.substeps),
                   "vertical_numbers": sum(|l| l.vertical_numbers)},
        "random_word_pairs": observed.word_pairs,
    });
    (report, observed.times_s, passed)
}

#[test]
fn test_timestep_route_follows_original_local_steps_and_accounts_for_time() {
    let ctx = gpu_context::open().expect("device execution required");
    let registered = Registered::load();
    let pbl = registered.boundary_layer();
    let route = TimestepRoute::new(&ctx);
    assert_eq!(registered.arms.len(), 9);

    let expected_times: Vec<u32> = (1..=registered.observed_intervals)
        .map(|interval| interval * registered.outer_interval_s)
        .collect();
    let (mut arms, mut failed) = (Vec::new(), Vec::new());
    for arm in &registered.arms {
        let (report, times, passed) = arm_report(&ctx, &route, &pbl, &registered, arm);
        assert_eq!(times, expected_times, "{}: observation times", arm.id);
        arms.push(report);
        if !passed {
            failed.push(arm.id.clone());
        }
    }
    let partition = partition_equal(&ctx, &route, &pbl, &registered);
    let remainder = remainder_steps(&ctx, &route, &pbl, &registered);
    write_report(
        &ctx,
        &registered,
        &json!({"observation_times_s": expected_times, "arms": arms,
                "partition_equal": partition, "remainder_steps_s": remainder}),
    );
    println!(
        "TIMESTEP-ROUTE-630: adapter={:?} backend={:?} software_adapter={}",
        ctx.adapter_info().name,
        ctx.adapter_info().backend,
        ctx.is_software_adapter()
    );
    assert!(failed.is_empty(), "arms outside the rules: {failed:?}");
    assert!(partition, "the result depends on the slots or cohorts");
    assert_eq!(remainder, [70, 70, 70, 70, 20]);
}

#[test]
fn test_timestep_route_audit_and_schedule_fail_closed() {
    let ctx = gpu_context::open().expect("device execution required");
    let registered = Registered::load();
    let pbl = registered.boundary_layer();
    let route = TimestepRoute::new(&ctx);
    let population = registered.population();
    let schedule = Schedule {
        outer_interval_s: registered.outer_interval_s,
        local_step_s: 150,
        substeps: 5,
    };
    let random = Random::Philox {
        key: registered.key,
        outer_index: 0,
    };
    let run = |schedule: Schedule, population: u32, random: &Random<'_>| {
        let particles = registered.release();
        let buffers = upload(&ctx, &particles, registered.population());
        let lanes = prescribed_pbl(&ctx, &pbl, &particles);
        route.run_interval(
            &ctx,
            &buffers,
            population,
            &lanes.inputs(),
            schedule,
            random,
            true,
        )
    };
    let audit = |run: &IntervalRun| {
        audit_events(registered.key, schedule, run, &mut UsedNumbers::default())
    };

    let mut valid = run(schedule, population, &random).expect("valid schedule");
    audit(&valid).expect("valid trace");
    let mut rejects = |index: usize, reason: &str, change: fn(&mut TracedEvent)| {
        let kept = valid.events[index];
        change(&mut valid.events[index]);
        let error = audit(&valid).expect_err(reason);
        assert!(error.contains(reason), "{error}");
        valid.events[index] = kept;
    };
    rejects(6, "event of another local step", |row| row.local_index = 0);
    rejects(6, "gap or overlap", |row| {
        if let Event::Local { used_s, .. } = &mut row.event {
            *used_s -= 1;
        }
    });
    rejects(5, "other random address", |row| {
        if let Event::Substep { draw, .. } = &mut row.event {
            draw.counter[0] -= 1;
        }
    });
    rejects(5, "other random words", |row| {
        if let Event::Substep { draw, .. } = &mut row.event {
            draw.words[1] ^= 1;
        }
    });
    let mut used = UsedNumbers::default();
    audit_events(registered.key, schedule, &valid, &mut used).expect("first use");
    let repeated = audit_events(registered.key, schedule, &valid, &mut used);
    assert!(repeated.unwrap_err().contains("repeated random address"));
    valid.events.truncate(valid.events.len() - 6);
    assert!(audit(&valid).unwrap_err().contains("incomplete event"));

    for refused in [
        Schedule {
            local_step_s: 0,
            ..schedule
        },
        Schedule {
            local_step_s: 301,
            ..schedule
        },
        Schedule {
            substeps: 0,
            ..schedule
        },
    ] {
        assert_eq!(
            run(refused, population, &random).err(),
            Some(RouteError::InvalidSchedule(refused))
        );
    }
    assert!(matches!(
        run(schedule, u32::MAX, &random),
        Err(RouteError::AddressRange { .. })
    ));
    assert!(matches!(
        run(schedule, population, &Random::Prescribed(&[0.0; 3])),
        Err(RouteError::PrescribedNumbers { .. })
    ));
    // An inactive slot never gets a finished ledger.
    assert_eq!(
        decode_ledger(&[0; 8]),
        Err(RouteError::Unfinished { slot: 0 })
    );
}
