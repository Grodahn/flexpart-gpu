//! Fill of zero surface-stress pairs on the device (#113 Z-2, Z-3; contract #649). Required adapter.
//!
//! The expected magnitudes are the words of the unmodified reader of FLEXPART 11.2. The allowed
//! difference of each cell is in `device-registration.json`, committed before the first device
//! value. `scripts/turbulence/zero_stress.py check` derives it again.

#[allow(clippy::wildcard_imports)]
use super::*;
use crate::gpu::{
    buffers::wait_for_submitted_work,
    download_buffer_typed,
    meteorology::pbl_surface::{require_fluxes, stress_fill_columns, STRESS_FILL_LOOP_ITERATIONS},
};
use crate::particles::Particle;
use crate::pbl::PblState as Grids;
use serde::Deserialize;
use std::path::{Path, PathBuf};

const FIXTURE_SHAPE: (usize, usize) = (5, 4);
/// Floor of u\* in `pbl_diagnostics.wgsl` [m/s].
const USTAR_FLOOR: f32 = 1.0e-4;
/// Words of `surface_stress_cell.wgsl`.
const CELL_WORDS: usize = 12;
const STRESS_WORDS: [usize; 3] = [10, 11, 4];

#[derive(Deserialize)]
struct DeviceRegistration {
    cases: BTreeMap<String, DeviceCase>,
}

#[derive(Deserialize)]
struct DeviceCase {
    filled: Vec<[usize; 2]>,
    zero_after: Vec<[usize; 2]>,
    /// x fastest, from the south-west.
    magnitude_bound_n_m2: Vec<f64>,
}

/// Decoded components and the magnitude of the original, x fastest.
struct Original {
    east: Vec<f32>,
    north: Vec<f32>,
    /// Positive downward.
    heat_flux: Vec<f32>,
    magnitude: Vec<f32>,
}

fn fixture(name: &str) -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("fixtures/turbulence/zero-surface-stress-649-v1")
        .join(name)
}

fn original(case: &str) -> Original {
    let text = std::fs::read_to_string(fixture(&format!("output/{case}.txt"))).unwrap();
    let rows: Vec<Vec<&str>> = text
        .lines()
        .filter(|line| !line.starts_with("NO_FLUX_DATA"))
        .map(|line| line.split_whitespace().collect())
        .collect();
    assert_eq!(rows.len(), FIXTURE_SHAPE.0 * FIXTURE_SHAPE.1);
    for (cell, row) in rows.iter().enumerate() {
        let position = [cell % FIXTURE_SHAPE.0, cell / FIXTURE_SHAPE.0];
        assert_eq!(
            [row[0], row[1]].map(|i| i.parse::<usize>().unwrap()),
            position
        );
    }
    let column = |index: usize| {
        let word = |row: &Vec<&str>| f32::from_bits(u32::from_str_radix(row[index], 16).unwrap());
        rows.iter().map(word).collect()
    };
    Original {
        east: column(2),
        north: column(3),
        heat_flux: column(4),
        magnitude: column(5),
    }
}

/// Surface fields of one analysis on a grid of another size. The 10 m wind is never zero.
fn surface_snapshot(
    shape: (usize, usize),
    analysis: usize,
    stress: [&[f32]; 2],
    heat_flux: impl Fn(usize) -> f32,
) -> Snapshot {
    let mut snapshot = pbl_snapshot(analysis);
    snapshot
        .fields
        .retain(|field| PBL_SURFACE_FIELDS.contains(&field.id));
    (snapshot.horizontal_grid.nx, snapshot.horizontal_grid.ny) = shape;
    for field in &mut snapshot.fields {
        (field.shape[0], field.shape[1]) = shape;
        let value = |cell: usize| match field.id {
            FieldId::SurfacePressure => 100_000.0 + (cell % 64) as f32,
            FieldId::Temperature2m => 288.0,
            FieldId::WindU10m => 4.0,
            FieldId::WindV10m => -3.0,
            FieldId::SurfaceStressEastward => stress[0][cell],
            FieldId::SurfaceStressNorthward => stress[1][cell],
            FieldId::SensibleHeatFlux => heat_flux(cell),
            _ => 100.0,
        };
        field.values = (0..shape.0 * shape.1).map(value).collect();
    }
    snapshot
}

