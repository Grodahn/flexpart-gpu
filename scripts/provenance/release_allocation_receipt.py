"""#108 bridge: project a verified #53 allocation producer to the Rust #308 receipt."""

import argparse
import json
from pathlib import Path

from run_provenance import verify_release_allocation_receipt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--execution-id", required=True)
    parser.add_argument("--case-id", required=True)
    parser.add_argument("--role", required=True, choices=("candidate", "validation", "oracle"))
    parser.add_argument("--search-root", action="append", type=Path, default=[])
    parser.add_argument("--release-specs", nargs=2, required=True, metavar=("KEY", "PATH"))
    parser.add_argument("--species-table", nargs=2, required=True, metavar=("KEY", "PATH"))
    parser.add_argument("--allocation", nargs=2, required=True, metavar=("KEY", "PATH"))
    args = parser.parse_args()
    artifacts = {label: (path, key, direction) for label, (key, path), direction in (
        ("release_specs", args.release_specs, "inputs"),
        ("species_table", args.species_table, "inputs"),
        ("allocation", args.allocation, "outputs"),
    )}
    try:
        result = verify_release_allocation_receipt(
            args.manifest, expected_run_id=args.run_id, execution_id=args.execution_id,
            case_id=args.case_id, role=args.role, artifacts=artifacts, search_roots=args.search_root)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise SystemExit(f"release allocation receipt refused: {exc}") from exc
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
