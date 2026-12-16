#!/usr/bin/env python3
"""Deterministically identify and validate reusable FLEXPART oracle builds.

The corpus and technical gate share this build-preparation owner. A cache hit
skips compilation only; scientific execution and validation stay with their
existing callers and always run freshly.
"""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import errno
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

from oracle_reference import ReferenceSelection, resolve_reference


SCHEMA = "flexpart-gpu.oracle-build-cache.v2"
MAKE_ARGUMENTS = "FC=gfortran eta=no arch=x86-64 -j4"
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


def cache_identity(project_root: Path, oracle_checkout: Path) -> dict:
    """Describe every build input whose change requires an oracle rebuild."""
    inputs = {
        "dockerfile": sha256(project_root / "docker" / "Dockerfile.fortran"),
        "compose": sha256(project_root / "docker" / "docker-compose.fortran.yml"),
        "oracle_manifest": sha256(project_root / "reference" / "flexpart-11.1.json"),
        "oracle_makefile": sha256(oracle_checkout / "src" / "makefile_gfortran"),
    }
    # Hash the source bytes too: a matching HEAD alone cannot identify a dirty
    # checkout. Generated objects/modules are checked separately on every hit.
    for path in sorted((oracle_checkout / "src").rglob("*")):
        if path.is_file() and (path.suffix.lower() in (".f90", ".f", ".h", ".inc")
                               or path.name.startswith("makefile")):
            inputs[path.relative_to(oracle_checkout).as_posix()] = sha256(path)
    inputs["cache_owner"] = sha256(Path(__file__))
    identity = {
        "oracle_commit": git_head(oracle_checkout),
        "make_arguments": MAKE_ARGUMENTS,
        "inputs_sha256": inputs,
    }
    encoded = json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()
    identity["cache_key"] = hashlib.sha256(encoded).hexdigest()
    return identity


def atomic_json(path: Path, record: dict) -> None:
    """Publish only a complete record, even if a build or writer is interrupted."""
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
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


def require_pristine(checkout: Path, project: Path) -> None:
    """Reject an unpinned or dirty oracle before consuming any retained build."""
    pin = json.loads((project / "reference/flexpart-11.1.json").read_text())["pinned_commit"]
    status = subprocess.check_output(
        ["git", "-c", f"safe.directory={checkout.resolve().as_posix()}",
         "-C", str(checkout), "status", "--porcelain"], text=True)
    if git_head(checkout) != pin or status.strip():
        raise ValueError("oracle checkout must be pinned and pristine")


def toolchain_identity(image: str | None = None) -> str:
    """Identify the concrete running compiler/linker/packages using one shared recipe."""
    command = ["bash", "-c", TOOLCHAIN_COMMAND]
    if image:
        command = ["docker", "run", "--rm", image, *command]
    toolchain = subprocess.check_output(command, text=True)
    if not toolchain:
        raise ValueError("missing toolchain identity")
    return toolchain


def image_identity() -> tuple[str, str]:
    """Resolve an immutable image and its concrete compiler/linker/package identity."""
    image = subprocess.check_output(
        ["docker", "image", "inspect", "flexpart-fortran:latest", "--format", "{{.Id}}"],
        text=True).strip()
    if not image:
        raise ValueError("missing image identity")
    return image, toolchain_identity(image)


