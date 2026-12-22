#!/usr/bin/env python3
"""Offline controls for the fresh-original gate and its build binding (#327)."""

import copy
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import gate_oracle as gate
from oracle_environment import write_json
from oracle_reference import resolve_reference
import oracle_routine_probe as probe

sys.path.insert(0, str(gate.ROOT / "scripts/precipitation"))
import check_genuine_production_replay as replay  # noqa: E402

ENVIRONMENT = "resolute-eccodes-2.34.1"
SELECTION = resolve_reference(root=gate.ROOT)
PROOF = gate.fortran_proof(SELECTION)


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        self.receipt = json.loads(probe.committed_build(ENVIRONMENT).read_bytes())

    def test_committed_receipt_passes(self):
        result = gate.compare_receipt(SELECTION, self.receipt)
        self.assertEqual(result["compared_products"], len(self.receipt["artifacts_sha256"]))

    def test_changed_product_or_library_fails(self):
        for change in (lambda r: r["artifacts_sha256"].update({next(iter(r["artifacts_sha256"])): "0" * 64}),
                       lambda r: r["artifacts_sha256"].popitem(),
                       lambda r: r.update(linked_libraries={}),
                       lambda r: r.update(oracle_executable_sha256="0" * 64)):
            changed = copy.deepcopy(self.receipt)
            change(changed)
            with self.assertRaisesRegex(ValueError, "build product differs"):
                gate.compare_receipt(SELECTION, changed)
        for field in ("source_before", "source_after"):
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, "another source"):
                gate.compare_receipt(SELECTION, dict(self.receipt, **{field: {"commit": "0" * 40}}))

    def view(self):
        image = json.loads((probe.committed_build(ENVIRONMENT).parent / "environment.json").read_bytes())["image"]
        return {"reference": {"environment": ENVIRONMENT},
                "build": {"docker_image_id": image["config_id"],
                          "oracle_executable_sha256": self.receipt["oracle_executable_sha256"]},
                "objects_sha256": {name: digest for name, digest in self.receipt["artifacts_sha256"].items()
                                   if name.endswith((".o", ".mod"))}}

    def test_view_is_bound_to_the_committed_build(self):
        self.assertEqual(probe.require_committed_build(self.view(), ENVIRONMENT), self.receipt)
        for path, value in ((("reference", "environment"), None), (("build", "docker_image_id"), "sha256:0"),
                            (("build", "oracle_executable_sha256"), "0" * 64), (("objects_sha256", "x.o"), "0" * 64)):
            view = self.view()
            view[path[0]][path[1]] = value
            with self.assertRaises(ValueError):
                probe.require_committed_build(view, ENVIRONMENT)

    def test_compiler_must_be_the_committed_one(self):
        version = self.receipt["identity"]["build_profile"]["fortran_compiler"].removeprefix("gfortran ")
        probe.require_compiler(f"GNU Fortran (Ubuntu) {version}", self.receipt)
        with self.assertRaisesRegex(ValueError, "unexpected compiler"):
            probe.require_compiler("GNU Fortran (Ubuntu 11.4.0) 11.4.0", self.receipt)


class OutputTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def write_w_report(self, change=lambda report: None):
        report = json.loads((gate.ROOT / "fixtures/interpolation/w-production-oracle-v2.json").read_bytes())
        change(report)
        path = self.root / "met-a" / gate.W_REPORT
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report))

    def test_w_report_may_differ_in_provenance_only(self):
        self.write_w_report(lambda report: report["provenance"].update(compiler="another"))
        gate.compare_w_report(self.root)
        self.write_w_report(lambda report: report.update(verdict="equivalent"))
        with self.assertRaisesRegex(ValueError, "W report changed"):
            gate.compare_w_report(self.root)

        def unlink(report):
            report["provenance"]["linked_flexpart"]["verified_call_edges"][0]["verified_in_linked_executable"] = False
        self.write_w_report(unlink)
        with self.assertRaisesRegex(ValueError, "does not call"):
            gate.compare_w_report(self.root)

    def test_a_missing_or_changed_committed_output_fails(self):
        for committed, produced in gate.ROUTINE_OUTPUTS["settling"]:
            path = self.root / "settling" / produced
            path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(gate.ROOT / committed, path)
        self.assertEqual(len(gate.compare_committed(self.root, "settling")), 2)
        path.write_bytes(path.read_bytes() + b" ")
        with self.assertRaisesRegex(ValueError, "not reproduced"):
            gate.compare_committed(self.root, "settling")
        path.unlink()
        with self.assertRaisesRegex(ValueError, "not reproduced"):
            gate.compare_committed(self.root, "settling")


