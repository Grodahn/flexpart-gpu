//! Model top of the vertical turbulence (#644). Required adapter.
//!
//! The first three tests run the pass alone on declared heights. The others run both production
//! drivers with a mixing height at the model top, so that the turbulence itself carries particles
//! across it. The expected values are the `advance` rows of the unmodified 11.2 routine (#62). Those
//! have the same height vector and the same `nxmax`, but the mean wind moves their particle.
use super::super::mass_ledger_scale_tests::alive;
use super::*;
use crate::gpu::advection_resident::{
    ResidentAdvectionKernels, ResidentTransportStatus, PREDICTOR_STATE_REGIONS,
};
use crate::gpu::meteorology::transport_boundary::original_top_margin_m;
use crate::gpu::retirement_records::RetirementRecords;
use crate::gpu::turbulence_top::TurbulenceTopKernel;
use crate::gpu::{
    compare_finite_values, download_buffer_typed, ComparisonPolicy, GpuCalculationEvidence,
    GpuCalculationPath, GpuCandidateEvidence, GpuEvidenceSchema, GpuExecutionEvidence,
    GpuExecutionStatus, PinnedOracleEvidence,
};
use crate::particles::{Particle, ParticleInit, FLAG_ACTIVE};
use crate::validation::mass_ledger::MASS_LEDGER_RELATIVE_TOLERANCE;
use model_top_rows::ModelTopRow;
use wgpu::util::DeviceExt;

#[path = "../../../tests/support/model_top_rows.rs"]
mod model_top_rows;

/// Three workgroups, the last one partly beyond the active prefix.
const CAPACITY: usize = 133;
const ACTIVE: usize = 130;
/// Uppermost level of the synthetic grid of the original rows, `nxmax` = 2.
const HEIGHTS_M: [f32; 4] = [0.0, 10.0, 100.0, 9_521.843_75];
const TOP_M: f32 = HEIGHTS_M[3];
const READY: u32 = 2;
const FATAL_WORD: usize = 6 * (CAPACITY + 1);

struct Case {
    margin_m: f32,
    stop_route: bool,
    target_status: u32,
    heights_m: [f32; 4],
}

impl Case {
    fn original(stop_route: bool) -> Self {
        Self {
            margin_m: original_top_margin_m(2).unwrap(),
            stop_route,
            target_status: READY,
            heights_m: HEIGHTS_M,
        }
    }
}

struct Buffers {
    particles: wgpu::Buffer,
    status: wgpu::Buffer,
    stops: wgpu::Buffer,
    heights: wgpu::Buffer,
    target_status: wgpu::Buffer,
    params: wgpu::Buffer,
}

fn context() -> GpuContext {
    pollster::block_on(GpuContext::new()).expect("required WGSL adapter")
}

fn storage<T: bytemuck::Pod>(ctx: &GpuContext, contents: &[T]) -> wgpu::Buffer {
    ctx.device
        .create_buffer_init(&wgpu::util::BufferInitDescriptor {
            label: Some("#644 kernel input"),
            contents: bytemuck::cast_slice(contents),
            usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_SRC,
        })
}

impl Buffers {
    fn new(ctx: &GpuContext, case: &Case, particles: &[Particle]) -> Self {
        assert_eq!(particles.len(), CAPACITY);
        let one = 1.0_f32.to_bits();
        // The control words of `ResidentAdvectionStep`, here without motion.
        let words = [
            CAPACITY as u32,
            ACTIVE as u32,
            2,
            2,
            one,
            0,
            0,
            case.heights_m.len() as u32,
            case.margin_m.to_bits(),
            u32::from(case.stop_route),
            0,
            0,
            0,
            0,
            0,
            0,
            0,
            RetirementRecords::tag(6).unwrap(),
            0,
            0,
        ];
        let status_words = ResidentTransportStatus::words(CAPACITY as u64);
        Self {
            particles: storage(ctx, particles),
            status: storage(ctx, &vec![0_u32; usize::try_from(status_words).unwrap()]),
            stops: storage(ctx, &[0_u32; CAPACITY]),
            heights: storage(ctx, &case.heights_m),
            target_status: storage(ctx, &[case.target_status]),
            params: ctx
                .device
                .create_buffer_init(&wgpu::util::BufferInitDescriptor {
                    label: Some("#644 control words"),
                    contents: bytemuck::cast_slice(&words),
                    usage: wgpu::BufferUsages::UNIFORM,
                }),
        }
    }

