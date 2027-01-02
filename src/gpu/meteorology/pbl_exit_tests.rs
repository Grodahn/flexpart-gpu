//! Exit from the boundary layer in both production drivers (#642). Required adapter.
//!
//! The mean wind may carry a particle above the mixing height, and a particle above it gets no
//! turbulence of the layer. Its own turbulence (#643) belongs to `above_layer_tests.rs`: all rows here
//! stay below the transition band, where it has no vertical part. Rows, bounds and wrong rules are those of
//! `fixtures/turbulence/pbl-exit-642-v1/registration.json`, registered before the first device value.
//! The original values are stored rows of #62 and #643. The kernels are the fused or the separated
//! ones, as `FLEXPART_GPU_VALIDATION` selects them; the backward driver only has the separated ones.

use super::*;
use crate::config::ReleaseConfig;
use crate::gpu::turbulence_inputs::{
    above_layer_gate_tests::rows_program_sha256, TurbulenceSampling, TEST_GATE_RULE,
    TEST_LANE_RULE, TEST_STEP_NUMBERS,
};
use crate::simulation::{ForwardTimeLoopMode, ForwardXDisplacementScaling};

const LAYER_ROWS: &str =
    include_str!("../../../fixtures/turbulence/vertical-boundaries-62-v1/output.txt");
const LAYER_INPUT: &str =
    include_str!("../../../fixtures/turbulence/vertical-boundaries-62-v1/chain-input.txt");
/// The receipt of #62 has no digest of its driver. This is a later link of the same sources and objects,
/// which wrote the same rows.
const LAYER_RECEIPT: &str =
    include_str!("../../../fixtures/turbulence/pbl-exit-642-v1/layer-driver-rebuild.json");
const ABOVE_ROWS: &str = include_str!("../../../fixtures/turbulence/above-pbl-643-v1/output.txt");
const ABOVE_RECEIPT: &str =
    include_str!("../../../fixtures/turbulence/above-pbl-643-v1/oracle.json");
const RELEASE_ABOVE_ROWS: &str =
    include_str!("../../../fixtures/turbulence/release-above-650-v1/output.txt");
const RELEASE_ABOVE_RECEIPT: &str =
    include_str!("../../../fixtures/turbulence/release-above-650-v1/oracle.json");
const ABOVE_REGISTRATION: &str =
    include_str!("../../../fixtures/turbulence/above-pbl-643-v1/registration.json");

const MIXING_HEIGHT_M: f32 = 800.0;
/// Above every height of the rows, as in the original cases in the troposphere.
const TROPOPAUSE_M: f32 = 12_000.0;
const FRICTION_VELOCITY_M_S: f32 = 0.5;
const INTERVAL_S: i64 = 300;
/// Registered displacement rule: metres, or relative.
const DISPLACEMENT_M: f64 = 1.0e-3;
const DISPLACEMENT_RELATIVE: f64 = 1.0e-4;
/// A wrong rule must miss by more than this multiple of the bound.
const REJECTION: f64 = 10.0;
/// Pairs of the lanes without a pair in their row, as in the start states of #643.
const PAIR_M_S: [f32; 2] = [0.4, -0.3];

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum Regime {
    /// The interval starts above h.
    Above,
    /// The interval starts in the layer and the particle ends above h.
    Exit,
}

/// Turbulent velocity: along, across [m/s] and w/sigw, then the sign of the reflection.
#[derive(Clone, Copy, Debug, PartialEq)]
struct State {
    velocity: [f32; 3],
    sign: i32,
}

impl State {
    fn of(particle: &Particle) -> Self {
        Self {
            velocity: [particle.turb_u, particle.turb_v, particle.turb_w],
            sign: particle.cbt,
        }
    }

    fn words(self) -> [u32; 4] {
        let [u, v, w] = self.velocity.map(f32::to_bits);
        [u, v, w, self.sign.cast_unsigned()]
    }
}

/// One interval of the original.
#[derive(Clone, Debug)]
struct Row {
    label: String,
    regime: Regime,
    direction: i64,
    /// Upwards, not multiplied with the direction of the run [m/s].
    wind_m_s: f32,
    start_m: f64,
    end_m: f64,
    start: State,
    end: State,
}

fn number<T: std::str::FromStr>(word: &str) -> T {
    word.parse()
        .unwrap_or_else(|_| panic!("number expected: {word}"))
}

fn original_state(words: &[&str], sign: &str) -> State {
    State {
        velocity: [0, 1, 2].map(|k| number(words[k])),
        sign: number(sign),
    }
}

