//! Steps above the boundary layer in both production drivers (#643). Required adapter.
//!
//! The rows are those of `above-pbl-643-v1`: section S, which shows the column and the analysis of the
//! tropopause, and section E, whose particles leave the layer and enter it again. The bounds stand in the
//! registration there, the comparisons and the wrong rules in `above-layer-candidate-643-v1`, both
//! from before the first device value. The random numbers are those of the original.
//!
//! A step here is a whole interval, as in arm F300. The original moves a particle in the layer with the
//! wind after its turbulence, and makes a step above the layer in the rest of an interval. Those
//! differences belong to #630, so an interval that starts in the layer with a vertical wind has no
//! verdict.

use super::*;
use crate::constants::{CPA, GA, R_AIR};
use crate::gpu::{
    advection_resident::TEST_HEIGHT_RULE, release_turbulence::tests::host_numbers,
    turbulence_inputs::StepNumbers,
};
use crate::physics::VelocityToGridScale;
use crate::simulation::TimeLoopError;

const INPUT: &str = include_str!("../../../fixtures/turbulence/above-pbl-643-v1/input.txt");
/// Points of the grid of the original driver in each direction, one degree apart from (0, 0).
const POINTS: usize = 3;
const COLUMNS: usize = POINTS * POINTS;
const METRES_PER_DEGREE: f64 = 111_200.0;
/// Time between the two analyses \[s\].
const MEMORY_INTERVAL_S: i64 = 8_192;
const COMPLETE: u32 = 2;
const SURFACE_PRESSURE_PA: f32 = 101_325.0;
const SURFACE_TEMPERATURE_K: f32 = 280.0;
/// Registered rule of the horizontal velocity: m/s, or relative.
const HORIZONTAL_RULE: [f64; 2] = [1e-4, 1e-4];

/// Height \[m\] and status of the tropopause in each column.
type Tropopause = [(f32, u32); COLUMNS];

/// Everything of a run that does not change from step to step.
#[derive(Clone, Copy, Debug)]
struct Setting {
    direction: i64,
    interval_s: i64,
    /// Start of the first prescribed step after the first analysis in the direction of time \[s\].
    offset_s: i64,
    wind_m_s: [f32; 2],
    /// u\* \[m/s\], w\* \[m/s\] and 1/L \[1/m\].
    layer: [f32; 3],
    /// The analysis that the original reads (`memind(1)`), then the other one. None for a run without.
    tropopause: Option<[Tropopause; 2]>,
}

/// What changes from step to step.
#[derive(Clone, Copy, Debug)]
struct Weather {
    mixing_height_m: f32,
    wind_m_s: f32,
}

#[derive(Clone, Copy, Debug)]
struct Place {
    /// Longitude and latitude \[degrees\] and height \[m\].
    position: [f64; 3],
    state: State,
}

impl Place {
    fn prescribe(&self, particle: &mut Particle) {
        let [x, y, z] = self.position;
        (particle.cell_x, particle.cell_y) = (x.floor() as i32, y.floor() as i32);
        (particle.pos_x, particle.pos_y) = (x.fract() as f32, y.fract() as f32);
        particle.pos_z = z as f32;
        [particle.turb_u, particle.turb_v, particle.turb_w] = self.state.velocity;
        particle.cbt = self.state.sign;
    }

    fn of(particle: &Particle) -> Self {
        let sum = |cell: i32, fraction: f32| f64::from(cell) + f64::from(fraction);
        Self {
            position: [
                sum(particle.cell_x, particle.pos_x),
                sum(particle.cell_y, particle.pos_y),
                f64::from(particle.pos_z),
            ],
            state: State::of(particle),
        }
    }

    /// As in `advance`: the binary32 height against h.
    fn is_above(&self, mixing_height_m: f32) -> bool {
        self.position[2] as f32 > mixing_height_m
    }
}

/// One wrong text of each shader at most: (old, new).
#[derive(Clone, Copy, Default)]
struct Wrong {
    gate: Option<Rule>,
    lane: Option<Rule>,
    height: Option<Rule>,
}

struct Trajectories {
    /// Before the first and after each step, in the order of the starts.
    states: Vec<Vec<Particle>>,
    kernels: &'static str,
    adapter: GpuAdapterEvidence,
}

/// A column of the #180 fixture at every point, so that no field has a horizontal gradient.
fn snapshots(epochs: [i64; 2]) -> [Snapshot; 2] {
    let mut snapshots = sources(0, 1);
    for (snapshot, epoch) in snapshots.iter_mut().zip(epochs) {
        let grid = &mut snapshot.horizontal_grid;
        let points = grid.nx * grid.ny;
        (grid.nx, grid.ny) = (POINTS, POINTS);
        for field in &mut snapshot.fields {
            (field.shape[0], field.shape[1]) = (POINTS, POINTS);
            let levels = field.values.chunks(points);
            field.values = levels.flat_map(|level| [level[0]; COLUMNS]).collect();
            if field.time.kind != TemporalKind::Static {
                field.time.valid_time_epoch_seconds = epoch;
            }
        }
    }
    snapshots
}

/// Upward heat flux \[W/m2\] that gives w\* with the diagnosis of host fields (`pbl_diagnostics.wgsl`).
fn heat_flux_w_m2(convective_m_s: f32, mixing_height_m: f32) -> f32 {
    let density = SURFACE_PRESSURE_PA / (R_AIR * SURFACE_TEMPERATURE_K);
    let buoyancy_flux = convective_m_s.powi(3) / mixing_height_m;
    buoyancy_flux * density * CPA * SURFACE_TEMPERATURE_K / GA
}