    fn read(&self, ctx: &GpuContext) -> (Vec<Particle>, Vec<u32>, bool) {
        let words = |buffer, count| {
            pollster::block_on(download_buffer_typed::<u32>(ctx, buffer, count, "#644")).unwrap()
        };
        let particles = pollster::block_on(download_buffer_typed::<Particle>(
            ctx,
            &self.particles,
            CAPACITY,
            "#644",
        ));
        let fatal = words(&self.status, FATAL_WORD + 1)[FATAL_WORD] != 0;
        (particles.unwrap(), words(&self.stops, CAPACITY), fatal)
    }
}

fn submit(ctx: &GpuContext, record: impl FnOnce(&mut wgpu::CommandEncoder)) {
    let mut encoder = ctx
        .device
        .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
    record(&mut encoder);
    ctx.submit(encoder.finish()).unwrap();
}

fn run(ctx: &GpuContext, case: &Case, input: &[Particle]) -> (Vec<Particle>, Vec<u32>, bool) {
    let buffers = Buffers::new(ctx, case, input);
    let kernel = TurbulenceTopKernel::new(ctx);
    submit(ctx, |encoder| {
        kernel.test_pass().encode(
            ctx,
            &[
                &buffers.particles,
                &buffers.status,
                &buffers.stops,
                &buffers.heights,
                &buffers.target_status,
                &buffers.params,
            ],
            ACTIVE as u32,
            encoder,
        );
    });
    buffers.read(ctx)
}

/// Particles at the given heights, one after the other. Every 13th one is not live.
fn population(heights_m: &[f32]) -> Vec<Particle> {
    (0..CAPACITY)
        .map(|lane| {
            let mut particle = Particle::new(&ParticleInit {
                cell_x: 0,
                cell_y: 0,
                pos_x: 0.25,
                pos_y: 0.0,
                pos_z: heights_m[lane % heights_m.len()],
                mass: [1.0, 2.0, 3.0, 4.0],
                release_point: 0,
                class: 0,
                time: 0,
            });
            particle.turb_w = 0.5;
            particle.cbt = -1;
            if lane % 13 == 12 {
                particle.flags &= !FLAG_ACTIVE;
            }
            particle
        })
        .collect()
}

fn sha256_hex(bytes: &[u8]) -> String {
    format!("{:x}", Sha256::digest(bytes))
}

