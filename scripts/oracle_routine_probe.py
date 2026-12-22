#!/usr/bin/env python3
"""Run direct-routine probes against the qualified FLEXPART 11.2 objects (#321).

The #318 cache publishes a pristine 11.2 build: compiled objects and modules
whose bytes are bound by a build receipt. Existing routine-oracle launchers
expect an oracle checkout whose ``src/`` holds those objects. This tool
assembles that view without touching the authoritative source or cache:

1. ``view`` verifies the explicit target selection, the pristine release
   checkout, the build receipt identity and every cached object/module hash,
   then clones the pinned commit into a new scratch directory and copies the
   verified objects into its ``src/``. The upstream ``.gitignore`` ignores
   ``*.o``/``*.mod``, so the view stays a clean checkout at the pin.
2. ``run`` executes an existing launcher in the receipt's locked image with
   the view mounted read-only at ``/workspace/flexpart``, an LF-normalised
   snapshot of the repository (the tree git would commit) read-only at
   ``/workspace/flexpart-gpu`` and a new output directory at
   ``/workspace/target/probe``, under the qualified OpenMP profile.
3. ``manifest`` writes a #53 run manifest that binds a regenerated family's
   committed inputs and outputs to the 11.2 pin and the probe executable;
   ``freeze_family`` does that for a new versioned fixture directory and
   ``verify`` re-checks a frozen family against the committed #318 receipt.

The probe executables link unmodified 11.2 objects with repository drivers;
they are original-routine evidence, not the FLEXPART model executable and
not GPU parity. Every missing, stale or mismatched input fails closed.

Without ``--environment`` every action uses the active environment (#327);
``--environment jammy-eccodes-2.24.2`` names the frozen #318 toolchain. The
library functions take ``None`` for that frozen toolchain, so the committed
#318 families keep verifying. A build, view or family of one environment is rejected under any
other; the selection is never inferred from the evidence itself (#357).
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

from oracle_environment import require_environment_build  # noqa: E402
from oracle_reference import (  # noqa: E402
    RELEASE_ENVIRONMENT, require_run_reference, resolve_execution, resolve_reference)
from oracle_release_build import selected_checkout, verify_release  # noqa: E402
import run_provenance as provenance  # noqa: E402

VIEW_SCHEMA = "flexpart-gpu.oracle-routine-probe-view.v1"
RECIPE_SCHEMA = "flexpart-gpu.oracle-routine-probe-recipe.v1"
RECIPE_SCHEMA_VERSION = 1
CONTAINER_VIEW = "/workspace/flexpart"
CONTAINER_REPOSITORY = "/workspace/flexpart-gpu"
CONTAINER_OUTPUT = "/workspace/target/probe"
QUALIFIED_RECEIPT = ROOT / "fixtures/corpus/proofs/flexpart-11.2-execution-v1/build.json"
RECEIPT_STATUS = "ORACLE_PROBE_EXECUTED"


class ProbeError(ValueError):
    """A probe prerequisite is missing, stale or inconsistent."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ProbeError(message)


def qualified_receipt(environment: str | None = None) -> Path:
    """Return the committed build receipt of the selected toolchain."""
    if environment is None:
        return QUALIFIED_RECEIPT
    return ROOT / f"fixtures/corpus/proofs/flexpart-11.2-{environment}-v1/build.json"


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
    if selection.environment is not None:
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


def prepare_view(status_path: Path, view: Path, *, checkout: Path | None = None,
                 environment: str | None = None) -> dict:
    """Assemble a clean pinned checkout holding the receipt-verified objects."""
    selection = resolve_reference("target", environment=environment, root=ROOT)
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
    if environment is not None:
        record["reference"]["environment"] = environment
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
    path = qualified_receipt(environment)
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


def load_view(view: Path, environment: str | None = None) -> dict:
    """Re-verify a view before use: pin, cleanliness and object bytes."""
    record = json.loads((view / "view.json").read_text(encoding="utf-8"))
    require(record.get("schema") == VIEW_SCHEMA, "unknown view schema")
    selection = resolve_reference("target", environment=environment, root=ROOT)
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


def run_probe(view: Path, output: Path, command: list[str], environment: str | None = None) -> int:
    """Run a launcher in the locked image against the view; return its exit code."""
    record = load_view(view, environment)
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


def _relative(path: Path) -> str:
    resolved = path.resolve()
    require(resolved.is_file(), f"missing artifact: {path}")
    try:
        return resolved.relative_to(ROOT.resolve()).as_posix()
    except ValueError as exc:
        raise ProbeError(f"artifact outside the repository: {path}") from exc


