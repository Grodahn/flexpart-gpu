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
    python scripts/corpus/retained_original.py materialize --case ID --artifact-root DIR
    python scripts/corpus/retained_original.py verify --case ID --artifact-root DIR
    python scripts/corpus/retained_original.py manifest --case ID \\
        --oracle-dir DIR --candidate-dir DIR --candidate-exe EXE \\
        --consumed REPORT [--consumed REPORT] --output run-manifest.json
"""

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import BadZipFile, ZipFile

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))

from check_corpus_reference_11_2 import HANDOFF, audit_deterministic_reference  # noqa: E402
from oracle_reference import REGISTRY, release_pin, resolve_reference  # noqa: E402
from reference_inventory import audit_qualification, tracked_index  # noqa: E402
from write_oracle_run_manifest import digest, provenance, require_successor_case, tree_hashes  # noqa: E402

ARCHIVE_NAME = "ADV-ANA-001-FP112-producer-inputs.zip"
ARCHIVED_RECEIPT_SHA256 = "31f47a19b35305d8463b329e9d1edcb1d243094fe6f83adc633dae577ea44636"


def retained_reference(root, case_id):
    """Return the verified retained original of ``case_id``, or fail closed."""
    selection = release_pin(root=root)
    handoff = json.loads((root / HANDOFF).read_bytes())
    entry, case, receipt, build, run = audit_deterministic_reference(root, selection, handoff)
    if case.stem != case_id:
        raise ValueError(f"no retained deterministic 11.2 original for {case_id}")
    return {"selection": selection, "case": case, "receipt": receipt, "build": build, "run": run,
            "predecessor": entry["predecessor"]}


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


def archive_reference(root, case_id):
    """Select the fixed receipt whose original inputs were recovered for #455."""
    reference = retained_reference(root, case_id)
    if digest(reference["receipt"]) != ARCHIVED_RECEIPT_SHA256:
        raise ValueError("retained producer receipt differs from the original #455 receipt")
    return reference


def verify_archive(reference, artifact_root):
    """Verify an exact-layout archive before passing its root to a consumer."""
    run = reference["run"]
    receipt_key = f"{reference['case'].stem}/run_manifest.json"
    receipt = artifact_root / receipt_key
    artifacts = run["artifacts"]
    expected = {**artifacts["inputs"], **artifacts["outputs"],
                receipt_key: ARCHIVED_RECEIPT_SHA256}
    for key, sha256 in expected.items():
        if not (artifact_root / key).is_file():
            raise ValueError(f"missing exact archive key {key!r} (expected sha256 {sha256})")
    for path in artifact_root.rglob("*"):
        relative = path.relative_to(artifact_root).as_posix()
        if path.is_symlink() or (path.is_file() and relative not in expected):
            raise ValueError(f"unexpected path in retained producer archive: {relative}")
    if digest(receipt) != ARCHIVED_RECEIPT_SHA256:
        raise ValueError("retained producer receipt bytes changed")
    result = provenance.verify_run_manifest(receipt, search_roots=[artifact_root], expected_document=run)
    verified_keys = {f"{section}/{key}" for section, entries in artifacts.items() for key in entries}
    if result["state"] != "PARTIAL" or set(result["verified"]) != verified_keys:
        raise ValueError("retained producer archive has incomplete or inconsistent verification")
    return {"state": "RETAINED_PRODUCER_ARTIFACTS_VERIFIED", "attribution": result["state"],
            "artifact_root": str(artifact_root.resolve()), "receipt": str(receipt.resolve()),
            "receipt_sha256": ARCHIVED_RECEIPT_SHA256, "run_id": run["run_id"],
            "execution_id": run["executions"][0]["execution_id"], "artifacts": artifacts}


