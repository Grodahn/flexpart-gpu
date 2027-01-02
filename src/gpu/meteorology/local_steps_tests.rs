//! DIAGNOSTIC (#630): fixed local steps on the device against the original. Required adapter.
//!
//! Rows, bounds, wrong rules and the proof for the arm Baseline are those of
//! `fixtures/turbulence/timestep-local-steps-630-v1/registration.json`, from before the first device
//! value. Fields, start states and random numbers are those of the original driver. The forward driver of
//! production runs all of it, with its own samplers, gate, kernel text and transport.
//!
//! The tests are ignored, because they take minutes and CI runs this module three times. The commands are in
//! `docs/agent/test-map.md`, and the reports of both adapters are stored beside the registration.

use super::*;
use crate::gpu::timestep_local_steps::{
    LocalStage, LocalStepArm, LocalStepRecord, TestRule, LOCAL_STEP_ARMS, TEST_LOCAL_NUMBERS,
    TEST_LOCAL_RULES, TEST_PRODUCTION_COUNTER, TEST_SKIPPED_STAGE,
};
use crate::gpu::turbulence_inputs::{SkippedSampler, TEST_SKIPPED_SAMPLER};
use crate::physics::{
    compute_hanna_params, limited_normals, obukhov_length_from_inverse, philox4x32_uniforms,
    philox_counter_add, HannaInputs,
};
use crate::simulation::timeloop::TEST_STEP_GRID_VALUE;
use std::collections::HashMap;

const LOCAL_INPUT: &str =
    include_str!("../../../fixtures/turbulence/timestep-local-steps-630-v1/input.txt");
const LOCAL_ROWS: &str =
    include_str!("../../../fixtures/turbulence/timestep-local-steps-630-v1/output.txt");
const LOCAL_REGISTRATION: &str =
    include_str!("../../../fixtures/turbulence/timestep-local-steps-630-v1/registration.json");
const LEVELS: usize = 4;
const LANES: usize = 8;
const CALLS: usize = 2;
const TABLE: usize = 211;
const OUTER_S: u32 = 300;
/// Registered rules: absolute in the unit of the quantity, or relative.
const HEIGHT_RULE: [f64; 2] = [1e-3, 1e-4];
const VELOCITY_RULE: [f64; 2] = [1e-4, 1e-4];

struct LocalLane {
    start: Place,
    above: [f32; 3],
    numbers: [Vec<f32>; CALLS],
}

struct LocalCase {
    name: &'static str,
    /// u\* \[m/s\], w\* \[m/s\], 1/L \[1/m\].
    layer: [f32; 3],
    mixing_height_m: f32,
    tropopause_m: f32,
    /// u, v, w, density and its gradient of both analyses, by level, latitude and longitude.
    fields: [[Vec<f32>; 5]; 2],
    lanes: Vec<LocalLane>,
}

fn local_cases() -> Vec<LocalCase> {
    let mut input = Input(
        LOCAL_INPUT
            .split_whitespace()
            .collect::<Vec<_>>()
            .into_iter(),
    );
    let head: [usize; 8] = std::array::from_fn(|_| input.next());
    assert_eq!(head, [6, 9, LANES, CALLS, TABLE, 8192, 1200, 300]);
    let _heights: [f64; LEVELS] = std::array::from_fn(|_| input.next());
    for arm in LOCAL_STEP_ARMS {
        let found = (input.word(), input.next(), input.next());
        assert_eq!(found, (arm.id, arm.local_step_s, arm.substeps));
    }
    let cases: Vec<_> = (0..head[0])
        .map(|_| {
            let name = input.word();
            let layer = std::array::from_fn(|_| input.next());
            let (mixing_height_m, tropopause_m) = (input.next(), input.next());
            let mut fields = <[[Vec<f32>; 5]; 2]>::default();
            for analysis in &mut fields {
                for _ in 0..LEVELS * POINTS {
                    for field in analysis.iter_mut() {
                        field.extend((0..POINTS).map(|_| input.next::<f32>()));
                    }
                }
            }
            let lanes = (0..LANES)
                .map(|_| LocalLane {
                    start: Place {
                        position: std::array::from_fn(|_| f64::from(input.next::<f32>())),
                        state: State {
                            velocity: std::array::from_fn(|_| input.next()),
                            sign: input.next(),
                        },
                    },
                    above: std::array::from_fn(|_| input.next()),
                    numbers: std::array::from_fn(|_| (0..TABLE).map(|_| input.next()).collect()),
                })
                .collect();
            LocalCase {
                name,
                layer,
                mixing_height_m,
                tropopause_m,
                fields,
                lanes,
            }
        })
        .collect();
    assert!(input.0.next().is_none());
    cases
}

/// A state of the original: after a local step, or after the interval (key with the ordinal zero).
#[derive(Clone, Copy)]
struct LocalRow {
    ordinal: u32,
    elapsed_s: u32,
    place: Place,
    next_sigw_m_s: f64,
    last_step_s: u32,
}

type LocalRows = HashMap<(&'static str, &'static str, usize, usize, u32), LocalRow>;

/// `kind case arm lane interval ordinal elapsed z x y u v w_over_sigw sigw_next icbt idt`.
fn local_rows() -> LocalRows {
    let rows = LOCAL_ROWS.lines().map(|line| {
        let words: Vec<&'static str> = line.split_whitespace().collect();
        assert_eq!(words.len(), 16);
        let ordinal = number(words[5]);
        let key = if words[0] == "I" { 0 } else { ordinal };
        let [lane, call]: [usize; 2] = [number(words[3]), number(words[4])];
        let row = LocalRow {
            ordinal,
            elapsed_s: number(words[6]),
            place: Place {
                position: [number(words[8]), number(words[9]), number(words[7])],
                state: original_state(&words[10..13], words[14]),
            },
            next_sigw_m_s: number(words[13]),
            last_step_s: number(words[15]),
        };
        ((words[1], words[2], lane - 1, call - 1, key), row)
    });
    let rows: LocalRows = rows.collect();
    assert_eq!(rows.len(), LOCAL_ROWS.lines().count());
    rows
}

/// Numbers of the layer.
enum LocalNumbers {
    /// Numbers of the original.
    Prescribed,
    /// A table for each interval of the run, by its number there.
    Tables(Vec<Vec<f32>>),
    /// Those that the device draws for the arm.
    Own,
    /// Those that the device draws in production.
    Production,
}

/// A way to break a run. Every one must end it with an error.
#[derive(Clone, Copy, Debug, PartialEq)]
enum LocalFault {
    SkippedStage(u32, u32),
    SkippedSampler(SkippedSampler),
    MissingTropopause,
    /// Entry of the turbulent state.
    NonFiniteState(usize),
    NonFiniteWind,
    UntakenResult,
}

