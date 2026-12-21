#!/usr/bin/env python3
"""Explicit FLEXPART reference selection for the MET-B direct-routine oracles (#371).

#333 regenerated the #118 shared-height, #186 interior-W and #120 surface-flux
time oracles on FLEXPART 11.2 as new versioned fixtures; the 11.1 fixtures
stay byte-identical. A consumer binds either the 11.1 fixture or its 11.2
successor, never a mixture.

The repository's active legacy validation reference remains 11.1 until #327
activates the target (docs/reference-environment.md), so an unset selection
replays 11.1. ``FLEXPART_GPU_MET_B_REFERENCE=11.2`` selects the target. Every
other value, including an empty string, is rejected rather than defaulted.

Consumers name both fixture paths literally (the inventory binds consumers by
path); this module only chooses one and fails closed on a report whose
release identity contradicts the selection.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ENVIRONMENT = "FLEXPART_GPU_MET_B_REFERENCE"
HISTORICAL, TARGET = "11.1", "11.2"
MANIFESTS = {HISTORICAL: "reference/flexpart-11.1.json", TARGET: "reference/flexpart-11.2.json"}
# Report schema version written by each release's frozen MET-B fixtures.
SCHEMA_VERSIONS = {HISTORICAL: 1, TARGET: 2}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def selected(value=None):
    """Return ``11.1`` or ``11.2``; unset selects the active legacy reference."""
    if value is None:
        value = os.environ.get(ENVIRONMENT)
        if value is None:
            return HISTORICAL
    require(value in MANIFESTS, f"unsupported {ENVIRONMENT} selection {value!r}; expected 11.1 or 11.2")
    return value


def choose(historical, target, reference=None):
    """Pick the historical or target value for the selection."""
    return target if selected(reference) == TARGET else historical


def release_label(reference=None):
    """Release prefix used in pinned oracle implementation identities."""
    return f"FLEXPART-{selected(reference)}"


def pinned_commit(reference=None):
    """Pinned commit of the selected release manifest."""
    manifest = ROOT / MANIFESTS[selected(reference)]
    return json.loads(manifest.read_text(encoding="utf-8"))["pinned_commit"]


def validate_report(report, reference=None, family=None):
    """Fail closed on a frozen report from another release than the selection.

    ``family`` is the #333 inventory family id a target report must carry.
    """
    reference = selected(reference)
    require(report["schema"]["version"] == SCHEMA_VERSIONS[reference],
            f"oracle report schema is not the {reference} fixture")
    provenance = report["provenance"]
    require(provenance["pinned_commit"] == pinned_commit(reference), f"oracle is not pinned to {reference}")
    clean = provenance.get("checkout_clean", provenance.get("checkout_clean_before_after"))
    require(clean is True, "oracle checkout was not clean")
    if reference == TARGET:
        require(provenance["reference_version"] == TARGET and report["family"] == family,
                "target oracle report has the wrong release family")
        require(report["delta_from_v1"]["raw_input_identical"] is True, "target oracle input changed")
    else:
        require("reference_version" not in provenance and "family" not in report,
                "historical oracle report carries a target identity")
    return report


def load_report(historical, target, family, override=None, reference=None):
    """Load and validate the selected frozen report.

    ``override`` is an explicit alternative report path (for example a fresh
    run); it must carry the same release identity as the selection.
    """
    path = Path(override) if override else ROOT / choose(historical, target, reference)
    return path, validate_report(json.loads(path.read_text(encoding="utf-8")), reference, family)


def executable_sha256(report, legacy_artifact, reference=None):
    """Linked oracle executable digest: v1 lists it per artifact, v2 records it once."""
    provenance = report["provenance"]
    if selected(reference) == TARGET:
        return provenance["executable_sha256"]
    return provenance["artifacts_sha256"][legacy_artifact]
