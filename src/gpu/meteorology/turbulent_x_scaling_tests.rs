//! Stage-local X scaling of the turbulent displacement in the standard forward driver (#743).
//!
//! Required adapter. All runs use `ForwardTimeLoopDriver` with canonical meteorology. No release gives
//! a prescribed turbulent velocity, so a test hook replaces the particles between two steps. The step
//! itself is the production step. Rule, bounds and limits: `docs/research/turbulent-x-scaling-743.md`.

// Positions and prescribed values are compared for equality on purpose.
#![allow(clippy::float_cmp)]

use super::*;
use crate::gpu::{
    compare_finite_values, ComparisonPolicy, GpuCalculationEvidence, GpuCalculationPath,
    GpuCandidateEvidence, GpuEvidenceSchema, GpuExecutionEvidence, GpuExecutionStatus,
    PinnedOracleEvidence,
};
use crate::meteorology::Field;
use crate::particles::Particle;
use crate::physics::VelocityToGridScale;
use crate::wind::WindField3D;
use serde::Deserialize;

const STEP_SECONDS: i64 = 512;
const SPAN_SECONDS: i64 = 2048;
const EXIT: u32 = 4;
/// A wrong rule counts as rejected if one row differs by more than this multiple of its bound.
const REJECTION: f64 = 10.0;
const TABLE: &str =
    include_str!("../../../fixtures/turbulence/turbulent-x-743-v1/device-rows.json");
const ORACLE: &str = include_str!("../../../fixtures/turbulence/turbulent-x-743-v1/oracle.json");
const ORACLE_OUTPUT: &[u8] =
    include_bytes!("../../../fixtures/turbulence/turbulent-x-743-v1/output.txt");

/// One start and the original result, written by `scripts/turbulence/turbulent_x.py device`.
#[derive(Deserialize)]
struct Row {
    #[serde(rename = "row")]
    number: usize,
    cell: [i32; 2],
    fraction: [f32; 2],
    analyses_m_s: [[f32; 2]; 2],
    turbulent_m_s: [f32; 2],
    winds_m_s: [Option<[f64; 2]>; 2],
    wind_limit_m_s: [f64; 2],
    first: [f64; 2],
    #[serde(rename = "final")]
    last: [f64; 2],
    bound: [f64; 2],
    stops: bool,
}

#[derive(Deserialize)]
struct TableGrid {
    nx: usize,
    ny: usize,
    dx_deg: f64,
    dy_deg: f64,
    xlon0_deg: f64,
    ylat0_deg: f64,
}

#[derive(Deserialize)]
struct Table {
    grid: TableGrid,
    interval_s: i64,
    memory_interval_s: i64,
    dxconst: f64,
    dyconst: f64,
    rows: Vec<Row>,
}

