//! Which files the library is built from, and one digest of them.
//!
//! The build script compiles this file too, so the digest of the build and that of a checkout have one owner.
//! It therefore uses only `std` and `sha2`.

use sha2::{Digest, Sha256};
use std::{fmt::Write, fs, io, path::Path};

/// Files and folders that decide what the library does, below the repository root.
///
/// `tests/corpus_candidate_export_520.rs` compares them with the files that the compiler reports.
pub const LIBRARY_INPUTS: [&str; 12] = [
    "Cargo.lock",
    "Cargo.toml",
    "build.rs",
    "src",
    "vendor",
    // Embedded by the native ERA5 decoder (`src/io/era5_etex/native.rs`).
    "fixtures/etex/native-mini/request.json",
    "fixtures/etex/native-mini/request-next-day.json",
    "fixtures/etex/native-mini/era5-19941023-151821-lnsp.request.json",
    "fixtures/etex/native-mini/era5-19941024-000306-lnsp.request.json",
    "fixtures/meteorology/era5-etex-native-omega-v2.decision.json",
    // Embedded by `src/reference/mod.rs` and the vertical sampling.
    "fixtures/interpolation/contract-v2.json",
    "reference/flexpart-11.2.json",
];

/// Programs are no part of the library. Each one covers its own sources, so an edit there rebuilds no library.
pub const PROGRAMS: &str = "src/bin/";

/// Whether the file at `path`, with `/` and below the repository root, is an input of the library.
#[must_use]
pub fn is_library_input(path: &str) -> bool {
    let is_listed = LIBRARY_INPUTS.iter().any(|input| {
        let rest = path.strip_prefix(input);
        rest.is_some_and(|rest| rest.is_empty() || rest.starts_with('/'))
    });
    is_listed && !path.starts_with(PROGRAMS)
}

/// Lowercase hexadecimal SHA-256 over names and contents of `files`, independent of their order.
///
/// Every CR LF counts as LF, because a checkout decides about line ends.
#[must_use]
pub fn digest<'a>(files: impl IntoIterator<Item = (&'a str, &'a [u8])>) -> String {
    let mut files: Vec<_> = files.into_iter().collect();
    files.sort_unstable();
    let mut digest = Sha256::new();
    for (name, content) in files {
        let content = with_lf(content);
        for part in [name.as_bytes(), &content] {
            // The length keeps the end of one part apart from the start of the next.
            digest.update((part.len() as u64).to_le_bytes());
            digest.update(part);
        }
    }
    let mut text = String::new();
    for byte in digest.finalize() {
        write!(text, "{byte:02x}").expect("a String accepts all text");
    }
    text
}

fn with_lf(content: &[u8]) -> Vec<u8> {
    let mut lines = Vec::with_capacity(content.len());
    for (index, byte) in content.iter().enumerate() {
        if *byte != b'\r' || content.get(index + 1) != Some(&b'\n') {
            lines.push(*byte);
        }
    }
    lines
}

/// Digest of the files `paths` below `root`.
///
/// # Errors
/// Returns the error of the first file that cannot be read.
pub fn digest_of_files(root: &Path, paths: &[String]) -> io::Result<String> {
    let read = |path: &String| {
        let content = fs::read(root.join(path));
        content.map_err(|error| io::Error::new(error.kind(), format!("{path}: {error}")))
    };
    let contents = paths.iter().map(read).collect::<io::Result<Vec<_>>>()?;
    Ok(digest(
        paths
            .iter()
            .map(String::as_str)
            .zip(contents.iter().map(Vec::as_slice)),
    ))
}