fn case_snapshot(case: &Original, analysis: usize) -> Snapshot {
    let stress = [&case.east[..], &case.north[..]];
    surface_snapshot(FIXTURE_SHAPE, analysis, stress, |cell| {
        -case.heat_flux[cell]
    })
}

/// Eastward and northward component and magnitude of every input cell, x fastest.
fn cell_stress(
    ctx: &GpuContext,
    surface: &CanonicalPblSurface,
    shape: (usize, usize),
) -> [Vec<u32>; 3] {
    let count = shape.0 * shape.1;
    let cells = surface.cells.buffer();
    let words: Vec<u32> = pollster::block_on(download_buffer_typed(
        ctx,
        cells,
        count * CELL_WORDS,
        "PBL input cells",
    ))
    .unwrap();
    STRESS_WORDS.map(|word| {
        let position = |cell: usize| (cell % shape.0) * shape.1 + cell / shape.0;
        (0..count)
            .map(|cell| words[position(cell) * CELL_WORDS + word])
            .collect()
    })
}

/// Arrange the cells of one analysis and fill them in bands of the given size.
fn fill(
    ctx: &GpuContext,
    surface: &CanonicalPblSurface,
    shape: (usize, usize),
    analysis: usize,
    columns: usize,
) -> [Vec<u32>; 3] {
    let mut encoder = ctx.device.create_command_encoder(&Default::default());
    surface.encode_cells(ctx, analysis, &mut encoder).unwrap();
    surface
        .encode_stress_fill(ctx, columns, &mut encoder)
        .unwrap();
    ctx.submit(encoder.finish()).unwrap();
    cell_stress(ctx, surface, shape)
}

fn step(
    ctx: &GpuContext,
    surface: &CanonicalPblSurface,
    snapshot: &Snapshot,
    shape: (usize, usize),
) -> [Grids; 2] {
    let output = PblBuffers::from_state(ctx, &Grids::new(shape.0, shape.1)).unwrap();
    let diagnosis = PblDiagnosis {
        kernel: &PblDiagnosticsDispatchKernel::new(ctx),
        options: &PblComputationOptions::default(),
        output: &output,
    };
    let mut encoder = ctx.device.create_command_encoder(&Default::default());
    let time = sample_time(snapshot, TIMESTEP_SECONDS);
    surface.encode(ctx, time, diagnosis, &mut encoder).unwrap();
    ctx.submit(encoder.finish()).unwrap();
    surface.derived().each_ref().map(|g| download(ctx, g))
}

/// The host path with the magnitudes of the device. It takes a zero for a missing stress.
fn host_path(ctx: &GpuContext, snapshot: &Snapshot, magnitude: &[f32]) -> Grids {
    let grid = &snapshot.horizontal_grid;
    let mut surface = SurfaceFields::zeros(grid.nx, grid.ny);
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
            target[[cell % grid.nx, cell / grid.nx]] = *value;
        }
    }
    for (cell, value) in magnitude.iter().enumerate() {
        surface.surface_stress_n_m2[[cell % grid.nx, cell / grid.nx]] = *value;
    }
    let input = SurfaceFieldBuffer::from_surface_fields(ctx, &surface);
    let output = PblBuffers::from_state(ctx, &Grids::new(grid.nx, grid.ny)).unwrap();
    dispatch_pbl_diagnostics_gpu(ctx, &input, &output, &PblComputationOptions::default()).unwrap();
    download(ctx, &output)
}

fn words(values: &[f32]) -> Vec<u32> {
    values.iter().map(|value| value.to_bits()).collect()
}