/// The first step releases the particles. Each further one takes its weather and its row of random
/// numbers, which are in the order of the steps and, within one, of the starts. Without numbers the
/// run draws its own.
fn run(
    setting: &Setting,
    starts: &[Place],
    weather: &[Weather],
    numbers: &[StepNumbers],
    wrong: Wrong,
) -> Result<Trajectories, TimeLoopError> {
    let Setting {
        direction,
        interval_s,
        ..
    } = *setting;
    let lanes = starts.len();
    if !numbers.is_empty() {
        assert_eq!(numbers.len(), lanes * weather.len());
        // The release step is step zero, so the row of the last step is the first one of the table.
        let mut table = numbers.to_vec();
        table.rotate_right(lanes);
        TEST_STEP_NUMBERS.set(Some(table));
    }
    TEST_LANE_RULE.set(wrong.lane);
    TEST_HEIGHT_RULE.set(wrong.height);
    let result = run_prescribed(
        setting,
        starts,
        weather,
        wrong.gate,
        [direction, interval_s],
    );
    TEST_STEP_NUMBERS.set(None);
    TEST_LANE_RULE.set(None);
    TEST_HEIGHT_RULE.set(None);
    TEST_GATE_RULE.set(None);
    result
}

fn run_prescribed(
    setting: &Setting,
    starts: &[Place],
    weather: &[Weather],
    gate: Option<Rule>,
    [direction, interval_s]: [i64; 2],
) -> Result<Trajectories, TimeLoopError> {
    // The release step must lie behind the first analysis, too. The place in the interval between the
    // analyses has no influence here, only the order of the analyses.
    let offset_s = setting.offset_s.max(interval_s);
    let first = START_SECONDS + direction * (interval_s - offset_s);
    let second = first + direction * MEMORY_INTERVAL_S;
    let epochs = [first.min(second), first.max(second)];
    let snapshots = snapshots(epochs);
    let runtimes = snapshots.each_ref().map(|s| runtime(s, "#643 zero omega"));
    let latitude = starts[0].position[1].to_radians();
    let scale = VelocityToGridScale {
        // The forward stages have their own scale at each latitude (#743).
        x_grid_per_meter: match direction {
            1 => 0.0,
            _ => (1.0 / METRES_PER_DEGREE / latitude.cos()) as f32,
        },
        y_grid_per_meter: (1.0 / METRES_PER_DEGREE) as f32,
        ..VelocityToGridScale::IDENTITY
    };
    let scaling = (ForwardXDisplacementScaling::StageLocalLatitude, scale);
    let grid = GridDomain {
        xlon0: 0.0,
        ylat0: 0.0,
        dx: 1.0,
        dy: 1.0,
        nx: POINTS,
        ny: POINTS,
    };
    let steps = [weather.len() as i64, interval_s];
    let mut driver = Driver::with_scaling(direction, &grid, starts.len(), steps, scaling);

    let context = driver.context();
    let initial = usize::from(direction == -1);
    let mut source =
        bracket_with_initial(context, snapshots.each_ref(), runtimes.each_ref(), initial);
    if let Some([mut earlier, mut later]) = setting.tropopause {
        if direction == -1 {
            std::mem::swap(&mut earlier, &mut later);
        }
        let split = [earlier, later].map(|columns| (columns.map(|c| c.0), columns.map(|c| c.1)));
        let columns = split.each_ref().map(|(m, status)| (&m[..], &status[..]));
        source = source.with_test_tropopause(context, columns);
    }
    let mut slot = CanonicalMeteorologySlot::default();
    let prepared = match &driver {
        Driver::Forward(driver) => driver.prepare_canonical_meteorology(source, &mut slot),
        Driver::Backward(driver) => driver.prepare_canonical_meteorology(source, &mut slot),
    }
    .unwrap();
    let owners = Arc::clone(prepared.resources());
    drop(prepared);
    let fill = |output: &wgpu::Buffer, value: f32| {
        let count = usize::try_from(output.size() / 4).unwrap();
        upload_control(driver.context(), output, &vec![value; count]);
    };
    // The original has a uniform density.
    for member in &owners.density_fields().unwrap()[0].members {
        let [density, gradient, _] = member.prepared_density.as_ref().unwrap().resident();
        fill(density.read_only(), 1.0);
        fill(gradient.read_only(), 0.0);
    }

    let unused = ndarray::Array1::from_vec(vec![0.0, 1.0, 2.0]);
    let wind_grid = WindFieldGrid::new(POINTS, POINTS, 3, 3, 3, 1.0, 1.0, 0.0, 0.0, unused);
    let unused_wind = uniform_wind_field(&wind_grid, 0.0, 0.0, 0.0);
    let mut surface = SurfaceFields::zeros(POINTS, POINTS);
    surface.surface_pressure_pa.fill(SURFACE_PRESSURE_PA);
    surface.temperature_2m_k.fill(SURFACE_TEMPERATURE_K);
    surface.dewpoint_2m_k.fill(275.0);
    let [friction, convective, inverse_length] = setting.layer;
    surface.friction_velocity_ms.fill(friction);
    surface.inv_obukhov_length_per_m.fill(inverse_length);

    let mut states = Vec::new();
    let mut advance = |driver: &mut Driver, now: &Weather| {
        for member in &owners.fields()[0].members {
            let uv = member.prepared_uv.as_ref().unwrap();
            let w = member.prepared_w.as_ref().unwrap();
            let [east, north] = setting.wind_m_s;
            for (output, value) in [(uv.u(), east), (uv.v(), north), (w.w(), now.wind_m_s)] {
                let count = usize::try_from(output.size() / 4).unwrap();
                upload_control(driver.context(), output, &vec![value; count]);
            }
        }
        surface.mixing_height_m.fill(now.mixing_height_m);
        let heat_flux = heat_flux_w_m2(convective, now.mixing_height_m);
        surface.sensible_heat_flux_w_m2.fill(heat_flux);
        let met = MetTimeBracket {
            canonical: Some(&owners),
            wind_t0: &unused_wind,
            wind_t1: &unused_wind,
            surface_t0: &surface,
            surface_t1: &surface,
            time_t0_seconds: epochs[0],
            time_t1_seconds: epochs[1],
        };
        let forcing = ForwardStepForcing::default();
        match driver {
            Driver::Forward(driver) => {
                pollster::block_on(driver.run_timestep(&met, &forcing)).map(drop)
            }
            Driver::Backward(driver) => {
                pollster::block_on(driver.run_timestep(&met, &forcing)).map(drop)
            }
        }
    };
    TEST_GATE_RULE.set(gate);
    advance(&mut driver, &weather[0])?;
    let mut particles = driver.particles();
    assert_eq!(particles.len(), starts.len());
    for (particle, start) in particles.iter_mut().zip(starts) {
        assert!(alive(particle));
        start.prescribe(particle);
    }
    driver.upload(&particles);
    states.push(particles);
    for now in weather {
        advance(&mut driver, now)?;
        let after = driver.particles();
        if !after.iter().all(alive) {
            // A refused step. The run must report it, at the latest when it goes on.
            advance(&mut driver, now)?;
            if let Driver::Forward(driver) = &mut driver {
                pollster::block_on(driver.finalize())?;
            }
            panic!("a run with a refused step reports success");
        }
        assert_eq!(after.len(), starts.len());
        states.push(after);
        // The step used the declared layer in every lane.
        let values = driver.sampling().test_pbl_values();
        let values =
            download_buffer_typed::<[f32; 4]>(driver.context(), values, starts.len(), "#643");
        for [u, w, l, h] in pollster::block_on(values).unwrap() {
            let found = [u, w, l, h.abs()];
            let expected = [friction, convective, inverse_length, now.mixing_height_m];
            for (found, expected) in found.into_iter().zip(expected) {
                // w* goes through a power on the device, the others are interpolated only.
                #[allow(clippy::float_cmp)] // The same value, not a near one.
                let tolerance = if expected == convective { 1e-5 } else { 5e-7 };
                let error = (found - expected).abs();
                assert!(error <= tolerance * expected.abs(), "{found} {expected}");
            }
        }
    }
    let kernels = driver.kernels();
    if matches!(driver, Driver::Forward(_)) {
        // The terminal boundary audits the masses without a transport.
        advance(&mut driver, &weather[0])?;
    }
    if let Driver::Forward(driver) = &mut driver {
        pollster::block_on(driver.finalize())?;
    }
    for particles in &states {
        let mass: f64 = particles.iter().map(|p| f64::from(p.mass[0])).sum();
        let error = (mass - 1.0).abs();
        assert!(error <= MASS_LEDGER_RELATIVE_TOLERANCE, "{mass} kg");
    }
    Ok(Trajectories {
        states,
        kernels,
        adapter: GpuAdapterEvidence::from_context(driver.context()),
    })
}

