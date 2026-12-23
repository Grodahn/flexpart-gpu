#!/usr/bin/env python3
"""Run direct-routine probes against the verified FLEXPART 11.2 objects (#321).

The build cache publishes a pristine original: compiled objects and modules
whose bytes are bound by a build receipt. The routine drivers expect an oracle
checkout whose ``src/`` holds those objects. This tool assembles that view
without touching the authoritative source or cache:

1. ``view`` verifies the active reference, the pristine release checkout, the
   build receipt and every cached object/module hash, then clones the pinned
   commit into a new scratch directory and copies the verified objects into its
   ``src/``. The upstream ``.gitignore`` ignores ``*.o``/``*.mod``, so the view
   stays a clean checkout at the pin.
2. ``run`` executes a launcher in the receipt's locked image with the view
   mounted read-only at ``/workspace/flexpart``, an LF-normalised snapshot of
   the repository (the tree git would commit) read-only at
   ``/workspace/flexpart-gpu`` and a new output directory at
   ``/workspace/target/probe``, under the qualified OpenMP profile.
3. ``verify_family`` re-checks a committed probe family offline.

The probe executables link unmodified objects with repository drivers; they are
original-routine evidence, not the FLEXPART model executable and not GPU
parity. Every missing, stale or mismatched input fails closed.

The committed families were built with the release manifest before named
environments existed. Their receipts are verified against that frozen pin; the
technical gate reproduces their outputs in the active environment on every run.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "scripts" / "provenance"))

from oracle_environment import committed_build, require_environment_build  # noqa: E402
from oracle_reference import release_pin, require_run_reference, resolve_reference  # noqa: E402
from oracle_release_build import selected_checkout, verify_release  # noqa: E402
import run_provenance as provenance  # noqa: E402

VIEW_SCHEMA = "flexpart-gpu.oracle-routine-probe-view.v1"
RECIPE_SCHEMA = "flexpart-gpu.oracle-routine-probe-recipe.v1"
CONTAINER_VIEW = "/workspace/flexpart"
CONTAINER_REPOSITORY = "/workspace/flexpart-gpu"
CONTAINER_OUTPUT = "/workspace/target/probe"
# The build that the committed probe families link.
RELEASE_RECEIPT = ROOT / "fixtures/corpus/proofs/flexpart-11.2-execution-v1/build.json"


class ProbeError(ValueError):
    """A probe prerequisite is missing, stale or inconsistent."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ProbeError(message)


