#!/usr/bin/env python3
"""Resolve the pinned FLEXPART reference during migration (#317).

Identity selection only: build, execution and artifact verification remain
with their existing owners. No environment-driven or implicit fallback.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from dataclasses import dataclass, replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = "reference/flexpart-selection.json"
ENVIRONMENTS = "reference/environments"
ENVIRONMENT_SCHEMA = {"id": "flexpart-gpu.oracle-environment", "version": 1}
ENVIRONMENT_FIELDS = frozenset({"schema", "environment", "base_manifest", "toolchain"})
# An environment may replace the toolchain. Flags, runtime settings, inputs and
# the source pin stay those of the release manifest it is derived from.
ENVIRONMENT_BUILD_FIELDS = frozenset({"fortran_compiler", "netcdf_fortran", "eccodes"})


class ReferenceSelectionError(ValueError):
    """Invalid reference selection or conflicting reference identity."""


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ReferenceSelectionError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _read_object(path):
    try:
        data = path.read_bytes()
        document = json.loads(data, object_pairs_hook=_unique_object)
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ReferenceSelectionError(f"cannot read {path}: {exc}") from exc
    if not isinstance(document, dict):
        raise ReferenceSelectionError(f"expected JSON object: {path}")
    return document, hashlib.sha256(data).hexdigest()


def _is_version(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9]+\.[0-9]+", value) is not None


@dataclass(frozen=True)
class ReferenceSelection:
    """A resolved source pin, not a certificate of successful execution."""

    mode: str
    version: str
    pinned_commit: str
    manifest_path: Path
    manifest_sha256: str
    active_version: str
    target_version: str
    environment: str | None = None

    def as_dict(self):
        record = {
            "mode": self.mode,
            "version": self.version,
            "pinned_commit": self.pinned_commit,
            "manifest_path": str(self.manifest_path),
            "manifest_sha256": self.manifest_sha256,
            "active_version": self.active_version,
            "target_version": self.target_version,
            "migration_pending": self.active_version != self.target_version,
            "status": "REFERENCE_IDENTITY_ONLY",
        }
        if self.environment is not None:
            record["environment"] = self.environment
        return record


def _pinned_contract(pin):
    """Return what an environment must inherit unchanged from its release."""
    contract = {key: value for key, value in pin.items()
                if key not in ENVIRONMENT_FIELDS | {"role", "notes"}}
    profile = dict(contract["execution_profile"])
    profile["build"] = {key: value for key, value in profile["build"].items()
                        if key not in ENVIRONMENT_BUILD_FIELDS}
    del profile["id"], profile["docker"]
    return dict(contract, execution_profile=profile)


def _select_environment(root, selection, environment):
    """Replace the toolchain manifest of a selection by a named environment."""
    if (not isinstance(environment, str)
            or re.fullmatch(r"[a-z0-9]+(?:[.-][a-z0-9]+)*", environment) is None):
        raise ReferenceSelectionError(f"invalid oracle environment: {environment!r}")
    path = root / ENVIRONMENTS / f"{environment}.json"
    document, digest = _read_object(path)
    base, _ = _read_object(selection.manifest_path)
    if (document.get("schema") != ENVIRONMENT_SCHEMA
            or document.get("environment", {}).get("id") != environment
            or document.get("base_manifest") != {
                "path": selection.manifest_path.relative_to(root).as_posix(),
                "sha256": selection.manifest_sha256}):
        raise ReferenceSelectionError(f"environment is not derived from the selected pin: {path}")
    try:
        unchanged = _pinned_contract(document) == _pinned_contract(base)
        profile_id = document["execution_profile"]["id"]
    except (KeyError, TypeError) as exc:
        raise ReferenceSelectionError(f"incomplete oracle environment: {path}") from exc
    if not unchanged:
        raise ReferenceSelectionError(f"environment changes the pinned release contract: {path}")
    if profile_id != f"flexpart-{selection.version}-single-thread.{environment}":
        raise ReferenceSelectionError(f"environment needs its own execution profile id: {path}")
    return replace(selection, manifest_path=path, manifest_sha256=digest, environment=environment)


def profile_environment(profile_id):
    """Return the environment named by an execution profile id, if any."""
    _, _, environment = str(profile_id).partition("-single-thread.")
    return environment or None


def resolve_reference(mode, *, version=None, environment=None, root=ROOT):
    """Resolve target, active, or an explicitly named historical version.

    Validate every registered pin, even when only one is selected. SHA values
    live in the per-release manifests, not in this selector or its registry.
    Without ``environment`` the qualified toolchain of the release applies.
    """
    root = Path(root).resolve()
    registry, _ = _read_object(root / REGISTRY)
    if (set(registry) != {"schema_version", "active_version", "target_version",
                          "historical_versions"}
            or type(registry["schema_version"]) is not int
            or registry["schema_version"] != 1):
        raise ReferenceSelectionError("unsupported reference selection registry")
    active = registry["active_version"]
    target = registry["target_version"]
    historical = registry["historical_versions"]
    if (not _is_version(active) or not _is_version(target)
            or not isinstance(historical, list)
            or not all(_is_version(item) for item in historical)
            or len(set(historical)) != len(historical)):
        raise ReferenceSelectionError("invalid registered reference versions")
    if target != active and target in historical:
        raise ReferenceSelectionError("unactivated target cannot be historical")
    pins = {}
    commits = set()
    for item in sorted({active, target, *historical}):
        path = root / "reference" / f"flexpart-{item}.json"
        pin, digest = _read_object(path)
        commit = pin.get("pinned_commit")
        if (pin.get("name") != "FLEXPART" or pin.get("version") != item
                or pin.get("pinned_tag") != f"v{item}"
                or pin.get("upstream_repository") != "https://gitlab.phaidra.org/flexpart/flexpart"
                or not isinstance(commit, str)
                or re.fullmatch(r"[0-9a-f]{40}", commit) is None
                or commit in commits):
            raise ReferenceSelectionError(f"invalid or ambiguous reference pin: {path}")
        commits.add(commit)
        pins[item] = (commit, path, digest)
    if mode == "historical":
        if version not in historical:
            raise ReferenceSelectionError("historical mode requires a registered historical version")
        selected = version
    elif mode in ("active", "target"):
        if version is not None:
            raise ReferenceSelectionError("explicit version is only allowed in historical mode")
        selected = active if mode == "active" else target
    else:
        raise ReferenceSelectionError(f"unknown reference selection: {mode}")
    commit, path, digest = pins[selected]
    selection = ReferenceSelection(mode, selected, commit, path, digest, active, target)
    if environment is not None:
        return _select_environment(root, selection, environment)
    return selection


def require_identity(selection, *, version, pinned_commit):
    """Reject a requested version/commit pair that differs from the selection."""
    if version != selection.version or pinned_commit != selection.pinned_commit:
        raise ReferenceSelectionError("reference version/commit does not match selection")


def require_run_reference(selection, document):
    """Check #53 reference bindings before consuming a run manifest.

    This is an additional expected-reference check, not a replacement for
    verify_manifest_integrity, verify_run_manifest or verify_artifact_set.
    """
    if (not isinstance(document, dict)
            or document.get("schema") != {"id": "flexpart-gpu.run-manifest", "version": 1}):
        raise ReferenceSelectionError("expected a #53 v1 run manifest")
    oracle = document.get("oracle")
    executions = document.get("executions")
    if (not isinstance(oracle, dict) or oracle.get("pinned_commit") != selection.pinned_commit
            or not isinstance(executions, list) or not executions):
        raise ReferenceSelectionError("run manifest has wrong or missing reference identity")
    oracle_count = 0
    for record in executions:
        if not isinstance(record, dict):
            raise ReferenceSelectionError("invalid run execution record")
        if record.get("role") == "oracle":
            oracle_count += 1
        if (record.get("role") == "oracle" or record.get("oracle_kind") is not None
                or record.get("oracle_revision") is not None):
            if record.get("oracle_revision") != selection.pinned_commit:
                raise ReferenceSelectionError("execution reference differs from selection")
            profile = record.get("oracle_profile")
            profile_id = profile.get("id") if isinstance(profile, dict) else profile
            if profile_environment(profile_id) != selection.environment:
                raise ReferenceSelectionError("execution environment differs from selection")
    if not oracle_count:
        raise ReferenceSelectionError("run manifest has no oracle execution")
    if selection.environment is not None:
        receipt = document.get("execution_receipt") or {}
        if (receipt.get("environment") != selection.environment
                or receipt.get("reference_manifest_sha256") != selection.manifest_sha256):
            raise ReferenceSelectionError("run receipt is not bound to the selected environment")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("active", "target", "historical"))
    parser.add_argument("--version", help="explicit version for historical replay")
    parser.add_argument("--environment", help="explicit oracle environment, e.g. resolute-eccodes-2.34.1")
    parser.add_argument("--expected-version")
    parser.add_argument("--expected-commit")
    parser.add_argument("--check-run-manifest", type=Path)
    parser.add_argument("--format", choices=("json", "manifest-path", "commit"), default="json")
    args = parser.parse_args()
    try:
        selection = resolve_reference(args.mode, version=args.version, environment=args.environment)
        if args.expected_version is not None or args.expected_commit is not None:
            require_identity(selection, version=args.expected_version,
                             pinned_commit=args.expected_commit)
        if args.check_run_manifest is not None:
            document, _ = _read_object(args.check_run_manifest)
            require_run_reference(selection, document)
    except ReferenceSelectionError as exc:
        parser.exit(1, f"reference selection failed: {exc}\n")
    if args.format == "manifest-path":
        print(selection.manifest_path)
    elif args.format == "commit":
        print(selection.pinned_commit)
    else:
        print(json.dumps(selection.as_dict(), sort_keys=True))


if __name__ == "__main__":
    main()
