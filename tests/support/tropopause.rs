//! Columns and original 11.2 heights of #651 (`fixtures/meteorology/tropopause-651-v1`).
#![allow(dead_code)] // the kernel tests of the library and the preparation test use different parts

use std::path::{Path, PathBuf};

pub struct Column {
    /// Surface pressure \[Pa\], 2 m temperature and dew point \[K\].
    pub surface: [f32; 3],
    /// Bottom to top, without the ground.
    pub temperature: Vec<f32>,
    pub humidity: Vec<f32>,
    /// Height that the original assigned, or `None` if it assigned nothing.
    pub tropopause: Option<f32>,
    /// All level heights of the original, ground first. Empty for the real columns.
    pub heights: Vec<f32>,
}

pub struct Group {
    pub name: String,
    pub nx: usize,
    pub ny: usize,
    pub south_latitude: f32,
    pub latitude_step: f32,
    /// Coefficients of the level centres, bottom to top, without the ground.
    pub a: Vec<f32>,
    pub b: Vec<f32>,
    /// x fastest.
    pub columns: Vec<Column>,
}

pub fn path(name: &str) -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("fixtures/meteorology/tropopause-651-v1")
        .join(name)
}

fn word(text: &str) -> f32 {
    f32::from_bits(u32::from_str_radix(text, 16).expect("hexadecimal word"))
}

fn words(line: &str) -> Vec<f32> {
    line.split_whitespace().map(word).collect()
}

/// The original keeps an old value in these cells. The registration names them.
fn is_missing(group: &str, x: usize) -> bool {
    group.starts_with("missing") || (group == "stale-after" && (x == 1 || x == 3))
}

/// Groups of `real-columns.txt` or `synthetic-columns.txt` with their original rows.
pub fn load(file: &str) -> Vec<Group> {
    let input = std::fs::read_to_string(path(file)).unwrap();
    let output = std::fs::read_to_string(path("output.txt")).unwrap();
    let original = |kind: &str, group: &str, x: usize, y: usize| -> Option<Vec<&str>> {
        let start = format!("{kind} {group} {x} {y} ");
        let mut rows = output.lines().filter_map(|line| line.strip_prefix(&start));
        let row = rows.next()?;
        assert!(rows.next().is_none(), "repeated row {start}");
        Some(row.split_whitespace().collect())
    };
    let mut lines = input.lines();
    let mut groups = Vec::new();
    while let Some(header) = lines.next() {
        let header: Vec<_> = header.split_whitespace().collect();
        let [nx, ny, levels] = [1, 2, 3].map(|i| header[i].parse::<usize>().unwrap());
        let name = header[0].to_owned();
        let mut next = |count: usize| {
            let values = words(lines.next().unwrap());
            assert_eq!(values.len(), count, "{name}");
            values
        };
        let (a, b) = (next(levels), next(levels));
        let columns = (0..nx * ny)
            .map(|index| {
                let (x, y) = (index % nx, index / nx);
                let surface = next(3).try_into().unwrap();
                let (temperature, humidity) = (next(levels), next(levels));
                let height = word(original("T", &name, x, y).expect("original row")[0]);
                let trace = original("Z", &name, x, y).unwrap_or_default();
                Column {
                    surface,
                    temperature,
                    humidity,
                    tropopause: (!is_missing(&name, x)).then_some(height),
                    heights: trace.into_iter().map(word).collect(),
                }
            })
            .collect();
        groups.push(Group {
            south_latitude: word(header[6]),
            latitude_step: word(header[7]),
            name,
            nx,
            ny,
            a,
            b,
            columns,
        });
    }
    groups
}
