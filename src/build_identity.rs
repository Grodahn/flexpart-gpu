//! What a program was built from, and whether that is the checkout that runs it (#520).
//!
//! `build.rs` writes a digest of all sources of the library into the library, with compiler, profile and features.
//! A program adds its own sources. Evidence names a revision, and [`BuildIdentity::revision`] gives one only if the
//! sources of the build are those of the clean revision. A stale, changed or unknown build gets none.
//!
//! Not covered: the contents of the crates that `Cargo.lock` pins, and a profile that an environment variable of Cargo
//! changes beyond the optimization level. The hash of the executable covers them. Shared system libraries are not
//! identified.

pub mod inputs;

use inputs::{digest, digest_of_files, is_library_input, LIBRARY_INPUTS};
use serde::Serialize;
use std::{io, path::Path, process::Command};
use thiserror::Error;

/// Digest of the library sources as the build script saw them.
const LIBRARY_SHA256: Option<&str> = option_env!("FLEXPART_BUILD_SOURCES_SHA256");

/// Why a program is no build of the present checkout.
#[derive(Debug, Error)]
pub enum BuildIdentityError {
    /// The library was compiled without its build script.
    #[error("this build does not know its sources, so it gives no evidence")]
    Unknown,
    /// Git is missing or the folder is no checkout.
    #[error("git {command}: {reason}")]
    Git {
        /// Arguments of the call.
        command: String,
        /// What went wrong.
        reason: String,
    },
    /// The revision does not describe the files.
    #[error(
        "the checkout has changed tracked files, so its revision does not describe this run: {0}"
    )]
    Changed(String),
    /// A source of the checkout is missing.
    #[error("sources of the checkout: {0}")]
    Read(#[from] io::Error),
    /// The program has other sources than the revision.
    #[error(
        "this program was built from another version of the {0} than the checkout has. Build it again. If that \
         changes nothing, run `cargo clean -p flexpart-gpu` or remove files that Git does not track from the sources"
    )]
    OtherSources(&'static str),
}

/// Sources of one program, which are no part of the library.
pub struct ProgramSources<'a> {
    /// Files and folders that hold them, below the repository root.
    pub paths: &'a [&'a str],
    /// Name below the repository root and the text that was compiled.
    pub files: &'a [(&'a str, &'a str)],
}

impl ProgramSources<'_> {
    fn digest(&self) -> String {
        digest(
            self.files
                .iter()
                .map(|(name, text)| (*name, text.as_bytes())),
        )
    }
}

/// Everything that a build knows about itself. Two builds with an equal identity have equal sources and options.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct BuildIdentity {
    /// Digest of the sources of the library and of the program.
    pub sources_sha256: String,
    /// Cargo profile, `release` or `debug`.
    pub profile: &'static str,
    /// Optimization level of this profile.
    pub opt_level: &'static str,
    /// Target triple.
    pub target: &'static str,
    /// Enabled features without `default`, sorted.
    pub features: Vec<&'static str>,
    /// Additional flags of the compiler.
    pub rustflags: &'static str,
    /// Version of the compiler.
    pub rustc: &'static str,
}

impl BuildIdentity {
    /// Identity of this build with the sources of its program.
    ///
    /// # Errors
    /// Fails for a library without build script.
    pub fn of(program: &ProgramSources<'_>) -> Result<Self, BuildIdentityError> {
        let known = |value: Option<&'static str>| value.ok_or(BuildIdentityError::Unknown);
        let (library, own) = (known(LIBRARY_SHA256)?, program.digest());
        let features = known(option_env!("FLEXPART_BUILD_FEATURES"))?;
        Ok(Self {
            sources_sha256: digest([("library", library.as_bytes()), ("program", own.as_bytes())]),
            profile: known(option_env!("FLEXPART_BUILD_PROFILE"))?,
            opt_level: known(option_env!("FLEXPART_BUILD_OPT_LEVEL"))?,
            target: known(option_env!("FLEXPART_BUILD_TARGET"))?,
            features: features.split_whitespace().collect(),
            rustflags: known(option_env!("FLEXPART_BUILD_RUSTFLAGS"))?,
            rustc: known(option_env!("FLEXPART_BUILD_RUSTC"))?,
        })
    }

