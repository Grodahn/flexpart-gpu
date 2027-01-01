#!/usr/bin/env python3
"""Offline checks of the evaluator of the #650 device capture (needs numpy, no device)."""

import copy
from pathlib import Path
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import evaluate_release_device_650 as evaluator  # noqa: E402

ensemble = evaluator.ensemble
ROWS = 4096


class ReleaseDevice(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.device = ensemble.load(ensemble.FIXTURE / "device-registration.json")
        cls.addendum = ensemble.load(evaluator.ADDENDUM)
        cls.bound = cls.addendum["address_check"]["bound"]

    def capture(self, key=None, release_base=(0, 0, 2, 0), transport_base=(0, 0, 0, 0), stride=2):
        """Records of a device that uses these addresses."""
        key, ids = key or self.device["run_key"], np.arange(ROWS)
        release = evaluator.numbers(key, release_base, 1, ids)
        transport = evaluator.numbers(key, transport_base, stride, ids)
        return np.concatenate([release, release, transport], axis=1).astype("<f4")

    def check(self, records):
        return evaluator.check_addresses(records, self.device, self.bound)

    def metadata(self):
        key, base = self.device["run_key"], self.device["base_counter"]
        return {
            "particles": ROWS, "logical_ids": [0, ROWS - 1],
            "release": {"key": key, "process_base": [0, 0, 2, 0], "population": ROWS,
                        "production_shader_sha256": "a", "capture_shader_sha256": "b"},
            "transport": {"route": "encode_langevin_fused_gpu", "key": key, "base_counter": base,
                          "population": ROWS, "vertical_substeps": 4, "dt_seconds": 60.0,
                          "rho_grad_over_rho": 0.0, "state_equals_production_kernel": True,
                          "production_shader_sha256": "c", "observation": "d"},
        }

    def check_metadata(self, metadata):
        evaluator.check_metadata(metadata, self.device, self.addendum, ROWS)

    def test_philox_gives_the_known_answers_of_random123(self):
        for counter, key, expected in (
            ([0] * 4, [0] * 2, [0x6627E8D5, 0xE169C58D, 0xBC57AC4C, 0x9B00DBD8]),
            ([0xFFFFFFFF] * 4, [0xFFFFFFFF] * 2, [0x408F276D, 0x41C83B0E, 0xA20BC7C6, 0x6D5451FD]),
        ):
            self.assertEqual([int(word) for word in evaluator.philox(counter, key)], expected)

    def test_the_counter_carries_into_the_next_word(self):
        carried = evaluator.numbers([1, 2], [0xFFFFFFFF, 0xFFFFFFFF, 5, 0], 1, [1])
        np.testing.assert_array_equal(carried, evaluator.numbers([1, 2], [0, 0, 6, 0], 1, [0]))

    def test_the_registered_addresses_are_accepted(self):
        result = self.check(self.capture())
        for group in ("release", "transport"):
            self.assertEqual(result[group]["agreeing_rows"], ROWS)
            self.assertEqual(set(result[group]["rows_at_wrong_addresses"].values()), {0})

    def test_wrong_addresses_are_refused(self):
        records = self.capture()
        swapped = records.copy()
        swapped[:, 3:6], swapped[:, 6:9] = records[:, 6:9], records[:, 3:6]
        one_row = records.copy()
        one_row[17, 8] += 1e-4
        for name, wrong, group in (
            ("wrong key", self.capture(key=self.device["run_key"][::-1]), "release"),
            ("release counter", self.capture(release_base=(1, 0, 2, 0)), "release"),
            ("release domain of the positions", self.capture(release_base=(0, 0, 1, 0)), "release"),
            ("transport counter", self.capture(transport_base=(1, 0, 0, 0)), "transport"),
            ("transport stride", self.capture(stride=1), "transport"),
            ("release block in the transport", self.capture(transport_base=(0, 0, 2, 0), stride=1), "transport"),
            ("swapped groups", swapped, "release"),
            ("one changed row", one_row, "transport"),
        ):
            with self.subTest(name), self.assertRaisesRegex(ValueError, f"{group}: .* registered address"):
                self.check(wrong)

    def test_a_scaled_vertical_state_is_refused(self):
        records = self.capture()
        records[:, 2] *= 1.05
        with self.assertRaisesRegex(ValueError, "vertical state"):
            self.check(records)

    def test_missing_or_different_metadata_is_refused(self):
        self.check_metadata(self.metadata())
        complete = self.metadata()
        paths = [(name,) for name in ("particles", "logical_ids", "release", "transport")]
        paths += [(group, name) for group in ("release", "transport") for name in complete[group]]
        for path in paths:
            metadata = copy.deepcopy(complete)
            owner = metadata if len(path) == 1 else metadata[path[0]]
            del owner[path[-1]]
            with self.subTest(path), self.assertRaisesRegex(ValueError, "missing capture metadata"):
                self.check_metadata(metadata)
        for group, name, value in (("release", "key", [1, 2]), ("release", "process_base", [0, 0, 1, 0]),
                                   ("transport", "base_counter", [1, 0, 0, 0]),
                                   ("transport", "vertical_substeps", 2), ("transport", "route", "probe"),
                                   ("transport", "state_equals_production_kernel", False)):
            metadata = copy.deepcopy(complete)
            metadata[group][name] = value
            with self.subTest(name), self.assertRaisesRegex(ValueError, f"capture metadata {group}.{name}"):
                self.check_metadata(metadata)

    def test_changed_release_columns_are_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            old, new = Path(folder, "old.raw"), Path(folder, "new.raw")
            records = self.capture()
            records.tofile(old)
            changed = records.copy()
            changed[:, 6:] = 0
            changed.tofile(new)
            digest = ensemble.sha256(old)
            self.assertFalse(evaluator.check_release_columns(new, old, digest)["equal_transport_columns"])
            changed[3, 0] = np.nextafter(changed[3, 0], np.float32(9))
            changed.tofile(new)
            with self.assertRaisesRegex(ValueError, "state or release numbers"):
                evaluator.check_release_columns(new, old, digest)
            with self.assertRaisesRegex(ValueError, "retained raw file"):
                evaluator.check_release_columns(old, new, digest)


if __name__ == "__main__":
    unittest.main()
