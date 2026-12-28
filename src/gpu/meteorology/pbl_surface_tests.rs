//! Canonical surface fields as the input of the PBL diagnosis (#113, package P4). Required adapter.
//!
//! The host path is the reference: equal inputs must give equal bits. All blended values are
//! dyadic numbers with few bits, so both forms of the linear blend are exact and a difference in
//! rounding cannot hide or cause a difference.

#[allow(clippy::wildcard_imports)]
use super::*;
use crate::gpu::{
    dispatch_pbl_diagnostics_gpu, download_buffer_typed,
    meteorology::pbl_surface::{CanonicalPblSurface, ValidatedPblSurface, PBL_SURFACE_FIELDS},
    PblBuffers, SurfaceFieldBuffer,
};
use crate::io::{interpolate_surface_fields_linear, TimeBoundsBehavior};
use crate::meteorology::{
    temporal::{RequestedSampleTime, TemporalError},
    ContractError, SnapshotSource,
};
use crate::pbl::{PblComputationOptions, PblState};
use crate::simulation::{CanonicalMeteorologyResources, ForwardTimeLoopMode, TimeLoopError};

const SHAPE: (usize, usize) = (8, 4);
const CELLS: usize = SHAPE.0 * SHAPE.1;
/// A power of two, so that the weights of the blend are exact.
const SPAN_SECONDS: i64 = 4096;
const TIMESTEP_SECONDS: i64 = 64;
const STEPS: usize = 4;
const PARTICLES: usize = 48;
/// Stress components and their exact magnitude, in units of 1/64 N/m2.
const STRESSES: [[f32; 3]; 5] = [
    [3.0, -4.0, 5.0],
    [-5.0, 12.0, 13.0],
    [8.0, 15.0, 17.0],
    [0.0, -7.0, 7.0],
    [6.0, 0.0, 6.0],
];

fn field_mut(snapshot: &mut Snapshot, id: FieldId) -> &mut Field {
    let found = snapshot.fields.iter_mut().find(|field| field.id == id);
    found.unwrap()
}

/// Surface values that differ in every cell, in both directions and between the two analyses.
fn surface_value(id: FieldId, cell: usize, analysis: usize) -> f32 {
    let (x, y) = ((cell % SHAPE.0) as f32, (cell / SHAPE.0) as f32);
    let (index, later) = (cell as f32, analysis as f32);
    let [east, north, _] = STRESSES[(cell + analysis) % STRESSES.len()];
    match id {
        FieldId::SurfacePressure => 101_000.0 + 8.0 * index + 64.0 * later,
        FieldId::Temperature2m => 285.0 + 0.25 * index + later,
        FieldId::WindU10m => 0.5 * x - 1.25 + later,
        FieldId::WindV10m => 0.25 * y + 0.5 * later,
        FieldId::SurfaceStressEastward => east / 64.0,
        FieldId::SurfaceStressNorthward => north / 64.0,
        // Unstable, neutral and stable cells.
        FieldId::SensibleHeatFlux => 16.0 * x - 48.0 + 8.0 * y - 8.0 * later,
        FieldId::SurfaceSolarRadiation => 4.0 * index + 32.0 * later,
        other => panic!("no surface value of {other:?}"),
    }
}

fn pbl_snapshot(analysis: usize) -> Snapshot {
    let mut snapshot = analytic_snapshot(START_SECONDS + SPAN_SECONDS * analysis as i64, false);
    let template = field_mut(&mut snapshot, FieldId::Temperature2m).clone();
    for id in PBL_SURFACE_FIELDS {
        if !snapshot.fields.iter().any(|field| field.id == id) {
            let specs = &crate::meteorology::FIELD_SPECS;
            let spec = specs.iter().find(|spec| spec.id == id).unwrap();
            let mut field = template.clone();
            (field.id, field.unit, field.sign) = (id, spec.unit, spec.sign);
            snapshot.fields.push(field);
        }
        let values = (0..CELLS).map(|cell| surface_value(id, cell, analysis));
        field_mut(&mut snapshot, id).values = values.collect();
    }
    snapshot
}

