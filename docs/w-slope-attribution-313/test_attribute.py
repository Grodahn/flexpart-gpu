#!/usr/bin/env python3
"""Offline replay and fail-closed controls for the #313 attribution evidence."""

from copy import deepcopy
import json
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import attribute  # noqa: E402

MEMBER = attribute.MEMBERS[0]

# logf of glibc 2.28 and later, from the MIT-licensed ARM optimized-routines (math/logf.c):
# 1/c per table interval and the cubic coefficients. log(c) is -log(1/c) in binary64.
LOGF_INVERSE = np.array([float.fromhex(word) for word in """
    0x1.661ec79f8f3bep+0 0x1.571ed4aaf883dp+0 0x1.49539f0f010bp+0 0x1.3c995b0b80385p+0
    0x1.30d190c8864a5p+0 0x1.25e227b0b8eap+0 0x1.1bb4a4a1a343fp+0 0x1.12358f08ae5bap+0
    0x1.0953f419900a7p+0 0x1p+0 0x1.e608cfd9a47acp-1 0x1.ca4b31f026aap-1
    0x1.b2036576afce6p-1 0x1.9c2d163a1aa2dp-1 0x1.886e6037841edp-1 0x1.767dcf5534862p-1""".split()])
LOGF_CUBIC = [float.fromhex(word) for word in
              ("-0x1.00ea348b88334p-2", "0x1.5575b0be00b6ap-2", "-0x1.ffffef20a4123p-2")]


def glibc_logf(values):
    """Evaluate the algorithm for positive normal values without fused multiply-add."""
    bits = values.view("<u4").astype(np.int64)
    offset = bits - 0x3F330000
    interval, exponent = (offset >> 19) % 16, offset >> 23
    reduced = (bits - (exponent << 23)).astype("<u4").view("<f4").astype(np.float64)
    r = reduced * LOGF_INVERSE[interval] - 1.0
    base = exponent * float.fromhex("0x1.62e42fefa39efp-1") - np.log(LOGF_INVERSE)[interval]
    tail = LOGF_CUBIC[0] * (r * r) + (LOGF_CUBIC[1] * r + LOGF_CUBIC[2])
    return (tail * (r * r) + (base + r)).astype(np.float32)