def _expand(paths: list[str]) -> dict[str, str]:
    result = {}
    for name in paths:
        path = Path(name)
        files = sorted(p for p in path.rglob("*") if p.is_file()) if path.is_dir() else [path]
        require(files, f"empty artifact directory: {path}")
        for file in files:
            result[_relative(file)] = sha256(file)
    return result


def write_manifest(view_record: Path, recipe: Path, executable_sha256: str,
                   inputs: list[str], outputs: list[str], destination: Path,
                   environment: str | None = None) -> dict:
    """Write and verify the #53 run manifest of one regenerated family."""
    selection = resolve_reference("target", environment=environment, root=ROOT)
    view = json.loads(view_record.read_text(encoding="utf-8"))
    require(view.get("schema") == VIEW_SCHEMA, "unknown view schema")
    require_selected_reference(view["reference"], selection, "view")
    document = json.loads(recipe.read_text(encoding="utf-8"))
    require(document.get("schema") == RECIPE_SCHEMA, "recipe has an unknown schema")
    require_selected_reference(document.get("reference", {}), selection, "recipe")
    require(len(executable_sha256) == 64, "probe executable hash must be a SHA-256 digest")
    case = {
        "case_id": document["probe_id"],
        "case_manifest_sha256": sha256(recipe),
        "case_schema_version": RECIPE_SCHEMA_VERSION,
        "manifest_path": _relative(recipe),
    }
    profile = {"id": view["execution_profile"]["id"], "version": view["execution_profile"]["version"]}
    input_map = _expand([str(recipe), str(view_record), *inputs])
    output_map = _expand(outputs)
    require(not set(input_map) & set(output_map), "an artifact is both input and output")
    runtime = view["build"]["docker_image_id"]
    record = provenance.build_execution_record(
        role="oracle", case=case, oracle_kind=provenance.ORACLE_PRISTINE,
        oracle_revision=selection.pinned_commit, oracle_executable_sha256=executable_sha256,
        oracle_profile=profile, cpu_runtime=runtime,
        inputs_sha256=input_map, outputs_sha256=output_map)
    manifest = provenance.create_run_manifest(
        cases=[case], candidate={},
        oracle={"kind": provenance.ORACLE_PRISTINE, "pinned_commit": selection.pinned_commit,
                "executable_sha256": executable_sha256, "execution_profile": profile,
                "worktree_dirty": False, "strategy": None,
                "routine_probe": {"view": _relative(view_record),
                                  "build_receipt_sha256": view["build"]["receipt_sha256"],
                                  "model_executable_sha256": view["build"]["oracle_executable_sha256"]}},
        runtime={"cpu_runtime": runtime}, executions=[record],
        base="fixtures", run_dir=case["manifest_path"].rsplit("/", 1)[0],
        notes=["Direct-routine probe: repository driver linked with unmodified FLEXPART "
               f"{selection.version} objects from the {'#318' if environment is None else environment} "
               "build receipt; no candidate execution "
               "and no parity claim."])
    if environment is not None:
        manifest["execution_receipt"] = {
            "status": RECEIPT_STATUS,
            "environment": environment,
            "reference_manifest_sha256": selection.manifest_sha256,
            "build_receipt_sha256": view["build"]["receipt_sha256"],
            "build_cache_key": view["build"]["cache_key"],
        }
    provenance.verify_manifest_integrity(manifest)
    require_run_reference(selection, manifest)
    write_json(destination, manifest)
    result = verify_manifest(destination, environment=environment)
    require(result["state"] in (provenance.ATTRIBUTION_VERIFIED, provenance.ATTRIBUTION_PARTIAL),
            f"manifest verification state {result['state']}")
    return manifest


def blob_ids(tree: str, paths: list[str]) -> dict[str, str]:
    """Return git blob ids of repository paths in the snapshot tree of a view."""
    result = {}
    for path in sorted(set(paths)):
        line = subprocess.run(["git", "-C", str(ROOT), "ls-tree", tree, "--", path], check=True,
                              capture_output=True, text=True).stdout.split()
        require(len(line) == 4 and line[1] == "blob", f"{path} is not a file of snapshot {tree}")
        result[path] = line[2]
    return result