impl Table {
    fn read() -> Self {
        let table: Self = serde_json::from_str(TABLE).expect("rows of the device test");
        assert_eq!(
            (table.interval_s, table.memory_interval_s),
            (STEP_SECONDS, SPAN_SECONDS)
        );
        assert_eq!(table.rows.len(), 197);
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

    /// Rows with the same weather share one run.
    fn groups(&self) -> Vec<Vec<&Row>> {
        let mut groups = BTreeMap::<String, Vec<&Row>>::new();
        for row in &self.rows {
            let weather = format!("{:?}", row.analyses_m_s);
            groups.entry(weather).or_default().push(row);
        }
        groups.into_values().collect()
    }

    /// Y as in the original. X is zero, so a use of the run-wide scale cannot pass unseen.
    fn stage_local_scale(&self) -> VelocityToGridScale {
        VelocityToGridScale {
            x_grid_per_meter: 0.0,
            y_grid_per_meter: self.dyconst as f32,
            ..VelocityToGridScale::IDENTITY
        }
    }
}

fn domain(grid: &HorizontalGrid) -> GridDomain {
    GridDomain {
        xlon0: grid.xlon0_deg,
        ylat0: grid.ylat0_deg,
        dx: grid.dx_deg,
        dy: grid.dy_deg,
        nx: grid.nx,
        ny: grid.ny,
    }
}

/// The synthetic column on every node of `grid`, with winds from (level, column, row).
fn snapshot_on(
    grid: &HorizontalGrid,
    seconds: i64,
    wind: impl Fn(usize, usize, usize) -> [f32; 2],
) -> Snapshot {
    const SOURCE_CELLS: usize = 32;
    const LOWEST_LEVEL: usize = 2;
    let mut snapshot = analytic_snapshot(seconds, false);
    snapshot.horizontal_grid = grid.clone();
    for field in &mut snapshot.fields {
        let Field { id, .. } = *field;
        let levels: Vec<f32> = field
            .values
            .chunks(SOURCE_CELLS)
            .map(|level| level[0])
            .collect();
        field.shape[0] = grid.nx;
        field.shape[1] = grid.ny;
        field.values.clear();
        for (level, value) in levels.into_iter().enumerate() {
            for cell in 0..grid.nx * grid.ny {
                let at = |level| wind(level, cell % grid.nx, cell / grid.nx);
                field.values.push(match id {
                    FieldId::WindU => at(level)[0],
                    FieldId::WindV => at(level)[1],
                    FieldId::WindU10m => at(LOWEST_LEVEL)[0],
                    FieldId::WindV10m => at(LOWEST_LEVEL)[1],
                    _ => value,
                });
            }
        }
    }
    snapshot
}

/// Weather of a run and the host fields that the standard mode still takes (#117).
struct Weather {
    snapshots: [Snapshot; 2],
    runtimes: [VerticalTransformResult; 2],
    unused_wind: WindField3D,
    surface: SurfaceFields,
}

impl Weather {
    fn new(
        grid: &HorizontalGrid,
        omega_pa_s: f32,
        wind: impl Fn(usize, usize, usize, usize) -> [f32; 2],
    ) -> Self {
        let snapshots = [0, 1].map(|analysis| {
            let seconds = START_SECONDS + SPAN_SECONDS * analysis as i64;
            snapshot_on(grid, seconds, |k, i, j| wind(analysis, k, i, j))
        });
        let runtimes = snapshots.each_ref().map(|snapshot| {
            let mut motion = native_motion(snapshot, "#743 declared synthetic motion");
            motion.values.fill(omega_pa_s);
            reconstruct_vertical_geometry_with_motion(snapshot, &motion).unwrap()
        });
        let levels = ndarray::Array1::from_vec(vec![0.0, 1.0, 2.0]);
        let wind_grid = WindFieldGrid::new(
            grid.nx,
            grid.ny,
            3,
            3,
            3,
            grid.dx_deg as f32,
            grid.dy_deg as f32,
            grid.xlon0_deg as f32,
            grid.ylat0_deg as f32,
            levels,
        );
        let mut surface = SurfaceFields::zeros(grid.nx, grid.ny);
        surface.surface_pressure_pa.fill(101_325.0);
        surface.temperature_2m_k.fill(290.0);
        surface.dewpoint_2m_k.fill(285.0);
        surface.friction_velocity_ms.fill(0.3);
        surface.mixing_height_m.fill(1_000.0);
        Self {
            snapshots,
            runtimes,
            unused_wind: uniform_wind_field(&wind_grid, 0.0, 0.0, 0.0),
            surface,
        }
    }

    fn adopt<'a>(
        &'a self,
        driver: &ForwardTimeLoopDriver,
        slot: &mut CanonicalMeteorologySlot<'a>,
    ) -> Arc<CanonicalMeteorologyResources<'a>> {
        let source = bracket_with_density(
            driver.meteorology_context(),
            self.snapshots.each_ref(),
            self.runtimes.each_ref(),
        );
        let prepared = driver.prepare_canonical_meteorology(source, slot).unwrap();
        Arc::clone(prepared.resources())
    }

    fn with_host_fields<'a>(
        &'a self,
        canonical: &'a CanonicalMeteorologyResources<'a>,
    ) -> MetTimeBracket<'a> {
        MetTimeBracket {
            canonical: Some(canonical),
            wind_t0: &self.unused_wind,
            wind_t1: &self.unused_wind,
            surface_t0: &self.surface,
            surface_t1: &self.surface,
            time_t0_seconds: START_SECONDS,
            time_t1_seconds: START_SECONDS + SPAN_SECONDS,
        }
    }

    fn step(
        &self,
        driver: &mut ForwardTimeLoopDriver,
        canonical: &CanonicalMeteorologyResources<'_>,
        mode: ForwardTimeLoopMode,
    ) -> Result<(), TimeLoopError> {
        let forcing = ForwardStepForcing::default();
        if mode == ForwardTimeLoopMode::Standard {
            let met = self.with_host_fields(canonical);
            pollster::block_on(driver.run_timestep(&met, &forcing)).map(drop)
        } else {
            pollster::block_on(driver.run_timestep(canonical, &forcing)).map(drop)
        }
    }
}