/// The same values for the host path. Only the magnitude of the stress is given there.
fn host_surface(snapshot: &Snapshot, stress: impl Fn(usize) -> f32) -> SurfaceFields {
    let mut surface = SurfaceFields::zeros(SHAPE.0, SHAPE.1);
    let values = |id| &snapshot.fields.iter().find(|f| f.id == id).unwrap().values;
    for (id, target) in [
        (FieldId::SurfacePressure, &mut surface.surface_pressure_pa),
        (FieldId::Temperature2m, &mut surface.temperature_2m_k),
        (FieldId::WindU10m, &mut surface.u10_ms),
        (FieldId::WindV10m, &mut surface.v10_ms),
        (
            FieldId::SensibleHeatFlux,
            &mut surface.sensible_heat_flux_w_m2,
        ),
        (
            FieldId::SurfaceSolarRadiation,
            &mut surface.solar_radiation_w_m2,
        ),
    ] {
        for (cell, value) in values(id).iter().enumerate() {
            target[[cell % SHAPE.0, cell / SHAPE.0]] = *value;
        }
    }
    for cell in 0..CELLS {
        surface.surface_stress_n_m2[[cell % SHAPE.0, cell / SHAPE.0]] = stress(cell);
    }
    surface
}

fn exact_host_surfaces(snapshots: &[Snapshot; 2]) -> [SurfaceFields; 2] {
    [0, 1].map(|analysis| {
        host_surface(&snapshots[analysis], |cell| {
            STRESSES[(cell + analysis) % STRESSES.len()][2] / 64.0
        })
    })
}

/// Valid host fields that no canonical source contains.
fn foreign_surface() -> SurfaceFields {
    let mut surface = SurfaceFields::zeros(SHAPE.0, SHAPE.1);
    surface.surface_pressure_pa.fill(90_000.0);
    surface.temperature_2m_k.fill(250.0);
    surface.surface_stress_n_m2.fill(2.0);
    surface.sensible_heat_flux_w_m2.fill(300.0);
    surface
}

/// All seven PBL grids as words.
fn bits(state: &PblState) -> Vec<Vec<u32>> {
    [
        &state.ustar,
        &state.wstar,
        &state.hmix,
        &state.oli,
        &state.sshf,
        &state.ssr,
        &state.surfstr,
    ]
    .map(|grid| grid.iter().map(|value| value.to_bits()).collect())
    .into()
}

fn diagnose(ctx: &GpuContext, input: &SurfaceFieldBuffer) -> PblState {
    let output = PblBuffers::from_state(ctx, &PblState::new(SHAPE.0, SHAPE.1)).unwrap();
    dispatch_pbl_diagnostics_gpu(ctx, input, &output, &PblComputationOptions::default()).unwrap();
    pollster::block_on(output.download_state(ctx)).unwrap()
}

fn upload(ctx: &GpuContext, snapshots: &[Snapshot; 2]) -> CanonicalPblSurface {
    let sources = snapshots.each_ref().map(|s| s.bind().unwrap());
    let validated = ValidatedPblSurface::new(&sources).unwrap();
    CanonicalPblSurface::upload(ctx, &sources, &validated, None).unwrap()
}

/// PBL grids and input cells of the canonical path at one time.
fn canonical_state(
    ctx: &GpuContext,
    surface: &CanonicalPblSurface,
    snapshot: &Snapshot,
    offset: i64,
) -> (PblState, Vec<f32>) {
    let calendar = snapshot.fields[0].time.calendar;
    let time = RequestedSampleTime::new(calendar, START_SECONDS + offset);
    let mut encoder = ctx.device.create_command_encoder(&Default::default());
    let input = surface
        .encode(
            ctx,
            MeteorologyTimeSelection::Instantaneous(time),
            &mut encoder,
        )
        .unwrap();
    ctx.submit(encoder.finish()).unwrap();
    let cells = download_buffer_typed::<f32>(ctx, input.test_buffer(), CELLS * 12, "PBL input");
    (diagnose(ctx, input), pollster::block_on(cells).unwrap())
}

