#!/usr/bin/env python3
"""Offline controls for the fresh-original gate and its build binding (#327)."""

import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import ci_contract_cutover
import gate_oracle as gate
from oracle_reference import resolve_reference
import oracle_routine_probe as probe

sys.path.insert(0, str(gate.ROOT / "scripts/precipitation"))
import check_genuine_production_replay as replay  # noqa: E402

ENVIRONMENT = "resolute-eccodes-2.34.1"


class ReceiptTests(unittest.TestCase):
    def setUp(self):
        self.selection = gate.active_selection()
        self.receipt = json.loads(probe.qualified_receipt(ENVIRONMENT).read_bytes())

    def test_committed_receipt_passes(self):
        result = gate.compare_receipt(self.selection, self.receipt)
        self.assertEqual(result["compared_products"], len(self.receipt["artifacts_sha256"]))

    def test_changed_product_or_library_fails(self):
        for change in (lambda r: r["artifacts_sha256"].update({next(iter(r["artifacts_sha256"])): "0" * 64}),
                       lambda r: r["artifacts_sha256"].popitem(),
                       lambda r: r.update(linked_libraries=[]),
                       lambda r: r.update(oracle_executable_sha256="0" * 64)):
            changed = copy.deepcopy(self.receipt)
            change(changed)
            with self.assertRaisesRegex(ValueError, "differs from its committed receipt"):
                gate.compare_receipt(self.selection, changed)

    def test_unqualified_active_environment_fails(self):
        target = resolve_reference("target")
        with mock.patch.object(gate, "resolve_execution", return_value=target), \
                self.assertRaisesRegex(ValueError, "not qualified"):
            gate.active_selection()

    def view(self):
        image = json.loads((probe.qualified_receipt(ENVIRONMENT).parent / "environment.json").read_bytes())["image"]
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

    def run_corpus(self, *, code=0, output="", receipt=None, differences=()):
        evidence = self.root / "run"
        case = evidence / "oracle" / gate.modern_oracle_ci.CASE
        case.mkdir(parents=True, exist_ok=True)
        selection = gate.active_selection()
        receipt = receipt or {"environment": selection.environment,
                              "reference_manifest_sha256": selection.manifest_sha256}
        (case / "run_manifest.json").write_text(json.dumps({"execution_receipt": receipt}))
        result = subprocess.CompletedProcess([], code, output or f"{gate.EVIDENCE_MARKER}{evidence}\n")
        with mock.patch.object(gate.subprocess, "run", return_value=result) as run, \
                mock.patch.object(gate.modern_oracle_ci, "compare_execution",
                                  return_value={"differences": list(differences)}), mock.patch("builtins.print"):
            gate.corpus(self.root / f"retained-{len(list(self.root.iterdir()))}")
        return run.call_args.args[0]

    def test_default_run_names_no_reference(self):
        self.assertEqual(self.run_corpus(), ["bash", "scripts/run-corpus.sh", "oracle", "ADV-ANA-001"])

    def test_default_run_fails_closed(self):
        with self.assertRaisesRegex(ValueError, "run failed"):
            self.run_corpus(code=1)
        with self.assertRaisesRegex(ValueError, "evidence directory"):
            self.run_corpus(output="done\n")
        with self.assertRaisesRegex(ValueError, "another reference"):
            self.run_corpus(receipt={"environment": None, "reference_manifest_sha256": "0" * 64})
        with self.assertRaisesRegex(ValueError, "differs"):
            self.run_corpus(differences=["grid_conc"])


class RouteTests(unittest.TestCase):
    def test_matched_original_must_come_from_the_active_environment(self):
        receipt = replay.digest(probe.qualified_receipt(ENVIRONMENT))
        compiler = json.loads(probe.qualified_receipt(ENVIRONMENT).read_bytes())[
            "identity"]["build_profile"]["fortran_compiler"].removeprefix("gfortran ")
        matched = {"environment": ENVIRONMENT, "flexpart_revision": gate.active_selection().pinned_commit,
                   "build_receipt_sha256": receipt, "compiler": f"GNU Fortran (Ubuntu) {compiler}"}
        self.assertEqual(replay.matched_compiler({"compiler": "frozen"}, matched), matched["compiler"])
        self.assertEqual(replay.matched_compiler({"compiler": "frozen"}, {}), "frozen")
        for change in ({"environment": "jammy-eccodes-2.24.2"}, {"build_receipt_sha256": "0" * 64},
                       {"compiler": "GNU Fortran (Ubuntu) 11.4.0"}):
            with self.assertRaises((ValueError, AssertionError)):
                replay.matched_compiler({"compiler": "frozen"}, {**matched, **change})

    def select(self, reference):
        environment = {key: value for key, value in os.environ.items() if key != "ORACLE_REFERENCE"}
        if reference is not None:
            environment["ORACLE_REFERENCE"] = reference
        return subprocess.run(["bash", "-c", 'source scripts/active_oracle.sh && select_active_oracle "$PWD" "$1"'
                               ' && basename "$ORACLE_MANIFEST"', "_", sys.executable],
                              cwd=gate.ROOT, env=environment, text=True, capture_output=True)

    def test_shell_runners_default_to_the_active_reference(self):
        self.assertEqual(self.select(None).stdout.strip(), f"{ENVIRONMENT}.json")
        self.assertEqual(self.select("historical").stdout.strip(), "flexpart-11.1.json")
        self.assertNotEqual(self.select("latest").returncode, 0)

    def test_unlisted_workflow_edit_is_rejected(self):
        path = ".github/workflows/validation-gate.yml"
        text = (gate.ROOT / path).read_text(encoding="utf-8")
        ci_contract_cutover.predecessor(path, text)
        with self.assertRaisesRegex(ValueError, "#327 block"):
            ci_contract_cutover.predecessor(path, text.replace("target/oracle-gate/view", "target/other"))


if __name__ == "__main__":
    unittest.main()
