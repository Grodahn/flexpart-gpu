#!/usr/bin/env python3
"""The #323 seed instrument is rejected for the ETEX release, and wrong evidence fails (#362)."""

import copy
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))

import seed_qualification as seeds  # noqa: E402
import write_oracle_run_manifest as writer  # noqa: E402


def rewrite(path, change):
    """Change one JSON file in the temporary evidence."""
    data = json.loads(path.read_bytes())
    change(data)
    path.write_text(json.dumps(data), encoding="utf-8")


class SeedQualification(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.record = json.loads(seeds.RECORD.read_bytes())
        cls.report = json.loads((seeds.PROOF / "report.json").read_bytes())
        cls.bindings = seeds.expected_bindings(cls.report)

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.evidence = Path(folder.name) / "evidence"
        with zipfile.ZipFile(seeds.PROOF / "evidence.zip") as archive:
            archive.extractall(self.evidence)

    def derive(self, record=None):
        return seeds.derive(self.evidence, record or self.record, self.bindings, self.report["call_sites"])

    def test_committed_evidence_rejects_the_unchanged_instrument(self):
        result = seeds.verify()["result"]
        self.assertEqual(result["decision"], "REJECTED")
        self.assertEqual(result["uncontrolled_consumers"], ["initialise_mod.f90:releaseparticles(z)"])
        failed = [name for name, passed in result["criteria"].items() if not passed]
        self.assertEqual(failed, ["every_effective_random_draw_follows_the_identity"])
        release = result["observed"]["resolved_release"]
        self.assertEqual(release["native_header"],
                         {"start_s": 0, "end_s": 42300, "particles": 10000, "mass_kg": 340.0})
        self.assertEqual((release["cumulative_particles_by_second"][0], release["cumulative_particles_by_second"][-1]),
                         ([0, 106], [42300, 10000]))

    def test_case_stays_blocked(self):
        with self.assertRaisesRegex(ValueError, "not admitted"):
            seeds.require_admitted()
        with self.assertRaises((ValueError, FileNotFoundError)):
            writer.require_seedable_case(seeds.ROOT, seeds.CASE, self.bindings["selection"])

    def test_altered_decision_is_rejected(self):
        for key, value in (("decision", "ADMITTED"), ("uncontrolled_consumers", [])):
            record = dict(copy.deepcopy(self.record), **{key: value})
            with self.subTest(key), self.assertRaisesRegex(ValueError, "recorded decision"):
                seeds.verify(record)

    def test_claimed_control_of_the_release_draw_contradicts_the_native_runs(self):
        record = copy.deepcopy(self.record)
        entry, = (item for item in record["rng_call_surface"] if item["routine"] == "releaseparticles(z)")
        entry["follows_identity"] = True
        with self.assertRaisesRegex(ValueError, "disagree"):
            self.derive(record)

    def test_incomplete_call_surface_is_rejected(self):
        surface = self.record["rng_call_surface"]
        for changed in (surface[1:], [*surface, surface[0]]):
            with self.assertRaisesRegex(ValueError, "call surface differs|named twice"):
                seeds.audit_surface(changed, self.report["call_sites"])

    def test_changed_configuration_or_weather_is_rejected(self):
        for group, name in (("options_sha256", "RELEASES"), ("weather_source_sha256", "era5-surface-19941023-24.npz")):
            record = copy.deepcopy(self.record)
            record["inputs"][group][name] = "0" * 64
            with self.subTest(name), self.assertRaisesRegex(ValueError, "admission record"):
                seeds.check_record(record)
            with self.subTest(name), self.assertRaisesRegex(ValueError, "consumed inputs differ"):
                self.derive(record)

    def test_other_reference_or_executable_is_rejected(self):
        for path in (("pinned_commit",), ("environment",), ("contract_sha256",), ("docker_image_id",),
                     ("instrument", "executable_sha256")):
            report = copy.deepcopy(self.report)
            target = report
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = "0" * 64
            with self.subTest(path), self.assertRaisesRegex(ValueError, "evidence belongs"):
                seeds.expected_bindings(report)

    def test_receipt_of_another_revision_is_rejected(self):
        rewrite(self.evidence / "1/run_manifest.json",
                lambda data: data["oracle"].__setitem__("pinned_commit", "0" * 40))
        with self.assertRaises(ValueError):
            self.derive()

    def test_missing_or_changed_native_output_is_rejected(self):
        header = self.evidence / "1/raw/header"
        original = header.read_bytes()
        header.write_bytes(original + b" ")
        with self.assertRaisesRegex(ValueError, "native output"):
            self.derive()
        header.unlink()
        with self.assertRaisesRegex(ValueError, "native output"):
            self.derive()

    def test_missing_or_unregistered_run_is_rejected(self):
        shutil.copytree(self.evidence / "10", self.evidence / "11")
        with self.assertRaisesRegex(ValueError, "unregistered run"):
            self.derive()
        shutil.rmtree(self.evidence / "11")
        shutil.rmtree(self.evidence / "10")
        with self.assertRaisesRegex(ValueError, "missing"):
            self.derive()

    def test_run_of_another_identity_is_rejected(self):
        shutil.rmtree(self.evidence / "2")
        shutil.copytree(self.evidence / "1", self.evidence / "2")
        with self.assertRaisesRegex(ValueError, "another case, realization or build"):
            self.derive()

    def test_accepted_invalid_identity_is_rejected(self):
        rewrite(self.evidence / "rejections/1.json", lambda data: data.__setitem__("exit_code", 0))
        with self.assertRaisesRegex(ValueError, "was not rejected"):
            self.derive()

    def test_changed_release_heights_are_rejected(self):
        rewrite(self.evidence / "release-heights.json", lambda data: data.__setitem__(0, data[0] + 1))
        with self.assertRaisesRegex(ValueError, "release heights"):
            self.derive()

    def test_changed_archive_is_rejected(self):
        with mock.patch.object(seeds, "digest", side_effect=lambda path: (
                "0" * 64 if Path(path).suffix == ".zip" else seeds.hashlib.sha256(Path(path).read_bytes()).hexdigest())):
            with self.assertRaisesRegex(ValueError, "archive changed"):
                seeds.verify()


class ReleaseStream(unittest.TestCase):
    def test_replica_matches_the_minimal_standard_generator(self):
        # Park and Miller (1988): 10,000 steps from 1 give 1043618065.
        state = 1
        for _ in range(10000):
            state = 16807 * state % 2147483647
        self.assertEqual(state, 1043618065)
        heights = seeds.release_heights(1000)
        self.assertTrue(all(5 <= height < 15 for height in heights))
        self.assertAlmostEqual(sum(heights) / len(heights), 10, delta=0.3)

    def test_order_check_detects_other_heights(self):
        log = "Time: 0 seconds. Total spawned: 50 alive: 50"
        heights = seeds.release_heights(50)
        with mock.patch.object(seeds, "spawned", return_value={0: 20, 900: 50}):
            self.assertTrue(seeds.follows_fixed_stream(heights, log))
            self.assertFalse(seeds.follows_fixed_stream([*heights[1:], heights[0]], log))


if __name__ == "__main__":
    unittest.main()