#[test]
fn test_pbl_surface_canonical_input_gives_the_bits_of_the_host_path() {
    let ctx = pollster::block_on(GpuContext::new()).expect("required WGSL adapter");
    let snapshots = [0, 1].map(pbl_snapshot);
    let host = exact_host_surfaces(&snapshots);
    let surface = upload(&ctx, &snapshots);
    let ids: Vec<_> = surface
        .fields()
        .iter()
        .map(|field| field.field_id)
        .collect();
    assert_eq!(ids, PBL_SURFACE_FIELDS);
    for field in surface.fields() {
        for (member, snapshot) in field.members.iter().zip(&snapshots) {
            assert_eq!(member.snapshot_sha256, snapshot_sha256(snapshot).unwrap());
        }
    }
    let mut regimes = [0; 3];
    for offset in [0, TIMESTEP_SECONDS, 2048, SPAN_SECONDS] {
        let blended = interpolate_surface_fields_linear(
            &host[0],
            &host[1],
            START_SECONDS,
            START_SECONDS + SPAN_SECONDS,
            START_SECONDS + offset,
            TimeBoundsBehavior::Strict,
        )
        .unwrap();
        let (state, cells) = canonical_state(&ctx, &surface, &snapshots[0], offset);
        let mut expected = Vec::new();
        for x in 0..SHAPE.0 {
            for y in 0..SHAPE.1 {
                expected.extend([
                    blended.surface_pressure_pa[[x, y]],
                    blended.temperature_2m_k[[x, y]],
                    blended.u10_ms[[x, y]],
                    blended.v10_ms[[x, y]],
                    blended.surface_stress_n_m2[[x, y]],
                    blended.sensible_heat_flux_w_m2[[x, y]],
                    blended.solar_radiation_w_m2[[x, y]],
                ]);
                expected.extend([0.0; 5]);
            }
        }
        assert_eq!(cells, expected, "input cells at {offset} s");
        let reference = SurfaceFieldBuffer::from_surface_fields(&ctx, &blended);
        assert_eq!(
            bits(&state),
            bits(&diagnose(&ctx, &reference)),
            "{offset} s"
        );
        for oli in &state.oli {
            regimes[usize::from(*oli > 0.0) + 2 * usize::from(*oli < 0.0)] += 1;
        }
    }
    assert!(
        regimes.iter().all(|count| *count > 0),
        "neutral, stable, unstable: {regimes:?}"
    );
    println!(
        "PBL-SURFACE-113: {}",
        json!(GpuAdapterEvidence::from_context(&ctx))
    );
}

/// WGSL does not round a square root correctly. For components without an exact magnitude the
/// device value is therefore the input of the host path, and all derived grids must be equal.
#[test]
fn test_pbl_surface_general_stress_components_keep_the_diagnosis() {
    let ctx = pollster::block_on(GpuContext::new()).expect("required WGSL adapter");
    let snapshots = [0, 1].map(|analysis| {
        let mut snapshot = pbl_snapshot(analysis);
        for (id, scale) in [
            (FieldId::SurfaceStressEastward, 0.037_1),
            (FieldId::SurfaceStressNorthward, -0.011_9),
        ] {
            for (cell, value) in field_mut(&mut snapshot, id).values.iter_mut().enumerate() {
                *value = scale * (1.0 + 0.173 * cell as f32) + 0.007 * analysis as f32;
            }
        }
        snapshot
    });
    let surface = upload(&ctx, &snapshots);
    for (analysis, snapshot) in snapshots.iter().enumerate() {
        let offset = SPAN_SECONDS * analysis as i64;
        let (state, _) = canonical_state(&ctx, &surface, snapshot, offset);
        let host = host_surface(snapshot, |cell| {
            state.surfstr[[cell % SHAPE.0, cell / SHAPE.0]]
        });
        let reference = diagnose(&ctx, &SurfaceFieldBuffer::from_surface_fields(&ctx, &host));
        assert_eq!(bits(&state), bits(&reference), "analysis {analysis}");
        assert!(state.surfstr.iter().all(|stress| *stress > 0.0));
    }
}

fn refusal(snapshots: &[Snapshot; 2]) -> MeteorologyCompositionError {
    let sources = snapshots.each_ref().map(|s| s.bind().unwrap());
    ValidatedPblSurface::new(&sources).expect_err("the analysis must be refused")
}