/// Words of the original input in their order.
struct Input(std::vec::IntoIter<&'static str>);

impl Input {
    /// At the first word behind section R.
    fn behind_routine_rows() -> Self {
        let count: usize = number(INPUT.lines().next().unwrap());
        let words: Vec<_> = INPUT.split_whitespace().skip(1 + 6 * count).collect();
        Self(words.into_iter())
    }

    fn word(&mut self) -> &'static str {
        self.0.next().expect("a longer input")
    }

    fn next<T: std::str::FromStr>(&mut self) -> T {
        number(self.word())
    }
}

/// Section S.
struct Sampling {
    height_m: f32,
    numbers: StepNumbers,
    /// The two memory fields, in the order `[y][x]`.
    fields_m: [[f32; COLUMNS]; 2],
    rows: Vec<SamplingRow>,
}

struct SamplingRow {
    /// Index of the field `memind(1)`.
    first: usize,
    direction: i64,
    time_s: i64,
    place: [f64; 2],
    end: [f64; 3],
}

/// One case of section E.
struct Case {
    name: &'static str,
    setting: Setting,
    weather: Vec<Weather>,
    starts: Vec<Place>,
    /// Numbers of a pair of lanes and a call.
    numbers: Vec<Vec<StepNumbers>>,
    arms: Vec<&'static str>,
}

impl Case {
    fn numbers(&self, lane: usize, call: usize) -> StepNumbers {
        self.numbers[lane / 2][call]
    }

    /// State of the original after a call: `A case arm lane call steps elapsed z x y u v w sigw icbt idt`.
    fn original(&self, arm: &str, lane: usize, call: usize) -> Original {
        let prefix = format!("A {} {arm} {} {} ", self.name, lane + 1, call + 1);
        let mut lines = ABOVE_ROWS.lines().filter(|line| line.starts_with(&prefix));
        let words: Vec<&'static str> = lines.next().unwrap().split_whitespace().collect();
        assert!(lines.next().is_none() && words.len() == 16, "{prefix}");
        Original {
            place: Place {
                position: [number(words[8]), number(words[9]), number(words[7])],
                state: original_state(&words[10..13], words[14]),
            },
            next_sigw_m_s: number(words[13]),
        }
    }
}