/// Apply the registered rule to one analysis. Returns the largest part of a bound that is used.
fn assert_registered_rule(
    name: &str,
    case: &Original,
    rule: &DeviceCase,
    cells: &[Vec<u32>; 3],
) -> f64 {
    let [east, north, magnitude] = cells;
    let mut largest = 0.0_f64;
    for cell in 0..magnitude.len() {
        let position = [cell % FIXTURE_SHAPE.0, cell / FIXTURE_SHAPE.0];
        let label = format!("{name} at {position:?}");
        if !rule.filled.contains(&position) {
            let raw = [case.east[cell].to_bits(), case.north[cell].to_bits()];
            assert_eq!([east[cell], north[cell]], raw, "{label}: a value changed");
        }
        let value = f32::from_bits(magnitude[cell]);
        assert_eq!(value == 0.0, rule.zero_after.contains(&position), "{label}");
        let difference = (f64::from(value) - f64::from(case.magnitude[cell])).abs();
        let bound = rule.magnitude_bound_n_m2[cell];
        assert!(difference <= bound, "{label}: {difference:e} > {bound:e}");
        largest = largest.max(difference / bound);
    }
    largest
}

/// Every case of the original that uses the fluxes, first as an isolated fill, then as the first
/// step of the diagnosis of one of two analyses.
#[test]
fn test_zero_stress_fill_gives_the_magnitudes_of_the_original_reader() {
    let ctx = pollster::block_on(GpuContext::new()).expect("required WGSL adapter");
    let text = std::fs::read(fixture("device-registration.json")).unwrap();
    let registration: DeviceRegistration = serde_json::from_slice(&text).unwrap();
    assert_eq!(registration.cases.len(), 15);
    let plain = original("no-zero");
    let mut used = BTreeMap::new();
    for (name, rule) in &registration.cases {
        let case = original(name);
        for analysis in [0, 1] {
            let snapshots = [0, 1].map(|index| {
                let source = if index == analysis { &case } else { &plain };
                case_snapshot(source, index)
            });
            let surface = upload(&ctx, &snapshots);
            let cells = fill(&ctx, &surface, FIXTURE_SHAPE, analysis, FIXTURE_SHAPE.0);
            let part = assert_registered_rule(name, &case, rule, &cells);
            used.insert(name.clone(), part);

            let derived = step(&ctx, &surface, &snapshots[0], FIXTURE_SHAPE);
            let magnitude: Vec<f32> = cells[2].iter().map(|word| f32::from_bits(*word)).collect();
            let host = host_path(&ctx, &snapshots[analysis], &magnitude);
            for (cell, expected) in cells[2].iter().enumerate() {
                let at = [cell % FIXTURE_SHAPE.0, cell / FIXTURE_SHAPE.0];
                let state = &derived[analysis];
                assert_eq!(state.surfstr[at].to_bits(), *expected, "{name} at {at:?}");
                if rule.zero_after.contains(&at) {
                    // A value: the floor of u*, not the estimate from the 10 m wind of 5 m/s.
                    assert_eq!(state.ustar[at].to_bits(), USTAR_FLOOR.to_bits());
                    assert!(state.oli[at].is_finite() && state.oli[at] != 0.0);
                    assert!(host.ustar[at] > 0.1);
                } else {
                    let grids = |s: &Grids| [s.ustar[at], s.wstar[at], s.hmix[at], s.oli[at]];
                    assert_eq!(
                        words(&grids(state)),
                        words(&grids(&host)),
                        "{name} at {at:?}"
                    );
                }
            }

            let evidence = pollster::block_on(surface.download_zero_stress_evidence(&ctx)).unwrap();
            let [this, other] = [&evidence[analysis], &evidence[1 - analysis]];
            assert_eq!(this.contract, "zero-surface-stress-649-v1");
            assert_eq!(this.zero_pairs, rule.filled.len());
            assert_eq!(this.zero_magnitudes_after, rule.zero_after.len());
            assert_eq!([other.zero_pairs, other.zero_magnitudes_after], [0, 0]);
            for (record, snapshot) in evidence.iter().zip(&snapshots) {
                assert_eq!(record.snapshot_sha256, snapshot_sha256(snapshot).unwrap());
                let time = snapshot.fields[0].time.valid_time_epoch_seconds;
                assert_eq!(record.valid_time_epoch_seconds, time);
            }
            assert_canonical_fields_unchanged(&ctx, &surface, &snapshots);
        }
    }
    println!(
        "ZERO-STRESS-113: {}",
        json!({"adapter": GpuAdapterEvidence::from_context(&ctx), "largest_part_of_bound": used})
    );
}

