use std::{env, ffi::OsStr, fs, path::PathBuf};

use anyhow::{bail, Context, Result};
use flexpart_gpu::meteorology::{
    vertical::{eta_dot_to_pressure_velocity, EtaDotPressureVelocity, NativeVerticalMotion},
    Snapshot,
};
use serde::Serialize;
use sha2::{Digest, Sha256};

#[derive(Debug, Serialize)]
struct SchemaIdentityReport {
    id: &'static str,
    version: u32,
}

#[derive(Debug, Serialize)]
struct EtaDotColumnReport {
    schema: SchemaIdentityReport,
    source_snapshot: String,
    source_snapshot_sha256: String,
    source_motion: String,
    source_motion_sha256: String,
    result: EtaDotPressureVelocity,
}

fn main() -> Result<()> {
    const USAGE: &str = "usage: eta-dot-column-report <snapshot.json> <eta-dot-motion.json> <output.json> [--trace-operands <eta-f32-le>]";
    let mut args = env::args_os().skip(1);
    let snapshot_path = args.next().map(PathBuf::from).context(USAGE)?;
    let motion_path = args.next().map(PathBuf::from).context(USAGE)?;
    let output = args.next().map(PathBuf::from).context(USAGE)?;
    let trace_path = match args.next() {
        None => None,
        Some(flag) if flag == OsStr::new("--trace-operands") => {
            Some(args.next().map(PathBuf::from).context(USAGE)?)
        }
        Some(_) => bail!(USAGE),
    };
    if args.next().is_some() {
        bail!(USAGE);
    }

    let source = fs::read_to_string(&snapshot_path)
        .with_context(|| format!("read canonical snapshot {}", snapshot_path.display()))?;
    let snapshot: Snapshot = serde_json::from_str(&source)
        .with_context(|| format!("parse canonical snapshot {}", snapshot_path.display()))?;
    let motion_source = fs::read_to_string(&motion_path)
        .with_context(|| format!("read native eta-dot motion {}", motion_path.display()))?;
    let motion: NativeVerticalMotion = serde_json::from_str(&motion_source)
        .with_context(|| format!("parse native eta-dot motion {}", motion_path.display()))?;

    let result = eta_dot_to_pressure_velocity(&snapshot, &motion).with_context(|| {
        format!(
            "eta-dot preprocessing {} + {}",
            snapshot_path.display(),
            motion_path.display()
        )
    })?;

    if let Some(trace_path) = trace_path {
        // Record the parsed operands to distinguish input rounding from errors
        // in the validation-only recurrence.
        use std::io::{BufWriter, Write};
        let file = fs::File::create_new(&trace_path)
            .with_context(|| format!("create operand trace {}", trace_path.display()))?;
        let mut trace = BufWriter::new(file);
        for value in &motion.values {
            trace.write_all(&value.to_le_bytes())?;
        }
        trace.flush()?;
    }

    let report = EtaDotColumnReport {
        schema: SchemaIdentityReport {
            id: "flexpart-gpu.eta-dot-column-report",
            version: 1,
        },
        source_snapshot: snapshot_path.to_string_lossy().into_owned(),
        source_snapshot_sha256: format!("{:x}", Sha256::digest(source.as_bytes())),
        source_motion: motion_path.to_string_lossy().into_owned(),
        source_motion_sha256: format!("{:x}", Sha256::digest(motion_source.as_bytes())),
        result,
    };
    let encoded = serde_json::to_string_pretty(&report)?;
    if let Some(parent) = output.parent() {
        fs::create_dir_all(parent)
            .with_context(|| format!("create output directory {}", parent.display()))?;
    }
    fs::write(&output, format!("{encoded}\n"))
        .with_context(|| format!("write candidate report {}", output.display()))?;
    Ok(())
}
