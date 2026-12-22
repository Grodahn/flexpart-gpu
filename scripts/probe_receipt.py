"""Verify the committed #53 receipts of the direct 11.2 physics probes (#322).

The receipts bind raw outputs, drivers and the linked original build of the
settling and top-boundary fixtures. The technical gate reproduces those outputs
(``gate_oracle.py``); this module only re-checks the committed bytes.
"""

import hashlib
import json
from pathlib import Path
import sys

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS / "provenance"))

from oracle_reference import release_pin, require_run_reference  # noqa: E402
import run_provenance as provenance  # noqa: E402

PROJECT = SCRIPTS.parent
RECEIPT_STATUS = "ORACLE_PROBE_EXECUTED"
class ProbeError(ValueError):
    """Missing, stale or inconsistent probe evidence; never a successful result."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise ProbeError(message)


TEXT_SUFFIXES = frozenset({".f90", ".sh", ".py", ".json", ".txt", ".md"})


def text_sha256(path: Path) -> str:
    """Hash text with normalized line endings, so Windows checkouts agree with CI."""
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def content_sha256(path: Path) -> str:
    """Line-ending independent identity for text evidence; exact bytes otherwise."""
    return text_sha256(path) if path.suffix in TEXT_SUFFIXES else hashlib.sha256(path.read_bytes()).hexdigest()


def verify(receipt: Path, *, family: str, files: dict[str, Path]) -> dict:
    """Fail closed unless a committed receipt still binds the committed bytes."""
    selection = release_pin(root=PROJECT)
    document = json.loads(receipt.read_bytes())
    require_run_reference(selection, document)
    provenance.verify_manifest_integrity(document)
    require(document["execution_receipt"]["status"] == RECEIPT_STATUS, "unexpected receipt status")
    require(document["execution_receipt"]["reference_manifest_sha256"] == selection.manifest_sha256,
            "receipt names another target pin")
    recorded = {**document["artifacts"]["inputs"], **document["artifacts"]["outputs"]}
    for name, path in files.items():
        key = f"{family}/{name}"
        require(key in recorded, f"receipt does not cover {name}")
        require(recorded[key] == content_sha256(path), f"committed bytes differ from the receipt: {name}")
    return document
