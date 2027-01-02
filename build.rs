//! Writes into the library what it was built from: `src/build_identity.rs` compares it with the checkout.
//!
//! No Git here. A revision in the build would rebuild everything after each commit, and a build without Git has to
//! work. The digest of the sources is the same information: at run time it has to be that of the revision.

use std::{
    env, fs, io,
    path::{Path, PathBuf},
    process::Command,
};

#[path = "src/build_identity/inputs.rs"]
mod inputs;
use inputs::{digest_of_files, is_library_input, LIBRARY_INPUTS};

/// Separator of compiler flags in `CARGO_ENCODED_RUSTFLAGS`.
const FLAG_SEPARATOR: char = '\u{1f}';

/// Path with `/` below the repository root.
fn name(path: &Path) -> String {
    path.to_str()
        .expect("source paths are UTF-8")
        .replace('\\', "/")
}

/// All library inputs at or below `path`.
fn collect(path: &Path, found: &mut Vec<String>) -> io::Result<()> {
    if !path.is_dir() {
        if is_library_input(&name(path)) {
            found.push(name(path));
        }
        return Ok(());
    }
    for entry in fs::read_dir(path)? {
        collect(&entry?.path(), found)?;
    }
    Ok(())
}

/// Ask for a new run after a change below `path`. Cargo watches a folder with all that it contains.
fn watch(path: &Path) -> io::Result<()> {
    if name(path) != "src" {
        println!("cargo:rerun-if-changed={}", name(path));
        return Ok(());
    }
    for entry in fs::read_dir(path)? {
        let path = entry?.path();
        if name(&path) != "src/bin" {
            watch(&path)?;
        }
    }
    Ok(())
}

fn variable(name: &str) -> String {
    env::var(name).unwrap_or_default()
}

fn compiler() -> Option<String> {
    let version = Command::new(env::var_os("RUSTC")?)
        .arg("--version")
        .output()
        .ok()?;
    Some(String::from_utf8(version.stdout).ok()?.trim().to_string())
}

fn main() -> io::Result<()> {
    let root = PathBuf::from(env::var_os("CARGO_MANIFEST_DIR").expect("set by Cargo"));
    env::set_current_dir(&root)?;
    let mut files = Vec::new();
    for input in LIBRARY_INPUTS {
        // A packaged crate has no fixtures. Its digest is not that of a checkout, which is right.
        if Path::new(input).exists() {
            collect(Path::new(input), &mut files)?;
            watch(Path::new(input))?;
        }
    }
    let features = env::vars().filter_map(|(name, _)| {
        let feature = name.strip_prefix("CARGO_FEATURE_")?;
        Some(feature.to_lowercase().replace('_', "-"))
    });
    let mut features: Vec<_> = features.filter(|feature| feature != "default").collect();
    features.sort();
    let flags = variable("CARGO_ENCODED_RUSTFLAGS").replace(FLAG_SEPARATOR, " ");
    for (name, value) in [
        ("SOURCES_SHA256", digest_of_files(Path::new("."), &files)?),
        ("PROFILE", variable("PROFILE")),
        ("OPT_LEVEL", variable("OPT_LEVEL")),
        ("TARGET", variable("TARGET")),
        ("FEATURES", features.join(" ")),
        ("RUSTFLAGS", flags),
        ("RUSTC", compiler().unwrap_or_default()),
    ] {
        println!("cargo:rustc-env=FLEXPART_BUILD_{name}={value}");
    }
    Ok(())
}