struct Original {
    place: Place,
    /// `sigma_w` of the next step in the layer \[m/s\].
    next_sigw_m_s: f64,
}

fn read_sections() -> (Sampling, Vec<Case>) {
    let mut input = Input::behind_routine_rows();
    let height_m = input.next();
    let third: f32 = input.next();
    let fields_m = [(); 2].map(|()| [(); COLUMNS].map(|()| input.next()));
    let count: usize = input.next();
    let mut outputs = ABOVE_ROWS.lines().filter(|line| line.starts_with("S "));
    let rows: Vec<_> = (0..count)
        .map(|_| {
            let first: usize = input.next();
            let _second: usize = input.next();
            let (direction, time_s) = (input.next(), input.next());
            let place = [input.next(), input.next()];
            let end: Vec<_> = outputs.next().unwrap().split_whitespace().collect();
            SamplingRow {
                first: first - 1,
                direction,
                time_s,
                place,
                end: [number(end[3]), number(end[4]), number(end[2])],
            }
        })
        .collect();
    assert!(rows.len() == 40 && outputs.next().is_none());
    let sampling = Sampling {
        height_m,
        numbers: [0.0, 0.0, third, 0.0, 0.0, 0.0, 0.0],
        fields_m,
        rows,
    };

    let (cases, arm_count, tape): (usize, usize, usize) =
        (input.next(), input.next(), input.next());
    let arms: Vec<_> = (0..arm_count)
        .map(|_| {
            let arm = input.word();
            let _local_step_s: i64 = input.next();
            arm
        })
        .collect();
    let cases: Vec<_> = (0..cases)
        .map(|_| read_case(&mut input, &arms, tape))
        .collect();
    assert!(cases.len() == 10 && input.0.next().is_none());
    (sampling, cases)
}