/// First interval of the #62 cases: `A case call itime z u v w icbt ...`.
fn layer_rows() -> Vec<Row> {
    [
        ("escape", Regime::Exit),
        ("escape-slow", Regime::Exit),
        ("above-start", Regime::Above),
        ("reentry", Regime::Above),
    ]
    .map(|(case, regime)| {
        let find = |text: &'static str, words: &[&str]| -> Vec<&'static str> {
            let found: Vec<Vec<_>> = text
                .lines()
                .map(|line| line.split_whitespace().collect::<Vec<_>>())
                .filter(|line| line.starts_with(words))
                .collect();
            assert_eq!(found.len(), 1, "{words:?}");
            found[0].clone()
        };
        let input = find(LAYER_INPUT, &[case]);
        let output = find(LAYER_ROWS, &["A", case, "1"]);
        assert_eq!(input[1], "1", "{case} is a forward case");
        Row {
            label: case.into(),
            regime,
            direction: 1,
            wind_m_s: number(input[6]),
            start_m: number(input[5]),
            end_m: number(output[4]),
            start: State {
                velocity: [0.0; 3],
                sign: 1,
            },
            end: original_state(&output[5..8], output[8]),
        }
    })
    .into()
}

/// Selected intervals of #643, arm F300: `A case arm lane call steps elapsed z x y u v w sigw icbt idt`.
fn above_rows() -> Vec<Row> {
    const CASES: [&str; 7] = [
        "collapse-troposphere",
        "collapse-transition",
        "wind-exit",
        "wind-exit-backward",
        "wind-through-tropopause",
        "above-only-forward",
        "above-only-backward",
    ];
    let registration: serde_json::Value = serde_json::from_str(ABOVE_REGISTRATION).unwrap();
    let excursion = &registration["excursion"];
    let starts = excursion["start_states"]["rows"].as_array().unwrap();
    let float = |value: &serde_json::Value| value.as_f64().unwrap();
    let mut rows = Vec::new();
    for case in excursion["cases"].as_array().unwrap() {
        let id = case["id"].as_str().unwrap();
        if !CASES.contains(&id) {
            continue;
        }
        assert_eq!(case["interval_s"], INTERVAL_S);
        for (lane, (height, sign)) in case["z0_m"]
            .as_array()
            .unwrap()
            .iter()
            .flat_map(|height| [(height, 1), (height, -1)])
            .enumerate()
        {
            let mut start_m = float(height);
            let mut start = State {
                velocity: [0, 1, 2].map(|k| float(&starts[lane / 2][k]) as f32),
                sign,
            };
            for (call, (h, wind)) in case["h_m"]
                .as_array()
                .unwrap()
                .iter()
                .zip(case["w_m_s"].as_array().unwrap())
                .enumerate()
            {
                let prefix = format!("A {id} F300 {} {} ", lane + 1, call + 1);
                let mut lines = ABOVE_ROWS.lines().filter(|line| line.starts_with(&prefix));
                let words: Vec<_> = lines.next().unwrap().split_whitespace().collect();
                assert!(lines.next().is_none() && words.len() == 16, "{prefix}");
                let end_m: f64 = number(words[7]);
                let end = original_state(&words[10..13], words[14]);
                let [is_above, ends_above] = [start_m, end_m].map(|z| z as f32 > MIXING_HEIGHT_M);
                let regime = match (is_above, ends_above) {
                    (true, _) if start_m < float(&case["tropopause_m"]) => Some(Regime::Above),
                    (false, true) => Some(Regime::Exit),
                    _ => None,
                };
                if let (true, Some(regime)) = (float(h) == f64::from(MIXING_HEIGHT_M), regime) {
                    rows.push(Row {
                        label: prefix.trim_start_matches("A ").trim().into(),
                        regime,
                        direction: case["direction"].as_i64().unwrap(),
                        wind_m_s: float(wind) as f32,
                        start_m,
                        end_m,
                        start,
                        end,
                    });
                }
                (start_m, start) = (end_m, end);
            }
        }
    }
    let count = |regime| rows.iter().filter(|row| row.regime == regime).count();
    assert_eq!([Regime::Above, Regime::Exit].map(count), [108, 24]);
    rows
}

