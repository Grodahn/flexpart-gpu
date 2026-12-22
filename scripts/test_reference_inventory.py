"""Inventory lock and coverage controls for the 11.2 migration (#319)."""

import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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

    def assert_synthetic_family_fails(self, change, fragment):
        """Check the real tree against a changed MET-SYNTH-ANALYTICAL entry (#387)."""
        document = ri.load_inventory(ri.ROOT)
        change(next(f for f in document["families"] if f["id"] == "MET-SYNTH-ANALYTICAL"))
        with mock.patch.object(ri, "load_inventory", return_value=document):
            with self.assertRaises(ri.InventoryError) as context:
                ri.check(ri.ROOT)
        self.assertIn(fragment, str(context.exception))

    def test_removing_an_indirect_synthetic_consumer_fails(self):
        for path in ("scripts/write_oracle_run_manifest.py", "src/bin/bench-canonical.rs",
                     "scripts/benchmark_early.py", "scripts/test_benchmark_early.py"):
            entry = {"path": path, "role": "active", "via": "indirect"}
            with self.subTest(path=path):
                self.assert_synthetic_family_fails(
                    lambda family, entry=entry: family["consumers"].remove(entry),
                    f"MET-SYNTH-ANALYTICAL: undeclared consumer {path}")

    def test_name_only_match_is_not_a_synthetic_consumer(self):
        self.assert_synthetic_family_fails(
            lambda family: family["consumers"].append(
                {"path": "tests/horizontal_interpolation.rs", "role": "active"}),
            "declared consumer tests/horizontal_interpolation.rs does not reference the family")


class ReferenceInventoryControlsTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(["git", "config", "core.autocrlf", "false"], cwd=self.root, check=True)
        for name in ("flexpart-11.1.json", "flexpart-11.2.json", "flexpart-selection.json",
                     "environments/resolute-eccodes-2.34.1.json"):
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
        self.assertEqual(result["scope_files"], 7)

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

    # -- indirect bindings (#387) ----------------------------------------------
    SEGMENTS = '"fixtures" / "a" / "synthetic-v1.json"'

    def add_indirect_consumers(self):
        """One reader joins path segments, one reads the path from a manifest field."""
        self.write("scripts/segments.py", f"FIXTURE = ROOT / {self.SEGMENTS}\n")
        self.write("scripts/manifest_reader.py", 'column = root / manifest["snapshot"]\n')
        self.write("runs/manifest.json", '{"input": {"snapshot": "fixtures/a/synthetic-v1.json"}}\n')
        # A second file ending in the same name keeps the bare leaf from being a path token.
        self.write("fixtures/a/eta-synthetic-v1.json", '{"value": 4}\n')

        def change(document):
            analytic = self.fam(document, "FAM-ANALYTIC")
            analytic["artifacts"].append("fixtures/a/eta-synthetic-v1.json")
            analytic["consumers"] += [
                {"path": "scripts/segments.py", "role": "active", "via": "indirect"},
                {"path": "scripts/manifest_reader.py", "role": "active", "via": "indirect"}]
            analytic["indirect_bindings"] = [
                {"token": self.SEGMENTS, "artifact": "fixtures/a/synthetic-v1.json"},
                {"token": 'root / manifest["snapshot"]', "artifact": "fixtures/a/synthetic-v1.json",
                 "manifest": "runs/manifest.json", "pointer": "/input/snapshot"}]
        self.mutate(change)

    def mutate_binding(self, position, **changes):
        self.mutate(lambda d: self.fam(d, "FAM-ANALYTIC")["indirect_bindings"][position].update(changes))

    def test_declared_indirect_consumers_pass(self):
        self.add_indirect_consumers()
        self.assertEqual(self.check()["status"], "PASS")

    def test_omitted_indirect_consumer_fails(self):
        self.add_indirect_consumers()
        consumers = self.fam(self.document, "FAM-ANALYTIC")["consumers"]
        for entry in list(consumers[1:]):
            with self.subTest(path=entry["path"]):
                consumers.remove(entry)
                self.save()
                self.assert_fails(f"FAM-ANALYTIC: undeclared consumer {entry['path']}")
                consumers.append(entry)

    def test_new_undeclared_indirect_consumer_fails(self):
        self.add_indirect_consumers()
        self.write("scripts/other.py", 'other = root / manifest["snapshot"]\n')
        self.save()
        self.assert_fails("FAM-ANALYTIC: undeclared consumer scripts/other.py")

    def test_indirect_consumer_that_stopped_consuming_fails(self):
        self.add_indirect_consumers()
        self.write("scripts/segments.py", "FIXTURE = None\n")
        self.save()
        self.assert_fails("consumer scripts/segments.py matches no declared indirect binding")

    def test_indirect_consumer_without_a_binding_fails(self):
        self.add_indirect_consumers()
        self.mutate(lambda d: self.fam(d, "FAM-ANALYTIC").pop("indirect_bindings"))
        self.assert_fails("consumer scripts/segments.py matches no declared indirect binding")

    def test_indirect_consumer_declared_as_path_fails(self):
        self.add_indirect_consumers()
        self.mutate(lambda d: self.fam(d, "FAM-ANALYTIC")["consumers"][1].pop("via"))
        self.assert_fails("declared consumer scripts/segments.py does not reference the family")

    def test_indirect_binding_without_a_reader_fails(self):
        self.add_indirect_consumers()
        self.write("scripts/segments.py", "FIXTURE = None\n")
        self.mutate(lambda d: self.fam(d, "FAM-ANALYTIC")["consumers"].pop(1))
        self.assert_fails("indirect bindings without a declared consumer")

    def test_indirect_manifest_naming_another_artifact_fails(self):
        self.add_indirect_consumers()
        self.write("runs/manifest.json", '{"input": {"snapshot": "fixtures/a/oracle-v1.json"}}\n')
        self.save()
        self.assert_fails("names 'fixtures/a/oracle-v1.json', not fixtures/a/synthetic-v1.json")

    def test_unresolvable_indirect_manifest_fails(self):
        self.add_indirect_consumers()
        self.mutate_binding(1, pointer="/absent/snapshot")
        self.assert_fails("cannot resolve runs/manifest.json/absent/snapshot")
        self.mutate_binding(1, manifest="runs/absent.json")
        self.assert_fails("missing indirect manifest runs/absent.json")

    def test_indirect_binding_must_identify_a_family_artifact(self):
        self.add_indirect_consumers()
        self.mutate_binding(0, artifact="fixtures/a/oracle-v1.json")
        self.assert_fails("indirect binding outside the family: fixtures/a/oracle-v1.json")
        self.mutate_binding(0, artifact="fixtures/a/synthetic-v1.json", token='"synthetic-case"')
        self.assert_fails('indirect token "synthetic-case" does not spell fixtures/a/synthetic-v1.json')
        self.mutate_binding(0, token=self.SEGMENTS)
        self.mutate_binding(1, token="synthetic-case")
        self.assert_fails("indirect token synthetic-case does not read /input/snapshot")

    def test_shared_case_name_is_not_a_consumer(self):
        self.write("tests/unrelated.rs", 'let case_id = "synthetic";\n')
        self.save()
        self.assertEqual(self.check()["status"], "PASS")
        self.mutate(lambda d: self.fam(d, "FAM-ANALYTIC")["consumers"].append(
            {"path": "tests/unrelated.rs", "role": "active"}))
        self.assert_fails("declared consumer tests/unrelated.rs does not reference the family")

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

    # -- REGENERATED successors and the #326 handoff ----------------------------
    def add_successor(self, planned=(("scripts/consume.py", "rebind_artifact"),), **extra):
        manifest = {"schema": {"id": "flexpart-gpu.run-manifest", "version": 1},
                    "oracle": {"pinned_commit": TARGET},
                    "executions": [{"role": "oracle", "oracle_revision": TARGET}]}
        self.write("runs/manifest.json", json.dumps(manifest))
        self.write("fixtures/a/oracle-v2.json", '{"value": 1}\n')
        successor = family(
            "FAM-ORACLE-V2", "REGENERATED", ["fixtures/a/oracle-v2.json"], [], flexpart="11.2",
            no_active_consumer_reason="adoption pending", successor_of="FAM-ORACLE",
            planned_consumers=[{"path": path, "action": action} for path, action in planned])
        successor["reference"]["receipt"] = "runs/manifest.json"
        successor.update(extra)
        self.document["families"].append(successor)
        self.document["work_packages"][0]["families"].append("FAM-ORACLE-V2")
        self.save()

    def test_successor_with_complete_handoff_passes(self):
        self.add_successor()
        self.assertEqual(self.check()["classifications"]["REGENERATED"], 1)

    def test_successor_leaving_a_consumer_unplanned_fails(self):
        self.add_successor(planned=())
        self.assert_fails("successors leave consumers unplanned: ['scripts/consume.py']")

    def test_successor_planning_a_non_consumer_fails(self):
        self.add_successor(planned=(("scripts/consume.py", "rebind_artifact"),
                                    ("tests/analytic.rs", "rebind_artifact")))
        self.assert_fails("tests/analytic.rs is not an active consumer of FAM-ORACLE")

    def test_successor_without_target_receipt_fails(self):
        self.add_successor()
        self.mutate(lambda d: self.fam(d, "FAM-ORACLE-V2")["reference"].pop("receipt"))
        self.assert_fails("target reference 11.2 requires a #53 run-manifest receipt")

    def test_successor_keeping_the_legacy_reference_fails(self):
        self.add_successor()
        self.mutate(lambda d: self.fam(d, "FAM-ORACLE-V2").update(reference={"flexpart": "11.1"}))
        self.assert_fails("successor must change the FLEXPART reference of FAM-ORACLE")

    def test_successor_of_historical_evidence_fails(self):
        self.add_successor(planned=(), successor_of="FAM-HISTORY")
        self.assert_fails("predecessor FAM-HISTORY is HISTORICAL_ONLY")

    def test_handoff_fields_outside_regenerated_fail(self):
        self.mutate(lambda d: self.fam(d, "FAM-ORACLE").update(successor_of="FAM-ANALYTIC"))
        self.assert_fails("only REGENERATED families name a predecessor or planned consumers")

    def test_rebuild_plan_for_an_output_reader_fails(self):
        self.add_successor(planned=(("scripts/consume.py", "rebuild_on_target"),))
        self.assert_fails("scripts/consume.py reads regenerated outputs of FAM-ORACLE")

    def test_rebuild_plan_for_a_driver_only_consumer_passes(self):
        self.write("scripts/drivers/oracle_driver.f90", "program p\nend program p\n")
        self.write("scripts/build.sh", "gfortran scripts/drivers/oracle_driver.f90\n")
        self.mutate(lambda d: self.fam(d, "FAM-ORACLE").update(
            artifacts=["fixtures/a/oracle-v1.json", "scripts/drivers/oracle_driver.f90"],
            consumers=[{"path": "scripts/consume.py", "role": "active"},
                       {"path": "scripts/build.sh", "role": "active"}]))
        self.add_successor(planned=(("scripts/consume.py", "rebind_artifact"),
                                    ("scripts/build.sh", "rebuild_on_target")))
        self.assertEqual(self.check()["status"], "PASS")

    def test_revision_constant_must_be_planned_as_rebinding_it(self):
        self.write("src/pin.rs", f'const PIN: &str = "{LEGACY}";\n')
        self.mutate(lambda d: self.fam(d, "FAM-ORACLE")["consumers"].append(
            {"path": "src/pin.rs", "role": "active", "via": "revision_constant"}))
        self.add_successor(planned=(("scripts/consume.py", "rebind_artifact"),
                                    ("src/pin.rs", "rebind_artifact")))
        self.assert_fails("src/pin.rs binds by revision_constant")

    def test_stale_generated_overview_fails(self):
        self.save()
        self.write(ri.OVERVIEW, "# Overview\n")
        self.assert_fails("generated block is stale")


if __name__ == "__main__":
    unittest.main()
