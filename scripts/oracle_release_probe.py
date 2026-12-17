#!/usr/bin/env python3
"""Run issue-owned direct routine probes against the qualified FLEXPART target build.

Issue #322 regenerates existing original-derived physics references against
FLEXPART 11.2. Every probe links an issue-owned observation driver to the
unmodified 11.2 objects of the #318 shared build cache. This module owns the
common part of that path, so no generator compiles the release itself:

* select the explicit target reference (#317) and verify the pristine release;
* prepare or reuse the qualified cache entry and validate its receipt;
* optionally compile a second, independent build of the same pinned release
  in scratch storage outside the cache (reproducibility controls);
* execute a probe recipe in the locked image with no network, read-only
  build/repository mounts and the qualified OpenMP runtime profile;
* write a #53 run-manifest receipt that binds the probe outputs to the
  target revision, the build receipt and the probe executable.

The receipt is oracle-only. A direct probe has no #51 corpus case, so its
case binding is the probe's canonical input document and attribution stays
``PARTIAL``. It never claims candidate parity.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
if str(SCRIPTS / "provenance") not in sys.path:
    sys.path.insert(0, str(SCRIPTS / "provenance"))

import oracle_release_build as release  # noqa: E402
from oracle_build_cache import build_artifacts, sha256  # noqa: E402
from oracle_reference import ReferenceSelection, require_run_reference, resolve_reference  # noqa: E402
import run_provenance as provenance  # noqa: E402

PROJECT = SCRIPTS.parent
STATUS_PATH = Path("target/oracle-11.2/probe-build-status.json")
REPOSITORY_MOUNT = "/workspace/flexpart-gpu"
BUILD_MOUNT = "/oracle-build"
PROBE_MOUNT = "/probe"
RECEIPT_STATUS = "ORACLE_PROBE_EXECUTED"


class ProbeError(ValueError):
    """Missing, stale or inconsistent probe evidence; never a successful result."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ProbeError(message)


TEXT_SUFFIXES = frozenset({".f90", ".sh", ".py", ".json", ".txt", ".md"})


def text_sha256(path: Path) -> str:
    """Hash text with normalized line endings, so Windows checkouts agree with CI."""
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def content_sha256(path: Path) -> str:
    """Line-ending independent identity for text evidence; exact bytes otherwise."""
    return text_sha256(path) if path.suffix in TEXT_SUFFIXES else sha256(path)


@dataclass(frozen=True)
class QualifiedBuild:
    """One verified compilation of the pinned target release."""

    selection: ReferenceSelection
    checkout: Path
    identity: dict
    metadata: Path
    artifacts: Path
    image_id: str
    origin: str
    artifacts_sha256: dict
    flexpart_executable_sha256: str

    @property
    def profile(self) -> dict:
        return json.loads(self.selection.manifest_path.read_bytes())["execution_profile"]

    def provenance(self) -> dict:
        """Identity of the linked original objects for fixture provenance."""
        return {
            "reference_version": self.selection.version,
            "pinned_commit": self.selection.pinned_commit,
            "reference_manifest_sha256": self.selection.manifest_sha256,
            "build_origin": self.origin,
            "build_cache_key": self.identity["cache_key"],
            "build_receipt_sha256": sha256(self.metadata) if self.origin == "cache" else None,
            "docker_image_id": self.image_id,
            "build_profile": self.identity["build_profile"],
            "flexpart_executable_sha256": self.flexpart_executable_sha256,
            "artifacts_sha256": self.artifacts_sha256,
            "source": self.identity["source"],
        }


def _expected_identity(project: Path, selection: ReferenceSelection, checkout: Path) -> tuple[dict, str]:
    from oracle_ci_images import locked_image

    image = locked_image(project, "fortran", pull=False)
    toolchain = release.toolchain_identity(image["image_id"])
    return release.release_identity(project, selection, checkout, image, toolchain), toolchain


