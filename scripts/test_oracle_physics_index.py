"""The #326 handoff index must stay equal to the inventory and the audited successors (#322)."""

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import oracle_physics_index as index  # noqa: E402


class PhysicsIndexTests(unittest.TestCase):
    def test_committed_index_matches_audited_successors(self):
        result = index.check()
        self.assertEqual(result["state"], "PASS")
        self.assertIn("PHYS-PREC-204-V2", result["successors"])
        self.assertEqual(result["not_regenerated"], [])

    def test_rebind_list_excludes_regeneration_tooling(self):
        for entry in index.build_index()["successors"]:
            for consumer in entry["consumers_to_rebind"]:
                self.assertNotIn("11_2", consumer["path"], entry["family"])
                self.assertNotIn("_v2", consumer["path"], entry["family"])

    def test_stale_index_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            stale = Path(directory) / "physics-index-v1.json"
            stale.write_bytes(index.INDEX.read_bytes().replace(b"PHYS-PREC-204", b"PHYS-PREC-205", 1))
            with patch.object(index, "INDEX", stale), self.assertRaisesRegex(ValueError, "stale"):
                index.check()


if __name__ == "__main__":
    unittest.main()
