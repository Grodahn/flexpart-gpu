"""Fail-closed regressions for the FLEXPART 11.2 top-boundary successor (#322)."""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import regenerate_top_boundary_11_2 as top  # noqa: E402
from oracle_reference import resolve_reference  # noqa: E402


class TopBoundaryV3Tests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.fixture = Path(directory.name) / "top-boundary-v3"
        shutil.copytree(top.FIXTURE, self.fixture)
        # The audit reports fixture paths relative to the repository.
        self.fixture_in_root = top.ROOT / "target" / "test-top-boundary-v3"

    def audit(self):
        if self.fixture_in_root.exists():
            shutil.rmtree(self.fixture_in_root)
        shutil.copytree(self.fixture, self.fixture_in_root)
        self.addCleanup(shutil.rmtree, self.fixture_in_root, True)
        return top.audit(self.fixture_in_root)

    def rehash(self):
        manifest = json.loads((self.fixture / "manifest.json").read_text())
        manifest["files_sha256"] = {name: top.digest(self.fixture / name) for name in manifest["files_sha256"]}
        (self.fixture / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")

    def test_committed_successor_audits_and_matches_11_1(self):
        result = self.audit()
        self.assertEqual(result["state"], "PASS")
        for experiment in result["legacy_comparison"].values():
            self.assertTrue(experiment["decoded_science_identical"])
            self.assertTrue(all(experiment["raw_bytes_identical"].values()))

    def test_changed_raw_output_fails_even_when_rehashed(self):
        path = self.fixture / "direct-180/output.txt"
        lines = path.read_text().splitlines()
        lines[-1] = lines[-1].replace("T", "F") if lines[-1].endswith("T") else lines[-1][:-1] + "T"
        path.write_text("\n".join(lines) + "\n")
        self.rehash()
        with self.assertRaises((ValueError, KeyError)):
            self.audit()

    def test_changed_unwrapped_control_fails_even_when_rehashed(self):
        path = self.fixture / "flagged-213/output-unwrapped.txt"
        lines = path.read_text().splitlines()
        index = next(i for i, line in enumerate(lines) if line.startswith("ADVANCE"))
        lines[index] = lines[index][:-1] + ("F" if lines[index].endswith("T") else "T")
        path.write_text("\n".join(lines) + "\n")
        self.rehash()
        with self.assertRaises(ValueError):
            self.audit()

    def test_legacy_revision_relabel_fails(self):
        manifest = json.loads((self.fixture / "manifest.json").read_text())
        manifest["pinned_commit"] = resolve_reference("historical", version="11.1", root=top.ROOT).pinned_commit
        (self.fixture / "manifest.json").write_text(json.dumps(manifest))
        with self.assertRaises(ValueError):
            self.audit()

    def test_single_build_is_not_reproducibility(self):
        path = self.fixture / "reproducibility.json"
        document = json.loads(path.read_text())
        for experiment in document["experiments"].values():
            experiment["runs"] = experiment["runs"][:1] * 2
        path.write_text(json.dumps(document, indent=2) + "\n")
        self.rehash()
        with self.assertRaises(ValueError):
            self.audit()

    def test_generation_never_overwrites_the_successor(self):
        with self.assertRaises(ValueError):
            top.generate()


if __name__ == "__main__":
    unittest.main()
