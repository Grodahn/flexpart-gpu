#!/usr/bin/env python3
"""Stage a retained FLEXPART 11.2 original and bind it to one candidate run (#379).

The paired comparison of a registered deterministic successor consumes the
original output retained in Git; it never builds or runs FLEXPART. ``stage``
copies that output after verifying its #53 receipt, native and decoded hashes.
``manifest`` writes a #53 run manifest that carries the original execution
record of the receipt unchanged next to the new candidate execution, so the
evaluator can bind both sides without relabelling either one.

Usage:
    python scripts/corpus/retained_original.py stage --case ID --oracle-dir DIR
    python scripts/corpus/retained_original.py manifest --case ID \\
        --oracle-dir DIR --candidate-dir DIR --candidate-exe EXE \\
        --consumed REPORT [--consumed REPORT] --output run-manifest.json
"""

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))

from check_corpus_reference_11_2 import HANDOFF, audit_deterministic_reference  # noqa: E402
from oracle_reference import resolve_reference  # noqa: E402
from write_oracle_run_manifest import digest, provenance, tree_hashes  # noqa: E402


def retained_reference(root, case_id):
    """Return the verified retained original of ``case_id``, or fail closed."""
    selection = resolve_reference("target", root=root)
    handoff = json.loads((root / HANDOFF).read_bytes())
    _entry, case, receipt, build, run = audit_deterministic_reference(root, selection, handoff)
    if case.stem != case_id:
        raise ValueError(f"no retained deterministic 11.2 original for {case_id}")
    return {"selection": selection, "case": case, "receipt": receipt, "build": build, "run": run}


def require_staged(root, case_id, staged):
    """Require ``staged`` to hold exactly the retained original, receipt included."""
    reference = retained_reference(root, case_id)
    if tree_hashes(staged) != tree_hashes(reference["receipt"].parent):
        raise ValueError(f"staged original differs from the retained {case_id} output")
    return reference


def stage(root, case_id, oracle_dir):
    """Copy the verified retained original to ``oracle_dir/case_id``."""
    reference = retained_reference(root, case_id)
    staged = oracle_dir / case_id
    shutil.copytree(reference["receipt"].parent, staged)
    require_staged(root, case_id, staged)
    return {"state": "RETAINED_ORIGINAL_VERIFIED", "case": case_id,
            "flexpart_version": reference["selection"].version,
            "pinned_commit": reference["selection"].pinned_commit,
            "receipt_sha256": digest(reference["receipt"]), "staged": str(staged.resolve())}


def candidate_revision(root):
    """Return the candidate checkout revision and whether it carries local changes."""
    def git(*arguments):
        return subprocess.run(["git", "-c", f"safe.directory={root.as_posix()}", "-C",
                               root.as_posix(), *arguments], check=True, capture_output=True,
                              text=True).stdout.strip()
    return git("rev-parse", "HEAD"), bool(git("status", "--porcelain"))


def build_manifest(root, case_id, oracle_dir, candidate_dir, candidate_exe, consumed):
    """Bind the candidate seeds and the retained original execution in one #53 manifest."""
    reference = require_staged(root, case_id, oracle_dir / case_id)
    run = reference["run"]
    oracle = run["oracle"]
    case = provenance.case_manifest_identity(reference["case"])
    revision, dirty = candidate_revision(root)
    executable = digest(candidate_exe)
    build = provenance.candidate_build_identity(revision, executable)
    inputs = provenance.normalize_artifact_map({
        str(path.resolve()): digest(path)
        for path in (reference["case"], reference["selection"].manifest_path,
                     root / "fixtures/corpus/corpus.json",
                     root / "fixtures/corpus/thresholds.json",
                     reference["receipt"], reference["build"], *consumed)})
    executions = []
    adapters = set()
    for path in sorted((candidate_dir / case_id).glob("seed_*.json")):
        seed = json.loads(path.read_bytes())
        if seed["case_id"] != case_id:
            raise ValueError(f"{path.name} belongs to {seed['case_id']}, expected {case_id}")
        if seed["candidate_revision"] != revision:
            raise ValueError(f"{path.name} was produced by {seed['candidate_revision']}, "
                             f"checkout is {revision}")
        adapters.add(seed["adapter"])
        executions.append(provenance.build_execution_record(
            role="candidate", case=case,
            realization={"seed_index": seed["seed_index"], "philox_key": seed["philox_key"],
                         "philox_counter": seed["philox_counter"], "seed_file": path.name},
            candidate_revision=revision, candidate_build=build,
            candidate_executable_sha256=executable, oracle_kind=oracle["kind"],
            oracle_revision=oracle["pinned_commit"],
            oracle_executable_sha256=oracle["executable_sha256"],
            oracle_profile=oracle["execution_profile"], runtime_adapter=seed["adapter"],
            inputs_sha256=inputs, outputs_sha256={f"{case_id}/{path.name}": digest(path)}))
    if not executions or len(adapters) != 1:
        raise ValueError(f"expected candidate seeds of one adapter, found {sorted(adapters)}")
    return provenance.create_run_manifest(
        cases=[case],
        candidate={"revision": revision, "worktree_dirty": dirty,
                   "executable_sha256": executable, "build": build},
        oracle=oracle,
        runtime={"adapter": adapters.pop(), **run["runtime"]},
        executions=[*executions, *run["executions"]],
        base="target/agent-validation",
        notes=["The oracle execution record is carried unchanged from the retained receipt "
               f"{digest(reference['receipt'])}; FLEXPART was not run."])


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("stage", "manifest"))
    parser.add_argument("--case", dest="case_id", required=True)
    parser.add_argument("--oracle-dir", type=Path, required=True)
    parser.add_argument("--candidate-dir", type=Path)
    parser.add_argument("--candidate-exe", type=Path)
    parser.add_argument("--consumed", type=Path, action="append", default=[],
                        help="Report bound as an input of the candidate evaluation (repeatable).")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.action == "manifest" and not (args.candidate_dir and args.candidate_exe and args.output):
        parser.error("manifest needs --candidate-dir, --candidate-exe and --output")
    try:
        if args.action == "stage":
            print(json.dumps(stage(REPO, args.case_id, args.oracle_dir)))
            return
        manifest = build_manifest(REPO, args.case_id, args.oracle_dir, args.candidate_dir,
                                  args.candidate_exe, args.consumed)
        payload = (json.dumps(manifest, indent=2) + "\n").encode("utf-8")
        provenance.ensure_non_overwriting_write(args.output, payload)
        print(json.dumps({"run_id": manifest["run_id"],
                          "attribution": manifest["attribution"]["state"]}))
    except (KeyError, OSError, ValueError) as error:
        raise SystemExit(f"retained original refused: {error}") from None


if __name__ == "__main__":
    main()
