//! Which files the compiler read for a program of this package, from the reports that it leaves beside its outputs.
//!
//! A target folder also holds reports of earlier builds. So a report counts only for what it describes: that of the
//! program by the bytes of its output, and that of the library by the build identity that the program states.
//! The newest report would be wrong, because a name can disappear from a target folder without its report.

use flexpart_gpu::build_identity::inputs::{digest, digest_of_files};
use serde_json::{json, Value};
use std::{
    collections::{BTreeMap, BTreeSet},
    fs, io,
    path::{Path, PathBuf},
};

/// Files of the repository that the compiler read, below its root and with `/`.
pub type Sources = BTreeSet<String>;

/// Report of one output that still exists.
struct Report {
    output: PathBuf,
    sources: Vec<String>,
    /// Variables that the source text read while it was compiled.
    variables: BTreeMap<String, String>,
}

/// Folders with the outputs of `package`. Cargo has one for all units, or one for each unit.
fn output_folders(executable: &Path, package: &str) -> Result<Vec<PathBuf>, String> {
    let profile = executable
        .ancestors()
        .skip(1)
        .find(|folder| folder.join("build").is_dir())
        .ok_or("the program lies in no target folder")?;
    let mut folders = vec![profile.join("deps")];
    if let Ok(units) = fs::read_dir(profile.join("build").join(package)) {
        for unit in units {
            folders.push(unit.map_err(|error| error.to_string())?.path().join("out"));
        }
    }
    folders.retain(|folder| folder.is_dir());
    Ok(folders)
}

/// One report for each rule in `text` whose output lies in `folder`.
fn parse(folder: &Path, text: &str) -> Vec<Report> {
    let variables = text.lines().filter_map(|line| {
        let (name, value) = line.strip_prefix("# env-dep:")?.split_once('=')?;
        Some((name.to_string(), value.replace("\\\\", "\\")))
    });
    let variables: BTreeMap<_, _> = variables.collect();
    let rules = text.lines().filter_map(|line| {
        let (made, sources) = line.split_once(": ")?;
        let output = folder.join(made.rsplit(['/', '\\']).next()?);
        let sources = sources.replace("\\ ", "\0");
        let sources = sources.split_whitespace();
        (!line.starts_with('#') && output.is_file()).then(|| Report {
            output,
            sources: sources.map(|file| file.replace('\0', " ")).collect(),
            variables: variables.clone(),
        })
    });
    rules.collect()
}

fn reports(executable: &Path, package: &str) -> Result<Vec<Report>, String> {
    let mut found = Vec::new();
    for folder in output_folders(executable, package)? {
        for entry in fs::read_dir(&folder).map_err(|error| error.to_string())? {
            let path = entry.map_err(|error| error.to_string())?.path();
            if path.extension().is_some_and(|extension| extension == "d") {
                let text = fs::read_to_string(&path).map_err(|error| error.to_string())?;
                found.extend(parse(&folder, &text));
            }
        }
    }
    Ok(found)
}

fn is_same_file(a: &Path, b: &Path) -> io::Result<bool> {
    Ok(a.metadata()?.len() == b.metadata()?.len() && fs::read(a)? == fs::read(b)?)
}

/// Sources inside `root`. Everything else belongs to the toolchain or to a crate that `Cargo.lock` pins.
fn in_repository(root: &Path, report: &Report) -> Result<Sources, String> {
    let root = root.canonicalize().map_err(|error| error.to_string())?;
    let mut sources = Sources::new();
    for file in &report.sources {
        let path = root.join(file).canonicalize();
        let path = path.map_err(|error| format!("{file}: {error}"))?;
        if let Ok(name) = path.strip_prefix(&root) {
            let name = name.to_str().ok_or("a name is no UTF-8")?;
            sources.insert(name.replace('\\', "/"));
        }
    }
    Ok(sources)
}

/// The identity that a program states, if it was built from the sources `program` and the library of this report.
fn identity(root: &Path, program: &Sources, library: &Report) -> Option<Value> {
    let value = |name: &str| library.variables.get(&format!("FLEXPART_BUILD_{name}"));
    let program: Vec<_> = program.iter().cloned().collect();
    let program = digest_of_files(root, &program).ok()?;
    let library = value("SOURCES_SHA256")?;
    let features: Vec<_> = value("FEATURES")?.split_whitespace().collect();
    Some(json!({
        "sources_sha256": digest([("library", library.as_bytes()), ("program", program.as_bytes())]),
        "profile": value("PROFILE")?, "opt_level": value("OPT_LEVEL")?, "target": value("TARGET")?,
        "features": features, "rustflags": value("RUSTFLAGS")?, "rustc": value("RUSTC")?,
    }))
}

/// Sources of `executable` and of the library that it links.
///
/// `stated` is the build that the program states about itself. It holds a digest of both, so a library report fits
/// only if the program also lists exactly the files that the compiler read for it.
///
/// # Errors
/// Fails if a report is missing, or if it is not clear which one describes the program or its library.
pub fn compiled_sources(
    root: &Path,
    package: &str,
    executable: &Path,
    stated: &Value,
) -> Result<(Sources, Sources), String> {
    let reports = reports(executable, package)?;
    let mut programs = Vec::new();
    for report in &reports {
        if is_same_file(&report.output, executable).map_err(|error| error.to_string())? {
            programs.push(report);
        }
    }
    let [program] = programs[..] else {
        return Err(format!("{} reports describe the program", programs.len()));
    };
    let program = in_repository(root, program)?;
    let library = format!("lib{}", package.replace('-', "_"));
    let mut libraries = Vec::new();
    for report in &reports {
        let name = report.output.file_name().and_then(|name| name.to_str());
        let is_library =
            name.is_some_and(|name| name.starts_with(&library) && name.ends_with(".rlib"));
        if is_library && identity(root, &program, report).as_ref() == Some(stated) {
            libraries.push(in_repository(root, report)?);
        }
    }
    // `cargo build` and `cargo test` link two libraries of one identity: other features of the crates, equal sources.
    libraries.dedup();
    match &libraries[..] {
        [library] => Ok((program, library.clone())),
        [] => Err(
            "no report describes the library of the program, or the program lists other sources \
             than the compiler read for it"
                .into(),
        ),
        _ => Err("two reports of the library of the program disagree".into()),
    }
}
