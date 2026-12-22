#!/usr/bin/env python3
"""Regression checks for the #266 frozen CDS response and reader build receipt."""

import json
from pathlib import Path
import tempfile
import unittest

from check_reader_envelope import verified_reader_hash
from retrieve_reader_precipitation import ETEX, READER_REPORT, check_frozen_response, digest


class ReaderEnvelopeProvenanceTests(unittest.TestCase):
    def test_frozen_cds_response_rejects_replaced_bytes_with_updated_receipt(self):
        manifest = json.loads(READER_REPORT.read_text())
        response = manifest["cds_responses"][0]
        check_frozen_response(response)
        with self.assertRaisesRegex(ValueError, "differs from the frozen #266 archive"):
            check_frozen_response(dict(response, sha256="0" * 64))

    def test_reader_build_receipt_binds_the_pin_and_the_binary(self):
        pin = json.loads((ETEX.parents[1] / "reference/flexpart-11.2.json").read_text())["pinned_commit"]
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
            (path / "checkout-after.txt").write_text("0" * 40 + "\n")
            with self.assertRaisesRegex(ValueError, "does not attest the pinned checkout"):
                verified_reader_hash(binary)


if __name__ == "__main__":
    unittest.main()