#[test]
fn test_pbl_surface_refuses_a_missing_field_in_either_analysis() {
    for id in PBL_SURFACE_FIELDS {
        for analysis in [0, 1] {
            let mut snapshots = [0, 1].map(pbl_snapshot);
            snapshots[analysis].fields.retain(|field| field.id != id);
            let error = refusal(&snapshots);
            assert!(
                matches!(
                    error,
                    MeteorologyCompositionError::Contract(ContractError::MissingRequiredField(
                        missing
                    )) if missing == id
                ),
                "{id:?}: {error}"
            );
        }
    }
}

#[test]
fn test_pbl_surface_refuses_zero_stress_pairs_and_absent_heat_flux() {
    // Zero pairs (also negative zero), and components whose squares underflow.
    for (east, north) in [(0.0, 0.0), (-0.0, 0.0), (1.0e-30, 0.0)] {
        for analysis in [0, 1] {
            let mut snapshots = [0, 1].map(pbl_snapshot);
            for cell in [0, 13] {
                let target = &mut snapshots[analysis];
                field_mut(target, FieldId::SurfaceStressEastward).values[cell] = east;
                field_mut(target, FieldId::SurfaceStressNorthward).values[cell] = north;
            }
            let error = refusal(&snapshots);
            let time = START_SECONDS + SPAN_SECONDS * analysis as i64;
            assert!(
                matches!(
                    error,
                    MeteorologyCompositionError::ZeroSurfaceStress {
                        valid_time_epoch_seconds,
                        cells: 2,
                    } if valid_time_epoch_seconds == time
                ),
                "{error}"
            );
            assert!(error.to_string().contains("#649"));
        }
    }
    let mut snapshots = [0, 1].map(pbl_snapshot);
    field_mut(&mut snapshots[1], FieldId::SensibleHeatFlux)
        .values
        .fill(0.0);
    assert!(matches!(
        refusal(&snapshots),
        MeteorologyCompositionError::Missing(_)
    ));
}

#[test]
fn test_pbl_surface_refuses_interval_means() {
    let snapshots = [0, 1].map(|analysis| {
        let mut snapshot = pbl_snapshot(analysis);
        let time = &mut field_mut(&mut snapshot, FieldId::SensibleHeatFlux).time;
        time.kind = TemporalKind::IntervalMean;
        time.interval_start_epoch_seconds = Some(time.valid_time_epoch_seconds - 3600);
        time.interval_end_epoch_seconds = Some(time.valid_time_epoch_seconds);
        snapshot
    });
    let error = refusal(&snapshots);
    assert!(
        matches!(
            error,
            MeteorologyCompositionError::Time(TemporalError::NonInstantaneousSnapshot {
                field_id: FieldId::SensibleHeatFlux,
                ..
            })
        ),
        "{error}"
    );
}

fn grid() -> GridDomain {
    GridDomain {
        xlon0: 6.0,
        ylat0: 50.0,
        dx: 0.25,
        dy: 0.25,
        nx: SHAPE.0,
        ny: SHAPE.1,
    }
}

/// `YYYYMMDDHHMMSS` of an offset below one day from the start of the first analysis.
fn timestamp(offset: i64) -> String {
    let (hours, minutes, seconds) = (offset / 3600, offset / 60 % 60, offset % 60);
    format!("20240101{hours:02}{minutes:02}{seconds:02}")
}

fn no_horizontal_motion() -> crate::physics::VelocityToGridScale {
    crate::physics::VelocityToGridScale {
        x_grid_per_meter: 0.0,
        y_grid_per_meter: 0.0,
        ..crate::physics::VelocityToGridScale::IDENTITY
    }
}

/// Weather of one driver run, on the device of this driver.
struct Weather {
    snapshots: [Snapshot; 2],
    runtimes: [VerticalTransformResult; 2],
}

impl Weather {
    fn new() -> Self {
        let snapshots = [0, 1].map(pbl_snapshot);
        let runtimes = snapshots
            .each_ref()
            .map(|s| runtime(s, "#113 declared synthetic geometry"));
        Self {
            snapshots,
            runtimes,
        }
    }