fn read_case(input: &mut Input, arms: &[&'static str], tape: usize) -> Case {
    let name = input.word();
    let (direction, interval_s) = (input.next(), input.next());
    let [calls, lanes, arm_count]: [usize; 3] = [input.next(), input.next(), input.next()];
    let tropopause_m: f32 = input.next();
    let setting = Setting {
        direction,
        interval_s,
        offset_s: 0,
        wind_m_s: [input.next(), input.next()],
        layer: [input.next(), input.next(), input.next()],
        tropopause: Some([[(tropopause_m, COMPLETE); COLUMNS]; 2]),
    };
    let weather = (0..calls)
        .map(|_| Weather {
            mixing_height_m: input.next(),
            wind_m_s: input.next(),
        })
        .collect();
    let starts = (0..lanes)
        .map(|_| Place {
            position: [1.0, 1.0, input.next()],
            state: State {
                velocity: [input.next(), input.next(), input.next()],
                sign: input.next(),
            },
        })
        .collect();
    let mut row = || -> StepNumbers {
        let row: Vec<f32> = (0..tape).map(|_| input.next()).collect();
        row[..7].try_into().unwrap()
    };
    let numbers = (0..lanes / 2)
        .map(|_| (0..calls).map(|_| row()).collect())
        .collect();
    Case {
        name,
        setting,
        weather,
        starts,
        numbers,
        arms: arms[..arm_count].to_vec(),
    }
}

/// Displacement in `[x, y]` as a velocity upwind or downwind of the run \[m/s\], and in z \[m\].
fn movement(from: &Place, to: &Place, setting: &Setting) -> [f64; 3] {
    let [dx, dy, dz] = [0, 1, 2].map(|k| to.position[k] - from.position[k]);
    let scale = METRES_PER_DEGREE / (setting.interval_s * setting.direction) as f64;
    let parallel = from.position[1].to_radians().cos();
    [dx * scale * parallel, dy * scale, dz]
}

fn is_equal(candidate: f64, original: f64, [absolute, relative]: [f64; 2]) -> bool {
    let error = (candidate - original).abs();
    error <= absolute || error <= relative * candidate.abs().max(original.abs())
}

/// Registered rules of a step above the layer: velocities along the ground, displacement and state.
fn is_step_accepted(candidate: [f64; 3], original: [f64; 3], states: [State; 2]) -> bool {
    (0..2).all(|k| is_equal(candidate[k], original[k], HORIZONTAL_RULE))
        && deviation(candidate[2], original[2]) <= 1.0
        && states[0].words() == states[1].words()
}

fn write_rows(
    quantity: &str,
    input: &str,
    adapter: &GpuAdapterEvidence,
    values: [Vec<f64>; 2],
    policy: [f64; 2],
) {
    let findings = Findings {
        adapter: Some(adapter.clone()),
        ..Findings::default()
    };
    let mut evidence = paired("643", quantity, &findings, values, policy);
    evidence.case_id = format!("ABOVE-LAYER-643-{quantity}");
    let shaders = concat!(
        include_str!("../../shaders/above_layer_turbulence.wgsl"),
        include_str!("../../shaders/pbl_sample_gate.wgsl"),
        include_str!("../../shaders/above_layer_height.wgsl"),
        include_str!("../../shaders/advection_predictor_query.wgsl"),
        include_str!("../../shaders/advection_corrector.wgsl"),
        include_str!("../../shaders/turbulence_lane_inputs.wgsl"),
        include_str!("../../shaders/langevin_fused.wgsl"),
        include_str!("../../shaders/hanna_params.wgsl"),
        include_str!("../../shaders/langevin.wgsl")
    );
    let sha256 = |text: &str| sha256_hex(text.replace("\r\n", "\n").as_bytes());
    evidence.candidate.shader_sha256 = sha256(shaders);
    evidence.candidate.input_sha256 = sha256(input);
    println!(
        "ABOVE-LAYER-643-EVIDENCE: {}",
        serde_json::to_string(&evidence).unwrap()
    );
    evidence.require_paired_pass().unwrap();
}

/// Rows of section S whose column or analysis the candidate reads otherwise.
fn sampling_rejections(
    sampling: &Sampling,
    gate: Option<Rule>,
    is_swapped: bool,
) -> (Vec<usize>, [Vec<f64>; 2], GpuAdapterEvidence) {
    let mut rejected = Vec::new();
    let mut displacements = [Vec::new(), Vec::new()];
    let mut adapter = None;
    for (group, rows) in sampling.rows.chunks(8).enumerate() {
        let of = |row: &SamplingRow| (row.first, row.direction, row.time_s);
        assert!(rows.iter().all(|row| of(row) == of(&rows[0])));
        let row = &rows[0];
        let order = [row.first, 1 - row.first].map(|field| {
            let field = if is_swapped { 1 - field } else { field };
            sampling.fields_m[field].map(|height_m| (height_m, COMPLETE))
        });
        let setting = Setting {
            direction: row.direction,
            interval_s: INTERVAL_S,
            offset_s: row.time_s.abs(),
            wind_m_s: [0.0; 2],
            layer: [FRICTION_VELOCITY_M_S, 0.0, 0.0],
            tropopause: Some(order),
        };
        let state = State {
            velocity: [0.0; 3],
            sign: 1,
        };
        let starts: Vec<_> = rows
            .iter()
            .map(|row| Place {
                position: [row.place[0], row.place[1], f64::from(sampling.height_m)],
                state,
            })
            .collect();
        let weather = [Weather {
            mixing_height_m: 100.0,
            wind_m_s: 0.0,
        }];
        let wrong = Wrong {
            gate,
            ..Wrong::default()
        };
        let numbers = vec![sampling.numbers; rows.len()];
        let found = run(&setting, &starts, &weather, &numbers, wrong).unwrap();
        for (index, (row, particle)) in rows.iter().zip(&found.states[1]).enumerate() {
            let end = Place::of(particle);
            assert_eq!(end.position[..2], row.end[..2], "no horizontal movement");
            assert_eq!(end.state.words(), state.words());
            let original = row.end[2] - f64::from(sampling.height_m);
            let candidate = end.position[2] - f64::from(sampling.height_m);
            if deviation(candidate, original) > 1.0 {
                rejected.push(8 * group + index + 1);
            }
            displacements[0].push(original);
            displacements[1].push(candidate);
        }
        adapter = Some(found.adapter);
    }
    (rejected, displacements, adapter.unwrap())
}

/// The column `int(x), int(y)` of the analysis at or before the start, in both directions of time.
#[test]
fn test_above_layer_driver_reads_the_original_tropopause() {
    let (sampling, _) = read_sections();
    let (rejected, displacements, adapter) = sampling_rejections(&sampling, None, false);
    assert_eq!(rejected, [0_usize; 0]);
    println!(
        "ABOVE-LAYER-643 S: {} rows accepted",
        displacements[0].len()
    );
    let policy = [DISPLACEMENT_M, DISPLACEMENT_RELATIVE];
    write_rows("S-displacement", INPUT, &adapter, displacements, policy);

    let nearest = (
        "vec2<i32>(vec2<f32>(cell) + fraction)",
        "vec2<i32>(vec2<f32>(cell) + fraction + 0.5)",
    );
    let (nearest, ..) = sampling_rejections(&sampling, Some(nearest), false);
    let (other_analysis, ..) = sampling_rejections(&sampling, None, true);
    println!(
        "ABOVE-LAYER-643 S wrong rules: nearest column {}, other analysis {} rows rejected",
        nearest.len(),
        other_analysis.len()
    );
    assert!(!nearest.is_empty());
    assert_eq!(other_analysis.len(), 40);
}

/// An interval of the original that starts above the layer.
struct Interval {
    label: String,
    setting: Setting,
    weather: Weather,
    numbers: StepNumbers,
    start: Place,
    end: Place,
}

/// All of them, from every arm. Intervals that share a run are in one group.
fn intervals(cases: &[Case]) -> Vec<Vec<Interval>> {
    let mut groups = BTreeMap::<String, Vec<Interval>>::new();
    for case in cases {
        for arm in &case.arms {
            for (lane, start) in case.starts.iter().enumerate() {
                let mut start = *start;
                for (call, weather) in case.weather.iter().enumerate() {
                    let end = case.original(arm, lane, call).place;
                    if start.is_above(weather.mixing_height_m) {
                        let group = format!("{:?} {weather:?}", case.setting);
                        groups.entry(group).or_default().push(Interval {
                            label: format!("{} {arm} {} {}", case.name, lane + 1, call + 1),
                            setting: case.setting,
                            weather: *weather,
                            numbers: case.numbers(lane, call),
                            start,
                            end,
                        });
                    }
                    start = end;
                }
            }
        }
    }
    groups.into_values().collect()
}

/// What a group gives: accepted or not for each interval, and the compared values of the accepted run.
struct Compared {
    accepted: Vec<bool>,
    horizontal: [Vec<f64>; 2],
    vertical: [Vec<f64>; 2],
    found: Trajectories,
}

fn compare_group(group: &[Interval], wrong: Wrong) -> Result<Compared, TimeLoopError> {
    let starts: Vec<_> = group.iter().map(|interval| interval.start).collect();
    let numbers: Vec<_> = group.iter().map(|interval| interval.numbers).collect();
    let found = run(
        &group[0].setting,
        &starts,
        &[group[0].weather],
        &numbers,
        wrong,
    )?;
    let mut compared = Compared {
        accepted: Vec::new(),
        horizontal: [Vec::new(), Vec::new()],
        vertical: [Vec::new(), Vec::new()],
        found,
    };
    for (lane, interval) in group.iter().enumerate() {
        let [start, end] = [0, 1].map(|step| Place::of(&compared.found.states[step][lane]));
        let candidate = movement(&start, &end, &interval.setting);
        let original = movement(&interval.start, &interval.end, &interval.setting);
        let states = [start.state, end.state];
        // The original keeps the state in each of these intervals.
        assert_eq!(interval.start.state.words(), interval.end.state.words());
        compared
            .accepted
            .push(is_step_accepted(candidate, original, states));
        for (index, movement) in [original, candidate].into_iter().enumerate() {
            compared.horizontal[index].extend(&movement[..2]);
            compared.vertical[index].push(movement[2]);
        }
    }
    Ok(compared)
}

/// Every interval of the original that starts above the layer, one step from its own state.
#[test]
fn test_above_layer_driver_matches_every_original_step() {
    let (_, cases) = read_sections();
    let groups = intervals(&cases);
    let count: usize = groups.iter().map(Vec::len).sum();
    let mut kernels = BTreeMap::<&str, usize>::new();
    let mut values = [(); 2].map(|()| [Vec::new(), Vec::new()]);
    let mut adapter = None;
    for group in &groups {
        let compared = compare_group(group, Wrong::default()).unwrap();
        for (interval, is_accepted) in group.iter().zip(&compared.accepted) {
            assert!(is_accepted, "{}", interval.label);
        }
        for (all, found) in values
            .iter_mut()
            .zip([&compared.horizontal, &compared.vertical])
        {
            for (all, found) in all.iter_mut().zip(found) {
                all.extend(found);
            }
        }
        *kernels.entry(compared.found.kernels).or_default() += group.len();
        adapter = Some(compared.found.adapter);
    }
    println!(
        "ABOVE-LAYER-643 E: {count} intervals in {} runs accepted, kernels {kernels:?}",
        groups.len()
    );
    let adapter = adapter.unwrap();
    let [horizontal, vertical] = values;
    write_rows("E-horizontal", INPUT, &adapter, horizontal, HORIZONTAL_RULE);
    let policy = [DISPLACEMENT_M, DISPLACEMENT_RELATIVE];
    write_rows("E-displacement", INPUT, &adapter, vertical, policy);
}

/// Wrong rules of the two registrations that need the transport or the stored state.
#[test]
fn test_above_layer_driver_rejects_the_registered_wrong_rules() {
    const ADMITTED: &str = "if (admit_above_layer(lane)) { return; }";
    let gate = |from, to| Wrong {
        gate: Some((from, to)),
        ..Wrong::default()
    };
    let height = |from, to| Wrong {
        height: Some((from, to)),
        ..Wrong::default()
    };
    let (_, cases) = read_sections();
    let groups = intervals(&cases);
    let rules = [
        (
            "overwritten-state",
            "collapse-troposphere",
            gate(
                "winds[2u * params.capacity + lane] = particles[lane].turb_w;",
                "",
            ),
        ),
        (
            "overwritten-state, along and across",
            "collapse-troposphere",
            gate("winds[lane] = pair.x;", ""),
        ),
        (
            "no-ground-rule",
            "above-ground",
            height(
                "return min(mixing_height_m * BELOW_MIXING_HEIGHT, -height_m);",
                "return height_m;",
            ),
        ),
        (
            "ground rule without the mixing height",
            "above-ground",
            height(
                "return min(mixing_height_m * BELOW_MIXING_HEIGHT, -height_m);",
                "return -height_m;",
            ),
        ),
        (
            "turned-noise",
            "collapse-troposphere",
            gate(
                ADMITTED,
                "if (admit_above_layer(lane)) { \
                 let move_m_s = turned(wind, vec2<f32>(particles[lane].turb_u, particles[lane].turb_v)); \
                 particles[lane].turb_u = move_m_s.x; particles[lane].turb_v = move_m_s.y; return; }",
            ),
        ),
        (
            "unmirrored-noise, vertical",
            "above-only-backward",
            height(
                "wind_m_s + particles[lane].turb_w;",
                "wind_m_s + particles[lane].turb_w * sign(params.dt);",
            ),
        ),
        (
            "unmirrored-noise, along the ground",
            "above-only-backward",
            gate(
                "particles[lane].turb_u = velocity.x;",
                "particles[lane].turb_u = -velocity.x;",
            ),
        ),
        (
            "no vertical noise in the transport",
            "above-only-forward",
            height("wind_m_s + particles[lane].turb_w;", "wind_m_s;"),
        ),
    ];
    for (name, case, wrong) in rules {
        let starts_with = |group: &&Vec<Interval>| group[0].label.starts_with(case);
        let group = groups.iter().find(starts_with).unwrap();
        let rejected = match compare_group(group, wrong) {
            Ok(compared) => compared.accepted.iter().filter(|ok| !**ok).count(),
            // The transport refuses a height below the ground.
            Err(error) => {
                println!("ABOVE-LAYER-643 E wrong rule {name}: {error}");
                group.len()
            }
        };
        println!(
            "ABOVE-LAYER-643 E wrong rule {name}: {rejected} of {} intervals rejected",
            group.len()
        );
        assert!(rejected > 0, "{name}");
    }
}

/// Velocities of the documented formula, for the steps whose start the original does not have.
fn formula(height_m: f64, tropopause_m: f64, interval_s: f64, numbers: StepNumbers) -> [f64; 3] {
    let [first, second, third] = [0, 1, 2].map(|k| f64::from(numbers[k]));
    let (horizontal, vertical) = (2.0 * 50.0 / interval_s, 2.0 * 0.1 / interval_s);
    if height_m < tropopause_m {
        let scale = horizontal.sqrt();
        return [first * scale, second * scale, 0.0];
    }
    if height_m < tropopause_m + 1_000.0 {
        let weight = (height_m - tropopause_m) / 1_000.0;
        let scale = (horizontal * (1.0 - weight)).sqrt();
        let upwards = third * (vertical * weight).sqrt() + 1e-4;
        return [first * scale, second * scale, upwards];
    }
    [0.0, 0.0, first * vertical.sqrt()]
}

/// Key, counter of the step and identity reach the gate from both drivers: the registered address.
#[test]
fn test_above_layer_driver_draws_its_registered_numbers() {
    const LANES: u32 = 16;
    const TROPOPAUSE_M: f32 = 4_000.0;
    let key = ForwardTimeLoopConfig::default().philox_key;
    assert_eq!(key, BackwardTimeLoopConfig::default().philox_key);
    for direction in [1, -1] {
        let setting = Setting {
            direction,
            interval_s: INTERVAL_S,
            offset_s: 0,
            wind_m_s: [0.0; 2],
            layer: [FRICTION_VELOCITY_M_S, 0.0, 0.0],
            tropopause: Some([[(TROPOPAUSE_M, COMPLETE); COLUMNS]; 2]),
        };
        // One half uses two numbers, the other one is in the band and uses three.
        let starts: Vec<_> = (0..LANES)
            .map(|lane| Place {
                position: [1.0, 1.0, [900.0, 4_500.0][lane as usize % 2]],
                state: start(0.0).state,
            })
            .collect();
        let weather = [Weather {
            mixing_height_m: MIXING_HEIGHT_M,
            wind_m_s: 0.0,
        }; 3];
        let found = run(&setting, &starts, &weather, &[], Wrong::default()).unwrap();
        let mut agreements = [0; 2];
        for step in 1..=weather.len() {
            for lane in 0..LANES as usize {
                let [from, to] = [step - 1, step].map(|at| &found.states[at][lane]);
                let id = to.logical_identity().expect("an identity");
                assert_eq!(from.logical_identity(), Some(id));
                let id = id.index();
                let [from, to] = [from, to].map(Place::of);
                let agrees = |step: u32| {
                    // Base counter zero, then 3 * 2^64 + step * N + id.
                    let numbers = host_numbers([step * LANES + id, 0, 3, 0], key);
                    let numbers = [numbers[0], numbers[1], numbers[2], 0.0, 0.0, 0.0, 0.0];
                    let (height_m, interval_s) = (from.position[2], INTERVAL_S as f64);
                    let [east, north, upwards] =
                        formula(height_m, f64::from(TROPOPAUSE_M), interval_s, numbers);
                    let rise_m = upwards * interval_s * direction as f64;
                    let expected = [east, north, rise_m];
                    let candidate = movement(&from, &to, &setting);
                    is_step_accepted(candidate, expected, [from.state, to.state])
                };
                let step = u32::try_from(step).unwrap();
                agreements[0] += usize::from(agrees(step));
                agreements[1] += usize::from(agrees(step - 1));
            }
        }
        println!(
            "ABOVE-LAYER-643 address {direction}: {} of {} steps agree, {} with the block before",
            agreements[0],
            LANES as usize * weather.len(),
            agreements[1]
        );
        assert_eq!(agreements, [LANES as usize * weather.len(), 0]);
    }
}

/// Counts of the complete excursions.
#[derive(Debug, Default)]
struct Excursions {
    steps_above: usize,
    exits: usize,
    /// Steps in the layer directly after a step above it.
    returns: usize,
    /// Intervals in the layer that were compared with the original, and those behind a return.
    compared_in_layer: usize,
    compared_returns: usize,
    compared_above: usize,
}

/// Arm F300 as complete trajectories. Every step carries the state that the candidate left.
fn follow(
    case: &Case,
    wrong: Wrong,
) -> Result<(Excursions, Vec<String>, Trajectories), TimeLoopError> {
    let lanes = case.starts.len();
    let numbers: Vec<_> = (0..case.weather.len())
        .flat_map(|call| (0..lanes).map(move |lane| case.numbers(lane, call)))
        .collect();
    let found = run(&case.setting, &case.starts, &case.weather, &numbers, wrong)?;
    let tropopause_m = f64::from(case.setting.tropopause.unwrap()[0][0].0);
    let signed_s = (case.setting.interval_s * case.setting.direction) as f64;
    let mut counts = Excursions::default();
    let mut rejected = Vec::new();
    for lane in 0..lanes {
        // Whether every interval so far can have the result of the original.
        let mut is_comparable = true;
        let mut was_above = false;
        for (call, weather) in case.weather.iter().enumerate() {
            let [start, end] = [call, call + 1].map(|step| Place::of(&found.states[step][lane]));
            let original = case.original("F300", lane, call);
            let label = format!("{} {} {}", case.name, lane + 1, call + 1);
            let is_above = start.is_above(weather.mixing_height_m);
            let candidate = movement(&start, &end, &case.setting);
            if is_above {
                counts.steps_above += 1;
                let interval_s = case.setting.interval_s as f64;
                let noise = formula(
                    start.position[2],
                    tropopause_m,
                    interval_s,
                    case.numbers(lane, call),
                );
                let [east, north] = case.setting.wind_m_s.map(f64::from);
                let upwards = f64::from(weather.wind_m_s) + noise[2];
                let mut height_m = start.position[2] + upwards * signed_s;
                if height_m < 0.0 {
                    height_m = (-height_m).min(f64::from(weather.mixing_height_m));
                }
                let expected = [
                    east + noise[0],
                    north + noise[1],
                    height_m - start.position[2],
                ];
                if !is_step_accepted(candidate, expected, [start.state, end.state]) {
                    rejected.push(format!("{label} above the layer"));
                }
            } else {
                counts.returns += usize::from(was_above);
                counts.exits += usize::from(end.is_above(weather.mixing_height_m));
                is_comparable &= weather.wind_m_s == 0.0;
                if start.state.words() == end.state.words() && weather.wind_m_s == 0.0 {
                    rejected.push(format!("{label} without turbulence in the layer"));
                }
            }
            if is_comparable {
                let place = &original.place;
                let memory = |state: State| f64::from(state.velocity[2]) * original.next_sigw_m_s;
                let velocities = [
                    (end.state.velocity[0].into(), place.state.velocity[0].into()),
                    (end.state.velocity[1].into(), place.state.velocity[1].into()),
                    (memory(end.state), memory(place.state)),
                ];
                let is_accepted = deviation(end.position[2], place.position[2]) <= 1.0
                    && end.state.sign == place.state.sign
                    && velocities
                        .iter()
                        .all(|(c, o)| is_equal(*c, *o, HORIZONTAL_RULE));
                if !is_accepted {
                    rejected.push(format!("{label}: {end:?}, original {place:?}"));
                }
                counts.compared_above += usize::from(is_above);
                counts.compared_in_layer += usize::from(!is_above);
                counts.compared_returns += usize::from(!is_above && was_above);
            }
            was_above = is_above;
        }
    }
    Ok((counts, rejected, found))
}

/// Out of the layer, above it and back: the state waits for the return, and the mass stays.
#[test]
fn test_above_layer_driver_follows_complete_excursions() {
    let (_, cases) = read_sections();
    let mut total = Excursions::default();
    for case in &cases {
        let (counts, rejected, found) = follow(case, Wrong::default()).unwrap();
        println!(
            "ABOVE-LAYER-643 excursions {}: {counts:?}, kernels {}",
            case.name, found.kernels
        );
        assert_eq!(rejected, [""; 0]);
        total.steps_above += counts.steps_above;
        total.exits += counts.exits;
        total.returns += counts.returns;
        total.compared_in_layer += counts.compared_in_layer;
        total.compared_returns += counts.compared_returns;
        total.compared_above += counts.compared_above;
    }
    println!("ABOVE-LAYER-643 excursions, all: {total:?}");
    assert!(total.exits > 0 && total.returns > 0 && total.compared_returns > 0);

    // The steps after the return show a state that the excursion changed.
    let case = &cases[0];
    assert_eq!(case.name, "collapse-troposphere");
    let forgotten = Wrong {
        gate: Some((
            "winds[2u * params.capacity + lane] = particles[lane].turb_w;",
            "winds[2u * params.capacity + lane] = select(particles[lane].turb_w, 0.0, \
             particles[lane].pos_z > abs(pbl_samples[lane].w));",
        )),
        ..Wrong::default()
    };
    let (_, rejected, _) = follow(case, forgotten).unwrap();
    assert!(!rejected.is_empty());
}

/// A column without a tropopause ends the run as soon as a particle above the layer needs it.
#[test]
fn test_above_layer_driver_refuses_a_missing_tropopause() {
    let good = [(5_000.0, COMPLETE); COLUMNS];
    let with = |column: usize, value: (f32, u32)| {
        let mut columns = good;
        columns[column] = value;
        columns
    };
    // Particles are in column (1, 1).
    let (own, other) = (POINTS + 1, 2 * POINTS + 2);
    for direction in [1, -1] {
        let attempt = |tropopause: Option<[Tropopause; 2]>, height_m: f64| {
            let setting = Setting {
                direction,
                interval_s: INTERVAL_S,
                offset_s: 0,
                wind_m_s: [1.0, 0.0],
                layer: [FRICTION_VELOCITY_M_S, 0.0, 0.0],
                tropopause,
            };
            let start = Place {
                position: [1.5, 1.5, height_m],
                state: start(0.0).state,
            };
            let weather = Weather {
                mixing_height_m: MIXING_HEIGHT_M,
                wind_m_s: 0.0,
            };
            let numbers = [[0.5; 7]; 2];
            run(
                &setting,
                &[start; 2],
                &[weather],
                &numbers,
                Wrong::default(),
            )
        };
        let above = 900.0;
        attempt(Some([good; 2]), above).unwrap();
        for bad in [(5_000.0, 3), (5_000.0, 0), (f32::NAN, COMPLETE)] {
            let error = attempt(Some([with(own, bad), good]), above).err();
            println!(
                "ABOVE-LAYER-643 refusal {direction} {bad:?}: {}",
                error.expect("a refusal")
            );
            attempt(Some([with(other, bad), good]), above).unwrap();
            attempt(Some([good, with(own, bad)]), above).unwrap();
            attempt(Some([with(own, bad); 2]), 400.0).unwrap();
        }
        assert!(attempt(None, above).is_err());
        attempt(None, 400.0).unwrap();
    }
}
