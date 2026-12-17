#!/usr/bin/env python3
"""Admission and negative controls for the #320 FLEXPART 11.2 M1 reference.

Runs against the committed fixture only (no FLEXPART_DATA_ROOT): the handoff
must admit the 11.2 selection, re-derive its support from the 11.2 trace and
reject a wrong reference, a missing member/level/stencil cell and mixed
artifacts.
"""

import copy
import json
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import m1_reference_11_2 as reference

FIXTURE = reference.ROOT / "fixtures/etex/m1-reference-11.2-v1"


def binary32(value):
    """IEEE binary32 round-to-nearest without numpy, which the CI interpreter lacks."""
    return struct.unpack("<f", struct.pack("<f", value))[0]


class M1Reference112Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.selection = reference.target_selection()

    def test_m1_reference_handoff_admits_published_fixture(self):
        self.assertEqual(FIXTURE, reference.FIXTURE)
        handoff = reference.verify_handoff(FIXTURE, self.selection)
        self.assertEqual(handoff["reference"]["pinned_commit"], self.selection.pinned_commit)
        self.assertEqual(handoff["scientific_m1_verdict"], "NOT_EVALUATED")
        self.assertIsNone(handoff["tolerances"])
        self.assertEqual(handoff["consumers"]["292"]["tolerances"], "NOT_PROVIDED")

    def test_m1_reference_negative_controls_are_rejected(self):
        recorded = reference.load(FIXTURE / "negative-controls.json")
        observed = reference.negative_controls(FIXTURE, self.selection)
        self.assertEqual(set(observed), set(recorded))
        for name, result in observed.items():
            self.assertEqual(result["state"], "REJECTED", name)
            self.assertEqual(result["message"], recorded[name]["message"], name)

    def test_m1_reference_support_is_rederived_from_11_2_trace(self):
        support = reference.load(FIXTURE / "geometry/support.json")
        heights = reference.load(FIXTURE / "initializer/heights.json")
        geometry = {m: row["original_geometry_sha256"] for m, row in support["members"].items()}
        trace = (FIXTURE / "trajectory/frozen-trace.txt").read_text(encoding="utf-8")
        self.assertEqual(reference.derive_support(trace, heights, geometry), support)
        self.assertEqual(support["query_count"], {"original": 128})
        for row in support["members"].values():
            self.assertEqual(row["bilinear_cells"], reference.WIND_PROBE_COLUMNS)

    def test_m1_reference_support_rejects_truncated_trace(self):
        support = reference.load(FIXTURE / "geometry/support.json")
        heights = reference.load(FIXTURE / "initializer/heights.json")
        geometry = {m: row["original_geometry_sha256"] for m, row in support["members"].items()}
        lines = (FIXTURE / "trajectory/frozen-trace.txt").read_text(encoding="utf-8").splitlines()
        with self.assertRaises(ValueError):
            reference.derive_support("\n".join(lines[:-1]), heights, geometry)

    @mock.patch.object(reference, "numpy_float32", binary32)
    def test_m1_reference_preflight_rejects_changed_command_semantics(self):
        case = reference.load(reference.ROOT / "fixtures/corpus/cases/M1-ERA5-DET-277.json")
        namelists = {name: reference.parse_namelist(
            (FIXTURE / f"trajectory/namelists/{name}.namelist").read_text(encoding="utf-8"))
            for name in reference.NAMELISTS}
        rows = reference.replay.index_trace(
            json.loads(line) for line in
            (FIXTURE / "trajectory/frozen-trace.txt").read_text(encoding="utf-8").splitlines())
        semantics = reference.preflight(case, namelists, rows, [])
        self.assertEqual(set(semantics["namelist_checks"].values()), {"PASS"})
        self.assertEqual(semantics["reader_members_sampled"], list(reference.M1_MEMBERS))
        for group, key, value in (("COMMAND", "LTURBULENCE", "1"), ("RELEASES", "MASS", "15.0000000"),
                                  ("COMMAND", "LSYNCTIME", "600")):
            changed = copy.deepcopy(namelists)
            section = "RELEASE" if group == "RELEASES" else group
            changed[group][section][key] = value
            with self.assertRaisesRegex(ValueError, "semantics differ from #277"):
                reference.preflight(case, changed, rows, [])

    def test_m1_reference_byte_identity_facts_are_current(self):
        recorded = reference.load(FIXTURE / "provenance/byte-identity-11.1.json")
        self.assertEqual(recorded, reference.byte_identity(FIXTURE))

    def test_m1_reference_successor_case_keeps_frozen_277(self):
        case = reference.load(FIXTURE / "case.json")
        frozen = reference.load(reference.FROZEN_RECEIPT)
        self.assertEqual(reference.digest(reference.ROOT / frozen["case_path"]), frozen["case_sha256"])
        self.assertEqual(case["supersedes"]["case_sha256"], frozen["case_sha256"])
        self.assertEqual(case["physical_options_sha256"], frozen["staged_options_sha256"])
        self.assertEqual(case["execution_profile"], reference.PROFILE)
        self.assertNotIn("missing_contracts", case)
        self.assertEqual(case["canonical_manifest"], reference.canonical_successor_case())
        self.assertEqual(reference.load(reference.ROOT / reference.CANONICAL_CASE)["case_id"], case["case_id"])

    def test_m1_reference_binary32_matches_numpy_float32(self):
        try:
            import numpy
        except ImportError:
            self.skipTest("numpy unavailable; the substitution is only exercised in CI")
        for value in (10.0, 0.1, 1e-7, 3.4028235e38, 49.99999999, -12.345678901):
            self.assertEqual(binary32(value), float(numpy.float32(value)))

    def test_m1_reference_canonical_successor_rejects_changed_physics(self):
        canonical = reference.load(reference.ROOT / reference.CANONICAL_CASE)
        canonical["release"]["inventory"]["quantity_kg"] += 1
        with tempfile.TemporaryDirectory() as scratch:
            changed = Path(scratch) / "changed.json"
            changed.write_text(json.dumps(canonical), encoding="utf-8")
            with mock.patch.object(reference, "CANONICAL_CASE", str(changed)):
                with self.assertRaisesRegex(ValueError, "differs from the frozen #277 manifest"):
                    reference.canonical_successor_case()


if __name__ == "__main__":
    unittest.main()