def qualified_build(project: Path = PROJECT, checkout: Path | None = None) -> QualifiedBuild:
    """Prepare or reuse the #318 cache entry and verify every recorded identity."""
    selection = resolve_reference("target", root=project)
    source = release.selected_checkout(project, selection, checkout)
    status_path = project / STATUS_PATH
    status_path.parent.mkdir(parents=True, exist_ok=True)
    release.prepare_release(project, selection, source, status_path)
    status = json.loads(status_path.read_bytes())
    metadata = Path(status["metadata"])
    record = json.loads(metadata.read_bytes())
    expected, _ = _expected_identity(project, selection, source)
    cache_entry = release.shared_cache(project) / f"flexpart-{selection.version}" / expected["cache_key"]
    require(record["identity"] == expected, "cached build identity differs from the qualified release")
    require(metadata.resolve() == (cache_entry / "build.json").resolve(), "build receipt is outside the shared cache")
    require(status["cache_key"] == expected["cache_key"], "status names another cache entry")
    require(status["docker_image_id"] == expected["docker_image_id"], "status names another image")
    require(release.valid_release(cache_entry, expected), "shared cache entry failed validation")
    return QualifiedBuild(
        selection=selection, checkout=source, identity=expected, metadata=metadata,
        artifacts=cache_entry / "artifacts", image_id=expected["docker_image_id"], origin="cache",
        artifacts_sha256=record["artifacts_sha256"],
        flexpart_executable_sha256=record["oracle_executable_sha256"],
    )


def fresh_build(cached: QualifiedBuild, scratch: Path, project: Path = PROJECT) -> QualifiedBuild:
    """Compile the pinned release once more in scratch storage, outside the cache.

    The independent build uses the same qualified recipe. Its objects and
    modules must equal the cache entry byte for byte; otherwise the build is
    not reproducible and the probe fails closed.
    """
    require(not scratch.exists(), f"fresh build directory must be new: {scratch}")
    expected, toolchain = _expected_identity(project, cached.selection, cached.checkout)
    require(expected == cached.identity, "release identity changed between builds")
    scratch.parent.mkdir(parents=True, exist_ok=True)
    release.compile_release(cached.checkout, scratch, expected, toolchain)
    require(release.verify_release(cached.selection, cached.checkout) == expected["source"],
            "release checkout changed during the fresh build")
    executable = scratch / "artifacts/FLEXPART"
    artifacts = build_artifacts(executable)
    require(artifacts == cached.artifacts_sha256,
            "independent fresh build differs from the qualified cache entry")
    require(sha256(executable) == cached.flexpart_executable_sha256,
            "independent fresh executable differs from the qualified cache entry")
    return QualifiedBuild(
        selection=cached.selection, checkout=cached.checkout, identity=expected,
        metadata=scratch / "build.log", artifacts=scratch / "artifacts", image_id=cached.image_id,
        origin="fresh", artifacts_sha256=artifacts, flexpart_executable_sha256=sha256(executable),
    )


def probe_command(build: QualifiedBuild, probe_dir: Path, script: str, *arguments: str,
                  project: Path = PROJECT) -> list[str]:
    """Container command for one probe recipe; only the probe directory is writable."""
    argv = ["docker", "run", "--rm", "--network", "none", "--workdir", PROBE_MOUNT]
    if hasattr(os, "getuid"):
        argv += ["--user", f"{os.getuid()}:{os.getgid()}"]
    for path, target, readonly in ((build.artifacts, BUILD_MOUNT, True),
                                   (project, REPOSITORY_MOUNT, True),
                                   (probe_dir, PROBE_MOUNT, False)):
        argv += ["--mount", release.bind(path.resolve(), target, readonly=readonly)]
    for key, value in build.profile["runtime_environment"].items():
        argv += ["--env", f"{key}={value}"]
    argv += ["--env", f"ORACLE_BUILD={BUILD_MOUNT}", "--env", f"REPOSITORY={REPOSITORY_MOUNT}"]
    return argv + [build.image_id, "bash", "-O", "extglob", "-euo", "pipefail", "-c", script,
                   "--", *arguments]


def run_probe(build: QualifiedBuild, probe_dir: Path, script: str, *arguments: str,
              log_name: str = "probe.log", project: Path = PROJECT) -> int:
    """Execute a recipe, retaining its complete log; non-zero exit fails closed."""
    probe_dir.mkdir(parents=True, exist_ok=True)
    before = release.verify_release(build.selection, build.checkout)
    log = probe_dir / log_name
    with log.open("wb") as stream:
        result = subprocess.run(probe_command(build, probe_dir, script, *arguments, project=project),
                                stdout=stream, stderr=subprocess.STDOUT, check=False)
    after = release.verify_release(build.selection, build.checkout)
    require(before == after == build.identity["source"], "release checkout changed during the probe")
    if build.origin == "cache":
        require(release.valid_release(build.artifacts.parent, build.identity),
                "shared cache entry changed during the probe")
    require(result.returncode == 0, f"probe failed with exit code {result.returncode}; see {log}")
    return result.returncode