/// Both routes of the original on every side of the top, for live, retired and unused lanes.
#[test]
fn test_turbulence_top_places_forward_and_stops_backward_with_settling() {
    let ctx = context();
    let [forward, backward] = ["model-top", "model-top-backward-settling"].map(ModelTopRow::read);
    assert!(!forward.stopped && backward.stopped);
    // The candidate state is binary32.
    let [placed_m, beyond_m] = [forward.height_m as f32, backward.height_m as f32];
    let input = population(&[
        TOP_M - 1.0,
        TOP_M.next_down(),
        TOP_M,
        TOP_M.next_up(),
        beyond_m,
    ]);
    let mut heights = Vec::new();
    let mut stopped = Vec::new();
    for stop_route in [false, true] {
        let (found, stops, fatal) = run(&ctx, &Case::original(stop_route), &input);
        assert!(!fatal);
        for lane in 0..CAPACITY {
            let label = format!("stop route {stop_route} lane {lane}");
            let mut expected = input[lane];
            let live = lane < ACTIVE && expected.flags & FLAG_ACTIVE != 0;
            let reached = live && expected.pos_z >= TOP_M;
            if reached && stop_route {
                expected.flags &= !FLAG_ACTIVE;
            } else if reached {
                expected.pos_z = placed_m;
            }
            let record = if reached && stop_route {
                RetirementRecords::tag(6).unwrap() | 2
            } else {
                0
            };
            assert_eq!(stops[lane], record, "{label}");
            assert_eq!(
                bytemuck::bytes_of(&found[lane]),
                bytemuck::bytes_of(&expected),
                "{label}"
            );
        }
        // Lane 4 holds the height that the backward original left beyond the top.
        heights.push(f64::from(found[4].pos_z));
        stopped.push(f64::from(u8::from(found[4].flags & FLAG_ACTIVE == 0)));
    }
    let rows = [&forward, &backward];
    let original_heights = rows.map(|row| f64::from(row.height_m as f32));
    let original_stops = rows.map(|row| f64::from(u8::from(row.stopped)));
    for (quantity, original, candidate) in [
        ("height", original_heights, heights),
        ("nstop", original_stops, stopped),
    ] {
        let evidence = evidence(&ctx, quantity, &original, &candidate, &input);
        evidence.require_paired_pass().unwrap();
        println!(
            "TURBULENCE-TOP-644: {}",
            serde_json::to_string(&evidence).unwrap()
        );
    }
}

fn evidence(
    ctx: &GpuContext,
    quantity: &str,
    original: &[f64],
    candidate: &[f64],
    input: &[Particle],
) -> GpuCalculationEvidence {
    let revision = std::process::Command::new("git")
        .args(["rev-parse", "HEAD"])
        .output()
        .expect("candidate revision");
    let source = include_str!("../../shaders/turbulence_model_top.wgsl").replace("\r\n", "\n");
    GpuCalculationEvidence {
        schema: GpuEvidenceSchema::default(),
        case_id: format!("TURBULENCE-TOP-644-{quantity}"),
        candidate: GpuCandidateEvidence {
            implementation_id: "turbulence_model_top".into(),
            revision: String::from_utf8(revision.stdout).unwrap().trim().into(),
            shader_sha256: sha256_hex(source.as_bytes()),
            input_sha256: sha256_hex(bytemuck::cast_slice(input)),
        },
        execution: GpuExecutionEvidence {
            status: GpuExecutionStatus::Passed,
            calculation_path: GpuCalculationPath::WgslDevice,
            adapter: Some(GpuAdapterEvidence::from_context(ctx)),
            failure: None,
            skip_reason: None,
        },
        oracle: Some(PinnedOracleEvidence {
            implementation_id: "FLEXPART 11.2 advance".into(),
            revision: ModelTopRow::REVISION.into(),
            executable_sha256: ModelTopRow::executable_sha256(),
            output_sha256: ModelTopRow::output_sha256(),
        }),
        // Exact: the placement is one stored word.
        comparison: compare_finite_values(
            original,
            candidate,
            ComparisonPolicy::new(0.0, 0.0).unwrap(),
        )
        .unwrap(),
    }
}

