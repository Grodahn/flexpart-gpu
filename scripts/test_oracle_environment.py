#!/usr/bin/env python3
"""Fail-closed controls for the additive modern oracle environment (#358)."""

import copy
import json
from pathlib import Path
import re
import shutil
import tempfile
import unittest
from unittest import mock

import oracle_ci_images as images
import oracle_environment as environment
import oracle_release_build as release
from oracle_reference import ReferenceSelectionError, require_run_reference, resolve_reference
from write_oracle_run_manifest import qualified_meteo, validate_runtime_profile

ROOT = environment.ROOT
ID = "resolute-eccodes-2.34.1"
EVIDENCE = ROOT / f"fixtures/corpus/proofs/flexpart-11.2-{ID}-v1"
HISTORICAL = ROOT / "fixtures/corpus/proofs/flexpart-11.2-execution-v1"
MATRIX = ROOT / "docs/research/oracle-environment-modernization-v1.json"


def load(path):
    return json.loads(path.read_bytes())


def modern():
    return resolve_reference("target", environment=ID, root=ROOT)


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
            resolve_reference("target", environment=ID, root=self.root)

    def test_historical_target_identity_is_unchanged_and_separate(self):
        plain, selected = resolve_reference("target", root=ROOT), modern()
        self.assertIsNone(plain.environment)
        self.assertNotIn("environment", plain.as_dict())
        self.assertEqual(plain.manifest_sha256,
                         load(HISTORICAL / "build.json")["identity"]["reference_manifest_sha256"])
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
        for wrong in ("unknown-environment", "../flexpart-11.2", "", 1):
            with self.subTest(wrong=wrong), self.assertRaises(ReferenceSelectionError):
                resolve_reference("target", environment=wrong, root=self.root)
        with self.assertRaisesRegex(ReferenceSelectionError, "not derived"):
            resolve_reference("historical", version="11.1", environment=ID, root=ROOT)

    def test_runtime_profile_carries_the_environment(self):
        selection = modern()
        settings = load(selection.manifest_path)["execution_profile"]["runtime_environment"]
        profile = validate_runtime_profile(selection.manifest_path, settings)
        self.assertEqual(profile["execution_profile"]["id"], f"flexpart-11.2-single-thread.{ID}")
        with self.assertRaises(ValueError):
            validate_runtime_profile(selection.manifest_path, dict(settings, OMP_NUM_THREADS="2"))

    def test_recipe_uses_exactly_the_researched_pins(self):
        proposal = next(e for e in load(MATRIX)["proposed_environments"] if e["id"] == ID)
        manifest = load(ROOT / f"reference/environments/{ID}.json")
        docker = manifest["execution_profile"]["docker"]
        self.assertEqual((docker["base_image"], docker["ubuntu_snapshot"]),
                         (proposal["base_image"], proposal["apt_snapshot"]))
        recipe = (ROOT / docker["dockerfile"]).read_text(encoding="utf-8")
        self.assertIn(f"ARG UBUNTU_SNAPSHOT={proposal['apt_snapshot']}\n", recipe)
        pins = re.findall(r"^([0-9a-f]{64}) (\S+) (\S+)$", recipe, flags=re.MULTILINE)
        self.assertGreater(len(pins), 20)
        for digest, package, version in pins:
            with self.subTest(package=package):
                self.assertEqual((digest, version), (proposal["packages"][package]["sha256"],
                                                     proposal["packages"][package]["version"]))
        eccodes = load(MATRIX)["pins"]["eccodes"]
        self.assertIn(f"{eccodes['source_sha256']}  eccodes-2.34.1-Source.tar.gz", recipe)
        self.assertIn(f"{eccodes['python_bindings']['sha256']}  {eccodes['python_bindings']['file']}", recipe)
        self.assertEqual(manifest["toolchain"]["identity"]["eccodes"]["paramid_def_sha256"],
                         eccodes["definitions_probe_file"]["sha256"])
        self.assertEqual(manifest["toolchain"]["forbidden_packages"], proposal["forbidden_packages"])


class EnvironmentImageLockTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        shutil.copytree(ROOT / "docker", self.root / "docker")
        self.lock = images.load_lock(self.root, ID)
        self.record = self.lock["images"]["fortran"]

    def receipt(self, **labels):
        return {"Id": self.record["config_id"], "Os": "linux", "Architecture": "amd64",
                "Config": {"Labels": {
                    "org.opencontainers.image.source": images.SOURCE,
                    "org.opencontainers.image.ubuntu.snapshot": self.lock["ubuntu_snapshot"],
                    images.ENVIRONMENT_LABEL: ID, **labels}}}

    def resolve(self, receipt):
        with mock.patch.object(images.subprocess, "run") as run, \
                mock.patch.object(images.subprocess, "check_output", return_value=json.dumps([receipt])):
            run.return_value.returncode = 0
            return images.locked_image(self.root, "fortran", pull=False, environment=ID)

    def test_environment_and_historical_locks_are_independent(self):
        self.assertNotEqual(self.record["reference"], images.load_lock(self.root)["images"]["fortran"]["reference"])
        path = images.lock_path(self.root, ID)
        path.write_text(json.dumps(dict(self.lock, environment="other")), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "unsupported"):
            images.load_lock(self.root, ID)
        shutil.copy(images.lock_path(self.root), path)
        with self.assertRaisesRegex(ValueError, "unsupported"):
            images.load_lock(self.root, ID)

    def test_wrong_image_label_or_digest_rejects(self):
        self.assertEqual(self.resolve(self.receipt())["image_id"], self.record["config_id"])
        for receipt in (self.receipt(**{images.ENVIRONMENT_LABEL: "jammy-eccodes-2.34.1"}),
                        self.receipt(**{"org.opencontainers.image.ubuntu.snapshot": "20260910T000000Z"}),
                        dict(self.receipt(), Id="sha256:" + "0" * 64)):
            with self.subTest(receipt=receipt), self.assertRaisesRegex(ValueError, "identity mismatch"):
                self.resolve(receipt)

    def test_changed_recipe_rejects(self):
        (self.root / "docker" / self.record["dockerfile"]).write_text("FROM scratch", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "changed"):
            images.load_lock(self.root, ID)


class EnvironmentBuildTests(unittest.TestCase):
    def setUp(self):
        self.selection = modern()
        self.build = load(EVIDENCE / "build.json")

    def test_historical_build_cannot_be_relabelled(self):
        historical = load(HISTORICAL / "build.json")
        with self.assertRaisesRegex(ValueError, "another environment"):
            environment.require_environment_build(self.selection, historical)
        for key in ("reference_manifest_sha256", "build_profile", "docker_profile"):
            historical["identity"][key] = self.build["identity"][key]
        with self.assertRaisesRegex(ValueError, "linked library differs"):
            environment.require_environment_build(self.selection, historical)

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
            plain = release.release_identity(ROOT, resolve_reference("target", root=ROOT), checkout,
                                             image, "toolchain")
            entry = Path(load(status)["metadata"]).parent
            self.assertNotEqual(identity["cache_key"], plain["cache_key"])
            self.assertTrue(release.valid_release(entry, identity))
            self.assertFalse(release.valid_release(entry, plain))
            (entry / "artifacts/reference.o").write_bytes(b"object of another environment")
            self.assertFalse(release.valid_release(entry, identity))
            release.prepare_release(ROOT, self.selection, checkout, status, image=image)
            self.assertEqual((load(status)["status"], compiler.call_count), ("REBUILT", 2))


class EnvironmentWeatherTests(unittest.TestCase):
    def test_equal_weather_stays_out_of_the_historical_cache(self):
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
                mock.patch("write_oracle_run_manifest.subprocess.run", side_effect=generate):
            historical, _ = qualified_meteo(ROOT, fixture, "sha256:jammy")
            separate, _ = qualified_meteo(ROOT, fixture, "sha256:resolute", ID)
        self.assertEqual((historical / "meteo.json").read_bytes(), (separate / "meteo.json").read_bytes())
        self.assertEqual(list((cache / "meteo").glob("*/meteo.json")), [historical / "meteo.json"])
        self.assertEqual(separate.parent, cache / f"meteo-{ID}")


class EnvironmentEvidenceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.evidence = Path(directory.name) / "evidence"
        shutil.copytree(EVIDENCE, self.evidence)
        self.selection = modern()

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
        run, historical = load(EVIDENCE / "run_manifest.json"), load(HISTORICAL / "run_manifest.json")
        plain = resolve_reference("target", root=ROOT)
        require_run_reference(plain, historical)
        require_run_reference(self.selection, run)
        for selection, document in ((plain, run), (self.selection, historical)):
            with self.assertRaisesRegex(ReferenceSelectionError, "environment differs"):
                require_run_reference(selection, document)
        historical["executions"][0]["oracle_profile"] = run["executions"][0]["oracle_profile"]
        with self.assertRaisesRegex(ReferenceSelectionError, "not bound"):
            require_run_reference(self.selection, historical)

    def test_mixed_definitions_image_or_stale_build_reject(self):
        self.rejects("environment.json",
                     lambda d: d["identity"]["eccodes"]["definitions"].update(sha256="0" * 64))
        self.rejects("environment.json", lambda d: d["image"].update(config_id="sha256:" + "0" * 64))
        self.rejects("build.json", lambda d: d.update(docker_image_id="sha256:" + "0" * 64))
        self.rejects("build.json", lambda d: d["source_after"].update(pristine=False))
        self.rejects("run_manifest.json", lambda d: d["execution_receipt"].update(exit_code=1))
        self.rejects("comparison-318.json", lambda d: d.update(status="EQUIVALENT"))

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