    /// Revision of the clean checkout `root` from which this program was built.
    ///
    /// # Errors
    /// Fails for a checkout with changed tracked files, and for a build from any other source. A source that Git does
    /// not track makes the build another one.
    pub fn revision(
        root: &Path,
        program: &ProgramSources<'_>,
    ) -> Result<String, BuildIdentityError> {
        revision_of(
            root,
            LIBRARY_SHA256.ok_or(BuildIdentityError::Unknown)?,
            program,
        )
    }
}

fn revision_of(
    root: &Path,
    library_sha256: &str,
    program: &ProgramSources<'_>,
) -> Result<String, BuildIdentityError> {
    let changes = git(root, &["status", "--porcelain", "--untracked-files=no"])?;
    if !changes.is_empty() {
        return Err(BuildIdentityError::Changed(changes.trim().to_string()));
    }
    let mut library = tracked(root, &LIBRARY_INPUTS)?;
    library.retain(|path| is_library_input(path));
    if digest_of_files(root, &library)? != library_sha256 {
        return Err(BuildIdentityError::OtherSources("library"));
    }
    if digest_of_files(root, &tracked(root, program.paths)?)? != program.digest() {
        return Err(BuildIdentityError::OtherSources("program"));
    }
    Ok(git(root, &["rev-parse", "HEAD"])?.trim().to_string())
}

/// Files that Git tracks at or below `paths`.
fn tracked(root: &Path, paths: &[&str]) -> Result<Vec<String>, BuildIdentityError> {
    let listing = git(root, &[&["ls-files", "-z", "--"], paths].concat())?;
    let names = listing.split('\0').filter(|name| !name.is_empty());
    Ok(names.map(str::to_string).collect())
}

