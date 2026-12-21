#!/usr/bin/env python3
"""Check the frozen #280 evidence and reject crossed provenance or missing stages."""

import importlib.util
import json
import subprocess
import sys
import types
import unittest

if importlib.util.find_spec("netCDF4") is None:
    # Only emit() decodes the raw NetCDF export, and no test here calls it: the
    # tests read the committed JSON decode. Any decoding attempt must still fail.
    def _unavailable(*_args, **_kwargs):
        raise ImportError("netCDF4 is required to decode native particles")
    sys.modules["netCDF4"] = types.SimpleNamespace(Dataset=_unavailable)

import m1_selection
import report_m1_wind_decision as report

EVIDENCE = report.ROOT / "fixtures/etex/m1-wind-decision-v1"
REFERENCE_11_2 = report.ROOT / "fixtures/etex/m1-reference-11.2-v1"


def original_trajectory(reference=None):
    """Run manifest, decision, stage rows, ground rows and native export of one release."""
    if m1_selection.selected(reference) == m1_selection.TARGET:
        manifest = m1_selection.admit_reference(REFERENCE_11_2)
        directory = REFERENCE_11_2 / "trajectory"
    else:
        manifest = report.provenance.load_manifest(EVIDENCE / "run-manifest.json")
        report.provenance.verify_manifest_integrity(manifest)
        directory = EVIDENCE
    stages = []
    for name in ("frozen-trace.txt", "ground-trace.txt"):
        rows = {}
        for line in (directory / name).read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            key = row["itime"], row["ipart"], row["stage"]
            if key in rows:
                raise ValueError("duplicate original stage")
            rows[key] = row
        stages.append(rows)
    decision, native = (json.loads((directory / name).read_bytes())
                        for name in ("decision.json", "native-particles.json"))
    return manifest, decision, *stages, native


class SelectedReferenceTests(unittest.TestCase):
    """The original stage and ground contract holds for one explicit release (#374)."""

    def check(self, reference=None):
        manifest, decision, rows, ground, native = original_trajectory(reference)
        self.assertEqual(manifest["cases"][0]["case_id"], m1_selection.case_id(reference))
        self.assertEqual(manifest["oracle"]["pinned_commit"], m1_selection.pinned_commit(reference))
        report.check_trace(rows, report.TIMES, report.PARTICLES)
        report.check_trace(ground, (0,), range(1, 4))
        self.assertEqual(decision["predictor_min_m_agl"],
                         min(r["position"]["z"] for r in rows.values() if r["stage"] == report.STAGES[1]))
        self.assertEqual(decision["corrector_min_m_agl"],
                         min(r["position"]["z"] for r in rows.values() if r["stage"] == report.STAGES[3]))
        self.assertEqual(native["m001"], [[1, 1]] * 16)
        self.assertEqual(decision["checks"]["input_equivalence"], report.stage.audit.VERDICT_NOT_DEMONSTRATED)
        self.assertNotEqual(decision["checks"]["paired_trajectory"], "PASS")
        return rows, native

    def test_selected_reference_passes_the_stage_contract(self):
        self.check()

    def test_each_reference_passes_the_stage_contract(self):
        historical, target = (self.check(reference) for reference in m1_selection.RELEASES)
        self.assertEqual(historical, target, "recorded #320 byte identity no longer holds")

    def test_11_2_missing_stage_and_invalid_selection_fail_closed(self):
        rows = original_trajectory("11.2")[2]
        rows.pop((900, 1, "endpoint"))
        with self.assertRaisesRegex(ValueError, "coverage"):
            report.check_trace(rows, report.TIMES, report.PARTICLES)
        with self.assertRaisesRegex(ValueError, "unsupported"):
            original_trajectory("")


class WindDecisionTests(unittest.TestCase):
    def test_retained_original_artifacts_match_run_manifest(self):
        manifest = report.provenance.load_manifest(EVIDENCE / "run-manifest.json")
        report.provenance.verify_manifest_integrity(manifest)
        self.assertEqual(manifest["attribution"]["state"], report.provenance.ATTRIBUTION_PARTIAL)
        outputs = manifest["artifacts"]["outputs"]
        for name in ("frozen-trace.txt", "ground-trace.txt", report.NATIVE_PARTICLES,
                     "native-particles.json", "decision.json"):
            self.assertEqual(report.provenance.digest(EVIDENCE / name), outputs[name])
        for name in ("source.sha256", "source-blobs.txt", "toolchain.txt"):
            self.assertEqual(report.provenance.digest(EVIDENCE / name),
                             manifest["artifacts"]["inputs"][name])
        for name, digest in manifest["artifacts"]["inputs"].items():
            if name.startswith("scripts/corpus/"):
                data = (report.ROOT / name).read_text(encoding="utf-8").encode()
                self.assertEqual(report.provenance.hash_bytes(data), digest)
        manifest["executions"][0]["oracle_executable_sha256"] = "0" * 64
        with self.assertRaises(report.provenance.ProvenanceError):
            report.provenance.verify_manifest_integrity(manifest)

    def test_trace_requires_complete_and_correct_source_brackets(self):
        rows = {}
        for line in (EVIDENCE / "frozen-trace.txt").read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            rows[row["itime"], row["ipart"], row["stage"]] = row
        report.check_trace(rows, report.TIMES, report.PARTICLES)
        key = (900, 1, "endpoint")
        actual = rows.pop(key)
        with self.assertRaisesRegex(ValueError, "coverage"):
            report.check_trace(rows, report.TIMES, report.PARTICLES)
        rows[key] = {**actual, "member_times_s": [1800, 12600]}
        with self.assertRaisesRegex(ValueError, "bracket"):
            report.check_trace(rows, report.TIMES, report.PARTICLES)

    def test_frozen_release_is_blocked_and_device_control_covers_both_crossings(self):
        decision = json.loads((EVIDENCE / "decision.json").read_bytes())
        self.assertEqual(decision["checks"]["paired_trajectory"], "BLOCKED")
        self.assertEqual(decision["checks"]["input_equivalence"],
                         report.stage.audit.VERDICT_NOT_DEMONSTRATED)
        gpu = json.loads((EVIDENCE / "gpu-ground.json").read_bytes())
        rows = gpu["controls"]
        self.assertEqual([row["name"] for row in rows],
                         ["no crossing", "predictor crossing", "corrector crossing"])
        for original, device in zip(decision["ground_controls"], rows):
            self.assertEqual(device["adapter"]["adapter_class"], "hardware_gpu")
            self.assertEqual(original[:2], [device["w0_m_s"], device["w1_m_s"]])
        self.assertEqual([row["predictor_query_m"] for row in rows], [10, 0, 10])
        self.assertEqual([row["final_m"] for row in rows], [10, 0, 0])
        for name, digest in gpu["shader_sha256"].items():
            blob = subprocess.check_output(
                ["git", "show", f"{gpu['candidate_transport_base_revision']}:{name}"],
                cwd=report.ROOT,
            )
            self.assertEqual(report.provenance.hash_bytes(blob), digest)


if __name__ == "__main__":
    unittest.main()