/// Rows with one direction of the run and one vertical wind share a run.
fn groups(rows: Vec<Row>) -> Vec<Vec<Row>> {
    let mut groups = BTreeMap::<(i64, u32), Vec<Row>>::new();
    for row in rows {
        let key = (row.direction, (row.wind_m_s + 0.0).to_bits());
        groups.entry(key).or_default().push(row);
    }
    groups.into_values().collect()
}

/// Start of a lane.
#[derive(Clone, Copy)]
struct Start {
    height_m: f32,
    state: State,
}

enum Driver {
    Forward(Box<ForwardTimeLoopDriver>),
    Backward(Box<BackwardTimeLoopDriver>),
}

impl Driver {
    /// Steps of [`INTERVAL_S`] with one fixed scale for both axes.
    fn new(direction: i64, grid: &GridDomain, lanes: usize, steps: i64) -> Self {
        let scale = 1.0 / 111_200.0;
        let scale = crate::physics::VelocityToGridScale {
            x_grid_per_meter: scale,
            y_grid_per_meter: scale,
            ..crate::physics::VelocityToGridScale::IDENTITY
        };
        let scaling = (ForwardXDisplacementScaling::FixedRunScale, scale);
        Self::with_scaling(direction, grid, lanes, [steps, INTERVAL_S], scaling)
    }

    /// One more step than `steps` for the release.
    fn with_scaling(
        direction: i64,
        grid: &GridDomain,
        lanes: usize,
        [steps, interval_s]: [i64; 2],
        scaling: (
            ForwardXDisplacementScaling,
            crate::physics::VelocityToGridScale,
        ),
    ) -> Self {
        const RELEASE_M: f64 = 400.0;
        let (x_displacement_scaling, velocity_to_grid_scale) = scaling;
        let end_timestamp = timestamp((steps + 1) * interval_s * direction);
        if direction == 1 {
            let mut transport = gas_settling(1);
            transport.species[0].particle_density_kg_m3 = None;
            let species = transport.species.clone();
            let line = format!(
                "ID=s642,START={},END={},LON=0.25,LAT=0.5,Z1={RELEASE_M},Z2={RELEASE_M},\
                 VERTICAL_REF=agl,PARTICLES={lanes},MASS_SPECIES='1'",
                timestamp(0),
                timestamp(0)
            );
            let path = std::path::Path::new("s642/RELEASES");
            let releases = ReleaseConfig::parse_many(&line, path).unwrap();
            let releases = ReleaseConfig::normalize_forward_mass(&releases, &species).unwrap();
            let config = ForwardTimeLoopConfig {
                transport_settling: Some(transport),
                start_timestamp: timestamp(0),
                end_timestamp,
                timestep_seconds: interval_s,
                x_displacement_scaling,
                velocity_to_grid_scale,
                sync_particle_store_each_step: false,
                collect_deposition_probabilities_each_step: false,
                ..Default::default()
            };
            let context = pollster::block_on(GpuContext::new()).expect("required WGSL adapter");
            let driver = ForwardTimeLoopDriver::new_on_context(
                Arc::new(context),
                config,
                &releases,
                &species,
                grid.clone(),
                lanes,
                ForwardTimeLoopMode::Standard,
            );
            let driver = pollster::block_on(driver).expect("forward driver");
            return Self::Forward(Box::new(driver.test_with_prescribed_release()));
        }
        let config = BackwardTimeLoopConfig {
            transport_settling: Some(gas_settling(1)),
            start_timestamp: timestamp(0),
            end_timestamp,
            timestep_seconds: interval_s,
            velocity_to_grid_scale,
            receptors: vec![BackwardReceptorConfig {
                name: "s642".into(),
                lon: 0.25,
                lat: 0.5,
                z_m: RELEASE_M,
                particle_count: lanes as u64,
                mass_kg: 1.0,
                species_masses_kg: None,
            }],
            ..Default::default()
        };
        let driver =
            BackwardTimeLoopDriver::new_with_prescribed_test_receptors(config, grid.clone(), lanes);
        Self::Backward(Box::new(
            pollster::block_on(driver).expect("required backward WGSL adapter"),
        ))
    }

    fn context(&self) -> &GpuContext {
        match self {
            Self::Forward(driver) => driver.meteorology_context(),
            Self::Backward(driver) => driver.meteorology_context(),
        }
    }

    fn step(&mut self, met: &MetTimeBracket<'_>) {
        let forcing = ForwardStepForcing::default();
        match self {
            Self::Forward(driver) => {
                pollster::block_on(driver.run_timestep(met, &forcing)).map(drop)
            }
            Self::Backward(driver) => {
                pollster::block_on(driver.run_timestep(met, &forcing)).map(drop)
            }
        }
        .unwrap();
    }