/// `release` gives the box and the heights, `steps` the steps with transport.
fn driver_on(
    ctx: &Arc<GpuContext>,
    grid: &HorizontalGrid,
    mode: ForwardTimeLoopMode,
    scaling: (ForwardXDisplacementScaling, VelocityToGridScale),
    release: &str,
    particles: usize,
    steps: i64,
) -> ForwardTimeLoopDriver {
    let mut transport = gas_settling(1);
    transport.species[0].particle_density_kg_m3 = None;
    let species = transport.species.clone();
    let start = "20240101000000";
    let input = format!(
        "ID=s743,START={start},END={start},{release},VERTICAL_REF=agl,PARTICLES={particles},\
         MASS_SPECIES='{particles}'"
    );
    let declarations =
        ReleaseConfig::parse_many(&input, std::path::Path::new("s743/RELEASES")).unwrap();
    let releases = ReleaseConfig::normalize_forward_mass(&declarations, &species).unwrap();
    let end = steps * STEP_SECONDS;
    let config = ForwardTimeLoopConfig {
        transport_settling: Some(transport),
        start_timestamp: start.into(),
        end_timestamp: format!("202401010{}{:02}{:02}", end / 3600, end / 60 % 60, end % 60),
        timestep_seconds: STEP_SECONDS,
        x_displacement_scaling: scaling.0,
        velocity_to_grid_scale: scaling.1,
        sync_particle_store_each_step: false,
        collect_deposition_probabilities_each_step: false,
        ..Default::default()
    };
    pollster::block_on(ForwardTimeLoopDriver::new_on_context(
        Arc::clone(ctx),
        config,
        &releases,
        &species,
        domain(grid),
        particles,
        mode,
    ))
    .expect("stage-local X scaling is admitted with canonical sources")
    .test_with_prescribed_release()
}

/// Device words of the step under test, in lane order before a compaction.
struct Observed {
    queries: Vec<ResidentQueryLane>,
    winds: Vec<f32>,
    stops: Vec<u32>,
    corrected: Vec<Particle>,
    after: Vec<Particle>,
}

/// The first step only releases the particles. The second one starts from the prescribed rows.
fn run_rows(
    ctx: &Arc<GpuContext>,
    table: &Table,
    rows: &[&Row],
    scaling: (ForwardXDisplacementScaling, VelocityToGridScale),
    fault: Option<PredictorStateFault>,
) -> Observed {
    let [first, second] = rows[0].analyses_m_s;
    // The second step takes a quarter of the interval, as the original, but starts at its first
    // quarter. The analyses therefore lie one quarter of the difference earlier.
    let shifted = [0, 1].map(|k| 0.25 * (second[k] - first[k]));
    let analyses =
        [first, second].map(|analysis| [analysis[0] - shifted[0], analysis[1] - shifted[1]]);
    let grid = table.grid();
    let weather = Weather::new(&grid, 0.0, |analysis, _, _, _| analyses[analysis]);
    let mode = ForwardTimeLoopMode::Standard;
    let release = "LON=4.1,LAT=50.1,Z1=256,Z2=256";
    let mut driver = driver_on(ctx, &grid, mode, scaling, release, rows.len(), 2);
    let mut slot = CanonicalMeteorologySlot::default();
    let canonical = weather.adopt(&driver, &mut slot);
    weather.step(&mut driver, &canonical, mode).unwrap();

    let mut particles = pollster::block_on(driver.test_raw_particles());
    for (particle, row) in particles.iter_mut().zip(rows) {
        assert!(particle.is_active(), "row {}", row.number);
        [particle.cell_x, particle.cell_y] = row.cell;
        [particle.pos_x, particle.pos_y] = row.fraction;
        [particle.turb_u, particle.turb_v] = row.turbulent_m_s;
    }
    driver.test_prescribe_particles(&particles);
    TEST_PREDICTOR_STATE_FAULT.set(fault);
    weather.step(&mut driver, &canonical, mode).unwrap();
    assert!(TEST_PREDICTOR_STATE_FAULT.take().is_none());
    let trace = driver.test_operator_trace();
    assert!(trace.contains(&"resident-petterssen"));
    assert!(trace.iter().any(|name| name.ends_with("langevin")));

    let (after, _, _, winds, queries) = pollster::block_on(driver.test_advection_state());
    let observed = Observed {
        queries,
        winds,
        stops: pollster::block_on(driver.test_stop_words()),
        corrected: pollster::block_on(driver.test_corrected_advection()),
        after,
    };
    // The terminal boundary audits the masses, also of the particles that left the grid.
    weather.step(&mut driver, &canonical, mode).unwrap();
    pollster::block_on(driver.finalize()).unwrap();
    observed
}