/// The canonical planes on the device keep the decoded words, also the zeros and their sign.
fn assert_canonical_fields_unchanged(
    ctx: &GpuContext,
    surface: &CanonicalPblSurface,
    snapshots: &[Snapshot; 2],
) {
    for field in surface.fields() {
        for (member, snapshot) in field.members.iter().zip(snapshots) {
            let source = snapshot.fields.iter().find(|f| f.id == field.field_id);
            let expected = words(&source.unwrap().values);
            let buffer = &member.planes[0].buffer;
            let count = expected.len();
            let plane: Vec<u32> =
                pollster::block_on(download_buffer_typed(ctx, buffer, count, "plane")).unwrap();
            assert!(plane == expected, "{:?} changed", field.field_id);
        }
    }
}

/// The scan of the original on the host, with the largest rounding difference of each cell.
struct HostScan {
    /// Eastward and northward component, x fastest.
    stress: [Vec<f32>; 2],
    bound: [Vec<f64>; 2],
    /// Loop iterations of a kernel that scans the complete grid, up to and with each cell, as llvmpipe
    /// counts them: every cell pays for its neighbours, and every loop for the pass that ends it.
    iterations: Vec<usize>,
}

/// Position in the order of the scan of a cell that is stored x fastest.
fn scan_position(cell: usize, (nx, ny): (usize, usize)) -> usize {
    (cell % nx) * ny + cell / nx
}

/// `windfields_mod.f90:2371-2410` in place, independent of the kernel and of its bands.
fn host_scan(raw: &[Vec<f32>; 2], (nx, ny): (usize, usize)) -> HostScan {
    const UNIT: f64 = f32::EPSILON as f64;
    let mut scan = HostScan {
        stress: raw.clone(),
        bound: [0, 1].map(|_| vec![0.0; nx * ny]),
        iterations: vec![0; nx * ny],
    };
    let mut iterations = 0;
    for x in 0..nx {
        // This column, and the end of the loop over the rows of the one before.
        iterations += 2;
        for y in 0..ny {
            let cell = x + nx * y;
            let near = |size: usize, at: usize| if at == 0 || at + 1 == size { 2 } else { 3 };
            iterations += 1 + near(nx, x) * near(ny, y);
            if raw[0][cell] == 0.0 && raw[1][cell] == 0.0 {
                let columns = x.saturating_sub(1)..(x + 2).min(nx);
                let near = columns.flat_map(|i| {
                    let rows = y.saturating_sub(1)..(y + 2).min(ny);
                    rows.map(move |j| i + nx * j)
                });
                let near: Vec<usize> = near.filter(|other| *other != cell).collect();
                let count = near.len() as f64;
                for (values, bounds) in scan.stress.iter_mut().zip(&mut scan.bound) {
                    let sum: f32 = near.iter().map(|other| values[*other]).sum();
                    values[cell] = sum / near.len() as f32;
                    // Sums of 1 ULP on the device and half of one here, in any order; a quotient of
                    // 2.5 and half of one.
                    let size: f64 = near.iter().map(|o| f64::from(values[*o]).abs()).sum();
                    let before: f64 = near.iter().map(|other| bounds[*other]).sum();
                    let rounding = (2.0 * 1.5 * (count - 1.0) + 3.0) * UNIT;
                    bounds[cell] = (before + rounding * (size + before)) / count;
                }
            }
            scan.iterations[cell] = iterations;
        }
    }
    scan
}

