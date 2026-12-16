#!/usr/bin/env python3
"""Select a qualified release and publish its builds through the shared Oracle cache contract."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import errno
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

import oracle_build_cache as shared
from oracle_build_cache import (
    SCHEMA, build_artifacts, git_head, sha256, toolchain_identity, validate, write_status,
)
from oracle_reference import ReferenceSelection, resolve_reference


def selected_checkout(project: Path, selection: ReferenceSelection, checkout: Path | None) -> Path:
    if checkout is not None:
        return checkout.resolve()
    return shared_cache(project) / "sources" / f"flexpart-{selection.version}"


def shared_cache(project: Path) -> Path:
    external = os.environ.get("FLEXPART_DATA_ROOT")
    if not external:
        return project / "target/oracle-cache"
    root = Path(external)
    if not root.is_absolute():
        raise ValueError("FLEXPART_DATA_ROOT must be absolute")
    return root / "Target/oracle-cache"


def verify_release(selection: ReferenceSelection, checkout: Path) -> dict:
    pin = json.loads(selection.manifest_path.read_bytes())
    git = ["git", "-c", f"safe.directory={checkout.as_posix()}", "-C", str(checkout)]
    if git_head(checkout) != selection.pinned_commit:
        raise ValueError("oracle checkout is at the wrong revision")
    if subprocess.check_output(git + ["rev-parse", f"refs/tags/{pin['pinned_tag']}^{{commit}}"],
                               text=True).strip() != selection.pinned_commit:
        raise ValueError("oracle checkout has the wrong release tag")
    if subprocess.check_output(git + ["status", "--porcelain", "--ignored"], text=True).strip():
        raise ValueError("oracle release must be pristine, including ignored build artifacts")
    license_hash = sha256(checkout / "LICENSE")
    if license_hash != pin.get("license_sha256"):
        raise ValueError("release LICENSE differs from the qualified pin")
    return {"tag": pin["pinned_tag"], "commit": selection.pinned_commit, "pristine": True,
            "license": pin["license"], "license_sha256": license_hash}


@contextmanager
def publication_lock(path: Path):
    """Serialize publishers across worktrees; the OS releases locks on exit."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as lock:
        if os.name == "nt":
            import msvcrt

            deadline = time.monotonic() + 600
            while True:
                lock.seek(0)
                try:
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError as error:
                    if error.errno != errno.EACCES or time.monotonic() >= deadline:
                        raise
                    time.sleep(1)
        else:
            import fcntl

            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield


def fetch_release(selection: ReferenceSelection, checkout: Path) -> dict:
    pin = json.loads(selection.manifest_path.read_bytes())
    with publication_lock(checkout.with_name(checkout.name + ".source.lock")):
        if not checkout.exists():
            with tempfile.TemporaryDirectory(dir=checkout.parent, prefix=".fetch-") as directory:
                staged = Path(directory) / "source"
                subprocess.run(["git", "clone", "--config", "core.autocrlf=false", "--depth", "1",
                                "--branch", pin["pinned_tag"], pin["upstream_repository"] + ".git",
                                str(staged)], check=True)
                verify_release(selection, staged)
                staged.rename(checkout)
        return verify_release(selection, checkout)


def text_sha256(path: Path) -> str:
    return hashlib.sha256(path.read_text(encoding="utf-8").encode()).hexdigest()


