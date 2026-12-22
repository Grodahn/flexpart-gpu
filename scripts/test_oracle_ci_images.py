#!/usr/bin/env python3
"""Check that the oracle images are pulled by locked digest and prepare one reference."""

import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest import mock

import oracle_ci_images as images

ENVIRONMENT = "resolute-eccodes-2.34.1"


class OracleCiImagesTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        shutil.copytree(images.ROOT / "docker", self.root / "docker")
        self.path = images.lock_path(self.root, ENVIRONMENT)
        self.lock = images.load_lock(self.root, ENVIRONMENT)
        self.record = self.lock["images"]["fortran"]

    def receipt(self, **fields):
        return {"Id": self.record["config_id"], "Os": "linux", "Architecture": "amd64",
                "Config": {"Labels": {
                    "org.opencontainers.image.source": images.SOURCE,
                    images.ENVIRONMENT_LABEL: ENVIRONMENT,
                    "org.opencontainers.image.ubuntu.snapshot": self.lock["ubuntu_snapshot"]}}, **fields}

    def resolve(self, receipt, *, pull, present=True):
        with mock.patch.object(images.subprocess, "run") as run, \
                mock.patch.object(images.subprocess, "check_output", return_value=json.dumps([receipt])):
            run.return_value.returncode = 0 if present else 1
            result = images.locked_image(self.root, "fortran", pull=pull, environment=ENVIRONMENT)
        return result, [call.args[0] for call in run.call_args_list]

    def test_changed_dockerfile_rejects_before_pull(self):
        (self.root / "docker" / self.record["dockerfile"]).write_text("FROM scratch")
        with mock.patch.object(images.subprocess, "run") as run, self.assertRaisesRegex(ValueError, "changed"):
            images.locked_image(self.root, "fortran", pull=True, environment=ENVIRONMENT)
        run.assert_not_called()

    def test_mutable_image_reference_rejects(self):
        self.record["reference"] = "ghcr.io/grodahn/flexpart-gpu-oracle-fortran:latest"
        self.path.write_text(json.dumps(self.lock))
        with self.assertRaisesRegex(ValueError, "invalid digest"):
            images.load_lock(self.root, ENVIRONMENT)

    def test_lock_must_name_its_environment_and_both_images(self):
        for change in ({"environment": "other"}, {"images": {"fortran": self.record}}):
            self.path.write_text(json.dumps(dict(self.lock, **change)))
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "image lock"):
                images.load_lock(self.root, ENVIRONMENT)

    def test_pulls_by_digest_and_reuses_a_present_image(self):
        pull = ["docker", "pull", "--platform", "linux/amd64", self.record["reference"]]
        inspect = ["docker", "image", "inspect", self.record["reference"]]
        manifest_id = self.record["reference"].split("@")[1]
        result, commands = self.resolve(self.receipt(), pull=True)
        self.assertEqual((result["image_id"], commands), (self.record["config_id"], [pull]))
        result, commands = self.resolve(self.receipt(Id=manifest_id), pull=False)
        self.assertEqual((result["image_id"], commands), (manifest_id, [inspect]))
        _, commands = self.resolve(self.receipt(), pull=False, present=False)
        self.assertEqual(commands, [inspect, pull])

    def test_foreign_image_rejects(self):
        def label(name, value):
            receipt = self.receipt()
            receipt["Config"]["Labels"][name] = value
            return receipt

        for receipt in (self.receipt(Id="sha256:" + "0" * 64), self.receipt(Architecture="arm64"),
                        label(images.ENVIRONMENT_LABEL, "jammy-eccodes-2.24.2"),
                        label("org.opencontainers.image.ubuntu.snapshot", "20260910T000000Z")):
            with self.subTest(receipt=receipt), self.assertRaisesRegex(ValueError, "identity mismatch"):
                self.resolve(receipt, pull=False)


class PrepareReferenceTest(unittest.TestCase):
    def run_main(self, *arguments):
        with mock.patch.object(sys, "argv", ["oracle_ci_images.py", *arguments]), \
                mock.patch.object(images, "prepare_reference") as prepare, \
                mock.patch.object(images, "locked_image") as producer, mock.patch("sys.stderr"):
            images.main()
        return prepare, producer

    def test_prepares_the_active_environment(self):
        prepare, producer = self.run_main("all", "--expect", "REBUILT")
        selection = prepare.call_args.args[1]
        self.assertEqual((selection.version, selection.environment), ("11.2", ENVIRONMENT))
        self.assertEqual(producer.call_args.args[1:], ("flex_extract",))
        self.assertEqual(producer.call_args.kwargs["environment"], ENVIRONMENT)
        self.assertEqual(prepare.call_args.kwargs["status"].name, f"build-status-{ENVIRONMENT}.json")
        self.assertEqual(prepare.call_args.kwargs["expect"], "REBUILT")

    def test_retired_selectors_are_rejected(self):
        for arguments in (("--reference", "historical"), ("--reference", "target"), ("--version", "11.1"),
                          ("--environment", "jammy-eccodes-2.24.2")):
            with self.subTest(arguments=arguments), self.assertRaises(SystemExit) as error:
                self.run_main("fortran", *arguments)
            self.assertEqual(error.exception.code, 2)

    def test_foreign_build_or_unexpected_cache_path_publishes_no_status(self):
        selection = images.resolve_reference(root=images.ROOT)
        committed = images.ROOT / f"fixtures/corpus/proofs/flexpart-11.2-{ENVIRONMENT}-v1/build.json"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            status = root / "status.json"

            def prepare(build, disposition, expect):
                (root / "build.json").write_text(json.dumps(build))

                def publish(*_arguments, **_options):
                    status.write_text(json.dumps({"status": disposition, "metadata": str(root / "build.json")}))
                with mock.patch.object(images, "locked_image", return_value={}), \
                        mock.patch.object(images.release, "prepare_release", side_effect=publish):
                    images.prepare_reference(images.ROOT, selection, checkout=root, status=status, expect=expect)

            build = json.loads(committed.read_bytes())
            for disposition, expect in (("REBUILT", None), ("REBUILT", "REBUILT"), ("REUSED", "REUSED")):
                prepare(build, disposition, expect)
                self.assertTrue(status.exists())
            for disposition, expect in (("REBUILT", "REUSED"), ("REUSED", "REBUILT")):
                with self.assertRaisesRegex(ValueError, f"reported {disposition}"):
                    prepare(build, disposition, expect)
                self.assertFalse(status.exists())
            build["identity"]["reference_manifest_sha256"] = "0" * 64
            with self.assertRaisesRegex(ValueError, "another environment"):
                prepare(build, "REBUILT", None)
            self.assertFalse(status.exists())


if __name__ == "__main__":
    unittest.main()
