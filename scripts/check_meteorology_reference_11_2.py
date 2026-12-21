#!/usr/bin/env python3
"""Lock the versioned #321 meteorology reference index handed to #326.

The index (docs/meteorology-reference-11.2-v1.json) lists every #319 inventory
family owned by #321 with its FLEXPART 11.2 status: regenerated successor with
its #53 receipt, superseded predecessor, named blocker, or unchanged
independent reference. It also holds the 321-D review of the FLEXPART source
anchors cited by the ICON-EU and IFS Open provider decisions.

The offline check proves coverage against the inventory, git-blob identities,
11.2 receipt bindings, consumer handoff counts and review consistency. With
``--flexpart-checkout`` it also recomputes every cited source block from the
git objects of both pinned commits; the checkout itself is only read.
Evidence level: reference bookkeeping, not scientific parity.
"""
import argparse
import hashlib
import json
import subprocess
import sys
from collections import Counter
from functools import lru_cache
from pathlib import Path

from oracle_reference import ReferenceSelectionError, require_run_reference, resolve_reference
from write_oracle_run_manifest import provenance

ROOT = Path(__file__).resolve().parents[1]
INDEX = "docs/meteorology-reference-11.2-v1.json"
SCHEMA = "flexpart-gpu.meteorology-reference-handoff.v1"
OWNER = 321
REVIEW_PACKAGE = "321-D"
STATUS_BY_CLASSIFICATION = {
    "REGENERATE": "SUPERSEDED",
    "REQUIRES_CONTRACT": "SUPERSEDED",
    "REGENERATED": "REGENERATED",
    "BLOCKED": "BLOCKED",
    "INDEPENDENT_REFERENCE_UNCHANGED": "INDEPENDENT_UNCHANGED",
}
ANCHOR_STATES = {"TEXT_IDENTICAL", "MOVED_TEXT_IDENTICAL", "VALUE_IDENTICAL", "COSMETIC_CHANGE",
                 "RULE_PRESERVED", "SEMANTIC_CHANGE", "NOT_LOCATABLE"}
VERDICTS = {"CONFIRMED", "REOPENED"}


class IndexError_(ValueError):
    """The index does not match the inventory, the receipts or the source."""


def require(condition, message):
    if not condition:
        raise IndexError_(message)


def load_json(path):
    return json.loads((ROOT / path).read_text(encoding="utf-8"))


def git_blob(path):
    """Git blob id of a working-tree file, independent of line-ending conversion."""
    target = ROOT / path
    require(target.is_file(), f"missing file: {path}")
    status = target.stat()
    return _git_blob(path, status.st_mtime_ns, status.st_size)


@lru_cache(maxsize=None)
def _git_blob(path, _mtime_ns, _size):
    return subprocess.run(["git", "-C", str(ROOT), "hash-object", "--", path], check=True,
                          capture_output=True, text=True).stdout.strip()


def check_header(index, selection):
    require(index.get("schema") == SCHEMA, "wrong index schema")
    require(index.get("issue") == OWNER and index.get("consumer_issue") == 326, "wrong issue binding")
    require(index.get("reference") == selection.version == "11.2", "index is not bound to the 11.2 target")
    require(index.get("reference_manifest_sha256") == selection.manifest_sha256,
            "stale or wrong reference manifest hash")
    commits = index["identity_rules"]["flexpart_commits"]
    require(commits.get("11.2") == selection.pinned_commit, "wrong 11.2 source commit")
    historical = resolve_reference("historical", version="11.1", root=ROOT)
    require(commits.get("11.1") == historical.pinned_commit, "wrong 11.1 source commit")


def inventory_view(inventory):
    families = {f["id"]: f for f in inventory["families"] if f.get("migration_owner") == OWNER}
    packages = {w["id"]: w for w in inventory["work_packages"] if w["ticket"] == OWNER}
    package_of = {fid: w["id"] for w in packages.values() for fid in w["families"]}
    return families, packages, package_of


