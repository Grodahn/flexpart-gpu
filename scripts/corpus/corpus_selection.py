"""Read the current synthetic corpus routing contract without opening an adapter."""

import argparse
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
INDEX = Path("fixtures/corpus/corpus.json")
CASE_REVISIONS = Path("fixtures/corpus/case-revisions.json")


def load_index(root=ROOT):
    index = json.loads((root / INDEX).read_bytes())
    if index["version"] != 2:
        raise ValueError(f"unsupported active corpus index version: {index['version']}")
    return index


def synthetic_cases(index, *, oracle=False):
    """List current cases in index order for the selected execution role."""
    routes = {"candidate-and-oracle"} if oracle else {"candidate", "candidate-and-oracle"}
    return [entry["id"] for entry in index["cases"]
            if entry["status"] == "implemented" and entry.get("synthetic") in routes]


def reject_superseded(index, case):
    if case in index["superseded_cases"]:
        raise ValueError(f"{case}: superseded PBL case; see fixtures/corpus/pbl-r1-history.json")


def oracle_case_revision(root, index, case, reference_version):
    """Resolve a scientific revision to its own inputs and reject mixed registrations."""
    reject_superseded(index, case)
    revisions = json.loads((root / CASE_REVISIONS).read_bytes())
    if revisions["schema"] != "flexpart-gpu.case-revisions.v2":
        raise ValueError("unsupported corpus case revisions")
    registered = [entry for entry in revisions["case_revisions"] if entry["id"] == case]
    replaces = {prior for prior, current in index["superseded_cases"].items() if current == case}
    if not registered and not replaces:
        return None
    active = [entry for entry in index["cases"] if entry["id"] == case]
    if (len(registered) != 1 or len(active) != 1
            or any(entry["id"] == case for entry in index["reference_successors"])):
        raise ValueError(f"{case}: missing or ambiguous scientific case revision registration")
    revision, = registered
    manifest = f"fixtures/corpus/cases/{case}.json"
    fixture = f"fixtures/corpus/fortran/{case}"
    if (revision["reference"] != reference_version or revision["revises"] not in replaces
            or revision["predecessor_status"] != "superseded"
            or revision["manifest"] != manifest or revision["fixture"] != fixture
            or active[0]["candidate"]["fixture"] != manifest
            or active[0]["oracle"]["fixture"] != fixture + "/"
            or case not in synthetic_cases(index, oracle=True)):
        raise ValueError(f"{case}: incompatible scientific case revision registration")
    return revision


def oracle_fixture_case(index, case):
    reject_superseded(index, case)
    if case in synthetic_cases(index, oracle=True):
        return case
    successors = [entry["predecessor"] for entry in index["reference_successors"] if entry["id"] == case]
    if len(successors) == 1 and successors[0] in synthetic_cases(index, oracle=True):
        return successors[0]
    raise ValueError(f"{case}: unknown synthetic oracle case")


def build_features(case):
    """Cargo features that the candidate needs: only a build with ecCodes reads the weather of the canonical route (#520)."""
    import canonical_route  # only the runner asks; other callers import this module as part of a package

    return "eccodes" if canonical_route.is_registered(case) else ""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("route", choices=("candidate", "candidate-features", "oracle", "oracle-fixture"))
    parser.add_argument("case", nargs="?")
    args = parser.parse_args()
    index = load_index()
    try:
        if args.route == "oracle-fixture":
            print(oracle_fixture_case(index, args.case))
        elif args.route == "candidate-features":
            print(build_features(args.case))
        elif args.case is None:
            print(" ".join(synthetic_cases(index, oracle=args.route == "oracle")))
        elif args.route == "candidate":
            reject_superseded(index, args.case)
            if args.case not in synthetic_cases(index):
                raise ValueError(f"{args.case}: unknown synthetic candidate case")
        else:
            parser.error("use oracle-fixture to resolve an explicit oracle case")
    except ValueError as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