class AttributionControls(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.report, cls.raw, _ = attribute.fixture_streams(attribute.FIXTURE)
        data = attribute.archives()
        cls.frozen = attribute.frozen_streams(data)[MEMBER]
        cls.pair = attribute.operands(data)[MEMBER]
        cls.probe = attribute.original_probe(cls.raw[MEMBER]["probe"])

    def check(self, pair=None, **changes):
        attribute.check_original(MEMBER, self.frozen, self.pair if pair is None else pair, self.probe | changes)

    def rejects(self, message, action):
        with self.assertRaisesRegex(attribute.AttributionError, message):
            action()

    def test_committed_report_reproduces_from_raw_words(self):
        attribute.verify(SimpleNamespace(fixture=attribute.FIXTURE))
        baseline = self.report["findings"]["baseline"]
        self.assertEqual({name: row["over_limit"] for name, row in baseline.items()},
                         {"full_w": 100, "x_slope": 90, "y_slope": 54, "zero_slope_w": 0})

    def test_unchanged_operands_replay_the_original_routine(self):
        self.check()

    def test_wrong_neighbor_is_rejected(self):
        genuine = attribute.stencil

        def swapped(column):
            center, east, west, north, south = genuine(column)
            return [center, north, south, east, west]

        with mock.patch.object(attribute, "stencil", swapped):
            self.rejects("slope replay differs", self.check)

    def test_wrong_native_index_is_rejected(self):
        genuine = attribute.slope_stages

        def shifted(heights, column, *rest):
            heights = heights.copy()
            for cell in attribute.stencil(column)[1:]:
                heights[cell] = np.roll(heights[cell], 1)
            return genuine(heights, column, *rest)

        with mock.patch.object(attribute, "slope_stages", shifted):
            self.rejects("slope replay differs", self.check)

    def test_heights_above_sea_level_are_rejected(self):
        genuine = attribute.scenario_operands

        def above_sea_level(*arguments):
            heights, target = genuine(*arguments)
            terrain = np.arange(len(attribute.CELLS), dtype="<f4")[:, None] * 50
            return heights + terrain - terrain[attribute.stencil(arguments[3])[0]], target

        with mock.patch.object(attribute, "scenario_operands", above_sea_level):
            self.rejects("slope replay differs", self.check)

    def test_missing_cosine_is_rejected(self):
        metric = self.probe["metric"].copy()
        metric[6:] = 1
        self.rejects("slope replay differs", lambda: self.check(metric=metric))

    def test_wrong_slope_sign_is_rejected(self):
        runs = self.probe["runs"].copy()
        runs[1:, :, 6] *= -1
        self.rejects("slope replay differs", lambda: self.check(runs=runs))

    def test_changed_original_or_device_word_is_rejected(self):
        runs = self.probe["runs"].copy()
        runs[0, 0, 5, 40] = np.nextafter(runs[0, 0, 5, 40], np.float32(1))
        self.rejects("original baseline", lambda: self.check(runs=runs))
        raw = deepcopy(self.raw)
        matrix = np.frombuffer(raw[MEMBER]["matrix"], "<f4").copy().reshape(32, 4, 6, attribute.LEVELS)
        matrix[attribute.ALL, 0, 3, 40] *= -1
        raw[MEMBER]["matrix"] = matrix.tobytes()
        self.rejects("differs from the production output", lambda: attribute.derive(raw))

    def test_changed_logarithm_is_rejected(self):
        raw = deepcopy(self.raw)
        thermo = np.frombuffer(raw[MEMBER]["thermo"], "<f4").copy().reshape(12, attribute.STATE_WORDS)
        thermo[0, 4 + attribute.LOG_PRESSURE * attribute.LEVELS + 1] *= np.float32(1.001)
        raw[MEMBER]["thermo"] = thermo.tobytes()
        self.rejects("height replay is not exact", lambda: attribute.derive(raw))

    def test_missing_foreign_or_nonfinite_stream_is_rejected(self):
        raw = deepcopy(self.raw)
        del raw[MEMBER]["trace"]
        self.rejects("incomplete raw evidence", lambda: attribute.derive(raw))
        self.rejects("incomplete stream", lambda: attribute.original_probe(self.raw[MEMBER]["probe"][:-4]))
        self.rejects("incomplete stream",
                     lambda: attribute.original_probe(np.float32("nan").tobytes() + self.raw[MEMBER]["probe"][4:]))
        raw = deepcopy(self.raw)
        raw[MEMBER]["probe"] = raw[attribute.MEMBERS[1]]["probe"]
        self.rejects("changed", lambda: attribute.derive(raw))

    def test_changed_archive_or_report_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory)
            for name in ("report.json", "observations.zip"):
                shutil.copy(attribute.FIXTURE / name, fixture / name)
            report = deepcopy(self.report)
            report["findings"]["baseline"]["full_w"]["over_limit"] = 99
            (fixture / "report.json").write_text(json.dumps(report))
            self.rejects("report differs", lambda: attribute.verify(SimpleNamespace(fixture=fixture)))
            with (fixture / "observations.zip").open("ab") as stream:
                stream.write(b"\\0")
            self.rejects("hash mismatch", lambda: attribute.verify(SimpleNamespace(fixture=fixture)))

    def test_decimal_text_rounds_once(self):
        example = self.report["humidity_rounding"]["only_virtual_temperature_change"]
        once, twice = attribute.nearest_direct(example["decimal"]), np.float32(float(example["decimal"]))
        self.assertEqual((float(once), float(twice)),
                         (example["candidate_direct"], example["original_through_binary64"]))
        self.assertEqual(np.nextafter(once, np.float32(1)), twice)

    def test_glibc_algorithm_reproduces_every_original_logarithm(self):
        for member in attribute.MEMBERS:
            state = attribute.original_probe(self.raw[member]["probe"])["state"]
            pressure, tv = state[:, attribute.PRESSURE], state[:, attribute.TV]
            for ratio, lane in ((pressure[:, :-1] / pressure[:, 1:], attribute.LOG_PRESSURE),
                                (tv[:, 1:] / tv[:, :-1], attribute.LOG_TV)):
                np.testing.assert_array_equal(glibc_logf(ratio.ravel()), state[:, lane, 1:].ravel())


if __name__ == "__main__":
    unittest.main()
