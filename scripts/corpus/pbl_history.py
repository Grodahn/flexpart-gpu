"""Retrieve retired PBL corpus evidence from exact Git blobs."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[2]
HISTORY = Path("fixtures/corpus/pbl-r1-history.json")
INDEX = "fixtures/corpus/corpus.json"


def registration(root=ROOT):
    history = json.loads((root / HISTORY).read_bytes())
    if history["schema"] != "flexpart-gpu.pbl-r1-history.v1":
        raise ValueError("unrecognized historical PBL registry")
    return history


def read_pinned(root, revision, path, expected):
    """Read immutable Git bytes and reject a missing object or a digest mismatch."""
    result = subprocess.run(["git", "-C", str(root), "show", f"{revision}:{path}"],
                            capture_output=True, check=False, env=os.environ.copy())
    if result.returncode:
        detail = (result.stderr or b"").decode(errors="replace").strip()
        raise ValueError(f"missing historical Git source {revision}:{path}: {detail}")
    if hashlib.sha256(result.stdout).hexdigest() != expected:
        raise ValueError(f"historical SHA-256 mismatch for {revision}:{path}")
    return result.stdout


def retired_input(root, path):
    """Retrieve an input retired from the current corpus."""
    history = registration(root)
    revision = history["retirement_base"]
    return read_pinned(root, revision, path, history["sha256_by_revision"][revision][path])


def bound_input(root, history, path, expected):
    """Match a receipt digest to a registered Git blob or its exact Windows checkout bytes."""
    checkout_hashes = history["crlf_checkout_sha256_by_revision"]
    for revision, files in history["sha256_by_revision"].items():
        if path not in files:
            continue
        if files[path] == expected:
            return read_pinned(root, revision, path, expected)
        if checkout_hashes.get(revision, {}).get(path) == expected:
            content = read_pinned(root, revision, path, files[path]).replace(b"\n", b"\r\n")
            if hashlib.sha256(content).hexdigest() != expected:
                raise ValueError(f"historical checkout SHA-256 mismatch for {revision}:{path}")
            return content
    raise ValueError(f"changed input after execution: unrecognized historical binding for {path}")


def historical_index(root, expected):
    """Retrieve the precise v1 index identity named by an older receipt."""
    return bound_input(root, registration(root), INDEX, expected)


def verify_receipt_inputs(root, executions):
    """Verify each distinct registered producer binding of retained PBL executions."""
    history = registration(root)
    historical_paths = {path for files in history["sha256_by_revision"].values() for path in files}
    bindings = set()
    for execution in executions:
        case = execution["case_id"]
        prefix = f"{case}/repository/"
        inputs = {path[len(prefix):]: sha for path, sha in execution["inputs_sha256"].items()
                  if path.startswith(prefix)}
        predecessor = case.removesuffix("-FP112")
        fixture = f"fixtures/corpus/fortran/{predecessor}/"
        fixture_metadata = {"INPUT_DERIVATION.json", "METEO.txt", "METEO_ARGS.txt"}
        manifest = f"fixtures/corpus/cases/{case}.json"
        required = {manifest, "scripts/run-corpus.sh", "scripts/write_oracle_run_manifest.py"}
        required.update(fixture + name for name in fixture_metadata)
        if case.endswith("-FP112"):
            required.update({INDEX, f"fixtures/corpus/cases/{predecessor}.json"})
        if not required <= inputs.keys() or execution["case_manifest_sha256"] != inputs[manifest]:
            raise ValueError(f"{case}: incomplete historical input binding")
        bindings.update((path, inputs[path]) for path in required | (historical_paths & inputs.keys()))
        for path in historical_paths:
            if path.startswith(fixture) and path.removeprefix(fixture) not in fixture_metadata:
                key = f"{case}/options/{path.removeprefix(fixture)}"
                if key not in execution["inputs_sha256"]:
                    raise ValueError(f"{case}: historical option missing: {key}")
                bindings.add((path, execution["inputs_sha256"][key]))
    for path, expected in sorted(bindings):
        bound_input(root, history, path, expected)


def verify(root=ROOT):
    """Check all registered historical inputs without reading current fixtures."""
    count = 0
    history = registration(root)
    for revision, files in history["sha256_by_revision"].items():
        for path, sha in files.items():
            read_pinned(root, revision, path, sha)
            count += 1
    for revision, files in history["crlf_checkout_sha256_by_revision"].items():
        for path, sha in files.items():
            bound_input(root, history, path, sha)
            count += 1
    return count


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--list-revisions", action="store_true")
    args = parser.parse_args()
    if args.list_revisions:
        print(" ".join(registration()["sha256_by_revision"]))
    else:
        print(f"Verified {verify()} historical Git and checkout identities")
