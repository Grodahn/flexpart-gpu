#!/usr/bin/env python3
"""Record format and validation of reusable FLEXPART original builds.

``oracle_release_build.py`` compiles and publishes the builds. A cache hit skips
compilation only; scientific execution and validation always run freshly.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
from pathlib import Path


SCHEMA = "flexpart-gpu.oracle-build-cache.v2"
TOOLCHAIN_COMMAND = (
    "set -euo pipefail; gfortran -v 2>&1; ld --version; "
    "sha256sum /usr/bin/gfortran /usr/bin/ld; dpkg-query -W"
)


def sha256(path: Path) -> str:
    """Return the SHA-256 identity used for one cache input or artifact."""
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def git_head(checkout: Path) -> str:
    """Resolve the oracle revision without depending on global safe-directory state."""
    resolved = checkout.resolve().as_posix()
    return subprocess.run(
        ["git", "-c", f"safe.directory={resolved}", "-C", resolved, "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def atomic_json(path: Path, record: dict) -> None:
    """Publish only a complete record, even if a build or writer is interrupted."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(record, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def build_artifacts(executable: Path) -> dict:
    """Identify the complete retained link/module set used by direct drivers."""
    paths = sorted((*executable.parent.glob("*.o"), *executable.parent.glob("*.mod")))
    if not any(p.suffix == ".o" for p in paths) or not any(p.suffix == ".mod" for p in paths):
        raise ValueError("oracle build requires both objects and compiler modules")
    return {path.name: sha256(path) for path in paths}


def validate(metadata_path: Path, identity: dict, image_id: str, executable: Path) -> bool:
    """Return whether retained image and executable exactly match the cache record."""
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        artifacts = build_artifacts(executable)
    except (OSError, ValueError):
        return False
    build_log = metadata_path.with_name("build.log")
    return (
        isinstance(metadata, dict)
        and metadata.get("schema") == SCHEMA
        and metadata.get("identity") == identity
        and metadata.get("docker_image_id") == image_id
        and bool(image_id)
        and metadata.get("artifacts_sha256") == artifacts
        and executable.is_file()
        and metadata.get("oracle_executable_sha256") == sha256(executable)
        and build_log.is_file()
        and metadata.get("build_log_sha256") == sha256(build_log)
    )


def write_status(
    output_path: Path,
    status: str,
    identity: dict,
    image_id: str,
    metadata_path: Path,
    build_log: Path,
) -> None:
    """Write native absolute cache-artifact paths for the agent summary."""
    if status not in ("REUSED", "REBUILT"):
        raise ValueError(f"unsupported cache status: {status}")
    if not metadata_path.is_file() or not build_log.is_file():
        raise FileNotFoundError("cache status requires retained metadata and build log")
    record = {
        "schema": "flexpart-gpu.oracle-build-status.v1",
        "status": status,
        "cache_key": identity["cache_key"],
        "docker_image_id": image_id,
        "metadata": str(metadata_path.resolve()),
        "log": str(build_log.resolve()),
    }
    output_path.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(output_path, record)


def toolchain_identity(image: str) -> str:
    """Identify the concrete compiler, linker and packages of an image."""
    toolchain = subprocess.check_output(["docker", "run", "--rm", image, "bash", "-c", TOOLCHAIN_COMMAND],
                                        text=True)
    if not toolchain:
        raise ValueError("missing toolchain identity")
    return toolchain