def freeze_family(view: Path, probe: Path, destination: Path, recipe: dict,
                  copies: dict[str, str], executable: str, decoded: list[Path],
                  environment: str | None = None) -> Path:
    """Copy probe outputs into a new fixture directory and bind them with a #53 manifest.

    ``copies`` maps probe-relative files to destination-relative names. The
    destination must not exist, so historical evidence is never overwritten.
    ``decoded`` are additional committed outputs (outside ``destination``)
    that the manifest binds as outputs, such as the packed fixture.
    """
    record = load_view(view, environment)
    require(not destination.exists(), f"refusing to overwrite {destination}")
    destination.mkdir(parents=True)
    for source, name in copies.items():
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(probe / source, target)
    shutil.copyfile(view / "view.json", destination / "view.json")
    tree = record["repository_tree"]
    document = {
        "schema": RECIPE_SCHEMA,
        **recipe,
        "reference": {key: record["reference"][key]
                      for key in ("version", "pinned_commit", "manifest", "environment")
                      if key in record["reference"]},
        "repository_tree": tree,
        "build_receipt_sha256": record["build"]["receipt_sha256"],
        "sources": blob_ids(tree, recipe["sources"]),
        "inputs": blob_ids(tree, recipe["inputs"]),
    }
    write_json(destination / "recipe.json", document)
    write_manifest(destination / "view.json", destination / "recipe.json", sha256(probe / executable),
                   [], [str(destination / name) for name in copies.values()]
                   + [str(path) for path in decoded], destination / "run_manifest.json",
                   environment)
    return destination / "run_manifest.json"


def verify_family(directory: Path, receipt_path: Path | None = None, *,
                  environment: str | None = None) -> dict:
    """Fail closed unless a frozen probe directory is complete, current and 11.2-bound.

    Checks the recipe and view against the explicit target selection, every
    linked object/module against the committed build receipt of the selected
    environment (#318 without one), and every manifest-bound artifact against
    its recorded hash. Returns the recipe.
    """
    selection = resolve_reference("target", environment=environment, root=ROOT)
    receipt_path = receipt_path or qualified_receipt(environment)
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
    result = verify_manifest(directory / "run_manifest.json", environment=environment)
    require(result["state"] == provenance.ATTRIBUTION_PARTIAL
            and [m["name"] for m in result["missing"] if not m["name"].startswith("candidate")]
            == ["executions.candidate"], "probe manifest must be an oracle-only record")
    manifest = json.loads((directory / "run_manifest.json").read_text(encoding="utf-8"))
    require(manifest["cases"][0]["case_manifest_sha256"] == sha256(directory / "recipe.json"),
            "manifest is bound to another recipe")
    return recipe


def verify_manifest(path: Path, root: Path = ROOT, *, environment: str | None = None) -> dict:
    """Re-verify a committed probe manifest against the bytes below ``root``."""
    selection = resolve_reference("target", environment=environment, root=ROOT)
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
    manifest = sub.add_parser("manifest")
    manifest.add_argument("--view-record", type=Path, required=True)
    manifest.add_argument("--recipe", type=Path, required=True)
    manifest.add_argument("--executable-sha256", required=True)
    manifest.add_argument("--input", action="append", default=[])
    manifest.add_argument("--output-artifact", action="append", default=[])
    manifest.add_argument("--destination", type=Path, required=True)
    verify_view = sub.add_parser("verify-view")
    verify_view.add_argument("--view", type=Path, required=True)
    check = sub.add_parser("verify")
    check.add_argument("manifests", type=Path, nargs="+")
    for action in (view, run, manifest, verify_view, check):
        action.add_argument("--environment", help="oracle environment (default: the active one; "
                            f"{RELEASE_ENVIRONMENT} names the frozen #318 toolchain)")
    args = parser.parse_args()
    try:
        args.environment = resolve_execution("target", environment=args.environment, root=ROOT).environment
        if args.action == "view":
            record = prepare_view(args.build_status, args.output, checkout=args.oracle_checkout,
                                  environment=args.environment)
            print(json.dumps({"view": str(args.output), "pinned_commit": record["reference"]["pinned_commit"],
                              "cache_key": record["build"]["cache_key"]}))
        elif args.action == "run":
            command = args.probe_command[1:] if args.probe_command[:1] == ["--"] else args.probe_command
            return run_probe(args.view, args.output, command, args.environment)
        elif args.action == "verify-view":
            load_view(args.view, args.environment)
            print(f"{args.view}: clean pinned view with receipt-verified objects")
        elif args.action == "manifest":
            write_manifest(args.view_record, args.recipe, args.executable_sha256,
                           args.input, args.output_artifact, args.destination, args.environment)
            print(f"wrote {args.destination}")
        else:
            for path in args.manifests:
                if path.is_dir():
                    recipe = verify_family(path, environment=args.environment)
                    print(f"{path}: verified 11.2 probe family {recipe['family']}")
                else:
                    result = verify_manifest(path, environment=args.environment)
                    print(f"{path}: {result['state']}")
    except (ProbeError, ValueError, OSError, KeyError, json.JSONDecodeError,
            subprocess.CalledProcessError) as exc:
        print(f"oracle routine probe failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
