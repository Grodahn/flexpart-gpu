"""Reference selection and wrong-reference controls (#317)."""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from oracle_reference import ROOT, ReferenceSelectionError, require_identity, require_run_reference, resolve_reference


class OracleReferenceTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        shutil.copytree(ROOT / "reference", self.root / "reference")

    def resolve(self, mode, version=None):
        return resolve_reference(mode, version=version, root=self.root)

    def mutate(self, filename, **fields):
        path = self.root / "reference" / filename
        document = json.loads(path.read_text(encoding="utf-8"))
        document.update(fields)
        path.write_text(json.dumps(document), encoding="utf-8")

    def test_transition_and_historical_selection(self):
        active, target = self.resolve("active"), self.resolve("target")
        historical = self.resolve("historical", "11.1")
        self.assertEqual(active.version, "11.1")
        self.assertEqual(target.version, "11.2")
        self.assertEqual(target.pinned_commit, "d511c8cf8877a7fd1e57c48308706d0930687a62")
        self.assertEqual(active.pinned_commit, "c70586c2b7f5258850705325881c61f557ea9bd8")
        self.assertEqual(historical.manifest_sha256, active.manifest_sha256)
        self.assertTrue(target.as_dict()["migration_pending"])
        self.assertEqual(target.as_dict()["status"], "REFERENCE_IDENTITY_ONLY")
        require_identity(target, version=target.version, pinned_commit=target.pinned_commit)

    def test_unknown_ambiguous_and_swapped_selections(self):
        for mode, version in [("latest", None), ("historical", None),
                              ("historical", "11.2"), ("historical", "99.0"),
                              ("active", "11.2"), ("target", "11.1")]:
            with self.subTest(mode=mode, version=version), self.assertRaises(ReferenceSelectionError):
                self.resolve(mode, version)
        active, target = self.resolve("active"), self.resolve("target")
        for version, commit in [(active.version, target.pinned_commit),
                                (target.version, active.pinned_commit),
                                (None, target.pinned_commit)]:
            with self.subTest(version=version, commit=commit), self.assertRaises(ReferenceSelectionError):
                require_identity(target, version=version, pinned_commit=commit)

    def test_missing_pin_does_not_fall_back(self):
        (self.root / "reference/flexpart-11.2.json").unlink()
        for mode in ("active", "target"):
            with self.subTest(mode=mode), self.assertRaises(ReferenceSelectionError):
                self.resolve(mode)

    def test_swapped_pin_and_duplicate_commit_rejected(self):
        active = self.resolve("active")
        self.mutate("flexpart-11.2.json", pinned_commit=active.pinned_commit)
        with self.assertRaises(ReferenceSelectionError):
            self.resolve("target")
        self.mutate("flexpart-11.2.json", version="11.1", pinned_tag="v11.1")
        with self.assertRaises(ReferenceSelectionError):
            self.resolve("target")

    def test_duplicate_registry_key_rejected(self):
        (self.root / "reference/flexpart-selection.json").write_text(
            '{"schema_version":1,"active_version":"11.1","active_version":"11.2",'
            '"target_version":"11.2","historical_versions":["11.1"]}', encoding="utf-8")
        with self.assertRaises(ReferenceSelectionError):
            self.resolve("active")

    def test_stale_and_mixed_run_reference_rejected(self):
        active, target = self.resolve("active"), self.resolve("target")
        manifest = {"schema": {"id": "flexpart-gpu.run-manifest", "version": 1},
                    "oracle": {"pinned_commit": active.pinned_commit},
                    "executions": [{"role": "oracle", "oracle_revision": active.pinned_commit}]}
        require_run_reference(active, manifest)
        with self.assertRaises(ReferenceSelectionError):
            require_run_reference(target, manifest)
        manifest["oracle"]["pinned_commit"] = target.pinned_commit
        with self.assertRaises(ReferenceSelectionError):
            require_run_reference(target, manifest)
        manifest["executions"][0]["oracle_revision"] = target.pinned_commit
        require_run_reference(target, manifest)
        manifest["executions"].append({"role": "candidate", "oracle_revision": active.pinned_commit})
        with self.assertRaises(ReferenceSelectionError):
            require_run_reference(target, manifest)
        manifest["executions"] = []
        with self.assertRaises(ReferenceSelectionError):
            require_run_reference(target, manifest)

    def test_explicit_cutover_keeps_historical_reference(self):
        self.mutate("flexpart-selection.json", active_version="11.2")
        self.assertEqual(self.resolve("active").version, "11.2")
        self.assertEqual(self.resolve("historical", "11.1").version, "11.1")
        self.assertFalse(self.resolve("active").as_dict()["migration_pending"])

    def test_cli_target_and_failure(self):
        command = [sys.executable, str(ROOT / "scripts/oracle_reference.py")]
        result = subprocess.run(command + ["target"], capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(result.stdout)["version"], "11.2")
        result = subprocess.run(command + ["historical"], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")


if __name__ == "__main__":
    unittest.main()