/// The corrector and this pass place a particle at the same height for any control word. The
/// second margin occurs in no run and shows that neither pass owns a constant.
#[test]
fn test_turbulence_top_reads_the_margin_of_the_advection() {
    let ctx = context();
    let advection = ResidentAdvectionKernels::new(&ctx).unwrap();
    let [_, corrector] = advection.test_position_passes();
    let kernel = TurbulenceTopKernel::new(&ctx);
    let input = population(&[TOP_M + 50.0]);
    for margin_m in [original_top_margin_m(2).unwrap(), 1.0] {
        let case = Case {
            margin_m,
            ..Case::original(false)
        };
        let buffers = Buffers::new(&ctx, &case, &input);
        let corrected = storage(&ctx, &input);
        let winds = storage(&ctx, &vec![0.0_f32; 6 * CAPACITY]);
        let regions = usize::try_from(PREDICTOR_STATE_REGIONS).unwrap();
        let mut state = vec![0_u32; regions * CAPACITY];
        state[..CAPACITY].fill((TOP_M + 50.0).to_bits());
        let state = storage(&ctx, &state);
        submit(&ctx, |encoder| {
            corrector.encode(
                &ctx,
                &[
                    &corrected,
                    &winds,
                    &buffers.status,
                    &buffers.heights,
                    &buffers.target_status,
                    &state,
                    &buffers.stops,
                    &buffers.params,
                ],
                CAPACITY as u32,
                encoder,
            );
            kernel.test_pass().encode(
                &ctx,
                &[
                    &buffers.particles,
                    &buffers.status,
                    &buffers.stops,
                    &buffers.heights,
                    &buffers.target_status,
                    &buffers.params,
                ],
                ACTIVE as u32,
                encoder,
            );
        });
        let (found, _, fatal) = buffers.read(&ctx);
        assert!(!fatal);
        let corrected = pollster::block_on(download_buffer_typed::<Particle>(
            &ctx, &corrected, CAPACITY, "#644",
        ))
        .unwrap();
        for lane in (0..ACTIVE).filter(|lane| lane % 13 != 12) {
            assert_eq!(found[lane].pos_z.to_bits(), (TOP_M - margin_m).to_bits());
            assert_eq!(found[lane].pos_z.to_bits(), corrected[lane].pos_z.to_bits());
        }
    }
}

/// A height or a top that is not usable raises the fatal word and changes no particle.
#[test]
fn test_turbulence_top_invalid_state_is_fatal() {
    let ctx = context();
    let valid = population(&[TOP_M - 1.0]);
    let mut invalid = valid.clone();
    invalid[100].pos_z = f32::NAN;
    let mut unused = valid.clone();
    unused[12].pos_z = f32::NAN;
    unused[ACTIVE].pos_z = f32::INFINITY;
    let mut infinite_top = HEIGHTS_M;
    infinite_top[3] = f32::INFINITY;
    let original = || Case::original(false);
    let cases = [
        ("valid", original(), &valid, false),
        ("retired and unused lanes", original(), &unused, false),
        ("height", original(), &invalid, true),
        (
            "target not ready",
            Case {
                target_status: 1,
                ..original()
            },
            &valid,
            true,
        ),
        (
            "infinite top",
            Case {
                heights_m: infinite_top,
                ..original()
            },
            &valid,
            true,
        ),
        (
            "margin of the complete height",
            Case {
                margin_m: TOP_M,
                ..original()
            },
            &valid,
            true,
        ),
    ];
    for (label, case, input, expected) in cases {
        let (found, stops, fatal) = run(&ctx, &case, input);
        assert_eq!(fatal, expected, "{label}");
        assert!(stops.iter().all(|stop| *stop == 0), "{label}");
        assert_eq!(
            bytemuck::cast_slice::<_, u8>(&found),
            bytemuck::cast_slice::<_, u8>(input),
            "{label}"
        );
    }
}

/// Neutral, and strong enough that one step reaches the top from some metres below it.
const FRICTION_VELOCITY_M_S: f32 = 2.0;
/// Height of every release, as in the original rows.
const START_BELOW_TOP_M: f32 = 5.0;
const STEP_SECONDS: i64 = 600;

/// Meteorology of the original rows without wind, and a prescribed mixing height.
struct Problem {
    grid: GridDomain,
    snapshots: [Snapshot; 2],
    runtimes: [VerticalTransformResult; 2],
    wind: crate::wind::WindField3D,
    surface: SurfaceFields,
    direction: i64,
}

