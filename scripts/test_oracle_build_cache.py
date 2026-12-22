"""Fail-closed build reuse checks; these tests never substitute scientific evidence."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

import oracle_build_cache as cache
import oracle_release_build as release


class CacheRecordTest(unittest.TestCase):
    def test_interrupted_publication_preserves_previous_record(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "build.json"
            cache.atomic_json(path, {"complete": True})
            original = path.read_bytes()
            with mock.patch.object(cache.os, "replace", side_effect=OSError("interrupted")), \
                    self.assertRaises(OSError):
                cache.atomic_json(path, {"incomplete": True})
            self.assertEqual(original, path.read_bytes())
            self.assertEqual([path], list(Path(directory).iterdir()))

    def test_status_names_retained_artifacts_by_absolute_path(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            metadata, log, status = root / "build.json", root / "build.log", root / "status.json"
            arguments = (status, "REUSED", {"cache_key": "key"}, "sha256:image", metadata, log)
            with self.assertRaises(FileNotFoundError):
                cache.write_status(*arguments)
            metadata.write_text("{}")
            log.write_text("successful build")
            cache.write_status(*arguments)
            record = json.loads(status.read_text())
            self.assertEqual((record["metadata"], record["log"]), (str(metadata.resolve()), str(log.resolve())))
            with self.assertRaisesRegex(ValueError, "unsupported cache status"):
                cache.write_status(status, "SKIPPED", *arguments[2:])


class CargoCachePolicyTest(unittest.TestCase):
    def test_only_compilation_artifacts_are_cached_and_prs_cannot_publish(self):
        root = Path(__file__).resolve().parents[1]
        for name, prefix in (("software-wgpu.yml", ""), ("validation-gate.yml", "flexpart-gpu/")):
            text = (root / ".github/workflows" / name).read_text()
            block = text.split("      - name: Restore trusted Cargo compilation cache\n")[1].split("      - ")[0]
            self.assertIn("cache-targets: \"false\"", block)
            self.assertIn("cache-workspace-crates: \"false\"", block)
            self.assertIn("save-if: ${{ github.event_name != 'pull_request' }}", block)
            directories = block.split("          cache-directories: |\n")[1].split("          cache-workspace-crates:")[0]
            self.assertEqual(set(directories.split()), {
                prefix + "target/" + profile + "/" + folder
                for profile in ("debug", "release") for folder in ("deps", "build", ".fingerprint")} | {prefix + ".cargo-cache-integrity"})


class QualifiedReleaseCacheTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = Path(__file__).resolve().parents[1]
        self.checkout = self.root / "source"
        self.checkout.mkdir()
        (self.checkout / "src").mkdir()
        (self.checkout / "src/makefile").write_text("upstream makefile")
        self.selection = release.resolve_reference(root=self.project)
        self.source = {"commit": self.selection.pinned_commit, "pristine": True}
        self.image = {"image_id": "sha256:image", "reference": "registry@sha256:manifest"}
        for patch in (mock.patch.object(release, "verify_release", return_value=self.source),
                      mock.patch.object(release, "toolchain_identity", return_value="test toolchain"),
                      mock.patch.dict(release.os.environ, {"FLEXPART_DATA_ROOT": str(self.root)})):
            patch.start()
            self.addCleanup(patch.stop)
        self.identity = release.release_identity(self.project, self.selection, self.checkout,
                                               self.image, "test toolchain")
        self.status = self.root / "status.json"
        self.directory = (release.shared_cache(self.project) / f"flexpart-{self.selection.version}"
                          / self.identity["cache_key"])

    def prepare(self, status=None):
        release.prepare_release(self.project, self.selection, self.checkout, status or self.status,
                              image=self.image)

    @staticmethod
    def compile_fixture(checkout, directory, identity, toolchain):
        (directory / "artifacts").mkdir()
        for name in ("FLEXPART", "reference.o", "reference.mod"):
            (directory / "artifacts" / name).write_bytes(name.encode())
        (directory / "libraries.sha256").write_text("a" * 64 + "  /lib/test.so\n")
        (directory / "build.log").write_text("complete build")

    def test_isolated_cache_rejects_mixed_version_profile_and_damaged_artifacts(self):
        with mock.patch.object(release, "compile_release", side_effect=self.compile_fixture):
            self.prepare()
        self.assertTrue(release.valid_release(self.directory, self.identity))
        for key, wrong in {
            "oracle_commit": "0" * 40,
            "reference_version": "11.1",
            "reference_manifest_sha256": "0" * 64,
            "build_profile": {"make_arguments": ["eta=yes"]},
            "docker_image_id": "sha256:different-image",
            "toolchain_sha256": "0" * 64,
            "makefile_sha256": "0" * 64,
        }.items():
            with self.subTest(key=key):
                self.assertFalse(release.valid_release(self.directory, dict(self.identity, **{key: wrong})))
        for name in ("artifacts/FLEXPART", "artifacts/reference.o", "artifacts/reference.mod",
                     "libraries.sha256", "build.log", "build.json"):
            with self.subTest(name=name):
                artifact = self.directory / name
                original = artifact.read_bytes()
                artifact.unlink()
                self.assertFalse(release.valid_release(self.directory, self.identity))
                artifact.write_bytes(b"stale bytes")
                self.assertFalse(release.valid_release(self.directory, self.identity))
                artifact.write_bytes(original)

    def test_changed_input_gets_another_cache_entry(self):
        def key(checkout=self.checkout, image=self.image, toolchain="test toolchain"):
            return release.release_identity(self.project, self.selection, checkout, image, toolchain)["cache_key"]

        self.assertEqual(key(), self.identity["cache_key"])
        keys = {key(), key(image=dict(self.image, image_id="sha256:other")), key(toolchain="other toolchain")}
        with mock.patch.object(release, "verify_release", return_value=dict(self.source, commit="0" * 40)):
            keys.add(key())
        with mock.patch.object(release, "text_sha256", return_value="0" * 64):
            keys.add(key())
        (self.checkout / "src/makefile").write_text("changed makefile")
        keys.add(key())
        self.assertEqual(len(keys), 6)

    def test_clean_build_must_reproduce_the_retained_one(self):
        def prepare_clean():
            release.prepare_release(self.project, self.selection, self.checkout, self.status, self.image, clean=True)

        with mock.patch.object(release, "compile_release", side_effect=self.compile_fixture) as compiler:
            self.prepare()
            prepare_clean()
            self.assertEqual((json.loads(self.status.read_bytes())["status"], compiler.call_count), ("REBUILT", 2))

        def compile_other(checkout, directory, identity, toolchain):
            self.compile_fixture(checkout, directory, identity, toolchain)
            (directory / "artifacts/reference.o").write_bytes(b"other object")

        retained = (self.directory / "build.json").read_bytes()
        with mock.patch.object(release, "compile_release", side_effect=compile_other), \
                self.assertRaisesRegex(ValueError, "differs from retained"):
            prepare_clean()
        self.assertFalse(self.status.exists())
        self.assertEqual((self.directory / "build.json").read_bytes(), retained)

    def test_parallel_prepares_publish_once(self):
        second_status = self.root / "peer.json"
        with mock.patch.object(release, "compile_release", side_effect=self.compile_fixture) as compile:
            with ThreadPoolExecutor(max_workers=2) as executor:
                first = executor.submit(self.prepare)
                second = executor.submit(self.prepare, second_status)
                first.result()
                second.result()
            self.assertEqual(compile.call_count, 1)
        statuses = [json.loads(path.read_bytes()) for path in (self.status, second_status)]
        self.assertEqual({record["status"] for record in statuses}, {"REBUILT", "REUSED"})
        self.assertEqual({record["cache_key"] for record in statuses}, {self.identity["cache_key"]})

    def test_failed_build_cannot_publish_or_replace_a_status(self):
        self.status.write_text("stale success")

        def failed_compile(checkout, directory, identity, toolchain):
            self.compile_fixture(checkout, directory, identity, toolchain)
            raise subprocess.CalledProcessError(1, ["make"])

        with mock.patch.object(release, "compile_release", side_effect=failed_compile):
            with self.assertRaises(subprocess.CalledProcessError):
                self.prepare()
        self.assertFalse(self.status.exists())
        self.assertFalse(self.directory.exists())
        self.assertFalse(release.valid_release(self.directory, self.identity))


class QualifiedSourceTest(unittest.TestCase):
    @mock.patch.dict(release.os.environ, {"GIT_CONFIG_COUNT": "0"})
    def test_release_verifier_rejects_dirty_ignored_and_wrong_tag(self):
        with tempfile.TemporaryDirectory() as temporary:
            checkout = Path(temporary)
            git = ["git", "-C", str(checkout)]
            subprocess.run(git + ["init", "-q"], check=True)
            license_path = checkout / "LICENSE"
            license_path.write_text("release license")
            (checkout / ".gitignore").write_text("*.o\n")
            subprocess.run(git + ["add", "."], check=True)
            subprocess.run(git + ["-c", "user.name=Oracle Test", "-c",
                                  "user.email=oracle@example.invalid", "commit", "-qm", "Release"],
                           check=True)
            subprocess.run(git + ["tag", "v11.2"], check=True)
            manifest = {
                "pinned_tag": "v11.2", "license": "GPL-3.0-or-later",
                "license_sha256": release.sha256(license_path),
            }
            manifest_path = checkout / ".git/oracle-pin.json"
            manifest_path.write_text(json.dumps(manifest))
            selection = release.ReferenceSelection("11.2", release.git_head(checkout), manifest_path, "digest")
            self.assertTrue(release.verify_release(selection, checkout)["pristine"])
            ignored = checkout / "stale.o"
            ignored.write_text("invalid")
            with self.assertRaisesRegex(ValueError, "pristine"):
                release.verify_release(selection, checkout)
            ignored.unlink()
            original = license_path.read_bytes()
            license_path.write_text("dirty")
            with self.assertRaisesRegex(ValueError, "pristine"):
                release.verify_release(selection, checkout)
            license_path.write_bytes(original)
            subprocess.run(git + ["tag", "-d", "v11.2"], check=True, capture_output=True)
            with self.assertRaises(subprocess.CalledProcessError):
                release.verify_release(selection, checkout)


if __name__ == "__main__":
    unittest.main()
