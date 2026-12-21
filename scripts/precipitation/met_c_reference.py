"""Explicit FLEXPART reference selection for the MET-C precipitation consumers (#372).

Python counterpart of ``src/reference/met_c.rs``. ``FLEXPART_GPU_MET_C_REFERENCE``
unset or ``11.1`` replays the immutable 11.1 artifacts; ``11.2`` selects the
#334 successors. Any other value fails closed. The repository's active
selection stays 11.1 until #327.

The #202 member-mapping decision is the same for both releases: #334 confirmed
it unchanged for 11.2. A 11.2 consumer binds it only through
``verify_member_mapping_11_2``, which proves that the confirmation keeps it in
force and that the 11.2 decoded rows equal the 11.1 rows the producers consume.
The producers of the unchanged independent references (#207 darain oracle,
#216 packing decision) therefore write byte-identical artifacts in either mode.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

ENV = "FLEXPART_GPU_MET_C_REFERENCE"
HISTORICAL, TARGET = "11.1", "11.2"
MANIFESTS = {HISTORICAL: "reference/flexpart-11.1.json", TARGET: "reference/flexpart-11.2.json"}
MAPPING_DECISION = "fixtures/accumulation/precipitation-member-mapping-v1.json"
MAPPING_EVIDENCE = {HISTORICAL: "fixtures/accumulation/precipitation-member-mapping-evidence-v1.json",
                    TARGET: "fixtures/accumulation/precipitation-member-mapping-evidence-v2.json"}
MAPPING_CONFIRMATION = "fixtures/accumulation/precipitation-member-mapping-11.2-confirmation.json"
# Decoded rows the #207/#216 producers consume; #334 requires them unchanged.
CONSUMED_MAPPING_KEYS = ("interpol_rain_cases", "rain_input_sha256", "prepared_members_rrint0",
                         "member_vs_interval_means", "tolerance_policy", "accumulated_input_sha256",
                         "runtime", "precip_messages_per_flux_file", "basetime_trailing_duplicate",
                         "max_abs_member_minus_darain_result")


class SelectionError(ValueError):
    """Unsupported selection or a broken 11.2 binding chain."""


def require(condition, message):
    if not condition:
        raise SelectionError("MET-C reference: " + message)


def selected(environ=None):
    """Return the explicitly selected release; unset selects the active 11.1."""
    value = (os.environ if environ is None else environ).get(ENV)
    if value is None:
        return HISTORICAL
    require(value in MANIFESTS, f"unsupported {ENV}={value!r}; expected 11.1 or 11.2")
    return value


def canonical_sha256(path):
    """SHA-256 of the canonical LF bytes (fixtures are ``eol=lf``)."""
    return hashlib.sha256(Path(path).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def pinned_commit(root, release):
    return json.loads((Path(root) / MANIFESTS[release]).read_text())["pinned_commit"]


def temporal(root, release, fixtures):
    """Path, pinned SHA-256 and FLEXPART pin of the selected #119 original fixture.

    ``fixtures`` maps each release to the consumer's own ``(path, sha256)``, so
    the consumer names the artifacts it binds.
    """
    require(set(fixtures) == set(MANIFESTS), "temporal fixtures must cover 11.1 and 11.2")
    path, sha256 = fixtures[release]
    return Path(root) / path, sha256, pinned_commit(root, release)


def verify_member_mapping_11_2(root, confirmation_path=MAPPING_CONFIRMATION):
    """Prove the 11.2 binding of the #202 decision and return the v2 evidence."""
    root = Path(root)
    require(confirmation_path == MAPPING_CONFIRMATION, "unexpected 11.2 confirmation path")
    confirmation = json.loads((root / confirmation_path).read_text())
    historical = json.loads((root / MAPPING_EVIDENCE[HISTORICAL]).read_text())
    target = json.loads((root / MAPPING_EVIDENCE[TARGET]).read_text())
    require(confirmation["status"] == "CONFIRMED_UNCHANGED", "11.2 confirmation status")
    require(confirmation["decision"]["path"] == MAPPING_DECISION
            and confirmation["decision"]["sha256"] == canonical_sha256(root / MAPPING_DECISION)
            and confirmation["decision"]["remains_in_force"] is True, "11.2 confirmation decision binding")
    require(confirmation["evidence"]["decoded"] == MAPPING_EVIDENCE[TARGET]
            and confirmation["evidence"]["decoded_sha256"] == canonical_sha256(root / MAPPING_EVIDENCE[TARGET]),
            "11.2 decoded evidence binding")
    require(confirmation["references"]["target"]["pinned_commit"] == pinned_commit(root, TARGET)
            and confirmation["references"]["historical"]["pinned_commit"] == pinned_commit(root, HISTORICAL),
            "11.2 confirmation pins")
    for key in CONSUMED_MAPPING_KEYS:
        require(target.get(key) == historical.get(key), f"11.2 {key} differs from 11.1")
    require(all(identity["identical"] is True and identity["v1_sha256"] == identity["v2_sha256"]
                for identity in confirmation["raw_output_identity"].values()), "11.2 raw output identity")
    return target


def verify_selected_member_mapping(root, environ=None, confirmation_path=MAPPING_CONFIRMATION):
    """Fail closed unless the selected release keeps the consumed #202 inputs in force."""
    release = selected(environ)
    if release == TARGET:
        verify_member_mapping_11_2(root, confirmation_path)
    return release


# 11.2 consumer crosswalk of the #216 reader-clip anchor `src/windfields_mod.f90:2335-2348`
# (11.1). The 11.2 `readwind_ecmwf` keeps the `lt.0. -> 0.` clip for LSP (2160) and CP (2171).
PRECIPITATION_READER_CLIP_11_2 = "src/windfields_mod.f90:2152-2173"
WINDFIELDS_MOD_BLOB_11_2 = "2bcb60895dabd2aa4cdc416927005f55504d212d"


def verify_reader_clip_11_2(root):
    """Bind the crosswalk to the windfields_mod blob that #334 recorded for the 11.2 pin."""
    confirmation = json.loads((Path(root) / MAPPING_CONFIRMATION).read_text())
    blobs = confirmation["references"]["target"]["blobs"]
    require(blobs.get("src/windfields_mod.f90") == WINDFIELDS_MOD_BLOB_11_2, "11.2 reader-clip crosswalk blob")
    return PRECIPITATION_READER_CLIP_11_2