fn place(cell: [i32; 2], fraction: [f32; 2]) -> [f64; 2] {
    [0, 1].map(|k| f64::from(cell[k]) + f64::from(fraction[k]))
}

fn particle_place(particle: &Particle) -> [f64; 2] {
    place(
        [particle.cell_x, particle.cell_y],
        [particle.pos_x, particle.pos_y],
    )
}

fn query_place(query: &ResidentQueryLane) -> [f64; 2] {
    place(
        [query.cell_x, query.cell_y],
        [query.fraction_x, query.fraction_y],
    )
}

/// Deviation of X and Y in multiples of the bound, after the first and the second stage.
type Deviations = Vec<[[f64; 2]; 2]>;

/// Registered comparison of one run. An error is an invalid row, which is no result at all.
fn judge(rows: &[&Row], observed: &Observed) -> Result<Deviations, String> {
    let lanes = rows.len();
    let mut deviations = Vec::new();
    for (lane, row) in rows.iter().enumerate() {
        let label = format!("row {}", row.number);
        let start = place(row.cell, row.fraction);
        if query_place(&observed.queries[lane]) != start {
            return Err(format!("{label}: other start position"));
        }
        for (stage, expected) in row.winds_m_s.iter().enumerate() {
            let Some(expected) = expected else { continue };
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
        if observed.stops[lane] != if row.stops { EXIT } else { 0 } {
            return Err(format!("{label}: stop word {}", observed.stops[lane]));
        }
        let corrected = &observed.corrected[lane];
        if row.stops {
            // The device places no position beyond the edge, so only the stop is comparable.
            if particle_place(corrected) != start {
                return Err(format!("{label}: a stopped particle moved"));
            }
            continue;
        }
        // The turbulence that follows changes the velocities and Z, but neither X nor Y.
        let after = observed
            .after
            .iter()
            .find(|particle| particle.logical_identity() == corrected.logical_identity())
            .ok_or(format!("{label}: lost"))?;
        if !after.is_active() || particle_place(after) != particle_place(corrected) {
            return Err(format!("{label}: moved after the correction"));
        }
        if after.turb_u.to_bits() == row.turbulent_m_s[0].to_bits() {
            return Err(format!("{label}: no turbulence after the transport"));
        }
        let stages = [
            query_place(&observed.queries[lanes + lane]),
            particle_place(corrected),
        ];
        let originals = [row.first, row.last];
        deviations.push(
            [0, 1].map(|s| [0, 1].map(|k| (stages[s][k] - originals[s][k]).abs() / row.bound[k])),
        );
    }
    Ok(deviations)
}

fn largest(deviations: &Deviations, stage: usize, axis: usize) -> f64 {
    let values = deviations.iter().map(|row| row[stage][axis]);
    values.fold(0.0, f64::max)
}

fn digest(bytes: &[u8]) -> String {
    format!("{:x}", Sha256::digest(bytes))
}

/// What a paired result says about its candidate and its original.
struct EvidenceIdentity<'a> {
    case_id: &'a str,
    implementation: &'a str,
    shaders: &'a str,
    table: &'a str,
    oracle: &'a str,
    oracle_output: &'a [u8],
}

fn evidence(ctx: &GpuContext, deviations: &Deviations) -> GpuCalculationEvidence {
    paired_evidence(
        ctx,
        deviations,
        &EvidenceIdentity {
            case_id: "TURBULENT-X-743",
            implementation: "ForwardTimeLoopDriver Standard StageLocalLatitude",
            shaders: concat!(
                include_str!("../../shaders/advection_predictor_query.wgsl"),
                include_str!("../../shaders/above_layer_height.wgsl"),
                include_str!("../../shaders/advection_corrector.wgsl")
            ),
            table: TABLE,
            oracle: ORACLE,
            oracle_output: ORACLE_OUTPUT,
        },
    )
}

