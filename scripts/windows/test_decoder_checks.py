#!/usr/bin/env python3
"""Offline tests: filtered evidence fails, and the pinned Windows inputs agree (#602)."""
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import decoder_checks as tool

ROOT = tool.ROOT
VENDOR = ROOT / "vendor"


def log(*rows):
    return "running tests\n" + "".join(f"test {name} ... {result}\n" for name, result in rows)


class Evidence(unittest.TestCase):
    def test_complete_log_passes(self):
        tool.check_log(log(("a", "ok"), ("b", "ok"), ("c", "ignored, needs data")), {"a", "b"}, {"c"})

    def test_incomplete_logs_fail(self):
        for text in (log(), log(("a", "ok")), log(("a", "ok"), ("b", "ignored")), log(("a", "ok"), ("b", "FAILED")),
                     log(("a", "ok"), ("b", "ok"), ("x", "ok")), log(("a", "ok"), ("b", "ok"), ("b", "ok"))):
            with self.subTest(text), self.assertRaises(ValueError):
                tool.check_log(text, {"a", "b"})
        with self.assertRaises(ValueError):
            tool.check_log(log(), set())

    def test_steps_cover_the_declared_tests(self):
        steps = {name: (arguments, active, ignored) for name, arguments, active, ignored in tool.steps()}
        self.assertEqual(steps["genuine"][1], {tool.GENUINE})
        self.assertNotIn(tool.GENUINE, steps["decoder"][1])
        self.assertEqual(steps["decoder"][2], {
            "test_prepared_dataset_of_the_configurable_preparation_decodes",
            "test_prepared_europe_negative_humidity_matches_independent_decode_and_original",
            "test_prepared_fluxes_of_all_stage_b_analyses_match_independent_decode"})
        self.assertGreaterEqual(len(steps["decoder"][1]), 14)
        self.assertGreaterEqual(len(steps["dataset"][1]), 7)
        self.assertIn("test_eccodes_binding_loads_the_pinned_windows_libraries", steps["binding"][1])
        for arguments, _, _ in steps.values():
            self.assertIn("--test-threads=1", arguments)

    def test_unknown_declaration_fails(self):
        with self.assertRaises(ValueError):
            tool.declared_tests("#[test]\nasync fn a() {}")


class PinnedInputs(unittest.TestCase):
    def test_every_package_has_a_hash_and_the_library_is_the_recorded_one(self):
        text = (ROOT / "scripts/windows/eccodes-win-64.lock").read_text(encoding="utf-8")
        urls = text.split("@EXPLICIT\n")[1].splitlines()
        pattern = r"https://conda\.anaconda\.org/conda-forge/(win-64|noarch)/[\w.+-]+\.conda#sha256:[0-9a-f]{64}"
        for url in urls:
            self.assertRegex(url, rf"^{pattern}$")
        package = json.loads(tool.PACKAGE.read_text(encoding="utf-8"))
        self.assertIn(f"https://conda.anaconda.org/{package['package']}.conda#sha256:{package['package_sha256']}", urls)

    def test_vendored_binding_is_the_published_crate_with_the_recorded_patch(self):
        """Take the patch back and compare every file with the published crate."""
        source = json.loads((VENDOR / "eccodes-source.json").read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as folder:
            crate = Path(folder) / "eccodes"
            shutil.copytree(VENDOR / "eccodes", crate, ignore=shutil.ignore_patterns("target", "Cargo.lock"))
            subprocess.run(["git", "apply", "-R", str(VENDOR / source["patch"])], cwd=crate, check=True)
            files = {path.relative_to(crate).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
                     for path in crate.rglob("*") if path.is_file()}
        self.assertEqual(files, source["files_sha256"])

    def test_cargo_uses_the_vendored_binding(self):
        manifest = (ROOT / "Cargo.toml").read_text(encoding="utf-8")
        self.assertIn('[patch.crates-io]\neccodes = { path = "vendor/eccodes" }\n', manifest)
        lock = (ROOT / "Cargo.lock").read_text(encoding="utf-8")
        entry = re.search(r'name = "eccodes"\nversion = "([^"]+)"\n(.*)', lock)
        self.assertEqual(entry.groups(), ("0.14.0", "dependencies = ["))


if __name__ == "__main__":
    unittest.main()
