"""Controls for the 11.1 -> 11.2 source re-trace of original-derived crosswalks (#322)."""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oracle_source_retrace as retrace  # noqa: E402
from oracle_reference import resolve_reference  # noqa: E402


class MapRangeTests(unittest.TestCase):
    OLD = ["a", "b", "c", "d", "e"]

    def test_identical_lines_are_unchanged(self):
        self.assertEqual(retrace.map_range(self.OLD, self.OLD, 2, 4)["status"], "UNCHANGED")

    def test_shifted_lines_are_moved_with_new_positions(self):
        result = retrace.map_range(self.OLD, ["x", "y", *self.OLD], 2, 3)
        self.assertEqual((result["status"], result["lines_11_2"]), ("MOVED", [4, 5]))

    def test_edited_lines_are_changed_with_a_diff(self):
        result = retrace.map_range(self.OLD, ["a", "b", "C", "d", "e"], 2, 4)
        self.assertEqual(result["status"], "CHANGED")
        self.assertEqual(result["lines_11_2"], [2, 4])
        self.assertIn("-c", result["diff"])
        self.assertIn("+C", result["diff"])

    def test_range_outside_the_cited_file_fails(self):
        for first, last in ((0, 1), (3, 2), (5, 6)):
            with self.subTest(first=first, last=last), self.assertRaises(retrace.RetraceError):
                retrace.map_range(self.OLD, self.OLD, first, last)


class SuccessorAuditTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.copies = {}
        for name in ("LEDGER_V2", "STOP_MATRIX_V2", "DEPOSITION_V2"):
            copy = Path(directory.name) / f"{name}.json"
            shutil.copy(getattr(retrace, name), copy)
            self.copies[name] = copy
            patcher = patch.object(retrace, name, copy)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.report = json.loads(retrace.REPORT.read_bytes())

    def mutate(self, name, change):
        document = json.loads(self.copies[name].read_text())
        change(document)
        self.copies[name].write_text(json.dumps(document))

    def test_committed_successors_match_the_report(self):
        counts = retrace.audit_successors(self.report)
        self.assertEqual(set(counts), {"PHYS-LEDGER-038", "PHYS-STOP-203", "PHYS-DEPO-INV-114"})

    def test_stale_or_unbound_successors_fail(self):
        legacy = resolve_reference("historical", version="11.1", root=retrace.ROOT).pinned_commit
        cases = {
            "ledger revision": ("LEDGER_V2", lambda d: d.update(revision=legacy)),
            "ledger line": ("LEDGER_V2", lambda d: d["reference_anchors"][0].__setitem__(2, 1)),
            "stop line": ("STOP_MATRIX_V2", lambda d: d["source_anchors"][0].update(lines=[1, 1])),
            "stop truncated": ("STOP_MATRIX_V2", lambda d: d["source_anchors"].pop()),
            "deposition citation": ("DEPOSITION_V2", lambda d: d.update(
                rows=json.loads(json.dumps(d["rows"]).replace("_mod.f90:", "_mod.f90:1", 1)))),
            "deposition decision": ("DEPOSITION_V2", lambda d: d["retrace_decisions"].pop()),
        }
        for label, (name, change) in cases.items():
            with self.subTest(label):
                shutil.copy(self.copies[name], self.copies[name].with_suffix(".bak"))
                self.mutate(name, change)
                with self.assertRaises((retrace.RetraceError, KeyError)):
                    retrace.audit_successors(self.report)
                shutil.copy(self.copies[name].with_suffix(".bak"), self.copies[name])

    def test_changed_anchor_requires_a_redecided_meaning(self):
        changed = [row["anchor"] for row in self.report["families"]["PHYS-STOP-203"]["anchors"]
                   if row["status"] == "CHANGED"]
        self.assertEqual(changed, ["settling.inputs"])
        legacy = json.loads(retrace.STOP_MATRIX.read_text())
        old = next(a for a in legacy["source_anchors"] if a["id"] == "settling.inputs")

        def revert(document):
            anchor = next(a for a in document["source_anchors"] if a["id"] == "settling.inputs")
            anchor.update(tokens=old["tokens"], meaning=old["meaning"])

        self.mutate("STOP_MATRIX_V2", revert)
        with self.assertRaises(retrace.RetraceError):
            retrace.audit_successors(self.report)

    def test_report_bound_to_another_revision_fails(self):
        self.report["target"]["commit"] = "0" * 40
        with self.assertRaises(retrace.RetraceError):
            retrace.audit_successors(self.report)


if __name__ == "__main__":
    unittest.main()
