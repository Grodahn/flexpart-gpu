#!/usr/bin/env python3
"""Seed instrument 1 is rejected for the ETEX release (#362), version 2 is admitted (#444), wrong evidence fails."""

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


class ReleaseInstrument(unittest.TestCase):
    """Version 2 with one shared copy of the evidence; each test restores what it changes."""

    @classmethod
    def setUpClass(cls):
        _, path, cls.proof = seeds.CAMPAIGNS[2]
        cls.record = json.loads(path.read_bytes())
        cls.report = json.loads((cls.proof / "report.json").read_bytes())
        cls.bindings = seeds.expected_bindings(cls.report)
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.evidence = Path(folder.name) / "evidence"
        with zipfile.ZipFile(cls.proof / "evidence.zip") as archive:
            archive.extractall(cls.evidence)

    def load(self, label, source=None, bindings=None):
        """Load a private copy of one run, optionally the files of another run."""
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        folder = Path(temporary.name)
        shutil.copytree(self.evidence / (source or label), folder / label)
        shutil.copyfile(self.evidence / f"{source or label}.netcdf.json", folder / f"{label}.netcdf.json")
        mode, seed = self.campaign()[label]
        return folder / label, lambda: seeds.load_run(folder / label, label, mode, seed, bindings or self.bindings)

    def campaign(self):
        contract, _ = seeds_contract(self.bindings)
        return seeds.labels(contract)

    def derive(self, record=None):
        return seeds.derive(self.evidence, record or self.record, self.bindings, self.report["call_sites"])

    def test_committed_evidence_admits_the_release_instrument(self):
        report = seeds.require_admitted(version=2, identity="3")
        result = report["result"]
        self.assertEqual(result["decision"], "ADMITTED")
        self.assertTrue(all(result["criteria"].values()))
        control = result["observed"]["release_control"]
        self.assertEqual(control["ran1_seeds_that_match_the_native_height_order"],
                         {"pristine": [-7], "default": [-7], "previous-3": [-7],
                          **{str(identity): [-7 - identity] for identity in range(1, 11)}})
        self.assertEqual(self.record["claims"]["statistical_independence"], "NOT_DEMONSTRATED")
        self.assertEqual(report["instrument_build"]["changed_products"],
                         ["FLEXPART.o", "initialise_mod.mod", "initialise_mod.o", "random_mod.mod", "random_mod.o"])

    def test_previous_record_stays_rejected_and_cannot_admit_the_successor(self):
        previous = json.loads(seeds.RECORD.read_bytes())
        self.assertEqual(previous["decision"], "REJECTED")
        with self.assertRaisesRegex(ValueError, "another instrument version"):
            seeds.verify(previous, version=2)
        with self.assertRaisesRegex(ValueError, "another instrument version"):
            seeds.verify(self.record, version=1)
        with self.assertRaisesRegex(ValueError, "another instrument version"):
            seeds.verify(self.record, seeds.PROOF, version=2)

    def test_unadmitted_identity_is_rejected(self):
        for value in seeds.INVALID:
            with self.subTest(value), self.assertRaises(ValueError):
                seeds.require_admitted(version=2, identity=value)

    def test_changed_record_is_rejected(self):
        changes = {
            "statistical independence": lambda record: record["claims"].update(statistical_independence="PROVEN"),
            "other identities": lambda record: record["identities"].update(maximum=81),
            "another instrument": lambda record: record["instrument"].update(version=1),
            "another seed contract": lambda record: record.update(contract_sha256="0" * 64),
            "previous admission record": lambda record: record["predecessor"].update(decision="ADMITTED"),
            "ETEX configuration": lambda record: record["inputs"][seeds.CASE]["options_sha256"].update(RELEASES="0"),
            "point-release configuration":
                lambda record: record["inputs"][seeds.POINT_CASE]["options_sha256"].update(COMMAND="0"),
        }
        for message, change in changes.items():
            record = copy.deepcopy(self.record)
            change(record)
            with self.subTest(message), self.assertRaisesRegex(ValueError, message):
                seeds.check_record(record)

    def test_other_reference_or_instrument_is_rejected(self):
        previous = self.report["previous_instrument"]["executable_sha256"]
        for path, value in ((("pinned_commit",), "0" * 40), (("contract_sha256",), "0" * 64),
                            (("instrument", "executable_sha256"), previous),
                            (("previous_instrument", "executable_sha256"), "0" * 64)):
            report = copy.deepcopy(self.report)
            target = report
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = value
            with self.subTest(path), self.assertRaisesRegex(ValueError, "evidence belongs"):
                seeds.expected_bindings(report)

    def test_receipt_of_another_revision_is_rejected(self):
        folder, load = self.load("1")
        load()
        rewrite(folder / "run_manifest.json", lambda data: data["oracle"].__setitem__("pinned_commit", "0" * 40))
        with self.assertRaises(ValueError):
            load()

    def test_run_of_the_previous_instrument_is_rejected(self):
        _, load = self.load("release-3", source="release-previous-3")
        with self.assertRaisesRegex(ValueError, "another case, realization or build"):
            load()
        _, load = self.load("release-3", bindings={**self.bindings, "instrument": self.bindings["previous"]})
        with self.assertRaisesRegex(ValueError, "another case, realization or build"):
            load()
        log = (self.evidence / "release-previous-3/fortran.log").read_text(encoding="utf-8", errors="replace")
        self.assertEqual(seeds_applied(log, "3", 1)["offset"], 3)
        with self.assertRaisesRegex(ValueError, "release seed"):
            seeds_applied(log, "3", 2)

    def test_run_of_another_identity_or_case_is_rejected(self):
        for source in ("1", "wind-2"):
            _, load = self.load("2", source=source)
            with self.subTest(source), self.assertRaisesRegex(ValueError, "another case, realization or build"):
                load()

    def test_missing_native_output_is_rejected(self):
        folder, load = self.load("wind-1")
        load()
        (folder / "raw/header").unlink()
        with self.assertRaisesRegex(ValueError, "native output"):
            load()

    def test_unregistered_or_missing_run_is_rejected(self):
        extra = self.evidence / "11"
        extra.mkdir()
        with self.assertRaisesRegex(ValueError, "unregistered run"):
            self.derive()
        extra.rmdir()
        moved = self.evidence.parent / "moved"
        (self.evidence / "10").rename(moved)
        self.addCleanup(moved.rename, self.evidence / "10")
        with self.assertRaisesRegex(ValueError, "missing"):
            self.derive()

    def test_consumed_options_differ_from_the_record(self):
        record = copy.deepcopy(self.record)
        record["inputs"][seeds.CASE]["options_sha256"]["RELEASES"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "consumed inputs differ"):
            self.derive(record)

    def test_changed_release_heights_are_rejected(self):
        run = {"netcdf": json.loads((self.evidence / "release-3.netcdf.json").read_bytes())}
        with self.assertRaisesRegex(ValueError, "release heights"):
            seeds.bound_heights(self.evidence, "release-3", run, seeds.release_heights(seeds.PARTICLES, -10))


def seeds_contract(bindings):
    import oracle_seedable_release as seedable

    return seedable.contract(seeds.ROOT, bindings["selection"], bindings["version"])


def seeds_applied(log, value, version):
    import oracle_seedable_release as seedable

    return seedable.verify_applied(log, value, version)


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
            self.assertTrue(seeds.follows_stream(heights, log))
            self.assertFalse(seeds.follows_stream(heights, log, seeds.RELEASE_SEED - 1))
            self.assertFalse(seeds.follows_stream([*heights[1:], heights[0]], log))


if __name__ == "__main__":
    unittest.main()