    fn particles(&self) -> Vec<Particle> {
        match self {
            Self::Forward(driver) => pollster::block_on(driver.test_raw_particles()),
            Self::Backward(driver) => pollster::block_on(driver.test_raw_particles()),
        }
    }

    fn sampling(&self) -> &TurbulenceSampling {
        match self {
            Self::Forward(driver) => driver.test_turbulence_sampling(),
            Self::Backward(driver) => driver.test_turbulence_sampling(),
        }
        .expect("a step with turbulence")
    }

    fn prescribe(&self, starts: &[Start]) -> Vec<Particle> {
        let mut particles = self.particles();
        assert_eq!(particles.len(), starts.len());
        for (particle, start) in particles.iter_mut().zip(starts) {
            assert!(alive(particle));
            (particle.cell_x, particle.cell_y) = (0, 0);
            (particle.pos_x, particle.pos_y) = (0.25, 0.5);
            particle.pos_z = start.height_m;
            [particle.turb_u, particle.turb_v, particle.turb_w] = start.state.velocity;
            particle.cbt = start.state.sign;
        }
        self.upload(&particles);
        particles
    }

    fn upload(&self, particles: &[Particle]) {
        match self {
            Self::Forward(driver) => driver.test_prescribe_particles(particles),
            Self::Backward(driver) => {
                for (slot, particle) in particles.iter().enumerate() {
                    let words: &[u32] = bytemuck::cast_slice(std::slice::from_ref(particle));
                    for (word, bits) in words.iter().enumerate() {
                        driver.test_write_particle_word(slot, word, *bits);
                    }
                }
            }
        }
    }

    fn kernels(&self) -> &'static str {
        match self {
            Self::Forward(driver) => {
                let trace = driver.test_operator_trace();
                if trace.contains(&"fused-hanna-langevin") {
                    return "fused";
                }
                assert!(trace.contains(&"hanna") && trace.contains(&"langevin"));
                "separated"
            }
            Self::Backward(_) => "separated",
        }
    }
}

/// Wrong text on the device: (old, new).
type Rule = (&'static str, &'static str);

/// Wrong rules of a run, in the gate and in the turbulence kernels.
#[derive(Clone, Copy, Default)]
struct Rules {
    gate: Option<Rule>,
    lane: Option<Rule>,
}

/// Particles before the first and after each step, in the order of the starts.
struct Run {
    states: Vec<Vec<Particle>>,
    kernels: &'static str,
    adapter: GpuAdapterEvidence,
}

/// The first step only releases the particles. The next ones start from the prescribed state.
fn run_steps(direction: i64, wind_m_s: f32, starts: &[Start], steps: i64, rules: Rules) -> Run {
    let mut problem = Problem::new(direction, MIXING_HEIGHT_M);
    problem
        .surface
        .friction_velocity_ms
        .fill(FRICTION_VELOCITY_M_S);
    TEST_LANE_RULE.set(rules.lane);
    let mut driver = Driver::new(direction, &problem.grid, starts.len(), steps);
    TEST_LANE_RULE.set(None);
    let mut slot = CanonicalMeteorologySlot::default();
    let columns = (&[TROPOPAUSE_M; 4][..], &[2; 4][..]);
    let source = problem
        .bracket(driver.context())
        .with_test_tropopause(driver.context(), [columns; 2]);
    let prepared = match &driver {
        Driver::Forward(driver) => driver.prepare_canonical_meteorology(source, &mut slot),
        Driver::Backward(driver) => driver.prepare_canonical_meteorology(source, &mut slot),
    }
    .unwrap();
    let owners = Arc::clone(prepared.resources());
    drop(prepared);
    for member in &owners.fields()[0].members {
        let uv = member.prepared_uv.as_ref().unwrap();
        let w = member.prepared_w.as_ref().unwrap();
        for (output, value) in [(uv.u(), 4.0), (uv.v(), -2.0), (w.w(), wind_m_s)] {
            upload_control(driver.context(), output, &[value; 16]);
        }
    }
    let met = problem.times(&owners);
    TEST_GATE_RULE.set(rules.gate);
    driver.step(&met);
    assert!(TEST_GATE_RULE.take().is_none(), "the gate was not built");

    let mut states = vec![driver.prescribe(starts)];
    for _ in 0..steps {
        driver.step(&met);
        // No particle ends, so a compaction keeps every slot.
        let after = driver.particles();
        assert!(after.len() == starts.len() && after.iter().all(alive));
        states.push(after);
    }
    // The kernels used the mixing height of the rows, in every lane.
    let context = driver.context();
    let values = download_buffer_typed::<[f32; 4]>(
        context,
        driver.sampling().test_pbl_values(),
        starts.len(),
        "#642",
    );
    let context = driver.context();
    for [friction_velocity, .., h] in pollster::block_on(values).unwrap() {
        // The weights of the sampled nodes may add up to one rounding below one.
        for (found, expected) in [
            (friction_velocity, FRICTION_VELOCITY_M_S),
            (h.abs(), MIXING_HEIGHT_M),
        ] {
            assert!((found / expected - 1.0).abs() <= 4.0 * f32::EPSILON);
        }
    }
    let kernels = driver.kernels();
    let adapter = GpuAdapterEvidence::from_context(context);
    if let Driver::Forward(driver) = &mut driver {
        // The terminal boundary audits the masses without a transport.
        pollster::block_on(driver.run_timestep(&met, &ForwardStepForcing::default())).unwrap();
        pollster::block_on(driver.finalize()).unwrap();
    }
    for particles in &states {
        let mass: f64 = particles.iter().map(|p| f64::from(p.mass[0])).sum();
        assert!(
            (mass - 1.0).abs() <= MASS_LEDGER_RELATIVE_TOLERANCE,
            "{mass} kg"
        );
    }
    Run {
        states,
        kernels,
        adapter,
    }
}

