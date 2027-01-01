#!/usr/bin/env python3
"""Check grouping accounting and rejection of altered trace events."""

from dataclasses import replace
import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from execution_grouping_825 import (
    EventTrace, Lane, merge_small_bins, ordered_digest, ordering, read_trace, score, spearman,
)


FIRST_STEP = (
    b"630:I 1 0 6 4500 30 0 1 0.001 9999 0.3 0 50\n"
    b"630:S 1 0 0 1 6\n"
    b"630:T 1 4 1.5 30 50 12\n"
    b"630:R 1 3 1\n"
    b"630:N 1 0 6 6 4500 30 0 1 0.001 9999 0.3 0 51 0 1 0 17\n"
)


def lane(particle, proposal, substeps):
    events = hashlib.sha256(bytes([particle])).digest()
    return Lane(particle, proposal, 50.0, 100.0, 99.0, substeps, events)


class ExecutionGrouping(unittest.TestCase):
    def test_digest_tracks_event_sequence_independently_of_order(self):
        lanes = {1: lane(1, 150, 8), 2: lane(2, 60, 20)}
        digest = ordered_digest(lanes, [1, 2])
        self.assertEqual(digest, ordered_digest(lanes, [2, 1]))
        for invalid in ([1, 1], [1], [1, 2, 3]):
            with self.assertRaisesRegex(ValueError, "lost or duplicated"):
                ordered_digest(lanes, invalid)
        changed = {**lanes, 1: replace(lanes[1], events=lanes[2].events)}
        self.assertNotEqual(digest, ordered_digest(changed, [1, 2]))
        with self.assertRaisesRegex(ValueError, "reassigned"):
            ordered_digest({1: lanes[2], 2: lanes[1]}, [1, 2])

    def test_tail_and_hindsight_sort_use_same_work(self):
        lanes = {1: lane(1, 40, 4), 2: lane(2, 200, 20), 3: lane(3, 80, 8)}
        digest = ordered_digest(lanes, [1, 2, 3])
        baseline = score([lanes], [digest], "A", 1, 2, "control")
        oracle = score([lanes], [digest], "oracle", 1, 2, "control")
        ascending = score([lanes], [digest], "oracle_ascending", 1, 2, "control")
        self.assertEqual(baseline["tail_lane_slots"], 1)
        self.assertEqual(baseline["padded_substep_slots"], 56)
        self.assertEqual(oracle["padded_substep_slots"], 48)
        self.assertEqual(ascending["padded_substep_slots"], 56)
        self.assertEqual(ordering(lanes, "D_exact", 2, "control"), [[2, 3, 1]])
        self.assertAlmostEqual(baseline["useful_lane_fraction"], 32 / 56, places=7)
        self.assertEqual(score([lanes], [digest], "A", 1, 4, "control")["padded_substep_slots"], 80)

    def test_regrouping_does_not_read_future_proposals(self):
        first = {1: lane(1, 150, 4), 2: lane(2, 150, 4),
                 3: lane(3, 30, 20), 4: lane(4, 30, 20)}
        second = {1: lane(1, 150, 4), 2: lane(2, 30, 20),
                  3: lane(3, 150, 4), 4: lane(4, 30, 20)}
        intervals = [first, second]
        digests = [ordered_digest(lanes, list(lanes)) for lanes in intervals]
        initial = score(intervals, digests, "D_exact", 2, 2, "control")
        refreshed = score(intervals, digests, "D_exact", 1, 2, "control")
        self.assertEqual(initial["padded_by_interval"], [48, 80])
        self.assertEqual(refreshed["padded_by_interval"], [48, 48])
        self.assertEqual((initial["index_entries_built"], refreshed["index_entries_built"]), (4, 8))

    def test_bin_merge_and_tied_ranks(self):
        self.assertEqual(merge_small_bins([[5], [2, 3], [4, 6, 8], [1]], 3),
                         [[2, 3, 5], [1, 4, 6, 8]])
        self.assertEqual(merge_small_bins([[2], [1]], 3), [[1, 2]])
        self.assertEqual(spearman([1, 1, 3], [9, 9, 0]), -1.0)
        self.assertIsNone(spearman([1, 1, 1], [9, 9, 0]))

    def test_trace_binds_entry_height_and_rejects_bad_current_profile(self):
        trace = EventTrace()
        for line in FIRST_STEP.splitlines(keepends=True):
            trace.record(line)
        self.assertEqual(trace.entry_proposals[0, 1], 6)
        self.assertEqual(trace.entry_z[0, 1], 50.0)
        trace.record(b"630:S 1 0 6 1 6\n")
        trace.record(b"630:T 1 4 1.5 30 51 20\n")
        with self.assertRaisesRegex(ValueError, "Nonconstant outer profile"):
            trace.record(b"630:N 1 0 12 6 4400 30 0 1 0.001 9999 0.3 0 52 0 1 0 25\n")
        with self.assertRaisesRegex(ValueError, "Unregistered observer event"):
            trace.record(b"630:A 1 0 12 288\n")

    def test_changed_valid_row_fails_the_archive_binding(self):
        with TemporaryDirectory() as directory:
            path = Path(directory)
            with ZipFile(path / "case-original-trace.zip", "w") as archive:
                archive.writestr("case/observer/trace.txt", FIRST_STEP.replace(b" 50 12", b" 51 12"))
            with self.assertRaisesRegex(ValueError, "Changed trace bytes"):
                read_trace(path, "case", hashlib.sha256(FIRST_STEP).hexdigest())


if __name__ == "__main__":
    unittest.main()
