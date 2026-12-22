#!/usr/bin/env python3
"""Fail-closed controls for the reference environment (#358)."""

import copy
import dataclasses
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest import mock

import oracle_environment as environment
import oracle_release_build as release
from oracle_reference import ReferenceSelectionError, release_pin, require_run_reference, resolve_reference
from write_oracle_run_manifest import qualified_meteo, validate_runtime_profile

ROOT = environment.ROOT
ID = "resolute-eccodes-2.34.1"
EVIDENCE = ROOT / f"fixtures/corpus/proofs/flexpart-11.2-{ID}-v1"
# Receipts of the same release from before named environments.
RELEASE_PROOF = ROOT / "fixtures/corpus/proofs/flexpart-11.2-execution-v1"


def load(path):
    return json.loads(path.read_bytes())


def active():
    return resolve_reference(root=ROOT)


class EnvironmentSelectionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        shutil.copytree(ROOT / "reference", self.root / "reference")
        self.path = self.root / f"reference/environments/{ID}.json"

    def rejects(self, message, change):
        document = load(ROOT / f"reference/environments/{ID}.json")
        change(document)
        self.path.write_text(json.dumps(document), encoding="utf-8")
        with self.assertRaisesRegex(ReferenceSelectionError, message):
            resolve_reference(root=self.root)

    def test_release_pin_is_unchanged_and_separate(self):
        plain, selected = release_pin(root=ROOT), active()
        self.assertIsNone(plain.environment)
        self.assertNotIn("environment", plain.as_dict())
        self.assertEqual(plain.manifest_sha256,
                         load(RELEASE_PROOF / "build.json")["identity"]["reference_manifest_sha256"])
        self.assertEqual(selected.pinned_commit, plain.pinned_commit)
        self.assertNotEqual(selected.manifest_sha256, plain.manifest_sha256)

    def test_scientific_contract_changes_reject(self):
        def argument(old, new):
            def change(document):
                arguments = document["execution_profile"]["build"]["make_arguments"]
                arguments[arguments.index(old)] = new
            return change

        contract = "changes the pinned release contract"
        for old, new in (("eta=no", "eta=yes"), ("O_LEV=3", "O_LEV=2"), ("arch=x86-64", "arch=native")):
            with self.subTest(new=new):
                self.rejects(contract, argument(old, new))
        self.rejects(contract, lambda d: d["execution_profile"]["runtime_environment"].update(OMP_NUM_THREADS="4"))
        self.rejects(contract, lambda d: d["execution_profile"]["build"].update(effective_fortran_flags="-O2"))
        self.rejects(contract, lambda d: d.update(pinned_commit="0" * 40))
        self.rejects(contract, lambda d: d.update(patches=["local.patch"]))

    def test_foreign_or_relabelled_manifest_rejects(self):
        self.rejects("not derived", lambda d: d["base_manifest"].update(sha256="0" * 64))
        self.rejects("not derived", lambda d: d["environment"].update(id="jammy-eccodes-2.34.1"))
        self.rejects("own execution profile id",
                     lambda d: d["execution_profile"].update(id="flexpart-11.2-single-thread"))

    def test_runtime_profile_carries_the_environment(self):
        selection = active()
        settings = load(selection.manifest_path)["execution_profile"]["runtime_environment"]
        profile = validate_runtime_profile(selection.manifest_path, settings)
        self.assertEqual(profile["execution_profile"]["id"], f"flexpart-11.2-single-thread.{ID}")
        with self.assertRaises(ValueError):
            validate_runtime_profile(selection.manifest_path, dict(settings, OMP_NUM_THREADS="2"))


