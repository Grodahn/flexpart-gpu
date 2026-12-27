//! The two rows of the unmodified 11.2 routine `advance` that reach the model top (#62).

use sha2::{Digest, Sha256};

const FIXTURE: &str = "fixtures/turbulence/vertical-boundaries-62-v1";

fn read(name: &str) -> String {
    let path = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
        .join(FIXTURE)
        .join(name);
    std::fs::read_to_string(&path).unwrap_or_else(|error| panic!("{}: {error}", path.display()))
}

/// Result of one call: `A case call itime z u v w icbt idt nstop h`.
pub(crate) struct ModelTopRow {
    /// Height after the call \[m\], a binary64 value in the original.
    pub(crate) height_m: f64,
    /// `nstop`: the trajectory ends.
    pub(crate) stopped: bool,
}

impl ModelTopRow {
    pub(crate) const REVISION: &'static str = "d511c8cf8877a7fd1e57c48308706d0930687a62";

    pub(crate) fn read(case: &str) -> Self {
        let output = read("output.txt");
        let rows: Vec<Vec<&str>> = output
            .lines()
            .map(|line| line.split_whitespace().collect())
            .filter(|words: &Vec<&str>| words.first() == Some(&"A") && words.get(1) == Some(&case))
            .collect();
        assert_eq!(rows.len(), 1, "one call of {case}");
        assert_eq!(rows[0].len(), 12, "columns of {case}");
        Self {
            height_m: rows[0][4].parse().expect("height"),
            stopped: match rows[0][10] {
                "T" => true,
                "F" => false,
                other => panic!("nstop of {case}: {other}"),
            },
        }
    }

    /// Hash of the original output. The receipt must name the same one.
    pub(crate) fn output_sha256() -> String {
        let output = read("output.txt").replace("\r\n", "\n");
        let hash = format!("{:x}", Sha256::digest(output.as_bytes()));
        assert_eq!(
            Self::receipt()["sha256"][format!("{FIXTURE}/output.txt")],
            hash.as_str()
        );
        hash
    }

    pub(crate) fn executable_sha256() -> String {
        let receipt = Self::receipt();
        let hash = receipt["view"]["build"]["oracle_executable_sha256"].as_str();
        hash.expect("identity of the original build").into()
    }

    fn receipt() -> serde_json::Value {
        serde_json::from_str(&read("oracle.json")).expect("receipt of the original")
    }
}