/// Deviations in multiples of the bound of each row, so the tolerance is one and the oracle zero.
fn paired_evidence(
    ctx: &GpuContext,
    deviations: &Deviations,
    identity: &EvidenceIdentity<'_>,
) -> GpuCalculationEvidence {
    let revision = std::process::Command::new("git")
        .args(["rev-parse", "HEAD"])
        .output()
        .expect("candidate revision");
    let shaders = identity.shaders.replace("\r\n", "\n");
    let oracle: serde_json::Value = serde_json::from_str(identity.oracle).unwrap();
    let text = |value: &serde_json::Value| value.as_str().expect("oracle identity").to_owned();
    let values: Vec<f64> = deviations.iter().flatten().flatten().copied().collect();
    GpuCalculationEvidence {
        schema: GpuEvidenceSchema::default(),
        case_id: identity.case_id.into(),
        candidate: GpuCandidateEvidence {
            implementation_id: identity.implementation.into(),
            revision: String::from_utf8(revision.stdout).unwrap().trim().into(),
            shader_sha256: digest(shaders.as_bytes()),
            input_sha256: digest(identity.table.as_bytes()),
        },
        execution: GpuExecutionEvidence {
            status: GpuExecutionStatus::Passed,
            calculation_path: GpuCalculationPath::WgslDevice,
            adapter: Some(GpuAdapterEvidence::from_context(ctx)),
            failure: None,
            skip_reason: None,
        },
        oracle: Some(PinnedOracleEvidence {
            implementation_id: "FLEXPART 11.2 advance, largest deviation in units of the bound"
                .into(),
            revision: text(&oracle["view"]["reference"]["pinned_commit"]),
            executable_sha256: text(&oracle["driver_executable_sha256"][0]),
            output_sha256: digest(identity.oracle_output),
        }),
        comparison: compare_finite_values(
            &vec![0.0; values.len()],
            &values,
            ComparisonPolicy::new(1.0, 0.0).unwrap(),
        )
        .unwrap(),
    }
}

/// Mean and turbulent part together, at the latitude of the start, and the correction at the
/// latitude of the end, against the positions of the original after both stages.
#[test]
fn test_turbulent_x_scaling_matches_original_rows() {
    let ctx = Arc::new(pollster::block_on(GpuContext::new()).expect("required WGSL adapter"));
    let table = Table::read();
    let geometry = RegionalXGeometry::from_grid(&table.grid()).unwrap();
    assert_eq!(f64::from(geometry.dxconst), table.dxconst);
    let stage_local = (
        ForwardXDisplacementScaling::StageLocalLatitude,
        table.stage_local_scale(),
    );
    let groups = table.groups();
    assert_eq!(groups.len(), 4);
    let mut all = Deviations::new();
    for rows in &groups {
        let observed = run_rows(&ctx, &table, rows, stage_local, None);
        all.extend(judge(rows, &observed).unwrap());
    }
    // 189 rows inside the grid and 4 that nearly leave it. The other 4 stop, as the original.
    assert_eq!(all.len(), 193);
    let evidence = evidence(&ctx, &all);
    println!(
        "TURBULENT-X-743 largest deviation in multiples of the bound: first stage x {:.3} y {:.3}, \
         final x {:.3} y {:.3}",
        largest(&all, 0, 0),
        largest(&all, 0, 1),
        largest(&all, 1, 0),
        largest(&all, 1, 1)
    );
    println!(
        "TURBULENT-X-743 evidence {}",
        serde_json::to_string(&evidence).unwrap()
    );
    evidence.require_paired_pass().unwrap();

    // Wrong rules on the device, with a wind that changes in both components.
    let rows = groups
        .iter()
        .find(|rows| rows[0].analyses_m_s[1] == [32.0, 16.0])
        .expect("rows with a correction");
    let fixed = VelocityToGridScale {
        x_grid_per_meter: (table.dxconst / 50.0_f64.to_radians().cos()) as f32,
        ..table.stage_local_scale()
    };
    let fixed = (ForwardXDisplacementScaling::FixedRunScale, fixed);
    let observed = run_rows(&ctx, &table, rows, fixed, None);
    let wrong = judge(rows, &observed).unwrap();
    println!(
        "TURBULENT-X-743 control fixed scale: first stage {:.0}, final {:.0} times the bound",
        largest(&wrong, 0, 0),
        largest(&wrong, 1, 0)
    );
    assert!(wrong.iter().all(|row| row[0][0] > REJECTION));
    assert!(largest(&wrong, 0, 1) <= 1.0 && largest(&wrong, 1, 1) <= 1.0);

    let fault = Some(PredictorStateFault::SubstituteStartLatitude);
    let observed = run_rows(&ctx, &table, rows, stage_local, fault);
    let wrong = judge(rows, &observed).unwrap();
    println!(
        "TURBULENT-X-743 control correction at the start latitude: first stage {:.3}, final {:.0} \
         times the bound",
        largest(&wrong, 0, 0),
        largest(&wrong, 1, 0)
    );
    assert!(largest(&wrong, 0, 0) <= 1.0 && largest(&wrong, 1, 0) > REJECTION);
}