class CorpusTests(unittest.TestCase):
    """The committed ADV-ANA-001 evidence stands in for a run that reproduces it."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.run_root = self.root / "run"
        self.case = self.run_root / "oracle" / gate.CASE
        shutil.copytree(PROOF, self.case)
        for name in ("build.json", "environment.json"):
            (self.case / name).unlink()
        self.status = self.root / "status.json"
        write_json(self.status, {"metadata": str(PROOF / "build.json")})

    def corpus(self, *, code=0, output=None):
        result = subprocess.CompletedProcess([], code, output or f"{gate.EVIDENCE_MARKER}{self.run_root}\n")
        retained = self.root / f"retained-{len(list(self.root.iterdir()))}"
        with mock.patch.object(gate.subprocess, "run", return_value=result) as run, \
                mock.patch.object(gate, "default_status", return_value=self.status), mock.patch("builtins.print"):
            gate.corpus(retained, PROOF / "environment.json")
        return run.call_args.args[0], json.loads((retained / "summary.json").read_bytes())

    def test_public_route_reproduces_the_committed_run(self):
        command, summary = self.corpus()
        self.assertEqual(["bash", *command[1:]], ["bash", "scripts/run-corpus.sh", "oracle", "ADV-ANA-001"])
        self.assertEqual(summary["status"], "EQUAL")
        self.assertEqual(len(summary["comparison"]["native_sha256"]), 12)
        self.assertEqual(summary["receipts"]["status"], "ORIGINAL_ONLY_EVIDENCE_VERIFIED")

    def test_failed_or_ambiguous_run_fails(self):
        with self.assertRaisesRegex(ValueError, "run failed"):
            self.corpus(code=1)
        with self.assertRaisesRegex(ValueError, "evidence directory"):
            self.corpus(output="done\n")

    def test_changed_or_missing_native_output_fails(self):
        path = self.case / "raw/grid_conc_20240101010000_001"
        original = path.read_bytes()
        path.write_bytes(original[:-1] + b"\x01")
        self.assertIn("native/grid_conc_20240101010000_001",
                      gate.compare_execution(SELECTION, self.case)["differences"])
        with self.assertRaises(ValueError):
            self.corpus()
        path.write_bytes(original)
        (self.case / "raw/header").unlink()
        (self.case / "raw/totals.nc").unlink()
        differences = gate.compare_execution(SELECTION, self.case)["differences"]
        self.assertIn("native/header", differences)
        self.assertIn("netcdf_files", differences)

    def test_foreign_receipts_fail(self):
        path = self.case / "run_manifest.json"
        run = json.loads(path.read_bytes())
        run["execution_receipt"]["exit_code"] = 1
        write_json(path, run)
        with self.assertRaises(ValueError):
            self.corpus()


class DarainTests(unittest.TestCase):
    def setUp(self):
        self.stage = json.loads((gate.flex_extract_proof(SELECTION) / "run.json").read_bytes())["stages"]["precipitation"]

    def differences(self):
        return gate.compare_darain(SELECTION, self.stage)["differences"]

    def test_committed_run_is_equal(self):
        result = gate.compare_darain(SELECTION, self.stage)
        self.assertEqual(result["differences"], [])
        self.assertGreater(result["darain_calls"], 0)

    def test_changed_darain_value_is_named(self):
        self.stage["precipitation"]["genuine"]["darain_members"]["lsp"][0]["result_mm_per_h"][0] += 1e-12
        self.assertIn("oracle-207/genuine/darain_members/lsp", self.differences())

    def test_only_the_directory_order_trace_is_exempt(self):
        precipitation = self.stage["precipitation"]
        precipitation["variants_sha256"]["rrint1"] = "0" * 64
        self.assertEqual(self.differences(), [])
        precipitation["flux_sha256"]["rrint1"] = {}
        precipitation["variants_sha256"]["rrint0"] = "0" * 64
        changed = self.differences()
        self.assertIn("receipt-359/precipitation/variants_sha256/rrint0", changed)
        self.assertTrue(any("flux_sha256/rrint1" in item for item in changed))


class RouteTests(unittest.TestCase):
    def test_matched_original_must_come_from_the_active_environment(self):
        receipt = replay.digest(probe.committed_build(ENVIRONMENT))
        compiler = json.loads(probe.committed_build(ENVIRONMENT).read_bytes())[
            "identity"]["build_profile"]["fortran_compiler"].removeprefix("gfortran ")
        matched = {"environment": ENVIRONMENT, "flexpart_revision": SELECTION.pinned_commit,
                   "build_receipt_sha256": receipt, "compiler": f"GNU Fortran (Ubuntu) {compiler}"}
        replay.check_matched_build(matched)
        for change in ({"environment": "jammy-eccodes-2.24.2"}, {"build_receipt_sha256": "0" * 64},
                       {"flexpart_revision": "0" * 40}, {"compiler": "GNU Fortran (Ubuntu) 11.4.0"}):
            with self.assertRaises((ValueError, AssertionError)):
                replay.check_matched_build({**matched, **change})


if __name__ == "__main__":
    unittest.main()
