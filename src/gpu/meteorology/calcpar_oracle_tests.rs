//! Derivation of u\*, 1/L, w\* and the mixing height against FLEXPART 11.2 (#667). Required adapter.
//!
//! The expected words are section P of `convective-pbl-63-v1`, from the unmodified `calcpar`. The rule is
//! in `device-registration-667.json`, committed before the first device value.
//! `scripts/turbulence/calcpar_device.py check` derives it again.

#[allow(clippy::wildcard_imports)]
use super::*;
use serde::Deserialize;

const SECTION_CASES: usize = 12;

#[derive(Deserialize)]
struct Registration {
    cases: BTreeMap<String, Case>,
}

#[derive(Deserialize)]
struct Case {
    column: usize,
    level: u32,
    sublevel: u32,
    iterations: u32,
    /// u\* [m/s], 1/L [1/m], w\* [m/s], height [m].
    bounds: [f64; 4],
}

fn fixture(name: &str) -> String {
    let directory = concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/fixtures/turbulence/convective-pbl-63-v1/"
    );
    std::fs::read_to_string(format!("{directory}{name}")).unwrap()
}

/// One column of section P: `ps t2 td2 stress flux excess`, then T, q, U and V, ground first.
struct Column {
    scalars: Vec<f32>,
    profiles: [Vec<f32>; 4],
}

/// Columns and the shared coefficients of the level centers.
fn section(text: &str, count: usize) -> (Vec<Column>, [Vec<f32>; 2]) {
    let mut lines = text.lines().map(|line| {
        let numbers = line.split_whitespace().skip_while(|word| *word == "P");
        numbers
            .map(|word| word.parse::<f32>().unwrap())
            .collect::<Vec<_>>()
    });
    assert_eq!(lines.next().unwrap(), [count as f32]);
    let levels = lines.next().unwrap()[0] as usize;
    let mut row = |length: usize| {
        let row = lines.next().unwrap();
        assert_eq!(row.len(), length);
        row
    };
    let coefficients = [row(levels), row(levels)];
    let columns = (0..count).map(|_| Column {
        scalars: row(6),
        profiles: [(); 4].map(|()| row(levels)),
    });
    (columns.collect(), coefficients)
}

/// The columns side by side in one row. The original has the flux positive downward.
fn lanes(columns: &[&Column], [a, b]: &[Vec<f32>; 2]) -> Lanes {
    let levels = a.len();
    let every = || (0..levels).flat_map(|level| columns.iter().map(move |c| (level, *c)));
    let native = every().map(|(level, column)| {
        let [_, _, u, v] = &column.profiles;
        [0.0, u[level], v[level], column.scalars[0]]
    });
    let thermodynamics = every().map(|(level, column)| match level {
        0 => [column.scalars[1], column.scalars[2]],
        _ => [column.profiles[0][level], column.profiles[1][level]],
    });
    let surface = columns.iter().map(|column| {
        assert_eq!(column.scalars[5].to_bits(), 0, "no orography excess");
        [column.scalars[3], 0.0, -column.scalars[4], 0.0]
    });
    Lanes {
        shape: (columns.len(), 1),
        native: native.collect(),
        thermodynamics: thermodynamics.collect(),
        coefficients: a.iter().zip(b).map(|(a, b)| [*a, *b]).collect(),
        surface: surface.collect(),
    }
}

fn values(state: &PblState, x: usize) -> [f32; 4] {
    [&state.ustar, &state.oli, &state.wstar, &state.hmix].map(|grid| grid[[x, 0]])
}