    fn bracket(&self, ctx: &GpuContext, canonical_pbl: bool) -> CanonicalMeteorologyBracket<'_> {
        let bracket = bracket(ctx, self.snapshots.each_ref(), self.runtimes.each_ref());
        if canonical_pbl {
            bracket.with_pbl_surface().unwrap()
        } else {
            bracket
        }
    }
}

fn with_host_fields<'a>(
    owners: &'a CanonicalMeteorologyResources<'a>,
    wind: &'a crate::wind::WindField3D,
    surfaces: &'a [SurfaceFields; 2],
) -> MetTimeBracket<'a> {
    MetTimeBracket {
        canonical: Some(owners),
        wind_t0: wind,
        wind_t1: wind,
        surface_t0: &surfaces[0],
        surface_t1: &surfaces[1],
        time_t0_seconds: START_SECONDS,
        time_t1_seconds: START_SECONDS + SPAN_SECONDS,
    }
}

fn unused_wind() -> crate::wind::WindField3D {
    let levels = ndarray::Array1::from_vec(vec![0.0, 1.0, 2.0]);
    let grid = WindFieldGrid::new(8, 4, 3, 3, 3, 0.25, 0.25, 6.0, 50.0, levels);
    uniform_wind_field(&grid, 0.0, 0.0, 0.0)
}

/// Particle bytes and, for the forward driver, PBL words after each step.
type States = Vec<(Vec<u8>, Vec<Vec<u32>>)>;

fn run_forward(weather: &Weather, canonical_pbl: bool, surfaces: &[SurfaceFields; 2]) -> States {
    let mut transport = gas_settling(1);
    transport.species[0].particle_density_kg_m3 = None;
    let species = transport.species.clone();
    let input = format!(
        "ID=s113,START=20240101000000,END=20240101000104,LON=6.8,LAT=50.25,Z1=5,Z2=145,\
         VERTICAL_REF=agl,PARTICLES={PARTICLES},MASS_SPECIES='48'"
    );
    let path = std::path::Path::new("s113/RELEASES");
    let declarations = crate::config::ReleaseConfig::parse_many(&input, path).unwrap();
    let releases =
        crate::config::ReleaseConfig::normalize_forward_mass(&declarations, &species).unwrap();
    let config = ForwardTimeLoopConfig {
        transport_settling: Some(transport),
        start_timestamp: timestamp(0),
        end_timestamp: timestamp(STEPS as i64 * TIMESTEP_SECONDS),
        timestep_seconds: TIMESTEP_SECONDS,
        velocity_to_grid_scale: no_horizontal_motion(),
        sync_particle_store_each_step: false,
        collect_deposition_probabilities_each_step: false,
        ..Default::default()
    };
    let mut driver = pollster::block_on(ForwardTimeLoopDriver::new_with_mode(
        config,
        &releases,
        &species,
        grid(),
        PARTICLES,
        ForwardTimeLoopMode::Standard,
    ))
    .expect("required forward WGSL adapter");
    let mut slot = CanonicalMeteorologySlot::default();
    let source = weather.bracket(driver.meteorology_context(), canonical_pbl);
    let prepared = driver
        .prepare_canonical_meteorology(source, &mut slot)
        .unwrap();
    let owners = Arc::clone(prepared.resources());
    drop(prepared);
    let wind = unused_wind();
    let met = with_host_fields(&owners, &wind, surfaces);
    let forcing = ForwardStepForcing::default();
    let states = (0..STEPS)
        .map(|_| {
            pollster::block_on(driver.run_timestep(&met, &forcing)).unwrap();
            let trace = driver.test_operator_trace();
            assert!(trace.contains(&"pbl-diagnostics"));
            assert!(trace.iter().any(|name| name.ends_with("langevin")));
            let particles = pollster::block_on(driver.test_raw_particles());
            let pbl = pollster::block_on(driver.test_pbl_state());
            (bytemuck::cast_slice(&particles).to_vec(), bits(&pbl))
        })
        .collect();
    // The terminal boundary audits the masses without a transport.
    pollster::block_on(driver.run_timestep(&met, &forcing)).unwrap();
    pollster::block_on(driver.finalize()).unwrap();
    println!(
        "PBL-SURFACE-113 forward: {}",
        json!(GpuAdapterEvidence::from_context(
            driver.meteorology_context()
        ))
    );
    states
}

