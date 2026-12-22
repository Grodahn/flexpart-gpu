"""Negative controls for the #360 environment impact matrix."""
import copy
import unittest

import check_environment_impact as impact

ROOT = impact.ROOT


class EnvironmentImpactTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.committed = impact.read(ROOT / impact.MATRIX)
        cls.receipts = impact.check_receipts(ROOT, cls.committed)
        cls.inventory = {family["id"]: family for family in
                         impact.read(ROOT / "docs/reference-inventory-v1.json")["families"]}

    def setUp(self):
        self.matrix = copy.deepcopy(self.committed)
        self.probes = copy.deepcopy(self.receipts["probes"])

    def entry(self, name):
        return next(entry for entry in self.matrix["families"] if entry["family"] == name)

    def family(self, name):
        decisions = {entry["family"]: entry["decision"] for entry in self.matrix["families"]}
        impact.check_family(self.entry(name), self.inventory[name], decisions, self.receipts, self.matrix)

    def check_probes(self):
        receipts = {**self.receipts, "probes": self.probes}
        impact.check_identities(ROOT, receipts)
        impact.check_probes(ROOT, receipts)

    def rejects(self, message, function, *args):
        with self.assertRaisesRegex(ValueError, message):
            function(*args)

    def test_committed_matrix_routes_every_family(self):
        summary = impact.check()
        self.assertEqual((summary["families"], summary["active"], summary["not_active"]), (113, 66, 47))
        self.assertEqual(sum(summary["decisions"].values()), 66)

    def test_missing_duplicate_and_unknown_families_are_rejected(self):
        entry = self.matrix["families"].pop()
        self.rejects("missing", impact.check_coverage, self.matrix, self.inventory)
        self.matrix["families"] += [entry, entry]
        self.rejects("duplicate", impact.check_coverage, self.matrix, self.inventory)
        self.matrix["families"].pop()
        self.matrix["families"].append({**entry, "family": "NEW-FAMILY"})
        self.rejects("unknown", impact.check_coverage, self.matrix, self.inventory)

    def test_active_family_cannot_be_hidden_as_retired(self):
        entry = self.entry("MET-SHH-118-V2")
        self.matrix["families"].remove(entry)
        self.matrix["not_active"].append({"family": entry["family"], "status": "SUPERSEDED",
                                          "inventory_classification": "REGENERATED", "successors": []})
        self.rejects("has no decision", impact.check_not_active, ROOT, self.matrix, self.inventory)

    def test_unchanged_needs_evidence_of_the_family(self):
        self.entry("MET-SHH-118-V2")["evidence"] = []
        self.rejects("no evidence", self.family, "MET-SHH-118-V2")
        self.entry("MET-SHH-118-V2")["evidence"] = ["probes:/routines/settling"]
        self.rejects("reproduces no file", self.family, "MET-SHH-118-V2")
        self.entry("MET-SHH-118-V2")["evidence"] = ["probes:/routines/met-x"]
        self.rejects("does not exist", self.family, "MET-SHH-118-V2")

    def test_successor_paths_follow_the_inventory(self):
        self.entry("MET-SHH-118-V2")["successor_paths"] = ["other-reference/"]
        self.rejects("successor paths", self.family, "MET-SHH-118-V2")
        self.entry("MET-RRINT-212")["successor_paths"] = ["other-reference/"]
        self.rejects("successor paths", self.family, "MET-RRINT-212")

    def test_unqualified_producer_route_is_not_evidence(self):
        self.entry("VERT-CALC-ETADOT")["evidence"] = ["routes-359:calc_etadot.gaussian-and-omega"]
        self.rejects("not qualified", self.family, "VERT-CALC-ETADOT")

    def test_derived_family_follows_its_source(self):
        self.entry("M1-TRAJ-280-V2")["decision"] = "REGENERATE"
        self.rejects("not verified", self.family, "M1-PAIRED-288-V2")

    def test_decisions_respect_the_inventory(self):
        self.entry("MET-RRINT-212")["decision"] = "VERIFIED_UNCHANGED"
        self.rejects("was promoted", self.family, "MET-RRINT-212")
        self.entry("CORPUS-ETEX-MINI-013").update(decision="VERIFIED_UNCHANGED", evidence=["probes:/weather"])
        self.rejects("no original", self.family, "CORPUS-ETEX-MINI-013")
        self.entry("CORPUS-ADV-001-V2")["decision"] = "INDEPENDENT_UNCHANGED"
        self.rejects("not independent", self.family, "CORPUS-ADV-001-V2")
        self.entry("CORPUS-ETEX-MINI-013").update(decision="REQUIRES_CONTRACT", owner_issue=361, evidence=[])
        self.rejects("no own issue", self.family, "CORPUS-ETEX-MINI-013")

    def test_changed_receipt_is_rejected(self):
        self.matrix["receipts"]["probes"]["sha256"] = "0" * 64
        self.rejects("missing or changed", impact.check_receipts, ROOT, self.matrix)

    def test_foreign_build_environment_or_instrument_is_rejected(self):
        jammy = self.receipts["build-318"]
        self.probes["build"]["oracle_executable_sha256"] = jammy["oracle_executable_sha256"]
        self.rejects("another build", self.check_probes)
        self.probes = copy.deepcopy(self.receipts["probes"])
        self.probes["environment"] = "jammy"
        self.rejects("another environment", self.check_probes)
        self.probes = copy.deepcopy(self.receipts["probes"])
        self.probes["tool_sha256"] = "0" * 64
        self.rejects("another tool version", self.check_probes)
        self.probes = copy.deepcopy(self.receipts["probes"])
        self.probes["corpus"]["instrument"]["changed_products"].append("advance_mod.o")
        self.rejects("seed instrument", self.check_probes)

    def test_stale_or_altered_probe_hash_is_rejected(self):
        files = self.probes["routines"]["met-b"]
        files[next(iter(files))] = "0" * 64
        self.rejects("stale probe evidence", self.check_probes)
        self.probes = copy.deepcopy(self.receipts["probes"])
        self.probes["corpus"]["stochastic"]["DRY-007"]["realizations"].remove("7")
        self.rejects("stochastic evidence", self.check_probes)
        self.probes = copy.deepcopy(self.receipts["probes"])
        self.probes["corpus"]["deterministic"]["mass-legacy"]["native_sha256"]["header"] = "0" * 64
        self.rejects("deterministic evidence", self.check_probes)
        self.probes = copy.deepcopy(self.receipts["probes"])
        self.probes["m1"]["files"].pop("reader/1994102321/complete.float32")
        self.rejects("M1 handoff", self.check_probes)

    def test_new_netcdf_change_needs_a_decision(self):
        changed = self.probes["corpus"]["stochastic"]["WET-008"]["netcdf"]["changed_values"]
        changed["lat_av"]["max_float32_steps"] = 2
        self.rejects("undecided NetCDF change", self.check_probes)
        changed["lat_av"]["max_float32_steps"] = 1
        changed["m001"] = {"files": 1, "max_float32_steps": 1, "max_absolute": 1e-9}
        self.rejects("undecided NetCDF change", self.check_probes)

    def test_follow_ups_are_linked_and_do_not_share_a_path(self):
        self.matrix["follow_ups"][1]["paths"].append(self.matrix["follow_ups"][0]["paths"][0])
        self.rejects("share a path", impact.check_follow_ups, self.matrix)
        self.matrix = copy.deepcopy(self.committed)
        self.matrix["follow_ups"][0]["families"].append("STOCH-IDENTITY-050-V2")
        self.rejects("follow-up families differ", impact.check_follow_ups, self.matrix)
        self.matrix = copy.deepcopy(self.committed)
        self.matrix["follow_ups"][0]["pull_request"] = None
        self.rejects("completed by a pull request", impact.check_follow_ups, self.matrix)

    def test_official_admission_receipt_rejects_missing_or_changed_runs(self):
        receipts = copy.deepcopy(self.receipts)
        receipts["admission-413"]["runs"].pop()
        self.rejects("incomplete #413", impact.check_corpus_admission, ROOT, receipts)
        receipts = copy.deepcopy(self.receipts)
        receipts["admission-413"]["runs"][0]["native_set_sha256"] = "0" * 64
        self.rejects("native output differs", impact.check_corpus_admission, ROOT, receipts)
        receipts = copy.deepcopy(self.receipts)
        receipts["admission-413"]["rejections"][0]["exit_code"] = 0
        self.rejects("rejection controls", impact.check_corpus_admission, ROOT, receipts)

    def test_claims_beyond_the_probe_are_rejected(self):
        self.matrix["scientific_statement"]["default_reference_changed"] = True
        self.rejects("exceeds its claim", impact.check_matrix, ROOT, self.matrix)


if __name__ == "__main__":
    unittest.main()
