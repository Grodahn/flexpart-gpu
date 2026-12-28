#!/usr/bin/env python3
"""Offline audit of the committed #405 record and its rejection of altered evidence."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import vertical_coordinate as campaign  # noqa: E402


class RecordTest(unittest.TestCase):
    def rejected(self, change):
        document = campaign.load(campaign.RECORD)
        change(document)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "record.json"
            path.write_text(json.dumps(document), encoding="utf-8")
            with self.assertRaises(ValueError):
                campaign.audit(path)

    def test_committed_record_is_consistent(self):
        campaign.audit()

    def test_changed_shader_is_rejected(self):
        self.rejected(lambda document: document["shader_sha256"].update(benchmark="0" * 64))

    def test_changed_revision_is_rejected(self):
        self.rejected(lambda document: document.update(revision="0" * 40))

    def test_missing_historical_revision_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            subprocess.run(["git", "init", "--quiet", folder], check=True)
            with patch.object(campaign, "ROOT", Path(folder)):
                with self.assertRaisesRegex(ValueError, "cannot read historical shader"):
                    campaign.audit()

    def test_missing_historical_shader_is_rejected(self):
        with patch.dict(campaign.SOURCES, benchmark="missing"):
            with self.assertRaisesRegex(ValueError, "cannot read historical shader .*missing[.]wgsl"):
                campaign.audit()

    def test_mutated_historical_shader_bytes_are_rejected(self):
        read_shader = campaign.historical_shader

        def mutated_shader(path):
            data = read_shader(path)
            if path.endswith("/benchmark.wgsl"):
                return data + b"// changed\n"
            return data

        with patch.object(campaign, "historical_shader", side_effect=mutated_shader):
            with self.assertRaisesRegex(ValueError, "historical shader hash mismatch: .*benchmark[.]wgsl"):
                campaign.audit()

    def test_device_difference_is_rejected(self):
        def change(document):
            device = document["numerics"]["devices"]["vulkan"]
            device["device_words_different_from_host_emulation"]["B_metre_split"] = 1
        self.rejected(change)

    def test_software_timing_is_rejected(self):
        self.rejected(lambda document: document["performance"]["adapter"].update(adapter_class="software_wgsl"))

    def test_missing_candidate_is_rejected(self):
        self.rejected(lambda document: document["numerics"]["cases"][0]["candidates"].pop("F_fixed_point"))


if __name__ == "__main__":
    unittest.main()
