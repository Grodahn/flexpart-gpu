//! Fill of zero surface-stress pairs on the device (#113 Z-2, Z-3; contract #649), and the derivation
//! from its result (#667). Required adapter.
//!
//! The expected magnitudes are the words of the unmodified reader of FLEXPART 11.2. The allowed
//! difference of each cell is in `device-registration.json`, committed before the first device
//! value. `scripts/turbulence/zero_stress.py check` derives it again.

#[allow(clippy::wildcard_imports)]
use super::*;
use crate::gpu::download_buffer_typed;
use crate::particles::Particle;
use crate::pbl::PblState as Grids;
use serde::Deserialize;
use std::path::{Path, PathBuf};

const FIXTURE_SHAPE: (usize, usize) = (5, 4);
/// Floor of u\* in `pbl_derivation.wgsl` and in the original [m/s].
const USTAR_FLOOR: f32 = 1.0e-8;
/// One band for the complete grid of a test.
const ONE_BAND: usize = usize::MAX;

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

impl Original {
    /// Surface lanes of the case with the decoded words, also the sign of a zero.
    fn surface(&self) -> Vec<[f32; 4]> {
        (0..self.east.len())
            .map(|c| [self.east[c], self.north[c], -self.heat_flux[c], 100.0])
            .collect()
    }
}

/// The same stable column in every cell, so only the surface differs.
fn equal_columns(shape: (usize, usize), surface: Vec<[f32; 4]>) -> Lanes {
    let levels = [
        (1.0, 290.0),
        (0.99, 291.0),
        (0.9, 292.0),
        (0.7, 294.0),
        (0.5, 296.0),
    ];
    let every = |lane: &dyn Fn(usize) -> [f32; 4]| -> Vec<[f32; 4]> {
        (0..levels.len() * shape.0 * shape.1)
            .map(|index| lane(index / (shape.0 * shape.1)))
            .collect()
    };
    let native = every(&|level| [0.0, 3.0 + level as f32, -1.0, 100_000.0]);
    let thermodynamics = every(&|level| match level {
        0 => [levels[0].1, 283.0, 0.0, 0.0],
        _ => [levels[level].1, 0.005, 0.0, 0.0],
    });
    Lanes {
        shape,
        native,
        thermodynamics: thermodynamics.iter().map(|l| [l[0], l[1]]).collect(),
        coefficients: levels.iter().map(|level| [0.0, level.0]).collect(),
        surface,
    }
}

/// Fill in bands of the given size and read the eastward and northward words, x fastest.
fn fill(
    ctx: &GpuContext,
    preparer: &PblSurfacePreparer,
    surface: &[[f32; 4]],
    shape: (usize, usize),
    band_cells: usize,
) -> [Vec<u32>; 2] {
    let buffer = storage(ctx, bytemuck::cast_slice(surface));
    let mut encoder = ctx.device.create_command_encoder(&Default::default());
    preparer
        .encode_stress_fill(ctx, &buffer, shape, band_cells, &mut encoder)
        .unwrap();
    ctx.submit(encoder.finish()).unwrap();
    let count = surface.len() * 4;
    let words: Vec<u32> =
        pollster::block_on(download_buffer_typed(ctx, &buffer, count, "surface")).unwrap();
    for (lane, source) in words.chunks(4).zip(surface) {
        let others = [source[2].to_bits(), source[3].to_bits()];
        assert_eq!(lane[2..], others, "the fill changes the stress only");
    }
    [0, 1].map(|word| words.iter().skip(word).step_by(4).copied().collect())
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

/// Every case of the original that uses the fluxes: the fill, then the derivation from its result.
#[test]
fn test_zero_stress_fill_gives_the_magnitudes_of_the_original_reader() {
    let ctx = pollster::block_on(GpuContext::new()).expect("required WGSL adapter");
    let text = std::fs::read(fixture("device-registration.json")).unwrap();
    let registration: DeviceRegistration = serde_json::from_slice(&text).unwrap();
    assert_eq!(registration.cases.len(), 15);
    let preparer = PblSurfacePreparer::new(&ctx);
    let mut used = BTreeMap::new();
    for (name, rule) in &registration.cases {
        let case = original(name);
        let surface = case.surface();
        let [east, north] = fill(&ctx, &preparer, &surface, FIXTURE_SHAPE, ONE_BAND);
        let (state, selection) = equal_columns(FIXTURE_SHAPE, surface).derive(&ctx, true);
        assert!(selection.iter().all(|cell| cell.status == 2), "{name}");
        let at = |cell: usize| [cell % FIXTURE_SHAPE.0, cell / FIXTURE_SHAPE.0];
        let magnitude: Vec<f32> = (0..case.east.len()).map(|c| state.surfstr[at(c)]).collect();
        let cells = [east, north, magnitude.iter().map(|v| v.to_bits()).collect()];
        used.insert(
            name.clone(),
            assert_registered_rule(name, &case, rule, &cells),
        );

        // All columns have the same density, so u*^2 is proportional to the stress.
        let mut density = None;
        for (cell, stress) in magnitude.iter().enumerate() {
            let ustar = state.ustar[at(cell)];
            assert!(state.oli[at(cell)].is_finite() && state.oli[at(cell)] != 0.0);
            if *stress == 0.0 {
                // A value: the floor, not an estimate from the wind.
                assert_eq!(ustar.to_bits(), USTAR_FLOOR.to_bits(), "{name}");
                continue;
            }
            let ratio = f64::from(*stress) / f64::from(ustar).powi(2);
            let first = *density.get_or_insert(ratio);
            assert!((ratio - first).abs() <= 1.0e-5 * first, "{name}: {ratio}");
            assert!((1.1..1.3).contains(&ratio), "{name}: density {ratio}");
        }
    }
    println!(
        "ZERO-STRESS-667: {}",
        json!({"adapter": GpuAdapterEvidence::from_context(&ctx), "largest_part_of_bound": used})
    );
}

/// The bands of a large grid run in the order of the scan.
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
    let surface: Vec<_> = (0..count)
        .map(|c| [stress[0][c], stress[1][c], 50.0, 100.0])
        .collect();
    let preparer = PblSurfacePreparer::new(&ctx);
    let whole = fill(&ctx, &preparer, &surface, large, ONE_BAND);
    let raw: [Vec<u32>; 2] =
        [0, 1].map(|word| surface.iter().map(|lane| lane[word].to_bits()).collect());
    assert!(whole != raw);
    for band in [1, 10 * large.1, 100 * large.1 + 7] {
        let bands = fill(&ctx, &preparer, &surface, large, band);
        assert!(bands == whole, "{band}");
    }
}

