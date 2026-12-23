"""Reference resolution and wrong-reference controls (#317, #327)."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import oracle_reference
from oracle_reference import (
    ROOT, ReferenceSelectionError, release_pin, require_identity, require_run_reference, resolve_reference,
)

ENVIRONMENT = "resolute-eccodes-2.34.1"
RETIRED_COMMIT = "c70586c2b7f5258850705325881c61f557ea9bd8"


class OracleReferenceTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        shutil.copytree(ROOT / "reference", self.root / "reference")
        self.registry = self.root / oracle_reference.REGISTRY

    def mutate(self, filename, **fields):
        path = self.root / "reference" / filename
        document = json.loads(path.read_text(encoding="utf-8"))
        document.update(fields)
        path.write_text(json.dumps(document), encoding="utf-8")

    def rejected(self):
        with self.assertRaises(ReferenceSelectionError):
            resolve_reference(root=self.root)

    def test_the_one_reference_is_11_2_in_its_environment(self):
        active, pin = resolve_reference(root=self.root), release_pin(root=self.root)
        self.assertEqual((active.version, active.environment), ("11.2", ENVIRONMENT))
        self.assertEqual(active.manifest_path.name, f"{ENVIRONMENT}.json")
        self.assertEqual(active.pinned_commit, "d511c8cf8877a7fd1e57c48308706d0930687a62")
        self.assertEqual((pin.version, pin.pinned_commit, pin.environment), ("11.2", active.pinned_commit, None))
        self.assertEqual(active.as_dict()["status"], "REFERENCE_IDENTITY_ONLY")
        require_identity(active, version="11.2", pinned_commit=active.pinned_commit)
        for version, commit in (("11.1", active.pinned_commit), ("11.2", RETIRED_COMMIT), (None, active.pinned_commit)):
            with self.subTest(version=version, commit=commit), self.assertRaises(ReferenceSelectionError):
                require_identity(active, version=version, pinned_commit=commit)

    def test_missing_or_swapped_pin_does_not_fall_back(self):
        path = self.root / "reference/flexpart-11.2.json"
        original = path.read_bytes()
        for fields in ({"pinned_commit": RETIRED_COMMIT}, {"version": "11.1", "pinned_tag": "v11.1"}):
            self.mutate("flexpart-11.2.json", **fields)
            self.rejected()
            path.write_bytes(original)
        path.unlink()
        self.rejected()

    def test_broken_registry_fails(self):
        """Neither a missing environment nor an old registry may degrade to another toolchain."""
        registry = json.loads(self.registry.read_text())
        broken = [dict(registry, environment=value) for value in (None, "", "unknown", "jammy-eccodes-2.24.2")]
        broken += [dict(registry, version="11.1"), dict(registry, schema_version=2),
                   dict(registry, historical_versions=["11.1"]),
                   {key: value for key, value in registry.items() if key != "environment"}]
        for document in broken:
            with self.subTest(document=document):
                self.registry.write_text(json.dumps(document), encoding="utf-8")
                self.rejected()
        self.registry.write_text('{"schema_version":3,"version":"11.1","version":"11.2",'
                                 f'"environment":"{ENVIRONMENT}"}}', encoding="utf-8")
        self.rejected()

    def test_retired_selection_variables_are_rejected(self):
        for name in oracle_reference.RETIRED_VARIABLES:
            with self.subTest(name=name), mock.patch.dict(os.environ, {name: "11.2"}), \
                    self.assertRaisesRegex(ReferenceSelectionError, name):
                resolve_reference(root=self.root)

    def test_stale_and_mixed_run_reference_rejected(self):
        pin = release_pin(root=self.root)
        manifest = {"schema": {"id": "flexpart-gpu.run-manifest", "version": 1},
                    "oracle": {"pinned_commit": RETIRED_COMMIT},
                    "executions": [{"role": "oracle", "oracle_revision": RETIRED_COMMIT}]}

        def rejected():
            with self.assertRaises(ReferenceSelectionError):
                require_run_reference(pin, manifest)

        rejected()
        manifest["oracle"]["pinned_commit"] = pin.pinned_commit
        rejected()
        manifest["executions"][0]["oracle_revision"] = pin.pinned_commit
        require_run_reference(pin, manifest)
        manifest["executions"].append({"role": "candidate", "oracle_revision": RETIRED_COMMIT})
        rejected()
        manifest["executions"] = []
        rejected()

    def test_cli_has_no_selection(self):
        command = [sys.executable, str(ROOT / "scripts/oracle_reference.py")]
        result = subprocess.run(command, capture_output=True, text=True, check=True)
        record = json.loads(result.stdout)
        self.assertEqual((record["version"], record["environment"]), ("11.2", ENVIRONMENT))
        for arguments in (["historical"], ["target"], ["--version", "11.1"], ["--environment", "jammy-eccodes-2.24.2"],
                          ["--expected-version", "11.1", "--expected-commit", RETIRED_COMMIT]):
            with self.subTest(arguments=arguments):
                result = subprocess.run(command + arguments, capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(result.stdout, "")


if __name__ == "__main__":
    unittest.main()
