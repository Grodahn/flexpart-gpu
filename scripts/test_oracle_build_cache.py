"""Fail-closed build reuse checks; these tests never substitute scientific evidence."""
from concurrent.futures import ThreadPoolExecutor
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import oracle_build_cache as cache
import oracle_release_build as release
import test_agent_validation


class VerifiedCacheTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.project, self.oracle = test_agent_validation.OracleBuildCacheTest().create_inputs(self.root)
        self.executable = self.oracle / "src/FLEXPART"
        self.executable.write_bytes(b"executable")
        self.metadata = self.root / "build.json"
        self.log = self.root / "build.log"
        self.log.write_text("complete build log")
        self.head = mock.patch.object(cache, "git_head", return_value="a" * 40)
        self.head.start()
        self.addCleanup(self.head.stop)
        self.image_environment = mock.patch.dict(cache.os.environ, {"FLEXPART_ORACLE_IMAGE_ID": "sha256:image"})
        self.image_environment.start()
        self.addCleanup(self.image_environment.stop)
        self.toolchain = mock.patch.object(cache, "toolchain_identity", return_value="test toolchain")
        self.toolchain.start()
        self.addCleanup(self.toolchain.stop)
        self.identity = cache.resolved_identity(self.project, self.oracle, "sha256:image", "test toolchain")
        self.record()

    def record(self):
        cache.atomic_json(self.metadata, {
            "schema": cache.SCHEMA, "identity": self.identity,
            "docker_image_id": "sha256:image", "artifacts_sha256": cache.build_artifacts(self.executable),
            "oracle_executable_sha256": cache.sha256(self.executable),
            "build_log_sha256": cache.sha256(self.log),
        })

    def valid(self):
        return cache.validate(self.metadata, self.identity, "sha256:image", self.executable)

    def test_each_retained_artifact_is_required_and_content_checked(self):
        for path in (self.executable, self.oracle / "src/reference.o",
                     self.oracle / "src/reference.mod", self.log, self.metadata):
            original = path.read_bytes()
            for mutation in ("corrupt", "missing"):
                with self.subTest(path=path.name, mutation=mutation):
                    path.write_bytes(b"corrupt") if mutation == "corrupt" else path.unlink()
                    self.assertFalse(self.valid())
                    path.write_bytes(original)
                    self.assertTrue(self.valid())

    def test_each_source_recipe_pin_and_flag_invalidates_identity(self):
        paths = [self.project / "docker/Dockerfile.fortran",
                 self.project / "docker/docker-compose.fortran.yml",
                 self.project / "reference/flexpart-11.1.json",
                 self.oracle / "src/makefile_gfortran", self.oracle / "src/physics.f90"]
        paths[-1].write_text("original source")
        original_identity = cache.cache_identity(self.project, self.oracle)
        for path in paths:
            with self.subTest(path=path.name):
                original = path.read_bytes()
                path.write_bytes(original + b"changed")
                self.assertNotEqual(original_identity, cache.cache_identity(self.project, self.oracle))
                path.write_bytes(original)
        with mock.patch.object(cache, "MAKE_ARGUMENTS", "changed flags"):
            self.assertNotEqual(original_identity, cache.cache_identity(self.project, self.oracle))
        for field in ("oracle_commit", "toolchain_sha256"):
            changed = dict(self.identity, **{field: "changed"})
            self.assertFalse(cache.validate(self.metadata, changed, "sha256:image", self.executable))

    def test_interrupted_publication_preserves_previous_record(self):
        original = self.metadata.read_bytes()
        with mock.patch.object(cache.os, "replace", side_effect=OSError("interrupted")):
            with self.assertRaises(OSError):
                cache.atomic_json(self.metadata, {"incomplete": True})
        self.assertEqual(original, self.metadata.read_bytes())
        self.assertEqual([self.metadata], list(self.root.glob("build.json*")))

    def test_direct_driver_reuses_only_complete_validated_builds(self):
        driver = self.root / "driver.f90"
        driver.write_text("source")
        binary = self.root / "driver"
        metadata = self.root / "driver-build.json"
        command = [sys.executable, "-c", "from pathlib import Path; "
                   f"Path({str(binary)!r}).write_bytes(b'compiled')"]
        arguments = dict(parent=self.metadata, project=self.project, checkout=self.oracle)
        with mock.patch.object(cache, "require_pristine"), contextlib.redirect_stdout(io.StringIO()):
            cache.cached_command(metadata, [driver], [binary], command, **arguments)
            with mock.patch.object(cache.subprocess, "run", side_effect=AssertionError("rebuilt on hit")):
                cache.cached_command(metadata, [driver], [binary], command, **arguments)
            for path in (driver, binary, metadata.with_suffix(".log")):
                with self.subTest(path=path.name):
                    path.write_bytes(b"changed")
                    cache.cached_command(metadata, [driver], [binary], command, **arguments)
                    self.assertEqual(b"compiled", binary.read_bytes())
            binary.unlink()
            cache.cached_command(metadata, [driver], [binary], command, **arguments)
            (self.oracle / "src/reference.o").write_bytes(b"corrupt parent")
            with self.assertRaises(ValueError):
                cache.cached_command(metadata, [driver], [binary], command, **arguments)

    def test_direct_driver_rederives_every_parent_identity_field(self):
        driver = self.root / "driver.f90"
        driver.write_text("source")
        binary = self.root / "driver"
        metadata = self.root / "driver-build.json"
        command = [sys.executable, "-c", "from pathlib import Path; "
                   f"Path({str(binary)!r}).write_bytes(b'compiled')"]
        arguments = dict(parent=self.metadata, project=self.project, checkout=self.oracle)
        with mock.patch.object(cache, "require_pristine"), contextlib.redirect_stdout(io.StringIO()):
            cache.cached_command(metadata, [driver], [binary], command, **arguments)
            original = self.metadata.read_bytes()
            for field in ("oracle_commit", "make_arguments", "toolchain_sha256",
                          "docker_image_id", "cache_key"):
                with self.subTest(field=field):
                    record = json.loads(original)
                    record["identity"][field] = "corrupt"
                    self.metadata.write_text(json.dumps(record))
                    with mock.patch.object(cache.subprocess, "run", side_effect=AssertionError("compiled corrupt parent")):
                        with self.assertRaises(ValueError):
                            cache.cached_command(metadata, [driver], [binary], command, **arguments)
                    self.metadata.write_bytes(original)
            with mock.patch.object(cache, "toolchain_identity", return_value="changed running toolchain"):
                with self.assertRaises(ValueError):
                    cache.cached_command(metadata, [driver], [binary], command, **arguments)

    def test_direct_driver_requires_matching_immutable_image_binding(self):
        driver = self.root / "driver.f90"
        driver.write_text("source")
        binary = self.root / "driver"
        metadata = self.root / "driver-build.json"
        command = [sys.executable, "-c", "from pathlib import Path; "
                   f"Path({str(binary)!r}).write_bytes(b'compiled')"]
        arguments = dict(parent=self.metadata, project=self.project, checkout=self.oracle)
        with mock.patch.dict(cache.os.environ, {"FLEXPART_ORACLE_IMAGE_ID": "sha256:other"}):
            with self.assertRaises(ValueError):
                cache.cached_command(metadata, [driver], [binary], command, **arguments)
        with mock.patch.dict(cache.os.environ, {"FLEXPART_ORACLE_IMAGE_ID": ""}), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            cache.cached_command(metadata, [driver], [binary], command, **arguments)
        self.assertEqual(b"compiled", binary.read_bytes())
        self.assertIn("UNCACHED (no immutable image binding)", output.getvalue())
        self.assertFalse(metadata.exists())

    def test_alternate_link_tree_does_not_consult_unrelated_parent(self):
        self.metadata.write_text("corrupt unrelated parent")
        driver = self.root / "alternate.f90"
        driver.write_text("source")
        binary = self.root / "alternate-driver"
        command = [sys.executable, "-c", "from pathlib import Path; "
                   f"Path({str(binary)!r}).write_bytes(b'compiled')"]
        with mock.patch.dict(cache.os.environ, {"ORACLE_SRC": str(self.root / "alternate-src")}), \
                mock.patch.object(cache, "require_pristine", side_effect=AssertionError("consulted unrelated checkout")), \
                contextlib.redirect_stdout(io.StringIO()) as output:
            cache.cached_command(self.root / "alternate-build.json", [driver], [binary], command,
                                 parent=self.metadata, project=self.project, checkout=self.oracle)
        self.assertEqual(b"compiled", binary.read_bytes())
        self.assertIn("UNCACHED (different link tree)", output.getvalue())
        self.assertFalse((self.root / "alternate-build.json").exists())

    def test_failed_direct_build_does_not_publish_success(self):
        driver = self.root / "driver.f90"
        driver.write_text("source")
        metadata = self.root / "driver-build.json"
        with mock.patch.object(cache, "require_pristine"):
            with self.assertRaises(cache.subprocess.CalledProcessError):
                cache.cached_command(metadata, [driver], [self.root / "missing"],
                                     [sys.executable, "-c", "raise SystemExit(1)"],
                                     parent=self.metadata, project=self.project, checkout=self.oracle)
        self.assertFalse(metadata.exists())

    def test_preparation_records_the_immutable_image_used_for_compilation(self):
        status = self.root / "status.json"
        with mock.patch.object(cache, "require_pristine"), \
                mock.patch.object(cache, "image_identity", side_effect=[
                    ("sha256:before", "old toolchain"), ("sha256:built", "built toolchain"),
                    ("sha256:retagged", "other toolchain")]) as image, \
                mock.patch.object(cache.subprocess, "run") as run, \
                contextlib.redirect_stdout(io.StringIO()):
            cache.prepare(self.project, self.oracle, status, clean=False)
        compose_runs = [call for call in run.call_args_list if "run" in call.args[0]]
        self.assertEqual(len(compose_runs), 1)
        self.assertEqual(compose_runs[0].kwargs["env"]["FLEXPART_ORACLE_IMAGE_ID"], "sha256:built")
        self.assertEqual(image.call_count, 2)
        record = json.loads((self.project / "target/oracle-cache/build.json").read_text())
        self.assertEqual(record["docker_image_id"], "sha256:built")
        self.assertEqual(record["identity"]["toolchain_sha256"],
                         cache.hashlib.sha256(b"built toolchain").hexdigest())
        self.assertEqual(json.loads(status.read_text())["docker_image_id"], "sha256:built")

    def test_dirty_or_unpinned_checkout_is_rejected_before_reuse(self):
        (self.project / "reference/flexpart-11.1.json").write_text(
            json.dumps({"pinned_commit": "a" * 40}))
        with mock.patch.object(cache.subprocess, "check_output", return_value=" M src/physics.f90"):
            with self.assertRaises(ValueError):
                cache.require_pristine(self.oracle, self.project)
        with mock.patch.object(cache.subprocess, "check_output", return_value=""):
            cache.require_pristine(self.oracle, self.project)
            with mock.patch.object(cache, "git_head", return_value="b" * 40):
                with self.assertRaises(ValueError):
                    cache.require_pristine(self.oracle, self.project)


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
        self.selection = release.resolve_reference("target", root=self.project)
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
        historical = release.resolve_reference("historical", version="11.1", root=self.project)
        for key, wrong in {
            "oracle_commit": historical.pinned_commit,
            "reference_version": historical.version,
            "reference_manifest_sha256": historical.manifest_sha256,
            "build_profile": {"make_arguments": ["eta=yes"]},
            "docker_image_id": "sha256:different-image",
        }.items():
            with self.subTest(key=key):
                self.assertFalse(release.valid_release(self.directory, dict(self.identity, **{key: wrong})))
        for name in ("artifacts/FLEXPART", "artifacts/reference.o", "artifacts/reference.mod",
                     "libraries.sha256", "build.log"):
            with self.subTest(name=name):
                artifact = self.directory / name
                original = artifact.read_bytes()
                artifact.unlink()
                self.assertFalse(release.valid_release(self.directory, self.identity))
                artifact.write_bytes(b"stale 11.1 bytes")
                self.assertFalse(release.valid_release(self.directory, self.identity))
                artifact.write_bytes(original)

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
            selection = release.ReferenceSelection("target", "11.2", release.git_head(checkout),
                                                 manifest_path, "digest", "11.1", "11.2")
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