struct LocalPlan<'a> {
    case: &'a LocalCase,
    /// No arm is production.
    arms: Vec<Option<LocalStepArm>>,
    numbers: LocalNumbers,
    rules: Vec<(&'static str, &'static str)>,
    /// Mean vertical velocity of each interval and lane that a start state carries \[m/s\].
    vertical_m_s: Vec<[f32; LANES]>,
    /// Slot of each logical particle.
    slots: [usize; LANES],
    fault: Option<LocalFault>,
}

impl<'a> LocalPlan<'a> {
    fn new(case: &'a LocalCase, arms: &[LocalStepArm]) -> Self {
        Self {
            case,
            arms: arms.iter().copied().map(Some).collect(),
            numbers: LocalNumbers::Prescribed,
            rules: Vec::new(),
            vertical_m_s: Vec::new(),
            slots: std::array::from_fn(|lane| lane),
            fault: None,
        }
    }
}

/// One interval of the candidate, by logical particle.
struct LocalInterval {
    start: Vec<Particle>,
    /// After each local step.
    steps: Vec<Vec<Particle>>,
    end: Vec<Particle>,
    records: Vec<LocalStepRecord>,
}

struct LocalRun {
    /// By arm and interval.
    intervals: Vec<[LocalInterval; CALLS]>,
    adapter: GpuAdapterEvidence,
}

fn run_local(plan: &LocalPlan<'_>, rows: &LocalRows) -> Result<LocalRun, TimeLoopError> {
    let uses = plan
        .rules
        .iter()
        .map(|(from, to)| TestRule { from, to, uses: 0 });
    TEST_LOCAL_RULES.set(uses.collect());
    TEST_PRODUCTION_COUNTER.set(matches!(plan.numbers, LocalNumbers::Production));
    let has_table = matches!(
        plan.numbers,
        LocalNumbers::Prescribed | LocalNumbers::Tables(_)
    );
    TEST_LOCAL_NUMBERS.set(has_table.then_some(TABLE));
    if matches!(plan.numbers, LocalNumbers::Prescribed) {
        let above = plan.case.lanes.iter().map(|lane| {
            let [u, v, w] = lane.above;
            [u, v, w, 0.0, 0.0, 0.0, 0.0]
        });
        TEST_STEP_NUMBERS.set(Some(above.collect()));
    }
    let result = run_local_prescribed(plan, rows);
    TEST_LOCAL_RULES.take();
    TEST_LOCAL_NUMBERS.set(None);
    TEST_PRODUCTION_COUNTER.set(false);
    TEST_STEP_NUMBERS.set(None);
    TEST_STEP_GRID_VALUE.set(None);
    TEST_SKIPPED_STAGE.set(None);
    TEST_SKIPPED_SAMPLER.set(None);
    result
}

