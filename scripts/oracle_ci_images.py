#!/usr/bin/env python3
"""Pull and verify the repository's pinned Oracle toolchain images for CI."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1]
IMAGE_NAMES = {
    "fortran": ("flexpart-gpu-oracle-fortran", "flexpart-fortran:latest", "Dockerfile.fortran"),
    "flex_extract": ("flexpart-gpu-oracle-flex-extract", "flex-extract:latest", "Dockerfile.flex-extract"),
}
REGISTRY = "ghcr.io/grodahn/"
SOURCE = "https://github.com/Grodahn/flexpart-gpu"
SHA256 = re.compile(r"[0-9a-f]{64}")


def load_lock(root: Path) -> dict:
    lock = json.loads((root / "docker/oracle-ci-images.json").read_text(encoding="utf-8"))
    if lock["version"] != 1 or lock["platform"] != "linux/amd64":
        raise ValueError("unsupported Oracle CI image lock")
    for name, (repository, _, dockerfile) in IMAGE_NAMES.items():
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


def prepare_images(root: Path, names: tuple[str, ...]) -> dict:
    lock = load_lock(root)
    verified = {}
    for name in names:
        record = lock["images"][name]
        reference = record["reference"]
        subprocess.run(["docker", "pull", "--platform", lock["platform"], reference],
                       stdout=sys.stderr, check=True)
        inspection = subprocess.check_output(["docker", "image", "inspect", reference], text=True)
        [image] = json.loads(inspection)
        labels = image["Config"]["Labels"]
        # Docker's classic store reports the config digest and the containerd
        # store can report the single-platform manifest digest instead.
        manifest_id = reference.rsplit("@", 1)[1]
        if (image["Id"] not in (record["config_id"], manifest_id)
                or f'{image["Os"]}/{image["Architecture"]}' != lock["platform"]
                or labels.get("org.opencontainers.image.source") != SOURCE
                or labels.get("org.opencontainers.image.ubuntu.snapshot") != lock["ubuntu_snapshot"]):
            raise ValueError(f"pulled Oracle image identity mismatch for {name}")
        verified[name] = dict(record, image_id=image["Id"])
    for name, record in verified.items():
        subprocess.run(["docker", "tag", record["reference"], IMAGE_NAMES[name][1]], check=True)
    return verified


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profile", choices=["fortran", "all"])
    args = parser.parse_args()
    names = tuple(IMAGE_NAMES) if args.profile == "all" else ("fortran",)
    print(json.dumps(prepare_images(ROOT, names), indent=2))


if __name__ == "__main__":
    main()