/// The band keeps the iterations of the worst case below the limit, and no column is split.
#[test]
fn test_zero_stress_fill_bounds_the_loop_iterations_of_an_invocation() {
    // `LP_MAX_TGSI_LOOP_ITERATIONS` of Mesa.
    let limit = 65_535;
    for rows in [2, 4, 131, 181, 361, 721, 1801, 3276] {
        let columns = stress_fill_columns(rows).unwrap();
        let grid = (columns + 2, rows);
        let zeros = [0, 1].map(|_| vec![0.0; grid.0 * grid.1]);
        let scan = host_scan(&zeros, grid);
        // The columns of a band inside the grid, where most cells have eight neighbours.
        let end = |column: usize| scan.iterations[column + grid.0 * (rows - 1)];
        let band = end(columns) - end(0);
        assert!(band <= STRESS_FILL_LOOP_ITERATIONS, "{rows} rows: {band}");
        assert!(2 * band <= limit);
    }
    for rows in [3277, usize::MAX] {
        let error = stress_fill_columns(rows).unwrap_err();
        assert!(matches!(error, MeteorologyCompositionError::Unsupported(_)));
    }
    // The refusal comes with the other checks of the analysis, and only if it needs the fill.
    let shape = (2, 3277);
    let count = shape.0 * shape.1;
    let mut east = vec![0.25; count];
    let north = vec![0.0; count];
    let plain = surface_snapshot(shape, 0, [&east, &north], |_| 50.0);
    assert_eq!(require_fluxes(&plain).unwrap(), 0);
    east[7] = 0.0;
    let paired = surface_snapshot(shape, 0, [&east, &north], |_| 50.0);
    let error = require_fluxes(&paired).unwrap_err();
    assert!(matches!(error, MeteorologyCompositionError::Unsupported(_)));
}

/// The bands of a large grid run in the order of the scan and give the scan of the host.
#[test]
fn test_zero_stress_fill_does_not_depend_on_its_bands() {
    let ctx = pollster::block_on(GpuContext::new()).expect("required WGSL adapter");
    let large = (361, 131);
    let count = large.0 * large.1;
    // Isolated pairs, clusters and a western block that partly stays zero.
    let is_zero = |cell: usize| cell % large.0 < 40 || cell.is_multiple_of(7) || cell % 11 < 3;
    let component = |scale: f32, cell: usize| {
        let sign = if cell.is_multiple_of(2) { 1.0 } else { -1.0 };
        f32::from(u8::from(!is_zero(cell))) * sign * scale * (1.0 + (cell % 97) as f32)
    };
    let stress = [0.003, -0.002].map(|s| (0..count).map(|c| component(s, c)).collect::<Vec<_>>());
    let snapshots = [0, 1]
        .map(|analysis| surface_snapshot(large, analysis, [&stress[0], &stress[1]], |_| 50.0));
    let surface = upload(&ctx, &snapshots);
    let host = host_scan(&stress, large);
    let still_zero = |c: &usize| host.stress[0][*c] == 0.0 && host.stress[1][*c] == 0.0;
    assert!((0..count).any(|c| still_zero(&c)) && !(0..count).all(|c| still_zero(&c)));

    let production = stress_fill_columns(large.1).unwrap();
    assert!((2..large.0).contains(&production));
    let bands = [1, production / 2, production];
    let results = bands.map(|columns| fill(&ctx, &surface, large, 0, columns));
    let mut wrong_bands = Vec::new();
    for (band, result) in bands.iter().zip(&results) {
        let is_wrong = |cell: &usize| {
            (0..2).any(|component| {
                let value = f64::from(f32::from_bits(result[component][*cell]));
                let expected = f64::from(host.stress[component][*cell]);
                (value - expected).abs() > host.bound[component][*cell]
            })
        };
        let mut wrong: Vec<usize> = (0..count).filter(is_wrong).collect();
        wrong.sort_by_key(|cell| scan_position(*cell, large));
        let Some(first) = wrong.first() else {
            continue;
        };
        wrong_bands.push(*band);
        let from = scan_position(*first, large);
        let unfilled = |cell: &&usize| [0, 1].map(|c| result[c][**cell] << 1) == [0, 0];
        let pairs_after = (0..count).filter(|cell| {
            let pair = stress[0][*cell] == 0.0 && stress[1][*cell] == 0.0;
            pair && scan_position(*cell, large) > from
        });
        println!(
            "ZERO-STRESS-113 band of {band} columns differs from the host scan in {} cells. First: \
             ({}, {}), position {from} of {count}, device {:?}, host {:?}, loop iterations before \
             it {} and with it {}, of {} in the complete scan. Of {} zero pairs after it {} stay \
             unfilled.",
            wrong.len(),
            first % large.0,
            first / large.0,
            [0, 1].map(|c| f32::from_bits(result[c][*first])),
            [0, 1].map(|c| host.stress[c][*first]),
            host.iterations[*first] - 10,
            host.iterations[*first],
            host.iterations.iter().max().unwrap(),
            pairs_after.count(),
            wrong[1..].iter().filter(unfilled).count(),
        );
    }
    assert!(wrong_bands.is_empty(), "bands of {wrong_bands:?} columns");
    // One device rounds in the same way for every band.
    assert!(results.iter().all(|result| *result == results[0]));
}

