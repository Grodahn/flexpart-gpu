"""Synthetic #108 interoperability fixture, invoked by the Rust allocation test."""

import json
import subprocess
import sys
from pathlib import Path

from test_run_provenance import _build_manifest
import run_provenance as provenance


def main(root):
    base, _, _ = _build_manifest(root)
    candidate, oracle = base["executions"]
    case_id = candidate["case_id"]
    keys = {label: f"{case_id}/{name}" for label, name in (
        ("release-specs", "release-specs.json"), ("species-table", "species-table.json"),
        ("allocation", "allocation.json"))}
    candidate["inputs_sha256"] = {key: provenance.digest(root / key) for label, key in keys.items()
                                  if label != "allocation"}
    candidate["outputs_sha256"] = {keys["allocation"]: provenance.digest(root / keys["allocation"])}
    candidate["execution_id"] = provenance.derive_execution_id(provenance._execution_binding(candidate))
    manifest = provenance.create_run_manifest(cases=base["cases"], candidate=base["candidate"],
                                               oracle=base["oracle"], runtime=base["runtime"],
                                               executions=[candidate, oracle])
    path = root / "producer-manifest.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    command = [sys.executable, str(Path(__file__).with_name("release_allocation_receipt.py")),
               "--manifest", str(path), "--run-id", manifest["run_id"],
               "--execution-id", candidate["execution_id"], "--case-id", case_id,
               "--role", "candidate", "--search-root", str(root)]
    for label, key in keys.items():
        command.extend((f"--{label}", key, str(root / key)))
    result = subprocess.run(command, capture_output=True, check=True, text=True)
    checked = json.loads(result.stdout)
    # The caller selects its expected run/key independently of the bridge output.
    checked["expected_run_id"] = manifest["run_id"]
    checked["expected_artifact_key"] = keys["allocation"]
    (root / "checked-binding.json").write_text(json.dumps(checked), encoding="utf-8")
    for key in (keys["release-specs"], keys["species-table"], keys["allocation"]):
        artifact = root / key
        original = artifact.read_bytes()
        artifact.write_bytes(original + b" ")
        try:
            rejected = subprocess.run(command, capture_output=True, text=True)
            if rejected.returncode == 0 or rejected.stdout:
                raise AssertionError(f"changed {key} received a trusted receipt")
        finally:
            artifact.write_bytes(original)
    for flag, changed in (("--run-id", "a" * 64), ("--role", "oracle"),
                          ("--allocation", "other-case/allocation.json")):
        wrong = list(command)
        wrong[wrong.index(flag) + 1] = changed
        rejected = subprocess.run(wrong, capture_output=True, text=True)
        if rejected.returncode == 0 or rejected.stdout:
            raise AssertionError(f"wrong producer selection {flag} received a trusted receipt")
    print(json.dumps(checked))


if __name__ == "__main__":
    main(Path(sys.argv[1]))
