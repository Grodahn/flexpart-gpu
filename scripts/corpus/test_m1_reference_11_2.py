#!/usr/bin/env python3
"""Admission and negative controls for the #320 FLEXPART 11.2 M1 reference.

Runs against the committed fixture only (no FLEXPART_DATA_ROOT): the handoff
must be admitted, its support re-derived from the original trace, and a
missing member, level or stencil cell, mixed artifacts and a relabelled run
manifest rejected.
"""

import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import decode_m1_reference_11_2 as decode
import m1_reference_11_2 as reference

FIXTURE = reference.FIXTURE


def write(path, value):
    path.write_bytes(reference.json_bytes(value))


class HandoffTests(unittest.TestCase):
    def test_published_handoff_is_admitted(self):
        handoff = reference.verify_handoff(FIXTURE)
        self.assertEqual(handoff["scientific_m1_verdict"], "NOT_EVALUATED")
        self.assertIsNone(handoff["tolerances"])
        self.assertEqual(handoff["consumers"]["292"]["tolerances"], "NOT_PROVIDED")

    def test_changed_fixtures_are_rejected(self):
        first, *_, last = reference.M1_MEMBERS

        def edit(name, change):
            def apply(fixture):
                value = reference.load(fixture / name)
                change(value)
                write(fixture / name, value)
            return apply

        def mixed_traces(fixture):
            shutil.copyfile(fixture / "petterssen/oracle.txt", fixture / "attribution/trace.txt")

        controls = {
            "wrong reference": (edit("handoff.json", lambda h: h["reference"].update(pinned_commit="c" * 40)),
                                "wrong FLEXPART reference"),
            "relabelled run manifest": (edit("run-manifest.json", lambda m: m["oracle"].update(pinned_commit="c" * 40)),
                                        "does not attest the 11.2 reference"),
            "missing member": (edit("geometry/support.json", lambda s: s["members"].pop(last)), "missing support member"),
            "missing level": (edit("initializer/heights.json", lambda h: h["heights_agl_m"].pop()),
                              "missing or inconsistent shared-target level"),
            "missing stencil cell": (edit("geometry/support.json", lambda s: s["members"][first]["bilinear_cells"].pop()),
                                     "support stencil does not match"),
            "foreign support": (edit("geometry/support.json", lambda s: s.update(case_id="M1-ERA5-DET-277")),
                                "support is not the versioned"),
            "mixed artifacts": (mixed_traces, "run manifest does not bind"),
            "unrecorded change": (mixed_traces, "handoff artifact set or hashes differ"),
        }
        for name, (change, message) in controls.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as scratch:
                fixture = Path(scratch) / FIXTURE.name
                shutil.copytree(FIXTURE, fixture)
                change(fixture)
                if name != "unrecorded change":
                    handoff = reference.load(fixture / "handoff.json")
                    handoff["artifacts"] = reference.fixture_artifacts(fixture)
                    handoff["run_manifest_sha256"] = handoff["artifacts"]["run-manifest.json"]
                    write(fixture / "handoff.json", handoff)
                with self.assertRaisesRegex(ValueError, message):
                    reference.verify_handoff(fixture)

    def test_canonical_case_binds_the_published_case(self):
        case = reference.load(FIXTURE / "case.json")
        self.assertEqual(case["canonical_manifest"], reference.canonical_case())
        self.assertEqual(case["execution_profile"], reference.PROFILE)
        canonical = reference.load(reference.ROOT / reference.CANONICAL_CASE)
        self.assertEqual(canonical["case_id"], case["case_id"])
        canonical["release"]["inventory"]["quantity_kg"] += 1
        with tempfile.TemporaryDirectory() as scratch:
            changed = Path(scratch) / "changed.json"
            changed.write_text(json.dumps(canonical), encoding="utf-8")
            with mock.patch.object(reference, "CANONICAL_CASE", str(changed)):
                with self.assertRaisesRegex(ValueError, "successor case identity"):
                    reference.verify_handoff(FIXTURE)


class SupportTests(unittest.TestCase):
    def setUp(self):
        self.support = reference.load(FIXTURE / "geometry/support.json")
        self.heights = reference.load(FIXTURE / "initializer/heights.json")
        self.geometry = {m: row["original_geometry_sha256"] for m, row in self.support["members"].items()}
        self.trace = (FIXTURE / "trajectory/frozen-trace.txt").read_text(encoding="utf-8")

    def test_support_is_rederived_from_the_original_trace(self):
        self.assertEqual(reference.derive_support(self.trace, self.heights, self.geometry), self.support)
        self.assertEqual(self.support["query_count"], {"original": 128})

    def test_support_rejects_a_truncated_trace(self):
        with self.assertRaises(ValueError):
            reference.derive_support("\n".join(self.trace.splitlines()[:-1]), self.heights, self.geometry)


class TraceTests(unittest.TestCase):
    """The #280 stage, branch and ground contract of the decoded trace."""

    @staticmethod
    def rows(name):
        rows = map(json.loads, (FIXTURE / "trajectory" / name).read_text(encoding="utf-8").splitlines())
        return {(row["itime"], row["ipart"], row["stage"]): row for row in rows}

    def test_retained_traces_pass_the_stage_contract(self):
        rows = self.rows("frozen-trace.txt")
        decode.check_trace(rows, decode.TIMES, decode.PARTICLES)
        decode.check_trace(self.rows("ground-trace.txt"), (0,), range(1, 4))
        decision = reference.load(FIXTURE / "trajectory/decision.json")
        for key, stage in (("predictor_min_m_agl", "predictor_raw_pbl"), ("corrector_min_m_agl", "corrector_raw")):
            self.assertEqual(decision[key], min(r["position"]["z"] for r in rows.values() if r["stage"] == stage))
        self.assertNotEqual(decision["checks"]["paired_trajectory"], "PASS")

    def test_missing_stage_and_wrong_bracket_are_rejected(self):
        rows = self.rows("frozen-trace.txt")
        key = (900, 1, "endpoint")
        actual = rows.pop(key)
        with self.assertRaisesRegex(ValueError, "coverage"):
            decode.check_trace(rows, decode.TIMES, decode.PARTICLES)
        rows[key] = {**actual, "member_times_s": [1800, 12600]}
        with self.assertRaisesRegex(ValueError, "bracket"):
            decode.check_trace(rows, decode.TIMES, decode.PARTICLES)


if __name__ == "__main__":
    unittest.main()
