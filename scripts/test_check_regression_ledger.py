"""Negative controls for campaign ledger coverage and identity admission."""
import copy
import json
import tempfile
import unittest
from pathlib import Path

import check_regression_ledger as ledger


class RegressionLedgerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.directory = self.root / "docs/regression-326"
        self.directory.mkdir(parents=True)
        evidence = self.root / "evidence.json"
        evidence.write_text("{}")
        self.artifact = {"path": "evidence.json", "sha256": ledger.digest(evidence)}
        self.family = {"id": "ANALYTICAL", "classification": "ANALYTICAL_UNCHANGED",
                       "reference": {"flexpart": "none"}, "artifacts": ["evidence.json"],
                       "consumers": [{"path": "test.rs", "role": "active"}]}
        self.write(self.root / "docs/reference-inventory-v1.json", {"families": [self.family]})
        self.obligation = {"family": "ANALYTICAL", "consumer": "test.rs", "check": "budget",
                           "level": "analytical", "policy": "exact budget"}
        self.plan = {"schema": ledger.PLAN_SCHEMA, "campaign": 326, "issue": 344,
                     "obligations": [self.obligation]}
        self.write(self.directory / "plan-344.json", self.plan)
        self.summary = self.directory / "run-summary.json"
        self.write(self.summary, {"campaign": 326, "issue": 344, "schema_version": 1,
                                  "runs": {"test": {"command": "cargo test", "exit_code": 0, "candidate_revision": "a"*40}}})
        self.row = {**self.obligation, "candidate_revision": "a" * 40, "verdict": "PASS", "run_ids": ["test"],
                    "original": {"version": "none", "revision": None, "receipt": None,
                                 "artifacts": [self.artifact]},
                    "metrics": {"residual": 0}, "evidence": [self.artifact],
                    "reproduce": "cargo test", "triage": None}
        self.result = {"schema": ledger.SCHEMA, "campaign": 326, "issue": 344,
                       "plan_sha256": ledger.digest(self.directory / "plan-344.json"), "candidate_revisions": ["a" * 40],
                       "run_summary": {"path": self.summary.relative_to(self.root).as_posix(),
                                       "sha256": ledger.digest(self.summary)},
                       "rows": [self.row]}
        self.store_result()

    @staticmethod
    def write(path, data):
        path.write_text(json.dumps(data))

    def store_result(self):
        self.write(self.directory / "result-344.json", self.result)

    def test_complete_plan_and_campaign(self):
        self.assertEqual(ledger.check(self.root)["scientific_status"], "PASS")
        self.assertEqual(ledger.check(self.root, package=344)["coverage"], "PASS")

    def fails(self, message):
        self.store_result()
        with self.assertRaisesRegex(ValueError, message):
            ledger.check(self.root, package=344)

    def test_mixed_candidate_rejected(self):
        self.row['candidate_revision'] = 'b' * 40
        self.fails('mixes undeclared candidate')

    def test_failed_execution_cannot_pass(self):
        self.write(self.summary, {"campaign": 326, "issue": 344, "schema_version": 1,
                                  "runs": {"test": {"command": "cargo test", "exit_code": 1, "candidate_revision": "a"*40}}})
        self.result["run_summary"]["sha256"] = ledger.digest(self.summary)
        self.fails("refers to failed execution")

    def test_committed_physics_package(self):
        self.assertEqual(ledger.check(package=344)["coverage"], "PASS")

    def test_committed_target_cannot_use_historical_or_wrong_revision(self):
        actual = ledger.read(ledger.ROOT / "docs/regression-326/result-344.json")
        inventory = ledger.read(ledger.ROOT / "docs/reference-inventory-v1.json")
        row = next(r for r in actual["rows"] if r["family"] == "PHYS-SETTLING-035-V2")
        family = next(f for f in inventory["families"] if f["id"] == row["family"])
        for patch, reason in (({"version": "11.1"}, "wrong original version"),
                              ({"revision": "0"*40}, "wrong original revision")):
            original = {**row["original"], **patch}
            with self.subTest(patch=patch), self.assertRaisesRegex(ValueError, reason):
                ledger.validate_reference(ledger.ROOT, family, original, "PASS")


    def test_committed_m1_package(self):
        self.assertEqual(ledger.check(package=373)["coverage"], "PASS")

    def test_committed_m1_input_mismatch_and_device_rows_cannot_be_relabelled(self):
        """#373 keeps the #325 INPUT_MISMATCH nonpassing and the reused hardware rows attributable."""
        actual = ledger.read(ledger.ROOT / "docs/regression-326/result-373.json")
        plan = {ledger.obligation_key(c): c for c in
                ledger.read(ledger.ROOT / "docs/regression-326/plan-373.json")["obligations"]}
        inventory = ledger.read(ledger.ROOT / "docs/reference-inventory-v1.json")
        families = {f["id"]: f for f in inventory["families"]}
        runs = ledger.read(ledger.ROOT / actual["run_summary"]["path"])["runs"]
        verdict = next(r for r in actual["rows"] if r["check"] == "input-equivalence-verdict")
        self.assertEqual((verdict["verdict"], verdict["metrics"]["verdict"]), ("FAIL", "INPUT_MISMATCH"))
        relabelled = {**verdict, "verdict": "PASS"}
        with self.assertRaisesRegex(ValueError, "open triage"):
            ledger.validate_row(ledger.ROOT, relabelled, plan[ledger.obligation_key(verdict)],
                                families[verdict["family"]], runs)
        device = next(r for r in actual["rows"] if r["check"] == "initializer-11.2-replay")
        stripped = {k: v for k, v in device.items() if k != "adapter"}
        with self.assertRaisesRegex(ValueError, "device execution provenance"):
            ledger.validate_row(ledger.ROOT, stripped, plan[ledger.obligation_key(device)],
                                families[device["family"]], runs)
        software = {**device, "adapter": {**device["adapter"], "adapter_class": "software_wgsl"}}
        with self.assertRaisesRegex(ValueError, "hardware execution required"):
            ledger.validate_row(ledger.ROOT, software, plan[ledger.obligation_key(device)],
                                families[device["family"]], runs)

    def test_missing_result_rejected(self):
        self.result["rows"] = []
        self.fails("missing results")

    def test_duplicate_result_rejected(self):
        self.result["rows"].append(copy.deepcopy(self.row))
        self.fails("duplicate result")

    def test_wrong_version_rejected(self):
        self.row["original"]["version"] = "11.1"
        self.fails("wrong original version")

    def test_stale_evidence_rejected(self):
        self.row["evidence"] = [{"path": "evidence.json", "sha256": "0"*64}]
        self.fails("changed evidence")

    def test_missing_plan_consumer_rejected(self):
        self.family["consumers"].append({"path": "other.rs", "role": "active"})
        self.write(self.root / "docs/reference-inventory-v1.json", {"families": [self.family]})
        self.fails("misses inventory consumers")

    def test_blocked_is_covered_but_not_green(self):
        self.row.update(verdict="BLOCKED", metrics={}, triage={"classification": "missing_capability",
                        "first_stage": "production", "reason": "unimplemented", "owner_issue": 37})
        self.store_result()
        self.assertEqual(ledger.check(self.root)["scientific_status"], "NONPASSING")
        with self.assertRaisesRegex(ValueError, "nonpassing scientific"):
            ledger.check(self.root, require_pass=True)

    def test_missing_owner_rejected(self):
        self.row.update(verdict="FAIL", triage={"classification": "technical_test",
                        "first_stage": "test", "reason": "error", "owner_issue": 0})
        self.fails("lacks attribution")

    def test_committed_provider_package(self):
        """#386: independent references never become 11.2 originals and frozen verdicts stay open."""
        self.assertEqual(ledger.check(package=386)["coverage"], "PASS")
        directory = ledger.ROOT / "docs/regression-326"
        rows = ledger.read(directory / "result-386.json")["rows"]
        inventory = ledger.read(ledger.ROOT / "docs/reference-inventory-v1.json")
        families = {f["id"]: f for f in inventory["families"]}
        self.assertEqual({row["original"]["version"] for row in rows}, {"none"})
        routes = [row for row in rows if row["metrics"]["evidence_basis"] == "open_production_route"]
        self.assertEqual({row["verdict"] for row in routes}, {"BLOCKED"})
        self.assertEqual({row["family"] for row in routes},
                         {row["family"] for row in rows} - {"VERT-CALC-ETADOT"})
        historical = [row for row in rows if row["metrics"]["evidence_basis"] == "flexpart_11_1_historical"]
        self.assertTrue(historical and all(row["verdict"] != "PASS" for row in historical))
        relabelled = copy.deepcopy(rows[0]["original"])
        relabelled["version"] = "11.2"
        with self.assertRaisesRegex(ValueError, "wrong original version"):
            ledger.validate_reference(ledger.ROOT, families[rows[0]["family"]], relabelled, "PASS")
        preserved = ledger.read(directory / "evidence-386/preserved-decisions.json")["families"]
        self.assertEqual(preserved["ICON-AUDIT-230"][0]["value"], "NO_GO")
        self.assertEqual(preserved["IFS-OPEN-238"][0]["value"], "NO_GO")
        for record in (record for records in preserved.values() for record in records):
            ledger.artifact(ledger.ROOT, {"path": record["artifact"], "sha256": record["sha256"]})

    def test_committed_corpus_remaining_package_completes_the_campaign(self):
        """#397: ETEX mini and restart stay blocked, observations stay independent and unchanged."""
        campaign = ledger.check()
        self.assertEqual((campaign["coverage"], campaign["scientific_status"]), ("PASS", "NONPASSING"))
        self.assertIn(397, campaign["packages"])
        directory = ledger.ROOT / "docs/regression-326"
        actual = ledger.read(directory / "result-397.json")
        rows = actual["rows"]
        blocked = sorted({r["family"] for r in rows} - {"ETEX-OBS"})
        self.assertEqual(len(blocked), 2)
        self.assertEqual({r["verdict"] for r in rows if r["family"] in blocked}, {"BLOCKED"})
        self.assertEqual({r["original"]["version"] for r in rows if r["family"] in blocked}, {"11.1"})
        self.assertEqual({r["original"]["version"] for r in rows if r["family"] == "ETEX-OBS"}, {"none"})
        owners = {r["triage"]["owner_issue"] for r in rows if r["triage"]}
        self.assertLessEqual({362, 363, 364, 392}, owners)
        mass = [r for r in rows if r["check"] == "native-release-mass"]
        self.assertEqual(len(mass), 5)
        self.assertTrue(all(r["verdict"] == "BLOCKED" and r["triage"]["owner_issue"] == 392
                            and r["metrics"]["unit_decision"] == "UNDECIDED" for r in mass))
        inventory = ledger.read(ledger.ROOT / "docs/reference-inventory-v1.json")
        families = {f["id"]: f for f in inventory["families"]}
        plan = {ledger.obligation_key(c): c for c in ledger.read(directory / "plan-397.json")["obligations"]}
        runs = ledger.read(ledger.ROOT / actual["run_summary"]["path"])["runs"]
        for family in blocked:
            row = next(r for r in rows if r["family"] == family)
            for patch, reason in (({}, "historical original cannot pass"),
                                  ({"version": "11.2"}, "wrong original version")):
                relabelled = {**row, "verdict": "PASS", "triage": None,
                              "original": {**row["original"], **patch}}
                with self.subTest(family=family, patch=patch), self.assertRaisesRegex(ValueError, reason):
                    ledger.validate_row(ledger.ROOT, relabelled, plan[ledger.obligation_key(row)],
                                        families[family], runs)
        handoff = ledger.read(ledger.ROOT / "docs/corpus-reference-11.2-v1.json")["families"]
        expected = next(f for f in handoff if f["id"] == "ETEX-OBS")["sha256"]
        records = next(r for r in rows if r["check"] == "observation-records")["original"]["artifacts"]
        self.assertEqual({a["path"]: a["sha256"] for a in records}, expected)

    def test_other_package_is_required_for_campaign(self):
        second = copy.deepcopy(self.family)
        second["id"] = "OTHER"
        self.write(self.root / "docs/reference-inventory-v1.json", {"families": [self.family, second]})
        self.assertEqual(ledger.check(self.root, package=344)["coverage"], "PASS")
        with self.assertRaisesRegex(ValueError, "campaign coverage incomplete"):
            ledger.check(self.root)


if __name__ == "__main__":
    unittest.main()