/// Deviation in multiples of the displacement rule. At most one passes.
fn deviation(candidate: f64, original: f64) -> f64 {
    let error = (candidate - original).abs();
    let scale = candidate.abs().max(original.abs());
    error / DISPLACEMENT_M.max(DISPLACEMENT_RELATIVE * scale)
}

fn place(particle: &Particle) -> [u32; 4] {
    [
        particle.cell_x.cast_unsigned(),
        particle.cell_y.cast_unsigned(),
        particle.pos_x.to_bits(),
        particle.pos_y.to_bits(),
    ]
}

/// What the registered rules find in one or more groups of rows.
#[derive(Default)]
struct Findings {
    compared: Vec<(Row, [Particle; 2])>,
    /// Largest deviation of a displacement for each regime.
    above_displacement: f64,
    exit_displacement: f64,
    /// Rows that break a rule.
    not_above: Vec<String>,
    other_state: Vec<String>,
    turbulent_place: Vec<String>,
    kernels: Vec<&'static str>,
    adapter: Option<GpuAdapterEvidence>,
}

impl Findings {
    fn assert_passed(&self) {
        assert_eq!(self.not_above, [""; 0], "ended in the layer");
        assert_eq!(self.other_state, [""; 0], "changed turbulent state");
        assert_eq!(self.turbulent_place, [""; 0], "moved with turbulence");
        assert!(
            self.above_displacement <= 1.0,
            "{}",
            self.above_displacement
        );
        assert!(self.exit_displacement <= 1.0, "{}", self.exit_displacement);
    }
}

