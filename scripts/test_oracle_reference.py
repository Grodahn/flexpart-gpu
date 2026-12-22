"""Reference selection and wrong-reference controls (#317)."""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from oracle_reference import (
    RELEASE_ENVIRONMENT, ROOT, ReferenceSelectionError, require_identity, require_run_reference, resolve_execution,
    resolve_reference,
)

MODERN = "resolute-eccodes-2.34.1"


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

    def test_active_target_and_historical_selection(self):
        active, target = self.resolve("active"), self.resolve("target")
        historical = self.resolve("historical", "11.1")
        self.assertEqual((active.version, active.environment), ("11.2", MODERN))
        self.assertEqual(active.manifest_path.name, f"{MODERN}.json")
        self.assertEqual((historical.version, historical.environment), ("11.1", None))
        self.assertIsNone(target.environment)
        self.assertEqual(target.version, "11.2")
        self.assertEqual(target.pinned_commit, "d511c8cf8877a7fd1e57c48308706d0930687a62")
        self.assertEqual(active.pinned_commit, target.pinned_commit)
        self.assertEqual(historical.pinned_commit, "c70586c2b7f5258850705325881c61f557ea9bd8")
        self.assertFalse(target.as_dict()["migration_pending"])
        self.assertEqual(target.as_dict()["status"], "REFERENCE_IDENTITY_ONLY")
        require_identity(target, version=target.version, pinned_commit=target.pinned_commit)

    def test_unknown_ambiguous_and_swapped_selections(self):
        for mode, version in [("latest", None), ("historical", None),
                              ("historical", "11.2"), ("historical", "99.0"),
                              ("active", "11.1"), ("target", "11.1")]:
            with self.subTest(mode=mode, version=version), self.assertRaises(ReferenceSelectionError):
                self.resolve(mode, version)
        historical, target = self.resolve("historical", "11.1"), self.resolve("target")
        for version, commit in [(historical.version, target.pinned_commit),
                                (target.version, historical.pinned_commit),
                                (None, target.pinned_commit)]:
            with self.subTest(version=version, commit=commit), self.assertRaises(ReferenceSelectionError):
                require_identity(target, version=version, pinned_commit=commit)

    def test_missing_pin_does_not_fall_back(self):
        (self.root / "reference/flexpart-11.2.json").unlink()
        for mode in ("active", "target"):
            with self.subTest(mode=mode), self.assertRaises(ReferenceSelectionError):
                self.resolve(mode)

    def test_swapped_pin_and_duplicate_commit_rejected(self):
        historical = self.resolve("historical", "11.1")
        self.mutate("flexpart-11.2.json", pinned_commit=historical.pinned_commit)
        with self.assertRaises(ReferenceSelectionError):
            self.resolve("target")
        self.mutate("flexpart-11.2.json", version="11.1", pinned_tag="v11.1")
        with self.assertRaises(ReferenceSelectionError):
            self.resolve("target")

    def test_duplicate_registry_key_rejected(self):
        (self.root / "reference/flexpart-selection.json").write_text(
            '{"schema_version":2,"active_version":"11.1","active_version":"11.2",'
            '"active_environment":"resolute-eccodes-2.34.1","target_version":"11.2","historical_versions":["11.1"]}', encoding="utf-8")
        with self.assertRaises(ReferenceSelectionError):
            self.resolve("active")

    def test_stale_and_mixed_run_reference_rejected(self):
        historical, target = self.resolve("historical", "11.1"), self.resolve("target")
        manifest = {"schema": {"id": "flexpart-gpu.run-manifest", "version": 1},
                    "oracle": {"pinned_commit": historical.pinned_commit},
                    "executions": [{"role": "oracle", "oracle_revision": historical.pinned_commit}]}
        require_run_reference(historical, manifest)
        with self.assertRaises(ReferenceSelectionError):
            require_run_reference(target, manifest)
        manifest["oracle"]["pinned_commit"] = target.pinned_commit
        with self.assertRaises(ReferenceSelectionError):
            require_run_reference(target, manifest)
        manifest["executions"][0]["oracle_revision"] = target.pinned_commit
        require_run_reference(target, manifest)
        manifest["executions"].append({"role": "candidate", "oracle_revision": historical.pinned_commit})
        with self.assertRaises(ReferenceSelectionError):
            require_run_reference(target, manifest)
        manifest["executions"] = []
        with self.assertRaises(ReferenceSelectionError):
            require_run_reference(target, manifest)

    def test_broken_default_fails_every_mode(self):
        """Neither a missing environment nor an old registry may degrade to another toolchain."""
        registry = json.loads((self.root / "reference/flexpart-selection.json").read_text())
        broken = [dict(registry, active_environment=value) for value in (None, "", "unknown", RELEASE_ENVIRONMENT)]
        broken += [dict(registry, active_version="11.1"), dict(registry, schema_version=1),
                   {key: value for key, value in registry.items() if key != "active_environment"}]
        for document in broken:
            (self.root / "reference/flexpart-selection.json").write_text(json.dumps(document), encoding="utf-8")
            for mode, version in (("active", None), ("target", None), ("historical", "11.1")):
                with self.subTest(document=document, mode=mode), self.assertRaises(ReferenceSelectionError):
                    self.resolve(mode, version)

    def test_active_rejects_another_environment(self):
        self.assertEqual(resolve_reference("active", environment=MODERN, root=self.root), self.resolve("active"))
        for environment in ("", "unknown", RELEASE_ENVIRONMENT):
            with self.subTest(environment=environment), self.assertRaises(ReferenceSelectionError):
                resolve_reference("active", environment=environment, root=self.root)

    def test_execution_defaults_to_the_active_reference(self):
        active = self.resolve("active")
        for reference in (None, "active", "target"):
            self.assertEqual(resolve_execution(reference, root=self.root), active)
        self.assertEqual(resolve_execution("target", environment=RELEASE_ENVIRONMENT, root=self.root),
                         self.resolve("target"))
        self.assertEqual(resolve_execution("historical", version="11.1", root=self.root),
                         self.resolve("historical", "11.1"))

    def test_execution_rejects_implicit_or_mixed_selections(self):
        for reference, options in [("latest", {}), ("historical", {}), (None, {"version": "11.1"}),
                                   (None, {"environment": RELEASE_ENVIRONMENT}), (None, {"environment": ""}),
                                   ("target", {"environment": ""}), ("target", {"version": "11.1"}),
                                   ("historical", {"version": "11.1", "environment": MODERN})]:
            with self.subTest(reference=reference, options=options), self.assertRaises(ReferenceSelectionError):
                resolve_execution(reference, root=self.root, **options)

    def test_cli_target_and_failure(self):
        command = [sys.executable, str(ROOT / "scripts/oracle_reference.py")]
        result = subprocess.run(command, capture_output=True, text=True, check=True)
        default = json.loads(result.stdout)
        self.assertEqual((default["mode"], default["version"], default["environment"]), ("active", "11.2", MODERN))
        result = subprocess.run(command + ["target"], capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(result.stdout)["version"], "11.2")
        result = subprocess.run(command + ["historical"], capture_output=True, text=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")


if __name__ == "__main__":
    unittest.main()
