#!/usr/bin/env python3
"""Lock the versioned #322 FLEXPART 11.2 physics reference index and its #326 handoff.

The index ``fixtures/oracle-11.2/physics-index-v1.json`` lists, for each
``REGENERATED`` #322 family of the reference inventory: its predecessor,
target receipt, exact artifact hashes, the outcome against 11.1 and the
predecessor's active consumers that #326 must rebind at adoption. Families
of #322 that were not regenerated are listed with their blockers.

``check`` (default) re-derives the index from the inventory, receipts and
fixtures and runs every offline audit. Any stale entry, missing artifact,
wrong revision, unverified receipt or consumer drift fails closed. It needs
no Docker and no FLEXPART checkout.

Usage:
    python scripts/oracle_physics_index.py [check]
    python scripts/oracle_physics_index.py write
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / "transport"))

import decide_placement_precision_11_2 as precision  # noqa: E402
import generate_settling_oracle_v2 as settling  # noqa: E402
import oracle_release_probe as probe  # noqa: E402
import oracle_source_retrace as retrace  # noqa: E402
import regenerate_top_boundary_11_2 as top  # noqa: E402
from oracle_reference import require_run_reference, resolve_reference  # noqa: E402

ROOT = SCRIPTS.parent
INDEX = ROOT / "fixtures/oracle-11.2/physics-index-v1.json"
INVENTORY = ROOT / "docs/reference-inventory-v1.json"
RECORD = "docs/research/flexpart-11.2-physics-322.md"
SCHEMA = {"id": "flexpart-gpu.oracle-11.2-physics-index", "version": 1}
ISSUE = 322
ADOPTION_OWNER = 326
AUDITS = {
    "PHYS-SETTLING-035-V2": "python scripts/generate_settling_oracle_v2.py --audit",
    "PHYS-TOP-180-V3": "python scripts/transport/regenerate_top_boundary_11_2.py --audit",
    "PHYS-TOP-213-V3": "python scripts/transport/regenerate_top_boundary_11_2.py --audit",
    "PHYS-STOP-203-V2": "python scripts/oracle_source_retrace.py audit",
    "PHYS-PREC-204-V2": "python scripts/transport/decide_placement_precision_11_2.py --audit",
    "PHYS-LEDGER-038-V2": "python scripts/oracle_source_retrace.py audit",
    "PHYS-DEPO-INV-114-V2": "python scripts/oracle_source_retrace.py audit",
}
TOP_EXPERIMENT = {"PHYS-TOP-180-V3": "direct-180", "PHYS-TOP-213-V3": "flagged-213"}
RETRACE_FAMILY = {"PHYS-STOP-203-V2": "PHYS-STOP-203", "PHYS-LEDGER-038-V2": "PHYS-LEDGER-038",
                  "PHYS-DEPO-INV-114-V2": "PHYS-DEPO-INV-114"}
require = probe.require


def digest(path: Path) -> str:
    return probe.content_sha256(path)


def artifact_files(artifacts: list[str]) -> dict[str, str]:
    files = {}
    for artifact in artifacts:
        path = ROOT / artifact
        require(path.exists(), f"missing artifact {artifact}")
        members = sorted(p for p in path.rglob("*") if p.is_file()) if path.is_dir() else [path]
        for member in members:
            files[member.relative_to(ROOT).as_posix()] = digest(member)
    return files


def outcome(family: dict) -> dict:
    """Outcome against 11.1 recomputed from the committed evidence, never typed in."""
    fid = family["id"]
    if fid == "PHYS-SETTLING-035-V2":
        identical = (ROOT / "fixtures/settling/oracle-output-v1.txt").read_bytes() == \
            (ROOT / "fixtures/settling/oracle-output-v2.txt").read_bytes()
        semantics = json.loads((ROOT / "fixtures/settling/sampling-semantics-v2.json").read_text())
        return {"raw_output_identical_to_11_1": identical, "sampling_semantics_11_2": semantics["conclusion"]}
    if fid in TOP_EXPERIMENT:
        comparison = json.loads((ROOT / "fixtures/transport/top-boundary-v3/comparison-11.1.json").read_text())
        return comparison["experiments"][TOP_EXPERIMENT[fid]]
    if fid == "PHYS-PREC-204-V2":
        record = json.loads(precision.RECORD.read_text(encoding="utf-8"))
        return {"decision": record["decision"]["verdict"], "new_tolerances": record["decision"]["new_tolerances"],
                "stage_positions_identical_to_11_1": all(
                    row["stage_positions_identical"] for row in record["diagnostic_11_1"]["rows"])}
    report = json.loads(retrace.REPORT.read_text())
    return {"source_retrace_counts": report["families"][RETRACE_FAMILY[fid]]["counts"]}


def build_index() -> dict:
    inventory = json.loads(INVENTORY.read_text(encoding="utf-8"))
    families = {family["id"]: family for family in inventory["families"]}
    packages = {fid: package["id"] for package in inventory["work_packages"] for fid in package["families"]}
    target = resolve_reference("target", root=ROOT)
    successors = [f for f in inventory["families"]
                  if f["migration_owner"] == ISSUE and f["classification"] == "REGENERATED"]
    superseded = {family["successor_of"] for family in successors}
    entries = []
    for family in successors:
        predecessor = families[family["successor_of"]]
        receipt = ROOT / family["reference"]["receipt"]
        require_run_reference(target, json.loads(receipt.read_text(encoding="utf-8")))
        binding = {c["path"]: c.get("via", "path") for c in predecessor["consumers"] if c["role"] == "active"}
        binding.update({c["path"]: c["binding"] for c in family.get("adopted_consumers", [])})
        consumers = [{"path": entry["path"], "binding": binding[entry["path"]], "action": entry["action"]}
                     for entry in family["planned_consumers"]]
        entries.append({
            "family": family["id"],
            "successor_of": family["successor_of"],
            "package": packages[family["id"]],
            "kind": family["kind"],
            "reference": {"version": family["reference"]["flexpart"], "pinned_commit": target.pinned_commit,
                          "receipt": family["reference"]["receipt"], "receipt_sha256": digest(receipt)},
            "artifacts_sha256": artifact_files(family["artifacts"]),
            "audit": AUDITS[family["id"]],
            "outcome": outcome(family),
            "consumers_to_rebind": consumers,
            "adoption_owner": ADOPTION_OWNER,
        })
    pending = [{"family": f["id"], "classification": f["classification"], "package": packages[f["id"]],
                "blockers": f["blockers"], "note": f.get("successor_note", "")}
               for f in inventory["families"]
               if f["migration_owner"] == ISSUE and f["classification"] != "REGENERATED"
               and f["id"] not in superseded]
    return {
        "schema": SCHEMA, "issue": ISSUE, "parent": 316,
        "record": RECORD,
        "reference": {"version": target.version, "pinned_commit": target.pinned_commit,
                      "manifest_sha256": target.manifest_sha256},
        "evidence_level": "genuine original routine probes and pinned-source traces; no candidate parity",
        "successors": entries,
        "not_regenerated": pending,
        "no_original_derived_fixture": [
            "Hanna/PBL turbulence", "convection", "release injection", "decay", "output kernels"],
    }


def encode(index: dict) -> bytes:
    return (json.dumps(index, indent=2) + "\n").encode()


def check() -> dict:
    settling.audit()
    top.audit()
    precision.audit()
    retrace.audit_successors(json.loads(retrace.REPORT.read_text()))
    require((ROOT / RECORD).is_file(), "missing regeneration record")
    index = build_index()
    require(INDEX.read_bytes().replace(b"\r\n", b"\n") == encode(index),
            "committed physics index is stale; run scripts/oracle_physics_index.py write")
    return {"state": "PASS", "successors": [e["family"] for e in index["successors"]],
            "not_regenerated": [e["family"] for e in index["not_regenerated"]],
            "index_sha256": hashlib.sha256(encode(index)).hexdigest()}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", nargs="?", default="check", choices=("check", "write"))
    args = parser.parse_args()
    try:
        if args.command == "write":
            INDEX.parent.mkdir(parents=True, exist_ok=True)
            INDEX.write_bytes(encode(build_index()))
        print(json.dumps(check()))
        return 0
    except (probe.ProbeError, retrace.RetraceError, ValueError, KeyError, OSError) as error:
        print(json.dumps({"state": "FAIL", "error": str(error)}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
