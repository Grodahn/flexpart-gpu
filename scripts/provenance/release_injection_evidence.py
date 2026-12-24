"""Register a candidate-only release injection execution through the #53 writer.

The prior #108 receipt is verified for persisted consumption. The injection
execution has no paired oracle; the resulting manifest retains #53's PARTIAL
attribution and verifies every recorded input/output byte.
"""

import argparse
import json
from pathlib import Path
import shutil
import subprocess

import run_provenance as provenance


def register(root: Path, case_id: str, executable: Path, repository: Path, producer: Path | None) -> dict:
    if not case_id or "/" in case_id or "\\" in case_id or Path(case_id).name != case_id or case_id in {".", ".."}:
        raise ValueError("case ID must be a single path component")
    case_root = root / case_id
    summary = json.loads((case_root / "injection-summary.json").read_bytes())
    case = provenance.case_manifest_identity(case_root / "case.json")
    if case["case_id"] != case_id:
        raise ValueError("case manifest identity does not match artifact scope")
    inputs = ["case.json", "release-specs.json", "species-table.json", "meteorology.json"]
    outputs = ["injection-summary.json", "gpu-input-manifest.json", "gpu-execution.json"]
    if producer is None:
        if summary["receipt"] is not None or summary["producer_execution_id"] is not None:
            raise ValueError("fresh injection has unexpected prior producer receipt")
        outputs.append("allocation.json")
    else:
        checked = json.loads((producer / "checked-binding.json").read_bytes())
        prior = checked["binding"]
        artifacts = {
            label: (producer / entry["key"], entry["key"], entry["direction"])
            for label, entry in prior["artifacts"].items()
        }
        verified = provenance.verify_release_allocation_receipt(
            producer / "producer-manifest.json", expected_run_id=checked["expected_run_id"],
            execution_id=prior["execution_id"], case_id=prior["case_id"], role=prior["role"],
            artifacts=artifacts, search_roots=[producer],
        )
        if verified["receipt"] != summary["receipt"] or prior["execution_id"] != summary["producer_execution_id"]:
            raise ValueError("injection receipt does not identify the selected producer")
        names = {"release_specs": "release-specs.json", "species_table": "species-table.json",
                 "allocation": "allocation.json"}
        for label, entry in prior["artifacts"].items():
            if provenance.digest(case_root / names[label]) != entry["sha256"]:
                raise ValueError("injection input differs from verified producer artifact")
        for name in ("producer-manifest.json", "checked-binding.json"):
            shutil.copyfile(producer / name, case_root / name)
            inputs.append(name)
        inputs.append("allocation.json")

    def git(*args):
        return subprocess.check_output(["git", "-C", str(repository), *args], text=True).strip()

    revision = git("rev-parse", "HEAD")
    dirty = bool(git("status", "--porcelain", "--untracked-files=no"))
    executable_hash = provenance.digest(executable)
    build = provenance.candidate_build_identity(revision, executable_hash)
    adapter = f'{summary["adapter"]} backend={summary["backend"]}'
    def hashes(names):
        return {f"{case_id}/{name}": provenance.digest(case_root / name) for name in names}

    candidate = {"revision": revision, "worktree_dirty": dirty,
                 "executable_sha256": executable_hash, "build": build}
    record = provenance.build_execution_record(
        role="candidate", case=case, candidate_revision=revision, candidate_build=build,
        candidate_executable_sha256=executable_hash, runtime_adapter=adapter,
        realization={"philox_key": summary["philox_key"], "philox_counter": summary["philox_counter"],
                     "logical_particle_rng_addressing": summary["addressing"]},
        inputs_sha256=hashes(inputs), outputs_sha256=hashes(outputs),
    )
    manifest = provenance.create_run_manifest(
        cases=[case], candidate=candidate, oracle={"kind": provenance.ORACLE_PRISTINE},
        runtime={"adapter": adapter}, executions=[record],
        notes=["Candidate-only analytical release integration; no paired FLEXPART execution."],
    )
    path = provenance.write_run_manifest(manifest, root / "run-manifest.json")
    check = provenance.verify_run_manifest(path, search_roots=[root])
    expected = {f"inputs/{key}" for key in record["inputs_sha256"]} | {
        f"outputs/{key}" for key in record["outputs_sha256"]
    }
    if check["state"] != provenance.ATTRIBUTION_PARTIAL or set(check["verified"]) != expected:
        raise ValueError("incomplete candidate-only injection artifact verification")
    (root / "artifact-verification.json").write_text(json.dumps(check, indent=2), encoding="utf-8")
    return {"run_id": manifest["run_id"], "execution_id": record["execution_id"], "verification": check}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--case-id", required=True)
    parser.add_argument("--executable", type=Path, required=True)
    parser.add_argument("--repository", type=Path, required=True)
    parser.add_argument("--producer", type=Path)
    args = parser.parse_args()
    print(json.dumps(register(args.root, args.case_id, args.executable, args.repository, args.producer)))


if __name__ == "__main__":
    main()
