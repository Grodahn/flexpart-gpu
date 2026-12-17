"""Check the #38 source crosswalk against the pinned git object, without building FLEXPART.

``reference-v1.json`` stays bound to the historical 11.1 pin. ``reference-v2.json``
(#322) re-points the same anchors and unchanged tolerances to the FLEXPART 11.2
target pin resolved through the #317 selector.
"""

import argparse
import json
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))

from oracle_reference import resolve_reference  # noqa: E402

LEGACY_REVISION = "c70586c2b7f5258850705325881c61f557ea9bd8"
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures/mass-ledger"
MANIFESTS = {"v1": "reference-v1.json", "v2": "reference-v2.json"}
VERSIONS = tuple(MANIFESTS)


def expected_revision(version):
    """The pin each crosswalk version is bound to; v1 never follows the selector."""
    if version == "v1":
        return LEGACY_REVISION
    return resolve_reference("target", root=FIXTURES.parents[1]).pinned_commit


def check(reference, repository, revision=LEGACY_REVISION):
    def git(*args):
        return subprocess.check_output(["git", "--no-replace-objects", "-c",
                                        f"safe.directory={Path(repository).resolve().as_posix()}",
                                        "-C", str(repository), *args])

    if reference["revision"] != revision:
        raise ValueError("unexpected FLEXPART revision")
    if git("rev-parse", "--verify", revision + "^{commit}").decode().strip() != revision:
        raise ValueError("missing pinned FLEXPART commit")
    anchors = reference["reference_anchors"]
    if not anchors:
        raise ValueError("empty source crosswalk")
    sources = {}
    for name, object_id, line, snippet in anchors:
        if name not in sources:
            path = f"{revision}:src/{name}"
            resolved = git("rev-parse", "--verify", path).decode().strip()
            lines = git("cat-file", "blob", resolved).decode("utf-8", errors="replace").splitlines()
            sources[name] = resolved, lines
        resolved, lines = sources[name]
        if resolved != object_id or not 1 <= line <= len(lines) or snippet not in lines[line - 1]:
            raise ValueError(f"source evidence mismatch at {name}:{line}")
    return len(anchors)


def check_successor(successor, predecessor):
    """v2 keeps the v1 ledger contract and tolerances; only source positions move."""
    for key in ("schema", "ledger_schema", "absolute_tolerance_kg", "relative_tolerance"):
        if successor[key] != predecessor[key]:
            raise ValueError(f"successor changed the ledger contract field {key}")
    if successor.get("supersedes") != "fixtures/mass-ledger/reference-v1.json":
        raise ValueError("successor must name the immutable v1 crosswalk")
    old = [(name, snippet) for name, _, _, snippet in predecessor["reference_anchors"]]
    new = [(name, snippet) for name, _, _, snippet in successor["reference_anchors"]]
    if old != new:
        raise ValueError("successor changed the cited files or statements")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repository", required=True, type=Path)
    parser.add_argument("--version", choices=VERSIONS, default="v1")
    args = parser.parse_args()
    manifest = FIXTURES / MANIFESTS[args.version]
    try:
        reference = json.loads(manifest.read_text(encoding="utf-8"))
        if args.version != "v1":
            check_successor(reference, json.loads((FIXTURES / MANIFESTS["v1"]).read_text(encoding="utf-8")))
        count = check(reference, args.repository, expected_revision(args.version))
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")
    print(json.dumps({
        "status": "source_crosswalk_verified",
        "version": args.version,
        "revision": reference["revision"],
        "anchors": count,
    }))


if __name__ == "__main__":
    main()