def check_regenerated(entry, family, packages, selection):
    require(family.get("successor_of") == entry.get("predecessor"), f"{entry['id']}: wrong predecessor")
    require(family["reference"].get("flexpart") == "11.2"
            and family["reference"].get("commit") == selection.pinned_commit,
            f"{entry['id']}: inventory successor is not an 11.2 family")
    require(entry.get("child_issue") == packages[entry["package"]].get("child_issue"),
            f"{entry['id']}: wrong child issue")
    receipt = family["reference"].get("receipt")
    require(entry.get("receipt") == receipt, f"{entry['id']}: receipt differs from the inventory")
    require(entry.get("receipt_git_blob") == git_blob(receipt), f"{entry['id']}: stale receipt")
    document = load_json(receipt)
    try:
        require_run_reference(selection, document)
    except ReferenceSelectionError as exc:
        raise IndexError_(f"{entry['id']}: receipt is not bound to 11.2: {exc}") from exc
    provenance.verify_manifest_integrity(document)
    files = {p for p in family["artifacts"] if p.startswith("fixtures/") and (ROOT / p).is_file()}
    require(set(entry.get("artifacts", {})) == files, f"{entry['id']}: artifact list differs from the inventory")
    for path, blob in entry["artifacts"].items():
        require(git_blob(path) == blob, f"{entry['id']}: stale artifact {path}")
    planned = Counter(c["action"] for c in family.get("planned_consumers", []))
    require(planned and dict(planned) == entry.get("planned_consumers"),
            f"{entry['id']}: planned consumer handoff differs from the inventory")


def check_cp_admission(entry):
    """The index repeats the #334 units verdict and the merged #346 admission verbatim."""
    admission = entry.get("admission")
    require(isinstance(admission, dict), f"{entry['id']}: missing #346 admission state")
    for key in ("decision", "admission_decision"):
        require(admission.get(key) in entry["artifacts"], f"{entry['id']}: {key} is not a listed artifact")
    classes = {c["id"]: c for c in load_json(admission["decision"])["input_classes"]}
    recorded = classes.get(admission["class"])
    require(recorded is not None, f"{entry['id']}: unknown CP input class")
    require(recorded["verdict"] == admission["verdict"],
            f"{entry['id']}: CP units verdict differs from the v2 decision")
    decision = load_json(admission["admission_decision"])
    rejected = decision["handoff_32_11_2"]["rejected_provider_identities"]
    require(decision.get("issue") == 346 and admission.get("decided_by") == "#346"
            and decision.get("class_id") == admission["class"],
            f"{entry['id']}: admission is not the #346 decision for its class")
    require(decision.get("outcome") in decision.get("allowed_outcomes", [])
            and admission["admission_11_2"] == decision["outcome"],
            f"{entry['id']}: CP admission differs from the #346 decision")
    require(decision["outcome"] != "REJECT" or rejected.get(admission["class"]) == admission.get("rejection_code"),
            f"{entry['id']}: CP rejection code differs from the #346 decision")
    require(decision["handoff_326"]["routing"] == admission.get("routing_326"),
            f"{entry['id']}: #326 routing differs from the #346 decision")
    require(decision["handoff_32_11_2"]["unresolved_provider_identities"]["owner"]
            == admission.get("unresolved_classes_owner"),
            f"{entry['id']}: owner of the unresolved GRIB2 CP classes differs from the #346 decision")


def check_independent(entry, family, all_families, review):
    pins = family["reference"].get("independent", [])
    require(pins and set(entry.get("pins", {})) == set(pins), f"{entry['id']}: pins differ from the inventory")
    for path, blob in entry["pins"].items():
        require(git_blob(path) == blob, f"{entry['id']}: stale independent pin {path}")
    consumers = family.get("flexpart_consumer_families", [])
    require(entry.get("flexpart_consumer_families") == consumers,
            f"{entry['id']}: FLEXPART consumer families differ from the inventory")
    for consumer in consumers:
        require(consumer in all_families, f"{entry['id']}: unknown consumer family {consumer}")
        has_successor = any(f.get("successor_of") == consumer and f["classification"] == "REGENERATED"
                            for f in all_families.values())
        # An independent #321 family counts when its own entry is confirmed in this index.
        confirmed_independent = (all_families[consumer].get("migration_owner") == OWNER
                                 and all_families[consumer]["classification"] == "INDEPENDENT_REFERENCE_UNCHANGED")
        require(all_families[consumer]["classification"] == "REGENERATED" or has_successor
                or confirmed_independent, f"{entry['id']}: consumer family {consumer} has no 11.2 evidence")
    if entry["package"] == REVIEW_PACKAGE:
        require(entry.get("confirmation") == "provider_review" and entry["id"] in review,
                f"{entry['id']}: provider family lacks its 321-D review")
    else:
        require(entry.get("confirmation") == f"package {entry['package']}",
                f"{entry['id']}: wrong confirmation package")


