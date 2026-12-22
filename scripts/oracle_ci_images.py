#!/usr/bin/env python3
"""Verify the locked toolchain images and prepare the FLEXPART original in them."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys

import oracle_release_build as release
from oracle_environment import require_environment_build
from oracle_reference import resolve_reference


ROOT = Path(__file__).resolve().parents[1]
REPOSITORIES = {"fortran": "flexpart-gpu-oracle-fortran", "flex_extract": "flexpart-gpu-oracle-flex-extract"}
REGISTRY = "ghcr.io/grodahn/"
SOURCE = "https://github.com/Grodahn/flexpart-gpu"
ENVIRONMENT_LABEL = "org.flexpart-gpu.oracle.environment"
SHA256 = re.compile(r"[0-9a-f]{64}")


def lock_path(root: Path, environment: str) -> Path:
    return root / f"docker/oracle-ci-images.{environment}.json"


def load_lock(root: Path, environment: str) -> dict:
    lock = json.loads(lock_path(root, environment).read_text(encoding="utf-8"))
    if (lock["version"] != 1 or lock["platform"] != "linux/amd64"
            or lock.get("environment") != environment):
        raise ValueError("unsupported Oracle CI image lock")
    if set(lock["images"]) != set(REPOSITORIES):
        raise ValueError("the Oracle CI image lock must name both toolchain images")
    for name, record in lock["images"].items():
        dockerfile = record["dockerfile"]
        recipe = (root / "docker" / dockerfile).read_text(encoding="utf-8").encode()
        if record["dockerfile_sha256"] != hashlib.sha256(recipe).hexdigest():
            raise ValueError(f"{dockerfile} changed, refresh the Oracle CI image lock")
        prefix = REGISTRY + REPOSITORIES[name] + "@sha256:"
        reference = record["reference"]
        if not reference.startswith(prefix) or not SHA256.fullmatch(reference[len(prefix):]):
            raise ValueError(f"invalid digest reference for {name}")
        image_id = record["config_id"]
        if not image_id.startswith("sha256:") or not SHA256.fullmatch(image_id[7:]):
            raise ValueError(f"invalid image ID for {name}")
    return lock


def locked_image(root: Path, name: str, *, pull: bool, environment: str) -> dict:
    """Resolve a locked toolchain image by digest, never by a mutable tag."""
    lock = load_lock(root, environment)
    record = lock["images"][name]
    reference = record["reference"]
    inspection = ["docker", "image", "inspect", reference]
    if pull or subprocess.run(inspection, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL).returncode:
        subprocess.run(["docker", "pull", "--platform", lock["platform"], reference],
                       stdout=sys.stderr, check=True)
    [image] = json.loads(subprocess.check_output(inspection, text=True))
    labels = image["Config"]["Labels"]
    # Classic Docker reports the config digest, containerd can report the manifest digest.
    manifest_id = reference.rsplit("@", 1)[1]
    if (image["Id"] not in (record["config_id"], manifest_id)
            or f'{image["Os"]}/{image["Architecture"]}' != lock["platform"]
            or labels.get("org.opencontainers.image.source") != SOURCE
            or labels.get(ENVIRONMENT_LABEL) != environment
            or labels.get("org.opencontainers.image.ubuntu.snapshot") != lock["ubuntu_snapshot"]):
        raise ValueError(f"pulled Oracle image identity mismatch for {name}")
    return dict(record, image_id=image["Id"])


def default_status(root: Path, selection) -> Path:
    return root / f"target/oracle-{selection.version}/build-status-{selection.environment}.json"


def prepare_reference(root: Path, selection, *, checkout: Path | None, status: Path,
                      clean: bool = False, expect: str | None = None) -> None:
    """Build or reuse the release in its locked image; never publish a foreign receipt."""
    image = locked_image(root, "fortran", pull=False, environment=selection.environment)
    source = release.selected_checkout(root, selection, checkout)
    if checkout is None:
        release.fetch_release(selection, source)
    release.prepare_release(root, selection, source, status, image, clean=clean)
    try:
        record = json.loads(status.read_bytes())
        require_environment_build(selection, json.loads(Path(record["metadata"]).read_bytes()))
        if expect not in (None, record["status"]):
            raise ValueError(f"the oracle build cache reported {record['status']}, not {expect}")
    except Exception:
        status.unlink()
        raise


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", choices=["fortran", "all"], help="all also verifies the flex_extract image")
    parser.add_argument("--checkout", type=Path, help="pristine pinned Fortran checkout to compile")
    parser.add_argument("--status-output", type=Path, help="build status path")
    parser.add_argument("--clean", action="store_true",
                        help="recompile the release and compare it with the retained build")
    parser.add_argument("--expect", choices=("REBUILT", "REUSED"),
                        help="fail unless the build cache took this path")
    args = parser.parse_args()
    selection = resolve_reference(root=ROOT)
    if args.profile == "all":
        locked_image(ROOT, "flex_extract", pull=False, environment=selection.environment)
    prepare_reference(ROOT, selection, checkout=args.checkout, clean=args.clean, expect=args.expect,
                      status=args.status_output or default_status(ROOT, selection))


if __name__ == "__main__":
    main()