/// Every row on two lanes: with its velocity pair, and with the pair zero.
fn compare(groups: &[Vec<Row>], rules: Rules) -> Findings {
    let mut findings = Findings::default();
    for rows in groups {
        let starts: Vec<Start> = rows
            .iter()
            .flat_map(|row| {
                let mut state = row.start;
                if state.velocity == [0.0; 3] {
                    // The #62 rows have no pair. It takes no part in the vertical motion.
                    [state.velocity[0], state.velocity[1]] = PAIR_M_S;
                }
                let mut still = state;
                [still.velocity[0], still.velocity[1]] = [0.0; 2];
                [state, still].map(|state| Start {
                    height_m: row.start_m as f32,
                    state,
                })
            })
            .collect();
        // Without the noise of the step above the layer (#643), so that only the stored pair could
        // move the particle.
        TEST_STEP_NUMBERS.set(Some(vec![[0.0; 7]]));
        let run = run_steps(rows[0].direction, rows[0].wind_m_s, &starts, 1, rules);
        TEST_STEP_NUMBERS.set(None);
        for (index, row) in rows.iter().enumerate() {
            let [before, after] = [&run.states[0], &run.states[1]];
            let lanes = [2 * index, 2 * index + 1];
            let ends = lanes.map(|lane| after[lane]);
            for (lane, end) in lanes.into_iter().zip(&ends) {
                let start = &before[lane];
                let moved = f64::from(end.pos_z) - f64::from(start.pos_z);
                let label = format!("{} {} m -> {} m", row.label, start.pos_z, end.pos_z);
                match row.regime {
                    Regime::Above => {
                        let gap = deviation(moved, row.end_m - row.start_m);
                        findings.above_displacement = findings.above_displacement.max(gap);
                        // The original keeps the state, too.
                        assert_eq!(row.start.words(), row.end.words(), "{label}");
                    }
                    Regime::Exit => {
                        let mean = f64::from(row.wind_m_s) * (INTERVAL_S * row.direction) as f64;
                        let gap = deviation(moved, mean);
                        findings.exit_displacement = findings.exit_displacement.max(gap);
                        assert!(row.end_m > f64::from(MIXING_HEIGHT_M), "{label}");
                        if end.pos_z <= MIXING_HEIGHT_M {
                            findings.not_above.push(label.clone());
                        }
                    }
                }
                if State::of(end).words() != State::of(start).words() {
                    let label = format!("{label} {:?}", State::of(end));
                    findings.other_state.push(label);
                }
            }
            if row.regime == Regime::Above && place(&ends[0]) != place(&ends[1]) {
                findings.turbulent_place.push(row.label.clone());
            }
            findings.compared.push((row.clone(), ends));
        }
        findings.kernels.push(run.kernels);
        findings.adapter = Some(run.adapter);
    }
    findings
}

