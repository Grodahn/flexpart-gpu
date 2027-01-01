//! Direction of the horizontal turbulent displacement in both production drivers (#757).
//!
//! Required adapter. The step under test is the production step; a test hook only writes the position
//! and the velocity pair of each particle before it. Input, original values and bounds are the rows of
//! `fixtures/turbulence/wind-frame-757-v1`, registered before the first device value. The kernels are
//! the fused or the separated ones, as `FLEXPART_GPU_VALIDATION` selects them for the driver; the
//! backward driver only has the separated ones. Rule and limits:
//! `docs/research/turbulence-wind-frame-757.md`.

use super::*;
use crate::gpu::{
    meteorology::shared_wind::start_wind::{TEST_KEEP_SAMPLED, TEST_WIND_LANES},
    turbulence_inputs::{TurbulenceSampling, TEST_GATE_RULE},
};
use crate::particles::FLAG_ACTIVE;

const FRAME_TABLE: &str =
    include_str!("../../../fixtures/turbulence/wind-frame-757-v1/device-rows.json");
const FRAME_ORACLE: &str =
    include_str!("../../../fixtures/turbulence/wind-frame-757-v1/oracle.json");
const FRAME_ORACLE_OUTPUT: &[u8] =
    include_bytes!("../../../fixtures/turbulence/wind-frame-757-v1/output.txt");
/// Words of a particle record that a test prescribes: position, cell, flags, turbulent velocity and
/// the sign of the reflection.
const PRESCRIBED_WORDS: [usize; 10] = [0, 1, 2, 3, 4, 5, 13, 14, 15, 22];

/// One start and the original result, written by `scripts/turbulence/wind_frame.py device`.
#[derive(Clone, Deserialize)]
struct FrameRow {
    #[serde(rename = "row")]
    number: usize,
    section: String,
    cell: [i32; 2],
    fraction: [f32; 2],
    analyses_m_s: [[f32; 2]; 2],
    turbulent_m_s: [f32; 2],
    winds_m_s: [[f64; 2]; 2],
    wind_limit_m_s: [f64; 2],
    first: [f64; 2],
    #[serde(rename = "final")]
    last: [f64; 2],
    bound: [f64; 2],
}

impl FrameRow {
    fn is_calm(&self) -> bool {
        self.analyses_m_s == [[0.0; 2]; 2]
    }
}

#[derive(Deserialize)]
struct FrameTable {
    grid: TableGrid,
    height_m: f32,
    interval_s: i64,
    memory_interval_s: i64,
    dxconst: f64,
    dyconst: f64,
    rows: Vec<FrameRow>,
}

impl FrameTable {
    fn read() -> Self {
        let table: Self = serde_json::from_str(FRAME_TABLE).expect("rows of the device test");
        assert_eq!(
            (table.interval_s, table.memory_interval_s),
            (STEP_SECONDS, SPAN_SECONDS)
        );
        assert_eq!(table.rows.len(), 105);
        table
    }

    fn grid(&self) -> HorizontalGrid {
        HorizontalGrid {
            nx: self.grid.nx,
            ny: self.grid.ny,
            xlon0_deg: self.grid.xlon0_deg,
            ylat0_deg: self.grid.ylat0_deg,
            dx_deg: self.grid.dx_deg,
            dy_deg: self.grid.dy_deg,
            longitude_domain: LongitudeDomain::Minus180To180,
        }
    }

    /// Rows of one section with the same weather share one run.
    fn groups(&self, section: &str) -> Vec<Vec<FrameRow>> {
        let mut groups = BTreeMap::<String, Vec<FrameRow>>::new();
        for row in self.rows.iter().filter(|row| row.section == section) {
            let weather = format!("{:?}", row.analyses_m_s);
            groups.entry(weather).or_default().push(row.clone());
        }
        groups.into_values().collect()
    }