/// Everything that the transport of one step reads and writes.
struct Step {
    queries: Vec<ResidentQueryLane>,
    winds: Vec<f32>,
    state: Vec<u32>,
    corrected: Vec<Particle>,
    after: Vec<Particle>,
}

/// What a standard run gets before each step after the first.
#[derive(Clone, Copy)]
struct Forcing<'a> {
    /// The heights after the same step of this run, without the vertical turbulence.
    heights: &'a [Step],
    zero_pair: bool,
}

const PARTICLES: usize = 96;
const STEPS: usize = 4;

/// All steps of one run in a wind that varies in space and time. Without `forcing`: no turbulence.
fn run_steps(
    ctx: &Arc<GpuContext>,
    table: &Table,
    weather: &Weather,
    forcing: Option<Forcing>,
) -> Vec<Step> {
    let mode = match forcing {
        Some(_) => ForwardTimeLoopMode::Standard,
        None => ForwardTimeLoopMode::DeterministicAdvectionOnly,
    };
    let scaling = (
        ForwardXDisplacementScaling::StageLocalLatitude,
        table.stage_local_scale(),
    );
    let release = "LON_MIN=2,LON_MAX=5,LAT_MIN=-30,LAT_MAX=70,Z1=50,Z2=900";
    let grid = table.grid();
    let mut driver = driver_on(ctx, &grid, mode, scaling, release, PARTICLES, STEPS as i64);
    let mut slot = CanonicalMeteorologySlot::default();
    let canonical = weather.adopt(&driver, &mut slot);
    let mut steps = Vec::<Step>::new();
    for step in 0..STEPS {
        if let (Some(forcing), Some(previous)) = (forcing, step.checked_sub(1)) {
            let mut particles = steps[previous].after.clone();
            for (particle, reference) in particles.iter_mut().zip(&forcing.heights[previous].after)
            {
                assert_eq!(particle.logical_identity(), reference.logical_identity());
                particle.pos_z = reference.pos_z;
                if forcing.zero_pair {
                    particle.turb_u = 0.0;
                    particle.turb_v = 0.0;
                }
            }
            driver.test_prescribe_particles(&particles);
        }
        weather.step(&mut driver, &canonical, mode).unwrap();
        let trace = driver.test_operator_trace();
        let turbulent = trace.iter().any(|name| name.ends_with("langevin"));
        assert_eq!(turbulent, forcing.is_some());
        let (after, _, _, winds, queries) = pollster::block_on(driver.test_advection_state());
        assert!(after.iter().all(Particle::is_active));
        steps.push(Step {
            queries,
            winds,
            state: pollster::block_on(driver.test_predictor_state()),
            corrected: pollster::block_on(driver.test_corrected_advection()),
            after,
        });
    }
    weather.step(&mut driver, &canonical, mode).unwrap();
    pollster::block_on(driver.finalize()).unwrap();
    steps
}

fn bytes<T: bytemuck::Pod>(values: &[T]) -> &[u8] {
    bytemuck::cast_slice(values)
}

fn horizontal_bits(particles: &[Particle]) -> Vec<([i32; 2], [u32; 2])> {
    let bits = |p: &Particle| ([p.cell_x, p.cell_y], [p.pos_x, p.pos_y].map(f32::to_bits));
    particles.iter().map(bits).collect()
}

/// `particles` without the words that only the turbulence owns.
fn without_turbulence(
    particles: &[Particle],
    reference: &[Particle],
    height: bool,
) -> Vec<Particle> {
    let mut particles = particles.to_vec();
    for (particle, reference) in particles.iter_mut().zip(reference) {
        particle.turb_u = reference.turb_u;
        particle.turb_v = reference.turb_v;
        particle.turb_w = reference.turb_w;
        particle.cbt = reference.cbt;
        if height {
            particle.pos_z = reference.pos_z;
        }
    }
    particles
}