/// The first step only releases the particles. Then follow the two intervals of each arm. The second one
/// starts for both programs from the state that the original reached in the first one.
fn run_local_prescribed(plan: &LocalPlan<'_>, rows: &LocalRows) -> Result<LocalRun, TimeLoopError> {
    let case = plan.case;
    let interval_s = i64::from(OUTER_S);
    let analyses: Vec<_> = (0_i64..)
        .zip(&plan.arms)
        .map(|(index, _)| {
            // The first interval of an arm starts 1200 s behind the first analysis. The release step of
            // the run lies before that of the first arm.
            let first = START_SECONDS + (2 * index + 1) * interval_s - 1_200;
            let epochs = [first, first + MEMORY_INTERVAL_S];
            let snapshots = snapshots(epochs);
            let runtimes = snapshots.each_ref().map(|s| runtime(s, "#630 zero omega"));
            (epochs, snapshots, runtimes)
        })
        .collect();
    let scale = VelocityToGridScale {
        x_grid_per_meter: 0.0,
        y_grid_per_meter: (1.0 / METRES_PER_DEGREE) as f32,
        ..VelocityToGridScale::IDENTITY
    };
    let grid = GridDomain {
        xlon0: 0.0,
        ylat0: 0.0,
        dx: 1.0,
        dy: 1.0,
        nx: POINTS,
        ny: POINTS,
    };
    let Driver::Forward(mut driver) = Driver::with_scaling(
        1,
        &grid,
        LANES,
        [(CALLS * plan.arms.len()) as i64, interval_s],
        (ForwardXDisplacementScaling::StageLocalLatitude, scale),
    ) else {
        unreachable!("a forward run")
    };
    driver.test_remove_deposition();
    let is_diagnostic = plan.arms.iter().all(Option::is_some);
    if let Some(arm) = plan.arms[0] {
        driver.use_local_steps(arm)?;
        TEST_LOCAL_RULES.with_borrow(|rules| {
            for rule in rules {
                assert_eq!(rule.uses, 1, "{}", rule.from);
            }
        });
    }
    let unused = ndarray::Array1::from_vec(vec![0.0, 1.0, 2.0]);
    let wind_grid = WindFieldGrid::new(POINTS, POINTS, 3, 3, 3, 1.0, 1.0, 0.0, 0.0, unused);
    let unused_wind = uniform_wind_field(&wind_grid, 0.0, 0.0, 0.0);
    let mut surface = SurfaceFields::zeros(POINTS, POINTS);
    surface.surface_pressure_pa.fill(SURFACE_PRESSURE_PA);
    surface.temperature_2m_k.fill(SURFACE_TEMPERATURE_K);
    surface.dewpoint_2m_k.fill(275.0);
    let [friction, convective, inverse_length] = case.layer;
    surface.friction_velocity_ms.fill(friction);
    surface.inv_obukhov_length_per_m.fill(inverse_length);
    surface.mixing_height_m.fill(case.mixing_height_m);
    let upload = ControlUpload::new(driver.meteorology_context());
    let advance = |driver: &mut ForwardTimeLoopDriver,
                   owners: &CanonicalMeteorologyResources<'_>,
                   epochs: [i64; 2]| {
        // The diagnosis of host fields gives w* with a rounding. This is the value of the original.
        TEST_STEP_GRID_VALUE.set(Some((1, convective)));
        let met = MetTimeBracket {
            canonical: Some(owners),
            wind_t0: &unused_wind,
            wind_t1: &unused_wind,
            surface_t0: &surface,
            surface_t1: &surface,
            time_t0_seconds: epochs[0],
            time_t1_seconds: epochs[1],
        };
        let forcing = ForwardStepForcing::default();
        pollster::block_on(driver.run_timestep(&met, &forcing)).map(drop)
    };
    let mut slot = CanonicalMeteorologySlot::default();
    let mut resources = None;
    let mut intervals = Vec::new();
    for (index, (arm, (epochs, snapshots, runtimes))) in plan.arms.iter().zip(&analyses).enumerate()
    {
        let context = driver.meteorology_context();
        let target = resources
            .as_ref()
            .map(|owners: &Arc<CanonicalMeteorologyResources<'_>>| {
                let member = &owners.fields()[0].members[0];
                member.prepared_uv.as_ref().unwrap().target()
            });
        let pair = snapshots.each_ref();
        let source = bracket_on_target(context, pair, runtimes.each_ref(), 0, target);
        let status = if plan.fault == Some(LocalFault::MissingTropopause) {
            COMPLETE + 1
        } else {
            COMPLETE
        };
        let columns = ([case.tropopause_m; COLUMNS], [status; COLUMNS]);
        let columns = [(&columns.0[..], &columns.1[..]); 2];
        let source = source.with_test_tropopause(context, columns);
        let prepared = driver.prepare_canonical_meteorology(source, &mut slot);
        let owners = Arc::clone(prepared.unwrap().resources());
        for (member, fields) in owners.fields()[0].members.iter().zip(&case.fields) {
            let uv = member.prepared_uv.as_ref().unwrap();
            let w = member.prepared_w.as_ref().unwrap();
            for (output, values) in [uv.u(), uv.v(), w.w()].into_iter().zip(fields) {
                assert_eq!(output.size(), size_of_val(&values[..]) as u64);
                upload.assign(context, output, values);
            }
            if plan.fault == Some(LocalFault::NonFiniteWind) {
                upload.assign(context, w.w(), &[f32::NAN; LEVELS * COLUMNS]);
            }
        }
        let members = &owners.density_fields().unwrap()[0].members;
        for (member, fields) in members.iter().zip(&case.fields) {
            let [density, gradient, _] = member.prepared_density.as_ref().unwrap().resident();
            upload.assign(context, density.read_only(), &fields[3]);
            upload.assign(context, gradient.read_only(), &fields[4]);
        }
        if index == 0 {
            advance(&mut driver, &owners, *epochs)?;
            if is_diagnostic {
                pollster::block_on(driver.take_local_step_records())?;
            }
        }
        if let Some(arm) = arm {
            driver.test_local_step_route().test_set_arm(*arm);
        }
        let mut of_arm = Vec::new();
        for call in 0..CALLS {
            let mut particles = pollster::block_on(driver.test_raw_particles());
            particles.sort_by_key(|particle| particle.pad0);
            let arm_id = arm.map_or("Baseline", |arm| arm.id);
            for (lane, particle) in particles.iter_mut().enumerate() {
                assert!(alive(particle) && particle.pad0 as usize == lane + 1);
                let start = match call {
                    0 => case.lanes[lane].start,
                    _ => rows[&(case.name, arm_id, lane, call - 1, 0)].place,
                };
                start.prescribe(particle);
                if let Some(winds) = plan.vertical_m_s.get(call) {
                    particle.vel_w = winds[lane];
                }
                if let Some(LocalFault::NonFiniteState(entry)) = plan.fault {
                    let state = [
                        &mut particle.turb_u,
                        &mut particle.turb_v,
                        &mut particle.turb_w,
                    ];
                    if lane == 0 {
                        *state.into_iter().nth(entry).unwrap() = f32::NAN;
                    }
                }
            }
            let mut by_slot = particles.clone();
            for (particle, slot) in particles.iter().zip(plan.slots) {
                by_slot[slot] = *particle;
            }
            driver.test_prescribe_particles(&by_slot);
            let table = match &plan.numbers {
                LocalNumbers::Prescribed => {
                    let lanes = case.lanes.iter();
                    Some(lanes.flat_map(|lane| lane.numbers[call].clone()).collect())
                }
                LocalNumbers::Tables(tables) => Some(tables[2 * index + call].clone()),
                _ => None,
            };
            if let Some(table) = table {
                let table: Vec<f32> = table;
                let context = Arc::clone(driver.test_shared_context());
                let route = driver.test_local_step_route();
                route.test_write_numbers(&context, &table);
            }
            match plan.fault {
                Some(LocalFault::SkippedStage(stage, local_step)) => {
                    TEST_SKIPPED_STAGE.set(Some((stage, local_step)));
                }
                Some(LocalFault::SkippedSampler(sampler)) => {
                    TEST_SKIPPED_SAMPLER.set(Some(sampler));
                }
                _ => {}
            }
            advance(&mut driver, &owners, *epochs)?;
            assert_eq!(TEST_SKIPPED_STAGE.get(), None, "a pass that exists");
            if plan.fault == Some(LocalFault::UntakenResult) {
                advance(&mut driver, &owners, *epochs)?;
            }
            let by_particle = |values: Vec<Particle>| -> Vec<Particle> {
                plan.slots.iter().map(|slot| values[*slot]).collect()
            };
            let (mut steps, mut records) = (Vec::new(), Vec::new());
            if is_diagnostic {
                let (_, by_slot) = pollster::block_on(driver.take_local_step_records())?;
                records = plan.slots.iter().map(|slot| by_slot[*slot]).collect();
                for buffer in driver.test_local_step_route().test_trace() {
                    let context = driver.meteorology_context();
                    let particles =
                        download_buffer_typed::<Particle>(context, &buffer, LANES, "#630 trace");
                    steps.push(by_particle(pollster::block_on(particles).unwrap()));
                }
            }
            of_arm.push(LocalInterval {
                start: particles,
                steps,
                end: by_particle(pollster::block_on(driver.test_raw_particles())),
                records,
            });
        }
        intervals.push(of_arm.try_into().unwrap_or_else(|_| unreachable!()));
        resources = Some(owners);
    }
    // The terminal boundary audits the masses without a transport.
    advance(
        &mut driver,
        resources.as_ref().unwrap(),
        analyses.last().unwrap().0,
    )?;
    pollster::block_on(driver.finalize())?;
    Ok(LocalRun {
        intervals,
        adapter: GpuAdapterEvidence::from_context(driver.meteorology_context()),
    })
}

/// Worst deviation of each quantity in multiples of its bound, and the rows that break an exact rule.
#[derive(Default)]
struct LocalFindings {
    worst: BTreeMap<&'static str, (f64, String)>,
    compared: BTreeMap<&'static str, usize>,
    broken: Vec<String>,
}

impl LocalFindings {
    fn compare(
        &mut self,
        quantity: &'static str,
        row: &str,
        [candidate, original]: [f64; 2],
        [absolute, relative]: [f64; 2],
    ) {
        let error = (candidate - original).abs();
        let size = candidate.abs().max(original.abs());
        // The rule holds if one of the two bounds does.
        let ratio = (error / absolute).min(if error == 0.0 {
            0.0
        } else {
            error / (relative * size)
        });
        let ratio = if ratio.is_finite() { ratio } else { f64::MAX };
        *self.compared.entry(quantity).or_default() += 1;
        let worst = self
            .worst
            .entry(quantity)
            .or_insert_with(|| (0.0, String::new()));
        if ratio > worst.0 {
            *worst = (ratio, format!("{row}: {candidate} {original}"));
        }
    }