def materialize_archive(root, case_id, artifact_root):
    """Publish the verified portable tree from the recovered inputs and retained outputs."""
    reference = archive_reference(root, case_id)
    if artifact_root.exists() or artifact_root.is_symlink():
        raise FileExistsError(f"retained producer artifact root already exists: {artifact_root}")
    artifact_root.parent.mkdir(parents=True, exist_ok=True)
    artifacts = reference["run"]["artifacts"]
    build_key = f"{case_id}/build.json"
    input_keys = artifacts["inputs"].keys() - {build_key}
    with tempfile.TemporaryDirectory(dir=artifact_root.parent) as temp:
        staged = Path(temp) / "archive"
        shutil.copytree(reference["receipt"].parent, staged / case_id)
        shutil.copyfile(reference["build"], staged / build_key)
        with ZipFile(reference["build"].parent / ARCHIVE_NAME) as inputs:
            names = inputs.namelist()
            if len(names) != len(set(names)):
                raise ValueError("duplicate key in the retained producer inputs archive")
            if set(names) != input_keys:
                raise ValueError(f"retained producer inputs archive key mismatch: "
                                 f"missing {sorted(input_keys - set(names))}, "
                                 f"unexpected {sorted(set(names) - input_keys)}")
            for key in sorted(input_keys):
                path = staged / key
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(inputs.read(key))
        verify_archive(reference, staged)
        staged.rename(artifact_root)
    return verify_archive(reference, artifact_root)


def retained_validator_context(root, case_id, artifact_root, oracle_execution):
    """Recompute current admission for the exact archived original selected by #53.

    The caller selects the execution from the actual output owner. The archived
    execution carries its historical inputs and build; this context describes
    the separate repository policy under which the validator can reuse it.
    """
    policy_paths = (REGISTRY, "docs/reference-qualification.json", HANDOFF,
                    "fixtures/corpus/corpus.json")
    policy_hashes = {path: digest(root / path) for path in policy_paths}
    active = resolve_reference(root=root)
    qualification = json.loads((root / "docs/reference-qualification.json").read_bytes())
    audit_qualification(qualification, tracked_index(root), root)

    reference = archive_reference(root, case_id)
    archive = verify_archive(reference, artifact_root)
    if oracle_execution != reference["run"]["executions"][0]:
        raise ValueError("selected oracle execution differs from the admitted retained receipt")
    historical = reference["selection"]
    if (historical.version, historical.pinned_commit) != (active.version, active.pinned_commit):
        raise ValueError("retained original belongs to another release")
    require_successor_case(root, case_id, reference["predecessor"], active)
    if (any(digest(root / path) != sha for path, sha in policy_hashes.items())
            or resolve_reference(root=root) != active):
        raise ValueError("reference admission changed during validation")
    active_reference = active.as_dict()
    active_reference["manifest_path"] = active.manifest_path.relative_to(root.resolve()).as_posix()
    return {
        "policy_sha256": policy_hashes,
        "active_reference": active_reference,
        "retained_receipt_sha256": archive["receipt_sha256"],
        "retained_run_id": archive["run_id"],
        "retained_execution_id": archive["execution_id"],
    }


def candidate_revision(root):
    """Return the candidate checkout revision and whether it carries local changes."""
    def git(*arguments):
        return subprocess.run(["git", "-c", f"safe.directory={root.as_posix()}", "-C",
                               root.as_posix(), *arguments], check=True, capture_output=True,
                              text=True).stdout.strip()
    return git("rev-parse", "HEAD"), bool(git("status", "--porcelain"))


def build_manifest(root, case_id, oracle_dir, candidate_dir, candidate_exe, consumed, *, candidate_inputs=()):
    """Bind the candidate seeds and the retained original execution in one #53 manifest."""
    reference = require_staged(root, case_id, oracle_dir / case_id)
    run = reference["run"]
    oracle = run["oracle"]
    case = provenance.case_manifest_identity(reference["case"])
    revision, dirty = candidate_revision(root)
    executable = digest(candidate_exe)
    build = provenance.candidate_build_identity(revision, executable)
    inputs = {path.relative_to(root).as_posix(): digest(path)
              for path in (reference["case"], reference["selection"].manifest_path,
                           root / "fixtures/corpus/corpus.json",
                           root / "fixtures/corpus/thresholds.json",
                           reference["receipt"], reference["build"], *candidate_inputs)}
    inputs.update(provenance.normalize_artifact_map({str(path.resolve()): digest(path) for path in consumed}))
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


