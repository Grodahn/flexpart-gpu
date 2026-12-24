"""Negative controls of the M1 acceptance record (#263).

Evidence level: the committed evidence of #292, #320, #424 and #446, and changed copies of it in
memory. Nothing is executed and no trajectory is scored here.
"""
import copy
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import m1_acceptance as acceptance  # noqa: E402

DATA = acceptance.collect()
CASE_A, CASE_D = "M1-ERA5-PREC-292-A", "M1-ERA5-PREC-292-D"


class AcceptanceTest(unittest.TestCase):
    def states(self, change):
        """Decision and the gates that do not pass after one change of the evidence."""
        data = copy.deepcopy(DATA)
        change(data)
        gates = acceptance.judge(data)
        return acceptance.decide(gates), {name: gate["state"] for name, gate in gates.items() if gate["state"] != "PASS"}

    def rejected(self, gate, change, state="FAIL"):
        decision, failed = self.states(change)
        self.assertEqual(failed.get(gate), state)
        self.assertNotEqual(decision, "PASS")

    def test_committed_record_follows_from_the_evidence(self):
        with mock.patch.object(acceptance, "print", create=True):
            self.assertEqual(acceptance.main(["verify"]), 0)
        self.assertEqual(self.states(lambda data: None), ("PASS", {}))

    def test_source_identity(self):
        self.rejected("source_identity", lambda d: d["reader"]["cds_responses"][0].update(dataset="reanalysis-era5-single-levels"))
        self.rejected("source_identity", lambda d: d["identity"]["prepared"]["envelope_sha256"].reverse())
        self.rejected("source_identity", lambda d: d["identity"]["prepared"].update(candidate_sha256=["0" * 64] * 3))
        self.rejected("source_identity", lambda d: d["reader"]["cases"].pop("1994102400"), "BLOCKED")
        self.rejected("source_identity", lambda d: d["fields"]["surfaces"]["native_geometry"]["quantities"]["center_pressure"].update(count=36))

    def test_release_identity(self):
        self.rejected("release_identity", lambda d: d["equivalence"][CASE_A].update(verdict="INPUT_EQUIVALENCE_NOT_DEMONSTRATED"))
        self.rejected("release_identity", lambda d: d["equivalence"][CASE_A]["fields"][3].update(status="not_demonstrated"))
        self.rejected("release_identity", lambda d: d["equivalence"].pop(CASE_A))
        self.rejected("release_identity", lambda d: d["mass_proof"].update(native_mass_unit="g"))
        self.rejected("release_identity", lambda d: d["evidence"]["original"][CASE_A]["exports"][0].update(mass_kg=1000.0))
        self.rejected("release_identity", lambda d: d["evidence"]["candidate"][CASE_A]["samples"][0].update(grid_xyz=[26.5, 18.5, 11.0]))

    def test_vertical_science(self):
        self.rejected("vertical_science", lambda d: d["fields"]["surfaces"]["prepared_wind"]["quantities"]["shared_w"].update(outside_policy=1))
        self.rejected("vertical_science", lambda d: d["fields"]["surfaces"].pop("same_point"), "BLOCKED")
        self.rejected("vertical_science", lambda d: d["receipt"]["candidate"].update(heights_sha256="0" * 64))

    def test_gpu_execution(self):
        for change in ({"adapter_class": "software_wgsl"}, {"software_fallback_requested": True}, {"calculation_path": "cpu"},
                       {"x_scaling": "RegisteredConstant"}, {"backend": "dx12"}):
            self.rejected("gpu_execution", lambda d, c=change: d["identity"]["candidate"].update(c))
        self.rejected("gpu_execution", lambda d: d["run-manifest"]["executions"].pop())

    def test_trajectory_evidence(self):
        self.rejected("trajectory_evidence", lambda d: d["registration"].update(status="AWAITING_MAINTAINER_ACCEPTANCE"))
        self.rejected("trajectory_evidence", lambda d: d["registration"].update(acceptance=None), "BLOCKED")
        self.rejected("trajectory_evidence", lambda d: d["registration"]["cases"][0].update(steps=5))
        self.rejected("trajectory_evidence", lambda d: d["verdict"]["cases"][1].update(outcome="NUMERICAL_BUDGET_EXCEEDED"))
        self.rejected("trajectory_evidence", lambda d: d["verdict"].update(gate="BLOCKED"))
        self.rejected("trajectory_evidence", lambda d: d["verdict"].update(evidence_level="synthetic"))
        self.rejected("trajectory_evidence", lambda d: d["verdict"]["cases"][1]["maxima"]["predictor"]["x"].update(largest_budget_fraction=1.01))
        self.rejected("trajectory_evidence", lambda d: d["evidence"]["candidate"][CASE_D]["queries"].append(
            d["evidence"]["candidate"][CASE_D]["queries"][-1] | {"stage": "endpoint"}))
        self.rejected("trajectory_evidence", lambda d: d["run-manifest"]["executions"][0]["inputs_sha256"].update({"permit.json": "0" * 64}))

    def test_mass_conservation(self):
        ledger = lambda d: d["evidence"]["candidate"][CASE_D]["mass"]  # noqa: E731
        self.rejected("mass_conservation", lambda d: ledger(d)[-1].update(horizontal_exit_kg=15.99))
        self.rejected("mass_conservation", lambda d: ledger(d)[2].update(airborne_kg=17.0, horizontal_exit_kg=-1.0))
        self.rejected("mass_conservation", lambda d: ledger(d)[2].update(other_kg=1e-3))
        self.rejected("mass_conservation", lambda d: ledger(d).pop(4))
        self.rejected("mass_conservation", lambda d: d["ledger_controls"].update({acceptance.LEDGER_TESTS: ""}))

    def test_reproduction(self):
        self.rejected("reproduction", lambda d: d["run-manifest"]["attribution"].update(state="INCOMPLETE"))
        self.rejected("reproduction", lambda d: d["run-manifest"]["candidate"].update(worktree_dirty=True))
        self.rejected("reproduction", lambda d: d["verdict"]["repeatability"].update(candidate=False))
        self.rejected("reproduction", lambda d: d["run-manifest"]["executions"].pop(0))
        self.rejected("reproduction", lambda d: d["run-manifest"].pop("execution_receipt"), "BLOCKED")

    def test_scoped_claim(self):
        self.rejected("scoped_claim", lambda d: d["registration"].update(excluded_envelope=[]))
        self.rejected("scoped_claim", lambda d: d["fields"].update(scientific_m1_verdict="PASS"))
        self.rejected("scoped_claim", lambda d: d["registration"]["cases"][0].update(id=acceptance.HISTORICAL_CASE))

    def test_missing_gate_blocks_the_decision(self):
        gates = acceptance.judge(DATA)
        gates.pop("mass_conservation")
        self.assertEqual(acceptance.decide(gates), "BLOCKED")

    def test_edited_record_and_status_are_rejected(self):
        document, findings = acceptance.load(acceptance.RECORD), acceptance.load(acceptance.FINDINGS)
        for key, value in (("m1_accepted", False), ("m1_acceptance_record", "other.json"), ("m1_input_equivalence", "INPUT_EQUIVALENT")):
            changed = {"statement": findings["statement"] | {key: value}}
            with self.assertRaisesRegex(ValueError, "open-findings"):
                acceptance.check_statement(document, changed)
        with self.assertRaisesRegex(ValueError, "disagrees"):
            acceptance.check_statement(document | {"decision": "FAIL"}, findings)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "acceptance.json"
            path.write_bytes(acceptance.registered.encode(document | {"claim": "full FLEXPART 11.2 parity"}))
            with mock.patch.object(acceptance, "RECORD", path), mock.patch.object(acceptance, "print", create=True):
                self.assertEqual(acceptance.main(["verify"]), 2)

    def test_rejected_run_blocks_the_record(self):
        with mock.patch.object(acceptance.runner, "main", return_value=1), mock.patch.object(acceptance, "print", create=True):
            self.assertEqual(acceptance.main(["verify"]), 2)


if __name__ == "__main__":
    unittest.main()
