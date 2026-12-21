#!/usr/bin/env python3
"""Verified #186 interior-W oracle of the selected FLEXPART release (#377).

The #188 and #190 device-evidence auditors compare against the report returned
here. ``met_b_reference`` owns the selection; each release keeps its own
evidence verifier:

- 11.1: the unchanged two-build provenance inventory of
  ``compare_interior_w_builds``, or a complete fresh run directory named by
  ``FLEXPART_GPU_INTERIOR_W_ORACLE``;
- 11.2: the #333 family check, which binds the report to its #53 run manifest,
  the qualified #318 objects and the raw files, plus the two independent builds
  of the reproducibility receipt. An override must satisfy the same family
  check and carry the frozen science.

The auditors name both fixtures literally (the inventory binds consumers by
path) and pass them in.
"""
from __future__ import annotations

import os
from pathlib import Path

import check_met_b_11_2
import met_b_reference
from compare_interior_w_builds import verified_frozen, verified_run

OVERRIDE = 'FLEXPART_GPU_INTERIOR_W_ORACLE'
KIND = 'interior-w'
FAMILY = check_met_b_11_2.FAMILY_ID[KIND]


def verified_target(directory):
    """Verify one 11.2 family directory against its #53 manifest and raw evidence."""
    return check_met_b_11_2.check_family(KIND, directory)


def verified_oracle(historical, target):
    """Return the fully verified report of the selected release, never a mixture."""
    override = os.environ.get(OVERRIDE)
    if met_b_reference.selected() == met_b_reference.TARGET:
        directory = (met_b_reference.ROOT / target).parent
        frozen = verified_target(directory)
        check_met_b_11_2.check_reproducibility(directory)
        oracle = verified_target(Path(override).parent) if override else frozen
        met_b_reference.require(oracle['scientific'] == frozen['scientific'], 'changed frozen 11.2 science')
    else:
        frozen = verified_frozen((met_b_reference.ROOT / historical).parent)
        oracle = verified_run(Path(override).parent) if override else frozen
    return met_b_reference.validate_report(oracle, family=FAMILY)


def require_release_identity(record_provenance, evidence_oracle, oracle, description):
    """Bind every release identity in a device record to the one verified oracle."""
    provenance = oracle['provenance']
    met_b_reference.require(record_provenance == provenance, 'oracle provenance mismatch')
    met_b_reference.require(evidence_oracle == {
        'implementation_id': f'{met_b_reference.release_label()} {description}',
        'revision': provenance['pinned_commit'],
        'executable_sha256': met_b_reference.executable_sha256(oracle, 'build/w-production-oracle'),
        'output_sha256': provenance['artifacts_sha256']['output.txt'],
    }, 'oracle release identity mismatch')