def release_identity(project: Path, selection: ReferenceSelection, checkout: Path,
                     image: dict, toolchain: str) -> dict:
    profile = json.loads(selection.manifest_path.read_bytes())["execution_profile"]
    build = profile["build"]
    dockerfile = project / profile["docker"]["dockerfile"]
    base = next(line.split()[1] for line in dockerfile.read_text().splitlines()
                if line.startswith("FROM "))
    if base != profile["docker"]["base_image"]:
        raise ValueError("oracle Docker base differs from the qualified profile")
    identity = {
        "reference_version": selection.version,
        "oracle_commit": selection.pinned_commit,
        "reference_manifest_sha256": selection.manifest_sha256,
        "source": verify_release(selection, checkout),
        "build_profile": build,
        "docker_profile": profile["docker"],
        "makefile_sha256": sha256(checkout / build["makefile"]),
        "docker_image_id": image["image_id"],
        "docker_image_reference": image["reference"],
        "toolchain_sha256": hashlib.sha256(toolchain.encode()).hexdigest(),
        "release_adapter_sha256": text_sha256(Path(__file__)),
        "cache_owner_sha256": text_sha256(Path(shared.__file__)),
    }
    identity["cache_key"] = hashlib.sha256(
        json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return identity


def linked_libraries(directory: Path) -> dict[str, str]:
    libraries = {}
    for line in (directory / "libraries.sha256").read_text(encoding="utf-8").splitlines():
        digest, library = line.split(maxsplit=1)
        if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise ValueError(f"invalid library hash for {library}")
        libraries[library] = digest
    if not libraries:
        raise ValueError("the build must identify its runtime libraries")
    return libraries


def valid_release(directory: Path, identity: dict) -> bool:
    metadata = directory / "build.json"
    executable = directory / "artifacts/FLEXPART"
    if not validate(metadata, identity, identity["docker_image_id"], executable):
        return False
    try:
        record = json.loads(metadata.read_bytes())
        return (record["linked_libraries_sha256"] == sha256(directory / "libraries.sha256")
                and record["linked_libraries"] == linked_libraries(directory)
                and record["source_before"] == record["source_after"] == identity["source"])
    except (OSError, ValueError, KeyError):
        return False


def bind(source: Path, target: str, *, readonly: bool = True) -> str:
    return f"type=bind,source={source.as_posix()},target={target}" + (",readonly" if readonly else "")


def compile_release(checkout: Path, directory: Path, identity: dict, toolchain: str) -> None:
    build = identity["build_profile"]
    make = ["make", "-f", Path(build["makefile"]).name, *build["make_arguments"],
            f"GIT_VERSION={identity['oracle_commit']}"]
    versions = [build["fortran_compiler"].removeprefix("gfortran "),
                build["netcdf_fortran"], build["eccodes"]]
    # The release makefile generates FLEXPART_build.f90. Only the scratch tree
    # sees it; downstream consumers receive precisely the linked build products.
    recipe = r"""
test "$(gfortran -dumpfullversion)" = "$1"
test "$(nf-config --version)" = "netCDF-Fortran $2"
test "$(pkg-config --modversion eccodes)" = "$3"
commit="$4"
shift 4
mkdir /tmp/flexpart-build
cd /tmp/flexpart-build
git -c safe.directory=/source -C /source archive "$commit" src | tar -xf -
cd src
"$@"
test -x FLEXPART
ldd ./FLEXPART > /tmp/linked
cat /tmp/linked
! grep -q 'not found' /tmp/linked
for library in libeccodes libeccodes_f90 libnetcdff libgomp; do
    grep -q "^[[:space:]]*$library\.so" /tmp/linked
done
awk '/=> \// {print $3} /^[[:space:]]*\// {print $1}' /tmp/linked |
    sort -u | xargs -r sha256sum > /published/libraries.sha256
mkdir /published/artifacts
cp FLEXPART ./*.o ./*.mod /published/artifacts/
"""
    directory.mkdir(exist_ok=True)
    command = ["docker", "run", "--rm", "--network", "none",
               "--mount", bind(checkout, "/source"),
               "--mount", bind(directory, "/published", readonly=False)]
    if hasattr(os, "getuid"):
        command.extend(["--user", f"{os.getuid()}:{os.getgid()}"])
    command += [identity["docker_image_id"], "bash", "-euo", "pipefail", "-c", recipe, "--",
                *versions, identity["oracle_commit"], *make]
    log = directory / "build.log"
    with log.open("w", encoding="utf-8") as stream:
        subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT, check=True)
        stream.write("\n=== resolved image and toolchain ===\n" + identity["docker_image_id"] + "\n" + toolchain)
    expected_flags = "FFLAGS: " + build["effective_fortran_flags"]
    if expected_flags not in log.read_text(encoding="utf-8").splitlines():
        raise ValueError(f"effective build flags differ from reference profile: {log}")


