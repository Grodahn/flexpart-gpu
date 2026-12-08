#!/usr/bin/env python3
"""Check the frozen #280 evidence and reject crossed provenance or missing stages."""

import json
import subprocess
import unittest

import report_m1_wind_decision as report

EVIDENCE = report.ROOT / "fixtures/etex/m1-wind-decision-v1"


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