fn all_rows() -> [(&'static str, Vec<Row>); 2] {
    [("62", layer_rows()), ("643", above_rows())]
}

fn paired(
    source: &str,
    quantity: &str,
    findings: &Findings,
    [original, candidate]: [Vec<f64>; 2],
    [absolute, relative]: [f64; 2],
) -> GpuCalculationEvidence {
    let (fixture, output, receipt) = match source {
        "62" => ("vertical-boundaries-62-v1", LAYER_ROWS, LAYER_RECEIPT),
        "643" => ("above-pbl-643-v1", ABOVE_ROWS, ABOVE_RECEIPT),
        "650" => (
            "release-above-650-v1",
            RELEASE_ABOVE_ROWS,
            RELEASE_ABOVE_RECEIPT,
        ),
        _ => panic!("no rows of {source}"),
    };
    let name = format!("fixtures/turbulence/{fixture}/output.txt");
    let revision = std::process::Command::new("git")
        .args(["rev-parse", "HEAD"])
        .output()
        .expect("candidate revision");
    let shaders = concat!(
        include_str!("../../shaders/pbl_sample_gate.wgsl"),
        include_str!("../../shaders/turbulence_lane_inputs.wgsl"),
        include_str!("../../shaders/langevin_fused.wgsl"),
        include_str!("../../shaders/hanna_params.wgsl"),
        include_str!("../../shaders/langevin.wgsl")
    );
    let rows: Vec<_> = findings.compared.iter().map(|(row, _)| row).collect();
    let sha256 = |text: &str| sha256_hex(text.replace("\r\n", "\n").as_bytes());
    GpuCalculationEvidence {
        schema: GpuEvidenceSchema::default(),
        case_id: format!("PBL-EXIT-642-rows-{source}-{quantity}"),
        candidate: GpuCandidateEvidence {
            implementation_id: "ForwardTimeLoopDriver and BackwardTimeLoopDriver".into(),
            revision: String::from_utf8(revision.stdout).unwrap().trim().into(),
            shader_sha256: sha256(shaders),
            input_sha256: sha256(&format!("{rows:?}")),
        },
        execution: GpuExecutionEvidence {
            status: GpuExecutionStatus::Passed,
            calculation_path: GpuCalculationPath::WgslDevice,
            adapter: findings.adapter.clone(),
            failure: None,
            skip_reason: None,
        },
        oracle: Some(PinnedOracleEvidence {
            implementation_id: "FLEXPART 11.2 advance".into(),
            revision: ModelTopRow::REVISION.into(),
            executable_sha256: rows_program_sha256(receipt, &name, output),
            output_sha256: sha256(output),
        }),
        comparison: compare_finite_values(
            &original,
            &candidate,
            ComparisonPolicy::new(absolute, relative).unwrap(),
        )
        .unwrap(),
    }
}

/// The records of the quantities that have an original value.
fn write_evidence(source: &str, findings: &Findings) {
    let rows = |regime| {
        let compared = findings.compared.iter();
        compared.filter(move |(row, _)| row.regime == regime)
    };
    let is_above = |z: f64| f64::from(u8::from(z > f64::from(MIXING_HEIGHT_M)));
    let displacement = [
        rows(Regime::Above)
            .map(|(row, _)| row.end_m - row.start_m)
            .collect(),
        rows(Regime::Above)
            .map(|(row, ends)| f64::from(ends[0].pos_z) - f64::from(row.start_m as f32))
            .collect(),
    ];
    let regime = [
        rows(Regime::Exit)
            .map(|(row, _)| is_above(row.end_m))
            .collect(),
        rows(Regime::Exit)
            .map(|(_, ends)| is_above(f64::from(ends[0].pos_z)))
            .collect(),
    ];
    // The pair of the #62 rows is zero in the original, so only the vertical part is compared there.
    let columns = |state: State| -> Vec<f64> {
        let [u, v, w] = state.velocity.map(f64::from);
        let vertical = [w, f64::from(state.sign)];
        let pair = [u, v];
        let pair = if source == "62" { &[][..] } else { &pair[..] };
        [&vertical[..], pair].concat()
    };
    let state = [
        rows(Regime::Above)
            .flat_map(|(row, _)| columns(row.end))
            .collect(),
        rows(Regime::Above)
            .flat_map(|(_, ends)| columns(State::of(&ends[0])))
            .collect(),
    ];
    for (quantity, values, policy) in [
        (
            "displacement above h",
            displacement,
            [DISPLACEMENT_M, DISPLACEMENT_RELATIVE],
        ),
        ("turbulent state above h", state, [0.0; 2]),
        ("end above h after an exit", regime, [0.0; 2]),
    ] {
        let evidence = paired(source, quantity, findings, values, policy);
        println!(
            "PBL-EXIT-642-EVIDENCE: {}",
            serde_json::to_string(&evidence).unwrap()
        );
        evidence.require_paired_pass().unwrap();
    }
}

/// The rows of the original on the production step, forward and backward.
#[test]
fn test_pbl_exit_matches_original_regime_and_state() {
    let compared = all_rows().map(|(source, rows)| {
        let findings = compare(&groups(rows), Rules::default());
        println!(
            "PBL-EXIT-642 rows {source}: {} rows, kernels {:?}, largest deviation in multiples of \
             the bound: above {:.3}, exit {:.3}; lanes in the layer after an exit {}, with another \
             state {}, rows with a turbulent place {}",
            findings.compared.len(),
            findings.kernels,
            findings.above_displacement,
            findings.exit_displacement,
            findings.not_above.len(),
            findings.other_state.len(),
            findings.turbulent_place.len()
        );
        // No verdict: the turbulent displacement that the original makes before its mean step (#630).
        for (row, ends) in &findings.compared {
            if row.regime == Regime::Exit {
                println!(
                    "PBL-EXIT-642 exit {}: original {:.6} m, candidate {:.6} m",
                    row.label, row.end_m, ends[0].pos_z
                );
            }
        }
        (source, findings)
    });
    for (source, findings) in compared {
        findings.assert_passed();
        write_evidence(source, &findings);
    }
}

const REENTRY_M: f32 = 900.0;

fn start(height_m: f32) -> Start {
    Start {
        height_m,
        state: State {
            velocity: [PAIR_M_S[0], PAIR_M_S[1], 0.8],
            sign: -1,
        },
    }
}

/// Several steps with the same wind relative to the direction of the run.
#[test]
fn test_pbl_exit_keeps_the_state_until_the_particle_returns() {
    for direction in [1, -1] {
        let upwards = 0.5 * direction as f32;
        let run = run_steps(direction, upwards, &[start(795.0); 70], 4, Rules::default());
        for (step, particles) in run.states.iter().enumerate() {
            for particle in particles {
                let moved = f64::from(particle.pos_z) - 795.0;
                let gap = deviation(moved, 150.0 * step as f64);
                assert!(gap <= 1.0, "{direction} step {step}: {moved} m");
                assert_eq!(
                    State::of(particle).words(),
                    start(795.0).state.words(),
                    "{direction} step {step}"
                );
            }
        }
        let run = run_steps(
            direction,
            -upwards,
            &[start(REENTRY_M); 70],
            3,
            Rules::default(),
        );
        for lane in 0..70 {
            let of = |step: usize| &run.states[step][lane];
            let label = format!("{direction} lane {lane}");
            let moved = f64::from(of(1).pos_z) - f64::from(REENTRY_M);
            assert!(deviation(moved, -150.0) <= 1.0, "{label}: {moved} m");
            assert_eq!(
                State::of(of(1)).words(),
                start(REENTRY_M).state.words(),
                "{label}"
            );
            for step in [2, 3] {
                assert_ne!(
                    State::of(of(step)).words(),
                    State::of(of(step - 1)).words(),
                    "{label} step {step}"
                );
                assert!(
                    (0.0..=MIXING_HEIGHT_M).contains(&of(step).pos_z),
                    "{label} step {step}"
                );
            }
        }
        println!(
            "PBL-EXIT-642 several steps {direction}: kernels {}, {}",
            run.kernels,
            json!(run.adapter)
        );
    }
}

/// A particle in the layer gets the same step whether its neighbours are above the layer or not.
#[test]
fn test_pbl_exit_does_not_change_particles_in_the_layer() {
    const LANES: usize = 130;
    for direction in [1, -1] {
        let population = |neighbour_m: f32| -> Vec<Start> {
            let height = |lane: usize| match lane % 2 {
                0 => 100.0 + 4.0 * lane as f32,
                _ => neighbour_m,
            };
            (0..LANES).map(|lane| start(height(lane))).collect()
        };
        // 75 m upwards in one step.
        let [mixed, inside] = [1_000.0, 300.0].map(|neighbour_m| {
            let wind_m_s = 0.25 * direction as f32;
            run_steps(
                direction,
                wind_m_s,
                &population(neighbour_m),
                1,
                Rules::default(),
            )
        });
        for lane in (0..LANES).step_by(2) {
            let [start, mixed, inside] =
                [&mixed.states[0], &mixed.states[1], &inside.states[1]].map(|s| s[lane]);
            assert_eq!(
                bytemuck::bytes_of(&mixed),
                bytemuck::bytes_of(&inside),
                "{direction} lane {lane}"
            );
            assert_ne!(State::of(&start).words(), State::of(&mixed).words());
            assert!(mixed.pos_z <= MIXING_HEIGHT_M);
        }
    }
}

/// The decision of the turbulence kernels.
const LANE_RULE: &str = "return height_m <= pbl_samples[lane].w;";
/// What the gate does with a particle that starts above h.
const GATE_MARK: &str = "pbl_samples[lane].w = -pbl_samples[lane].w;";
/// The regime that decides which velocities the transport gets.
const GATE_PAIR: &str = "if (!starts_above) {";

/// The wrong rules of the registration, each one on the device.
#[test]
fn test_pbl_exit_rejects_every_registered_wrong_rule() {
    let lane = |text| Rules {
        lane: Some((LANE_RULE, text)),
        gate: None,
    };
    let gate = |from, text| Rules {
        gate: Some((from, text)),
        lane: None,
    };
    let groups = groups(layer_rows());

    let reflected = compare(&groups, lane("return true;"));
    assert!(reflected.exit_displacement > REJECTION && reflected.not_above.len() == 4);

    let clamped = compare(
        &groups,
        lane(
            "particles[lane].pos_z = min(height_m, abs(pbl_samples[lane].w)); \
             return height_m <= pbl_samples[lane].w;",
        ),
    );
    assert!(clamped.exit_displacement > REJECTION && clamped.not_above.len() == 4);

    let unmarked = compare(&groups, gate(GATE_MARK, ""));
    assert_eq!(unmarked.other_state.len(), 2, "{:?}", unmarked.other_state);
    assert!(unmarked
        .other_state
        .iter()
        .all(|label| label.starts_with("reentry")));

    // Rows that all start above h, with a velocity in each row.
    let above = [self::groups(above_rows()).swap_remove(0)];
    assert!(above[0].iter().all(|row| row.regime == Regime::Above));
    let reset = compare(
        &above,
        lane(
            "if (height_m > pbl_samples[lane].w) { particles[lane].turb_w = 0.0; \
             particles[lane].cbt = 1; } return height_m <= pbl_samples[lane].w;",
        ),
    );
    assert_eq!(reset.other_state.len(), 2 * above[0].len());

    let turbulent = compare(&above, gate(GATE_PAIR, "if (true) {"));
    assert_eq!(turbulent.turbulent_place.len(), above[0].len());
    println!(
        "PBL-EXIT-642 controls, exit deviation in multiples of the bound: reflection {:.0}, clamp {:.0}",
        reflected.exit_displacement, clamped.exit_displacement
    );
}

#[path = "above_layer_tests.rs"]
mod above_layer_tests;