def prepare_release(project: Path, selection: ReferenceSelection, checkout: Path,
                    status_output: Path, *, clean: bool = False, image: dict | None = None) -> None:
    from oracle_ci_images import locked_image

    status_output.unlink(missing_ok=True)
    before = verify_release(selection, checkout)
    if image is None:
        image = locked_image(project, "fortran", pull=False)
    toolchain = toolchain_identity(image["image_id"])
    identity = release_identity(project, selection, checkout, image, toolchain)
    root = shared_cache(project) / f"flexpart-{selection.version}"
    directory = root / identity["cache_key"]
    with publication_lock(root / f"{directory.name}.lock"):
        disposition = "REUSED"
        valid = valid_release(directory, identity)
        if clean or not valid:
            staged = Path(tempfile.mkdtemp(dir=root, prefix=f".{directory.name}.build-"))
            try:
                compile_release(checkout, staged, identity, toolchain)
                after = verify_release(selection, checkout)
                executable = staged / "artifacts/FLEXPART"
                record = {
                    "schema": SCHEMA, "identity": identity, "docker_image_id": image["image_id"],
                    "source_before": before, "source_after": after,
                    "oracle_executable_sha256": sha256(executable),
                    "artifacts_sha256": build_artifacts(executable),
                    "linked_libraries": linked_libraries(staged),
                    "linked_libraries_sha256": sha256(staged / "libraries.sha256"),
                    "build_log_sha256": sha256(staged / "build.log"),
                }
                (staged / "build.json").write_bytes((json.dumps(record, indent=2) + "\n").encode())
                if not valid_release(staged, identity):
                    raise ValueError("the isolated build did not produce a valid cache entry")
                if valid:
                    original = json.loads((directory / "build.json").read_bytes())
                    rebuilt = json.loads((staged / "build.json").read_bytes())
                    for field in ("oracle_executable_sha256", "artifacts_sha256", "linked_libraries_sha256"):
                        if original[field] != rebuilt[field]:
                            raise ValueError(f"clean build differs from retained {field}")
                    shutil.rmtree(staged)
                else:
                    if directory.exists():
                        directory.rename(root / f".{directory.name}.invalid-{uuid.uuid4().hex}")
                    staged.rename(directory)
                disposition = "REBUILT"
            except Exception:
                print(f"Oracle build failed; retained evidence: {staged}", file=sys.stderr)
                raise
        verify_release(selection, checkout)
        write_status(status_output, disposition, identity, image["image_id"],
                     directory / "build.json", directory / "build.log")
        print(f"Oracle {selection.version} build cache: {disposition} ({directory})", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("fetch-release", "verify-release", "prepare"))
    parser.add_argument("--reference", choices=("target",), default="target")
    parser.add_argument("--oracle-checkout", type=Path)
    parser.add_argument("--status-output", type=Path)
    parser.add_argument("--clean", action="store_true")
    args = parser.parse_args()
    project = Path(__file__).resolve().parents[1]
    selection = resolve_reference(args.reference, root=project)
    checkout = selected_checkout(project, selection, args.oracle_checkout)
    if args.action == "prepare":
        if args.status_output is None:
            parser.error("prepare requires --status-output")
        prepare_release(project, selection, checkout, args.status_output, clean=args.clean)
    elif args.action == "fetch-release":
        print(json.dumps(dict(fetch_release(selection, checkout), checkout=str(checkout))))
    else:
        print(json.dumps(dict(verify_release(selection, checkout), checkout=str(checkout))))


if __name__ == "__main__":
    main()
