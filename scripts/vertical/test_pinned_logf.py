#!/usr/bin/env python3
"""Offline controls for the committed ``logf`` words of #424."""
from argparse import Namespace
import json
from pathlib import Path
import shutil
import tempfile
import unittest

import pinned_logf


class PinnedLogf(unittest.TestCase):
    def copy(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        return Path(shutil.copytree(pinned_logf.FIXTURE, Path(directory.name) / "fixture"))

    def rejects(self, message, fixture):
        with self.assertRaisesRegex(ValueError, message):
            pinned_logf.verify(Namespace(fixture=fixture))

    def test_committed_words_verify(self):
        pinned_logf.verify(Namespace(fixture=pinned_logf.FIXTURE))

    def test_list_covers_every_interval_edge_and_one(self):
        words = set(pinned_logf.interval_arguments())
        first, size = pinned_logf.FIRST_INTERVAL, pinned_logf.INTERVAL_WORDS
        for interval in range(pinned_logf.INTERVALS):
            self.assertLessEqual({first + interval * size, first + (interval + 1) * size - 1}, words)
        self.assertLessEqual({0x3F7FFFFF, 0x3F800000, 0x3F800001}, words)

    def test_changed_word_is_rejected(self):
        for name in ("m1-ratios.bin", "table-intervals.bin"):
            fixture = self.copy()
            data = bytearray((fixture / name).read_bytes())
            data[4] ^= 1
            (fixture / name).write_bytes(data)
            self.rejects("changed list", fixture)

    def test_consistent_but_foreign_m1_word_is_rejected(self):
        fixture = self.copy()
        data = bytearray((fixture / "m1-ratios.bin").read_bytes())
        data[4] ^= 1
        (fixture / "m1-ratios.bin").write_bytes(data)
        report = json.loads((fixture / "report.json").read_bytes())
        output = pinned_logf.pack(pinned_logf.unpack(bytes(data))[1::2])
        report["lists"]["m1-ratios.bin"] |= {"sha256": pinned_logf.digest(data),
                                             "output_sha256": pinned_logf.digest(output)}
        (fixture / "report.json").write_text(json.dumps(report), encoding="utf-8")
        self.rejects("differs from the #313 observations", fixture)

    def test_foreign_image_is_rejected(self):
        fixture = self.copy()
        report = json.loads((fixture / "report.json").read_bytes())
        report["image"]["config_id"] = "sha256:" + "0" * 64
        (fixture / "report.json").write_text(json.dumps(report), encoding="utf-8")
        self.rejects("another image", fixture)


if __name__ == "__main__":
    unittest.main()
