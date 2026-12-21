#!/usr/bin/env python3
"""Fail-closed controls for the #373 M1 source rehash (no data root required)."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

import rehash_m1_source_11_2 as source


class SourceRehashTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.root = Path(self.directory.name)
        payload = b"GRIB member"
        (self.root / "reader/1994102321").mkdir(parents=True)
        (self.root / "reader/1994102321/complete.grib").write_bytes(payload)
        self.preflight = self.root / "preflight.json"
        self.preflight.write_text(json.dumps({"original_reader_members": {
            "1994102321": {"complete.grib": hashlib.sha256(payload).hexdigest()}}}), encoding="utf-8")

    def tearDown(self):
        self.directory.cleanup()

    def test_matching_member_passes(self):
        self.assertEqual(source.rehash(self.root / "reader", self.preflight)["state"], "PASS")

    def test_changed_byte_fails(self):
        (self.root / "reader/1994102321/complete.grib").write_bytes(b"GRIB membex")
        self.assertEqual(source.rehash(self.root / "reader", self.preflight)["state"], "FAIL")

    def test_missing_member_fails(self):
        (self.root / "reader/1994102321/complete.grib").unlink()
        result = source.rehash(self.root / "reader", self.preflight)
        self.assertEqual(result["state"], "FAIL")
        self.assertIsNone(result["members"][0]["sha256"])

    def test_empty_preregistration_fails(self):
        self.preflight.write_text(json.dumps({"original_reader_members": {}}), encoding="utf-8")
        self.assertEqual(source.rehash(self.root / "reader", self.preflight)["state"], "FAIL")

    def test_committed_preflight_preregisters_four_members(self):
        members = json.loads(source.PREFLIGHT.read_text(encoding="utf-8"))["original_reader_members"]
        self.assertEqual(sorted(members), ["1994102321", "1994102400", "1994102403", "1994102406"])


if __name__ == "__main__":
    unittest.main()