    fn require(&mut self, is_met: bool, row: &str, rule: &str) {
        if !is_met {
            self.broken.push(format!("{row}: {rule}"));
        }
    }

    fn largest(&self) -> f64 {
        self.worst
            .values()
            .map(|(ratio, _)| *ratio)
            .fold(0.0, f64::max)
    }

    fn is_accepted(&self) -> bool {
        self.broken.is_empty() && self.largest() <= 1.0
    }

    fn state(
        &mut self,
        row: &str,
        candidate: &Particle,
        expected: &State,
        next_sigw_m_s: Option<f64>,
    ) {
        let found = State::of(candidate);
        for (k, quantity) in ["pair along", "pair across"].into_iter().enumerate() {
            let values = [found.velocity[k], expected.velocity[k]].map(f64::from);
            self.compare(quantity, row, values, VELOCITY_RULE);
        }
        if let Some(sigw) = next_sigw_m_s {
            let values = [found.velocity[2], expected.velocity[2]].map(|w| f64::from(w) * sigw);
            self.compare("vertical memory", row, values, VELOCITY_RULE);
        }
        self.require(found.sign == expected.sign, row, "sign");
    }

    /// Displacement as a velocity over the interval, each program from its own start.
    fn movement(&mut self, row: &str, candidate: [Place; 2], original: [Place; 2]) {
        let velocity = |[start, end]: [Place; 2]| {
            let scale = METRES_PER_DEGREE / f64::from(OUTER_S);
            let parallel = start.position[1].to_radians().cos();
            [
                (end.position[0] - start.position[0]) * scale * parallel,
                (end.position[1] - start.position[1]) * scale,
            ]
        };
        let (candidate, original) = (velocity(candidate), velocity(original));
        for (k, quantity) in ["displacement east", "displacement north"]
            .into_iter()
            .enumerate()
        {
            self.compare(quantity, row, [candidate[k], original[k]], VELOCITY_RULE);
        }
    }

    fn against_original(
        &mut self,
        case: &LocalCase,
        arm: LocalStepArm,
        run: &[LocalInterval; 2],
        rows: &LocalRows,
    ) {
        for (call, interval) in run.iter().enumerate() {
            for lane in 0..LANES {
                let key = |ordinal| (case.name, arm.id, lane, call, ordinal);
                let whole = rows[&key(0)];
                let name = format!("{} {} {} {}", case.name, arm.id, lane + 1, call + 1);
                let record = &interval.records[lane];
                let accounts = [
                    (record.layer_steps, whole.ordinal, "local steps"),
                    (
                        record.layer_steps * arm.local_step_s,
                        whole.elapsed_s,
                        "time in the layer",
                    ),
                    (
                        record.above_layer_s,
                        OUTER_S - whole.elapsed_s,
                        "time above it",
                    ),
                    (
                        u32::from(record.is_corrected()),
                        u32::from(whole.last_step_s == OUTER_S),
                        "correction",
                    ),
                ];
                for (found, expected, rule) in accounts {
                    self.require(found == expected, &name, rule);
                }
                let sigw = |row: &LocalRow| (row.next_sigw_m_s > 0.0).then_some(row.next_sigw_m_s);
                for ordinal in 1..=whole.ordinal {
                    let row = &rows[&key(ordinal)];
                    let name = format!("{name} step {ordinal}");
                    let found = &interval.steps[ordinal as usize - 1][lane];
                    self.state(&name, found, &row.place.state, sigw(row));
                    if ordinal > 1 {
                        let [absolute, relative] = HEIGHT_RULE;
                        let values = [f64::from(found.pos_z), row.place.position[2]];
                        let rule = [absolute * f64::from(ordinal), relative];
                        self.compare("height of a local step", &name, values, rule);
                    }
                }
                let end = &interval.end[lane];
                self.state(&name, end, &whole.place.state, sigw(&whole));
                // Above the layer the state is the one of the last local step in it, to the bit.
                let last = match record.layer_steps {
                    0 => &interval.start[lane],
                    steps => &interval.steps[steps as usize - 1][lane],
                };
                let is_kept = State::of(end).words() == State::of(last).words();
                self.require(is_kept, &name, "state of the layer");
                let [absolute, relative] = HEIGHT_RULE;
                let values = [f64::from(end.pos_z), whole.place.position[2]];
                let rule = [absolute * f64::from(whole.ordinal.max(1)), relative];
                self.compare("height", &name, values, rule);
                let start = match call {
                    0 => case.lanes[lane].start,
                    _ => rows[&(case.name, arm.id, lane, call - 1, 0)].place,
                };
                let candidate = [Place::of(&interval.start[lane]), Place::of(end)];
                self.movement(&name, candidate, [start, whole.place]);
            }
        }
    }

    fn against_production(
        &mut self,
        case: &LocalCase,
        diagnostic: &LocalRun,
        production: &LocalRun,
    ) {
        let pairs = diagnostic.intervals[0].iter().zip(&production.intervals[0]);
        for (call, (found, expected)) in pairs.enumerate() {
            for lane in 0..LANES {
                let name = format!("{} {} {}", case.name, lane + 1, call + 1);
                let (end, other) = (&found.end[lane], &expected.end[lane]);
                let sigw = (other.pos_z <= case.mixing_height_m).then(|| {
                    let [ust, wst, oli] = case.layer;
                    f64::from(
                        compute_hanna_params(HannaInputs {
                            ust,
                            wst,
                            ol: obukhov_length_from_inverse(oli),
                            h: case.mixing_height_m,
                            z: other.pos_z,
                        })
                        .sigw,
                    )
                });
                self.state(&name, end, &State::of(other), sigw);
                let values = [f64::from(end.pos_z), f64::from(other.pos_z)];
                self.compare("height", &name, values, HEIGHT_RULE);
                let start = Place::of(&found.start[lane]);
                self.movement(&name, [start, Place::of(end)], [start, Place::of(other)]);
            }
        }
    }

    fn summary(&self) -> serde_json::Value {
        let quantities = self.worst.iter().map(|(quantity, (ratio, row))| {
            let value = json!({"compared": self.compared[quantity],
                "worst_in_bounds": (ratio * 1e4).round() / 1e4, "worst_row": row});
            ((*quantity).to_owned(), value)
        });
        json!({"quantities": quantities.collect::<serde_json::Map<_, _>>(),
            "broken_exact_rules": self.broken.len()})
    }
}