def write_json(path: Path, document: dict, *, sort_keys: bool = True) -> None:
    """Write LF-only UTF-8 JSON; hashed evidence must not depend on the host newline."""
    path.write_bytes((json.dumps(document, indent=2, sort_keys=sort_keys) + "\n").encode("utf-8"))


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as source:
        for chunk in iter(lambda: source.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _git(checkout: Path, *args: str) -> str:
    command = ["git", "-c", f"safe.directory={checkout.as_posix()}", "-C", str(checkout), *args]
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout.strip()


def load_build(status_path: Path, selection) -> tuple[dict, Path, dict]:
    """Return the status, artifact directory and receipt of a verified 11.2 build."""
    status = json.loads(status_path.read_text(encoding="utf-8"))
    require(status.get("schema") == "flexpart-gpu.oracle-build-status.v1", "unknown build status schema")
    require(status.get("status") in ("REUSED", "REBUILT"), f"build status is {status.get('status')!r}")
    metadata = Path(status["metadata"])
    receipt = json.loads(metadata.read_text(encoding="utf-8"))
    identity = receipt.get("identity", {})
    require(identity.get("reference_version") == selection.version,
            f"build receipt is for {identity.get('reference_version')!r}, not {selection.version}")
    require(identity.get("oracle_commit") == selection.pinned_commit,
            "build receipt commit differs from the selected pin")
    require(identity.get("reference_manifest_sha256") == selection.manifest_sha256,
            "build receipt was made for a different reference manifest")
    require_environment_build(selection, receipt)
    require(receipt.get("source_before") == receipt.get("source_after") == identity.get("source"),
            "build receipt does not prove an unchanged pristine source")
    require(receipt.get("docker_image_id") == status.get("docker_image_id"),
            "build status image differs from the receipt")
    artifacts = metadata.parent / "artifacts"
    expected = receipt.get("artifacts_sha256") or {}
    require(expected, "build receipt lists no artifacts")
    present = {p.name for p in artifacts.iterdir() if p.suffix in (".o", ".mod")}
    require(present == {n for n in expected if n.endswith((".o", ".mod"))},
            "cached object/module set differs from the build receipt")
    for name, digest in sorted(expected.items()):
        require(sha256(artifacts / name) == digest, f"cached artifact {name} differs from the receipt")
    return status, artifacts, receipt


def snapshot_repository(destination: Path) -> str:
    """Export the repository as git would commit it now; return the tree id.

    The working tree may hold platform line endings (core.autocrlf). A
    temporary index stages tracked and untracked, non-ignored files with git's
    own normalisation, so the container sees canonical blob bytes and every
    in-container source hash matches the committed content.
    """
    index = destination.parent / "repository.index"
    env = dict(os.environ, GIT_INDEX_FILE=str(index))
    git = ["git", "-C", str(ROOT)]
    subprocess.run(git + ["read-tree", "HEAD"], env=env, check=True)
    subprocess.run(git + ["add", "--all", "."], env=env, check=True)
    tree = subprocess.run(git + ["write-tree"], env=env, check=True,
                          capture_output=True, text=True).stdout.strip()
    index.unlink()
    destination.mkdir(parents=True)
    # Export blob bytes: no end-of-line conversion on the way out either.
    archive = subprocess.run(git + ["-c", "core.autocrlf=false", "-c", "core.eol=lf",
                                    "archive", "--format=tar", tree], check=True,
                             capture_output=True).stdout
    subprocess.run(["tar", "-x", "-C", str(destination)], input=archive, check=True)
    return tree


def prepare_view(status_path: Path, view: Path, *, checkout: Path | None = None) -> dict:
    """Assemble a clean pinned checkout holding the receipt-verified objects."""
    selection = resolve_reference(root=ROOT)
    pin = json.loads(selection.manifest_path.read_text(encoding="utf-8"))
    source = selected_checkout(ROOT, selection, checkout)
    verify_release(selection, source)
    status, artifacts, receipt = load_build(status_path, selection)
    require(not view.exists(), f"view directory already exists: {view}")
    clone = view / "flexpart"
    view.mkdir(parents=True)
    # Byte-exact sources: no newline conversion and no checkout of a branch tip.
    subprocess.run(["git", "-c", f"safe.directory={source.as_posix()}", "-c", "core.autocrlf=false",
                    "-c", "advice.detachedHead=false", "clone", "--quiet", "--no-checkout",
                    "--no-hardlinks", str(source), str(clone)], check=True)
    _git(clone, "config", "core.autocrlf", "false")
    _git(clone, "checkout", "--quiet", "--detach", selection.pinned_commit)
    verify_release(selection, clone)
    objects = {}
    for name in sorted(receipt["artifacts_sha256"]):
        if name.endswith((".o", ".mod")):
            shutil.copyfile(artifacts / name, clone / "src" / name)
            objects[name] = sha256(clone / "src" / name)
    require(objects == {n: d for n, d in receipt["artifacts_sha256"].items() if n.endswith((".o", ".mod"))},
            "copied objects differ from the receipt")
    require(_git(clone, "rev-parse", "HEAD") == selection.pinned_commit, "view is at the wrong commit")
    require(_git(clone, "status", "--porcelain") == "", "view checkout is not clean after object copy")
    record = {
        "schema": VIEW_SCHEMA,
        "reference": {
            "version": selection.version,
            "environment": selection.environment,
            "pinned_commit": selection.pinned_commit,
            "manifest": selection.manifest_path.relative_to(ROOT).as_posix(),
            "manifest_sha256": selection.manifest_sha256,
        },
        "build": {
            "cache_key": Path(status["metadata"]).parent.name,
            "receipt_sha256": sha256(Path(status["metadata"])),
            "docker_image_id": receipt["docker_image_id"],
            "oracle_executable_sha256": receipt["oracle_executable_sha256"],
            "build_profile": receipt["identity"]["build_profile"],
        },
        "execution_profile": {
            "id": pin["execution_profile"]["id"],
            "version": pin["execution_profile"]["version"],
            "runtime_environment": pin["execution_profile"]["runtime_environment"],
        },
        "objects_sha256": objects,
    }
    record["repository_tree"] = snapshot_repository(view / "repository")
    write_json(view / "view.json", record)
    return record


def require_selected_reference(record: dict, selection, name: str) -> None:
    """Reject a recipe or view of another release or another toolchain environment."""
    require(record.get("version") == selection.version, f"{name} names version {record.get('version')!r}")
    require(record.get("pinned_commit") == selection.pinned_commit, f"{name} names another commit")
    require(record.get("environment") == selection.environment,
            f"{name} names environment {record.get('environment')!r}, not {selection.environment!r}")


def require_committed_build(record: dict, environment: str) -> dict:
    """Bind a view to the committed receipt of its environment; return that receipt.

    A rebuild has its own receipt and cache key, and Docker names one image by
    its config or its manifest digest. The compiled bytes decide.
    """
    path = committed_build(environment)
    receipt = json.loads(path.read_text(encoding="utf-8"))
    image = json.loads((path.parent / "environment.json").read_text(encoding="utf-8"))["image"]
    require(record["reference"].get("environment") == environment, "view is of another environment")
    require(record["build"]["docker_image_id"] in (image["config_id"], image["reference"].rsplit("@", 1)[1]),
            "view was built in another image")
    require(record["build"]["oracle_executable_sha256"] == receipt["oracle_executable_sha256"],
            "view executable differs from the committed receipt")
    expected = {n: d for n, d in receipt["artifacts_sha256"].items() if n.endswith((".o", ".mod"))}
    require(record["objects_sha256"] == expected, "view objects differ from the committed receipt")
    return receipt


def require_compiler(reported: str, receipt: dict) -> None:
    """The compiler line of a fresh run must name the version of the committed build."""
    version = receipt["identity"]["build_profile"]["fortran_compiler"].removeprefix("gfortran ")
    require(reported.startswith("GNU Fortran ") and reported.endswith(" " + version),
            f"unexpected compiler {reported!r}")


def load_view(view: Path) -> dict:
    """Re-verify a view before use: pin, cleanliness and object bytes."""
    record = json.loads((view / "view.json").read_text(encoding="utf-8"))
    require(record.get("schema") == VIEW_SCHEMA, "unknown view schema")
    selection = resolve_reference(root=ROOT)
    require_selected_reference(record["reference"], selection, "view")
    require(record["reference"]["manifest_sha256"] == selection.manifest_sha256, "view names a stale manifest")
    clone = view / "flexpart"
    require(_git(clone, "rev-parse", "HEAD") == selection.pinned_commit, "view checkout moved")
    require(_git(clone, "status", "--porcelain") == "", "view checkout is dirty")
    for name, digest in record["objects_sha256"].items():
        require(sha256(clone / "src" / name) == digest, f"view object {name} changed")
    return record


def _bind(source: Path, target: str, readonly: bool) -> list[str]:
    spec = f"type=bind,source={source.resolve().as_posix()},target={target}"
    return ["--mount", spec + (",readonly" if readonly else "")]


def run_probe(view: Path, output: Path, command: list[str]) -> int:
    """Run a launcher in the locked image against the view; return its exit code."""
    record = load_view(view)
    require(command, "no probe command given")
    output.mkdir(parents=True, exist_ok=True)
    settings = record["execution_profile"]["runtime_environment"]
    docker = ["docker", "run", "--rm", "--network", "none"]
    docker += _bind(view / "flexpart", CONTAINER_VIEW, True)
    docker += _bind(view / "repository", CONTAINER_REPOSITORY, True)
    docker += _bind(output, CONTAINER_OUTPUT, False)
    for key, value in sorted(settings.items()):
        docker += ["--env", f"{key}={value}"]
    # The bind-mounted view is owned by the host user; let git read it.
    docker += ["--env", "GIT_CONFIG_COUNT=1", "--env", "GIT_CONFIG_KEY_0=safe.directory",
               "--env", f"GIT_CONFIG_VALUE_0={CONTAINER_VIEW}"]
    docker += ["--env", f"ORACLE_SRC={CONTAINER_VIEW}/src", "--workdir", CONTAINER_OUTPUT,
               record["build"]["docker_image_id"], *command]
    env = dict(os.environ, MSYS_NO_PATHCONV="1")
    return subprocess.run(docker, env=env, check=False).returncode


def verify_family(directory: Path, receipt_path: Path = RELEASE_RECEIPT) -> dict:
    """Fail closed unless a committed probe directory is complete and bound to the pin.

    Checks the recipe and view against the release pin, every linked
    object/module against the committed build receipt, and every manifest-bound
    artifact against its recorded hash. Returns the recipe.
    """
    selection = release_pin(root=ROOT)
    recipe = json.loads((directory / "recipe.json").read_text(encoding="utf-8"))
    view = json.loads((directory / "view.json").read_text(encoding="utf-8"))
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    require(recipe.get("schema") == RECIPE_SCHEMA, "unknown recipe schema")
    for name, record in (("recipe", recipe["reference"]), ("view", view["reference"])):
        require_selected_reference(record, selection, name)
    require(view["build"]["receipt_sha256"] == sha256(receipt_path) == recipe["build_receipt_sha256"],
            "probe was not built from the qualified receipt")
    require(receipt["identity"]["oracle_commit"] == selection.pinned_commit, "receipt is for another commit")
    expected = {n: d for n, d in receipt["artifacts_sha256"].items() if n.endswith((".o", ".mod"))}
    require(view["objects_sha256"] == expected, "linked objects differ from the qualified receipt")
    require(view.get("repository_tree") == recipe.get("repository_tree"), "recipe and view snapshots differ")
    result = verify_manifest(directory / "run_manifest.json")
    require(result["state"] == provenance.ATTRIBUTION_PARTIAL
            and [m["name"] for m in result["missing"] if not m["name"].startswith("candidate")]
            == ["executions.candidate"], "probe manifest must be an oracle-only record")
    manifest = json.loads((directory / "run_manifest.json").read_text(encoding="utf-8"))
    require(manifest["cases"][0]["case_manifest_sha256"] == sha256(directory / "recipe.json"),
            "manifest is bound to another recipe")
    return recipe


def verify_manifest(path: Path, root: Path = ROOT) -> dict:
    """Re-verify a committed probe manifest against the bytes below ``root``."""
    selection = release_pin(root=ROOT)
    document = json.loads(path.read_text(encoding="utf-8"))
    require_run_reference(selection, document)
    provenance.verify_manifest_integrity(document)
    # Keys are repository-relative paths; resolve them below ``root`` only,
    # never against the working directory or by basename search.
    for section in ("inputs", "outputs"):
        for name, expected in document["artifacts"][section].items():
            artifact = root / name
            require(artifact.is_file(), f"missing {section[:-1]} artifact {name}")
            require(sha256(artifact) == expected, f"{section[:-1]} artifact {name} changed after the manifest")
    attribution = document["attribution"]
    return {"state": attribution["state"], "missing": attribution["missing"], "notes": attribution["notes"]}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    view = sub.add_parser("view")
    view.add_argument("--build-status", type=Path, required=True)
    view.add_argument("--output", type=Path, required=True)
    view.add_argument("--oracle-checkout", type=Path)
    run = sub.add_parser("run")
    run.add_argument("--view", type=Path, required=True)
    run.add_argument("--output", type=Path, required=True)
    run.add_argument("probe_command", nargs=argparse.REMAINDER)
    verify_view = sub.add_parser("verify-view")
    verify_view.add_argument("--view", type=Path, required=True)
    check = sub.add_parser("verify")
    check.add_argument("families", type=Path, nargs="+")
    args = parser.parse_args()
    try:
        if args.action == "view":
            record = prepare_view(args.build_status, args.output, checkout=args.oracle_checkout)
            print(json.dumps({"view": str(args.output), "pinned_commit": record["reference"]["pinned_commit"],
                              "cache_key": record["build"]["cache_key"]}))
        elif args.action == "run":
            command = args.probe_command[1:] if args.probe_command[:1] == ["--"] else args.probe_command
            return run_probe(args.view, args.output, command)
        elif args.action == "verify-view":
            load_view(args.view)
            print(f"{args.view}: clean pinned view with receipt-verified objects")
        else:
            for path in args.families:
                print(f"{path}: verified 11.2 probe family {verify_family(path)['family']}")
    except (ProbeError, ValueError, OSError, KeyError, json.JSONDecodeError,
            subprocess.CalledProcessError) as exc:
        print(f"oracle routine probe failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
