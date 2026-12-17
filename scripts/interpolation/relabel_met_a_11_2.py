#!/usr/bin/env python3
"""Relabel the packed #71 contract for its versioned FLEXPART 11.2 successor (#332).

``prepare_interpolation_fixtures.py`` is bound byte-for-byte by historical
evidence (``contract-v1.provenance.json`` records its SHA-256), so it stays
unchanged and keeps writing the labels of the 11.1 ``contract-v1`` layout.
This step runs after it on the freshly packed 11.2 outputs and rewrites only
those labels: the fixture and reference-manifest paths, the retained
real-column evidence paths and the release named in the scope prose.

Every label is replaced only if it holds exactly the historical value, so a
changed producer or a second application fails closed. No oracle value,
input or hash of executed evidence is touched; the fixture's canonical hash
in the provenance is recomputed because the contract text changed.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts" / "interpolation"))

from prepare_interpolation_fixtures import canonical_json_sha256  # noqa: E402

HISTORICAL_VERSION = "11.1"
TARGET_FIXTURE = "fixtures/interpolation/contract-v2.json"
REAL_EVIDENCE = {
    "pinned_oracle_evidence": (
        "target/ci-gate/vertical-column/real-comparison-report.json",
        "fixtures/interpolation/contract-v2/vertical-column/real-routine-oracle-output.txt"),
    "fixture_provenance_evidence": (
        "target/ci-gate/vertical-column/real-column-fixture-provenance.json",
        "fixtures/interpolation/contract-v2/vertical-column/real-column-fixture-provenance.json"),
}


class RelabelError(ValueError):
    """A label did not hold its exact historical value."""


def replace_value(container: dict, key: str, old: str, new: str, where: str) -> None:
    if container.get(key) != old:
        raise RelabelError(f"{where}/{key}: expected {old!r}, found {container.get(key)!r}")
    container[key] = new


def replace_once(container: dict, key: str, old: str, new: str, where: str) -> None:
    text = container.get(key)
    if not isinstance(text, str) or text.count(old) != 1:
        raise RelabelError(f"{where}/{key}: expected exactly one {old!r}")
    container[key] = text.replace(old, new)


def relabel_sample(sample: dict, version: str, where: str) -> None:
    for key, (old, new) in REAL_EVIDENCE.items():
        replace_value(sample["compatibility"], key, old, new, f"{where}/compatibility")
    replace_once(sample, "scope", f"pinned FLEXPART {HISTORICAL_VERSION} direct routine oracle",
                 f"pinned FLEXPART {version} direct routine oracle", where)


def relabel(contract: dict, provenance: dict, version: str) -> None:
    """Rewrite the historical labels of a packed contract and its provenance in place."""
    if version == HISTORICAL_VERSION:
        raise RelabelError("the historical contract keeps its labels")
    if contract["pinned_flexpart"]["version"] != version:
        raise RelabelError("contract was not packed for the requested release")
    for index, sample in enumerate(contract["real_data_samples"]):
        relabel_sample(sample, version, f"contract/real_data_samples/{index}")
    for index, sample in enumerate(provenance["real_data_samples"]):
        relabel_sample(sample, version, f"provenance/real_data_samples/{index}")
    replace_value(provenance["fixture_artifact"], "path", "fixtures/interpolation/contract-v1.json",
                  TARGET_FIXTURE, "provenance/fixture_artifact")
    replace_value(provenance["reference_manifest"], "path",
                  f"reference/flexpart-{HISTORICAL_VERSION}.json",
                  f"reference/flexpart-{version}.json", "provenance/reference_manifest")
    replace_once(provenance, "scope", f"pristine pinned FLEXPART {HISTORICAL_VERSION} interpolation",
                 f"pristine pinned FLEXPART {version} interpolation", "provenance")
    replace_once(provenance, "scope", "in contract-v1.json are", "in contract-v2.json are",
                 "provenance")


def write(path: Path, document: dict) -> None:
    path.write_bytes((json.dumps(document, indent=2) + "\n").encode("utf-8"))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--contract", type=Path, required=True)
    parser.add_argument("--provenance", type=Path, required=True)
    parser.add_argument("--reference-manifest", type=Path, required=True)
    args = parser.parse_args()
    try:
        version = json.loads(args.reference_manifest.read_text(encoding="utf-8"))["version"]
        contract = json.loads(args.contract.read_text(encoding="utf-8"))
        provenance = json.loads(args.provenance.read_text(encoding="utf-8"))
        if provenance["fixture_artifact"]["sha256"] != canonical_json_sha256(args.contract):
            raise RelabelError("provenance does not describe the packed contract")
        relabel(contract, provenance, version)
        write(args.contract, contract)
        provenance["fixture_artifact"]["sha256"] = canonical_json_sha256(args.contract)
        write(args.provenance, provenance)
    except (RelabelError, KeyError, OSError, json.JSONDecodeError) as exc:
        print(f"contract relabel failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