impl Problem {
    fn new(direction: i64, mixing_height_m: f32) -> Self {
        let snapshots = sources(0, direction);
        let runtimes = snapshots.each_ref().map(|s| runtime(s, "#644 zero omega"));
        let levels = ndarray::Array1::from_vec(vec![0.0, 1.0, 2.0]);
        let wind_grid = WindFieldGrid::new(2, 2, 3, 3, 3, 1.0, 1.0, 0.0, 0.0, levels);
        let mut surface = SurfaceFields::zeros(2, 2);
        surface.surface_pressure_pa.fill(101_325.0);
        surface.temperature_2m_k.fill(280.0);
        surface.dewpoint_2m_k.fill(275.0);
        surface.friction_velocity_ms.fill(FRICTION_VELOCITY_M_S);
        surface.mixing_height_m.fill(mixing_height_m);
        Self {
            grid: GridDomain {
                xlon0: 0.0,
                ylat0: 0.0,
                dx: 1.0,
                dy: 1.0,
                nx: 2,
                ny: 2,
            },
            snapshots,
            runtimes,
            wind: uniform_wind_field(&wind_grid, 0.0, 0.0, 0.0),
            surface,
            direction,
        }
    }

    fn bracket<'a>(&'a self, ctx: &GpuContext) -> CanonicalMeteorologyBracket<'a> {
        let order = if self.direction == 1 { [0, 1] } else { [1, 0] };
        bracket_with_initial(
            ctx,
            order.map(|i| &self.snapshots[i]),
            order.map(|i| &self.runtimes[i]),
            usize::from(self.direction == -1),
        )
    }

    fn times<'a>(
        &'a self,
        owners: &'a crate::simulation::CanonicalMeteorologyResources<'a>,
    ) -> MetTimeBracket<'a> {
        MetTimeBracket {
            canonical: Some(owners),
            wind_t0: &self.wind,
            wind_t1: &self.wind,
            surface_t0: &self.surface,
            surface_t1: &self.surface,
            time_t0_seconds: START_SECONDS + (3600 * self.direction).min(0),
            time_t1_seconds: START_SECONDS + (3600 * self.direction).max(0),
        }
    }
}

/// No horizontal motion: every particle stays in the domain.
fn fixed_columns() -> crate::physics::VelocityToGridScale {
    crate::physics::VelocityToGridScale {
        x_grid_per_meter: 0.0,
        y_grid_per_meter: 0.0,
        ..crate::physics::VelocityToGridScale::IDENTITY
    }
}

/// The original limits h to 4500 m. The option lets h reach the top of the synthetic grid.
fn deep_layers() -> crate::pbl::PblComputationOptions {
    crate::pbl::PblComputationOptions {
        hmix_max_m: 20_000.0,
        ..Default::default()
    }
}

/// Assign zero wind on the device. The third entry of the row is the direction.
fn calm(
    ctx: &GpuContext,
    owners: &crate::simulation::CanonicalMeteorologyResources<'_>,
    direction: i64,
) {
    let row = json!([0, 0, direction, 0, 0, 0.0, 0.0, 0.0, 0.0]);
    controlled_shared_winds(ctx, owners, row.as_array().unwrap());
}

fn placed_m() -> f32 {
    let row = ModelTopRow::read("model-top");
    assert!(!row.stopped);
    row.height_m as f32
}