def write_receipt(build: QualifiedBuild, *, family: str, case_document: Path,
                  inputs: dict[str, Path], outputs: dict[str, Path], probe_executable: Path,
                  destination: Path, notes: list[str], project: Path = PROJECT) -> dict:
    """Write the oracle-only #53 receipt for one probe execution."""
    def keyed(paths: dict[str, Path]) -> dict[str, str]:
        return {f"{family}/{name}": content_sha256(path) for name, path in sorted(paths.items())}

    relative_case = case_document.resolve().relative_to(project.resolve()).as_posix()
    case = {"case_id": family, "case_manifest_sha256": content_sha256(case_document),
            "case_schema_version": provenance.CASE_SCHEMA_VERSION, "manifest_path": relative_case}
    profile = {"id": build.profile["id"], "version": build.profile["version"]}
    executable = sha256(probe_executable)
    input_map = keyed({**inputs, "build.json": build.metadata, "case.json": case_document,
                       "reference.json": build.selection.manifest_path})
    execution = provenance.build_execution_record(
        role="oracle", case=case, realization={}, oracle_kind=provenance.ORACLE_PRISTINE,
        oracle_revision=build.selection.pinned_commit, oracle_executable_sha256=executable,
        oracle_profile=profile, cpu_runtime=build.image_id,
        inputs_sha256=input_map, outputs_sha256=keyed(outputs))
    manifest = provenance.create_run_manifest(
        cases=[case], candidate={},
        oracle={"kind": provenance.ORACLE_PRISTINE, "pinned_commit": build.selection.pinned_commit,
                "executable_sha256": executable, "execution_profile": profile,
                "worktree_dirty": False, "strategy": None},
        runtime={"cpu_runtime": build.image_id}, executions=[execution],
        base="fixtures", run_dir=destination.parent.resolve().relative_to(project.resolve()).as_posix(),
        notes=["Direct original routine probe linked to the qualified target build; oracle only.", *notes])
    manifest["attribution"]["missing"].append({
        "name": "case.case_manifest_sha256",
        "reason": "direct routine probe: no #51 corpus case; bound to the probe's canonical input document",
    })
    manifest["attribution"]["state"] = provenance.ATTRIBUTION_PARTIAL
    manifest["execution_receipt"] = {
        "status": RECEIPT_STATUS,
        "reference_manifest_sha256": build.selection.manifest_sha256,
        "build_receipt_sha256": sha256(build.metadata) if build.origin == "cache" else None,
        "build_cache_key": build.identity["cache_key"],
        "build_origin": build.origin,
        "flexpart_executable_sha256": build.flexpart_executable_sha256,
        "source": build.identity["source"],
        "exit_code": 0,
        "runtime_environment": build.profile["runtime_environment"],
    }
    require_run_reference(build.selection, manifest)
    provenance.verify_manifest_integrity(manifest)
    destination.write_bytes((json.dumps(manifest, indent=2) + "\n").encode())
    return manifest


def verify_receipt(receipt: Path, *, family: str, files: dict[str, Path],
                   project: Path = PROJECT) -> dict:
    """Fail closed unless a committed receipt still binds the committed bytes."""
    selection = resolve_reference("target", root=project)
    document = json.loads(receipt.read_bytes())
    require_run_reference(selection, document)
    provenance.verify_manifest_integrity(document)
    require(document["execution_receipt"]["status"] == RECEIPT_STATUS, "unexpected receipt status")
    require(document["execution_receipt"]["reference_manifest_sha256"] == selection.manifest_sha256,
            "receipt names another target pin")
    recorded = {**document["artifacts"]["inputs"], **document["artifacts"]["outputs"]}
    for name, path in files.items():
        key = f"{family}/{name}"
        require(key in recorded, f"receipt does not cover {name}")
        require(recorded[key] == content_sha256(path), f"committed bytes differ from the receipt: {name}")
    return document


def copy_tree(source: Path, destination: Path) -> None:
    """Retain a directory of evidence without following symlinks."""
    shutil.copytree(source, destination, symlinks=True)