/// Write the report of a comparison into the folder of `FLEXPART_GPU_LOCAL_STEPS_REPORT`, if it is set.
fn write_local_report(name: &str, adapter: &GpuAdapterEvidence, result: &serde_json::Value) {
    let text = |source: &str| sha256_hex(source.replace("\r\n", "\n").as_bytes());
    let report = json!({
        "schema": "flexpart-gpu.timestep-local-device.v1",
        "comparison": name,
        "adapter": adapter,
        "sha256": {
            "fixtures/turbulence/timestep-local-steps-630-v1/registration.json": text(LOCAL_REGISTRATION),
            "fixtures/turbulence/timestep-local-steps-630-v1/input.txt": text(LOCAL_INPUT),
            "fixtures/turbulence/timestep-local-steps-630-v1/output.txt": text(LOCAL_ROWS),
            "src/shaders/diagnostic_local_steps.wgsl":
                text(include_str!("../../shaders/diagnostic_local_steps.wgsl")),
            "src/shaders/diagnostic_local_step_record.wgsl":
                text(include_str!("../../shaders/diagnostic_local_step_record.wgsl")),
        },
        "production_sha256": {
            "src/shaders/hanna_profiles.wgsl": text(include_str!("../../shaders/hanna_profiles.wgsl")),
            "src/shaders/langevin_update.wgsl": text(include_str!("../../shaders/langevin_update.wgsl")),
            "src/shaders/turbulence_lane_inputs.wgsl": text(include_str!("../../shaders/turbulence_lane_inputs.wgsl")),
            "src/shaders/langevin_fused.wgsl": text(include_str!("../../shaders/langevin_fused.wgsl")),
            "src/shaders/above_layer_turbulence.wgsl": text(include_str!("../../shaders/above_layer_turbulence.wgsl")),
            "src/shaders/above_layer_height.wgsl": text(include_str!("../../shaders/above_layer_height.wgsl")),
            "src/shaders/pbl_sample_gate.wgsl": text(include_str!("../../shaders/pbl_sample_gate.wgsl")),
            "src/shaders/advection_predictor_query.wgsl": text(include_str!("../../shaders/advection_predictor_query.wgsl")),
            "src/shaders/advection_corrector.wgsl": text(include_str!("../../shaders/advection_corrector.wgsl")),
        },
        "result": result,
    });
    println!("LOCAL-STEPS-630 {name}: {result}");
    if let Ok(folder) = std::env::var("FLEXPART_GPU_LOCAL_STEPS_REPORT") {
        let path = std::path::Path::new(&folder).join(format!("{name}.json"));
        let text = serde_json::to_string_pretty(&report).unwrap() + "\n";
        std::fs::write(path, text).unwrap();
    }
}

fn named_arms(ids: &[&str]) -> Vec<LocalStepArm> {
    ids.iter()
        .map(|id| LocalStepArm::named(id).unwrap())
        .collect()
}

/// Every local step and every interval of all nine arms.
#[test]
#[ignore = "minutes on a required adapter; stored reports: timestep_local.py check"]
fn test_local_steps_match_the_original() {
    let rows = local_rows();
    let mut findings = LocalFindings::default();
    let mut adapter = None;
    for case in &local_cases() {
        let run = run_local(&LocalPlan::new(case, &LOCAL_STEP_ARMS), &rows).unwrap();
        for (arm, intervals) in LOCAL_STEP_ARMS.iter().zip(&run.intervals) {
            findings.against_original(case, *arm, intervals, &rows);
        }
        adapter = Some(run.adapter);
    }
    write_local_report("original", &adapter.unwrap(), &findings.summary());
    for (quantity, (ratio, row)) in &findings.worst {
        println!("LOCAL-STEPS-630 {quantity}: {ratio:.3} of the bound at {row}");
    }
    assert_eq!(findings.compared["height"], 6 * 9 * 2 * LANES);
    assert!(
        findings.is_accepted(),
        "{:?}",
        &findings.broken[..findings.broken.len().min(10)]
    );
}

const KEEP_WIND: &str = "    local_steps[lane].u = wind.x;
    local_steps[lane].v = wind.y;
    local_steps[lane].w = wind.z;
";
const SUM_ALONG: &str = "local_steps[lane].along += p.turb_u * dt;";
const SUM_ACROSS: &str = "local_steps[lane].across += p.turb_v * dt;";
const PAIR_BEFORE: [(&str, &str); 2] = [
    (
        SUM_ALONG,
        "local_steps[lane].along += local_steps[lane].turb_u * dt;",
    ),
    (
        SUM_ACROSS,
        "local_steps[lane].across += local_steps[lane].turb_v * dt;",
    ),
];
const REST_TIME: &str = "let dt = f32(rest_s);";
const IS_CORRECTED_RULE: &str = "if (local_steps[lane].last_step_s == params.interval_s) {";
const DENSITY_TERM: &str =
    "let rho_grad_over_rho = params.rho_grad_over_rho + density_quotient(particle_id);";
const ADVANCE_TURN: &str = "!is_turn(lane, progress_of(params.local_step, 2u))) { return; }\n";

