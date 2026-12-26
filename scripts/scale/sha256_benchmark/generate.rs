//! Takes the measured production code out of the simulator, so that the benchmark holds no copy.
//!
//! * The canonical encoder is compiled once for each implementation. Only its import changes.
//! * The reader of the prepared analyses and the lane packing come from the stage B runner.

use std::{env, fs, path::PathBuf};

const IMPLEMENTATIONS: [&str; 8] = [
    "sha2_010",
    "sha2_011",
    "ring",
    "aws_lc",
    "portable",
    "portable_bmi2",
    "system",
    "no_hash",
];

fn item(source: &str, start: &str) -> String {
    let from = source.find(start).unwrap_or_else(|| panic!("no `{start}`"));
    let length = source[from..].find("\n}\n").expect("end of the item") + 3;
    source[from..from + length].to_string()
}

fn main() {
    let root = PathBuf::from(env::var("CARGO_MANIFEST_DIR").expect("manifest")).join("../../..");
    let output = PathBuf::from(env::var("OUT_DIR").expect("output"));
    let read = |path: &str| {
        let path = root.join(path);
        println!("cargo:rerun-if-changed={}", path.display());
        fs::read_to_string(path)
            .expect("source")
            .replace("\r\n", "\n")
    };

    let encoder = read("src/meteorology/content_identity/binary.rs");
    let import = "use crate::content_digest::ContentDigest;";
    assert_eq!(encoder.matches(import).count(), 1, "one hash import");
    let encoder: String = encoder
        .lines()
        .filter(|line| !line.starts_with("//!"))
        .map(|line| format!("{line}\n"))
        .collect();
    for name in IMPLEMENTATIONS {
        let import_of =
            format!("use crate::implementations::{name}::{{Digest, Sha256 as ContentDigest}};");
        let text = encoder.replace(import, &import_of);
        fs::write(output.join(format!("encoder_{name}.rs")), text).expect("encoder");
    }

    let runner = read("src/bin/m1-scale-run.rs");
    let probe = read("src/bin/m1-scale-run/preparation_cost.rs");
    let mut workload = String::new();
    for name in [
        "Preparation",
        "PreparedGrid",
        "BundleLayout",
        "PreparedMember",
    ] {
        workload += "#[derive(serde::Deserialize)]\n#[allow(dead_code)]\n";
        workload += &item(&runner, &format!("struct {name} {{"));
    }
    for name in ["read_bundle", "field", "vertical_coordinate"] {
        workload += &item(&runner, &format!("fn {name}("));
    }
    for name in ["values", "uv_lanes_in_storage_order", "w_lanes"] {
        workload += &item(&probe, &format!("fn {name}("));
    }
    fs::write(output.join("workload.rs"), workload).expect("workload");
}