def check_families(index, inventory, selection, review):
    families, packages, package_of = inventory_view(inventory)
    listed = [e["id"] for e in index["families"]]
    require(len(listed) == len(set(listed)), "duplicate index family")
    require(set(listed) == set(families), "index families differ from the #321 inventory families: "
            f"missing {sorted(set(families) - set(listed))}, extra {sorted(set(listed) - set(families))}")
    entries = {e["id"]: e for e in index["families"]}
    for fid, entry in entries.items():
        family = families[fid]
        classification = family["classification"]
        require(entry.get("inventory_classification") == classification, f"{fid}: wrong classification")
        require(entry.get("package") == package_of.get(fid), f"{fid}: wrong work package")
        require(entry.get("status") == STATUS_BY_CLASSIFICATION.get(classification), f"{fid}: wrong status")
        if entry["status"] == "SUPERSEDED":
            successors = [f["id"] for f in families.values() if f.get("successor_of") == fid]
            require(successors and entry.get("successors") == successors, f"{fid}: wrong successors")
            for successor in successors:
                require(entries[successor]["status"] == "REGENERATED", f"{fid}: successor not regenerated")
            if classification == "REQUIRES_CONTRACT":
                require(family["blockers"] and entry.get("blockers") == family["blockers"], f"{fid}: wrong blockers")
        elif entry["status"] == "REGENERATED":
            check_regenerated(entry, family, packages, selection)
            if "admission" in entry or family.get("successor_of") == "MET-CP-211":
                check_cp_admission(entry)
        elif entry["status"] == "BLOCKED":
            require(family["blockers"] and entry.get("blockers") == family["blockers"], f"{fid}: wrong blockers")
        else:
            check_independent(entry, family, {f["id"]: f for f in inventory["families"]}, review)
    return entries, package_of


def check_anchor(family, anchor):
    label = f"{family}: {anchor.get('file')}:{anchor.get('lines_11_1')}"
    state = anchor.get("state")
    require(state in ANCHOR_STATES, f"{label}: unknown anchor state {state}")
    first, last = anchor["lines_11_1"]
    require(0 < first <= last, f"{label}: invalid 11.1 span")
    require(len(anchor.get("sha256_11_1") or "") == 64, f"{label}: missing 11.1 block hash")
    if state == "NOT_LOCATABLE":
        require(anchor.get("lines_11_2") is None and anchor.get("sha256_11_2") is None,
                f"{label}: a non-locatable citation has no 11.2 anchor")
    elif state == "SEMANTIC_CHANGE" and anchor.get("lines_11_2") is None:
        require(anchor.get("sha256_11_2") is None, f"{label}: hash without an 11.2 span")
    else:
        first2, last2 = anchor["lines_11_2"]
        require(0 < first2 <= last2 and len(anchor.get("sha256_11_2") or "") == 64, f"{label}: invalid 11.2 anchor")
        same = anchor["sha256_11_1"] == anchor["sha256_11_2"]
        require(same == (state == "TEXT_IDENTICAL"), f"{label}: state {state} contradicts the block hashes")
    if state != "TEXT_IDENTICAL":
        require(anchor.get("disposition", "").strip(), f"{label}: changed anchor without disposition")