    /// The scale of the original at the start. Forward X is zero, because the stages have their own.
    fn scale(&self, direction: Direction) -> VelocityToGridScale {
        let start = &self.rows[0];
        let y = place(start.cell, start.fraction)[1];
        let latitude = self.grid.ylat0_deg + y * self.grid.dy_deg;
        VelocityToGridScale {
            x_grid_per_meter: match direction {
                Direction::Forward => 0.0,
                Direction::Backward => (self.dxconst / latitude.to_radians().cos()) as f32,
            },
            y_grid_per_meter: self.dyconst as f32,
            ..VelocityToGridScale::IDENTITY
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Direction {
    Forward,
    Backward,
}

/// Either production driver on the grid of the rows, with canonical weather of a wind that is constant
/// in space.
enum Driver {
    Forward(Box<ForwardTimeLoopDriver>),
    Backward(Box<BackwardTimeLoopDriver>),
}

impl Driver {
    /// `particles` at one place. The first step releases them.
    fn new(
        ctx: &Arc<GpuContext>,
        table: &FrameTable,
        direction: Direction,
        particles: usize,
    ) -> Self {
        TEST_KEEP_SAMPLED.set(true);
        let grid = table.grid();
        let scale = table.scale(direction);
        if direction == Direction::Forward {
            let scaling = (ForwardXDisplacementScaling::StageLocalLatitude, scale);
            let release = "LON=4.1,LAT=50.1,Z1=256,Z2=256";
            let mode = ForwardTimeLoopMode::Standard;
            let driver = driver_on(ctx, &grid, mode, scaling, release, particles, 2);
            return Self::Forward(Box::new(driver));
        }
        let mut transport = gas_settling(1);
        transport.species[0].particle_density_kg_m3 = None;
        let config = BackwardTimeLoopConfig {
            transport_settling: Some(transport),
            // 2048 s after the first analysis, and three steps back.
            start_timestamp: "20240101003408".into(),
            end_timestamp: "20240101000832".into(),
            timestep_seconds: STEP_SECONDS,
            velocity_to_grid_scale: scale,
            receptors: vec![BackwardReceptorConfig {
                species_masses_kg: None,
                name: "s757".into(),
                lon: 4.1,
                lat: 50.1,
                z_m: 256.0,
                particle_count: particles as u64,
                mass_kg: 1.0,
            }],
            ..Default::default()
        };
        let driver = BackwardTimeLoopDriver::new_with_prescribed_test_receptors(
            config,
            domain(&grid),
            particles,
        );
        Self::Backward(Box::new(
            pollster::block_on(driver).expect("backward driver"),
        ))
    }

    fn context(&self) -> &GpuContext {
        match self {
            Self::Forward(driver) => driver.meteorology_context(),
            Self::Backward(driver) => driver.meteorology_context(),
        }
    }

    fn adopt<'a>(
        &self,
        weather: &'a Weather,
        slot: &mut CanonicalMeteorologySlot<'a>,
    ) -> Arc<CanonicalMeteorologyResources<'a>> {
        let source = bracket_with_density(
            self.context(),
            weather.snapshots.each_ref(),
            weather.runtimes.each_ref(),
        );
        let prepared = match self {
            Self::Forward(driver) => driver.prepare_canonical_meteorology(source, slot),
            Self::Backward(driver) => driver.prepare_canonical_meteorology(source, slot),
        };
        Arc::clone(prepared.unwrap().resources())
    }

    fn step(
        &mut self,
        weather: &Weather,
        canonical: &CanonicalMeteorologyResources<'_>,
    ) -> Result<(), TimeLoopError> {
        match self {
            Self::Forward(driver) => weather.step(driver, canonical, ForwardTimeLoopMode::Standard),
            Self::Backward(driver) => {
                let met = weather.with_host_fields(canonical);
                pollster::block_on(driver.run_timestep(&met, &ForwardStepForcing::default()))
                    .map(drop)
            }
        }
    }

    fn particles(&self) -> Vec<Particle> {
        match self {
            Self::Forward(driver) => pollster::block_on(driver.test_raw_particles()),
            Self::Backward(driver) => pollster::block_on(driver.test_raw_particles()),
        }
    }

    /// Change particles between two steps.
    fn prescribe(&self, change: impl Fn(usize, &mut Particle)) {
        let before = self.particles();
        let mut particles = before.clone();
        for (lane, particle) in particles.iter_mut().enumerate() {
            change(lane, particle);
        }
        match self {
            Self::Forward(driver) => driver.test_prescribe_particles(&particles),
            Self::Backward(driver) => {
                for (slot, (from, to)) in before.iter().zip(&particles).enumerate() {
                    let words = |p| bytemuck::cast_slice::<_, u32>(std::slice::from_ref(p));
                    for (word, (from, to)) in words(from).iter().zip(words(to)).enumerate() {
                        if from != to {
                            assert!(PRESCRIBED_WORDS.contains(&word));
                            driver.test_write_particle_word(slot, word, *to);
                        }
                    }
                }
            }
        }
    }

    fn sampling(&self) -> &TurbulenceSampling {
        match self {
            Self::Forward(driver) => driver.test_turbulence_sampling(),
            Self::Backward(driver) => driver.test_turbulence_sampling(),
        }
        .expect("a step with turbulence")
    }

    fn words(&self, buffer: &wgpu::Buffer, count: usize) -> Vec<u32> {
        let values = crate::gpu::download_buffer_typed(self.context(), buffer, count, "words");
        pollster::block_on(values).unwrap()
    }

    fn observe(&self, lanes: usize) -> Observed {
        let (state, corrected, kernels) = match self {
            Self::Forward(driver) => {
                let trace = driver.test_operator_trace();
                assert!(trace.contains(&"resident-petterssen"));
                let is_fused = trace.contains(&"fused-hanna-langevin");
                let is_separated = trace.contains(&"hanna") && trace.contains(&"langevin");
                assert_ne!(is_fused, is_separated);
                (
                    pollster::block_on(driver.test_advection_state()),
                    pollster::block_on(driver.test_corrected_advection()),
                    if is_fused { "fused" } else { "separated" },
                )
            }
            Self::Backward(driver) => (
                pollster::block_on(driver.test_advection_state()),
                pollster::block_on(driver.test_corrected_advection()),
                "separated",
            ),
        };
        let (after, _, _, winds, queries) = state;
        let wind = self.sampling().test_wind();
        let sampled = wind.test_sampled().expect("a start wind");
        Observed {
            queries,
            winds,
            start_winds: self.words(&sampled, 3 * lanes),
            kept: self.words(wind.winds(), 2 * lanes),
            corrected,
            after,
            kernels,
        }
    }

    /// Whether the run ends with an error, at the latest when its result is asked for.
    fn has_failed(&mut self, step: &Result<(), TimeLoopError>) -> bool {
        step.is_err()
            || match self {
                Self::Forward(driver) => pollster::block_on(driver.finalize()).is_err(),
                Self::Backward(_) => false,
            }
    }
}

/// Device words of the step under test, in lane order before a compaction.
struct Observed {
    queries: Vec<ResidentQueryLane>,
    /// U, V and W of both stages of the transport.
    winds: Vec<f32>,
    /// U, V and W that the gate used.
    start_winds: Vec<u32>,
    /// Both components of the velocities that the gate kept.
    kept: Vec<u32>,
    corrected: Vec<Particle>,
    after: Vec<Particle>,
    /// Kernels that the driver selected for the turbulence.
    kernels: &'static str,
}

fn constant_weather(grid: &HorizontalGrid, analyses: [[f32; 2]; 2]) -> Weather {
    Weather::new(grid, 0.0, |analysis, _, _, _| analyses[analysis])
}

/// The first step only releases the particles. The second one starts from the prescribed rows, with
/// the replaced text of the gate if there is one.
fn run_frame(
    ctx: &Arc<GpuContext>,
    table: &FrameTable,
    rows: &[FrameRow],
    direction: Direction,
    rule: Option<(&'static str, &'static str)>,
) -> Observed {
    let [first, second] = rows[0].analyses_m_s;
    // As in `run_rows`: the second forward step starts at the first quarter of the interval. The wind
    // of the backward rows is constant.
    let shifted = [0, 1].map(|k| 0.25 * (second[k] - first[k]));
    let analyses =
        [first, second].map(|analysis| [analysis[0] - shifted[0], analysis[1] - shifted[1]]);
    let weather = constant_weather(&table.grid(), analyses);
    let mut driver = Driver::new(ctx, table, direction, rows.len());
    let mut slot = CanonicalMeteorologySlot::default();
    let canonical = driver.adopt(&weather, &mut slot);
    TEST_GATE_RULE.set(rule);
    driver.step(&weather, &canonical).unwrap();
    assert!(TEST_GATE_RULE.take().is_none(), "the gate was not built");

    driver.prescribe(|lane, particle| {
        let row = &rows[lane];
        assert!(particle.is_active(), "row {}", row.number);
        [particle.cell_x, particle.cell_y] = row.cell;
        [particle.pos_x, particle.pos_y] = row.fraction;
        particle.pos_z = table.height_m;
        [particle.turb_u, particle.turb_v] = row.turbulent_m_s;
        particle.turb_w = 0.0;
        particle.cbt = 1;
    });
    driver.step(&weather, &canonical).unwrap();
    let observed = driver.observe(rows.len());
    if let Driver::Forward(_) = &driver {
        // The terminal boundary audits the masses.
        driver.step(&weather, &canonical).unwrap();
        assert!(!driver.has_failed(&Ok(())));
    }
    observed
}

/// Registered comparison of one run. An error is an invalid row, which is no result at all.
fn judge_frame(rows: &[FrameRow], observed: &Observed) -> Result<Deviations, String> {
    let lanes = rows.len();
    let transport: Vec<u32> = observed.winds[..3 * lanes]
        .iter()
        .map(|wind| wind.to_bits())
        .collect();
    if observed.start_winds != transport {
        return Err("the direction and the transport have different winds".into());
    }
    let mut deviations = Vec::new();
    for (lane, row) in rows.iter().enumerate() {
        let label = format!("row {}", row.number);
        let start = place(row.cell, row.fraction);
        if query_place(&observed.queries[lane]) != start {
            return Err(format!("{label}: other start position"));
        }
        for (stage, expected) in row.winds_m_s.iter().enumerate() {
            for (component, (expected, limit)) in
                expected.iter().zip(row.wind_limit_m_s).enumerate()
            {
                let found = f64::from(observed.winds[(3 * stage + component) * lanes + lane]);
                if (found - expected).abs() > limit {
                    return Err(format!(
                        "{label}: wind {found} instead of {expected} in stage {stage}"
                    ));
                }
            }
        }
        // The state keeps the pair along and across the wind, whatever the transport got.
        let kept = [observed.kept[lane], observed.kept[lanes + lane]];
        if kept != row.turbulent_m_s.map(f32::to_bits) {
            return Err(format!("{label}: another pair for the turbulence"));
        }
        let corrected = &observed.corrected[lane];
        let after = after_step(observed, lane);
        // The turbulence that follows changes the velocities and Z, but neither X nor Y.
        if !after.is_active() || particle_place(after) != particle_place(corrected) {
            return Err(format!("{label}: moved after the correction"));
        }
        let stages = [
            query_place(&observed.queries[lanes + lane]),
            particle_place(corrected),
        ];
        let is_equal = stages.iter().all(|found| {
            [0, 1]
                .iter()
                .all(|k| found[*k].to_bits() == start[*k].to_bits())
        });
        if is_equal != row.is_calm() {
            return Err(format!("{label}: moved {}", !is_equal));
        }
        let originals = [row.first, row.last];
        deviations.push(
            [0, 1].map(|s| [0, 1].map(|k| (stages[s][k] - originals[s][k]).abs() / row.bound[k])),
        );
    }
    Ok(deviations)
}

fn after_step(observed: &Observed, lane: usize) -> &Particle {
    let identity = observed.corrected[lane].logical_identity();
    let mut found = observed.after.iter();
    found
        .find(|particle| particle.logical_identity() == identity)
        .expect("a lost particle")
}

fn frame_evidence(
    ctx: &GpuContext,
    direction: Direction,
    deviations: &Deviations,
) -> GpuCalculationEvidence {
    paired_evidence(
        ctx,
        deviations,
        &EvidenceIdentity {
            case_id: "WIND-FRAME-757",
            implementation: match direction {
                Direction::Forward => "ForwardTimeLoopDriver Standard StageLocalLatitude",
                Direction::Backward => "BackwardTimeLoopDriver FixedRunScale at the start latitude",
            },
            shaders: concat!(
                include_str!("../../shaders/above_layer_turbulence.wgsl"),
                include_str!("../../shaders/pbl_sample_gate.wgsl"),
                include_str!("../../shaders/advection_predictor_query.wgsl"),
                include_str!("../../shaders/above_layer_height.wgsl"),
                include_str!("../../shaders/advection_corrector.wgsl")
            ),
            table: FRAME_TABLE,
            oracle: FRAME_ORACLE,
            oracle_output: FRAME_ORACLE_OUTPUT,
        },
    )
}

/// Compare every row of these sections with the original, in one direction of the run.
///
/// The update of the pair does not read the wind. So equal particles must have equal velocities after
/// the step in every wind, if the population and with it the random numbers are the same. A turned pair in the state would give other ones.
fn check_sections(direction: Direction, sections: &[(&str, usize)]) {
    let ctx = Arc::new(pollster::block_on(GpuContext::new()).expect("required WGSL adapter"));
    let table = FrameTable::read();
    let geometry = RegionalXGeometry::from_grid(&table.grid()).unwrap();
    assert_eq!(f64::from(geometry.dxconst), table.dxconst);
    let mut all = Deviations::new();
    let mut updates = BTreeMap::<([usize; 2], [u32; 2]), Vec<[u32; 4]>>::new();
    for (section, count) in sections {
        let (mut found, mut kernels) = (Deviations::new(), "");
        for rows in table.groups(section) {
            let observed = run_frame(&ctx, &table, &rows, direction, None);
            found.extend(judge_frame(&rows, &observed).unwrap());
            kernels = observed.kernels;
            for (lane, row) in rows.iter().enumerate() {
                let p = after_step(&observed, lane);
                let words = [p.turb_u, p.turb_v, p.turb_w, p.pos_z].map(f32::to_bits);
                let input = ([rows.len(), lane], row.turbulent_m_s.map(f32::to_bits));
                assert_ne!(words[..2], input.1, "row {}: no update", row.number);
                updates.entry(input).or_default().push(words);
            }
        }
        assert_eq!(found.len(), *count, "{section}");
        println!(
            "WIND-FRAME-757 {direction:?} {kernels} {section}: {count} rows, largest deviation in \
             multiples of the bound: first stage x {:.3} y {:.3}, final x {:.3} y {:.3}",
            largest(&found, 0, 0),
            largest(&found, 0, 1),
            largest(&found, 1, 0),
            largest(&found, 1, 1)
        );
        all.extend(found);
    }
    for (input, words) in &updates {
        assert!(
            words.iter().all(|one| one == &words[0]),
            "{input:?} {words:?}"
        );
    }
    let several_winds = updates.values().map(Vec::len).max().unwrap();
    assert!(several_winds >= 9, "{several_winds} winds");
    let evidence = frame_evidence(&ctx, direction, &all);
    println!(
        "WIND-FRAME-757 evidence {}",
        serde_json::to_string(&evidence).unwrap()
    );
    evidence.require_paired_pass().unwrap();
}

#[test]
fn test_wind_frame_matches_original_forward_rows() {
    let sections = [("frame", 27), ("oblique", 20), ("turning", 9), ("weak", 10)];
    check_sections(Direction::Forward, &sections);
}

#[test]
fn test_wind_frame_matches_original_backward_rows() {
    check_sections(Direction::Backward, &[("backward", 39)]);
}

/// The rows have a wind that is constant in space, and backward also in time. Here it varies with place,
/// height and time, so a direction from another start or another time has other words.
fn check_varying_weather(direction: Direction) {
    const LANES: usize = 130;
    let ctx = Arc::new(pollster::block_on(GpuContext::new()).expect("required WGSL adapter"));
    let table = FrameTable::read();
    let weather = Weather::new(&table.grid(), 0.0, |analysis, k, i, j| {
        let [t, z, x, y] = [analysis, k, i, j].map(|index| index as f32);
        [
            6.0 * (0.9 * x + 0.3 * y + 0.7 * z + 1.3 * t).sin(),
            7.0 * (0.5 * x - 0.4 * y + 0.9 * z - 1.9 * t).cos(),
        ]
    });
    let mut driver = Driver::new(&ctx, &table, direction, LANES);
    let mut slot = CanonicalMeteorologySlot::default();
    let canonical = driver.adopt(&weather, &mut slot);
    driver.step(&weather, &canonical).unwrap();
    driver.prescribe(|lane, particle| {
        [particle.cell_x, particle.cell_y] =
            [3 + (lane % 9) as i32, 100 + ((7 * lane) % 60) as i32];
        [particle.pos_x, particle.pos_y] = [0.007 * lane as f32, 0.9 - 0.006 * lane as f32];
        particle.pos_z = 20.0 + 6.0 * lane as f32;
        [particle.turb_u, particle.turb_v] = [3.0 - 0.02 * lane as f32, 1.0 + 0.01 * lane as f32];
    });
    let before = driver.particles();
    driver.step(&weather, &canonical).unwrap();
    let observed = driver.observe(LANES);

    let transport: Vec<u32> = observed.winds[..3 * LANES]
        .iter()
        .map(|wind| wind.to_bits())
        .collect();
    let several: std::collections::BTreeSet<_> = transport[..LANES].iter().collect();
    assert!(several.len() > 100, "{direction:?}: {}", several.len());
    assert_eq!(observed.start_winds, transport, "{direction:?}");
    let mut worst = 0.0_f64;
    for (lane, (before, corrected)) in before.iter().zip(&observed.corrected).enumerate() {
        let pair = [before.turb_u, before.turb_v];
        let kept = [observed.kept[lane], observed.kept[LANES + lane]];
        assert_eq!(kept, pair.map(f32::to_bits), "{direction:?} lane {lane}");
        let [along, across] = pair.map(f64::from);
        let [u, v] = [0, 1].map(|k| f64::from(observed.winds[k * LANES + lane]));
        let expected = [u * along - v * across, v * along + u * across].map(|x| x / u.hypot(v));
        let found = [corrected.turb_u, corrected.turb_v].map(f64::from);
        for (found, expected) in found.iter().zip(expected) {
            worst = worst.max((found - expected).abs() / along.hypot(across));
        }
    }
    println!("WIND-FRAME-757 varying weather {direction:?}: turn error {worst:.1e}");
    // As for the weakest winds: six operations, relative to the speed of the pair.
    assert!(
        worst <= 32.0 * f64::from(f32::EPSILON),
        "{direction:?}: {worst}"
    );
}

#[test]
fn test_wind_frame_takes_the_wind_of_the_start_forward() {
    check_varying_weather(Direction::Forward);
}

#[test]
fn test_wind_frame_takes_the_wind_of_the_start_backward() {
    check_varying_weather(Direction::Backward);
}

/// Line of the gate that a wrong rule replaces.
const RULE: &str = "let move_m_s = turned(wind, pair);";

/// The wrong rules of the registration, each one on the device in one weather of its section.
#[test]
fn test_wind_frame_rejects_every_registered_wrong_rule() {
    const AS_XY: (&str, &str) = ("pair taken as (x, y)", "let move_m_s = pair;");
    const RIGHT: (&str, &str) = (
        "across to the right",
        "let move_m_s = turned(wind, vec2<f32>(pair.x, -pair.y));",
    );
    // 1 / cos(50.15 degrees), the latitude of the rows.
    const SCALED: (&str, &str) = (
        "direction after the X scaling",
        "let move_m_s = turned(vec2<f32>(wind.x * 1.5606, wind.y), pair);",
    );
    // From (8, 0) to (6, 8) m/s.
    const MEAN: (&str, &str) = (
        "direction of the mean of both winds",
        "let move_m_s = turned(vec2<f32>(7.0, 4.0), pair);",
    );
    const CALM: (&str, &str) = (
        "no turbulence in weak wind",
        "let move_m_s = select(turned(wind, pair), vec2<f32>(0.0, 0.0), \
         max(abs(wind.x), abs(wind.y)) < 0.01);",
    );
    const SIGNED: (&str, &str) = (
        "direction of the signed displacement",
        "let move_m_s = turned(-wind, pair);",
    );
    let ctx = Arc::new(pollster::block_on(GpuContext::new()).expect("required WGSL adapter"));
    let table = FrameTable::read();
    for (section, first, direction, (name, text)) in [
        ("frame", [-6.0, 8.0], Direction::Forward, AS_XY),
        ("frame", [-6.0, 8.0], Direction::Forward, RIGHT),
        ("oblique", [7.0, 3.0], Direction::Forward, AS_XY),
        ("oblique", [7.0, 3.0], Direction::Forward, RIGHT),
        ("oblique", [7.0, 3.0], Direction::Forward, SCALED),
        ("turning", [6.0, 8.0], Direction::Forward, AS_XY),
        ("turning", [8.0, 0.0], Direction::Forward, MEAN),
        ("weak", [6e-19, 8e-19], Direction::Forward, AS_XY),
        ("weak", [6e-19, 8e-19], Direction::Forward, CALM),
        ("backward", [-6.0, 8.0], Direction::Backward, AS_XY),
        ("backward", [-6.0, 8.0], Direction::Backward, SIGNED),
    ] {
        let groups = table.groups(section);
        let mut found = groups.iter();
        let rows = found.find(|rows| rows[0].analyses_m_s[0] == first).unwrap();
        let observed = run_frame(&ctx, &table, rows, direction, Some((RULE, text)));
        let gap = match judge_frame(rows, &observed) {
            Ok(wrong) => {
                [0, 1].map(|stage| largest(&wrong, stage, 0).max(largest(&wrong, stage, 1)))
            }
            // Only this rule leaves the particles where they are.
            Err(reason) => {
                assert!(name == CALM.0 && reason.contains("moved false"), "{reason}");
                [f64::INFINITY; 2]
            }
        };
        println!(
            "WIND-FRAME-757 control {section}, {name}: first stage {:.0}, final {:.0} times the bound",
            gap[0], gap[1]
        );
        assert!(gap.iter().all(|gap| *gap > REJECTION), "{section}: {name}");
    }
}

/// Reasons why a step has no usable start wind.
#[derive(Clone, Copy, Debug)]
enum WindFault {
    /// The sampler finishes only so many of the 130 lanes.
    Lanes(u32),
    /// The same, but no active lane is among the missing ones, so only the count can tell.
    HiddenLanes(u32),
    /// Wind of the run [m/s].
    Weak([f32; 2]),
}

/// A step without a complete start wind, or with one below the limit, moves nothing and ends the run.
#[test]
fn test_wind_frame_refuses_a_missing_incomplete_or_too_weak_wind() {
    const LANES: usize = 130;
    const WORKGROUPS: u32 = 3;
    let ctx = Arc::new(pollster::block_on(GpuContext::new()).expect("required WGSL adapter"));
    let table = FrameTable::read();
    for fault in [
        WindFault::Lanes(0),
        WindFault::Lanes(64),
        WindFault::HiddenLanes(64),
        WindFault::HiddenLanes(128),
        // Below 2^-63 m/s = 1.08e-19 m/s in both components.
        WindFault::Weak([1.0e-19, 0.0]),
        WindFault::Weak([0.0, -1.0e-19]),
        WindFault::Weak([-7.0e-20, 7.0e-20]),
        WindFault::Weak([1.0e-30, 0.0]),
    ] {
        for direction in [Direction::Forward, Direction::Backward] {
            let label = format!("{direction:?} {fault:?}");
            let wind = match fault {
                WindFault::Weak(wind) => wind,
                _ => [6.0, 8.0],
            };
            let weather = constant_weather(&table.grid(), [wind; 2]);
            let mut driver = Driver::new(&ctx, &table, direction, LANES);
            let mut slot = CanonicalMeteorologySlot::default();
            let canonical = driver.adopt(&weather, &mut slot);
            let mut result = Ok(());
            if !matches!(fault, WindFault::Weak(_)) {
                driver.step(&weather, &canonical).unwrap();
                driver.prescribe(|lane, particle| {
                    particle.turb_u = 3.0;
                    particle.turb_v = -2.0;
                    if matches!(fault, WindFault::HiddenLanes(lanes) if lane >= lanes as usize) {
                        particle.flags &= !FLAG_ACTIVE;
                    }
                });
            }
            let before = driver.particles();
            if let WindFault::Lanes(lanes) | WindFault::HiddenLanes(lanes) = fault {
                TEST_WIND_LANES.set(Some(lanes));
            }
            // The weak wind already refuses the step with the release.
            result = result.and(driver.step(&weather, &canonical));
            assert!(TEST_WIND_LANES.take().is_none(), "{label}");
            let permit = driver.words(driver.sampling().test_permit(), 2);
            assert_eq!(permit, [WORKGROUPS, 1], "{label}");
            let after = driver.particles();
            assert_eq!(after.len(), LANES, "{label}");
            for (before, after) in before.iter().zip(&after) {
                let mut expected = *before;
                expected.flags = after.flags;
                if matches!(fault, WindFault::Weak(_)) {
                    // Released in the refused step: where it entered, without a velocity.
                    assert_eq!([after.turb_u, after.turb_v], [0.0; 2], "{label}");
                    assert_eq!([after.vel_u, after.vel_v], [0.0; 2], "{label}");
                } else {
                    assert_eq!(
                        bytemuck::bytes_of(&expected),
                        bytemuck::bytes_of(after),
                        "{label}"
                    );
                }
                // The backward driver does not publish the refused step.
                assert!(
                    direction == Direction::Backward || !after.is_active(),
                    "{label}"
                );
            }
            assert!(driver.has_failed(&result), "{label}");
        }
    }
}

/// The smallest accepted winds still turn the displacement, whatever the device does with subnormal
/// squares. The rows of the original end at 1e-18 m/s.
#[test]
fn test_wind_frame_accepts_the_weakest_wind_above_its_limit() {
    let ctx = Arc::new(pollster::block_on(GpuContext::new()).expect("required WGSL adapter"));
    let table = FrameTable::read();
    let groups = table.groups("frame");
    let calm = groups.iter().find(|rows| rows[0].is_calm()).unwrap();
    // A small component far below the limit has no effect beside a large one.
    for (wind, direction) in [
        ([1.2e-19, 0.0], [1.0, 0.0]),
        ([0.0, -1.2e-19], [0.0, -1.0]),
        ([-1.2e-19, 1.6e-19], [-0.6, 0.8]),
        ([0.0, 9.3e-10], [0.0, 1.0]),
        ([9.4e-10, 0.0], [1.0, 0.0]),
        ([3.0, 1.0e-30], [1.0, 0.0]),
    ] {
        let rows: Vec<_> = calm
            .iter()
            .map(|row| FrameRow {
                analyses_m_s: [wind; 2],
                ..row.clone()
            })
            .collect();
        let observed = run_frame(&ctx, &table, &rows, Direction::Forward, None);
        for (row, found) in rows.iter().zip(&observed.corrected) {
            let [along, across] = row.turbulent_m_s.map(f64::from);
            let [cos, sin] = direction;
            let expected = [cos * along - sin * across, sin * along + cos * across];
            let moved = [found.turb_u, found.turb_v].map(f64::from);
            for (found, expected) in moved.iter().zip(expected) {
                // Six operations and the weights of the sample.
                let limit = 32.0 * f64::from(f32::EPSILON) * along.hypot(across);
                assert!(
                    (found - expected).abs() <= limit,
                    "{wind:?}: {found}, {expected}"
                );
            }
        }
    }
}

/// A subnormal wind is below the limit, but a device may flush it to zero before the gate sees it.
/// Then the step is a calm one and not refused. No other outcome is allowed.
#[test]
fn test_wind_frame_takes_a_subnormal_wind_as_calm_or_refuses_it() {
    const LANES: usize = 130;
    let ctx = Arc::new(pollster::block_on(GpuContext::new()).expect("required WGSL adapter"));
    let table = FrameTable::read();
    for wind in [[0.0, 1.0e-39], [-1.0e-39, 1.0e-39]] {
        for direction in [Direction::Forward, Direction::Backward] {
            let label = format!("{direction:?} {wind:?}");
            let weather = constant_weather(&table.grid(), [wind; 2]);
            let mut driver = Driver::new(&ctx, &table, direction, LANES);
            let mut slot = CanonicalMeteorologySlot::default();
            let canonical = driver.adopt(&weather, &mut slot);
            let first = driver.step(&weather, &canonical);
            let sampled = driver.sampling().test_wind().test_sampled().unwrap();
            let is_flushed = driver
                .words(&sampled, 2 * LANES)
                .iter()
                .all(|word| word << 1 == 0);
            let refusal = driver.words(driver.sampling().test_permit(), 2)[1];
            println!("WIND-FRAME-757 subnormal {label}: flushed {is_flushed}, refused {refusal}");
            assert_eq!(refusal == 0, is_flushed, "{label}");
            if !is_flushed {
                assert!(driver.has_failed(&first), "{label}");
                continue;
            }
            first.unwrap();
            driver.prescribe(|_, particle| [particle.turb_u, particle.turb_v] = [3.0, -2.0]);
            let place = |particle: &Particle| {
                let [x, y] = [particle.pos_x, particle.pos_y].map(f32::to_bits);
                (x, y, particle.cell_x, particle.cell_y)
            };
            let before = driver.particles();
            driver.step(&weather, &canonical).unwrap();
            for (before, after) in before.iter().zip(&driver.particles()) {
                assert!(after.is_active(), "{label}");
                assert_eq!(place(before), place(after), "{label}");
            }
        }
    }
}