/// Resources of one analysis: buffers, their bytes, pipelines and bind groups. Every dispatch has its
/// own bind group.
#[test]
fn test_zero_stress_fill_costs_nothing_without_a_pair() {
    let ctx = pollster::block_on(GpuContext::new()).expect("required WGSL adapter");
    let without = Weather::new();
    let mut with = Weather::new();
    for id in [
        FieldId::SurfaceStressEastward,
        FieldId::SurfaceStressNorthward,
    ] {
        field_mut(&mut with.snapshots[0], id).values[9] = 0.0;
    }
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
    let preparer = PblSurfacePreparer::new(&ctx);
    let cost = |weather: &Weather| {
        let (uv, _) = winds(&ctx, weather);
        let view = weather.runtimes[0].runtime_view().unwrap();
        let snapshot = &weather.snapshots[0];
        let columns =
            SharedHeightDensitySource::upload(&ctx, snapshot, view, Arc::clone(&uv[0])).unwrap();
        let before = counters();
        let source = PblSurfaceSource::upload(&ctx, snapshot, &columns).unwrap();
        let mut encoder = ctx.device.create_command_encoder(&Default::default());
        let prepared = preparer.prepare(&ctx, source, &mut encoder).unwrap();
        let now = counters();
        ctx.submit(encoder.finish()).unwrap();
        let evidence = pollster::block_on(prepared.read_zero_stress_evidence(&ctx)).unwrap();
        ([0, 1, 2, 3].map(|i| now[i] - before[i]), evidence)
    };
    let (first, evidence) = cost(&without);
    assert_eq!(evidence.zero_pairs, 0);
    println!("ZERO-STRESS-667 [buffers, bytes, pipelines, bind groups] without a pair: {first:?}");
    // One dispatch and no pipeline.
    assert_eq!(first[2..], [0, 1]);
    let (filled, evidence) = cost(&with);
    assert_eq!(
        [evidence.zero_pairs, evidence.zero_magnitudes_after],
        [1, 0]
    );
    assert_eq!(evidence.contract, "zero-surface-stress-649-v1");
    // The pipeline, and one dispatch with its parameters.
    let added = [0, 2, 3].map(|i| filled[i] - first[i]);
    assert_eq!(added, [1, 1, 1]);
    assert_eq!(cost(&without).0, first);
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
    let [lower, upper] = derived(&ctx, &surface);
    for (index, prepared) in surface.prepared().iter().enumerate() {
        let evidence = pollster::block_on(prepared.read_zero_stress_evidence(&ctx)).unwrap();
        let expected = [[4, 0], [1, 1]][index];
        assert_eq!(
            [evidence.zero_pairs, evidence.zero_magnitudes_after],
            expected
        );
        // The canonical snapshot keeps its zeros.
        let snapshot = &weather.snapshots[index];
        assert_eq!(evidence.snapshot_sha256, snapshot_sha256(snapshot).unwrap());
        let time = snapshot.fields[0].time.valid_time_epoch_seconds;
        assert_eq!(evidence.valid_time_epoch_seconds, time);
        let raw = Lanes::of(snapshot).surface;
        let zeros = raw.iter().filter(|lane| lane[..2] == [0.0, 0.0]).count();
        assert_eq!(zeros, evidence.zero_pairs);
    }
    let zeros = |state: &Grids| state.surfstr.iter().filter(|v| **v == 0.0).count();
    assert_eq!([zeros(&lower), zeros(&upper)], [0, 1]);
    assert_eq!(upper.surfstr[[3, 1]].to_bits(), 0);
    assert_eq!(upper.ustar[[3, 1]].to_bits(), USTAR_FLOOR.to_bits());
    assert!(lower.ustar[[3, 1]] > 1.0e-2);

    // Valid host fields that no canonical source contains must have no influence.
    let foreign = [foreign_surface(), foreign_surface()];
    let zero = [0, 1].map(|_| SurfaceFields::zeros(SHAPE.0, SHAPE.1));
    // The forward release window begins with the first step, so its particles exist from the second.
    let forward = (run_forward as fn(&_, &_) -> States, 0, 1, 1);
    let backward = (run_backward as fn(&_, &_) -> States, SPAN_SECONDS, -1, 0);
    for (run, start, direction, first_step) in [forward, backward] {
        let canonical = run(&weather, &foreign);
        assert!(canonical == run(&weather, &zero), "host fields");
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
