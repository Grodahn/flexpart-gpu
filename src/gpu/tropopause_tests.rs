//! Required-adapter tests of the tropopause kernel (#651) with prescribed level heights.
//!
//! The rules are in `device-registration.json`, committed before the first device value.

use super::*;
#[path = "../../tests/support/tropopause.rs"]
mod original;

const LIMIT_K_PER_M: f32 = 0.002;

fn context() -> GpuContext {
    pollster::block_on(GpuContext::new()).expect("#651 requires WGSL execution")
}

/// Run the kernel on `heights` and `temperatures`, both `[level][column]` with the ground first.
fn run(
    ctx: &GpuContext,
    [nx, south_latitude, latitude_step]: [f32; 3],
    heights: &[Vec<f32>],
    temperatures: &[Vec<f32>],
) -> (Vec<f32>, Vec<u32>) {
    let columns = heights[0].len();
    let native: Vec<[f32; 4]> = heights
        .iter()
        .flatten()
        .map(|z| [*z, 0.0, 0.0, 1.0e5])
        .collect();
    let thermodynamics: Vec<[f32; 2]> = temperatures.iter().flatten().map(|t| [*t, 0.0]).collect();
    assert_eq!(native.len(), thermodynamics.len());
    let upload = |contents: &[u8]| {
        ctx.device
            .create_buffer_init(&wgpu::util::BufferInitDescriptor {
                label: None,
                contents,
                usage: wgpu::BufferUsages::STORAGE,
            })
    };
    let buffers = [
        upload(bytemuck::cast_slice(&native)),
        upload(bytemuck::cast_slice(&thermodynamics)),
    ];
    let parameters = Parameters {
        columns: columns as u32,
        levels: heights.len() as u32,
        nx: nx as u32,
        padding: 0,
        south_latitude,
        latitude_step,
        padding1: [0; 2],
    };
    let preparer = TropopausePreparer::new(ctx).unwrap();
    let mut encoder = ctx
        .device
        .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
    let [height, status] = preparer
        .encode(ctx, buffers.each_ref(), parameters, &mut encoder)
        .unwrap();
    ctx.submit(encoder.finish()).unwrap();
    pollster::block_on(async {
        (
            height.read(ctx, "test height").await.unwrap(),
            status.read(ctx, "test status").await.unwrap(),
        )
    })
}

fn assert_result(name: &str, expected: Option<f32>, height: f32, status: u32) {
    match expected {
        Some(value) => assert_eq!((height.to_bits(), status), (value.to_bits(), 2), "{name}"),
        None => assert!(
            height.is_nan() && status == 4,
            "{name}: {height} status {status}"
        ),
    }
}

#[test]
fn test_tropopause_kernel_selects_the_level_of_every_synthetic_original_row() {
    let ctx = context();
    let mut counts = [0_usize; 2];
    for group in original::load("synthetic-columns.txt") {
        let levels = group.a.len() + 1;
        let heights: Vec<Vec<f32>> = (0..levels)
            .map(|k| group.columns.iter().map(|c| c.heights[k]).collect())
            .collect();
        let temperatures: Vec<Vec<f32>> = (0..levels)
            .map(|k| {
                let value = |c: &original::Column| match k {
                    0 => c.surface[1],
                    _ => c.temperature[k - 1],
                };
                group.columns.iter().map(value).collect()
            })
            .collect();
        let grid = [group.nx as f32, group.south_latitude, group.latitude_step];
        let (height, status) = run(&ctx, grid, &heights, &temperatures);
        for (index, column) in group.columns.iter().enumerate() {
            let name = format!("{} {index}", group.name);
            assert_result(&name, column.tropopause, height[index], status[index]);
            counts[usize::from(column.tropopause.is_none())] += 1;
        }
    }
    assert_eq!(counts, [105, 6], "columns with and without a tropopause");
    println!(
        "TROPOPAUSE-651 kernel: {counts:?} adapter={}",
        ctx.device_name()
    );
}