fn forward_run(mixing_height_m: f32) -> Vec<Vec<Particle>> {
    let steps = 4;
    let problem = Problem::new(1, mixing_height_m);
    let height = f64::from(TOP_M - START_BELOW_TOP_M);
    let releases = [LegacyReleaseConfig {
        name: "s644".into(),
        start_time: timestamp(0),
        end_time: timestamp(0),
        lon: 0.25,
        lat: 0.0,
        z_min: height,
        z_max: height,
        mass_kg: 1.0,
        particle_count: ACTIVE as u64,
        species_masses_kg: None,
        raw: BTreeMap::new(),
    }];
    let config = ForwardTimeLoopConfig {
        transport_settling: Some(gas_settling(1)),
        start_timestamp: timestamp(0),
        end_timestamp: timestamp(steps * STEP_SECONDS),
        timestep_seconds: STEP_SECONDS,
        velocity_to_grid_scale: fixed_columns(),
        pbl_options: deep_layers(),
        sync_particle_store_each_step: false,
        collect_deposition_probabilities_each_step: false,
        ..Default::default()
    };
    let mut driver = pollster::block_on(ForwardTimeLoopDriver::new_legacy_test_sources(
        config,
        &releases,
        problem.grid.clone(),
        CAPACITY,
    ))
    .expect("required forward WGSL adapter");
    let mut slot = CanonicalMeteorologySlot::default();
    let source = problem.bracket(driver.meteorology_context());
    let prepared = driver
        .prepare_canonical_meteorology(source, &mut slot)
        .unwrap();
    let owners = Arc::clone(prepared.resources());
    calm(prepared.context(), &owners, 1);
    drop(prepared);
    let met = problem.times(&owners);
    let forcing = ForwardStepForcing::default();
    let states = (0..steps)
        .map(|_| {
            pollster::block_on(driver.run_timestep(&met, &forcing)).unwrap();
            let trace = driver.test_operator_trace();
            let at = |name: &str| trace.iter().position(|operator| *operator == name);
            let turbulence = trace.iter().position(|name| name.ends_with("langevin"));
            assert_eq!(at("turbulence-model-top"), turbulence.map(|i| i + 1));
            assert!(turbulence > at("resident-petterssen") && turbulence.is_some());
            pollster::block_on(driver.test_raw_particles())
        })
        .collect();
    // The terminal boundary audits the masses without a transport.
    pollster::block_on(driver.run_timestep(&met, &forcing)).unwrap();
    pollster::block_on(driver.finalize()).unwrap();
    println!(
        "TURBULENCE-TOP-644-FORWARD: {}",
        json!(GpuAdapterEvidence::from_context(
            driver.meteorology_context()
        ))
    );
    states
}

/// With h above the top the turbulence alone lifts particles beyond it, because it reflects at h.
#[test]
fn test_turbulence_top_forward_driver_places_below_the_top_and_conserves_mass() {
    let placed_m = placed_m();
    let mut placed = Vec::new();
    for (step, particles) in forward_run(TOP_M + 200.0).iter().enumerate() {
        let live: Vec<_> = particles.iter().filter(|p| alive(p)).collect();
        assert_eq!(live.len(), ACTIVE, "step {step}: no trajectory ends");
        let highest = live.iter().map(|p| p.pos_z).fold(0.0, f32::max);
        assert!(highest < TOP_M, "step {step}: {highest} m");
        let at_top = |p: &&&Particle| p.pos_z.to_bits() == placed_m.to_bits();
        placed.push(live.iter().filter(at_top).count());
        let mass: f64 = live.iter().map(|p| f64::from(p.mass[0])).sum();
        assert!(
            (mass - 1.0).abs() <= MASS_LEDGER_RELATIVE_TOLERANCE,
            "{mass} kg"
        );
    }
    println!("TURBULENCE-TOP-644-PLACED: {placed:?} of {ACTIVE}");
    // About half of the particles move upwards in the first step.
    assert!(placed.iter().all(|count| *count > 0 && *count < ACTIVE));
    // Control: a layer that ends below the top reflects there and needs no placement.
    let below = TOP_M - 1.0;
    for particles in forward_run(below) {
        for particle in particles.iter().filter(|p| alive(p)) {
            assert!(particle.pos_z <= below);
        }
    }
}