def check_review(index, inventory, entries, package_of):
    section = index["provider_review"]
    require(section.get("package") == REVIEW_PACKAGE, "wrong review package")
    require(set(section["anchor_states"]) == ANCHOR_STATES, "anchor state vocabulary differs")
    decisions = {d["family"]: d for d in section["decisions"]}
    expected = {fid for fid, package in package_of.items() if package == REVIEW_PACKAGE}
    require(len(decisions) == len(section["decisions"]) and set(decisions) == expected,
            "321-D review does not cover exactly the provider families")
    families = {f["id"]: f for f in inventory["families"]}
    for fid, decision in decisions.items():
        require(decision.get("verdict") in VERDICTS, f"{fid}: unknown verdict")
        if decision["verdict"] == "REOPENED":
            require(str(decision.get("owner", "")).startswith("#"), f"{fid}: reopened decision without owner")
        documents = decision.get("decision_documents", [])
        require(documents and set(documents) <= set(families[fid]["artifacts"]),
                f"{fid}: decision documents are not artifacts of the family")
        for evidence in decision.get("flexpart_side_evidence", []):
            require(entries.get(evidence, {}).get("status") == "REGENERATED",
                    f"{fid}: evidence {evidence} is not a regenerated 11.2 family")
        for anchor in decision.get("anchors", []):
            check_anchor(fid, anchor)
        require(decision.get("anchors") or not decision.get("flexpart_side_evidence"),
                f"{fid}: evidence without a reviewed anchor")
    return decisions


def check_handoff(index, inventory):
    families = {f["id"]: f for f in inventory["families"]}
    for route in index["campaign_handoff"]["fail_closed_routes"]:
        for fid in route["families"]:
            require(fid in families, f"fail-closed route names unknown family {fid}")
        blockers = " ".join(b for fid in route["families"] for b in families[fid].get("blockers", []))
        require(route["owner"] in blockers, f"fail-closed route {route['id']}: owner is not an inventory blocker")


def source_block(checkout, commit, name, span):
    data = subprocess.run(["git", "-C", str(checkout), "show", f"{commit}:src/{name}"],
                          check=True, capture_output=True).stdout.split(b"\n")
    require(span[1] <= len(data), f"{name}:{span} is beyond the file at {commit[:8]}")
    return hashlib.sha256(b"\n".join(data[span[0] - 1:span[1]]) + b"\n").hexdigest()


def verify_sources(index, decisions, checkout):
    """Recompute each anchored block from the pinned git objects (read-only)."""
    commits = index["identity_rules"]["flexpart_commits"]
    count = 0
    for fid, decision in decisions.items():
        for anchor in decision["anchors"]:
            label = f"{fid}: {anchor['file']}:{anchor['lines_11_1']}"
            require(source_block(checkout, commits["11.1"], anchor["file"], anchor["lines_11_1"])
                    == anchor["sha256_11_1"], f"{label}: 11.1 block hash differs from the source")
            if anchor.get("lines_11_2"):
                require(source_block(checkout, commits["11.2"], anchor["file"], anchor["lines_11_2"])
                        == anchor["sha256_11_2"], f"{label}: 11.2 block hash differs from the source")
            count += 1
    return count


def check_index(index, inventory, checkout=None):
    """Return a summary; raise IndexError_ on any mismatch."""
    selection = resolve_reference("target", root=ROOT)
    check_header(index, selection)
    review_ids = {d["family"] for d in index["provider_review"]["decisions"]}
    entries, package_of = check_families(index, inventory, selection, review_ids)
    decisions = check_review(index, inventory, entries, package_of)
    check_handoff(index, inventory)
    anchors = sum(len(d["anchors"]) for d in decisions.values())
    verified = verify_sources(index, decisions, checkout) if checkout else 0
    statuses = Counter(e["status"] for e in entries.values())
    reopened = sorted(fid for fid, d in decisions.items() if d["verdict"] == "REOPENED")
    return {
        "status": "PASS",
        "families": len(entries),
        "statuses": dict(sorted(statuses.items())),
        "blocked": sorted(fid for fid, e in entries.items() if e["status"] == "BLOCKED" or e.get("blockers")),
        "provider_decisions": len(decisions),
        "reopened": reopened,
        "anchors": anchors,
        "anchors_source_verified": verified,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--flexpart-checkout", type=Path,
                        help="FLEXPART git checkout holding both pinned commits; only read")
    args = parser.parse_args(argv)
    try:
        summary = check_index(load_json(INDEX), load_json("docs/reference-inventory-v1.json"),
                              args.flexpart_checkout)
    except (IndexError_, KeyError, TypeError, OSError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"#321 meteorology reference index check failed: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(summary, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