/// The registered wrong rules, each with a case and the arms that show it.
#[test]
#[ignore = "minutes on a required adapter; stored reports: timestep_local.py check"]
fn test_local_steps_reject_the_wrong_rules() {
    type WrongRule = (
        &'static str,
        &'static str,
        &'static [&'static str],
        Vec<(&'static str, &'static str)>,
    );
    let wrong: Vec<WrongRule> = vec![
        (
            "start_wind",
            "exit-troposphere",
            &["C"],
            vec![(
                KEEP_WIND,
                "    if (params.local_step == 0u) { local_steps[lane].u = wind.x;
    local_steps[lane].v = wind.y;
    local_steps[lane].w = wind.z; }
",
            )],
        ),
        (
            "start_profile",
            "stable",
            &["C"],
            vec![(
                "compute_hanna(ust, wst, ol, h_pbl, particle.pos_z)",
                "compute_hanna(ust, wst, ol, h_pbl, local_steps[particle_id].start_height_m)",
            )],
        ),
        (
            "start_density",
            "neutral",
            &["C", "D", "H20"],
            vec![(
                DENSITY_TERM,
                "let density_term = params.rho_grad_over_rho + density_quotient(particle_id);
    if ((params._pad1 % 4096u) / 4u == 0u) { local_steps[particle_id].pad0 = bitcast<u32>(density_term); }
    let rho_grad_over_rho = bitcast<f32>(local_steps[particle_id].pad0);",
            )],
        ),
        (
            "pair_before_update",
            "stable",
            &["Baseline", "C"],
            PAIR_BEFORE.into(),
        ),
        (
            "no_remaining_time",
            "exit-troposphere",
            &["C"],
            vec![(
                REST_TIME,
                "let dt = select(0.0, f32(rest_s), params.local_step == 0u);",
            )],
        ),
        (
            "complete_interval_above",
            "exit-troposphere",
            &["C"],
            vec![(REST_TIME, "let dt = f32(params.interval_s);")],
        ),
        (
            "return_to_layer",
            "exit-transition",
            &["C"],
            vec![
                (
                    "let rest_s = params.interval_s - params.local_step * params.step_s;",
                    "let rest_s = params.step_s;",
                ),
                (
                    "    local_steps[lane].flags |= IS_FINISHED;\n",
                    "    local_steps[lane].progress = progress_of(params.local_step, 1u);
    return;
",
                ),
                (
                    ADVANCE_TURN,
                    "(pbl_samples[lane].w >= 0.0 && !is_turn(lane, progress_of(params.local_step, 2u)))) { return; }
    if (pbl_samples[lane].w < 0.0) { local_steps[lane].progress = progress_of(params.local_step + 1u, 0u); return; }
",
                ),
            ],
        ),
        (
            "always_corrected",
            "unstable",
            &["C"],
            vec![(IS_CORRECTED_RULE, "if (true) {")],
        ),
        (
            "never_corrected",
            "unstable",
            &["Baseline"],
            vec![(IS_CORRECTED_RULE, "if (false) {")],
        ),
        (
            "last_wind_direction",
            "neutral",
            &["C"],
            vec![("turned(mean, ", "turned(vec2<f32>(r.u, r.v), ")],
        ),
        (
            "no_ground_mirror",
            "sinking",
            &["Baseline", "C"],
            vec![
                (
                    "mirrored_at_ground(height_m, local_steps[lane].mixing_height_m)",
                    "max(height_m, 0.0)",
                ),
                (
                    "mirrored_at_ground(p.pos_z + (wind.z + p.turb_w) * dt, h)",
                    "max(p.pos_z + (wind.z + p.turb_w) * dt, 0.0)",
                ),
            ],
        ),
    ];
    let registration: serde_json::Value = serde_json::from_str(LOCAL_REGISTRATION).unwrap();
    let registered = registration["wrong_rules"]["rules"].as_object().unwrap();
    let mut names: Vec<_> = wrong.iter().map(|(name, ..)| *name).collect();
    names.sort_unstable();
    let mut expected: Vec<_> = registered.keys().map(String::as_str).collect();
    expected.sort_unstable();
    assert_eq!(names, expected);

    let (rows, cases) = (local_rows(), local_cases());
    let mut report = serde_json::Map::new();
    let mut missed = Vec::new();
    let mut adapter = None;
    for (name, case, arms, rules) in wrong {
        let case = cases.iter().find(|found| found.name == case).unwrap();
        let arms = named_arms(arms);
        let mut ratios = [0.0; 2];
        for (ratio, rules) in ratios.iter_mut().zip([Vec::new(), rules]) {
            let mut plan = LocalPlan::new(case, &arms);
            plan.rules = rules;
            let run = run_local(&plan, &rows).unwrap();
            let mut findings = LocalFindings::default();
            for (arm, intervals) in arms.iter().zip(&run.intervals) {
                findings.against_original(case, *arm, intervals, &rows);
            }
            *ratio = findings.largest();
            adapter = Some(run.adapter);
        }
        let [right, wrong] = ratios;
        println!("LOCAL-STEPS-630 wrong rule {name}: {wrong:.1} of the bound, right {right:.3}");
        if !(right <= 1.0 && wrong > REJECTION) {
            missed.push(name);
        }
        report.insert(name.into(), json!({"case": case.name,
            "arms": arms.iter().map(|arm| arm.id).collect::<Vec<_>>(), "worst_in_bounds": wrong.min(1e9)}));
    }
    write_local_report("wrong-rules", &adapter.unwrap(), &report.into());
    assert_eq!(missed, [""; 0], "rules without a rejection");
}

/// The pair that moves a particle horizontally, in every interval that starts in the layer: the original
/// has the pair that the local step has just made (`advance_mod.f90:609-612`), production the one before.
///
/// It counts intervals with the registered bound of the displacement. The order of 11.2 has to meet it in
/// all of them, and the order of production has to miss it in every arm.
#[test]
#[ignore = "minutes on a required adapter; stored reports: timestep_local.py check"]
fn test_local_steps_move_with_the_new_pair() {
    let rows = local_rows();
    let mut report = serde_json::Map::new();
    let mut adapter = None;
    for (order, rules) in [
        ("new_pair", Vec::new()),
        ("pair_before", PAIR_BEFORE.into()),
    ] {
        let mut counts = [[0_u32; 2]; LOCAL_STEP_ARMS.len()];
        for case in &local_cases() {
            let mut plan = LocalPlan::new(case, &LOCAL_STEP_ARMS);
            plan.rules.clone_from(&rules);
            let run = run_local(&plan, &rows).unwrap();
            for ((arm, intervals), [met, all]) in
                LOCAL_STEP_ARMS.iter().zip(&run.intervals).zip(&mut counts)
            {
                for index in 0..CALLS * LANES {
                    let (call, lane) = (index / LANES, index % LANES);
                    let interval = &intervals[call];
                    if interval.records[lane].layer_steps == 0 {
                        continue;
                    }
                    let start = match call {
                        0 => case.lanes[lane].start,
                        _ => rows[&(case.name, arm.id, lane, call - 1, 0)].place,
                    };
                    let end = rows[&(case.name, arm.id, lane, call, 0)].place;
                    let found = [&interval.start[lane], &interval.end[lane]].map(Place::of);
                    let mut movement = LocalFindings::default();
                    movement.movement("", found, [start, end]);
                    *all += 1;
                    *met += u32::from(movement.is_accepted());
                }
            }
            adapter = Some(run.adapter);
        }
        let of_arm = |(arm, [met, all]): (&LocalStepArm, &[u32; 2])| {
            println!("LOCAL-STEPS-630 {order} {}: {met} of {all} met", arm.id);
            (arm.id.to_owned(), json!({"intervals": all, "met": met}))
        };
        let arms = LOCAL_STEP_ARMS.iter().zip(&counts).map(of_arm);
        report.insert(order.into(), arms.collect::<serde_json::Map<_, _>>().into());
        let is_expected = |[met, all]: &[u32; 2]| (met == all) == (order == "new_pair");
        assert!(counts.iter().all(is_expected), "{order}: {counts:?}");
    }
    write_local_report("pair-order", &adapter.unwrap(), &report.into());
}

