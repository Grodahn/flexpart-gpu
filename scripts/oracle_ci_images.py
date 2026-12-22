#!/usr/bin/env python3
"""Pull and verify the repository's pinned Oracle toolchain images for CI."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

import oracle_build_cache as cache
import oracle_release_build as release
from oracle_environment import require_environment_build
from oracle_reference import RELEASE_ENVIRONMENT, ReferenceSelectionError, resolve_execution


ROOT = Path(__file__).resolve().parents[1]
IMAGE_NAMES = {
    "fortran": ("flexpart-gpu-oracle-fortran", "flexpart-fortran:latest", "Dockerfile.fortran"),
    "flex_extract": ("flexpart-gpu-oracle-flex-extract", "flex-extract:latest", "Dockerfile.flex-extract"),
}
REGISTRY = "ghcr.io/grodahn/"
SOURCE = "https://github.com/Grodahn/flexpart-gpu"
ENVIRONMENT_LABEL = "org.flexpart-gpu.oracle.environment"
SHA256 = re.compile(r"[0-9a-f]{64}")


def lock_path(root: Path, environment: str | None = None) -> Path:
    """Each additive environment has its own lock; the historical lock never changes with it."""
    suffix = f".{environment}" if environment else ""
    return root / f"docker/oracle-ci-images{suffix}.json"


def load_lock(root: Path, environment: str | None = None) -> dict:
    lock = json.loads(lock_path(root, environment).read_text(encoding="utf-8"))
    if (lock["version"] != 1 or lock["platform"] != "linux/amd64"
            or lock.get("environment") != environment):
        raise ValueError("unsupported Oracle CI image lock")
    # An environment locks the images it has qualified and names their recipes.
    recipes = ({name: record["dockerfile"] for name, record in lock["images"].items()}
               if environment else {name: names[2] for name, names in IMAGE_NAMES.items()})
    for name, dockerfile in recipes.items():
        repository = IMAGE_NAMES[name][0]
        recipe = (root / "docker" / dockerfile).read_text(encoding="utf-8").encode()
        record = lock["images"][name]
        if record["dockerfile_sha256"] != hashlib.sha256(recipe).hexdigest():
            raise ValueError(f"{dockerfile} changed, refresh the Oracle CI image lock")
        prefix = REGISTRY + repository + "@sha256:"
        reference = record["reference"]
        if not reference.startswith(prefix) or not SHA256.fullmatch(reference[len(prefix):]):
            raise ValueError(f"invalid digest reference for {name}")
        image_id = record["config_id"]
        if not image_id.startswith("sha256:") or not SHA256.fullmatch(image_id[7:]):
            raise ValueError(f"invalid image ID for {name}")
    return lock


def locked_image(root: Path, name: str, *, pull: bool, environment: str | None = None) -> dict:
    """Resolve the locked toolchain without requiring a mutable local alias."""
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


def prepare_images(root: Path, names: tuple[str, ...], *, pull: bool = True) -> dict:
    verified = {name: locked_image(root, name, pull=pull) for name in names}
    for name, record in verified.items():
        subprocess.run(["docker", "tag", record["reference"], IMAGE_NAMES[name][1]], check=True)
    return verified


def compile_fortran(root: Path, checkout: Path, image_id: str) -> None:
    """Freshly compile the pinned sources with the verified CI toolchain."""
    checkout = checkout.resolve()
    directory = root / "target/oracle-cache"
    directory.mkdir(parents=True, exist_ok=True)
    lock = directory / "prepare.lock"
    lock.mkdir()
    try:
        cache.require_pristine(checkout, root)
        image, toolchain = cache.image_identity()
        if image != image_id:
            raise ValueError("the verified Fortran toolchain tag changed before compilation")
        identity = cache.resolved_identity(root, checkout, image, toolchain)
        metadata = directory / "build.json"
        metadata.unlink(missing_ok=True)
        executable = checkout / "src/FLEXPART"
        log = directory / "build.log"
        environment = dict(os.environ, FLEXPART_DIR=checkout.as_posix(),
                           FLEXPART_ORACLE_IMAGE_ID=image)
        compose = ["docker", "compose", "-f", str(root / "docker/docker-compose.fortran.yml")]
        user = ["--user", f"{os.getuid()}:{os.getgid()}"] if hasattr(os, "getuid") else []
        recipe = ("set -euo pipefail; cd /workspace/flexpart/src; "
                  "make -f makefile_gfortran clean; "
                  f"make -f makefile_gfortran {cache.MAKE_ARGUMENTS}; test -x FLEXPART")
        with log.open("w", encoding="utf-8") as stream:
            stream.write("=== fresh Oracle compilation with verified CI toolchain ===\n" + image + "\n")
            stream.flush()
            try:
                subprocess.run(compose + ["run", "--rm", *user,
                    "-e", "GIT_CONFIG_COUNT=1", "-e", "GIT_CONFIG_KEY_0=safe.directory",
                    "-e", "GIT_CONFIG_VALUE_0=/workspace/flexpart",
                    "flexpart-fortran", "bash", "-c", recipe],
                    env=environment, stdout=stream, stderr=subprocess.STDOUT, check=True)
            finally:
                subprocess.run(["git", "-c", f"safe.directory={checkout.as_posix()}",
                                "-C", str(checkout), "checkout", "--", "src/FLEXPART.f90"], check=True)
                (checkout / "src/gitversion.txt").unlink(missing_ok=True)
            stream.write("\n=== resolved image and toolchain ===\n" + image + "\n" + toolchain)
        cache.require_pristine(checkout, root)
        cache.atomic_json(metadata, {
            "schema": cache.SCHEMA, "identity": identity, "docker_image_id": image,
            "oracle_executable_sha256": cache.sha256(executable),
            "artifacts_sha256": cache.build_artifacts(executable),
            "build_log_sha256": cache.sha256(log),
        })
    finally:
        lock.rmdir()


def prepare_reference(root: Path, selection, *, checkout: Path | None, status: Path,
                      clean: bool = False) -> None:
    """Build or reuse the selected release in its locked image; never publish a foreign receipt."""
    image = locked_image(root, "fortran", pull=False, environment=selection.environment)
    source = release.selected_checkout(root, selection, checkout)
    if checkout is None:
        release.fetch_release(selection, source)
    release.prepare_release(root, selection, source, status, clean=clean, image=image)
    if selection.environment is None:
        return
    try:
        record = json.loads(status.read_bytes())
        require_environment_build(selection, json.loads(Path(record["metadata"]).read_bytes()))
    except Exception:
        status.unlink()
        raise


def default_status(root: Path, selection) -> Path:
    """Keep each toolchain's build status apart."""
    return root / f"target/oracle-{selection.version}/build-status-{selection.environment or RELEASE_ENVIRONMENT}.json"


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, epilog="Without a selection this prepares the active project reference.")
    parser.add_argument("profile", choices=["fortran", "all"])
    parser.add_argument("--checkout", type=Path, help="pristine pinned Fortran checkout to compile")
    parser.add_argument("--reference", choices=("active", "target", "historical"), help="default: active")
    parser.add_argument("--version", help="explicit historical version")
    parser.add_argument("--status-output", type=Path, help="qualified build status path")
    parser.add_argument("--environment", help="explicit oracle environment, e.g. "
                        f"{RELEASE_ENVIRONMENT} for the frozen #318 toolchain")
    parser.add_argument("--clean", action="store_true",
                        help="recompile the release and compare it with the retained build")
    args = parser.parse_args()
    try:
        selection = resolve_execution(args.reference, version=args.version,
                                      environment=args.environment, root=ROOT)
    except ReferenceSelectionError as error:
        parser.error(str(error))
    if args.reference == "historical":
        if args.clean or args.status_output:
            parser.error("--clean and --status-output belong to the qualified release build")
        names = tuple(IMAGE_NAMES) if args.profile == "all" else ("fortran",)
        images = prepare_images(ROOT, names, pull=False)
        print(json.dumps(images, indent=2), flush=True)
        if args.checkout:
            compile_fortran(ROOT, args.checkout, images["fortran"]["image_id"])
        return
    if args.profile == "all":
        locked_image(ROOT, "flex_extract", pull=False, environment=selection.environment)
    prepare_reference(ROOT, selection, checkout=args.checkout, clean=args.clean,
                      status=args.status_output or default_status(ROOT, selection))


if __name__ == "__main__":
    main()