/// Resources of one bracket and of one step: buffers, their bytes, pipelines and bind groups. Every
/// dispatch has its own bind group.
#[test]
fn test_zero_stress_fill_costs_nothing_without_a_pair() {
    let ctx = pollster::block_on(GpuContext::new()).expect("required WGSL adapter");
    let kernel = PblDiagnosticsDispatchKernel::new(&ctx);
    let output = empty_grids(&ctx);
    let counters = || {
        ctx.queue.submit(None);
        wait_for_submitted_work(&ctx).expect("completed device work");
        let hal = ctx.device.get_internal_counters().hal;
        [
            &hal.buffers,
            &hal.buffer_memory,
            &hal.compute_pipelines,
            &hal.bind_groups,
        ]
        .map(|counter| counter.read())
    };
    let since = |before: [isize; 4]| {
        let now = counters();
        [0, 1, 2, 3].map(|i| now[i] - before[i])
    };
    let cost = |snapshots: &[Snapshot; 2], previous: Option<&CanonicalPblSurface>| {
        let sources = snapshots.each_ref().map(|s| s.bind().unwrap());
        let validated = ValidatedPblSurface::new(&sources).unwrap();
        let before = counters();
        let surface = CanonicalPblSurface::upload(&ctx, &sources, &validated, previous).unwrap();
        let bracket = since(before);
        let before = counters();
        let diagnosis = PblDiagnosis {
            kernel: &kernel,
            options: &PblComputationOptions::default(),
            output: &output,
        };
        let mut encoder = ctx.device.create_command_encoder(&Default::default());
        let time = sample_time(&snapshots[0], TIMESTEP_SECONDS);
        surface.encode(&ctx, time, diagnosis, &mut encoder).unwrap();
        let step = since(before);
        ctx.submit(encoder.finish()).unwrap();
        (surface, bracket, step)
    };
    let without = [0, 1].map(pbl_snapshot);
    let mut with = without.clone();
    for id in [
        FieldId::SurfaceStressEastward,
        FieldId::SurfaceStressNorthward,
    ] {
        field_mut(&mut with[1], id).values[9] = 0.0;
    }
    let (first, bracket, step) = cost(&without, None);
    println!("ZERO-STRESS-113 [buffers, bytes, pipelines, bind groups] without a pair: bracket {bracket:?}, step {step:?}");
    // The counts of 3c4e8e45, the revision before the fill, measured there with the same calls.
    // Two analyses of eight fields with two buffers each and of seven grids, and the input cells.
    // Pipelines: input cells, blend, height.
    assert_eq!([bracket[0], bracket[2], bracket[3]], [47, 3, 0]);
    // Per analysis two parts of the cells and the diagnosis. Then six blends with one uniform
    // buffer, and the mixing height.
    assert_eq!([step[0], step[2], step[3]], [8, 0, 13]);

    let (second, filled_bracket, filled_step) = cost(&with, Some(&first));
    // The pipelines of `first` are shared. The fill adds its own and no buffer to the bracket.
    assert_eq!(filled_bracket[..2], bracket[..2]);
    assert_eq!(filled_bracket[2], 1);
    // One dispatch with its parameters, for the analysis that has the pair.
    assert_eq!([filled_step[0], filled_step[3]], [step[0] + 1, step[3] + 1]);

    let (_, third_bracket, third_step) = cost(&without, Some(&second));
    assert_eq!(third_bracket, [bracket[0], bracket[1], 0, 0]);
    assert_eq!(third_step, step);
}