fn git(root: &Path, arguments: &[&str]) -> Result<String, BuildIdentityError> {
    let failed = |reason: String| BuildIdentityError::Git {
        command: arguments.join(" "),
        reason,
    };
    let output = Command::new("git")
        .args(arguments)
        .current_dir(root)
        .output();
    let output = output.map_err(|error| failed(error.to_string()))?;
    if !output.status.success() {
        return Err(failed(String::from_utf8_lossy(&output.stderr).into_owned()));
    }
    String::from_utf8(output.stdout).map_err(|error| failed(error.to_string()))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    const PROGRAM: ProgramSources<'_> = ProgramSources {
        paths: &["src/bin/tool.rs", "src/bin/tool"],
        files: &[("src/bin/tool.rs", "fn main() {}\n")],
    };

    /// A committed checkout with one library source and one program, and the digest of a build from it.
    fn checkout() -> (tempfile::TempDir, String) {
        let folder = tempfile::tempdir().expect("folder");
        let root = folder.path();
        for (name, text) in [
            ("Cargo.toml", "[package]\n"),
            ("src/lib.rs", "//! Library\r\n"),
            ("src/shaders/a.wgsl", "// shader\n"),
            ("src/bin/tool.rs", "fn main() {}\r\n"),
            ("src/bin/other.rs", "fn main() {}\n"),
            ("docs/readme.md", "text\n"),
        ] {
            let path = root.join(name);
            fs::create_dir_all(path.parent().expect("parent")).expect("folder");
            fs::write(path, text).expect("file");
        }
        commit(root);
        let sources = ["Cargo.toml", "src/lib.rs", "src/shaders/a.wgsl"].map(String::from);
        let built = digest_of_files(root, &sources).expect("digest");
        (folder, built)
    }

    fn commit(root: &Path) {
        for arguments in [
            &["init", "-q"][..],
            &["add", "-A"],
            &[
                "-c",
                "user.name=test",
                "-c",
                "user.email=test@example.invalid",
                "-c",
                "commit.gpgsign=false",
                "commit",
                "-q",
                "-m",
                "state",
            ],
        ] {
            git(root, arguments).expect("git");
        }
    }

    #[test]
    fn test_build_of_the_clean_revision_gets_its_name() {
        let (folder, built) = checkout();
        let revision = revision_of(folder.path(), &built, &PROGRAM).expect("revision");
        assert_eq!(
            revision,
            git(folder.path(), &["rev-parse", "HEAD"])
                .expect("HEAD")
                .trim()
        );
        // A commit that changes no source leaves the build valid, and the new revision is the right one.
        fs::write(folder.path().join("docs/readme.md"), "other\n").expect("file");
        commit(folder.path());
        let next = revision_of(folder.path(), &built, &PROGRAM).expect("revision");
        assert_ne!(revision, next);
    }

    #[test]
    fn test_stale_changed_or_unknown_build_gets_no_revision() {
        let refusal = |change: &dyn Fn(&Path)| {
            let (folder, built) = checkout();
            change(folder.path());
            revision_of(folder.path(), &built, &PROGRAM)
                .expect_err("refused")
                .to_string()
        };
        let edit = |name: &'static str| {
            move |root: &Path| fs::write(root.join(name), "changed\n").expect("file")
        };
        // Any changed tracked file, because the revision names all of them.
        for name in [
            "src/lib.rs",
            "src/bin/tool.rs",
            "src/bin/other.rs",
            "docs/readme.md",
        ] {
            let error = refusal(&edit(name));
            assert!(
                error.contains("changed tracked files") && error.contains(name),
                "{error}"
            );
        }
        // The checkout moved on after the build.
        for (name, part) in [
            ("src/lib.rs", "library"),
            ("src/shaders/a.wgsl", "library"),
            ("src/new.rs", "library"),
            ("vendor/crate/lib.rs", "library"),
            ("src/bin/tool.rs", "program"),
            ("src/bin/tool/part.rs", "program"),
        ] {
            let error = refusal(&|root| {
                fs::create_dir_all(root.join(name).parent().expect("parent")).expect("folder");
                edit(name)(root);
                commit(root);
            });
            assert!(
                error.contains(&format!("version of the {part}")),
                "{name}: {error}"
            );
        }
        let removed = refusal(&|root| {
            fs::remove_file(root.join("src/shaders/a.wgsl")).expect("file");
            commit(root);
        });
        assert!(removed.contains("version of the library"), "{removed}");
        let (folder, _) = checkout();
        // A build that saw a file that Git does not track.
        let other = revision_of(folder.path(), &"0".repeat(64), &PROGRAM).expect_err("refused");
        assert!(matches!(other, BuildIdentityError::OtherSources("library")));
        let no_checkout = tempfile::tempdir().expect("folder");
        let error = revision_of(no_checkout.path(), "", &PROGRAM).expect_err("refused");
        assert!(matches!(error, BuildIdentityError::Git { .. }), "{error}");
    }

    #[test]
    fn test_digest_covers_names_contents_and_borders_but_no_line_ends() {
        let of = |files: &[(&str, &str)]| digest(files.iter().map(|(n, t)| (*n, t.as_bytes())));
        let first = of(&[("a", "1\n"), ("b", "2")]);
        assert_eq!(first, of(&[("b", "2"), ("a", "1\r\n")]));
        for other in [
            &[("a", "1\n"), ("b", "3")][..],
            &[("a", "1\n"), ("c", "2")],
            &[("a", "1\n")],
            &[("a", "1\nb"), ("", "2")],
            &[("a", "1\r"), ("b", "2")],
        ] {
            assert_ne!(first, of(other), "{other:?}");
        }
    }

    #[test]
    fn test_inputs_leave_programs_and_foreign_files_out() {
        for path in [
            "src/lib.rs",
            "src/gpu/binary.rs",
            "vendor/a/b",
            "Cargo.lock",
            "build.rs",
        ] {
            assert!(is_library_input(path), "{path}");
        }
        for path in [
            "src/bin/corpus-run.rs",
            "docs/a.md",
            "srcs/a.rs",
            "Cargo.tomlx",
        ] {
            assert!(!is_library_input(path), "{path}");
        }
    }

    /// This very build: the build script ran and knows its options.
    #[test]
    fn test_this_build_knows_its_options() {
        let build = BuildIdentity::of(&PROGRAM).expect("identity");
        assert_eq!(build.profile == "debug", cfg!(debug_assertions));
        assert_eq!(
            build.features.contains(&"eccodes"),
            cfg!(feature = "eccodes")
        );
        assert!(build.rustc.starts_with("rustc ") && build.sources_sha256.len() == 64);
        let other = ProgramSources {
            files: &[("src/bin/tool.rs", "")],
            ..PROGRAM
        };
        let other = BuildIdentity::of(&other).expect("identity");
        assert_ne!(build.sources_sha256, other.sources_sha256);
    }
}
