//! Sources of this program, and its identity for evidence (#520). Rule: `src/build_identity.rs`.

use anyhow::Result;
use flexpart_gpu::{
    build_identity::{BuildIdentity, ProgramSources},
    content_digest::sha256_hex,
};
use serde::Serialize;
use std::{fs, path::Path};

/// All sources of `corpus-run`. The index decides which cases it runs.
const SOURCES: ProgramSources<'static> = ProgramSources {
    paths: &[
        "src/bin/corpus-run.rs",
        "src/bin/corpus-run",
        "fixtures/corpus/corpus.json",
    ],
    files: &[
        ("src/bin/corpus-run.rs", include_str!("../corpus-run.rs")),
        (
            "src/bin/corpus-run/canonical.rs",
            include_str!("canonical.rs"),
        ),
        (
            "src/bin/corpus-run/height_request.rs",
            include_str!("height_request.rs"),
        ),
        ("src/bin/corpus-run/program.rs", include_str!("program.rs")),
        (
            "src/bin/corpus-run/release_ensemble.rs",
            include_str!("release_ensemble.rs"),
        ),
        ("src/bin/corpus-run/route.rs", include_str!("route.rs")),
        (
            "src/bin/corpus-run/timestep_arm.rs",
            include_str!("timestep_arm.rs"),
        ),
        (
            "fixtures/corpus/corpus.json",
            include_str!("../../../fixtures/corpus/corpus.json"),
        ),
    ],
};

/// This program as evidence names it.
#[derive(Serialize)]
pub(super) struct Program {
    /// Revision of the clean checkout that has exactly the sources of this build.
    pub(super) revision: String,
    pub(super) executable_sha256: String,
    pub(super) build: BuildIdentity,
}

impl Program {
    /// # Errors
    /// Fails for a build from other sources than those of the checkout, and for a changed checkout.
    pub(super) fn of_this_checkout() -> Result<Self> {
        Ok(Self {
            revision: BuildIdentity::revision(Path::new(env!("CARGO_MANIFEST_DIR")), &SOURCES)?,
            executable_sha256: sha256_hex(&fs::read(std::env::current_exe()?)?),
            build: BuildIdentity::of(&SOURCES)?,
        })
    }
}
