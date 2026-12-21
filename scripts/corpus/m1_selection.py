#!/usr/bin/env python3
"""Explicit FLEXPART reference selection for the frozen M1 consumers (#374).

#320 regenerated the frozen #277 case on FLEXPART 11.2 as M1-ERA5-DET-320 and
#325 recorded the paired candidate evidence against it. A consumer binds either
the immutable 11.1 receipts or those 11.2 successors, never a mixture.

The selector is the existing ``FLEXPART_270_REFERENCE`` of the #270 replay, so
one variable names one release for the whole M1 chain in Rust and Python. Unset
replays 11.1 until #327 activates the target; every other value than ``11.1`` or
``11.2``, including an empty string, is rejected.

Consumers name both fixture paths literally (the reference inventory binds
consumers by path). Admission itself stays with the owners: #320
``verify_handoff`` and #325 ``verify``. This module only joins both receipts.
Binding a reference is provenance, not a scientific M1 acceptance: the recorded
``INPUT_MISMATCH`` stays the verdict.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import os
from pathlib import Path

import m1_reference_11_2 as reference_320
import rebaseline_m1_11_2 as rebaseline_325

ROOT = Path(__file__).resolve().parents[2]
ENVIRONMENT = "FLEXPART_270_REFERENCE"
HISTORICAL, TARGET = "11.1", "11.2"
RELEASES = (HISTORICAL, TARGET)
CASE_IDS = {HISTORICAL: "M1-ERA5-DET-277", TARGET: "M1-ERA5-DET-320"}
MANIFESTS = {HISTORICAL: "reference/flexpart-11.1.json", TARGET: "reference/flexpart-11.2.json"}

load = rebaseline_325.load
digest = rebaseline_325.digest


def require(condition, message):
    if not condition:
        raise ValueError(message)


def selected(value=None):
    """Return ``11.1`` or ``11.2``; unset selects the active legacy reference."""
    if value is None:
        value = os.environ.get(ENVIRONMENT, HISTORICAL)
    require(value in RELEASES, f"unsupported {ENVIRONMENT} selection {value!r}; expected 11.1 or 11.2")
    return value


def choose(historical, target, reference=None):
    """Pick the historical or target value for the selection."""
    return target if selected(reference) == TARGET else historical


def case_id(reference=None):
    """Canonical M1 case of the selected release."""
    return CASE_IDS[selected(reference)]


def pinned_commit(reference=None):
    """Pinned commit of the selected release manifest."""
    return load(ROOT / MANIFESTS[selected(reference)])["pinned_commit"]


def admit_reference(fixture):
    """Admit the #320 original 11.2 evidence through its owning fail-closed check."""
    fixture = Path(fixture)
    reference_320.verify_handoff(fixture, reference_320.target_selection())
    manifest = load(fixture / "run-manifest.json")
    require(manifest["cases"][0]["case_id"] == CASE_IDS[TARGET], "#320 run manifest case")
    return manifest


def admit_rebaseline(fixture, reference_fixture):
    """Admit the #325 candidate evidence and bind it to one #320 reference.

    Returns the #325 handoff. A verdict other than the recorded, unaccepted
    ``INPUT_MISMATCH`` is refused: reference adoption cannot change it.
    """
    fixture, reference_fixture = Path(fixture), Path(reference_fixture)
    admit_reference(reference_fixture)
    with contextlib.redirect_stdout(io.StringIO()):
        rebaseline_325.verify(argparse.Namespace(fixture=fixture))
    handoff = load(fixture / "handoff.json")
    require(handoff["case_id"] == CASE_IDS[TARGET] and handoff["reference"]["version"] == TARGET
            and handoff["reference"]["pinned_commit"] == pinned_commit(TARGET), "#325 handoff identity")
    require(handoff["input_equivalence_verdict"] == "INPUT_MISMATCH"
            and handoff["scientific_m1_verdict"] == "NOT_ACCEPTED", "#325 verdict changed")
    bound = {f"reference/m1-reference-11.2-v1/{name}": digest(reference_fixture / name)
             for name in ("handoff.json", "run-manifest.json")}
    candidates = [row for row in load(fixture / "run-manifest.json")["executions"] if row["role"] == "candidate"]
    require(candidates and all(row["attribution"] == "VERIFIED"
                               and all(row["inputs_sha256"].get(name) == value for name, value in bound.items())
                               for row in candidates),
            "#325 candidate executions do not consume this #320 reference")
    return handoff
