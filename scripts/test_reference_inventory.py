"""Inventory lock and coverage controls for the 11.2 migration (#319)."""

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import reference_inventory as ri  # noqa: E402

LEGACY = "c70586c2b7f5258850705325881c61f557ea9bd8"
TARGET = "d511c8cf8877a7fd1e57c48308706d0930687a62"


def family(fid, classification="REGENERATE", artifacts=("fixtures/a/oracle-v1.json",),
           consumers=(("scripts/consume.py", "active"),), owner=321, flexpart="11.1", **extra):
    entry = {
        "id": fid, "title": fid, "kind": "direct_routine_oracle", "origin_issues": [71],
        "classification": classification, "rationale": "test", "artifacts": list(artifacts),
        "producers": [], "reference": {"flexpart": flexpart}, "original_execution": "probe",
        "inputs": [], "external_prerequisites": [],
        "consumers": [{"path": p, "role": r} for p, r in consumers],
        "comparison_policy": "exact", "migration_owner": owner,
        "obligations": ["regenerate"] if owner else [], "depends_on": [], "blockers": [],
    }
    entry.update(extra)
    return entry


class ReferenceInventoryRepositoryTest(unittest.TestCase):
    def test_committed_inventory_matches_repository(self):
        result = ri.check(ri.ROOT)
        self.assertEqual(result["status"], "PASS")
        self.assertGreater(result["families"], 0)


class ReferenceInventoryControlsTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(["git", "config", "core.autocrlf", "false"], cwd=self.root, check=True)
        for name in ("flexpart-11.1.json", "flexpart-11.2.json", "flexpart-selection.json"):
            self.write(f"reference/{name}", (ri.ROOT / "reference" / name).read_text(encoding="utf-8"))
        self.write("fixtures/a/oracle-v1.json", '{"value": 1}\n')
        self.write("fixtures/a/synthetic-v1.json", '{"value": 2}\n')
        self.write("docs/research/old-report.md", "# old\n")
        self.write("scripts/consume.py", 'PATH = "fixtures/a/oracle-v1.json"\n')
        self.write("tests/analytic.rs", 'const F: &str = "fixtures/a/synthetic-v1.json";\n')
        self.document = {
            "schema": dict(ri.SCHEMA),
            "scan": {"base_commit": "0" * 40},
            "families": [
                family("FAM-ORACLE"),
                family("FAM-ANALYTIC", "ANALYTICAL_UNCHANGED", ["fixtures/a/synthetic-v1.json"],
                       [("tests/analytic.rs", "active")], owner=326, flexpart="none", kind="analytical"),
                family("FAM-HISTORY", "HISTORICAL_ONLY", ["docs/research/old-report.md"], [], owner=None),
            ],
            "infrastructure": [{
                "id": "REF-PINS", "paths": ["reference/"], "owner_issue": 327,
                "revision_bound": True, "reason": "identity registry"}],
            "work_packages": [
                {"id": "321-A", "ticket": 321, "split": "ticket", "title": "t", "proof": "p",
                 "families": ["FAM-ORACLE"]},
                {"id": "326-A", "ticket": 326, "split": "ticket", "title": "t", "proof": "p",
                 "families": ["FAM-ANALYTIC"]}],
        }
        self.save()

    # -- helpers -------------------------------------------------------------
    def write(self, relative, content, *, stage=True):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8", newline="\n")
        if stage:
            subprocess.run(["git", "add", relative], cwd=self.root, check=True)

    def remove(self, relative):
        subprocess.run(["git", "rm", "-q", "-f", relative], cwd=self.root, check=True)

    def save(self, document=None, *, refresh_receipt=True):
        document = self.document if document is None else document
        if refresh_receipt:
            document["scan"].update(ri.scope_receipt(ri.tracked_index(self.root)))
        self.write(ri.INVENTORY, json.dumps(document, indent=2))
        self.write(ri.OVERVIEW, "# Overview\n\n" + ri.render_block(document) + "\n")

    def mutate(self, change):
        change(self.document)
        self.save()

    def fam(self, document, fid):
        return next(f for f in document["families"] if f["id"] == fid)

    def check(self, **kwargs):
        return ri.check(self.root, **kwargs)

    def assert_fails(self, fragment, **kwargs):
        with self.assertRaises(ri.InventoryError) as context:
            self.check(**kwargs)
        self.assertIn(fragment, str(context.exception))

    # -- positive control ----------------------------------------------------
    def test_complete_inventory_passes(self):
        result = self.check()
        self.assertEqual(result["status"], "PASS")
        self.assertEqual(result["scope_files"], 6)

    # -- missing artifacts / unclassified items --------------------------------
    def test_missing_reference_artifact_fails(self):
        self.remove("fixtures/a/oracle-v1.json")
        self.save()
        self.assert_fails("missing reference artifact fixtures/a/oracle-v1.json")

    def test_unclassified_artifact_fails(self):
        self.write("fixtures/a/new-oracle-v2.json", "{}\n")
        self.save()
        self.assert_fails("unclassified reference artifacts: ['fixtures/a/new-oracle-v2.json']")

    def test_unclassified_direct_probe_fails(self):
        self.write("scripts/interpolation/new_probe.f90", "program p\nend program p\n")
        self.save()
        self.assert_fails("unclassified reference artifacts: ['scripts/interpolation/new_probe.f90']")

    def test_blocked_is_the_only_artifact_free_class(self):
        self.mutate(lambda d: self.fam(d, "FAM-ANALYTIC").update(artifacts=[]))
        self.assert_fails("only BLOCKED families may lack artifacts")

    # -- consumers -----------------------------------------------------------
    def test_omitted_consumer_fails(self):
        self.mutate(lambda d: self.fam(d, "FAM-ORACLE").update(
            consumers=[], no_active_consumer_reason="none"))
        self.assert_fails("FAM-ORACLE: undeclared consumer scripts/consume.py")

    def test_new_undeclared_consumer_fails(self):
        self.write("tests/new_gate.rs", 'include_str!("../fixtures/a/oracle-v1.json");\n')
        self.save()
        self.assert_fails("FAM-ORACLE: undeclared consumer tests/new_gate.rs")

    def test_declared_consumer_that_stopped_consuming_fails(self):
        self.write("scripts/consume.py", "PATH = None\n")
        self.save()
        self.assert_fails("declared consumer scripts/consume.py does not reference the family")

    def test_missing_consumer_file_fails(self):
        self.mutate(lambda d: self.fam(d, "FAM-ORACLE")["consumers"].append(
            {"path": "tests/absent.rs", "role": "active"}))
        self.assert_fails("missing consumer tests/absent.rs")

    def test_active_family_without_active_consumer_fails(self):
        self.write("scripts/consume.py", "PATH = None\n")
        self.mutate(lambda d: self.fam(d, "FAM-ORACLE").update(consumers=[]))
        self.assert_fails("FAM-ORACLE: active family without an active consumer")

    def test_undeclared_legacy_revision_binding_fails(self):
        self.write("src/constant.rs", f'pub const REVISION: &str = "{LEGACY}";\n')
        self.save()
        self.assert_fails("undeclared legacy revision binding in src/constant.rs")

    def test_revision_constant_consumer_must_bind_a_legacy_revision(self):
        self.write("src/constant.rs", f'pub const REVISION: &str = "{LEGACY}";\n')
        self.mutate(lambda d: self.fam(d, "FAM-ORACLE")["consumers"].append(
            {"path": "src/constant.rs", "role": "active", "via": "revision_constant"}))
        self.assertEqual(self.check()["status"], "PASS")
        self.write("src/constant.rs", 'pub const REVISION: &str = "rebound";\n')
        self.save()
        self.assert_fails("src/constant.rs no longer binds a registered legacy revision")

    # -- duplicate ownership ---------------------------------------------------
    def test_artifact_claimed_twice_fails(self):
        self.mutate(lambda d: self.fam(d, "FAM-ANALYTIC")["artifacts"].append("fixtures/a/oracle-v1.json"))
        self.assert_fails("duplicate ownership of fixtures/a/oracle-v1.json")

    def test_directory_overlapping_file_claim_fails(self):
        self.mutate(lambda d: d["infrastructure"][0]["paths"].append("fixtures/a/"))
        self.assert_fails("duplicate ownership of fixtures/a/")

    def test_duplicate_family_id_fails(self):
        self.mutate(lambda d: d["families"].append(copy.deepcopy(d["families"][0])))
        self.assert_fails("duplicate family id FAM-ORACLE")

    def test_family_in_two_work_packages_fails(self):
        def change(document):
            document["work_packages"].append({
                "id": "321-B", "ticket": 321, "split": "ticket", "title": "t", "proof": "p",
                "families": ["FAM-ORACLE"]})
        self.mutate(change)
        self.assert_fails("duplicate ownership: FAM-ORACLE in 321-A and 321-B")

    def test_package_ticket_must_match_owner(self):
        self.mutate(lambda d: self.fam(d, "FAM-ORACLE").update(migration_owner=322))
        self.assert_fails("family FAM-ORACLE is owned by #322, not #321")

    def test_active_family_outside_work_packages_fails(self):
        self.mutate(lambda d: d["work_packages"].pop(0))
        self.assert_fails("FAM-ORACLE: active family is not in any work package")

    def test_owner_outside_migration_tickets_fails(self):
        self.mutate(lambda d: self.fam(d, "FAM-ORACLE").update(migration_owner=316))
        self.assert_fails("migration owner must be one of")

    # -- reference identity -------------------------------------------------------
    def test_unregistered_reference_version_fails(self):
        self.mutate(lambda d: self.fam(d, "FAM-ORACLE")["reference"].update(flexpart="11.3"))
        self.assert_fails("unregistered FLEXPART reference '11.3'")

    def test_swapped_reference_commit_fails(self):
        self.mutate(lambda d: self.fam(d, "FAM-ORACLE")["reference"].update(commit=TARGET))
        self.assert_fails("reference commit differs from the 11.1 pin")

    def test_relabelled_target_reference_without_receipt_fails(self):
        self.mutate(lambda d: self.fam(d, "FAM-ORACLE")["reference"].update(flexpart="11.2"))
        self.assert_fails("target reference 11.2 requires a #53 run-manifest receipt")

    def test_target_receipt_with_wrong_revision_fails(self):
        manifest = {"schema": {"id": "flexpart-gpu.run-manifest", "version": 1},
                    "oracle": {"pinned_commit": LEGACY},
                    "executions": [{"role": "oracle", "oracle_revision": LEGACY}]}
        self.write("runs/manifest.json", json.dumps(manifest))
        self.mutate(lambda d: self.fam(d, "FAM-ORACLE")["reference"].update(
            flexpart="11.2", receipt="runs/manifest.json"))
        self.assert_fails("invalid target receipt")

    def test_target_receipt_with_target_revision_passes(self):
        manifest = {"schema": {"id": "flexpart-gpu.run-manifest", "version": 1},
                    "oracle": {"pinned_commit": TARGET},
                    "executions": [{"role": "oracle", "oracle_revision": TARGET}]}
        self.write("runs/manifest.json", json.dumps(manifest))
        self.mutate(lambda d: self.fam(d, "FAM-ORACLE")["reference"].update(
            flexpart="11.2", receipt="runs/manifest.json"))
        self.assertEqual(self.check()["status"], "PASS")

    def test_missing_reference_pin_fails(self):
        self.remove("reference/flexpart-11.2.json")
        self.save()
        with self.assertRaises(ri.ReferenceSelectionError):
            self.check()

    def test_regenerate_requires_the_replaced_reference(self):
        self.mutate(lambda d: self.fam(d, "FAM-ORACLE")["reference"].update(flexpart="none"))
        self.assert_fails("REGENERATE requires the FLEXPART reference it replaces")

    def test_independent_family_requires_consumer_families(self):
        self.mutate(lambda d: self.fam(d, "FAM-ANALYTIC").update(
            classification="INDEPENDENT_REFERENCE_UNCHANGED", kind="independent_provider",
            reference={"flexpart": "none", "independent": ["reference/flexpart-selection.json"]}))
        self.assert_fails("flexpart_consumer_families required")

    # -- published 11.2 successors (#322) ---------------------------------------
    def add_successor(self, **overrides):
        manifest = {"schema": {"id": "flexpart-gpu.run-manifest", "version": 1},
                    "oracle": {"pinned_commit": TARGET},
                    "executions": [{"role": "oracle", "oracle_revision": TARGET}]}
        self.write("runs/manifest.json", json.dumps(manifest))
        self.write("fixtures/a/oracle-v2.json", '{"value": 1}\n')
        self.write("scripts/consume_v2.py", 'PATH = "fixtures/a/oracle-v2.json"\n')
        successor = family("FAM-ORACLE-V2", "REGENERATED", ["fixtures/a/oracle-v2.json"],
                           [("scripts/consume_v2.py", "active")], flexpart="11.2",
                           supersedes=["FAM-ORACLE"])
        successor["reference"]["receipt"] = "runs/manifest.json"
        successor.update(overrides)

        def change(document):
            document["families"].append(successor)
            self.fam(document, "FAM-ORACLE")["successor_note"] = "Superseded by FAM-ORACLE-V2."
            document["work_packages"][0]["families"].append("FAM-ORACLE-V2")
        self.mutate(change)

    def test_regenerated_successor_passes(self):
        self.add_successor()
        self.assertEqual(self.check()["status"], "PASS")

    def test_regenerated_successor_must_list_predecessors(self):
        for supersedes in (None, [], ["FAM-ORACLE", "FAM-ORACLE"]):
            with self.subTest(supersedes=supersedes):
                self.setUp()
                self.add_successor(supersedes=supersedes)
                self.assert_fails("REGENERATED must list the families it supersedes")

    def test_regenerated_successor_must_carry_the_target_reference(self):
        self.add_successor(reference={"flexpart": "11.1"})
        self.assert_fails("REGENERATED must carry the target reference")

    def test_regenerated_successor_needs_a_target_receipt(self):
        self.add_successor(reference={"flexpart": "11.2"})
        self.assert_fails("target reference 11.2 requires a #53 run-manifest receipt")

    def test_superseded_family_must_be_an_active_family_of_the_same_owner(self):
        self.add_successor(supersedes=["FAM-HISTORY"])
        self.mutate(lambda d: self.fam(d, "FAM-HISTORY").update(successor_note="FAM-ORACLE-V2"))
        self.assert_fails("predecessor FAM-HISTORY is not an active family of the same owner")

    def test_predecessor_must_name_its_successor(self):
        self.add_successor()
        self.mutate(lambda d: self.fam(d, "FAM-ORACLE").pop("successor_note"))
        self.assert_fails("predecessor FAM-ORACLE must name its successor")

    def test_unknown_superseded_family_fails(self):
        self.add_successor(supersedes=["FAM-MISSING"])
        self.assert_fails("unknown superseded family 'FAM-MISSING'")

    def test_only_regenerated_families_supersede(self):
        self.mutate(lambda d: self.fam(d, "FAM-ORACLE").update(supersedes=["FAM-ANALYTIC"]))
        self.assert_fails("only REGENERATED families supersede another family")

    # -- historical evidence cannot be promoted ---------------------------------------
    def test_historical_family_with_active_consumer_fails(self):
        self.write("scripts/replay.py", 'REPORT = "docs/research/old-report.md"\n')
        self.mutate(lambda d: self.fam(d, "FAM-HISTORY")["consumers"].append(
            {"path": "scripts/replay.py", "role": "active"}))
        self.assert_fails("historical family has active consumers ['scripts/replay.py']")

    def test_historical_family_with_owner_fails(self):
        self.mutate(lambda d: self.fam(d, "FAM-HISTORY").update(migration_owner=325))
        self.assert_fails("historical families have no migration owner")

    def test_relabelling_historical_evidence_as_target_fails(self):
        def change(document):
            history = self.fam(document, "FAM-HISTORY")
            history.update(classification="REGENERATE", migration_owner=325,
                           obligations=["x"], no_active_consumer_reason="relabel")
            history["reference"]["flexpart"] = "11.2"
            document["work_packages"].append({
                "id": "325-A", "ticket": 325, "split": "ticket", "title": "t", "proof": "p",
                "families": ["FAM-HISTORY"]})
        self.mutate(change)
        self.assert_fails("target reference 11.2 requires a #53 run-manifest receipt")

    # -- stale inventory basis ---------------------------------------------------
    def test_changed_artifact_makes_receipt_stale(self):
        self.write("fixtures/a/oracle-v1.json", '{"value": 3}\n')
        self.assert_fails("stale scan receipt")

    def test_added_scope_file_makes_receipt_stale(self):
        self.write("fixtures/a/new-oracle-v2.json", "{}\n")
        self.assert_fails("stale scan receipt")
        self.assert_fails("unclassified reference artifacts", check_receipt=False)

    def test_out_of_scope_change_keeps_receipt(self):
        self.write("scripts/consume.py", 'PATH = "fixtures/a/oracle-v1.json"  # edited\n')
        self.assertEqual(self.check()["status"], "PASS")

    def test_invalid_base_commit_fails(self):
        self.mutate(lambda d: d["scan"].update(base_commit="main"))
        self.assert_fails("scan base_commit must be a full commit id")

    def test_stale_generated_overview_fails(self):
        self.save()
        self.write(ri.OVERVIEW, "# Overview\n")
        self.assert_fails("generated block is stale")


if __name__ == "__main__":
    unittest.main()