/// Zero forcing: the horizontal pair is zero at the start of every step, and the height is the one of
/// the deterministic run. The kernels cannot give this themselves, because every sigma of the
/// original has a floor of 0.01 m/s. They still run in every step, after the transport.
#[test]
fn test_turbulent_x_scaling_without_forcing_equals_deterministic_transport() {
    let ctx = Arc::new(pollster::block_on(GpuContext::new()).expect("required WGSL adapter"));
    let table = Table::read();
    let weather = Weather::new(&table.grid(), -0.5, |analysis, level, i, j| {
        let (time, level) = (analysis as f32, level as f32);
        let (i, j) = ((i % 5) as f32, (j % 7) as f32);
        [
            6.0 + 0.7 * i + 0.4 * j - 1.5 * level + 3.0 * time,
            -4.0 + 0.5 * i - 0.6 * j + 1.25 * level + 5.0 * time,
        ]
    });
    let deterministic = run_steps(&ctx, &table, &weather, None);
    let forcing = Forcing {
        heights: &deterministic,
        zero_pair: true,
    };
    let standard = run_steps(&ctx, &table, &weather, Some(forcing));
    let (mut height_m, mut velocity_m_s) = (0.0_f32, 0.0_f32);
    for (step, (expected, found)) in deterministic.iter().zip(&standard).enumerate() {
        let label = format!("step {step}");
        for particle in &found.corrected {
            assert_eq!([particle.turb_u, particle.turb_v].map(f32::to_bits), [0; 2]);
        }
        assert_eq!(
            horizontal_bits(&found.after),
            horizontal_bits(&expected.after),
            "{label}: X or Y"
        );
        // Both queries with the predicted height, the winds, and the operands of both stages.
        assert!(bytes(&found.queries) == bytes(&expected.queries), "{label}");
        assert!(bytes(&found.winds) == bytes(&expected.winds), "{label}");
        assert_eq!(found.state, expected.state, "{label}: predictor state");
        // All words after the transport, Z included, and after the step without Z.
        for (found, expected, height) in [
            (&found.corrected, &expected.corrected, false),
            (&found.after, &expected.after, true),
        ] {
            let found = without_turbulence(found, expected, height);
            assert!(bytes(&found) == bytes(expected), "{label}: another word");
        }
        for (found, expected) in found.after.iter().zip(&expected.after) {
            height_m = height_m.max((found.pos_z - expected.pos_z).abs());
            velocity_m_s = velocity_m_s.max(found.turb_u.abs().max(found.turb_v.abs()));
        }
    }
    // The run is no trivial one: the kernels changed Z and the pair of the next step.
    assert!(height_m > 0.0 && velocity_m_s > 0.0);
    let forced = Forcing {
        zero_pair: false,
        ..forcing
    };
    let forced = run_steps(&ctx, &table, &weather, Some(forced));
    let equal = |step: usize| {
        horizontal_bits(&forced[step].after) == horizontal_bits(&deterministic[step].after)
    };
    // A release has no velocity yet (#682), so the first step has no turbulent displacement.
    assert!(equal(0) && !equal(1), "the turbulent pair has no effect");
    println!(
        "TURBULENT-X-743 zero forcing: {PARTICLES} particles, {STEPS} steps, equal X and Y; the \
         kernels changed Z by up to {height_m} m in a step and left velocities up to {velocity_m_s} m/s; {}",
        json!(GpuAdapterEvidence::from_context(&ctx))
    );
}

/// A grid that is periodic or reaches a pole never gets to a step of any run.
///
/// The grid contract refuses a node on a pole, and the preparation of the weather refuses the other
/// grids before its first dispatch. The check of the scaling itself, which `run_timestep` repeats in
/// both modes, therefore cannot see such a grid and is tested without a driver.
#[test]
fn test_turbulent_x_scaling_refuses_periodic_and_polar_grids() {
    let ctx = pollster::block_on(GpuContext::new()).expect("required WGSL adapter");
    let (contract, preparation) = ("InvalidHorizontalGrid", "global/polar geometry");
    let periodic = Some("non-periodic regional grid");
    let pole = Some("strictly inside the poles");
    // First latitude, or a full circle of longitude. The last two only have a cell edge on the pole.
    for (south_deg, full_circle, first_refusal, scaling_refusal) in [
        (50.0, true, preparation, periodic),
        (-90.0, false, contract, pole),
        (89.25, false, contract, pole),
        (-89.875, false, preparation, None),
        (89.125, false, preparation, None),
    ] {
        let mut grid = canonical_grid();
        grid.ylat0_deg = south_deg;
        if full_circle {
            (grid.xlon0_deg, grid.dx_deg) = (-180.0, 45.0);
        }
        let snapshot = snapshot_on(&grid, START_SECONDS, |_, _, _| [1.0, 0.5]);
        let motion = native_motion(&snapshot, "#743 grid without a regional X scale");
        let refused = match reconstruct_vertical_geometry_with_motion(&snapshot, &motion) {
            Err(error) => format!("{error:?}"),
            Ok(runtime) => {
                let view = runtime.runtime_view().unwrap();
                let source = SharedHeightSource::upload(&ctx, &snapshot, view);
                format!("{:?}", source.err())
            }
        };
        assert!(refused.contains(first_refusal), "{grid:?}: {refused}");
        let scale = RegionalXGeometry::from_grid(&grid).map_err(|error| error.to_string());
        match scaling_refusal {
            Some(reason) => assert!(scale.unwrap_err().contains(reason), "{grid:?}"),
            None => assert!(scale.is_ok(), "{grid:?}"),
        }
    }
}

