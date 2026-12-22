#!/usr/bin/env python3
"""Selection and admission controls of the shared M1 reference binding (#374)."""

import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

import m1_selection as selection

REFERENCE = selection.ROOT / "fixtures/etex/m1-reference-11.2-v1"
REBASELINE = selection.ROOT / "fixtures/etex/m1-rebaseline-11.2-v1"


class SelectionTests(unittest.TestCase):
    def test_unset_selects_11_2_and_both_releases_are_explicit(self):
        with mock.patch.dict(os.environ):
            os.environ.pop(selection.ENVIRONMENT, None)
            self.assertEqual(selection.selected(), "11.2")
            for release in selection.RELEASES:
                os.environ[selection.ENVIRONMENT] = release
                self.assertEqual(selection.selected(), release)
                self.assertEqual(selection.choose("old", "new"), {"11.1": "old", "11.2": "new"}[release])
        self.assertEqual([selection.case_id(r) for r in selection.RELEASES], ["M1-ERA5-DET-277", "M1-ERA5-DET-320"])
        self.assertNotEqual(*(selection.pinned_commit(r) for r in selection.RELEASES))

    def test_invalid_selection_fails_closed(self):
        for value in ("", "11", "11.2 ", "v11.2", "11.3", "target"):
            with self.subTest(value=value), mock.patch.dict(os.environ, {selection.ENVIRONMENT: value}):
                with self.assertRaisesRegex(ValueError, "unsupported FLEXPART_270_REFERENCE"):
                    selection.selected()


class AdmissionTests(unittest.TestCase):
    def copy(self, source, directory):
        return Path(shutil.copytree(source, Path(directory) / source.name))

    def test_admits_the_320_receipt_and_the_325_mismatch(self):
        manifest = selection.admit_reference(REFERENCE)
        self.assertEqual(manifest["oracle"]["pinned_commit"], selection.pinned_commit("11.2"))
        handoff = selection.admit_rebaseline(REBASELINE, REFERENCE)
        self.assertEqual((handoff["input_equivalence_verdict"], handoff["scientific_m1_verdict"]),
                         ("INPUT_MISMATCH", "NOT_ACCEPTED"))

    def test_changed_or_missing_artifacts_fail_closed(self):
        for source, name in ((REFERENCE, "trajectory/frozen-trace.txt"), (REFERENCE, "preflight-11.2.json"),
                             (REBASELINE, "candidate/trajectory-288.json")):
            for missing in (False, True):
                with self.subTest(name=name, missing=missing), tempfile.TemporaryDirectory() as temp:
                    fixture = self.copy(source, temp)
                    if missing:
                        (fixture / name).unlink()
                    else:
                        (fixture / name).write_bytes((fixture / name).read_bytes() + b"\n")
                    paths = (fixture, REFERENCE) if source == REBASELINE else (REBASELINE, fixture)
                    with self.assertRaises((ValueError, OSError)):
                        selection.admit_rebaseline(*paths)

    def test_foreign_reference_or_changed_verdict_is_refused(self):
        accepted = selection.load

        def foreign(path):
            document = accepted(path)
            if Path(path) == REBASELINE / "run-manifest.json":
                document["executions"][0]["inputs_sha256"]["reference/m1-reference-11.2-v1/handoff.json"] = "0" * 64
            return document
        with mock.patch.object(selection, "load", foreign):
            with self.assertRaisesRegex(ValueError, "do not consume this #320 reference"):
                selection.admit_rebaseline(REBASELINE, REFERENCE)

        def upgraded(path):
            document = accepted(path)
            if Path(path) == REBASELINE / "handoff.json":
                document["input_equivalence_verdict"] = "INPUT_EQUIVALENT"
            return document
        with mock.patch.object(selection, "load", upgraded):
            with self.assertRaisesRegex(ValueError, "verdict changed"):
                selection.admit_rebaseline(REBASELINE, REFERENCE)
        self.assertEqual(json.loads((REBASELINE / "handoff.json").read_bytes())["input_equivalence_verdict"],
                         "INPUT_MISMATCH")


if __name__ == "__main__":
    unittest.main()
