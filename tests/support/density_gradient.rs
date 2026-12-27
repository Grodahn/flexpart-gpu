//! Original 11.2 density cases of #625 as canonical snapshots.
use flexpart_gpu::meteorology::Snapshot;
use serde_json::{json, Value};
use std::collections::BTreeMap;

pub const CASES: [&str; 8] = [
    "dry",
    "moist",
    "superadiabatic",
    "inversion",
    "relief",
    "order",
    "real-lowland",
    "real-relief",
];

/// One original row: common height, column height, model density, density, gradient.
pub type Node = [f32; 5];

pub struct Case {
    pub nx: usize,
    pub ny: usize,
    /// Model levels with the artificial ground.
    pub levels: usize,
    /// The two analyses, x fastest.
    pub snapshots: [Snapshot; 2],
    /// Stored original rows by analysis (0 or 1), column (x fastest) and level (from 0).
    pub nodes: BTreeMap<(usize, usize, usize), Node>,
}

pub fn path(relative: &str) -> std::path::PathBuf {
    std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("fixtures/turbulence/density-gradient-625-v1")
        .join(relative)
}

fn rows(relative: &str) -> Vec<Vec<String>> {
    std::fs::read_to_string(path(relative))
        .unwrap()
        .lines()
        .map(|line| line.split_whitespace().map(Into::into).collect())
        .collect()
}

fn numbers<T: std::str::FromStr>(row: &[String]) -> Vec<T> {
    row.iter()
        .map(|word| word.parse().ok().expect("number"))
        .collect()
}

/// Read the prescribed columns and the original output of one case.
pub fn load(name: &str) -> Case {
    let input = rows(&format!("input/{name}.txt"));
    let queries: usize = numbers::<usize>(&input[1]).iter().sum();
    let mut input = input[2 + queries..].iter();
    let shape = numbers::<usize>(input.next().unwrap());
    let (nx, ny, layers) = (shape[0], shape[1], shape[2]);
    let half: Vec<Vec<f32>> = (0..=layers)
        .map(|_| numbers(input.next().unwrap()))
        .collect();
    let snapshots = [0, 1].map(|memory| {
        let columns: Vec<_> = (0..nx * ny)
            .map(|_| {
                let surface: Vec<f32> = numbers(input.next().unwrap());
                let profile: Vec<Vec<f32>> = (0..layers)
                    .map(|_| numbers(input.next().unwrap()))
                    .collect();
                (surface, profile)
            })
            .collect();
        snapshot([nx, ny, layers], memory, &half, &columns)
    });
    assert!(input.next().is_none(), "{name}: more input than declared");
    let nodes: BTreeMap<_, _> = rows(&format!("output/{name}.txt"))
        .iter()
        .filter(|row| row[0] == "NODE")
        .map(|row| {
            let key = numbers::<usize>(&row[1..5]);
            let values: Vec<f32> = numbers(&row[5..]);
            (
                (key[0] - 1, key[1] + nx * key[2], key[3] - 1),
                values.try_into().unwrap(),
            )
        })
        .collect();
    assert!(!nodes.is_empty());
    Case {
        nx,
        ny,
        levels: layers + 1,
        snapshots,
        nodes,
    }
}

/// Digest of the verified original executable whose objects the driver links.
pub fn executable_digest() -> String {
    let receipt = std::fs::read(path("oracle.json")).unwrap();
    let receipt: Value = serde_json::from_slice(&receipt).unwrap();
    let digest = &receipt["view"]["build"]["oracle_executable_sha256"];
    digest.as_str().unwrap().into()
}

/// All original outputs in the order of [`CASES`].
pub fn output_bytes() -> Vec<u8> {
    CASES
        .iter()
        .flat_map(|name| std::fs::read(path(&format!("output/{name}.txt"))).unwrap())
        .collect()
}

pub fn revision() -> String {
    std::env::var("FLEXPART_GPU_CANDIDATE_REVISION").unwrap_or_else(|_| {
        let git = std::process::Command::new("git")
            .args(["rev-parse", "HEAD"])
            .output()
            .unwrap();
        String::from_utf8(git.stdout).unwrap().trim().into()
    })
}

/// Levels are stored top to bottom, like the prepared ERA5 analyses.
fn snapshot(
    [nx, ny, layers]: [usize; 3],
    memory: usize,
    half: &[Vec<f32>],
    columns: &[(Vec<f32>, Vec<Vec<f32>>)],
) -> Snapshot {
    let mut base: Value = serde_json::from_str(include_str!(
        "../../fixtures/vertical/synthetic-column-v1.json"
    ))
    .unwrap();
    base["horizontal_grid"]["nx"] = json!(nx);
    base["horizontal_grid"]["ny"] = json!(ny);
    let a: Vec<f32> = half.iter().rev().map(|row| row[0]).collect();
    let b: Vec<f32> = half.iter().rev().map(|row| row[1]).collect();
    let interfaces: Vec<f32> = a.iter().zip(&b).map(|(a, b)| a + b * 100_000.0).collect();
    let coordinate = &mut base["vertical_coordinate"];
    coordinate["level_values"] = json!(interfaces
        .windows(2)
        .map(|w| 0.5 * (w[0] + w[1]))
        .collect::<Vec<_>>());
    coordinate["interface_values"] = json!(interfaces);
    coordinate["hybrid_a_interface_pa"] = json!(a);
    coordinate["hybrid_b_interface"] = json!(b);
    let templates = base["fields"].as_array().unwrap().clone();
    let surface = |lane: usize| -> Vec<f32> { columns.iter().map(|c| c.0[lane]).collect() };
    let profile = |lane: usize| -> Vec<f32> {
        (0..layers)
            .rev()
            .flat_map(|k| columns.iter().map(move |c| c.1[k][lane]))
            .collect()
    };
    let flat = vec![0.0; columns.len()];
    let calm = vec![0.0; columns.len() * layers];
    let fields = [
        ("surface_pressure", "pascal", "non_negative", surface(0)),
        ("temperature2m", "kelvin", "signed_scalar", surface(1)),
        ("dewpoint2m", "kelvin", "signed_scalar", surface(2)),
        ("temperature", "kelvin", "signed_scalar", profile(0)),
        (
            "specific_humidity",
            "kilogram_per_kilogram",
            "non_negative",
            profile(1),
        ),
        ("orography", "meter", "signed_scalar", flat.clone()),
        // The original case has no wind. The U/V source still needs the fields.
        (
            "wind_u",
            "meter_per_second",
            "positive_eastward",
            calm.clone(),
        ),
        ("wind_v", "meter_per_second", "positive_northward", calm),
        (
            "wind_u10m",
            "meter_per_second",
            "positive_eastward",
            flat.clone(),
        ),
        ("wind_v10m", "meter_per_second", "positive_northward", flat),
    ]
    .map(|(id, unit, sign, values)| {
        let volume = values.len() > columns.len();
        let mut field = templates[usize::from(volume)].clone();
        field["id"] = json!(id);
        field["unit"] = json!(unit);
        field["sign"] = json!(sign);
        field["shape"] = if volume {
            json!([nx, ny, layers])
        } else {
            json!([nx, ny])
        };
        field["values"] = json!(values);
        field["time"]["valid_time_epoch_seconds"] = json!(memory * 3600);
        if id == "orography" {
            field["time"]["kind"] = json!("static");
        }
        field
    });
    base["fields"] = json!(fields);
    serde_json::from_value(base).unwrap()
}
