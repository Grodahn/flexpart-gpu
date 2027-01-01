//! PBL grids of canonical analyses (#113, packages P4 and P5; #667). Required adapter.
//!
//! `calcpar_oracle_tests.rs` compares the derivation with FLEXPART 11.2. Here its result for lanes that
//! the test arranges on its own is the reference of the production composition: equal inputs must give
//! equal bits. Between the analyses the reference is the linear interpolation of the two results, with
//! the tolerance of the temporal contract (#74, #89).

#[allow(clippy::wildcard_imports)]
use super::*;
use crate::gpu::{
    buffers::wait_for_submitted_work,
    compare_finite_values,
    meteorology::pbl_surface::{
        preparation::{
            read_selection, require_pbl_fields, surface_lanes, DerivationInput, PblSelection,
            PblSurfacePreparer, PblSurfaceSource, PreparedPblSurface,
        },
        CanonicalPblSurface, ValidatedPblSurface, PBL_SURFACE_FIELDS,
    },
    pbl::PblDiagnosis,
    shared_height_density::SharedHeightDensitySource,
    turbulence_inputs::TurbulenceSampling,
    ComparisonPolicy, NumericalVerdict, PblBuffers, PblDiagnosticsDispatchKernel,
};
use crate::meteorology::{
    temporal::{RequestedSampleTime, DEFAULT_ABS_TOL, DEFAULT_REL_TOL},
    ContractError, SnapshotSource, VerticalOrdering,
};
use crate::particles::Particle;
use crate::pbl::{PblComputationOptions, PblState};
use crate::simulation::{
    weather::{
        WeatherError, WeatherInput, WeatherReadError, WeatherSource, WeatherStream, WeatherTimeline,
    },
    CanonicalMeteorologyResources, ForwardTimeLoopMode, TimeLoopError,
};
use wgpu::util::DeviceExt;