/// Production instead of 11.2, as the four named rules of the registration. They hold for one local step.
fn production_rules(without: Option<&str>) -> Vec<(&'static str, &'static str)> {
    let has = |name| without != Some(name);
    let mut rules = Vec::new();
    if has("pair") {
        rules.extend(PAIR_BEFORE);
    }
    // The height that the mean wind and its correction give comes first. The kernel leaves a particle
    // alone that this takes above the layer.
    if has("vertical_wind") {
        rules.extend([
            (
                KEEP_WIND,
                if has("ground") {
                    "    local_steps[lane].u = wind.x;
    local_steps[lane].v = wind.y;
    local_steps[lane].w = wind.z;
    if (pbl_samples[lane].w >= 0.0) { particles[lane].pos_z = max(below_top(p.pos_z + p.vel_w * f32(params.step_s)), 0.0); }
"
                } else {
                    "    local_steps[lane].u = wind.x;
    local_steps[lane].v = wind.y;
    local_steps[lane].w = wind.z;
    if (pbl_samples[lane].w >= 0.0) { particles[lane].pos_z = mirrored_at_ground(below_top(p.pos_z + p.vel_w * f32(params.step_s)), h); }
"
                },
            ),
            (
                ADVANCE_TURN,
                "(!(particles[lane].pos_z > pbl_samples[lane].w && local_steps[lane].progress == progress_of(params.local_step, 1u)) && !is_turn(lane, progress_of(params.local_step, 2u)))) { return; }
",
            ),
            (
                "below_top(p.pos_z + local_steps[lane].w * dt)",
                "below_top(p.pos_z)",
            ),
            (
                "transport_winds[2u * n + lane] = last.z;",
                "transport_winds[2u * n + lane] = select(last.z, transport_winds[5u * n + lane], local_steps[lane].above_layer_s == 0u);",
            ),
        ]);
    }
    if has("second_wind") {
        rules.extend([
            (
                "    transport_winds[2u * params.capacity + lane] = 0.0;\n",
                "    transport_winds[2u * params.capacity + lane] = 0.0;
    if (r.above_layer_s == 0u) {
        local_steps[lane].pad0 = bitcast<u32>(particles[lane].pos_z);
        particles[lane].pos_z = r.start_height_m;
        transport_winds[2u * params.capacity + lane] = r.w;
    }
",
            ),
            (
                "        local_steps[lane].flags |= IS_CORRECTED;\n",
                "        local_steps[lane].flags |= IS_CORRECTED;
        let kept_m = bitcast<f32>(local_steps[lane].pad0) + (transport_winds[5u * n + lane] - transport_winds[2u * n + lane]) * 0.5 * f32(params.interval_s);
        if (local_steps[lane].above_layer_s == 0u) { local_steps[lane].pad0 = bitcast<u32>(mirrored_at_ground(kept_m, local_steps[lane].mixing_height_m)); }
",
            ),
            (
                "    particles[lane].turb_u = local_steps[lane].turb_u;\n",
                "    particles[lane].turb_u = local_steps[lane].turb_u;
    if (local_steps[lane].above_layer_s == 0u) { particles[lane].pos_z = bitcast<f32>(local_steps[lane].pad0); }
",
            ),
        ]);
    }
    if has("ground") {
        rules.extend([
            (
                "mirrored_at_ground(height_m, local_steps[lane].mixing_height_m)",
                "max(height_m, 0.0)",
            ),
            (
                "pbl_samples[lane].w = -r.mixing_height_m;",
                "pbl_samples[lane].w = select(-r.mixing_height_m, r.mixing_height_m, r.above_layer_s == 0u);",
            ),
        ]);
    }
    rules
}

/// Four named rules are the whole difference between the arm Baseline and production.
///
/// Production runs unchanged, with its own random numbers. The diagnostic run draws the same ones.
#[test]
#[ignore = "minutes on a required adapter; stored reports: timestep_local.py check"]
fn test_local_steps_differ_from_production_by_four_rules() {
    let rows = local_rows();
    let baseline = named_arms(&["Baseline"]);
    let names = ["pair", "vertical_wind", "second_wind", "ground"];
    let mut exchanged = LocalFindings::default();
    let mut without = names.map(|_| LocalFindings::default());
    let mut unchanged = LocalFindings::default();
    let mut adapter = None;
    for case in &local_cases() {
        let mut plan = LocalPlan::new(case, &[]);
        plan.arms = vec![None];
        plan.numbers = LocalNumbers::Own;
        let production = run_local(&plan, &rows).unwrap();
        let vertical_m_s: Vec<[f32; LANES]> = production.intervals[0]
            .iter()
            .map(|interval| std::array::from_fn(|lane| interval.end[lane].vel_w))
            .collect();
        let mut compare = |findings: &mut LocalFindings, rules| {
            let mut plan = LocalPlan::new(case, &baseline);
            plan.numbers = LocalNumbers::Production;
            plan.rules = rules;
            plan.vertical_m_s.clone_from(&vertical_m_s);
            let run = run_local(&plan, &rows).unwrap();
            findings.against_production(case, &run, &production);
            adapter = Some(run.adapter);
        };
        compare(&mut exchanged, production_rules(None));
        compare(&mut unchanged, Vec::new());
        for (name, findings) in names.iter().zip(&mut without) {
            compare(findings, production_rules(Some(name)));
        }
    }
    let mut report = json!({"exchanged": exchanged.summary(), "arm": unchanged.summary()});
    for (name, findings) in names.iter().zip(&without) {
        report["without"][name] = findings.summary();
    }
    write_local_report("production", &adapter.unwrap(), &report);
    for (quantity, (ratio, row)) in &exchanged.worst {
        println!("LOCAL-STEPS-630 production {quantity}: {ratio:.3} of the bound at {row}");
    }
    assert!(exchanged.is_accepted(), "{:?}", exchanged.broken);
    for (name, findings) in names.iter().zip(&without) {
        println!(
            "LOCAL-STEPS-630 without {name}: {:.1} of the bound",
            findings.largest()
        );
        assert!(!findings.is_accepted(), "{name} makes no difference");
    }
}

/// Numbers of the registered address, as the host computes them, in the order of the original.
fn address_table(arm: LocalStepArm, arm_term: u32, interval: u32) -> Vec<f32> {
    let config = ForwardTimeLoopConfig::default();
    let steps = OUTER_S / arm.local_step_s;
    let blocks = (2 + arm.substeps).div_ceil(4);
    let mut table = vec![0.0; LANES * TABLE];
    for (lane, numbers) in table.chunks_mut(TABLE).enumerate() {
        for step in 0..steps {
            let index = (interval * steps + step) * LANES as u32 + lane as u32;
            let mut base = config.initial_philox_counter;
            // 4 * 2^64, and the term of the arm at bit 48.
            base = philox_counter_add(base, u64::from(arm_term) << 48);
            base[2] += 4;
            let base = philox_counter_add(base, u64::from(index * blocks));
            for draw in 0..2 + arm.substeps {
                let counter = philox_counter_add(base, u64::from(draw / 4));
                let words = philox4x32_uniforms(counter, config.philox_key);
                let half = 2 * (draw as usize % 4 / 2);
                let (even, odd) = limited_normals(words[half], words[half + 1]);
                let entry = if draw < 2 { draw } else { draw + 1 };
                numbers[(step * (3 + arm.substeps) + entry) as usize] =
                    if draw % 2 == 0 { even } else { odd };
            }
        }
    }
    table
}

