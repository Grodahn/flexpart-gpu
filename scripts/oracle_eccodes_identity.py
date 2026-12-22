#!/usr/bin/env python3
"""Record the ecCodes that a recipe executes and require the selected environment (#415).

Runs inside an oracle image. The modern images build ecCodes from source, so no
package query can name it. This measures ``codes_info``, the library that every
given executable resolves and the library that the Python bindings load, and
rejects anything but the identity in ``reference/environments/<id>.json``.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from oracle_environment import environment_manifest, require, sha256, write_json  # noqa: E402
from oracle_reference import resolve_reference  # noqa: E402

LOADED_BY_PYTHON = ("import eccodes; eccodes.codes_release(eccodes.codes_grib_new_from_samples('GRIB2')); "
                    "print(*{line.split()[-1] for line in open('/proc/self/maps') if 'libeccodes' in line}, sep='\\n')")


def output(*command) -> str:
    """Output of a tool, or nothing when the tool is absent or fails."""
    result = None
    try:
        result = subprocess.run(command, capture_output=True, text=True, check=False)
    except OSError:
        pass
    return result.stdout.strip() if result is not None and result.returncode == 0 else ""


def hashed(paths) -> dict[str, str]:
    return {path: sha256(Path(path)) for path in sorted({os.path.realpath(path) for path in paths})}


def linked_eccodes(executable: str) -> dict[str, str | None]:
    """Resolved ecCodes libraries of one executable; an unresolved one stays visible as null."""
    lines = [line.split() for line in output("ldd", executable).splitlines() if "libeccodes" in line]
    missing = {words[0]: None for words in lines if "not" in words}
    return missing | hashed(words[2] for words in lines if "not" not in words)


def measure(executables: list[str], forbidden: list[str]) -> dict:
    installed = {line.split()[0] for line in output(
        "dpkg-query", "-W", "-f", "${Package} ${db:Status-Abbrev}\n").splitlines() if line.split()[-1] == "ii"}
    tool = shutil.which("codes_info")
    return {
        "version": output("codes_info", "-v"),
        "executables": {path: linked_eccodes(path) for path in ([tool] if tool else []) + executables},
        "python": hashed(output("python3", "-c", LOADED_BY_PYTHON).splitlines()),
        "distribution_packages": sorted(installed & set(forbidden)),
    }


def verify(record: dict, manifest: dict) -> None:
    """Reject a missing, foreign or mixed ecCodes."""
    toolchain = manifest["toolchain"]
    expected = {path: digest for path, digest in toolchain["linked_libraries"].items()
                if Path(path).name.startswith("libeccodes")}
    core = {path: digest for path, digest in expected.items() if Path(path).name == "libeccodes.so"}
    require(record["version"] == toolchain["identity"]["eccodes"]["version"],
            f"codes_info reports ecCodes {record['version'] or 'nothing'!r}")
    require(record["executables"], "no executable was measured")
    for name, libraries in record["executables"].items():
        require(core.items() <= libraries.items() <= expected.items(),
                f"{name} resolves another ecCodes than the environment: {libraries}")
    require(record["python"] == core, f"Python loads another ecCodes: {record['python']}")
    require(not record["distribution_packages"],
            f"a second ecCodes is installed: {record['distribution_packages']}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--environment", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("executables", nargs="+")
    args = parser.parse_args()
    manifest = environment_manifest(resolve_reference("target", environment=args.environment))
    record = {"environment": args.environment,
              **measure(args.executables, manifest["toolchain"]["forbidden_packages"])}
    try:
        verify(record, manifest)
    except ValueError as error:
        print(f"ecCodes identity rejected: {error}", file=sys.stderr)
        return 1
    write_json(args.output, record)
    return 0


if __name__ == "__main__":
    sys.exit(main())
