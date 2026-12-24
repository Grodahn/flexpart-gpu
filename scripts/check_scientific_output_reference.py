#!/usr/bin/env python3
"""Check the #40 source crosswalk of the produced-output contract against the pin."""
import argparse
import json
from pathlib import Path
import subprocess
import sys

from oracle_reference import release_pin

ROOT = Path(__file__).resolve().parents[1]
CROSSWALK = ROOT / "fixtures/output/reference-v1.json"


def check(reference, checkout, revision):
    """Every anchor must name the exact blob, line and statement of the pin."""
    def git(*args):
        return subprocess.check_output(["git", "--no-replace-objects", "-c",
                                        f"safe.directory={Path(checkout).resolve().as_posix()}",
                                        "-C", str(checkout), *args])

    if reference["revision"] != revision:
        raise ValueError("unexpected FLEXPART revision")
    if not reference["reference_anchors"]:
        raise ValueError("empty source crosswalk")
    sources = {}
    for anchor in reference["reference_anchors"]:
        name, blob, line = anchor["source"], anchor["blob"], anchor["line"]
        if name not in sources:
            resolved = git("rev-parse", "--verify", f"{revision}:src/{name}").decode().strip()
            sources[name] = resolved, git("cat-file", "blob", resolved).decode("utf-8", "replace").splitlines()
        resolved, lines = sources[name]
        if resolved != blob or not 1 <= line <= len(lines) or anchor["statement"] not in lines[line - 1]:
            raise ValueError(f"source evidence mismatch at {name}:{line} ({anchor['semantic']})")
    return len(reference["reference_anchors"])


def main():
    """Audit the committed crosswalk; any mismatch is a nonzero exit."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkout", required=True, type=Path, help="clone of the pinned release")
    args = parser.parse_args()
    try:
        count = check(json.loads(CROSSWALK.read_bytes()), args.checkout, release_pin(root=ROOT).pinned_commit)
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        print(json.dumps({"state": "FAIL", "error": str(error)}))
        return 1
    print(json.dumps({"state": "PASS", "anchors": count}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
