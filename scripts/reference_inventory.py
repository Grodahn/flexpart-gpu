#!/usr/bin/env python3
"""Lock the FLEXPART 11.2 migration inventory of reference evidence (#319).

The inventory (`docs/reference-inventory-v1.json`) partitions every tracked
scientific reference artifact into one family with one classification and one
accountable migration ticket. This checker is offline and read-only: it never
builds, runs or regenerates an oracle. It fails closed when

* a tracked file in the scan scope is unclassified or claimed twice;
* a declared artifact, producer or consumer is missing;
* a code file consumes an artifact without being declared (missing consumer),
  or a declared consumer no longer references its family; declared indirect
  bindings (path segments or a manifest field) are matched the same way;
* a family names an unregistered reference, a wrong commit, or claims the
  migration target without a verified #53 run-manifest receipt;
* a historical family gains an active consumer (promotion by relabelling);
* ownership or work-package assignment is duplicated or inconsistent;
* the tracked scan scope differs from the recorded scan receipt (stale basis).

Reference identity is resolved through the #317 selector; SHA values stay in
the per-release pins and run manifests instead of being duplicated here.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from oracle_reference import (  # noqa: E402
    ReferenceSelectionError,
    require_run_reference,
    resolve_reference,
)

ROOT = Path(__file__).resolve().parents[1]
INVENTORY = "docs/reference-inventory-v1.json"
OVERVIEW = "docs/reference-inventory.md"
SCHEMA = {"id": "flexpart-gpu.reference-migration-inventory", "version": 1}

# Tracked paths whose files must each belong to exactly one family or
# infrastructure entry. Direct routine probes outside these trees are matched
# by suffix.
SCOPE_PREFIXES = (
    "fixtures/", "reference/", "oracle/", "evaluation/",
    "docs/research/", "docs/benchmarks/", "tests/fixtures/",
)
SCOPE_SUFFIX_RULES = (("scripts/", ".f90"),)

# Files searched for undeclared consumers and hard-coded reference revisions.
CODE_SUFFIXES = (".rs", ".py", ".sh", ".yml", ".yaml", ".f90", ".wgsl", ".toml")
CODE_EXCLUDED_PREFIXES = ("fixtures/", "reference/", "evaluation/", "docs/", "tests/fixtures/")
SELF_PATHS = frozenset({
    "scripts/reference_inventory.py", "scripts/test_reference_inventory.py",
})

CLASSIFICATIONS = (
    "REGENERATE", "ANALYTICAL_UNCHANGED", "INDEPENDENT_REFERENCE_UNCHANGED",
    "HISTORICAL_ONLY", "REQUIRES_CONTRACT", "BLOCKED", "REGENERATED",
)
SUCCEEDABLE = ("REGENERATE", "REQUIRES_CONTRACT")
# #326/#327 handoff actions per binding: a path consumer either reads a
# regenerated artifact (rebind_artifact) or only builds a shared, unchanged
# driver source against the target objects (rebuild_on_target).
PLANNED_ACTIONS = {
    "path": ("rebind_artifact", "rebuild_on_target"),
    "revision_constant": ("rebind_revision_constant",),
    "indirect": ("rebind_artifact",),
}
KINDS = (
    "direct_routine_oracle", "full_executable", "generated_fixture",
    "source_decision", "analytical", "independent_flex_extract",
    "independent_provider", "observational", "benchmark",
    "paired_candidate_evidence", "input_definition",
)
INDEPENDENT_KINDS = ("independent_flex_extract", "independent_provider", "observational")
MIGRATION_TICKETS = (320, 321, 322, 323, 324, 325, 326)
CONSUMER_ROLES = ("active", "historical")
CONSUMER_VIA = ("path", "revision_constant", "indirect")
FAMILY_FIELDS = {
    "id", "title", "kind", "origin_issues", "classification", "rationale",
    "artifacts", "producers", "reference", "original_execution", "inputs",
    "external_prerequisites", "consumers", "comparison_policy",
    "migration_owner", "obligations", "depends_on", "blockers",
}
FAMILY_OPTIONAL = {
    "match_tokens", "flexpart_consumer_families", "no_active_consumer_reason",
    "successor_note", "successor_of", "planned_consumers", "adopted_consumers",
    "indirect_bindings",
}
UNIQUE_TOKEN_MIN_LENGTH = 10
FAMILY_ID = re.compile(r"[A-Z0-9]+(?:-[A-Z0-9]+)+")
ISSUE_REF = re.compile(r"#[0-9]+")


class InventoryError(ValueError):
    """The inventory is incomplete, inconsistent or stale."""


def require(condition, message):
    if not condition:
        raise InventoryError(message)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f"duplicate JSON key: {key}")
        result[key] = value
    return result


def load_inventory(root):
    path = Path(root) / INVENTORY
    try:
        document = json.loads(path.read_bytes(), object_pairs_hook=_unique_object)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise InventoryError(f"cannot read {INVENTORY}: {exc}") from exc
    require(isinstance(document, dict), "inventory must be a JSON object")
    return document


def _git(root, *args):
    result = subprocess.run(["git", *args], cwd=root, capture_output=True, check=False)
    if result.returncode != 0:
        raise InventoryError(f"git {' '.join(args)} failed: {result.stderr.decode(errors='replace').strip()}")
    return result.stdout


def tracked_index(root):
    """Map tracked paths to index blob ids; index bytes avoid CRLF checkouts."""
    entries = {}
    for record in _git(root, "ls-files", "-s", "-z").split(b"\0"):
        if not record:
            continue
        meta, path = record.split(b"\t", 1)
        entries[path.decode("utf-8")] = meta.split()[1].decode("ascii")
    return entries


def in_scope(path):
    if path.startswith(SCOPE_PREFIXES):
        return True
    return any(path.startswith(prefix) and path.endswith(suffix)
               for prefix, suffix in SCOPE_SUFFIX_RULES)


def is_code(path):
    return (path.endswith(CODE_SUFFIXES) and not path.startswith(CODE_EXCLUDED_PREFIXES)
            and path not in SELF_PATHS)


def scope_receipt(index):
    scope = sorted(path for path in index if in_scope(path))
    digest = hashlib.sha256("".join(f"{index[path]} {path}\n" for path in scope).encode("utf-8"))
    return {"tracked_scope_files": len(scope), "tracked_scope_sha256": digest.hexdigest()}


def _scope_delta(root, base_commit, index):
    """Best-effort listing of scope changes since the recorded scan commit."""
    try:
        listing = _git(root, "ls-tree", "-r", "-z", base_commit)
    except InventoryError:
        return "base commit unavailable for delta listing"
    base = {}
    for record in listing.split(b"\0"):
        if record:
            meta, path = record.split(b"\t", 1)
            path = path.decode("utf-8")
            if in_scope(path):
                base[path] = meta.split()[2].decode("ascii")
    current = {path: blob for path, blob in index.items() if in_scope(path)}
    changes = sorted(
        [f"added {p}" for p in current.keys() - base.keys()]
        + [f"removed {p}" for p in base.keys() - current.keys()]
        + [f"changed {p}" for p in current.keys() & base.keys() if current[p] != base[p]])
    shown = "; ".join(changes[:20])
    return f"{len(changes)} scope change(s) since {base_commit}: {shown}" if changes else \
        "scope equals base commit; receipt itself was edited"


def _covers(artifact, path):
    return path == artifact or (artifact.endswith("/") and path.startswith(artifact))


def _default_tokens(artifact, leaves):
    """Path spellings a consumer may use; bare or shared names would over-match."""
    stripped = artifact.rstrip("/")
    tokens = {stripped}
    relative = stripped.split("/", 1)[1] if "/" in stripped else ""
    if "/" in relative or "." in relative.rsplit("/", 1)[-1]:
        tokens.add(relative)
    leaf = stripped.rsplit("/", 1)[-1]
    if len(leaf) >= UNIQUE_TOKEN_MIN_LENGTH and sum(leaf in other for other in leaves) == 1:
        tokens.add(leaf)
    return tokens


def _json_pointer(document, pointer):
    for key in pointer.split("/")[1:]:
        document = document[key]
    return document


def _indirect_tokens(family, owners, index, root):
    """Code tokens of readers that never spell the artifact path (#387).

    A binding is either the artifact path as quoted segments, or the code that
    reads a named field of a tracked manifest. The manifest field must still
    name the artifact, so the declaration cannot outlive the real binding.
    """
    fid = family["id"]
    bindings = family.get("indirect_bindings", [])
    require(isinstance(bindings, list), f"{fid}: indirect_bindings must be a list")
    tokens = set()
    for binding in bindings:
        require(isinstance(binding, dict) and all(isinstance(v, str) and v for v in binding.values())
                and set(binding) in ({"token", "artifact"}, {"token", "artifact", "manifest", "pointer"}),
                f"{fid}: invalid indirect binding {binding!r}")
        token, artifact = binding["token"], binding["artifact"]
        require(token not in tokens, f"{fid}: duplicate indirect binding {token}")
        require(owners.get(artifact) == fid, f"{fid}: indirect binding outside the family: {artifact}")
        if "manifest" in binding:
            manifest, pointer = binding["manifest"], binding["pointer"]
            require(manifest in index, f"{fid}: missing indirect manifest {manifest}")
            try:
                named = _json_pointer(json.loads((root / manifest).read_text(encoding="utf-8")), pointer)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise InventoryError(f"{fid}: cannot resolve {manifest}{pointer}: {exc!r}") from exc
            require(named == artifact, f"{fid}: {manifest}{pointer} names {named!r}, not {artifact}")
            require(pointer.rsplit("/", 1)[-1] in token,
                    f"{fid}: indirect token {token} does not read {pointer}")
        else:
            require("/".join(re.findall(r'"([^"]+)"', token)) == artifact,
                    f"{fid}: indirect token {token} does not spell {artifact}")
        tokens.add(token)
    return tokens


def _leaf_names(index):
    """Final components of every tracked file and directory node, with repeats."""
    nodes = set()
    for path in index:
        parts = path.split("/")
        nodes.update("/".join(parts[:depth]) for depth in range(1, len(parts) + 1))
    return tuple(node.rsplit("/", 1)[-1] for node in nodes)


def _validate_reference(family, selections, legacy, root):
    reference = family["reference"]
    require(isinstance(reference, dict), f"{family['id']}: reference must be an object")
    require(set(reference) <= {"flexpart", "commit", "independent", "receipt"},
            f"{family['id']}: unknown reference fields")
    version = reference.get("flexpart")
    require(version == "none" or version in selections,
            f"{family['id']}: unregistered FLEXPART reference {version!r}")
    if version != "none":
        selection = selections[version]
        if "commit" in reference:
            require(reference["commit"] == selection.pinned_commit,
                    f"{family['id']}: reference commit differs from the {version} pin")
        if version not in legacy:
            receipt = reference.get("receipt")
            require(isinstance(receipt, str) and (root / receipt).is_file(),
                    f"{family['id']}: target reference {version} requires a #53 run-manifest receipt")
            try:
                document = json.loads((root / receipt).read_text(encoding="utf-8"))
                require_run_reference(selection, document)
            except (ReferenceSelectionError, OSError, json.JSONDecodeError) as exc:
                raise InventoryError(f"{family['id']}: invalid target receipt: {exc}") from exc
    else:
        require("commit" not in reference and "receipt" not in reference,
                f"{family['id']}: commit/receipt without a FLEXPART reference")
    independent = reference.get("independent", [])
    require(isinstance(independent, list), f"{family['id']}: independent must be a list")
    for path in independent:
        require((root / path).is_file(), f"{family['id']}: missing independent reference {path}")
    return version, independent


def _selections(root):
    """Registered selections by version plus the set of legacy (non-target) versions."""
    active = resolve_reference("active", root=root)
    target = resolve_reference("target", root=root)
    by_version = {active.version: active, target.version: target}
    registry = json.loads((root / "reference/flexpart-selection.json").read_text(encoding="utf-8"))
    for version in registry["historical_versions"]:
        by_version[version] = resolve_reference("historical", version=version, root=root)
    legacy = frozenset(registry["historical_versions"]) | {active.version}
    return by_version, legacy


def _validate_family_shape(family):
    require(isinstance(family, dict), "family must be an object")
    fid = family.get("id")
    require(isinstance(fid, str) and FAMILY_ID.fullmatch(fid), f"invalid family id {fid!r}")
    missing = FAMILY_FIELDS - set(family)
    unknown = set(family) - FAMILY_FIELDS - FAMILY_OPTIONAL
    require(not missing, f"{fid}: missing fields {sorted(missing)}")
    require(not unknown, f"{fid}: unknown fields {sorted(unknown)}")
    require(family["kind"] in KINDS, f"{fid}: unknown kind {family['kind']!r}")
    require(family["classification"] in CLASSIFICATIONS,
            f"{fid}: unknown classification {family['classification']!r}")
    for field in ("title", "rationale", "original_execution", "comparison_policy"):
        require(isinstance(family[field], str) and family[field].strip(), f"{fid}: empty {field}")
    for field in ("artifacts", "producers", "inputs", "external_prerequisites",
                  "obligations", "depends_on", "blockers", "consumers"):
        require(isinstance(family[field], list), f"{fid}: {field} must be a list")
    require(family["origin_issues"] and all(type(i) is int for i in family["origin_issues"]),
            f"{fid}: origin_issues must name integer issues")
    tokens = family.get("match_tokens", [])
    require(isinstance(tokens, list) and all(isinstance(t, str) and len(t) >= 6 for t in tokens),
            f"{fid}: match_tokens must be strings of at least six characters")
    for blocker in family["blockers"]:
        require(isinstance(blocker, str) and ISSUE_REF.match(blocker),
                f"{fid}: blocker must start with an issue reference")


def _validate_classification(family, version, independent, families_by_id):
    fid, classification = family["id"], family["classification"]
    owner = family["migration_owner"]
    active = [c for c in family["consumers"] if c["role"] == "active"]
    if classification == "HISTORICAL_ONLY":
        require(owner is None, f"{fid}: historical families have no migration owner")
        require(not active, f"{fid}: historical family has active consumers "
                f"{[c['path'] for c in active]}; reclassify instead of relabelling")
        return
    require(owner in MIGRATION_TICKETS, f"{fid}: migration owner must be one of {MIGRATION_TICKETS}")
    require(family["obligations"], f"{fid}: active families need concrete obligations")
    require(active or family.get("no_active_consumer_reason"),
            f"{fid}: active family without an active consumer")
    if classification == "REGENERATE":
        require(version != "none", f"{fid}: REGENERATE requires the FLEXPART reference it replaces")
    if classification == "ANALYTICAL_UNCHANGED":
        require(family["kind"] == "analytical" and version == "none",
                f"{fid}: analytical families carry no FLEXPART reference")
    if classification == "INDEPENDENT_REFERENCE_UNCHANGED":
        require(family["kind"] in INDEPENDENT_KINDS and independent,
                f"{fid}: independent families need an independent pin or manifest")
        consumers = family.get("flexpart_consumer_families")
        require(isinstance(consumers, list), f"{fid}: flexpart_consumer_families required")
        for other in consumers:
            require(other in families_by_id and other != fid,
                    f"{fid}: unknown FLEXPART consumer family {other}")
    if classification in ("REQUIRES_CONTRACT", "BLOCKED"):
        require(family["blockers"], f"{fid}: {classification} requires named blockers")
    if classification == "REGENERATED":
        _validate_successor(family, version, families_by_id)
    else:
        require("successor_of" not in family and "planned_consumers" not in family and "adopted_consumers" not in family,
                f"{fid}: only REGENERATED families name a predecessor or planned consumers")


def _validate_successor(family, version, families_by_id):
    """A REGENERATED family is the target-reference successor of an active family.

    Its #53 receipt is enforced by _validate_reference. The planned consumer
    map is the #326/#327 handoff: every entry is an active consumer of the
    predecessor, with the action implied by how that consumer binds today.
    """
    fid = family["id"]
    predecessor = families_by_id.get(family.get("successor_of"))
    require(predecessor is not None and predecessor["id"] != fid,
            f"{fid}: successor_of must name another family")
    require(predecessor["classification"] in SUCCEEDABLE,
            f"{fid}: predecessor {predecessor['id']} is {predecessor['classification']}, not {SUCCEEDABLE}")
    require(predecessor["migration_owner"] == family["migration_owner"],
            f"{fid}: successor and predecessor have different owners")
    require(predecessor["reference"]["flexpart"] != version,
            f"{fid}: successor must change the FLEXPART reference of {predecessor['id']}")
    planned = family.get("planned_consumers")
    require(isinstance(planned, list), f"{fid}: planned_consumers required")
    current = {c["path"]: c.get("via", "path") for c in predecessor["consumers"] if c["role"] == "active"}
    adopted = family.get("adopted_consumers", [])
    require(isinstance(adopted, list), f"{fid}: invalid adopted_consumers")
    active = {c["path"] for c in family["consumers"] if c["role"] == "active"} | set(family["producers"])
    adopted_paths = set()
    for entry in adopted:
        require(isinstance(entry, dict) and set(entry) == {"path", "binding", "effective_path", "issue"},
                f"{fid}: invalid adoption entry")
        path = entry["path"]
        require(path not in adopted_paths and entry["binding"] in PLANNED_ACTIONS
                and entry["effective_path"] in active and type(entry["issue"]) is int,
                f"{fid}: invalid adopted binding {path}")
        require(path not in current, f"{fid}: adopted consumer still active on predecessor: {path}")
        current[path] = entry["binding"]
        adopted_paths.add(path)
    seen = set()
    for entry in planned:
        require(isinstance(entry, dict) and set(entry) == {"path", "action"},
                f"{fid}: invalid planned consumer {entry!r}")
        path, action = entry["path"], entry["action"]
        require(path in current, f"{fid}: planned consumer {path} is not an active consumer of "
                                 f"{predecessor['id']}")
        require(path not in seen, f"{fid}: planned consumer {path} listed twice")
        seen.add(path)
        allowed = PLANNED_ACTIONS[current[path]]
        require(action in allowed, f"{fid}: {path} binds by {current[path]}; plan one of {allowed}")
    require(adopted_paths <= seen, f"{fid}: adoption outside the planned handoff")


def _validate_successor_coverage(families_by_id, references):
    """Successors of one predecessor jointly plan every active consumer exactly once.

    ``references(path, artifacts)`` tells whether a consumer names any of the
    given artifacts; it keeps ``rebuild_on_target`` honest: such a consumer
    names a shared driver source of the predecessor and none of its outputs.
    """
    planned = {}
    adopted = {}
    for family in families_by_id.values():
        if family["classification"] != "REGENERATED":
            continue
        predecessor = families_by_id[family["successor_of"]]
        sources = [a for a in predecessor["artifacts"] if a.endswith(CODE_SUFFIXES)]
        outputs = [a for a in predecessor["artifacts"] if not a.endswith(CODE_SUFFIXES)]
        for entry in family["planned_consumers"]:
            if entry["action"] == "rebuild_on_target":
                require(references(entry["path"], sources) and not references(entry["path"], outputs),
                        f"{family['id']}: {entry['path']} reads regenerated outputs of "
                        f"{predecessor['id']}; plan rebind_artifact")
        adopted.setdefault(family["successor_of"], set()).update(c["path"] for c in family.get("adopted_consumers", []))
        bucket = planned.setdefault(family["successor_of"], [])
        bucket.extend(entry["path"] for entry in family["planned_consumers"])
    for predecessor, paths in planned.items():
        active = {c["path"] for c in families_by_id[predecessor]["consumers"] if c["role"] == "active"}
        active.update(adopted.get(predecessor, set()))
        require(len(paths) == len(set(paths)),
                f"{predecessor}: a consumer is planned by more than one successor")
        require(set(paths) == active,
                f"{predecessor}: successors leave consumers unplanned: {sorted(active - set(paths))}")


def _validate_work_packages(document, families_by_id):
    packages = document.get("work_packages")
    require(isinstance(packages, list) and packages, "work_packages must be a non-empty list")
    assigned = {}
    package_ids = set()
    for package in packages:
        pid = package.get("id")
        require(isinstance(pid, str) and pid not in package_ids, f"duplicate work package {pid!r}")
        package_ids.add(pid)
        require(package.get("ticket") in MIGRATION_TICKETS, f"{pid}: unknown ticket")
        for field in ("title", "proof"):
            require(isinstance(package.get(field), str) and package[field].strip(),
                    f"{pid}: empty {field}")
        require(package.get("split") in ("ticket", "proposed_child_issue", "child_issue"),
                f"{pid}: invalid split")
        if package["split"] == "child_issue":
            require(type(package.get("child_issue")) is int, f"{pid}: child_issue number required")
        members = package.get("families")
        require(isinstance(members, list) and members, f"{pid}: empty family list")
        for fid in members:
            require(fid in families_by_id, f"{pid}: unknown family {fid}")
            require(fid not in assigned, f"duplicate ownership: {fid} in {assigned.get(fid)} and {pid}")
            assigned[fid] = pid
            owner = families_by_id[fid]["migration_owner"]
            require(owner == package["ticket"],
                    f"{pid}: family {fid} is owned by #{owner}, not #{package['ticket']}")
    for fid, family in families_by_id.items():
        if family["migration_owner"] is not None:
            require(fid in assigned, f"{fid}: active family is not in any work package")
        else:
            require(fid not in assigned, f"{fid}: historical family must not be in a work package")


def check(root=ROOT, *, check_receipt=True, check_overview=True):
    """Validate the committed inventory against the tracked tree."""
    root = Path(root).resolve()
    document = load_inventory(root)
    require(document.get("schema") == SCHEMA, "unsupported inventory schema")
    selections, legacy = _selections(root)
    index = tracked_index(root)
    leaves = _leaf_names(index)

    scan = document.get("scan")
    require(isinstance(scan, dict), "scan receipt missing")
    base = scan.get("base_commit")
    require(isinstance(base, str) and re.fullmatch(r"[0-9a-f]{40}", base),
            "scan base_commit must be a full commit id")
    if check_receipt:
        receipt = scope_receipt(index)
        if {k: scan.get(k) for k in receipt} != receipt:
            raise InventoryError("stale scan receipt: " + _scope_delta(root, base, index))

    families = document.get("families")
    require(isinstance(families, list) and families, "families must be a non-empty list")
    families_by_id = {}
    for family in families:
        _validate_family_shape(family)
        require(family["id"] not in families_by_id, f"duplicate family id {family['id']}")
        families_by_id[family["id"]] = family

    infrastructure = document.get("infrastructure")
    require(isinstance(infrastructure, list), "infrastructure must be a list")
    owners = {}

    def claim(artifact, owner):
        require(isinstance(artifact, str) and artifact and not artifact.startswith("/"),
                f"{owner}: invalid artifact path {artifact!r}")
        matched = [path for path in index if _covers(artifact, path)]
        require(matched, f"{owner}: missing reference artifact {artifact}")
        for path in matched:
            require(path not in owners, f"duplicate ownership of {path}: {owners.get(path)} and {owner}")
            owners[path] = owner

    for entry in infrastructure:
        eid = entry.get("id")
        require(isinstance(eid, str) and FAMILY_ID.fullmatch(eid), f"invalid infrastructure id {eid!r}")
        require(eid not in families_by_id, f"infrastructure id {eid} collides with a family")
        require(isinstance(entry.get("reason"), str) and entry["reason"].strip(), f"{eid}: reason required")
        owner = entry.get("owner_issue")
        require(owner is None or type(owner) is int, f"{eid}: owner_issue must be an issue number or null")
        require(not entry.get("revision_bound") or owner is not None,
                f"{eid}: revision-bound infrastructure needs an owner issue")
        for artifact in entry.get("paths", []):
            claim(artifact, eid)
        for site in entry.get("revision_binding_sites", []):
            require(site in index, f"{eid}: missing revision binding site {site}")

    for family in families:
        fid = family["id"]
        for artifact in family["artifacts"]:
            claim(artifact, fid)
        require(family["artifacts"] or family["classification"] == "BLOCKED",
                f"{fid}: only BLOCKED families may lack artifacts")
        for producer in family["producers"]:
            require(producer in index, f"{fid}: missing producer {producer}")

    unclassified = sorted(path for path in index if in_scope(path) and path not in owners)
    require(not unclassified, f"unclassified reference artifacts: {unclassified[:20]}")

    # Consumers: declared consumers must consume; consuming code must be declared.
    code = {path for path in index if is_code(path)}
    text_cache = {}

    def text(path):
        if path not in text_cache:
            try:
                text_cache[path] = (root / path).read_text(encoding="utf-8", errors="ignore")
            except OSError as exc:
                raise InventoryError(f"cannot read {path}: {exc}") from exc
        return text_cache[path]

    legacy_commits = {selections[v].pinned_commit for v in legacy}
    # A successor's producers necessarily read the predecessor's shared driver
    # sources and templates; they are accounted for as producers, not consumers.
    successor_producers = {}
    for family in families:
        if family.get("successor_of"):
            successor_producers.setdefault(family["successor_of"], set()).update(family["producers"])
    declared_any = set()
    for family in families:
        fid = family["id"]
        tokens = set(family.get("match_tokens", []))
        for artifact in family["artifacts"]:
            tokens |= _default_tokens(artifact, leaves)
        indirect = _indirect_tokens(family, owners, index, root)
        unused_indirect = set(indirect)
        declared = {}
        for consumer in family["consumers"]:
            require(isinstance(consumer, dict) and set(consumer) <= {"path", "role", "via"},
                    f"{fid}: invalid consumer entry {consumer!r}")
            path, role = consumer.get("path"), consumer.get("role")
            via = consumer.get("via", "path")
            require(role in CONSUMER_ROLES, f"{fid}: invalid consumer role {role!r}")
            require(via in CONSUMER_VIA, f"{fid}: invalid consumer binding {via!r}")
            require(path in index, f"{fid}: missing consumer {path}")
            require(path not in declared, f"{fid}: consumer {path} declared twice")
            declared[path] = role
            if via == "revision_constant":
                require(any(commit in text(path) for commit in (
                    {selections[family["reference"]["flexpart"]].pinned_commit}
                    if family.get("adopted_consumers") else legacy_commits)),
                        f"{fid}: consumer {path} no longer binds a registered legacy revision")
            elif via == "indirect":
                matched = {token for token in indirect if token in text(path)}
                require(matched, f"{fid}: consumer {path} matches no declared indirect binding")
                unused_indirect -= matched
            else:
                require(not tokens or any(token in text(path) for token in tokens),
                        f"{fid}: declared consumer {path} does not reference the family")
        declared_any |= set(declared) | set(family["producers"])
        own = {path for path, owner in owners.items() if owner == fid}
        exempt = set(family["producers"]) | successor_producers.get(fid, set())
        for path in sorted(code - own - exempt - set(declared)):
            if any(token in text(path) for token in tokens | indirect):
                raise InventoryError(f"{fid}: undeclared consumer {path}")
        require(not unused_indirect,
                f"{fid}: indirect bindings without a declared consumer: {sorted(unused_indirect)}")

    version_map = {}
    for family in families:
        version, independent = _validate_reference(family, selections, legacy, root)
        version_map[family["id"]] = (version, independent)
        for dependency in family["depends_on"]:
            require(dependency in families_by_id and dependency != family["id"],
                    f"{family['id']}: unknown dependency {dependency}")
    for family in families:
        version, independent = version_map[family["id"]]
        _validate_classification(family, version, independent, families_by_id)
    def references(path, artifacts):
        return any(token in text(path) for artifact in artifacts
                   for token in _default_tokens(artifact, leaves))

    _validate_successor_coverage(families_by_id, references)
    _validate_work_packages(document, families_by_id)

    # Hard-coded legacy revisions in code are consumers that must be rebound.
    bound = declared_any | {site for entry in infrastructure
                            for site in entry.get("revision_binding_sites", [])}
    for path in sorted(code):
        if any(commit in text(path) for commit in legacy_commits):
            require(path in bound, f"undeclared legacy revision binding in {path}")

    if check_overview:
        overview = (root / OVERVIEW).read_text(encoding="utf-8")
        require(render_block(document) in overview,
                f"{OVERVIEW} generated block is stale; run scripts/reference_inventory.py render")
    return {
        "status": "PASS",
        "families": len(families),
        "scope_files": len([p for p in index if in_scope(p)]),
        "classifications": {c: sum(f["classification"] == c for f in families)
                            for c in CLASSIFICATIONS},
    }


BEGIN = "<!-- BEGIN GENERATED: scripts/reference_inventory.py render -->"
END = "<!-- END GENERATED -->"


def render_block(document):
    """Deterministic overview tables generated from the inventory."""
    families = {family["id"]: family for family in document["families"]}
    lines = [BEGIN, "", "### Families", "",
             "| Family | Kind | Origin | Classification | Owner / package |",
             "| --- | --- | --- | --- | --- |"]
    package_of = {fid: p["id"] for p in document["work_packages"] for fid in p["families"]}
    for fid, family in families.items():
        owner = family["migration_owner"]
        where = f"#{owner} / {package_of.get(fid, 'unassigned')}" if owner else "historical"
        origin = ", ".join(f"#{i}" for i in family["origin_issues"])
        lines.append(f"| {fid} | {family['kind']} | {origin} | {family['classification']} | {where} |")
    lines += ["", "### Work lists", ""]
    for ticket in MIGRATION_TICKETS:
        lines.append(f"#### #{ticket}")
        lines.append("")
        for package in document["work_packages"]:
            if package["ticket"] != ticket:
                continue
            split = {"ticket": "in ticket", "proposed_child_issue": "proposed child issue",
                     "child_issue": f"child #{package.get('child_issue')}"}[package["split"]]
            lines.append(f"- **{package['id']}** ({split}): {package['title']}. "
                         f"Families: {', '.join(package['families'])}.")
        lines.append("")
    lines.append(END)
    return "\n".join(lines)


def render_into(root=ROOT):
    root = Path(root)
    document = load_inventory(root)
    path = root / OVERVIEW
    content = path.read_text(encoding="utf-8")
    start, end = content.index(BEGIN), content.index(END) + len(END)
    path.write_text(content[:start] + render_block(document) + content[end:],
                    encoding="utf-8", newline="\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", nargs="?", default="check", choices=("check", "receipt", "render"))
    args = parser.parse_args()
    try:
        if args.command == "receipt":
            print(json.dumps(scope_receipt(tracked_index(ROOT)), sort_keys=True))
            return
        if args.command == "render":
            render_into(ROOT)
            return
        print(json.dumps(check(ROOT), sort_keys=True))
    except (InventoryError, ReferenceSelectionError) as exc:
        parser.exit(1, f"reference inventory check failed: {exc}\n")


if __name__ == "__main__":
    main()