class EnvironmentBuildTests(unittest.TestCase):
    def setUp(self):
        self.selection = active()
        self.build = load(EVIDENCE / "build.json")

    def test_foreign_build_cannot_be_relabelled(self):
        foreign = load(RELEASE_PROOF / "build.json")
        with self.assertRaisesRegex(ValueError, "another environment"):
            environment.require_environment_build(self.selection, foreign)
        for key in ("reference_manifest_sha256", "build_profile", "docker_profile"):
            foreign["identity"][key] = self.build["identity"][key]
        with self.assertRaisesRegex(ValueError, "linked library differs"):
            environment.require_environment_build(self.selection, foreign)

    def test_mixed_or_second_eccodes_rejects(self):
        environment.require_environment_build(self.selection, self.build)
        path = next(p for p in self.build["linked_libraries"] if p.endswith("/libeccodes.so"))
        for change in (lambda libraries: libraries.pop(path),
                       lambda libraries: libraries.update({path: "0" * 64}),
                       lambda libraries: libraries.update({"/usr/lib/x86_64-linux-gnu/libeccodes.so.0": "0" * 64})):
            build = copy.deepcopy(self.build)
            change(build["linked_libraries"])
            with self.subTest(), self.assertRaisesRegex(ValueError, "librar"):
                environment.require_environment_build(self.selection, build)

    def test_a_rebuild_must_equal_every_qualified_product(self):
        environment.require_committed_products(self.selection, dict(self.build, build_log_sha256="0" * 64))
        for field, change in (("artifacts_sha256", {"advance_mod.o": "0" * 64}), ("linked_libraries", {"/x.so": "0" * 64})):
            build = copy.deepcopy(self.build)
            build[field].update(change)
            with self.subTest(field=field), self.assertRaisesRegex(ValueError, f"qualified {field}"):
                environment.require_committed_products(self.selection, build)
        with self.assertRaisesRegex(ValueError, "qualified oracle_executable_sha256"):
            environment.require_committed_products(self.selection, dict(self.build, oracle_executable_sha256="0" * 64))

    def test_cache_rejects_the_other_environment_and_damaged_objects(self):
        checkout = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, checkout)
        (checkout / "src").mkdir()
        (checkout / "src/makefile").write_text("upstream makefile", encoding="utf-8")
        image = {"image_id": "sha256:modern", "reference": "registry@sha256:modern"}
        source = {"commit": self.selection.pinned_commit, "pristine": True}

        def compile_fixture(_checkout, directory, _identity, _toolchain):
            (directory / "artifacts").mkdir()
            for name in ("FLEXPART", "reference.o", "reference.mod"):
                (directory / "artifacts" / name).write_bytes(name.encode())
            (directory / "libraries.sha256").write_text("a" * 64 + "  /opt/test.so\n")
            (directory / "build.log").write_text("complete build")

        with mock.patch.object(release, "verify_release", return_value=source), \
                mock.patch.object(release, "toolchain_identity", return_value="toolchain"), \
                mock.patch.object(release, "compile_release", side_effect=compile_fixture) as compiler, \
                mock.patch.dict(release.os.environ, {"FLEXPART_DATA_ROOT": str(checkout)}):
            status = checkout / "status.json"
            for expected in ("REBUILT", "REUSED"):
                release.prepare_release(ROOT, self.selection, checkout, status, image=image)
                self.assertEqual(load(status)["status"], expected)
            identity = release.release_identity(ROOT, self.selection, checkout, image, "toolchain")
            other = dataclasses.replace(self.selection, manifest_sha256="0" * 64)
            plain = release.release_identity(ROOT, other, checkout, image, "toolchain")
            entry = Path(load(status)["metadata"]).parent
            self.assertNotEqual(identity["cache_key"], plain["cache_key"])
            self.assertTrue(release.valid_release(entry, identity))
            self.assertFalse(release.valid_release(entry, plain))
            (entry / "artifacts/reference.o").write_bytes(b"object of another environment")
            self.assertFalse(release.valid_release(entry, identity))
            release.prepare_release(ROOT, self.selection, checkout, status, image=image)
            self.assertEqual((load(status)["status"], compiler.call_count), ("REBUILT", 2))


class EnvironmentWeatherTests(unittest.TestCase):
    def test_weather_is_cached_per_environment(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        cache = Path(directory.name)

        def generate(argv, check):
            staged = next(item.split("source=")[1].split(",")[0] for item in argv
                          if ",target=/meteo" in item)
            for name in ("AVAILABLE", "EN2024010100"):
                (Path(staged) / name).write_bytes(b"weather")

        fixture = ROOT / "fixtures/corpus/fortran/ADV-ANA-001"
        with mock.patch.object(release, "shared_cache", return_value=cache), \
                mock.patch("write_oracle_run_manifest.subprocess.run", side_effect=generate) as run:
            first, _ = qualified_meteo(ROOT, fixture, "sha256:image", ID)
            second, _ = qualified_meteo(ROOT, fixture, "sha256:image", ID)
        self.assertEqual((first, run.call_count), (second, 1))
        self.assertEqual(first.parent, cache / f"meteo-{ID}")


class EnvironmentEvidenceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.evidence = Path(directory.name) / "evidence"
        shutil.copytree(EVIDENCE, self.evidence)
        self.selection = active()

    def rejects(self, name, change):
        path = self.evidence / name
        original = path.read_bytes()
        document = json.loads(original)
        change(document)
        path.write_bytes((json.dumps(document, indent=2) + "\n").encode())
        with self.assertRaises(ValueError):
            environment.verify(self.evidence, self.selection)
        path.write_bytes(original)

    def test_committed_evidence_verifies(self):
        result = environment.verify(EVIDENCE, self.selection)
        self.assertEqual(result["status"], "ORIGINAL_ONLY_EVIDENCE_VERIFIED")

    def test_run_receipts_cannot_cross_environments(self):
        run, foreign = load(EVIDENCE / "run_manifest.json"), load(RELEASE_PROOF / "run_manifest.json")
        plain = release_pin(root=ROOT)
        require_run_reference(plain, foreign)
        require_run_reference(self.selection, run)
        for selection, document in ((plain, run), (self.selection, foreign)):
            with self.assertRaisesRegex(ReferenceSelectionError, "environment differs"):
                require_run_reference(selection, document)
        foreign["executions"][0]["oracle_profile"] = run["executions"][0]["oracle_profile"]
        with self.assertRaisesRegex(ReferenceSelectionError, "not bound"):
            require_run_reference(self.selection, foreign)

    def test_mixed_definitions_image_or_stale_build_reject(self):
        self.rejects("environment.json",
                     lambda d: d["identity"]["eccodes"]["definitions"].update(sha256="0" * 64))
        self.rejects("environment.json", lambda d: d["image"].update(config_id="sha256:" + "0" * 64))
        self.rejects("build.json", lambda d: d.update(docker_image_id="sha256:" + "0" * 64))
        self.rejects("build.json", lambda d: d["source_after"].update(pristine=False))
        self.rejects("run_manifest.json", lambda d: d["execution_receipt"].update(exit_code=1))

    def test_missing_or_substituted_native_output_rejects(self):
        concentration = next((self.evidence / "raw").glob("grid_conc_*"))
        original = concentration.read_bytes()
        concentration.write_bytes(original[:-1] + b"\x01")
        with self.assertRaisesRegex(ValueError, "native or decoded output"):
            environment.verify(self.evidence, self.selection)
        concentration.unlink()
        with self.assertRaisesRegex(ValueError, "native or decoded output"):
            environment.verify(self.evidence, self.selection)


if __name__ == "__main__":
    unittest.main()