/// Arithmetic control: the integer decision equals the rounded quotient of IEEE binary32.
#[test]
fn test_lapse_decision_equals_the_rounded_binary32_quotient() {
    const COLUMNS: usize = 65_535;
    let ctx = context();
    let mut state = 0x0651_u64;
    let mut random = || {
        // SplitMix64
        state = state.wrapping_add(0x9E37_79B9_7F4A_7C15);
        let mut z = state;
        z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
        z ^ (z >> 31)
    };
    let mut heights = vec![vec![0.0_f32; COLUMNS]; 3];
    let mut temperatures = vec![vec![280.0_f32; COLUMNS]; 3];
    let (mut below, mut equal, mut above) = (0, 0, 0);
    for index in 0..COLUMNS {
        let unit = |bits: u64| (bits >> 40) as f32 / (1_u32 << 24) as f32;
        let lower = 2500.0 + 20_000.0 * unit(random());
        let upper = lower + 2000.5 + 1990.0 * unit(random());
        // The drop is at most 8 K. Low temperatures give it a fine spacing near the limit.
        let warm = 8.5 + unit(random());
        let span = upper - lower;
        let cold = warm - LIMIT_K_PER_M * span;
        let steps = (random() % 9) as i32 - 4;
        let cold = f32::from_bits(cold.to_bits().wrapping_add_signed(steps));
        let quotient = (warm - cold) / span;
        below += usize::from(quotient < LIMIT_K_PER_M);
        equal += usize::from(quotient == LIMIT_K_PER_M);
        above += usize::from(quotient > LIMIT_K_PER_M);
        for (level, (z, t)) in [(lower, warm), (upper, cold)].into_iter().enumerate() {
            heights[level + 1][index] = z;
            temperatures[level + 1][index] = t;
        }
    }
    assert!([below, equal, above].iter().all(|count| *count > 1000));
    let (height, status) = run(&ctx, [1.0, 50.0, 0.0], &heights, &temperatures);
    for index in 0..COLUMNS {
        let [z, t] = [&heights, &temperatures].map(|field| [field[1][index], field[2][index]]);
        let stable = (t[0] - t[1]) / (z[1] - z[0]) < LIMIT_K_PER_M;
        let name = format!("{index}: {z:?} {t:?}");
        assert_result(&name, stable.then_some(z[0]), height[index], status[index]);
    }
    println!("TROPOPAUSE-651 lapse: below={below} equal={equal} above={above}");
}

#[test]
fn test_invalid_columns_have_no_tropopause() {
    let ctx = context();
    let valid = [0.0, 3000.0, 6000.0, 9000.0].map(|z| vec![z; 5]);
    let warm = vec![vec![250.0; 5]; 4];
    let (mut heights, mut temperatures) = (valid.to_vec(), warm);
    temperatures[2][0] = f32::NAN;
    temperatures[3][1] = f32::INFINITY;
    heights[2][2] = 3000.0; // does not rise
    heights[0][3] = 1.0; // the ground is not at zero
    let (height, status) = run(&ctx, [5.0, 50.0, 1.0], &heights, &temperatures);
    assert_eq!(status, [3, 3, 3, 3, 2]);
    assert!(height[..4].iter().all(|value| value.is_nan()));
    assert_eq!(height[4], 3000.0);
}

/// Both infinities, and quiet and signalling NaN of both signs with the smallest and largest payloads.
const NOT_FINITE: [u32; 10] = [
    0x7f80_0000,
    0xff80_0000,
    0x7f80_0001,
    0xff80_0001,
    0x7fbf_ffff,
    0xffbf_ffff,
    0x7fc0_0000,
    0xffc0_0000,
    0x7fff_ffff,
    0xffff_ffff,
];

/// Every value that the kernel reads is refused if it is not finite. The largest finite number is not.
///
/// Rule, written before the first device value: status 3 and no number in each changed column, and equal
/// bits in all others. The last column has no change, so a refusal of the whole field also fails.
#[test]
fn test_nonfinite_inputs_of_every_kind_are_refused() {
    // Without a change the level at 3000 m is the tropopause. The top level decides nothing.
    const HEIGHTS: [f32; 4] = [0.0, 3000.0, 6000.0, 9000.0];
    const TEMPERATURE: f32 = 250.0;
    let ctx = context();
    // [field, level] with field 0 = height and 1 = temperature. The ground temperature is not read.
    let places = [[0, 0], [0, 1], [0, 2], [0, 3], [1, 1], [1, 2], [1, 3]];
    let changes: Vec<_> = places
        .iter()
        .flat_map(|place| NOT_FINITE.map(|bits| (*place, bits)))
        .collect();
    let finite = [([0, 3], 3000.0), ([1, 1], 6000.0), ([1, 3], 3000.0)];
    let columns = changes.len() + finite.len() + 1;
    let mut fields = [
        HEIGHTS.map(|z| vec![z; columns]).to_vec(),
        vec![vec![TEMPERATURE; columns]; HEIGHTS.len()],
    ];
    for (column, ([field, level], bits)) in changes.iter().enumerate() {
        fields[*field][*level][column] = f32::from_bits(*bits);
    }
    for (index, ([field, level], _)) in finite.iter().enumerate() {
        fields[*field][*level][changes.len() + index] = f32::MAX;
    }
    let [heights, temperatures] = &fields;
    let (height, status) = run(&ctx, [columns as f32, 50.0, 1.0], heights, temperatures);
    for (column, (place, bits)) in changes.iter().enumerate() {
        let name = format!("{place:?} {bits:08x}: {}", height[column]);
        assert_eq!(status[column], 3, "{name}");
        assert!(height[column].is_nan(), "{name}");
    }
    for (index, (place, expected)) in finite.iter().enumerate() {
        let column = changes.len() + index;
        let name = format!("{place:?} largest finite number");
        assert_result(&name, Some(*expected), height[column], status[column]);
    }
    assert_result("no change", Some(3000.0), height[columns - 1], 2);
    assert!(missing_columns(&status).is_err(), "the preparation fails");
    assert_eq!(missing_columns(&status[changes.len()..]).unwrap(), 0);

    let [heights, temperatures] =
        [HEIGHTS, [TEMPERATURE; 4]].map(|field| field.map(|v| vec![v; 2]));
    for value in NOT_FINITE.map(f32::from_bits) {
        for grid in [[1.0, value, 1.0], [1.0, 50.0, value]] {
            let (height, status) = run(&ctx, grid, &heights, &temperatures);
            assert_eq!(status, [3, 3], "latitude {grid:?}");
            assert!(height.iter().all(|value| value.is_nan()));
        }
    }
    println!(
        "TROPOPAUSE-651 nonfinite: {} columns, {} latitudes adapter={}",
        changes.len(),
        2 * NOT_FINITE.len(),
        ctx.device_name()
    );
}