/// Column 3 of row 1 has the released particles. In the first analysis it is part of a cluster. In
/// the second one its neighbours cancel, so it stays zero.
fn driver_snapshots() -> [Snapshot; 2] {
    let mut snapshots = [0, 1].map(pbl_snapshot);
    let mut set = |analysis: usize, x: usize, y: usize, [east, north]: [f32; 2]| {
        let snapshot: &mut Snapshot = &mut snapshots[analysis];
        field_mut(snapshot, FieldId::SurfaceStressEastward).values[x + SHAPE.0 * y] = east;
        field_mut(snapshot, FieldId::SurfaceStressNorthward).values[x + SHAPE.0 * y] = north;
    };
    for (x, y) in [(3, 1), (3, 2), (2, 1), (0, 0)] {
        set(0, x, y, [0.0, 0.0]);
    }
    set(1, 3, 1, [0.0, -0.0]);
    for (pair, value) in [
        ([(2, 0), (4, 2)], [0.25, -0.5]),
        ([(4, 1), (2, 1)], [0.125, 0.375]),
        ([(3, 2), (3, 0)], [-0.75, 0.0625]),
        ([(2, 2), (4, 0)], [0.5, 0.5]),
    ] {
        set(1, pair[0].0, pair[0].1, value);
        set(1, pair[1].0, pair[1].1, value.map(|v: f32| -v));
    }
    snapshots
}

/// Both production drivers accept such analyses, fill them and move their particles with the result.
#[test]
fn test_zero_stress_fill_in_both_production_drivers() {
    let weather = Weather::of(driver_snapshots());
    let ctx = pollster::block_on(GpuContext::new()).expect("required WGSL adapter");
    let surface = upload(&ctx, &weather.snapshots);
    let [lower, upper] = step(&ctx, &surface, &weather.snapshots[0], SHAPE);
    let zeros = |state: &Grids| state.surfstr.iter().filter(|v| **v == 0.0).count();
    assert_eq!([zeros(&lower), zeros(&upper)], [0, 1]);
    assert_eq!(upper.surfstr[[3, 1]].to_bits(), 0);
    assert_eq!(upper.ustar[[3, 1]].to_bits(), USTAR_FLOOR.to_bits());
    assert!(lower.ustar[[3, 1]] > 100.0 * USTAR_FLOOR);

    // Valid host fields that no canonical source contains must have no influence.
    let foreign = [foreign_surface(), foreign_surface()];
    let zero = [0, 1].map(|_| SurfaceFields::zeros(SHAPE.0, SHAPE.1));
    // The forward release window begins with the first step, so its particles exist from the second.
    let forward = (run_forward as fn(&_, bool, &_) -> States, 0, 1, 1);
    let backward = (
        run_backward as fn(&_, bool, &_) -> States,
        SPAN_SECONDS,
        -1,
        0,
    );
    for (run, start, direction, first_step) in [forward, backward] {
        let canonical = run(&weather, true, &foreign);
        assert!(canonical == run(&weather, true, &zero), "host fields");
        assert_eq!(canonical.len(), STEPS);
        for (index, (particles, pbl)) in (0..).zip(&canonical) {
            let offset = start + direction * index * TIMESTEP_SECONDS;
            let expected = canonical_state(&ctx, &surface, &weather.snapshots[0], offset);
            assert!(*pbl == bits(&expected), "PBL grids of step {index}");
            let particles: Vec<Particle> = bytemuck::pod_collect_to_vec(particles);
            assert_eq!(particles.len(), PARTICLES);
            if index < first_step {
                assert!(particles.iter().all(|p| p.flags == 0), "step {index}");
                continue;
            }
            for particle in &particles {
                assert!(particle.is_active(), "step {index}");
                let state = [particle.pos_x, particle.pos_y, particle.pos_z];
                let turbulence = [particle.turb_u, particle.turb_v, particle.turb_w];
                assert!(state.iter().chain(&turbulence).all(|v| v.is_finite()));
                assert_eq!([particle.cell_x, particle.cell_y], [3, 1]);
            }
        }
        let heights = |state: &(Vec<u8>, _)| -> Vec<u32> {
            let particles: Vec<Particle> = bytemuck::pod_collect_to_vec(&state.0);
            particles.iter().map(|p| p.pos_z.to_bits()).collect()
        };
        let first = usize::try_from(first_step).unwrap();
        assert_ne!(heights(&canonical[first]), heights(&canonical[STEPS - 1]));
    }
}
