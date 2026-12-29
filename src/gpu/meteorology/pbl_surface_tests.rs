//! PBL diagnosis from canonical surface fields (#113, packages P4 and P5). Required adapter.
//!
//! The reference for one analysis is the host path at the time of this analysis: equal inputs must
//! give equal bits. All prescribed values are dyadic numbers with few bits, so a difference in
//! rounding cannot hide or cause a difference. Between the analyses the reference is the linear
//! interpolation of the two results, with the tolerance of the temporal contract (#74, #89).

#[allow(clippy::wildcard_imports)]
use super::*;
use crate::gpu::{
    compare_finite_values, dispatch_pbl_diagnostics_gpu,
    meteorology::pbl_surface::{CanonicalPblSurface, ValidatedPblSurface, PBL_SURFACE_FIELDS},
    pbl::PblDiagnosis,
    ComparisonPolicy, NumericalVerdict, PblBuffers, PblDiagnosticsDispatchKernel,
    SurfaceFieldBuffer,
};
use crate::io::{interpolate_surface_fields_linear, TimeBoundsBehavior};
use crate::meteorology::{
    temporal::{RequestedSampleTime, TemporalError, DEFAULT_ABS_TOL, DEFAULT_REL_TOL},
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

fn empty_grids(ctx: &GpuContext) -> PblBuffers {
    PblBuffers::from_state(ctx, &PblState::new(SHAPE.0, SHAPE.1)).unwrap()
}

fn download(ctx: &GpuContext, grids: &PblBuffers) -> PblState {
    pollster::block_on(grids.download_state(ctx)).unwrap()
}

/// The unchanged diagnosis of host values.
fn diagnose(ctx: &GpuContext, surface: &SurfaceFields) -> PblState {
    let input = SurfaceFieldBuffer::from_surface_fields(ctx, surface);
    let output = empty_grids(ctx);
    dispatch_pbl_diagnostics_gpu(ctx, &input, &output, &PblComputationOptions::default()).unwrap();
    download(ctx, &output)
}

/// Host fields blended to one time: the input of the diagnosis in the order that P5 replaces.
fn blended_host(host: &[SurfaceFields; 2], offset: i64) -> SurfaceFields {
    interpolate_surface_fields_linear(
        &host[0],
        &host[1],
        START_SECONDS,
        START_SECONDS + SPAN_SECONDS,
        START_SECONDS + offset,
        TimeBoundsBehavior::Strict,
    )
    .unwrap()
}

/// Weight of the upper analysis at an offset of the span.
fn upper_weight(offset: i64) -> f64 {
    offset as f64 / SPAN_SECONDS as f64
}

/// Compare with the linear interpolation of the two results of the diagnosis.
fn assert_interpolated(state: &PblState, analyses: &[PblState; 2], offset: i64) {
    let weight = upper_weight(offset);
    let policy = ComparisonPolicy {
        absolute_tolerance: DEFAULT_ABS_TOL,
        relative_tolerance: DEFAULT_REL_TOL,
    };
    let linear = |state: &PblState| {
        let grids = [
            &state.ustar,
            &state.wstar,
            &state.oli,
            &state.sshf,
            &state.ssr,
            &state.surfstr,
        ];
        grids.map(|grid| grid.iter().map(|v| f64::from(*v)).collect::<Vec<_>>())
    };
    let [lower, upper] = analyses.each_ref().map(linear);
    for (index, candidate) in linear(state).iter().enumerate() {
        let expected: Vec<_> = lower[index]
            .iter()
            .zip(&upper[index])
            .map(|(lower, upper)| lower * (1.0 - weight) + upper * weight)
            .collect();
        let report = compare_finite_values(&expected, candidate, policy).unwrap();
        assert_eq!(
            report.verdict,
            NumericalVerdict::Passed,
            "grid {index} at {offset} s: {report:?}"
        );
    }
    // The height follows the larger analysis (`interpol_mod.f90:1142-1150`).
    for ((height, lower), upper) in state
        .hmix
        .iter()
        .zip(&analyses[0].hmix)
        .zip(&analyses[1].hmix)
    {
        assert_eq!(height.to_bits(), lower.max(*upper).to_bits());
    }
}

fn upload(ctx: &GpuContext, snapshots: &[Snapshot; 2]) -> CanonicalPblSurface {
    let sources = snapshots.each_ref().map(|s| s.bind().unwrap());
    let validated = ValidatedPblSurface::new(&sources).unwrap();
    CanonicalPblSurface::upload(ctx, &sources, &validated, None).unwrap()
}

fn sample_time(snapshot: &Snapshot, offset: i64) -> MeteorologyTimeSelection {
    let calendar = snapshot.fields[0].time.calendar;
    MeteorologyTimeSelection::Instantaneous(RequestedSampleTime::new(
        calendar,
        START_SECONDS + offset,
    ))
}

/// PBL grids of the canonical path at one time.
fn canonical_state(
    ctx: &GpuContext,
    surface: &CanonicalPblSurface,
    snapshot: &Snapshot,
    offset: i64,
) -> PblState {
    let output = empty_grids(ctx);
    let diagnosis = PblDiagnosis {
        kernel: &PblDiagnosticsDispatchKernel::new(ctx),
        options: &PblComputationOptions::default(),
        output: &output,
    };
    let mut encoder = ctx.device.create_command_encoder(&Default::default());
    let time = sample_time(snapshot, offset);
    surface.encode(ctx, time, diagnosis, &mut encoder).unwrap();
    ctx.submit(encoder.finish()).unwrap();
    download(ctx, &output)
}

/// The derivation belongs to the times of the analyses, and only its results are interpolated.
#[test]
fn test_pbl_surface_derives_at_the_source_times_and_interpolates_the_results() {
    let ctx = pollster::block_on(GpuContext::new()).expect("required WGSL adapter");
    let snapshots = [0, 1].map(pbl_snapshot);
    let analyses = exact_host_surfaces(&snapshots).map(|host| diagnose(&ctx, &host));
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
    for offset in [0, TIMESTEP_SECONDS, 2048, 3072, SPAN_SECONDS] {
        let state = canonical_state(&ctx, &surface, &snapshots[0], offset);
        // The time of the step has no influence on the derived grids.
        for (derived, expected) in surface.derived().iter().zip(&analyses) {
            assert_eq!(bits(&download(&ctx, derived)), bits(expected), "{offset} s");
        }
        assert_interpolated(&state, &analyses, offset);
        if offset == 0 || offset == SPAN_SECONDS {
            let analysis = &analyses[usize::from(offset > 0)];
            assert_eq!(bits(&state), bits(analysis), "analysis at {offset} s");
        }
    }
    let mut regimes = [0; 3];
    for oli in analyses.iter().flat_map(|state| &state.oli) {
        regimes[usize::from(*oli > 0.0) + 2 * usize::from(*oli < 0.0)] += 1;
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

/// Fluxes for which the two orders of blend and derivation give different regimes.
///
/// The heat flux has opposite signs, so its blend at the middle time is zero. The stress differs by
/// a factor of 16, so the mean of its roots is 0.5 and the root of its mean is sqrt(0.34).
fn order_sensitive_snapshot(analysis: usize) -> Snapshot {
    let mut snapshot = pbl_snapshot(analysis);
    let later = analysis == 1;
    for (id, value) in [
        (FieldId::SurfacePressure, 100_000.0),
        (FieldId::Temperature2m, 290.0),
        (
            FieldId::SurfaceStressEastward,
            if later { 0.64 } else { 0.04 },
        ),
        (FieldId::SurfaceStressNorthward, 0.0),
        (
            FieldId::SensibleHeatFlux,
            if later { -128.0 } else { 128.0 },
        ),
    ] {
        field_mut(&mut snapshot, id).values.fill(value);
    }
    snapshot
}

#[test]
fn test_pbl_surface_order_of_derivation_and_interpolation_is_visible() {
    let ctx = pollster::block_on(GpuContext::new()).expect("required WGSL adapter");
    let snapshots = [0, 1].map(order_sensitive_snapshot);
    let host = [0, 1].map(|analysis| {
        let east = |snapshot: &Snapshot, cell: usize| {
            let id = FieldId::SurfaceStressEastward;
            let field = snapshot.fields.iter().find(|field| field.id == id);
            field.unwrap().values[cell]
        };
        let snapshot = &snapshots[analysis];
        host_surface(snapshot, |cell| east(snapshot, cell))
    });
    let surface = upload(&ctx, &snapshots);
    let middle = SPAN_SECONDS / 2;
    let derived_first = canonical_state(&ctx, &surface, &snapshots[0], middle);
    let analyses = host.each_ref().map(|host| diagnose(&ctx, host));
    assert_interpolated(&derived_first, &analyses, middle);

    let blended_first = diagnose(&ctx, &blended_host(&host, middle));
    // The order that P5 replaces sees a neutral column without convection.
    assert!(blended_first.oli.iter().all(|value| *value == 0.0));
    assert!(blended_first.wstar.iter().all(|value| *value == 0.0));
    // The original order keeps half of the convective velocity and the unstable sign: the larger
    // u* of the stable analysis makes its 1/L smaller by a factor of 64.
    assert!(derived_first.wstar.iter().all(|value| *value > 0.5));
    assert!(derived_first.oli.iter().all(|value| *value < 0.0));
    let ratio = f64::from(derived_first.ustar[[0, 0]]) / f64::from(blended_first.ustar[[0, 0]]);
    let expected = 0.5 / 0.34_f64.sqrt();
    assert!(
        (ratio - expected).abs() <= DEFAULT_REL_TOL * expected,
        "ratio {ratio}, expected {expected}"
    );
    println!(
        "PBL-SURFACE-113 order at the middle time: derive first u*={} w*={} 1/L={}; blend first \
         u*={} w*={} 1/L={}",
        derived_first.ustar[[0, 0]],
        derived_first.wstar[[0, 0]],
        derived_first.oli[[0, 0]],
        blended_first.ustar[[0, 0]],
        blended_first.wstar[[0, 0]],
        blended_first.oli[[0, 0]],
    );
}

/// Today both analyses have the fallback height, so the test prescribes different derived heights.
#[test]
fn test_pbl_surface_mixing_height_is_the_larger_analysis_at_every_time() {
    let ctx = pollster::block_on(GpuContext::new()).expect("required WGSL adapter");
    let snapshots = [0, 1].map(pbl_snapshot);
    let surface = upload(&ctx, &snapshots);
    let heights: [Vec<f32>; 2] = [
        (0..CELLS).map(|cell| 100.0 + 90.0 * cell as f32).collect(),
        (0..CELLS).map(|cell| 2900.0 - 85.0 * cell as f32).collect(),
    ];
    for (grids, heights) in surface.derived().iter().zip(&heights) {
        ctx.queue
            .write_buffer(&grids.hmix, 0, bytemuck::cast_slice(heights));
    }
    let expected: Vec<_> = heights[0]
        .iter()
        .zip(&heights[1])
        .map(|(lower, upper)| lower.max(*upper))
        .collect();
    assert!(expected != heights[0] && expected != heights[1]);
    for offset in [0, TIMESTEP_SECONDS, 3072, SPAN_SECONDS] {
        let output = empty_grids(&ctx);
        let mut encoder = ctx.device.create_command_encoder(&Default::default());
        surface
            .encode_interpolation(
                &ctx,
                sample_time(&snapshots[0], offset),
                &output,
                &mut encoder,
            )
            .unwrap();
        ctx.submit(encoder.finish()).unwrap();
        let state = download(&ctx, &output);
        assert!(state.hmix.iter().eq(&expected), "heights at {offset} s");
    }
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
    canonical_state(&ctx, &surface, &snapshots[0], 2048);
    for (analysis, snapshot) in snapshots.iter().enumerate() {
        let state = download(&ctx, &surface.derived()[analysis]);
        let host = host_surface(snapshot, |cell| {
            state.surfstr[[cell % SHAPE.0, cell / SHAPE.0]]
        });
        assert_eq!(
            bits(&state),
            bits(&diagnose(&ctx, &host)),
            "analysis {analysis}"
        );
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

/// 11.2 then uses the profile method for all cells, also if the other flux is present.
#[test]
fn test_pbl_surface_refuses_an_absent_flux() {
    for absent in [
        &[FieldId::SensibleHeatFlux][..],
        &[
            FieldId::SurfaceStressEastward,
            FieldId::SurfaceStressNorthward,
        ],
    ] {
        for analysis in [0, 1] {
            let mut snapshots = [0, 1].map(pbl_snapshot);
            for id in absent {
                field_mut(&mut snapshots[analysis], *id).values.fill(-0.0);
            }
            let error = refusal(&snapshots);
            assert!(
                matches!(error, MeteorologyCompositionError::Missing(_)),
                "{absent:?}: {error}"
            );
        }
    }
}

/// An invalid stress must not become a zero, which is a value (#649, Z-3).
#[test]
fn test_pbl_surface_refuses_an_invalid_stress() {
    for (value, contract) in [
        (f32::NAN, true),
        (f32::INFINITY, true),
        // Finite, but its square is not.
        (2.0e19, false),
    ] {
        for id in [
            FieldId::SurfaceStressEastward,
            FieldId::SurfaceStressNorthward,
        ] {
            let mut snapshots = [0, 1].map(pbl_snapshot);
            field_mut(&mut snapshots[1], id).values[13] = value;
            let error = match snapshots.each_ref().map(|s| s.bind()) {
                [Ok(lower), Ok(upper)] => ValidatedPblSurface::new(&[lower, upper]).err(),
                [_, Err(error)] => Some(error.into()),
                [Err(error), _] => panic!("the valid analysis is refused: {error}"),
            };
            let error = error.expect("an invalid stress must be refused");
            assert_eq!(
                matches!(error, MeteorologyCompositionError::Contract(_)),
                contract,
                "{id:?} {value}: {error}"
            );
        }
    }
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
        Self::of([0, 1].map(pbl_snapshot))
    }

    fn of(snapshots: [Snapshot; 2]) -> Self {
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

/// Particle bytes and PBL words after each step.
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
    let start = SPAN_SECONDS;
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
            let pbl = pollster::block_on(driver.test_pbl_state());
            (bytemuck::cast_slice(&particles).to_vec(), bits(&pbl))
        })
        .collect()
}

/// Both production drivers use the canonical fields only, and the order of FLEXPART 11.2.
///
/// The first step of each run is at the time of an analysis. There the order has no influence, so
/// the grids and the particles must have the bits of the host path. Later steps lie between the
/// analyses. There the host path still blends first and must differ.
#[test]
fn test_pbl_surface_drivers_derive_from_the_canonical_fields_only() {
    let weather = Weather::new();
    let host = exact_host_surfaces(&weather.snapshots);
    let foreign = [foreign_surface(), foreign_surface()];
    let ctx = pollster::block_on(GpuContext::new()).expect("required WGSL adapter");
    let surface = upload(&ctx, &weather.snapshots);
    let forward = (run_forward as fn(&_, bool, &_) -> States, 0, 1);
    let backward = (run_backward as fn(&_, bool, &_) -> States, SPAN_SECONDS, -1);
    for (run, start, direction) in [forward, backward] {
        let canonical = run(&weather, true, &foreign);
        assert!(
            canonical == run(&weather, true, &host),
            "the host fields have an influence"
        );
        assert_eq!(canonical.len(), STEPS);
        for (step, (_, pbl)) in (0..).zip(&canonical) {
            let offset = start + direction * step * TIMESTEP_SECONDS;
            let expected = canonical_state(&ctx, &surface, &weather.snapshots[0], offset);
            assert!(*pbl == bits(&expected), "PBL grids of step {step}");
        }
        let blended_first = run(&weather, false, &host);
        assert!(canonical[0] == blended_first[0], "step at an analysis");
        for step in 1..STEPS {
            assert_ne!(canonical[step].1, blended_first[step].1, "step {step}");
        }
        assert_ne!(canonical[STEPS - 1].0, blended_first[STEPS - 1].0);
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

#[path = "zero_stress_fill_tests.rs"]
mod zero_stress_fill_tests;
