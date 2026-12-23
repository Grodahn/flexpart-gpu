#!/usr/bin/env python3
"""Negative controls for the mass-ledger source crosswalk, on a small Git repository."""
from pathlib import Path
import subprocess
import tempfile
import unittest

import check_mass_ledger_reference as ledger


class MassLedgerReferenceTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.checkout = Path(directory.name)
        (self.checkout / "src").mkdir()
        (self.checkout / "src/a.f90").write_bytes(b"first\ncall wetdepo\n")
        self.git("init", "-q")
        self.git("add", ".")
        self.git("-c", "user.name=t", "-c", "user.email=t@example.org", "commit", "-qm", "source")
        self.revision = self.git("rev-parse", "HEAD")
        self.anchor = ["a.f90", self.git("rev-parse", "HEAD:src/a.f90"), 2, "call wetdepo"]

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.checkout), *args], text=True).strip()

    def check(self, anchors, revision=None):
        return ledger.check({"revision": revision or self.revision, "reference_anchors": anchors},
                            self.checkout, self.revision)

    def test_exact_anchor_passes(self):
        self.assertEqual(self.check([self.anchor]), 1)

    def test_wrong_revision_blob_line_statement_or_empty_list_fails(self):
        name, blob, line, statement = self.anchor
        for anchors, revision in (([self.anchor], "0" * 40), ([], None), ([[name, "0" * 40, line, statement]], None),
                                  ([[name, blob, 1, statement]], None), ([[name, blob, 3, statement]], None),
                                  ([[name, blob, line, "call drydepo"]], None)):
            with self.subTest(anchors=anchors, revision=revision), self.assertRaises(ValueError):
                self.check(anchors, revision)


if __name__ == "__main__":
    unittest.main()