fn run_backward(weather: &Weather, canonical_pbl: bool, surfaces: &[SurfaceFields; 2]) -> States {
    let start = SPAN_SECONDS - TIMESTEP_SECONDS;
    let config = BackwardTimeLoopConfig {
        transport_settling: Some(gas_settling(1)),
        start_timestamp: timestamp(start),
        end_timestamp: timestamp(start - STEPS as i64 * TIMESTEP_SECONDS),
        timestep_seconds: TIMESTEP_SECONDS,
        velocity_to_grid_scale: no_horizontal_motion(),
        receptors: vec![BackwardReceptorConfig {
            species_masses_kg: None,
            name: "s113".into(),
            lon: 6.8,
            lat: 50.25,
            z_m: 60.0,
            particle_count: PARTICLES as u64,
            mass_kg: 1.0,
        }],
        ..Default::default()
    };
    let mut driver = pollster::block_on(BackwardTimeLoopDriver::new(config, grid(), PARTICLES))
        .expect("required backward WGSL adapter");
    let mut slot = CanonicalMeteorologySlot::default();
    let source = weather.bracket(driver.meteorology_context(), canonical_pbl);
    let prepared = driver
        .prepare_canonical_meteorology(source, &mut slot)
        .unwrap();
    let owners = Arc::clone(prepared.resources());
    drop(prepared);
    let wind = unused_wind();
    let met = with_host_fields(&owners, &wind, surfaces);
    (0..STEPS)
        .map(|_| {
            pollster::block_on(driver.run_timestep(&met, &ForwardStepForcing::default())).unwrap();
            let (particles, ..) = pollster::block_on(driver.test_advection_state());
            (bytemuck::cast_slice(&particles).to_vec(), Vec::new())
        })
        .collect()
}

/// Both production drivers diagnose from the canonical fields and do not read the host fields.
#[test]
fn test_pbl_surface_drivers_consume_the_canonical_fields_only() {
    let weather = Weather::new();
    let host = exact_host_surfaces(&weather.snapshots);
    let foreign = [foreign_surface(), foreign_surface()];
    for run in [run_forward, run_backward] {
        let expected = run(&weather, false, &host);
        assert_eq!(expected.len(), STEPS);
        let canonical = run(&weather, true, &foreign);
        for (step, (canonical, expected)) in canonical.iter().zip(&expected).enumerate() {
            assert!(canonical == expected, "step {step} differs");
        }
        // The host fields decide the result without the canonical input, so the test can fail.
        let other = run(&weather, false, &foreign);
        assert_ne!(other.last(), expected.last());
    }
}

#[test]
fn test_pbl_surface_exists_only_on_request() {
    let driver = super::wind_qualification_tests::driver();
    let ctx = driver.meteorology_context();
    let weather = Weather::new();
    let plain = weather.bracket(ctx, false);
    let identity = serde_json::to_value(plain.identity()).unwrap();
    assert!(identity.get("pbl_surface").is_none());
    let requested = plain.clone().with_pbl_surface().unwrap();
    assert_eq!(requested.identity().pbl_surface, Some(PBL_SURFACE_FIELDS));

    let mut slot = CanonicalMeteorologySlot::default();
    let mut prepare = |bracket| {
        let prepared = driver.prepare_canonical_meteorology(bracket, &mut slot);
        prepared.map(|p| (p.reused, Arc::clone(p.resources())))
    };
    let (_, without) = prepare(plain.clone()).unwrap();
    assert!(without.pbl_surface().is_none());
    assert!(!without.drives_pbl(true).unwrap() && !without.drives_pbl(false).unwrap());
    let (reused, with) = prepare(requested.clone()).unwrap();
    assert!(!reused && with.pbl_surface().is_some());
    assert!(prepare(requested).unwrap().0, "one upload per bracket");
    assert!(with.drives_pbl(true).unwrap());
    // The host replacement of the kernel is refused and does not read other fields instead.
    let error = TimeLoopError::from(with.drives_pbl(false).unwrap_err());
    assert!(error.to_string().contains("FLEXPART_GPU_PBL_CPU"));
}