def build_bound_producer(root, case_id, oracle_dir, candidate_dir, candidate_exe, artifact_root):
    """Select the exact #52 producer inputs and the two actual output owners."""
    from input_equivalence import equivalence_input_paths, load_case

    case = root / "fixtures/corpus/cases" / f"{case_id}.json"
    paths = equivalence_input_paths(case, load_case(case), artifact_root / case_id / "options", retained=True)
    manifest = build_manifest(root, case_id, oracle_dir, candidate_dir, candidate_exe, [],
                              candidate_inputs=paths["candidate"].values())
    selection = {"run_id": manifest["run_id"], "retained_original": True}
    for role, base, output in (
            ("candidate", root, candidate_dir / case_id / "seed_000.json"),
            ("oracle", artifact_root, artifact_root / case_id / "raw/header")):
        output_root = candidate_dir if role == "candidate" else artifact_root
        owners = provenance.executions_for_artifact(manifest, output, role, search_roots=[output_root],
                                                    expected_key=output.relative_to(output_root).as_posix())
        if len(owners) != 1:
            raise ValueError(f"expected one {role} output producer")
        selection[f"{role}_execution_id"] = owners[0]["execution_id"]
        selection[f"{role}_keys"] = {label: path.relative_to(base).as_posix()
                                    for label, path in paths[role].items()}
    return manifest, selection


def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("action", choices=("stage", "manifest", "materialize", "verify"))
    parser.add_argument("--case", dest="case_id", required=True)
    parser.add_argument("--oracle-dir", type=Path)
    parser.add_argument("--artifact-root", type=Path)
    parser.add_argument("--candidate-dir", type=Path)
    parser.add_argument("--candidate-exe", type=Path)
    parser.add_argument("--consumed", type=Path, action="append", default=[],
                        help="Report bound as an input of the candidate evaluation (repeatable).")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--selection-output", type=Path)
    args = parser.parse_args()
    if args.action in {"stage", "manifest"} and not args.oracle_dir:
        parser.error(f"{args.action} needs --oracle-dir")
    if args.action in {"materialize", "verify"} and not args.artifact_root:
        parser.error(f"{args.action} needs --artifact-root")
    if args.action == "manifest" and not (args.candidate_dir and args.candidate_exe and args.output):
        parser.error("manifest needs --candidate-dir, --candidate-exe and --output")
    if args.selection_output and (args.action != "manifest" or not args.artifact_root or args.consumed):
        parser.error("--selection-output needs manifest and --artifact-root with producer inputs only")
    try:
        if args.action == "materialize":
            print(json.dumps(materialize_archive(REPO, args.case_id, args.artifact_root)))
            return
        if args.action == "verify":
            print(json.dumps(verify_archive(archive_reference(REPO, args.case_id), args.artifact_root)))
            return
        if args.action == "stage":
            print(json.dumps(stage(REPO, args.case_id, args.oracle_dir)))
            return
        if args.selection_output:
            manifest, selection = build_bound_producer(REPO, args.case_id, args.oracle_dir,
                                                       args.candidate_dir, args.candidate_exe, args.artifact_root)
            provenance.ensure_non_overwriting_write(args.selection_output,
                                                   (json.dumps(selection, indent=2) + "\n").encode("utf-8"))
        else:
            manifest = build_manifest(REPO, args.case_id, args.oracle_dir, args.candidate_dir,
                                      args.candidate_exe, args.consumed)
        payload = (json.dumps(manifest, indent=2) + "\n").encode("utf-8")
        provenance.ensure_non_overwriting_write(args.output, payload)
        print(json.dumps({"run_id": manifest["run_id"],
                          "attribution": manifest["attribution"]["state"]}))
    except (BadZipFile, KeyError, OSError, ValueError) as error:
        raise SystemExit(f"retained original refused: {error}") from None


if __name__ == "__main__":
    main()