/// The device draws the numbers of the registered address, and the slot of a particle has no influence.
#[test]
#[ignore = "minutes on a required adapter; stored reports: timestep_local.py check"]
fn test_local_steps_draw_the_registered_numbers() {
    let rows = local_rows();
    let cases = local_cases();
    let case = cases.iter().find(|case| case.name == "neutral").unwrap();
    let run = |arms: &[LocalStepArm], numbers: LocalNumbers, slots: Option<[usize; LANES]>| {
        let mut plan = LocalPlan::new(case, arms);
        plan.numbers = numbers;
        plan.slots = slots.unwrap_or(plan.slots);
        run_local(&plan, &rows).unwrap()
    };
    let tables = |term: fn(LocalStepArm) -> u32| {
        let tables = (0_u32..).zip(LOCAL_STEP_ARMS).flat_map(|(index, arm)| {
            // Interval zero of the run is the release.
            [1, 2].map(|call| address_table(arm, term(arm), 2 * index + call))
        });
        LocalNumbers::Tables(tables.collect())
    };
    let own = run(&LOCAL_STEP_ARMS, LocalNumbers::Own, None);
    let expected = run(
        &LOCAL_STEP_ARMS,
        tables(|arm| 32 * arm.local_step_s + arm.substeps),
        None,
    );
    let other = run(
        &LOCAL_STEP_ARMS,
        tables(|arm| 32 * arm.local_step_s + arm.substeps + 1),
        None,
    );
    for (index, arm) in LOCAL_STEP_ARMS.iter().enumerate() {
        let findings = |found: &LocalRun| {
            let mut findings = LocalFindings::default();
            let of = |run: &LocalRun, call: usize| -> Vec<Particle> {
                let interval = &run.intervals[index][call];
                interval.steps.iter().flatten().copied().collect()
            };
            for call in 0..CALLS {
                let (found, own) = (of(found, call), of(&own, call));
                assert_eq!(found.len(), own.len());
                for (found, own) in found.iter().zip(&own) {
                    let sigw = (own.pos_z <= case.mixing_height_m).then_some(case.layer[0].into());
                    findings.state(arm.id, found, &State::of(own), sigw);
                }
            }
            findings
        };
        let (right, wrong) = (findings(&expected), findings(&other));
        println!(
            "LOCAL-STEPS-630 address {}: {:.3} of the bound, another arm {:.0}",
            arm.id,
            right.largest(),
            wrong.largest()
        );
        assert!(right.is_accepted(), "{:?} {:?}", right.worst, right.broken);
        assert!(wrong.largest() > REJECTION);
    }

    let reordered = run(
        &LOCAL_STEP_ARMS,
        LocalNumbers::Own,
        Some([5, 2, 7, 0, 3, 6, 1, 4]),
    );
    for (found, own) in reordered
        .intervals
        .iter()
        .flatten()
        .zip(own.intervals.iter().flatten())
    {
        assert_eq!(found.steps.len(), own.steps.len());
        let bytes = |interval: &LocalInterval| -> Vec<u8> {
            let steps = interval.steps.iter().flatten().chain(&interval.end);
            steps
                .flat_map(|particle| bytemuck::bytes_of(particle).to_vec())
                .collect()
        };
        assert_eq!(bytes(found), bytes(own));
        assert_eq!(found.records, own.records);
    }
}

/// Every missing pass and every invalid value ends the run.
#[test]
#[ignore = "minutes on a required adapter; stored reports: timestep_local.py check"]
fn test_local_steps_fail_closed() {
    let (rows, cases) = (local_rows(), local_cases());
    let attempt = |case: &str, arm: &str, fault: Option<LocalFault>| {
        let case = cases.iter().find(|found| found.name == case).unwrap();
        let mut plan = LocalPlan::new(case, &named_arms(&[arm]));
        plan.fault = fault;
        run_local(&plan, &rows)
    };
    let (stable, leaving) = ("stable", "exit-troposphere");
    assert!(attempt(stable, "C", None).is_ok());
    assert!(attempt(leaving, "C", None).is_ok());
    let stage = |stage: LocalStage, local_step| LocalFault::SkippedStage(stage as u32, local_step);
    // BEGIN is no later pass, and its lanes still hold the end of the interval before.
    let faults = [
        stage(LocalStage::Begin, 0),
        stage(LocalStage::Admit, 0),
        stage(LocalStage::Admit, 3),
        stage(LocalStage::Turbulence, 0),
        stage(LocalStage::Turbulence, 4),
        stage(LocalStage::Advance, 0),
        stage(LocalStage::Advance, 4),
        stage(LocalStage::Finish, 5),
        stage(LocalStage::Predict, 5),
        stage(LocalStage::Correct, 5),
        stage(LocalStage::Close, 5),
        LocalFault::SkippedSampler(SkippedSampler::Pbl),
        LocalFault::SkippedSampler(SkippedSampler::Density),
        LocalFault::NonFiniteState(0),
        LocalFault::NonFiniteState(1),
        LocalFault::NonFiniteState(2),
        LocalFault::NonFiniteWind,
        LocalFault::MissingTropopause,
        LocalFault::UntakenResult,
    ];
    let mut accepted = Vec::new();
    for fault in faults {
        match attempt(leaving, "C", Some(fault)) {
            Ok(_) => accepted.push(fault),
            Err(error) => println!("LOCAL-STEPS-630 refusal {fault:?}: {error}"),
        }
    }
    assert_eq!(accepted, []);
}

/// A run that the route does not cover, and an arm that nobody registered, are refused before a step.
#[test]
#[ignore = "required adapter, run with the other tests of the local steps"]
fn test_local_steps_refuse_other_runs() {
    let grid = GridDomain {
        xlon0: 0.0,
        ylat0: 0.0,
        dx: 1.0,
        dy: 1.0,
        nx: POINTS,
        ny: POINTS,
    };
    let scale = VelocityToGridScale::IDENTITY;
    let attempt = |interval_s, scaling, keeps_deposition: bool, arm| {
        let driver = Driver::with_scaling(1, &grid, 2, [2, interval_s], (scaling, scale));
        let Driver::Forward(mut driver) = driver else {
            unreachable!("a forward run")
        };
        if !keeps_deposition {
            driver.test_remove_deposition();
        }
        driver
            .use_local_steps(arm)
            .map_err(|error| error.to_string())
    };
    let (local, arm) = (
        ForwardXDisplacementScaling::StageLocalLatitude,
        LOCAL_STEP_ARMS[3],
    );
    assert_eq!(attempt(300, local, false, arm), Ok(()));
    let other = LocalStepArm {
        substeps: arm.substeps + 1,
        ..arm
    };
    for (found, reason) in [
        (
            attempt(60, local, false, arm),
            "another interval than 300 s",
        ),
        (
            attempt(300, ForwardXDisplacementScaling::FixedRunScale, false, arm),
            "a fixed X scale",
        ),
        (attempt(300, local, true, arm), "with deposition"),
        (attempt(300, local, false, other), "no registered arm"),
    ] {
        let error = found.expect_err(reason);
        assert!(error.contains(reason), "{error}");
    }
}
