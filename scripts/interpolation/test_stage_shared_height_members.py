#!/usr/bin/env python3
"""Reader-receipt selection of the #270 member staging (#374); no staged inputs needed."""

import json
from pathlib import Path
import shutil
import tempfile
import unittest

import stage_shared_height_members as staging


class ReaderReceiptTests(unittest.TestCase):
    def test_both_releases_admit_the_same_four_analyses_and_sources(self):
        (old, old_reader), (new, new_reader) = map(staging.reader_receipts, ("11.1", "11.2"))
        self.assertEqual(old["cases"], new["cases"])
        self.assertEqual(len(new["cases"]), 4)
        for case in new["cases"]:
            for name in ("fort.15", "surface.grib", f"flux{case}", "complete.grib", "complete.float32"):
                self.assertEqual(old_reader["cases"][case]["sha256"][name], new_reader["cases"][case]["sha256"][name])
        self.assertNotIn("flexpart_reference", old_reader)
        self.assertEqual(new_reader["flexpart_reference"], "11.2")

    def test_selected_release_is_admitted(self):
        self.assertEqual(staging.reader_receipts()[1]["state"], "PASS")

    def test_invalid_selection_fails_before_any_output(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "members"
            for value in ("", "11.3"):
                with self.subTest(value=value), self.assertRaisesRegex(ValueError, "unsupported"):
                    staging.prepare(Path(temp), Path(temp), Path(temp), Path(temp), output, reference=value)
            self.assertFalse(output.exists())

    def test_changed_11_2_receipts_fail_closed(self):
        for name, field in (("reader/comparison.json", "flexpart_reference"), ("eta-w/handoff-manifest.json", None)):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temp:
                fixture = Path(shutil.copytree(staging.REFERENCE_11_2, Path(temp) / "reference"))
                document = json.loads((fixture / name).read_bytes())
                if field:
                    document[field] = "11.1"
                else:
                    document["cases"].popitem()
                (fixture / name).write_text(json.dumps(document), encoding="utf-8")
                with self.assertRaises(ValueError):
                    staging.reader_receipts("11.2", fixture)


if __name__ == "__main__":
    unittest.main()