const SHAPE: (usize, usize) = (8, 4);
const CELLS: usize = SHAPE.0 * SHAPE.1;
/// A power of two, so that the weights of the blend are exact.
const SPAN_SECONDS: i64 = 4096;
const TIMESTEP_SECONDS: i64 = 64;
const STEPS: usize = 4;
const PARTICLES: usize = 48;
/// Surface fields with prescribed values. The columns are those of the synthetic snapshot, whose
/// layers are all stable.
const PRESCRIBED_FIELDS: [FieldId; 8] = [
    FieldId::SurfacePressure,
    FieldId::Temperature2m,
    FieldId::WindU10m,
    FieldId::WindV10m,
    FieldId::SurfaceStressEastward,
    FieldId::SurfaceStressNorthward,
    FieldId::SensibleHeatFlux,
    FieldId::SurfaceSolarRadiation,
];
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
    for id in PRESCRIBED_FIELDS {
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

/// Buffer of a test input. The fill writes to the one of the surface.
fn storage(ctx: &GpuContext, contents: &[u8]) -> wgpu::Buffer {
    ctx.device
        .create_buffer_init(&wgpu::util::BufferInitDescriptor {
            label: Some("prescribed PBL input"),
            contents,
            usage: wgpu::BufferUsages::STORAGE | wgpu::BufferUsages::COPY_SRC,
        })
}

/// Native lanes of one analysis, bottom first, with the ground as plane 0.
struct Lanes {
    shape: (usize, usize),
    native: Vec<[f32; 4]>,
    thermodynamics: Vec<[f32; 2]>,
    coefficients: Vec<[f32; 2]>,
    surface: Vec<[f32; 4]>,
}

impl Lanes {
    /// Arrange a snapshot without the code of the production uploads. The height is not an input.
    fn of(snapshot: &Snapshot) -> Self {
        let value = |id, index: usize| {
            let field = snapshot.fields.iter().find(|field| field.id == id).unwrap();
            field.values[index]
        };
        let shape = (snapshot.horizontal_grid.nx, snapshot.horizontal_grid.ny);
        let cells = shape.0 * shape.1;
        let coordinate = &snapshot.vertical_coordinate;
        assert_eq!(coordinate.ordering, VerticalOrdering::Increasing);
        let half = [
            coordinate.hybrid_a_interface_pa.as_ref().unwrap(),
            coordinate.hybrid_b_interface.as_ref().unwrap(),
        ];
        let levels = coordinate.level_values.len();
        let pressure = |cell| value(FieldId::SurfacePressure, cell);
        let mut native: Vec<_> = (0..cells)
            .map(|c| {
                let wind = [FieldId::WindU10m, FieldId::WindV10m].map(|id| value(id, c));
                [0.0, wind[0], wind[1], pressure(c)]
            })
            .collect();
        let mut thermodynamics: Vec<_> = (0..cells)
            .map(|c| [FieldId::Temperature2m, FieldId::Dewpoint2m].map(|id| value(id, c)))
            .collect();
        let mut coefficients = vec![[0.0, 1.0]];
        for level in (0..levels).rev() {
            let index = |cell| level * cells + cell;
            native.extend((0..cells).map(|c| {
                let wind = [FieldId::WindU, FieldId::WindV].map(|id| value(id, index(c)));
                [0.0, wind[0], wind[1], pressure(c)]
            }));
            thermodynamics.extend((0..cells).map(|c| {
                [FieldId::Temperature, FieldId::SpecificHumidity].map(|id| value(id, index(c)))
            }));
            coefficients.push(half.map(|half| 0.5 * (half[level] + half[level + 1])));
        }
        Self {
            shape,
            native,
            thermodynamics,
            coefficients,
            surface: surface_lanes(snapshot).unwrap(),
        }
    }

    /// Fill the zero stress pairs if asked to, derive, and return grids and selection.
    fn derive(&self, ctx: &GpuContext, fill: bool) -> (PblState, Vec<PblSelection>) {
        let preparer = PblSurfacePreparer::new(ctx);
        let [native, thermodynamics, coefficients, surface] = [
            bytemuck::cast_slice(&self.native),
            bytemuck::cast_slice(&self.thermodynamics),
            bytemuck::cast_slice(&self.coefficients),
            bytemuck::cast_slice(&self.surface),
        ]
        .map(|bytes| storage(ctx, bytes));
        let mut encoder = ctx.device.create_command_encoder(&Default::default());
        if fill {
            preparer
                .encode_stress_fill(ctx, &surface, self.shape, self.shape.0, &mut encoder)
                .unwrap();
        }
        let input = DerivationInput {
            native: &native,
            thermodynamics: &thermodynamics,
            coefficients: &coefficients,
            surface: &surface,
            shape: self.shape,
            levels: self.coefficients.len() as u32,
        };
        let (grids, selection) = preparer
            .encode_derivation(ctx, &input, &mut encoder)
            .unwrap();
        ctx.submit(encoder.finish()).unwrap();
        let selection = pollster::block_on(read_selection(ctx, &selection)).unwrap();
        (download(ctx, &grids), selection)
    }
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

type PreparedWinds = (
    [Arc<PreparedSharedHeightUv>; 2],
    [Arc<PreparedSharedHeightW>; 2],
);

/// Upload and derive both analyses in one submission. No status is read.
fn submit_derivations(
    ctx: &GpuContext,
    weather: &Weather,
    uv: &[Arc<PreparedSharedHeightUv>; 2],
    preparer: &PblSurfacePreparer,
) -> [Arc<PreparedPblSurface>; 2] {
    let mut encoder = ctx.device.create_command_encoder(&Default::default());
    let prepared = [0, 1].map(|i| {
        let view = weather.runtimes[i].runtime_view().unwrap();
        let snapshot = &weather.snapshots[i];
        let columns =
            SharedHeightDensitySource::upload(ctx, snapshot, view, Arc::clone(&uv[i])).unwrap();
        let source = PblSurfaceSource::upload(ctx, snapshot, &columns).unwrap();
        Arc::new(preparer.prepare(ctx, source, &mut encoder).unwrap())
    });
    ctx.submit(encoder.finish()).unwrap();
    prepared
}

fn confirm(ctx: &GpuContext, prepared: &[Arc<PreparedPblSurface>; 2]) {
    for analysis in prepared {
        pollster::block_on(analysis.release_native_uploads(ctx)).unwrap();
    }
}

fn winds(ctx: &GpuContext, weather: &Weather) -> PreparedWinds {
    prepared_vector(
        ctx,
        weather.snapshots.each_ref(),
        weather.runtimes.each_ref(),
        0,
    )
}

/// The PBL grids of a bracket, without a driver.
fn upload(ctx: &GpuContext, snapshots: &[Snapshot; 2]) -> CanonicalPblSurface {
    let weather = Weather::of(snapshots.clone());
    let (uv, _) = winds(ctx, &weather);
    let prepared = submit_derivations(ctx, &weather, &uv, &PblSurfacePreparer::new(ctx));
    confirm(ctx, &prepared);
    let sources = weather.snapshots.each_ref().map(|s| s.bind().unwrap());
    let validated = ValidatedPblSurface::new(&sources, &uv, prepared).unwrap();
    CanonicalPblSurface::upload(ctx, &sources, &validated, None).unwrap()
}

fn derived(ctx: &GpuContext, surface: &CanonicalPblSurface) -> [PblState; 2] {
    let read = |pbl: &Arc<PreparedPblSurface>| pollster::block_on(pbl.read_grids(ctx)).unwrap();
    surface.prepared().each_ref().map(read)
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
    let surface = upload(&ctx, &snapshots);
    let analyses = derived(&ctx, &surface);
    for (index, (snapshot, state)) in snapshots.iter().zip(&analyses).enumerate() {
        let (expected, selection) = Lanes::of(snapshot).derive(&ctx, false);
        assert_eq!(bits(state), bits(&expected), "analysis {index}");
        let prepared = &surface.prepared()[index];
        let own = pollster::block_on(prepared.read_selection(&ctx)).unwrap();
        assert_eq!(own, selection);
        for (cell, stress) in (0..CELLS).map(|c| (c, STRESSES[(c + index) % STRESSES.len()][2])) {
            let at = [cell % SHAPE.0, cell / SHAPE.0];
            let selected = selection[at[0] * SHAPE.1 + at[1]];
            let flux = surface_value(FieldId::SensibleHeatFlux, cell, index);
            assert_eq!(selected.iterations, if flux > 0.0 { 3 } else { 1 });
            assert_eq!(state.sshf[at].to_bits(), flux.to_bits());
            let radiation = surface_value(FieldId::SurfaceSolarRadiation, cell, index);
            assert_eq!(state.ssr[at].to_bits(), radiation.to_bits());
            let exact = f64::from(stress / 64.0);
            assert!((f64::from(state.surfstr[at]) - exact).abs() <= 1.0e-6 * exact);
        }
    }
    for offset in [0, TIMESTEP_SECONDS, 2048, 3072, SPAN_SECONDS] {
        let state = canonical_state(&ctx, &surface, &snapshots[0], offset);
        assert_interpolated(&state, &analyses, offset);
        if offset == 0 || offset == SPAN_SECONDS {
            let analysis = &analyses[usize::from(offset > 0)];
            let (mut state, mut analysis) = (bits(&state), bits(analysis));
            // The mixing height is the larger one of the bracket at every time.
            (state[2], analysis[2]) = (Vec::new(), Vec::new());
            assert_eq!(state, analysis, "analysis at {offset} s");
        }
    }
    let after = derived(&ctx, &surface);
    assert_eq!(after.map(|s| bits(&s)), analyses.each_ref().map(bits));
    let mut regimes = [0; 3];
    for (oli, flux) in analyses.iter().flat_map(|s| s.oli.iter().zip(&s.sshf)) {
        regimes[usize::from(*flux < 0.0) + 2 * usize::from(*flux > 0.0)] += 1;
        assert_eq!(*oli > 0.0, *flux <= 0.0);
    }
    assert!(
        regimes.iter().all(|count| *count > 0),
        "neutral, stable, unstable: {regimes:?}"
    );
    println!(
        "PBL-SURFACE-667: {}",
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
    let surface = upload(&ctx, &snapshots);
    let middle = SPAN_SECONDS / 2;
    let derived_first = canonical_state(&ctx, &surface, &snapshots[0], middle);
    assert_interpolated(&derived_first, &derived(&ctx, &surface), middle);

    // The other order: blend the fluxes and derive once.
    let mut blended = Lanes::of(&snapshots[0]);
    for lane in &mut blended.surface {
        (lane[0], lane[2]) = (0.34, 0.0);
    }
    let (blended_first, _) = blended.derive(&ctx, false);
    // It sees a neutral column without convection.
    let neutral = 1.0 / 9999.0;
    for oli in &blended_first.oli {
        assert!((f64::from(*oli) - neutral).abs() <= 1.0e-6 * neutral);
    }
    assert!(blended_first.wstar.iter().all(|value| *value == 0.0));
    // The original order keeps half of the convective velocity and the unstable sign: the larger
    // u* of the stable analysis makes its 1/L smaller by a factor of 64.
    assert!(derived_first.wstar.iter().all(|value| *value > 0.25));
    assert!(derived_first.oli.iter().all(|value| *value < 0.0));
    let ratio = f64::from(derived_first.ustar[[0, 0]]) / f64::from(blended_first.ustar[[0, 0]]);
    let expected = 0.5 / 0.34_f64.sqrt();
    assert!(
        (ratio - expected).abs() <= DEFAULT_REL_TOL * expected,
        "ratio {ratio}, expected {expected}"
    );
}

/// The test prescribes heights of which each analysis has the larger one in some cells.
#[test]
fn test_pbl_surface_mixing_height_is_the_larger_analysis_at_every_time() {
    let ctx = pollster::block_on(GpuContext::new()).expect("required WGSL adapter");
    let snapshots = [0, 1].map(pbl_snapshot);
    let surface = upload(&ctx, &snapshots);
    let heights: [Vec<f32>; 2] = [
        (0..CELLS).map(|cell| 100.0 + 90.0 * cell as f32).collect(),
        (0..CELLS).map(|cell| 2900.0 - 85.0 * cell as f32).collect(),
    ];
    for (prepared, heights) in surface.prepared().iter().zip(&heights) {
        let words = bytemuck::cast_slice(heights);
        ctx.queue.write_buffer(&prepared.grids().hmix, 0, words);
    }
    let expected: Vec<_> = heights[0]
        .iter()
        .zip(&heights[1])
        .map(|(lower, upper)| lower.max(*upper))
        .collect();
    assert!(expected != heights[0] && expected != heights[1]);
    for offset in [0, TIMESTEP_SECONDS, 3072, SPAN_SECONDS] {
        let state = canonical_state(&ctx, &surface, &snapshots[0], offset);
        assert!(state.hmix.iter().eq(&expected), "heights at {offset} s");
    }
}

fn refusal(snapshot: &Snapshot) -> MeteorologyCompositionError {
    require_pbl_fields(snapshot).expect_err("the analysis must be refused")
}

/// Every input is required explicitly, also those that the winds and the geometry need anyway.
#[test]
fn test_pbl_surface_refuses_a_missing_or_foreign_analysis() {
    let ctx = pollster::block_on(GpuContext::new()).expect("required WGSL adapter");
    let weather = Weather::new();
    let (uv, _) = winds(&ctx, &weather);
    let view = weather.runtimes[0].runtime_view().unwrap();
    let owner = Arc::clone(&uv[0]);
    let columns =
        SharedHeightDensitySource::upload(&ctx, &weather.snapshots[0], view, owner).unwrap();
    for id in PBL_SURFACE_FIELDS {
        let mut snapshot = weather.snapshots[0].clone();
        snapshot.fields.retain(|field| field.id != id);
        let error = PblSurfaceSource::upload(&ctx, &snapshot, &columns).err();
        assert!(
            matches!(
                error,
                Some(MeteorologyCompositionError::Contract(ContractError::MissingRequiredField(
                    missing
                ))) if missing == id
            ),
            "{id:?}: {error:?}"
        );
    }
    let error = PblSurfaceSource::upload(&ctx, &weather.snapshots[1], &columns).err();
    assert!(
        matches!(error, Some(MeteorologyCompositionError::Incompatible(_))),
        "{error:?}"
    );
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
        let mut snapshot = pbl_snapshot(0);
        for id in absent {
            field_mut(&mut snapshot, *id).values.fill(-0.0);
        }
        let error = refusal(&snapshot);
        assert!(
            matches!(error, MeteorologyCompositionError::Missing(_)),
            "{absent:?}: {error}"
        );
    }
}

/// An invalid stress must not become a zero, which is a value (#649, Z-3).
#[test]
fn test_pbl_surface_refuses_an_invalid_stress() {
    for id in [
        FieldId::SurfaceStressEastward,
        FieldId::SurfaceStressNorthward,
    ] {
        for value in [f32::NAN, f32::INFINITY] {
            let mut snapshot = pbl_snapshot(1);
            field_mut(&mut snapshot, id).values[13] = value;
            let required = Requirements {
                required_fields: PBL_SURFACE_FIELDS.into_iter().collect(),
            };
            assert!((&snapshot).require_valid(&required).is_err(), "{id:?}");
        }
        // Finite, but its square is not.
        let mut snapshot = pbl_snapshot(1);
        field_mut(&mut snapshot, id).values[13] = 2.0e19;
        (&snapshot).bind().unwrap();
        let error = refusal(&snapshot);
        assert!(
            matches!(error, MeteorologyCompositionError::Unsupported(_)),
            "{id:?}: {error}"
        );
    }
}

#[test]
fn test_pbl_surface_refuses_interval_means() {
    let mut snapshot = pbl_snapshot(0);
    let time = &mut field_mut(&mut snapshot, FieldId::SensibleHeatFlux).time;
    time.kind = TemporalKind::IntervalMean;
    time.interval_start_epoch_seconds = Some(time.valid_time_epoch_seconds - 3600);
    time.interval_end_epoch_seconds = Some(time.valid_time_epoch_seconds);
    let error = refusal(&snapshot);
    assert!(
        matches!(error, MeteorologyCompositionError::Unsupported(_)),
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

    /// Bracket with derived PBL grids and air density, as a stream delivers it.
    fn bracket(&self, ctx: &GpuContext) -> CanonicalMeteorologyBracket<'_> {
        let (uv, w) = winds(ctx, self);
        let density = self.density(ctx, &uv);
        self.bracket_without_density(ctx, uv, w)
            .with_air_density(density)
            .unwrap()
    }

    fn bracket_without_density(
        &self,
        ctx: &GpuContext,
        uv: [Arc<PreparedSharedHeightUv>; 2],
        w: [Arc<PreparedSharedHeightW>; 2],
    ) -> CanonicalMeteorologyBracket<'_> {
        let prepared = submit_derivations(ctx, self, &uv, &PblSurfacePreparer::new(ctx));
        confirm(ctx, &prepared);
        self.plain_bracket(uv, w)
            .with_pbl_surface(prepared)
            .unwrap()
    }

    fn density(
        &self,
        ctx: &GpuContext,
        uv: &[Arc<PreparedSharedHeightUv>; 2],
    ) -> [Arc<PreparedSharedHeightDensity>; 2] {
        prepared_density(ctx, self.snapshots.each_ref(), self.runtimes.each_ref(), uv)
    }

    fn plain_bracket(
        &self,
        uv: [Arc<PreparedSharedHeightUv>; 2],
        w: [Arc<PreparedSharedHeightW>; 2],
    ) -> CanonicalMeteorologyBracket<'_> {
        let views = self.runtimes.each_ref().map(|r| r.runtime_view().unwrap());
        CanonicalMeteorologyBracket::from_shared_height_vector(
            self.snapshots.each_ref(),
            views,
            uv,
            w,
        )
        .unwrap()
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

/// Forward driver that releases its particles in cell (3, 1) in the first step.
fn forward_driver(ctx: Arc<GpuContext>) -> ForwardTimeLoopDriver {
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
    pollster::block_on(ForwardTimeLoopDriver::new_on_context(
        ctx,
        config,
        &releases,
        &species,
        grid(),
        PARTICLES,
        ForwardTimeLoopMode::Standard,
    ))
    .expect("required forward WGSL adapter")
}

fn run_forward(weather: &Weather, surfaces: &[SurfaceFields; 2]) -> States {
    let ctx = pollster::block_on(GpuContext::new()).expect("required WGSL adapter");
    let mut driver = forward_driver(Arc::new(ctx));
    let mut slot = CanonicalMeteorologySlot::default();
    let source = weather.bracket(driver.meteorology_context());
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
        "PBL-SURFACE-667 forward: {}",
        json!(GpuAdapterEvidence::from_context(
            driver.meteorology_context()
        ))
    );
    states
}

fn backward_driver() -> BackwardTimeLoopDriver {
    pollster::block_on(BackwardTimeLoopDriver::new_with_prescribed_test_receptors(
        backward_config(),
        grid(),
        PARTICLES,
    ))
    .expect("required backward WGSL adapter")
}

/// The same run with the production start, which the driver refuses (#650, #113).
fn backward_driver_with_production_start() -> BackwardTimeLoopDriver {
    pollster::block_on(BackwardTimeLoopDriver::new(
        backward_config(),
        grid(),
        PARTICLES,
    ))
    .expect("required backward WGSL adapter")
}

fn backward_config() -> BackwardTimeLoopConfig {
    let start = SPAN_SECONDS;
    BackwardTimeLoopConfig {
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
    }
}

fn run_backward(weather: &Weather, surfaces: &[SurfaceFields; 2]) -> States {
    let mut driver = backward_driver();
    let mut slot = CanonicalMeteorologySlot::default();
    let source = weather.bracket(driver.meteorology_context());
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

/// Both production drivers use the canonical grids only, interpolated to the time of each step.
#[test]
fn test_pbl_surface_drivers_derive_from_the_canonical_fields_only() {
    let weather = Weather::new();
    let foreign = [foreign_surface(), foreign_surface()];
    let absent = [0, 1].map(|_| SurfaceFields::zeros(SHAPE.0, SHAPE.1));
    let ctx = pollster::block_on(GpuContext::new()).expect("required WGSL adapter");
    let surface = upload(&ctx, &weather.snapshots);
    let forward = (run_forward as fn(&_, &_) -> States, 0, 1);
    let backward = (run_backward as fn(&_, &_) -> States, SPAN_SECONDS, -1);
    for (run, start, direction) in [forward, backward] {
        let canonical = run(&weather, &foreign);
        assert!(
            canonical == run(&weather, &absent),
            "the host fields have an influence"
        );
        assert_eq!(canonical.len(), STEPS);
        for (step, (_, pbl)) in (0..).zip(&canonical) {
            let offset = start + direction * step * TIMESTEP_SECONDS;
            let expected = canonical_state(&ctx, &surface, &weather.snapshots[0], offset);
            assert!(*pbl == bits(&expected), "PBL grids of step {step}");
        }
        assert_ne!(canonical[STEPS - 2].0, canonical[STEPS - 1].0);
    }
}

#[test]
fn test_pbl_surface_exists_only_on_request() {
    let driver = super::wind_qualification_tests::driver();
    let ctx = driver.meteorology_context();
    let weather = Weather::new();
    let (uv, w) = winds(ctx, &weather);
    let plain = weather.plain_bracket(uv.clone(), w);
    let identity = serde_json::to_value(plain.identity()).unwrap();
    assert!(identity.get("pbl_surface").is_none());

    let preparer = PblSurfacePreparer::new(ctx);
    let prepared = submit_derivations(ctx, &weather, &uv, &preparer);
    // Without the status of every column the grids are not usable.
    let error = plain.clone().with_pbl_surface(prepared.clone()).err();
    assert!(
        matches!(
            error,
            Some(MeteorologyCompositionError::IncompletePreparation(_))
        ),
        "{error:?}"
    );
    confirm(ctx, &prepared);
    // Grids from other owners with equal bytes, and in the wrong order.
    let (other_uv, _) = winds(ctx, &weather);
    let other = submit_derivations(ctx, &weather, &other_uv, &preparer);
    confirm(ctx, &other);
    let [lower, upper] = prepared.clone();
    for wrong in [other, [upper, lower]] {
        let error = plain.clone().with_pbl_surface(wrong).err();
        assert!(
            matches!(error, Some(MeteorologyCompositionError::Incompatible(_))),
            "{error:?}"
        );
    }
    let requested = plain.clone().with_pbl_surface(prepared).unwrap();
    assert_eq!(requested.identity().pbl_surface, Some(PBL_SURFACE_FIELDS));

    let mut slot = CanonicalMeteorologySlot::default();
    let mut prepare = |bracket| {
        let prepared = driver.prepare_canonical_meteorology(bracket, &mut slot);
        prepared.map(|p| (p.reused, Arc::clone(p.resources())))
    };
    let (_, without) = prepare(plain.clone()).unwrap();
    assert!(without.pbl_surface().is_none());
    assert!(CanonicalPblSurface::analyses(without.pbl_surface()).is_err());
    assert!(!without.drives_pbl(true).unwrap() && !without.drives_pbl(false).unwrap());
    let (reused, with) = prepare(requested.clone()).unwrap();
    assert!(!reused && with.pbl_surface().is_some());
    assert!(prepare(requested).unwrap().0, "one adoption per bracket");
    let analyses = CanonicalPblSurface::analyses(with.pbl_surface()).unwrap();
    assert_eq!(
        analyses.valid_epoch_seconds,
        [START_SECONDS, START_SECONDS + SPAN_SECONDS]
    );
    assert_eq!(*analyses.grid, weather.snapshots[1].horizontal_grid);
    for (grids, prepared) in analyses
        .values
        .iter()
        .zip(with.pbl_surface().unwrap().prepared())
    {
        assert!(std::ptr::eq(*grids, prepared.grids()));
    }
    assert!(with.drives_pbl(true).unwrap());
    // The host replacement of the kernel is refused and does not read other fields instead.
    let error = TimeLoopError::from(with.drives_pbl(false).unwrap_err());
    assert!(error.to_string().contains("FLEXPART_GPU_PBL_CPU"));
}

/// Analyses from memory. The stream does everything else as in production.
struct Memory {
    timeline: WeatherTimeline,
    snapshots: Vec<Snapshot>,
}

impl Memory {
    fn new(mut snapshots: Vec<Snapshot>) -> Self {
        let epochs = (0..snapshots.len()).map(|i| START_SECONDS + SPAN_SECONDS * i as i64);
        // The stream requires the time of the analysis for every field, also for the orography.
        for (snapshot, epoch) in snapshots.iter_mut().zip(epochs.clone()) {
            for field in &mut snapshot.fields {
                field.time.valid_time_epoch_seconds = epoch;
            }
        }
        Self {
            timeline: WeatherTimeline::new(epochs.collect(), SPAN_SECONDS).unwrap(),
            snapshots,
        }
    }
}

impl WeatherSource for Memory {
    fn timeline(&self) -> &WeatherTimeline {
        &self.timeline
    }

    fn read(&mut self, index: usize) -> Result<WeatherInput, WeatherReadError> {
        let snapshot = self.snapshots[index].clone();
        let interface_motion = native_motion(&snapshot, "#667 declared synthetic geometry");
        Ok(WeatherInput {
            snapshot,
            interface_motion,
        })
    }
}

fn stream(ctx: &Arc<GpuContext>, snapshots: Vec<Snapshot>) -> WeatherStream<Memory> {
    let end = START_SECONDS + SPAN_SECONDS * (snapshots.len() as i64 - 1);
    let source = Memory::new(snapshots);
    pollster::block_on(WeatherStream::new(
        Arc::clone(ctx),
        source,
        START_SECONDS,
        end,
    ))
    .unwrap()
}

/// The native weather stream derives each analysis once, and the forward driver moves its particles
/// with the grids of two consecutive brackets.
#[test]
fn test_pbl_surface_forward_run_on_the_weather_stream() {
    let ctx = Arc::new(pollster::block_on(GpuContext::new()).expect("required WGSL adapter"));
    let mut driver = forward_driver(Arc::clone(&ctx));
    let snapshots: Vec<_> = (0..3).map(pbl_snapshot).collect();
    let stream = stream(&ctx, snapshots.clone()).with_pbl_surface().unwrap();
    let mut stream = pollster::block_on(stream.with_air_density()).unwrap();
    let foreign = [foreign_surface(), foreign_surface()];
    let wind = unused_wind();
    let mut analyses: Vec<Arc<PreparedPblSurface>> = Vec::new();
    let mut slot = CanonicalMeteorologySlot::default();
    let bracket = pollster::block_on(stream.next_bracket()).unwrap().unwrap();
    for analysis in bracket.analyses() {
        analyses.push(Arc::clone(analysis.pbl_surface().unwrap()));
    }
    let prepared = driver
        .prepare_canonical_meteorology(bracket.canonical().unwrap(), &mut slot)
        .unwrap();
    let owners = Arc::clone(prepared.resources());
    drop(prepared);
    let met = with_host_fields(&owners, &wind, &foreign);
    let mut heights = Vec::new();
    for step in 0..STEPS {
        pollster::block_on(driver.run_timestep(&met, &ForwardStepForcing::default())).unwrap();
        let surface = owners.pbl_surface().unwrap();
        let time = step as i64 * TIMESTEP_SECONDS;
        let expected = canonical_state(&ctx, surface, &snapshots[0], time);
        let pbl = pollster::block_on(driver.test_pbl_state());
        assert_eq!(bits(&pbl), bits(&expected), "step {step}");
        let particles = pollster::block_on(driver.test_raw_particles());
        assert!(particles.iter().all(|p| p.pos_z.is_finite()));
        heights.push(
            particles
                .iter()
                .map(|p| p.pos_z.to_bits())
                .collect::<Vec<_>>(),
        );
    }
    assert_ne!(heights[STEPS - 2], heights[STEPS - 1]);
    pollster::block_on(driver.run_timestep(&met, &ForwardStepForcing::default())).unwrap();
    pollster::block_on(driver.finalize()).unwrap();
    drop((owners, slot));
    drop(bracket);

    let bracket = pollster::block_on(stream.next_bracket()).unwrap().unwrap();
    let [middle, last] = bracket.analyses();
    assert!(
        Arc::ptr_eq(middle.pbl_surface().unwrap(), &analyses[1]),
        "the analysis of both brackets is derived once"
    );
    analyses.push(Arc::clone(last.pbl_surface().unwrap()));
    assert_eq!(stream.records().len(), 3);
    for (snapshot, prepared) in snapshots.iter().zip(&analyses) {
        let (expected, _) = Lanes::of(snapshot).derive(&ctx, false);
        let state = pollster::block_on(prepared.read_grids(&ctx)).unwrap();
        assert_eq!(bits(&state), bits(&expected));
    }
    println!(
        "PBL-SURFACE-667 stream: {}",
        json!({"adapter": GpuAdapterEvidence::from_context(&ctx), "derived_analyses": analyses.len(),
               "identity": analyses[0].identity()})
    );
}

/// A column without a stable layer has no height. The run ends before any particle exists.
#[test]
fn test_pbl_surface_stream_ends_at_a_column_without_a_stable_layer() {
    let ctx = Arc::new(pollster::block_on(GpuContext::new()).expect("required WGSL adapter"));
    let mut snapshots: Vec<_> = (0..2).map(pbl_snapshot).collect();
    // From the top: every layer is unstable, and the ground is the warmest.
    for (level, value) in [200.0, 240.0, 270.0].into_iter().enumerate() {
        field_mut(&mut snapshots[1], FieldId::Temperature).values[level * CELLS + 11] = value;
    }
    let plain = pollster::block_on(stream(&ctx, snapshots.clone()).next_bracket());
    assert!(
        plain.unwrap().is_some(),
        "the winds of this analysis are valid"
    );

    let mut requested = stream(&ctx, snapshots).with_pbl_surface().unwrap();
    let error = pollster::block_on(requested.next_bracket()).err().unwrap();
    assert!(error.to_string().contains("no stable layer"), "{error}");
    let again = pollster::block_on(requested.next_bracket()).err();
    assert!(matches!(again, Some(WeatherError::Failed)), "{again:?}");
}

#[test]
fn test_pbl_surface_stream_requires_its_fields_and_an_early_request() {
    let ctx = Arc::new(pollster::block_on(GpuContext::new()).expect("required WGSL adapter"));
    let mut snapshots: Vec<_> = (0..2).map(pbl_snapshot).collect();
    let mut late = stream(&ctx, snapshots.clone());
    drop(pollster::block_on(late.next_bracket()).unwrap());
    let error = late.with_pbl_surface().err();
    assert!(matches!(error, Some(WeatherError::LatePblRequest)));

    for snapshot in &mut snapshots {
        let fields = &mut snapshot.fields;
        fields.retain(|field| field.id != FieldId::SurfaceSolarRadiation);
    }
    // Without the request the stream needs no surface flux.
    let plain = pollster::block_on(stream(&ctx, snapshots.clone()).next_bracket());
    assert!(plain.unwrap().is_some());
    let mut requested = stream(&ctx, snapshots).with_pbl_surface().unwrap();
    let error = pollster::block_on(requested.next_bracket()).err().unwrap();
    assert!(
        matches!(
            error,
            WeatherError::Preparation {
                source: MeteorologyCompositionError::Contract(ContractError::MissingRequiredField(
                    FieldId::SurfaceSolarRadiation
                )),
                ..
            }
        ),
        "{error}"
    );
}

/// Both requests share one upload of temperature and humidity, and a cached analysis keeps its grids.
#[test]
fn test_pbl_surface_with_density_and_cache() {
    use crate::simulation::{cohort_plan::MeteorologyResidency, weather::WeatherMemory};
    let ctx = Arc::new(pollster::block_on(GpuContext::new()).expect("required WGSL adapter"));
    let snapshots: Vec<_> = (0..3).map(pbl_snapshot).collect();
    let alone = pollster::block_on(
        stream(&ctx, snapshots.clone())
            .with_pbl_surface()
            .unwrap()
            .next_bracket(),
    )
    .unwrap()
    .unwrap();
    let requested = pollster::block_on(stream(&ctx, snapshots).with_air_density()).unwrap();
    let mut both = requested.with_pbl_surface().unwrap();
    both.set_cache_budget(WeatherMemory {
        host_bytes: u64::MAX,
        gpu_bytes: u64::MAX,
    })
    .unwrap();
    let mut passes = Vec::new();
    for _ in 0..2 {
        let mut words = Vec::new();
        while let Some(bracket) = pollster::block_on(both.next_bracket()).unwrap() {
            let canonical = bracket.canonical().unwrap();
            assert!(canonical.identity().density.is_some());
            assert!(canonical.identity().pbl_surface.is_some());
            for analysis in bracket.analyses() {
                let grids = analysis.pbl_surface().unwrap().read_grids(&ctx);
                words.push(bits(&pollster::block_on(grids).unwrap()));
            }
        }
        both.restart().unwrap();
        passes.push(words);
    }
    assert_eq!(passes[0], passes[1]);
    assert_eq!(both.cache_statistics().total.hits, 3);
    for (analysis, words) in alone.analyses().iter().zip(&passes[0]) {
        let grids = analysis.pbl_surface().unwrap().read_grids(&ctx);
        assert_eq!(bits(&pollster::block_on(grids).unwrap()), *words);
        // The plan counts the same bytes: one analysis more fits, and one byte less does not.
        let bytes = analysis.memory().gpu_bytes;
        let cached = |gpu_bytes| {
            let met = MeteorologyResidency::shared_bracket(SHAPE.0 as u32, SHAPE.1 as u32, 4);
            let budget = WeatherMemory {
                host_bytes: 1,
                gpu_bytes,
            };
            let planned = met.with_pbl_surface().with_weather_cache(budget, 9);
            planned.unwrap().cached_analyses
        };
        assert_eq!([cached(bytes), cached(bytes - 1)], [1, 0]);
    }
    let held = Arc::clone(alone.analyses()[0].pbl_surface().unwrap());
    assert!(held.is_confirmed());
}

#[path = "calcpar_oracle_tests.rs"]
mod calcpar_oracle_tests;
#[path = "standard_native_tests.rs"]
mod standard_native_tests;
#[path = "turbulence_density_tests.rs"]
mod turbulence_density_tests;
#[path = "zero_stress_fill_tests.rs"]
mod zero_stress_fill_tests;

/// Write one value into every node of u*, w*, 1/L or mixing height (0 to 3) of the given analyses.
fn overwrite_grids(
    ctx: &GpuContext,
    owners: &CanonicalMeteorologyResources<'_>,
    analyses: &[usize],
    (grid, value): (usize, f32),
) {
    let prepared = owners.pbl_surface().unwrap().prepared();
    for analysis in analyses {
        let grids = prepared[*analysis].grids();
        let target = [&grids.ustar, &grids.wstar, &grids.oli, &grids.hmix][grid];
        ctx.queue
            .write_buffer(target, 0, bytemuck::cast_slice(&[value; CELLS]));
    }
}

/// Remove the mixing heights of both analyses, as a derivation that failed would leave them.
fn spoil_mixing_heights(ctx: &GpuContext, owners: &CanonicalMeteorologyResources<'_>) {
    overwrite_grids(ctx, owners, &[0, 1], (3, f32::NAN));
}

/// Words of the permit after the last step: finished workgroups and the refusal of the gate.
fn permit(ctx: &GpuContext, sampling: Option<&TurbulenceSampling>) -> Vec<u32> {
    let permit = sampling.expect("a step with turbulence").test_permit();
    pollster::block_on(crate::gpu::download_buffer_typed(ctx, permit, 2, "permit")).unwrap()
}

/// A refused step of the forward run ends it before the ledger, an output or the host copy reads the
/// particles (#113 P6).
///
/// The source emits all particles at the start of the second step. The first case refuses that step,
/// so it covers new particles, and the second case the step after it.
#[test]
fn test_pbl_sample_refusal_ends_forward_run_without_result() {
    for accepted_steps in [1, 2] {
        check_forward_refusal(accepted_steps);
    }
}

fn check_forward_refusal(accepted_steps: usize) {
    let weather = Weather::new();
    let ctx = pollster::block_on(GpuContext::new()).expect("required WGSL adapter");
    let mut driver = forward_driver(Arc::new(ctx));
    let mut slot = CanonicalMeteorologySlot::default();
    let source = weather.bracket(driver.meteorology_context());
    let prepared = driver
        .prepare_canonical_meteorology(source, &mut slot)
        .unwrap();
    let owners = Arc::clone(prepared.resources());
    drop(prepared);
    let (wind, absent) = (
        unused_wind(),
        [0, 1].map(|_| SurfaceFields::zeros(SHAPE.0, SHAPE.1)),
    );
    let met = with_host_fields(&owners, &wind, &absent);
    let forcing = ForwardStepForcing::default();
    let state = |driver: &ForwardTimeLoopDriver| {
        let sampling = driver.test_turbulence_sampling();
        permit(driver.meteorology_context(), sampling)
    };
    for _ in 0..accepted_steps {
        pollster::block_on(driver.run_timestep(&met, &forcing)).unwrap();
    }
    let accepted = pollster::block_on(driver.test_raw_particles());
    assert_eq!(state(&driver), [1, 0]);
    // A slot without a release holds zeros.
    let is_empty = |particle: &Particle| bytemuck::bytes_of(particle).iter().all(|b| *b == 0);
    let present = accepted
        .iter()
        .filter(|particle| !is_empty(particle))
        .count();
    assert_eq!(present, if accepted_steps == 1 { 0 } else { PARTICLES });
    assert_eq!(accepted.iter().filter(|p| p.is_active()).count(), present);

    spoil_mixing_heights(driver.meteorology_context(), &owners);
    // The step itself or the confirmation at the next one returns the verdict of the device.
    let refused = pollster::block_on(driver.run_timestep(&met, &forcing));
    assert_eq!(state(&driver), [1, 1]);
    let after = pollster::block_on(driver.test_raw_particles());
    assert_eq!(after.len(), accepted.len());
    let mut new = 0;
    for (before, after) in accepted.iter().zip(&after) {
        assert!(!after.is_active(), "no output or transport may use it");
        if is_empty(before) {
            // Released in the refused step: stopped where it entered, without turbulence.
            assert_eq!([after.turb_u, after.turb_v, after.turb_w], [0.0; 3]);
            assert_eq!([after.vel_u, after.vel_v, after.vel_w], [0.0; 3]);
            assert!(after.mass[0] > 0.0, "a particle of the release");
            new += 1;
        } else {
            let mut expected = *before;
            expected.flags &= !crate::particles::FLAG_ACTIVE;
            assert_eq!(bytemuck::bytes_of(&expected), bytemuck::bytes_of(after));
        }
    }
    assert_eq!(new, PARTICLES - present);
    let shape = crate::gpu::ConcentrationGridShape {
        nx: SHAPE.0,
        ny: SHAPE.1,
        nz: 1,
    };
    let output =
        pollster::block_on(driver.accumulate_concentration_grid(shape, Default::default()));
    assert!(output.is_err(), "concentration");
    let balance = pollster::block_on(driver.download_mass_ledger_balance());
    let ledger_step = pollster::block_on(driver.download_mass_ledger_step());
    assert!(balance.is_err() && ledger_step.is_err(), "mass balance");
    // Without a readback in each step the host learns of the failure at the end (#511). Until then it
    // submits steps, which must not move or revive a particle.
    let next = pollster::block_on(driver.run_timestep(&met, &forcing));
    let later = pollster::block_on(driver.test_raw_particles());
    assert_eq!(
        bytemuck::cast_slice::<_, u8>(&after),
        bytemuck::cast_slice::<_, u8>(&later),
        "a step after the refused one"
    );
    let end = pollster::block_on(driver.sync_particle_store()).unwrap_err();
    println!(
        "PBL-REFUSAL-113 forward after {accepted_steps} steps, {new} new particles: step ok {}, \
         next step ok {}, end {end:?}",
        refused.is_ok(),
        next.is_ok()
    );
    assert!(
        matches!(
            end,
            TimeLoopError::MassLedgerRejected { step, .. }
                | TimeLoopError::TurbulentReleaseStepRejected { step }
                if step as usize == accepted_steps
        ),
        "the refused step is reported: {end}"
    );
    assert!(pollster::block_on(driver.finalize()).is_err());
    assert!(pollster::block_on(driver.run_timestep(&met, &forcing)).is_err());
    assert_eq!(driver.particle_store().active_count(), 0, "host copy");
}

/// The backward run publishes a step only after its checks, so a refused step changes nothing.
#[test]
fn test_pbl_sample_refusal_ends_backward_run_without_result() {
    let weather = Weather::new();
    let mut driver = backward_driver();
    let mut slot = CanonicalMeteorologySlot::default();
    let source = weather.bracket(driver.meteorology_context());
    let prepared = driver
        .prepare_canonical_meteorology(source, &mut slot)
        .unwrap();
    let owners = Arc::clone(prepared.resources());
    drop(prepared);
    let (wind, absent) = (
        unused_wind(),
        [0, 1].map(|_| SurfaceFields::zeros(SHAPE.0, SHAPE.1)),
    );
    let met = with_host_fields(&owners, &wind, &absent);
    let forcing = ForwardStepForcing::default();
    pollster::block_on(driver.run_timestep(&met, &forcing)).unwrap();
    let accepted = pollster::block_on(driver.test_raw_particles());
    assert!(
        accepted.iter().any(Particle::is_active),
        "a moving particle"
    );
    let host = driver.particle_store().as_slice().to_vec();
    spoil_mixing_heights(driver.meteorology_context(), &owners);
    for attempt in ["refused step", "later step"] {
        let error = pollster::block_on(driver.run_timestep(&met, &forcing)).expect_err(attempt);
        println!("PBL-REFUSAL-113 backward, {attempt}: {error}");
        assert_eq!(
            permit(
                driver.meteorology_context(),
                driver.test_turbulence_sampling()
            )[1],
            1,
            "{attempt}"
        );
        assert_eq!(
            bytemuck::cast_slice::<_, u8>(&accepted),
            bytemuck::cast_slice::<_, u8>(&pollster::block_on(driver.test_raw_particles())),
            "{attempt}"
        );
        assert_eq!(
            bytemuck::cast_slice::<_, u8>(&host),
            bytemuck::cast_slice::<_, u8>(driver.particle_store().as_slice()),
            "{attempt}"
        );
    }
}

/// Each invalid value in one analysis ends both canonical runs without a moved particle (#668).
///
/// The state of the turbulence takes part in the same check: a velocity that is not finite, and in
/// the backward run an overflow of finite values that only the second stage of the kernel sees.
#[test]
fn test_pbl_sample_invalid_values_end_both_canonical_runs() {
    use crate::gpu::turbulence_inputs::INVALID_PBL_VALUES;
    use crate::simulation::timeloop::{LedgerFault, TEST_LEDGER_FAULT};
    const TURB_U: usize = 13;
    const TURB_W: usize = 15;
    assert_eq!(std::mem::offset_of!(Particle, turb_u), 4 * TURB_U);
    assert_eq!(std::mem::offset_of!(Particle, turb_w), 4 * TURB_W);
    enum Fault {
        Grid(usize, (usize, f32)),
        Velocity(usize, f32),
    }
    let faults = INVALID_PBL_VALUES
        .iter()
        .enumerate()
        .map(|(index, invalid)| Fault::Grid(index % 2, *invalid))
        .chain([
            Fault::Velocity(TURB_U, f32::NAN),
            Fault::Velocity(TURB_W, f32::NAN),
            Fault::Velocity(TURB_W, 3.0e38),
        ]);
    let weather = Weather::new();
    let (wind, absent) = (
        unused_wind(),
        [0, 1].map(|_| SurfaceFields::zeros(SHAPE.0, SHAPE.1)),
    );
    let forcing = ForwardStepForcing::default();
    let still = |before: &[Particle], after: &[Particle], label: &str| {
        for (before, after) in before.iter().zip(after) {
            assert_eq!([before.cell_x, before.cell_y], [after.cell_x, after.cell_y]);
            let place = |p: &Particle| [p.pos_x, p.pos_y, p.pos_z, p.mass[0]].map(f32::to_bits);
            assert_eq!(place(before), place(after), "{label}");
        }
    };
    for fault in faults {
        let label = match &fault {
            Fault::Grid(analysis, invalid) => format!("analysis {analysis}, grid {invalid:?}"),
            Fault::Velocity(word, value) => format!("particle word {word} = {value}"),
        };
        let ctx = Arc::new(pollster::block_on(GpuContext::new()).expect("required WGSL adapter"));
        let mut driver = forward_driver(ctx);
        let mut slot = CanonicalMeteorologySlot::default();
        let source = weather.bracket(driver.meteorology_context());
        let prepared = driver
            .prepare_canonical_meteorology(source, &mut slot)
            .unwrap();
        let owners = Arc::clone(prepared.resources());
        drop(prepared);
        let met = with_host_fields(&owners, &wind, &absent);
        pollster::block_on(driver.run_timestep(&met, &forcing)).unwrap();
        if let Fault::Velocity(word, value) = &fault {
            TEST_LEDGER_FAULT.set(Some(LedgerFault::ParticleWord {
                slots: [0, 0],
                word: *word,
                bits: value.to_bits(),
            }));
        }
        pollster::block_on(driver.run_timestep(&met, &forcing)).unwrap();
        let before = pollster::block_on(driver.test_raw_particles());
        assert!(before[0].is_active(), "{label}");
        if let Fault::Grid(analysis, invalid) = &fault {
            overwrite_grids(
                driver.meteorology_context(),
                &owners,
                &[*analysis],
                *invalid,
            );
        }
        let _ = pollster::block_on(driver.run_timestep(&met, &forcing));
        let after = pollster::block_on(driver.test_raw_particles());
        if matches!(fault, Fault::Grid(..)) {
            still(&before, &after, &label);
        }
        assert!(
            pollster::block_on(driver.sync_particle_store()).is_err(),
            "{label}"
        );
        assert!(pollster::block_on(driver.finalize()).is_err(), "{label}");

        let mut driver = backward_driver();
        let mut slot = CanonicalMeteorologySlot::default();
        let source = weather.bracket(driver.meteorology_context());
        let prepared = driver
            .prepare_canonical_meteorology(source, &mut slot)
            .unwrap();
        let owners = Arc::clone(prepared.resources());
        drop(prepared);
        let met = with_host_fields(&owners, &wind, &absent);
        pollster::block_on(driver.run_timestep(&met, &forcing)).unwrap();
        match &fault {
            Fault::Grid(analysis, invalid) => overwrite_grids(
                driver.meteorology_context(),
                &owners,
                &[*analysis],
                *invalid,
            ),
            Fault::Velocity(word, value) => {
                driver.test_write_particle_word(0, *word, value.to_bits());
            }
        }
        let before = pollster::block_on(driver.test_raw_particles());
        let result = pollster::block_on(driver.run_timestep(&met, &forcing));
        let error = result.expect_err(&label);
        println!("PBL-INVALID-668 backward, {label}: {error}");
        let after = pollster::block_on(driver.test_raw_particles());
        assert_eq!(
            bytemuck::cast_slice::<_, u8>(&before),
            bytemuck::cast_slice::<_, u8>(&after),
            "{label}"
        );
    }
}
