#!/usr/bin/env python3
"""Regression checks for the #266 frozen CDS response and reader build receipt."""

import json
from pathlib import Path
import tempfile
import unittest

from check_reader_envelope import MISSING_RAIN_DIAGNOSTIC, verified_reader_hash
from retrieve_reader_precipitation import EVIDENCE, check_frozen_response, digest


class ReaderEnvelopeProvenanceTests(unittest.TestCase):
    def test_frozen_cds_response_rejects_replaced_bytes_with_updated_receipt(self):
        manifest = json.loads((EVIDENCE / "run-manifest.json").read_text())
        response = manifest["cds_responses"][0]
        check_frozen_response(response)
        with self.assertRaisesRegex(ValueError, "differs from the frozen #266 archive"):
            check_frozen_response(dict(response, sha256="0" * 64))

    def test_reader_build_receipt_rejects_replaced_binary(self):
        root = EVIDENCE.parents[2]
        pin = json.loads((root / "reference/flexpart-11.1.json").read_text())["pinned_commit"]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            for when in ("before", "after"):
                (path / f"checkout-{when}.txt").write_text(pin + "\n")
            binary = path / "era5-reader-oracle"
            binary.write_bytes(b"reader test bytes")
            sha256 = digest(binary)
            (path / "build.sha256").write_text(f"{sha256}  /build/era5-reader-oracle\n")
            self.assertEqual(verified_reader_hash(binary), sha256)
            binary.write_bytes(b"replacement test bytes")
            with self.assertRaisesRegex(ValueError, "Reader binary differs"):
                verified_reader_hash(binary)

    def test_reader_build_receipt_binds_the_requested_reference(self):
        root = EVIDENCE.parents[2]
        legacy = json.loads((root / "reference/flexpart-11.1.json").read_text())["pinned_commit"]
        target = json.loads((root / "reference/flexpart-11.2.json").read_text())["pinned_commit"]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            binary = path / "era5-reader-oracle"
            binary.write_bytes(b"reader test bytes")
            (path / "build.sha256").write_text(f"{digest(binary)}  era5-reader-oracle\n")
            for when in ("before", "after"):
                (path / f"checkout-{when}.txt").write_text(target + "\n")
            self.assertEqual(verified_reader_hash(binary, "11.2"), digest(binary))
            with self.assertRaisesRegex(ValueError, "does not attest the pinned checkout"):
                verified_reader_hash(binary)
            for when in ("before", "after"):
                (path / f"checkout-{when}.txt").write_text(legacy + "\n")
            with self.assertRaisesRegex(ValueError, "does not attest the pinned checkout"):
                verified_reader_hash(binary, "11.2")

    def test_missing_rain_diagnostic_is_version_specific(self):
        self.assertEqual(set(MISSING_RAIN_DIAGNOSTIC), {"11.1", "11.2"})
        self.assertNotEqual(MISSING_RAIN_DIAGNOSTIC["11.1"], MISSING_RAIN_DIAGNOSTIC["11.2"])


if __name__ == "__main__":
    unittest.main()
