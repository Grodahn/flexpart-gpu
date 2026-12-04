#!/usr/bin/env python3
"""Check that Oracle CI pulls exact locked images and fails before tagging."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import oracle_ci_images as images


class OracleCiImagesTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        docker = self.root / "docker"
        docker.mkdir()
        for _, _, recipe in images.IMAGE_NAMES.values():
            (docker / recipe).write_bytes((images.ROOT / "docker" / recipe).read_bytes())
        self.path = docker / "oracle-ci-images.json"
        self.path.write_bytes((images.ROOT / "docker" / self.path.name).read_bytes())
        self.lock = images.load_lock(self.root)

    def test_changed_dockerfile_rejects_before_pull(self):
        (self.root / "docker/Dockerfile.fortran").write_text("FROM scratch")
        with mock.patch.object(images.subprocess, "run") as run:
            with self.assertRaisesRegex(ValueError, "changed"):
                images.prepare_images(self.root, ("fortran",))
        run.assert_not_called()

    def test_mutable_image_reference_rejects(self):
        self.lock["images"]["fortran"]["reference"] = "ghcr.io/grodahn/flexpart-gpu-oracle-fortran:latest"
        self.path.write_text(json.dumps(self.lock))
        with self.assertRaisesRegex(ValueError, "invalid digest"):
            images.load_lock(self.root)

    def test_verifies_pulled_image_before_tagging(self):
        record = self.lock["images"]["fortran"]
        receipt = {
            "Id": record["config_id"],
            "Os": "linux",
            "Architecture": "amd64",
            "Config": {"Labels": {
                "org.opencontainers.image.source": images.SOURCE,
                "org.opencontainers.image.ubuntu.snapshot": self.lock["ubuntu_snapshot"],
            }},
        }
        with mock.patch.object(images.subprocess, "run") as run, \
                mock.patch.object(images.subprocess, "check_output",
                                  return_value=json.dumps([receipt])):
            self.assertEqual(images.prepare_images(self.root, ("fortran",)),
                             {"fortran": dict(record, image_id=record["config_id"])})
        self.assertEqual(run.call_args_list[0].args[0],
                         ["docker", "pull", "--platform", "linux/amd64", record["reference"]])
        self.assertEqual(run.call_args_list[1].args[0],
                         ["docker", "tag", record["reference"], "flexpart-fortran:latest"])
        receipt["Id"] = "sha256:" + "0" * 64
        with mock.patch.object(images.subprocess, "run") as run, \
                mock.patch.object(images.subprocess, "check_output",
                                  return_value=json.dumps([receipt])):
            with self.assertRaisesRegex(ValueError, "identity mismatch"):
                images.prepare_images(self.root, ("fortran",))
        self.assertEqual(run.call_count, 1)


if __name__ == "__main__":
    unittest.main()
