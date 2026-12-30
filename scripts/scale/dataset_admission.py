#!/usr/bin/env python3
"""Check the receipt of a dataset admission audit against one dataset and one program (#813).

``m1-scale-run audit`` writes ``admission.json`` ([contract](../../docs/dataset-admission.md)). The receipt is valid only
for the dataset, the program, the decoder, the canonical schema and the ecCodes version that it names. Everything else
needs a new audit. The receipt says nothing about the device and replaces no check of a run.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys

import era5_dataset
from era5_dataset import require

SCHEMA = "flexpart-gpu.dataset-admission.v1"
# What the program itself decides. An execution file names all of them.
PROGRAM = ("executable_sha256", "eccodes_api_version", "canonical_schema")


def identity(receipt):
    """The identities that make a receipt valid for a run."""
    return {"dataset_sha256": receipt["dataset"]["dataset_sha256"], "decoder_ids": receipt["decoder_ids"],
            "negative_humidity_cells": receipt["normalizations"]["negative_humidity_cells"],
            **{name: receipt["program"][name] for name in PROGRAM}}


def check_identity(receipt, expected):
    """Refuse a receipt that admits nothing, or another dataset or program than expected."""
    require(receipt.get("schema") == SCHEMA, "another audit version")
    require(receipt.get("state") == "ADMITTED", "the audit has not admitted the dataset")
    require(receipt["rejected_count"] == 0 and receipt["violation_count"] == 0 and receipt["rejected"] == [],
            "the receipt contradicts itself")
    found = identity(receipt)
    require(found.keys() == expected.keys(), f"the expected identities must be {sorted(found)}")
    for name, value in expected.items():
        require(found[name] == value, f"the receipt is for another {name}: {found[name]}, not {value}")
    return found


def check(receipt, manifest, expected):
    """Refuse every receipt that does not admit exactly this manifest with exactly the expected identities."""
    found = check_identity(receipt, expected)
    require(found["dataset_sha256"] == manifest["dataset_sha256"], "the receipt is for another dataset")
    entries = [(entry["valid_time_epoch_seconds"], entry["file_sha256"]) for entry in receipt["analyses"]]
    declared = [(entry["valid_time_epoch_seconds"], entry["sha256"]) for entry in manifest["analyses"]]
    require(receipt["analysis_count"] == len(entries) and entries == declared, "the receipt does not cover every analysis")
    require(all(entry["snapshot_sha256"] for entry in receipt["analyses"]), "an analysis has no canonical identity")
    return found


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("receipt", type=Path, help="admission.json of the audit")
    parser.add_argument("dataset", type=Path, help="dataset.json that a run will use")
    parser.add_argument("runner", type=Path, help="m1-scale-run that a run will use")
    args = parser.parse_args()
    receipt = era5_dataset.load_json(args.receipt)
    expected = identity(receipt) | {"executable_sha256": hashlib.sha256(args.runner.read_bytes()).hexdigest()}
    print(json.dumps(check(receipt, era5_dataset.load_json(args.dataset), expected), indent=1))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, KeyError, OSError) as error:
        sys.exit(f"REFUSED: {error}")