/// Particle coordinates of another grid end the step before anything is encoded.
#[test]
fn test_turbulent_x_scaling_refuses_shifted_grids_before_dispatch() {
    let ctx = Arc::new(pollster::block_on(GpuContext::new()).expect("required WGSL adapter"));
    let weather = Weather::new(&canonical_grid(), 0.0, |_, _, _, _| [1.0, 0.5]);
    let mode = ForwardTimeLoopMode::Standard;
    for [shift_x, shift_y] in [[0.25, 0.0], [0.0, 0.25]] {
        let mut grid = canonical_grid();
        grid.xlon0_deg += shift_x;
        grid.ylat0_deg += shift_y;
        let release = "LON=7,LAT=50.5,Z1=100,Z2=100";
        let scaling = (
            ForwardXDisplacementScaling::StageLocalLatitude,
            VelocityToGridScale::IDENTITY,
        );
        let mut driver = driver_on(&ctx, &grid, mode, scaling, release, 4, 1);
        let before = pollster::block_on(driver.test_raw_particles());
        let mut slot = CanonicalMeteorologySlot::default();
        let canonical = weather.adopt(&driver, &mut slot);
        let error = weather
            .step(&mut driver, &canonical, mode)
            .expect_err("a shifted grid was accepted");
        assert!(
            matches!(
                error,
                TimeLoopError::CanonicalMeteorology(MeteorologyCompositionError::Incompatible(_))
            ) && error.to_string().contains("coordinate grids differ"),
            "{error}"
        );
        assert!(driver.test_operator_trace().is_empty());
        assert!(driver.test_transport_scratch().is_none());
        assert!(driver.test_turbulence_sampling().is_none());
        assert_eq!(driver.current_time_seconds(), START_SECONDS);
        let after = pollster::block_on(driver.test_raw_particles());
        assert_eq!(bytes(&after), bytes(&before));
    }
}

/// The legacy diagnostic step has one X scale, so a driver with stage-local scaling refuses it.
#[test]
fn test_turbulent_x_scaling_has_no_legacy_diagnostic_step() {
    let ctx = Arc::new(pollster::block_on(GpuContext::new()).expect("required WGSL adapter"));
    let grid = canonical_grid();
    let weather = Weather::new(&grid, 0.0, |_, _, _, _| [1.0, 0.5]);
    let mode = ForwardTimeLoopMode::Standard;
    let release = "LON=6.8,LAT=50.25,Z1=100,Z2=100";
    for (scaling, accepted) in [
        (ForwardXDisplacementScaling::FixedRunScale, true),
        (ForwardXDisplacementScaling::StageLocalLatitude, false),
    ] {
        let scaling = (scaling, VelocityToGridScale::IDENTITY);
        let mut driver = driver_on(&ctx, &grid, mode, scaling, release, 4, 1);
        let mut slot = CanonicalMeteorologySlot::default();
        let canonical = weather.adopt(&driver, &mut slot);
        let met = MetTimeBracket {
            canonical: None,
            ..weather.with_host_fields(&canonical)
        };
        let result = pollster::block_on(
            driver.run_legacy_diagnostic_timestep(&met, &ForwardStepForcing::default()),
        );
        match result {
            Ok(_) => assert!(accepted),
            Err(error) => assert!(
                !accepted && error.to_string().contains("the fixed X scale"),
                "{error}"
            ),
        }
        assert_eq!(driver.test_operator_trace().is_empty(), !accepted);
    }
}

#[path = "wind_frame_tests.rs"]
mod wind_frame_tests;
