"""Offline coverage and discrepancy ledger for FLEXPART 11.2 campaign #326.

Each child owns its own plan and result files. The inventory is the authority for
family/consumer coverage; the plan enumerates the concrete checks (including
separate production and analytical obligations). Existing reports and #53
receipts retain their own schemas; this ledger only links and summarizes them.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from pathlib import Path

from oracle_reference import resolve_reference
from oracle_release_probe import content_sha256

ROOT = Path(__file__).resolve().parents[1]
DIRECTORY = ROOT / "docs/regression-326"
SCHEMA = {"id": "flexpart-gpu.regression-ledger", "version": 1}
PLAN_SCHEMA = {"id": "flexpart-gpu.regression-plan", "version": 1}
VERDICTS = {"PASS", "FAIL", "BLOCKED", "OUT_OF_SCOPE"}
LEVELS = {"analytical", "isolated_gpu", "production_path", "source_contract",
          "paired_original", "test_infrastructure"}
TRIAGE = {"production_defect", "original_semantics", "missing_capability",
          "input_mismatch", "numerical_contract", "technical_test",
          "missing_prerequisite", "out_of_scope"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def digest(path):
    # Tracked text without an LF attribute is checked out as CRLF on Windows. An attribute is
    # no option for reference/: retained #335 receipts bind the checked-out profile bytes.
    if (path.suffix == '.f90' or 'docs/research/' in path.as_posix()
            or path.suffix == '.json' and 'reference' in path.parts):
        return content_sha256(path)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read(path):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, f"duplicate JSON key {key}")
            result[key] = value
        return result

    def reject_constant(value):
        raise ValueError(f"nonfinite JSON value {value}")

    return json.loads(path.read_bytes(), object_pairs_hook=unique, parse_constant=reject_constant)


def artifact(root, record):
    require(set(record) == {"path", "sha256"}, "malformed artifact identity")
    path = root / record["path"]
    require(path.is_file() and path.resolve().is_relative_to(root.resolve()),
            f"missing or unsafe evidence {record['path']}")
    require(digest(path) == record["sha256"], f"changed evidence {record['path']}")


def obligation_key(row):
    return row["family"], row["consumer"], row["check"]


def inventory_obligations(families):
    """The successor plan owns adoption coverage; analytical families keep their own consumers."""
    superseded = {f["successor_of"] for f in families.values() if "successor_of" in f}
    expected = set()
    for family in families.values():
        fid = family["id"]
        if fid in superseded or family["classification"] == "HISTORICAL_ONLY":
            continue
        consumers = family.get("planned_consumers")
        if consumers is None:
            consumers = [c for c in family["consumers"] if c["role"] == "active"]
        expected.update((fid, c["path"]) for c in consumers)
        if not consumers:
            expected.add((fid, None))
    return expected


def validate_reference(root, family, original, verdict):
    version = family["reference"]["flexpart"]
    require(original["version"] == version, f"{family['id']}: wrong original version")
    if version == "none":
        require(original["revision"] is None, "analytical/independent reference has an original revision")
    else:
        pin = (resolve_reference("target", root=root) if version == "11.2"
               else resolve_reference("historical", version=version, root=root))
        require(original["revision"] == pin.pinned_commit, "wrong original revision")
        require(verdict != "PASS" or version == "11.2", "historical original cannot pass target regression")
    expected = family["reference"].get("receipt")
    receipt = original.get("receipt")
    require((receipt is None) == (expected is None), "missing or unexpected original receipt")
    if receipt is not None:
        require(receipt["path"] == expected, "wrong original receipt")
        artifact(root, receipt)
    artifacts = original["artifacts"]
    require(artifacts or not family["artifacts"], "missing original artifact identity")
    for record in artifacts:
        require(any(record["path"] == a or a.endswith("/") and record["path"].startswith(a)
                    for a in family["artifacts"]), "original artifact outside inventory family")
        artifact(root, record)


def validate_row(root, row, check, family, runs):
    require(row["level"] == check["level"] and row["level"] in LEVELS, "wrong validation level")
    require(row["policy"] == check["policy"] and row["policy"], "wrong comparison policy")
    verdict = row["verdict"]
    require(verdict in VERDICTS, "invalid verdict")
    require(re.fullmatch(r"[0-9a-f]{40}", row["candidate_revision"]), "missing candidate revision")
    validate_reference(root, family, row["original"], verdict)
    require(isinstance(row["metrics"], dict), "metrics must be machine-readable")
    require(row["reproduce"] and isinstance(row["reproduce"], str), "missing reproduction command")
    run_ids = row["run_ids"]
    require(isinstance(run_ids, list) and run_ids and len(run_ids) == len(set(run_ids))
            and all(run_id in runs for run_id in run_ids), "missing or duplicate run identity")
    require(row["candidate_revision"] in {runs[run_id]["candidate_revision"] for run_id in run_ids},
            "result candidate revision has no matching execution record")
    if verdict == "PASS":
        require(all(runs[run_id]["exit_code"] == 0 for run_id in run_ids),
                "passing result refers to failed execution")
    evidence = row["evidence"]
    require(isinstance(evidence, list) and evidence, "missing evidence")
    for record in evidence:
        artifact(root, record)
    if verdict == "PASS":
        require(row["triage"] is None and row["metrics"], "passing result lacks metrics or has open triage")
        if row["level"] in {"isolated_gpu", "production_path"}:
            adapter = row.get("adapter")
            require(isinstance(adapter, dict) and adapter.get("adapter_class") in
                    {"hardware_gpu", "software_wgsl"} and adapter.get("name") and adapter.get("backend"),
                    "missing device execution provenance")
            if check.get("hardware_required"):
                require(adapter["adapter_class"] == "hardware_gpu", "hardware execution required")
            require(row.get("execution") == "wgsl_device", "missing actual device execution")
    else:
        triage = row["triage"]
        require(isinstance(triage, dict) and triage["classification"] in TRIAGE
                and triage["first_stage"] and triage["reason"]
                and type(triage["owner_issue"]) is int and triage["owner_issue"] > 0,
                "nonpassing result lacks attribution or owner")


def check(root=ROOT, package=None, require_pass=False):
    """Fail closed on missing/duplicate obligations, stale identities or incomplete evidence."""
    root = Path(root)
    directory = root / "docs/regression-326"
    inventory = read(root / "docs/reference-inventory-v1.json")
    families = {f["id"]: f for f in inventory["families"]}
    expected = inventory_obligations(families)
    plans = {}
    covered = set()
    results = {}
    counts = dict.fromkeys(sorted(VERDICTS), 0)
    for plan_path in sorted(directory.glob("plan-*.json")):
        plan = read(plan_path)
        issue = plan["issue"]
        require(plan_path.name == f"plan-{issue}.json", "plan filename/issue mismatch")
        if package is not None and issue != package:
            continue
        require(plan["schema"] == PLAN_SCHEMA and plan["campaign"] == 326, "wrong plan schema")
        require(issue not in plans, "duplicate package")
        plans[issue] = plan
        checks = {}
        for check in plan["obligations"]:
            key = obligation_key(check)
            require(key not in checks, f"duplicate planned obligation {key}")
            require(key[:2] in expected, f"non-inventoried obligation {key}")
            checks[key] = check
        require(checks, "empty package plan")
        admitted = {key[0] for key in checks}
        owned = {f["id"] for f in families.values()
                 if any(c["issue"] == issue for c in f.get("adopted_consumers", []))}
        owned.update(fid for package_entry in inventory.get("work_packages", [])
                     if package_entry.get("child_issue") == issue
                     for fid in package_entry["families"])
        require(owned <= admitted, f"package {issue} misses owned families {owned - admitted}")
        pairs = {key[:2] for key in checks}
        require(pairs == {pair for pair in expected if pair[0] in admitted},
                f"package {issue} misses inventory consumers")
        require(not covered.intersection(pairs), "inventory consumer owned by multiple packages")
        covered.update(pairs)
        result_path = directory / f"result-{issue}.json"
        require(result_path.is_file(), f"missing result for package {issue}")
        result = read(result_path)
        require(result["schema"] == SCHEMA and result["campaign"] == 326
                and result["issue"] == issue and result["plan_sha256"] == digest(plan_path),
                f"wrong result identity or stale plan {issue}")
        artifact(root, result["run_summary"])
        summary = read(root / result["run_summary"]["path"])
        require(summary["campaign"] == 326 and summary["issue"] == issue
                and summary["schema_version"] == 1, "wrong execution summary identity")
        runs = summary["runs"]
        require(isinstance(runs, dict) and runs, "missing execution reports")
        for run in runs.values():
            require(type(run["exit_code"]) is int and run["command"]
                    and re.fullmatch(r"[0-9a-f]{40}", run["candidate_revision"]),
                    "incomplete execution result")
        revisions = result["candidate_revisions"]
        require(isinstance(revisions, list) and revisions
                and len(revisions) == len(set(revisions))
                and all(re.fullmatch(r"[0-9a-f]{40}", revision) for revision in revisions),
                "invalid candidate revision inventory")
        for row in result["rows"]:
            require(row["candidate_revision"] in revisions,
                    "result mixes undeclared candidate revisions")
            key = obligation_key(row)
            require(key in checks and key not in results, f"unexpected or duplicate result {key}")
            validate_row(root, row, checks[key], families[key[0]], runs)
            results[key] = row
            counts[row["verdict"]] += 1
        require(set(checks) <= set(results), f"missing results {set(checks) - set(results)}")
    if package is not None:
        require(package in plans, f"unknown package {package}")
    else:
        require(covered == expected, f"campaign coverage incomplete: {len(expected - covered)} missing inventory consumers")
        require({p.name for p in directory.glob("result-*.json")} ==
                {f"result-{issue}.json" for issue in plans}, "orphan result file")
    passing = all(counts[v] == 0 for v in ("FAIL", "BLOCKED", "OUT_OF_SCOPE"))
    require(not require_pass or passing, "nonpassing scientific obligations remain")
    return {"coverage": "PASS", "scientific_status": "PASS" if passing else "NONPASSING",
            "packages": sorted(plans), "verdicts": counts}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--package", type=int, help="check only one independent child package")
    parser.add_argument("--require-pass", action="store_true", help="also require all scientific verdicts to pass")
    args = parser.parse_args()
    try:
        print(json.dumps(check(package=args.package, require_pass=args.require_pass)))
    except (ValueError, KeyError, TypeError, OSError) as exc:
        print(json.dumps({"coverage": "FAIL", "reason": str(exc)}))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