def resolved_identity(project: Path, checkout: Path, image: str, toolchain: str) -> dict:
    """Use the same complete identity for every build-record caller."""
    identity = cache_identity(project, checkout)
    identity.pop("cache_key")
    identity["toolchain_sha256"] = hashlib.sha256(toolchain.encode()).hexdigest()
    identity["docker_image_id"] = image
    identity["cache_key"] = hashlib.sha256(
        json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return identity


def prepare(project: Path, checkout: Path, status_output: Path, clean: bool) -> None:
    """Prepare #92's pinned build for both corpus and technical-gate consumers."""
    project, checkout = project.resolve(), checkout.resolve()
    cache = project / "target/oracle-cache"
    cache.mkdir(parents=True, exist_ok=True)
    # A concurrent caller must fail explicitly rather than hash a half-built
    # executable. This lock covers this owner's build and publication only.
    lock = cache / "prepare.lock"
    lock.mkdir()
    try:
        status_output.unlink(missing_ok=True)
        require_pristine(checkout, project)
        metadata = cache / "build.json"
        log = cache / "build.log"
        executable = checkout / "src/FLEXPART"
        try:
            image, toolchain = image_identity()
        except subprocess.CalledProcessError:
            image, toolchain = "", ""
        identity = resolved_identity(project, checkout, image, toolchain)
        if not clean and image and validate(metadata, identity, image, executable):
            disposition = "REUSED"
            print("Oracle build cache: VERIFIED_REUSE", flush=True)
        else:
            metadata.unlink(missing_ok=True)
            environment = dict(os.environ, FLEXPART_DIR=checkout.as_posix(),
                               FLEXPART_ORACLE_IMAGE_ID="flexpart-fortran:latest")
            compose = ["docker", "compose", "-f", str(project / "docker/docker-compose.fortran.yml")]
            with log.open("w", encoding="utf-8") as stream:
                command = compose + ["build"] + (["--no-cache"] if clean else []) + ["flexpart-fortran"]
                stream.write("=== docker compose build ===\n")
                stream.flush()
                subprocess.run(command, env=environment, stdout=stream, stderr=subprocess.STDOUT, check=True)
                image, toolchain = image_identity()
                run_environment = dict(environment, FLEXPART_ORACLE_IMAGE_ID=image)
                stream.write("=== make clean; full Fortran compilation ===\n")
                stream.flush()
                try:
                    user = ["--user", f"{os.getuid()}:{os.getgid()}"] if hasattr(os, "getuid") else []
                    subprocess.run(compose + ["run", "--rm", *user,
                        "-e", "GIT_CONFIG_COUNT=1", "-e", "GIT_CONFIG_KEY_0=safe.directory",
                        "-e", "GIT_CONFIG_VALUE_0=/workspace/flexpart", "flexpart-fortran", "bash", "-c",
                        "set -euo pipefail; cd /workspace/flexpart/src; "
                        "make -f makefile_gfortran clean; "
                        "FC=gfortran make -f makefile_gfortran eta=no arch=x86-64 -j4; test -x FLEXPART"],
                        env=run_environment, stdout=stream, stderr=subprocess.STDOUT, check=True)
                finally:
                    subprocess.run(["git", "-c", f"safe.directory={checkout.as_posix()}",
                                    "-C", str(checkout), "checkout", "--", "src/FLEXPART.f90"], check=True)
                    (checkout / "src/gitversion.txt").unlink(missing_ok=True)
            require_pristine(checkout, project)
            identity = resolved_identity(project, checkout, image, toolchain)
            with log.open("a", encoding="utf-8") as stream:
                stream.write("\n=== resolved image and toolchain ===\n" + image + "\n" + toolchain)
            atomic_json(metadata, {
                "schema": SCHEMA, "identity": identity, "docker_image_id": image,
                "oracle_executable_sha256": sha256(executable),
                "artifacts_sha256": build_artifacts(executable), "build_log_sha256": sha256(log),
            })
            disposition = "REBUILT"
            print("Oracle build cache: REBUILT", flush=True)
        require_pristine(checkout, project)
        write_status(status_output, disposition, identity, image, metadata, log)
    finally:
        lock.rmdir()


def cached_command(metadata: Path, inputs: list[Path], artifacts: list[Path], command: list[str], *,
                   parent: Path = Path("/workspace/target/oracle-cache/build.json"),
                   project: Path = Path("/workspace/flexpart-gpu"),
                   checkout: Path = Path("/workspace/flexpart")) -> None:
    """Reuse compilation only; callers always run and check scientific outputs afterwards.

    Direct drivers inherit the verified #92 parent build identity and supply
    their complete recipe/source and retained binary/provenance artifact set.
    These records are local build records, never restored from untrusted CI.
    """
    source = Path(os.environ.get("ORACLE_SRC", str(checkout / "src")))
    if source.resolve() != (checkout / "src").resolve():
        # A selected alternate link tree is outside this parent's identity.
        # Preserve legacy compilation without consulting an unrelated record.
        subprocess.run(command, check=True)
        print("Direct oracle build: UNCACHED (different link tree)", flush=True)
        return
    bound_image = os.environ.get("FLEXPART_ORACLE_IMAGE_ID", "")
    if not bound_image.startswith("sha256:"):
        # Reuse requires a caller bound to the verified immutable image.
        # Standalone containers without that binding retain full compilation.
        subprocess.run(command, check=True)
        print("Direct oracle build: UNCACHED (no immutable image binding)", flush=True)
        return
    if not parent.is_file():
        # Standalone legacy callers may have built the pristine objects without
        # #92. Preserve their full compilation path; never infer a cache hit.
        subprocess.run(command, check=True)
        print("Direct oracle build: UNCACHED (no verified parent build)", flush=True)
        return
    parent_record = json.loads(parent.read_text())
    if (not isinstance(parent_record, dict) or parent_record.get("schema") != SCHEMA
            or not parent_record.get("artifacts_sha256")
            or not isinstance(parent_record.get("docker_image_id"), str)
            or parent_record["docker_image_id"] != bound_image):
        raise ValueError("direct driver requires the current verified parent build")
    require_pristine(checkout, project)
    # Re-derive every identity field, including the running compiler/toolchain.
    # Comparing a parent record with values read from itself misses corruption.
    current = resolved_identity(project, checkout, bound_image, toolchain_identity())
    if not validate(parent, current, current["docker_image_id"], checkout / "src/FLEXPART"):
        raise ValueError("direct driver parent build is missing, changed or corrupt")
    identity = {"parent_sha256": sha256(parent),
                "inputs_sha256": {str(p): sha256(p) for p in inputs},
                "command": command, "cache_owner_sha256": sha256(Path(__file__)),
                "build_environment": {key: os.environ.get(key, "") for key in
                    ("ORACLE_SRC", "objects", "FC", "FFLAGS", "LDFLAGS", "LIBRARY_PATH", "CPATH",
                     "LD_LIBRARY_PATH", "COMPILER_PATH", "GCC_EXEC_PREFIX")}}
    log = metadata.with_suffix(".log")
    try:
        record = json.loads(metadata.read_text())
        hit = (record.get("schema") == SCHEMA and record.get("identity") == identity
               and record.get("artifacts_sha256") == {str(p): sha256(p) for p in artifacts}
               and record.get("build_log_sha256") == sha256(log))
    except (OSError, ValueError, AttributeError):
        hit = False
    if hit:
        print(f"Direct oracle build: VERIFIED_REUSE ({metadata})", flush=True)
        return
    metadata.unlink(missing_ok=True)
    metadata.parent.mkdir(parents=True, exist_ok=True)
    with log.open("w") as stream:
        subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT, check=True)
    atomic_json(metadata, {"schema": SCHEMA, "identity": identity,
                          "artifacts_sha256": {str(p): sha256(p) for p in artifacts},
                          "build_log_sha256": sha256(log)})
    print(f"Direct oracle build: REBUILT ({metadata})", flush=True)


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
        "cache_owner_sha256": hashlib.sha256(Path(__file__).read_text(encoding="utf-8").encode()).hexdigest(),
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
                atomic_json(staged / "build.json", {
                    "schema": SCHEMA, "identity": identity, "docker_image_id": image["image_id"],
                    "source_before": before, "source_after": after,
                    "oracle_executable_sha256": sha256(executable),
                    "artifacts_sha256": build_artifacts(executable),
                    "linked_libraries": linked_libraries(staged),
                    "linked_libraries_sha256": sha256(staged / "libraries.sha256"),
                    "build_log_sha256": sha256(staged / "build.log"),
                })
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
    parser.add_argument("action", choices=("prepare", "cached-command", "fetch-release", "verify-release"))
    parser.add_argument("--project-root", type=Path)
    parser.add_argument("--oracle-checkout", type=Path)
    parser.add_argument("--metadata", type=Path)
    parser.add_argument("--status-output", type=Path)
    parser.add_argument("--reference", choices=("active", "target", "historical"))
    parser.add_argument("--version", help="explicit historical version")
    parser.add_argument("--clean", action="store_true")
    parser.add_argument("--input", type=Path, action="append", default=[])
    parser.add_argument("--artifact", type=Path, action="append", default=[])
    parser.add_argument("--command", nargs=argparse.REMAINDER, default=[])
    args = parser.parse_args()
    if args.version is not None and args.reference != "historical":
        parser.error("--version requires --reference historical")
    if args.action in ("fetch-release", "verify-release") and args.reference not in (None, "target"):
        parser.error(f"{args.action} requires the target reference")
    if args.action in ("fetch-release", "verify-release") or args.reference == "target":
        if args.action == "cached-command":
            parser.error("use the qualified build artifacts for target probes")
        project = (args.project_root or Path(__file__).resolve().parents[1]).resolve()
        selection = resolve_reference(args.reference or "target", root=project)
        checkout = selected_checkout(project, selection, args.oracle_checkout)
        if args.action == "fetch-release":
            print(json.dumps(dict(fetch_release(selection, checkout), checkout=str(checkout))))
        elif args.action == "verify-release":
            print(json.dumps(dict(verify_release(selection, checkout), checkout=str(checkout))))
        else:
            if args.status_output is None:
                parser.error("prepare requires --status-output")
            prepare_release(project, selection, checkout, args.status_output, clean=args.clean)
    elif args.action == "cached-command":
        if not args.metadata or not args.input or not args.artifact or not args.command:
            parser.error("cached-command requires metadata, inputs, artifacts and --command")
        cached_command(args.metadata, args.input, args.artifact, args.command)
    else:
        if args.project_root is None or args.oracle_checkout is None or args.status_output is None:
            parser.error("prepare requires project-root, oracle-checkout and status-output")
        if args.reference:
            selection = resolve_reference(args.reference, version=args.version, root=args.project_root)
            if selection.manifest_path.name != "flexpart-11.1.json":
                parser.error("use the qualified target build path for this release")
        prepare(args.project_root, args.oracle_checkout, args.status_output, args.clean)


if __name__ == "__main__":
    main()