#[test]
fn test_calcpar_derivation_meets_the_registered_rule_in_every_case() {
    let ctx = pollster::block_on(GpuContext::new()).expect("required WGSL adapter");
    let registration: Registration =
        serde_json::from_str(&fixture("device-registration-667.json")).unwrap();
    assert_eq!(registration.cases.len(), 10);
    let (columns, coefficients) = section(&fixture("input.txt"), SECTION_CASES);
    let output = fixture("output.txt");
    let original: Vec<[f32; 4]> = output
        .lines()
        .filter_map(|line| line.strip_prefix("P "))
        .map(|line| {
            let mut words = line.split_whitespace().skip(1);
            [(); 4]
                .map(|()| f32::from_bits(u32::from_str_radix(words.next().unwrap(), 16).unwrap()))
        })
        .collect();
    assert_eq!(original.len(), SECTION_CASES);

    let selected: Vec<_> = registration
        .cases
        .values()
        .map(|c| &columns[c.column])
        .collect();
    let (state, selection) = lanes(&selected, &coefficients).derive(&ctx, false);
    let mut used = BTreeMap::new();
    for (x, (name, case)) in registration.cases.iter().enumerate() {
        let expected = PblSelection {
            status: 2,
            iterations: case.iterations,
            sublevel: case.sublevel,
            level: case.level,
        };
        assert_eq!(selection[x], expected, "{name}");
        let device = values(&state, x);
        let mut parts = [0.0_f64; 4];
        for (index, bound) in case.bounds.into_iter().enumerate() {
            let words = [device[index], original[case.column][index]];
            let difference = (f64::from(words[0]) - f64::from(words[1])).abs();
            assert!(
                difference <= bound,
                "{name} value {index}: {words:?}, bound {bound:e}"
            );
            parts[index] = if bound > 0.0 { difference / bound } else { 0.0 };
        }
        used.insert(name, parts);
    }
    // A valid stress of zero: the floor of the original, and no estimate from the 10 m wind.
    let calm = registration
        .cases
        .keys()
        .position(|name| name == "calm-unstable");
    let calm = calm.unwrap();
    assert_eq!(selected[calm].scalars[3].to_bits(), 0);
    assert_eq!(state.ustar[[calm, 0]].to_bits(), 1.0e-8_f32.to_bits());
    println!(
        "CALCPAR-667: {}",
        json!({"adapter": GpuAdapterEvidence::from_context(&ctx), "part_of_bound": used})
    );
}

/// The original stops at this column. Its neighbour is complete, so the status belongs to the column.
#[test]
fn test_calcpar_derivation_reports_a_column_without_a_height() {
    let ctx = pollster::block_on(GpuContext::new()).expect("required WGSL adapter");
    let (valid, coefficients) = section(&fixture("input.txt"), SECTION_CASES);
    let (failing, same) = section(&fixture("failure-input.txt"), 1);
    assert_eq!(coefficients, same);
    let (state, selection) = lanes(&[&valid[0], &failing[0]], &coefficients).derive(&ctx, false);
    assert_eq!(selection[0].status, 2);
    assert_eq!(
        selection[1],
        PblSelection {
            status: 5,
            iterations: 0,
            sublevel: 0,
            level: 0
        }
    );
    assert_eq!(values(&state, 1), [0.0; 4], "no default height");
}

/// ERA5 has 137 levels. The bound counts the ground as a level, as the kernel does.
#[test]
fn test_calcpar_derivation_bounds_the_loop_iterations_of_an_invocation() {
    use crate::gpu::meteorology::pbl_surface::preparation::{
        derivation_iterations, LOOP_ITERATIONS,
    };
    assert_eq!(derivation_iterations(138), 9284);
    assert!(derivation_iterations(488) <= LOOP_ITERATIONS);
    assert!(derivation_iterations(489) > LOOP_ITERATIONS);
    assert!(derivation_iterations(usize::MAX) > LOOP_ITERATIONS);
}

/// The kernel refuses what no host check may have seen, for each input.
#[test]
fn test_calcpar_derivation_refuses_an_invalid_input() {
    let ctx = pollster::block_on(GpuContext::new()).expect("required WGSL adapter");
    let (columns, coefficients) = section(&fixture("input.txt"), SECTION_CASES);
    let status = |lanes: &Lanes| lanes.derive(&ctx, false).1[0].status;
    let valid = || lanes(&[&columns[2]], &coefficients);
    assert_eq!(status(&valid()), 2);
    for bad in [f32::NAN, f32::INFINITY, f32::NEG_INFINITY] {
        for word in 0..4 {
            let mut lanes = valid();
            lanes.surface[0][word] = bad;
            assert_eq!(status(&lanes), 3, "surface word {word}: {bad}");
        }
        for level in [0, 3] {
            for word in 0..2 {
                let mut lanes = valid();
                lanes.thermodynamics[level][word] = bad;
                assert_eq!(status(&lanes), 3, "thermodynamics {level} {word}: {bad}");
            }
        }
        for word in [1, 2] {
            let mut lanes = valid();
            lanes.native[3][word] = bad;
            assert_eq!(status(&lanes), 3, "wind word {word}: {bad}");
        }
        let mut lanes = valid();
        lanes.native[0][3] = bad;
        assert_eq!(status(&lanes), 3, "surface pressure: {bad}");
        let mut lanes = valid();
        lanes.coefficients[3][1] = bad;
        assert_eq!(status(&lanes), 3, "coefficient: {bad}");
    }
    let mut lanes = valid();
    lanes.native[0][3] = 0.0;
    assert_eq!(status(&lanes), 3, "a pressure of zero");
    let mut lanes = valid();
    lanes.thermodynamics[0][0] = 0.0;
    assert_eq!(status(&lanes), 3, "a temperature of zero");
}

#[cfg(feature = "eccodes")]
#[path = "calcpar_real_tests.rs"]
mod calcpar_real_tests;