/// Two backward steps with deposition and decay. With one species the run has settling enabled.
fn backward_run(settling: bool) {
    let problem = Problem::new(-1, TOP_M + 200.0);
    let placed_m = placed_m();
    let mut driver =
        pollster::block_on(BackwardTimeLoopDriver::new_with_prescribed_test_receptors(
            BackwardTimeLoopConfig {
                transport_settling: Some(gas_settling(if settling { 1 } else { 2 })),
                start_timestamp: timestamp(0),
                end_timestamp: timestamp(-2 * STEP_SECONDS),
                timestep_seconds: STEP_SECONDS,
                velocity_to_grid_scale: fixed_columns(),
                pbl_options: deep_layers(),
                source_regions: vec![crate::simulation::BackwardSourceRegionConfig {
                    name: "all".into(),
                    lon_min: 0.0,
                    lon_max: 2.0,
                    lat_min: 0.0,
                    lat_max: 2.0,
                    z_min_m: 0.0,
                    z_max_m: 20_000.0,
                }],
                receptors: vec![BackwardReceptorConfig {
                    name: "s644".into(),
                    lon: 0.25,
                    lat: 0.0,
                    z_m: f64::from(TOP_M - START_BELOW_TOP_M),
                    particle_count: ACTIVE as u64,
                    mass_kg: 1.0,
                    species_masses_kg: (!settling).then(|| vec![0.5, 0.5]),
                }],
                ..Default::default()
            },
            problem.grid.clone(),
            CAPACITY,
        ))
        .expect("required backward WGSL adapter");
    let mut slot = CanonicalMeteorologySlot::default();
    let source = problem.bracket(driver.meteorology_context());
    let prepared = driver
        .prepare_canonical_meteorology(source, &mut slot)
        .unwrap();
    let owners = Arc::clone(prepared.resources());
    calm(prepared.context(), &owners, -1);
    drop(prepared);
    let met = problem.times(&owners);
    let uniform = crate::simulation::ParticleForcingField::Uniform;
    let forcing = ForwardStepForcing {
        wet_scavenging_coefficient_s_inv: vec![uniform(0.001)],
        wet_precipitating_fraction: uniform(0.5),
        ..Default::default()
    };
    driver.test_prime_releases();
    let mut before = pollster::block_on(driver.test_raw_particles());
    let mut ended = [0; 2];
    for ended in &mut ended {
        let report = pollster::block_on(driver.run_timestep(&met, &forcing)).unwrap();
        let after = pollster::block_on(driver.test_raw_particles());
        let advected = pollster::block_on(driver.test_corrected_advection());
        let stops = pollster::block_on(driver.test_stop_words());
        let mut at_top = 0;
        for lane in 0..ACTIVE {
            let [old, new] = [&before[lane], &after[lane]];
            let label = format!("settling {settling} lane {lane}: {} m", new.pos_z);
            if !alive(old) {
                // The trajectory ended in the step before.
                assert_eq!(bytemuck::bytes_of(old), bytemuck::bytes_of(new), "{label}");
                assert_eq!(stops[lane], 0, "{label}");
                continue;
            }
            // Not the wind: the advection left the particle live and below the top.
            assert!(alive(&advected[lane]) && advected[lane].pos_z < TOP_M);
            if stops[lane] == 0 {
                assert!(alive(new) && new.pos_z < TOP_M, "{label}");
                assert!(new.mass[0] < old.mass[0], "{label}");
                at_top += usize::from(new.pos_z.to_bits() == placed_m.to_bits());
            } else {
                assert_eq!(stops[lane], 2, "{label}");
                assert!(!alive(new) && new.pos_z >= TOP_M, "{label}");
                // The later physics of the same step does not reach it.
                assert_eq!(new.mass, old.mass, "{label}");
                *ended += 1;
            }
        }
        assert_eq!(at_top > 0, !settling);
        let live = after.iter().filter(|p| alive(p)).count();
        assert_eq!(report.active_particle_count, live);
        assert_eq!(report.source_collections["all"].hit_count, live);
        before = after;
    }
    println!(
        "TURBULENCE-TOP-644-BACKWARD: settling={settling} ended={ended:?} of {ACTIVE} {}",
        json!(GpuAdapterEvidence::from_context(
            driver.meteorology_context()
        ))
    );
    assert_eq!(ended[0] > 0, settling);
    assert!(ended.iter().sum::<usize>() < ACTIVE);
}

/// The original stops here (`model-top-backward-settling`) and leaves the height beyond the top.
#[test]
fn test_turbulence_top_backward_driver_with_settling_ends_the_trajectory() {
    assert!(ModelTopRow::read("model-top-backward-settling").stopped);
    backward_run(true);
}

/// Without settling a backward run places the particle as a forward run does.
#[test]
fn test_turbulence_top_backward_driver_without_settling_places_the_particle() {
    backward_run(false);
}

#[path = "pbl_exit_tests.rs"]
mod pbl_exit_tests;
