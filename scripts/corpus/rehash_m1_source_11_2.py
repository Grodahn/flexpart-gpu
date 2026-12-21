#!/usr/bin/env python3
"""Rehash the shared ERA5 reader members against the #320 FLEXPART 11.2 preflight (#373).

``M1-SOURCE-ERA5`` is provider data independent of the FLEXPART version. Its
inventory obligation is to reuse the existing bytes and verify their hashes
before any 11.2 consumer relies on them. The #320 preflight records the
SHA-256 of every ``complete.grib``/``complete.float32`` reader member that the
11.2 original consumed; this check recomputes them from the shared data root.

Offline and read-only: no retrieval, no preparation and no model execution.
A missing member or a changed byte fails closed (exit status 1).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PREFLIGHT = ROOT / "fixtures/etex/m1-reference-11.2-v1/preflight-11.2.json"
# The #266 reader-review-4 envelopes consumed by the #320 original and #325 candidate.
READER_RUN = "Target/issue-266/reader-review-4"


def sha256(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def rehash(reader, preflight=PREFLIGHT):
    """Return one record per preregistered member file and the overall state."""
    members = json.loads(Path(preflight).read_text(encoding="utf-8"))["original_reader_members"]
    records = []
    for member, files in sorted(members.items()):
        for name, expected in sorted(files.items()):
            path = Path(reader) / member / name
            actual = sha256(path) if path.is_file() else None
            records.append({"member": member, "file": name, "expected_sha256": expected,
                            "sha256": actual, "match": actual == expected})
    state = "PASS" if records and all(record["match"] for record in records) else "FAIL"
    return {"state": state, "members": records}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reader", type=Path,
                        help=f"reader envelope directory (default $FLEXPART_DATA_ROOT/{READER_RUN})")
    args = parser.parse_args()
    reader = args.reader
    if reader is None:
        data_root = os.environ.get("FLEXPART_DATA_ROOT")
        if not data_root:
            print(json.dumps({"state": "BLOCKED", "reason": "FLEXPART_DATA_ROOT is not configured"}))
            return 1
        reader = Path(data_root) / READER_RUN
    result = rehash(reader)
    print(json.dumps(result, indent=1))
    return 0 if result["state"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