/// Only complete and missing columns pass. Not executed, started and invalid ones end the preparation.
#[test]
fn test_unfinished_and_invalid_columns_end_the_preparation() {
    assert_eq!(missing_columns(&[2, 4, 2, 4]).unwrap(), 2);
    for refused in [0, 1, 3, 5] {
        assert!(missing_columns(&[2, refused, 4]).is_err(), "{refused}");
    }
}

/// Largest number of levels, ground included, that the kernel accepts.
const MOST_LEVELS: u32 = 489;

/// The longest search is complete. A driver that ends the loops early would lose the last levels.
#[test]
fn test_longest_search_reaches_the_last_level() {
    const COLUMNS: usize = 3 * WORKGROUP_SIZE as usize;
    let ctx = context();
    let levels = MOST_LEVELS as usize;
    // Other spacings and other tops of the cooling layer, so that the columns of a workgroup diverge.
    let spacing = |column: usize| 10.0 + (column % 7) as f32;
    let heights: Vec<Vec<f32>> = (0..levels)
        .map(|level| (0..COLUMNS).map(|c| level as f32 * spacing(c)).collect())
        .collect();
    let top_of_cooling = |column: usize| match column % 4 {
        0 => f32::INFINITY,
        part => 4000.0 + part as f32 * 250.0,
    };
    let temperatures: Vec<Vec<f32>> = heights
        .iter()
        .map(|row| {
            let value = |(c, z): (usize, &f32)| 300.0 - z.min(top_of_cooling(c)) / 128.0;
            row.iter().enumerate().map(value).collect()
        })
        .collect();
    let (height, status) = run(&ctx, [1.0, 50.0, 0.0], &heights, &temperatures);
    let mut counts = [0; 2];
    for column in 0..COLUMNS {
        let at = |field: &[Vec<f32>], level: usize| field[level][column];
        let mut expected = None;
        for k in 1..levels {
            let z = at(&heights, k);
            let above = (k..levels).find(|l| at(&heights, *l) - z > 2000.0);
            let Some(l) = above.filter(|_| z >= 2500.0) else {
                continue;
            };
            let cooling = at(&temperatures, k) - at(&temperatures, l);
            if cooling / (at(&heights, l) - z) < LIMIT_K_PER_M {
                expected = Some(z);
                break;
            }
        }
        counts[usize::from(expected.is_none())] += 1;
        assert_result(
            &format!("column {column}"),
            expected,
            height[column],
            status[column],
        );
    }
    assert!(counts.iter().all(|count| *count > 0), "{counts:?}");
}

#[test]
fn test_more_levels_than_one_invocation_can_visit_are_refused() {
    assert!(loop_iterations(MOST_LEVELS) <= LOOP_ITERATIONS);
    assert!(loop_iterations(MOST_LEVELS + 1) > LOOP_ITERATIONS);
    assert!(loop_iterations(138) < LOOP_ITERATIONS / 3, "ERA5");
    let ctx = context();
    let buffer = ctx.device.create_buffer(&wgpu::BufferDescriptor {
        label: None,
        size: u64::from(MOST_LEVELS + 1) * 16,
        usage: wgpu::BufferUsages::STORAGE,
        mapped_at_creation: false,
    });
    let parameters = Parameters {
        columns: 1,
        levels: MOST_LEVELS + 1,
        nx: 1,
        padding: 0,
        south_latitude: 50.0,
        latitude_step: 1.0,
        padding1: [0; 2],
    };
    let mut encoder = ctx
        .device
        .create_command_encoder(&wgpu::CommandEncoderDescriptor::default());
    let preparer = TropopausePreparer::new(&ctx).unwrap();
    let error = preparer.encode(&ctx, [&buffer, &buffer], parameters, &mut encoder);
    let error = error.err().expect("too many levels").to_string();
    assert!(error.contains("too many levels"), "{error}");
}
