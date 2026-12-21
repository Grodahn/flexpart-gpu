#!/usr/bin/env python3
"""Negative controls for the #321 meteorology reference index lock."""
import copy
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import check_meteorology_reference_11_2 as lock

ROOT = lock.ROOT


def flexpart_checkout():
    """A local FLEXPART clone that holds both pinned commits, if one exists."""
    candidates = [os.environ.get("FLEXPART_DIR"), str(ROOT.parent / "flexpart")]
    commits = tuple(lock.load_json(lock.INDEX)["identity_rules"]["flexpart_commits"].values())
    for candidate in filter(None, candidates):
        path = Path(candidate)
        if not (path / ".git").exists():
            continue
        found = all(subprocess.run(["git", "-C", str(path), "cat-file", "-e", f"{c}^{{commit}}"],
                                   capture_output=True).returncode == 0 for c in commits)
        if found:
            return path
    return None


class MeteorologyReferenceIndexTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.index = lock.load_json(lock.INDEX)
        cls.inventory = lock.load_json("docs/reference-inventory-v1.json")

    def setUp(self):
        self.index_copy = copy.deepcopy(self.index)
        self.inventory_copy = copy.deepcopy(self.inventory)

    def entry(self, family):
        return next(e for e in self.index_copy["families"] if e["id"] == family)

    def decision(self, family):
        return next(d for d in self.index_copy["provider_review"]["decisions"] if d["family"] == family)

    def anchor(self, family, state):
        return next(a for a in self.decision(family)["anchors"] if a["state"] == state)

    def rejects(self, pattern):
        with self.assertRaisesRegex(lock.IndexError_, pattern):
            lock.check_index(self.index_copy, self.inventory_copy)

    def test_committed_index_passes(self):
        summary = lock.check_index(self.index_copy, self.inventory_copy)
        self.assertEqual(summary["status"], "PASS")
        self.assertEqual(summary["reopened"], [])
        self.assertIn("MET-RRINT-212", summary["blocked"])

    def test_wrong_reference_version_is_rejected(self):
        self.index_copy["reference"] = "11.1"
        self.rejects("not bound to the 11.2 target")

    def test_stale_reference_manifest_hash_is_rejected(self):
        self.index_copy["reference_manifest_sha256"] = "0" * 64
        self.rejects("reference manifest hash")

    def test_missing_family_is_rejected(self):
        self.index_copy["families"] = [e for e in self.index_copy["families"] if e["id"] != "ICON-CDO-302"]
        self.rejects("missing \\['ICON-CDO-302'\\]")

    def test_extra_family_is_rejected(self):
        extra = copy.deepcopy(self.entry("MET-RRINT-212"))
        extra["id"] = "MET-UNKNOWN-999"
        self.index_copy["families"].append(extra)
        self.rejects("extra \\['MET-UNKNOWN-999'\\]")

    def test_wrong_classification_is_rejected(self):
        self.entry("MET-RRINT-212")["inventory_classification"] = "REGENERATED"
        self.rejects("wrong classification")

    def test_promoted_blocked_family_is_rejected(self):
        self.entry("MET-RRINT-212")["status"] = "REGENERATED"
        self.rejects("wrong status")

    def test_stale_receipt_is_rejected(self):
        self.entry("MET-SFLUX-120-V2")["receipt_git_blob"] = "0" * 40
        self.rejects("stale receipt")

    def test_stale_artifact_is_rejected(self):
        artifacts = self.entry("MET-CP-211-V2")["artifacts"]
        artifacts[next(iter(artifacts))] = "0" * 40
        self.rejects("stale artifact")

    def test_unlisted_successor_artifact_is_rejected(self):
        artifacts = self.entry("MET-PRECIP-TIME-119-V2")["artifacts"]
        artifacts.pop(next(iter(artifacts)))
        self.rejects("artifact list differs")

    def test_stale_independent_pin_is_rejected(self):
        pins = self.entry("IFS-OPEN-238")["pins"]
        pins[next(iter(pins))] = "0" * 40
        self.rejects("stale independent pin")

    def test_receipt_bound_to_11_1_is_rejected(self):
        entry = self.entry("MET-SFLUX-120-V2")
        family = next(f for f in self.inventory_copy["families"] if f["id"] == "MET-SFLUX-120-V2")
        scratch = Path(tempfile.mkdtemp(dir=ROOT / "target")) if (ROOT / "target").is_dir() \
            else Path(tempfile.mkdtemp(dir=ROOT))
        self.addCleanup(shutil.rmtree, scratch, True)
        document = json.loads((ROOT / entry["receipt"]).read_text(encoding="utf-8"))
        document["oracle"]["pinned_commit"] = lock.resolve_reference("historical", version="11.1",
                                                                     root=ROOT).pinned_commit
        relabelled = scratch / "run_manifest.json"
        relabelled.write_text(json.dumps(document), encoding="utf-8")
        relative = relabelled.relative_to(ROOT).as_posix()
        entry["receipt"] = family["reference"]["receipt"] = relative
        entry["receipt_git_blob"] = lock.git_blob(relative)
        self.rejects("receipt is not bound to 11.2")

    def test_planned_consumer_count_mismatch_is_rejected(self):
        self.entry("MET-INTERP-071-V2")["planned_consumers"]["rebind_artifact"] += 1
        self.rejects("planned consumer handoff")

    def test_cp_admission_other_than_346_is_rejected(self):
        self.entry("MET-CP-211-V2")["admission"]["admission_11_2"] = "ADMIT_WITH_DOCUMENTED_DEVIATION"
        self.rejects("differs from the #346 decision")

    def test_cp_admission_still_blocked_is_rejected(self):
        self.entry("MET-CP-211-V2")["admission"]["admission_11_2"] = "BLOCKED"
        self.rejects("differs from the #346 decision")

    def test_wrong_cp_rejection_code_is_rejected(self):
        self.entry("MET-CP-211-V2")["admission"]["rejection_code"] = "grib2_cp_class_blocked_for_flexpart_11_2"
        self.rejects("rejection code differs")

    def test_wrong_cp_units_verdict_is_rejected(self):
        self.entry("MET-CP-211-V2")["admission"]["verdict"] = "CORRECT_AS_PREPARED"
        self.rejects("units verdict differs")

    def test_wrong_326_routing_is_rejected(self):
        self.entry("MET-CP-211-V2")["admission"]["routing_326"] = "CONVERT"
        self.rejects("#326 routing differs")

    def test_unlisted_admission_decision_is_rejected(self):
        self.entry("MET-CP-211-V2")["admission"]["admission_decision"] = "docs/reference-inventory-v1.json"
        self.rejects("admission_decision is not a listed artifact")

    def test_missing_cp_admission_is_rejected(self):
        del self.entry("MET-CP-211-V2")["admission"]
        self.rejects("missing #346 admission")

    def test_unknown_consumer_family_is_rejected(self):
        for container in (self.entry("ICON-FLUX-233"),
                          next(f for f in self.inventory_copy["families"] if f["id"] == "ICON-FLUX-233")):
            container["flexpart_consumer_families"] = ["MET-NOPE-000"]
        self.rejects("unknown consumer family")

    def test_consumer_family_without_11_2_evidence_is_rejected(self):
        for container in (self.entry("ICON-FLUX-233"),
                          next(f for f in self.inventory_copy["families"] if f["id"] == "ICON-FLUX-233")):
            container["flexpart_consumer_families"] = ["MET-SYNTH-ANALYTICAL"]
        self.rejects("has no 11.2 evidence")

    def test_provider_family_without_review_is_rejected(self):
        decisions = self.index_copy["provider_review"]["decisions"]
        self.index_copy["provider_review"]["decisions"] = [d for d in decisions if d["family"] != "ICON-W-234"]
        self.rejects("lacks its 321-D review")

    def test_identical_state_with_changed_hash_is_rejected(self):
        self.anchor("ICON-VERT-231", "TEXT_IDENTICAL")["sha256_11_2"] = "f" * 64
        self.rejects("contradicts the block hashes")

    def test_relabelled_semantic_change_is_rejected(self):
        self.anchor("ICON-W-234", "SEMANTIC_CHANGE")["state"] = "TEXT_IDENTICAL"
        self.rejects("contradicts the block hashes")

    def test_change_without_disposition_is_rejected(self):
        self.anchor("IFS-OPEN-238", "SEMANTIC_CHANGE")["disposition"] = " "
        self.rejects("without disposition")

    def test_located_non_locatable_citation_is_rejected(self):
        anchor = self.anchor("ICON-PIFC-242", "NOT_LOCATABLE")
        anchor["lines_11_2"] = [1, 1]
        self.rejects("non-locatable citation")

    def test_unknown_anchor_state_is_rejected(self):
        self.anchor("ICON-FLUX-233", "MOVED_TEXT_IDENTICAL")["state"] = "PROBABLY_FINE"
        self.rejects("unknown anchor state")

    def test_predecessor_as_evidence_is_rejected(self):
        self.decision("ICON-FLUXPT-244")["flexpart_side_evidence"] = ["MET-SFLUX-120"]
        self.rejects("not a regenerated 11.2 family")

    def test_reopened_decision_without_owner_is_rejected(self):
        self.decision("ICON-CDO-302")["verdict"] = "REOPENED"
        self.rejects("without owner")

    def test_fail_closed_route_with_foreign_owner_is_rejected(self):
        self.index_copy["campaign_handoff"]["fail_closed_routes"][0]["owner"] = "#999"
        self.rejects("owner is not an inventory blocker")

    @unittest.skipUnless(flexpart_checkout(), "no FLEXPART checkout with both pinned commits")
    def test_source_anchors_match_the_pinned_commits(self):
        checkout = flexpart_checkout()
        summary = lock.check_index(self.index_copy, self.inventory_copy, checkout)
        self.assertEqual(summary["anchors_source_verified"], summary["anchors"])
        anchor = self.anchor("ICON-PRECIP-232", "RULE_PRESERVED")
        anchor["lines_11_2"] = [anchor["lines_11_2"][0] + 1, anchor["lines_11_2"][1] + 1]
        with self.assertRaisesRegex(lock.IndexError_, "11.2 block hash differs"):
            lock.check_index(self.index_copy, self.inventory_copy, checkout)


if __name__ == "__main__":
    unittest.main()
