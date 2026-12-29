#!/usr/bin/env python3
"""Audit corpus input equality between case JSON and oracle fixtures.

Checks, for every implemented synthetic case with a case JSON:

- Fortran OUTGRID mirrors the explicit case ``output_grid`` contract.
- Fortran RELEASES mirrors the case ``release`` (position, particle count)
  with forward mass-mode MASS in kg.
- Fortran COMMAND switches mirror ``oracle_command_overrides``.
- The expected SPECIES file (inert 024, depositing 040 for DRY/WET) exists.
- The derived fixtures regenerate byte-identically (via
  generate_fortran_fixtures verification).

With ``--candidate-dir``, additionally checks every present candidate seed
file against its case JSON (particle count, initial mass, Philox key
derivation, non-empty adapter). With ``--oracle-dir --require-oracle``,
requires a decoded ``oracle_summary.json`` per implemented case (except
REPEAT-009, which has no oracle seed control) whose release mass matches
RELEASES.

Exit status is non-zero on any mismatch. Comparison and manifest steps run
this audit first so outputs are never compared from unequal inputs.

Usage:
    python3 scripts/corpus/audit_corpus_inputs.py [--fixtures fixtures/corpus]
    python3 scripts/corpus/audit_corpus_inputs.py --candidate-dir target/corpus/candidate
"""

import argparse
import importlib.util
import json
import math
import struct
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts" / "corpus"))


def load_generator():
    spec = importlib.util.spec_from_file_location(
        "generate_fortran_fixtures",
        REPO / "scripts" / "corpus" / "generate_fortran_fixtures.py",
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


GEN = load_generator()

from corpus_selection import reject_superseded
from decode_oracle_output import verify_release_inventory
from validation_case_schema import ValidationCaseSchemaError, validate_case_document

# Canonical #52 input-equivalence implementation. The fixture-vs-case
# comparison below routes through it so COMMAND/RELEASES/OUTGRID/SPECIES
# semantics live in exactly one place (scripts/corpus/input_equivalence.py)
# instead of a second field-audit implementation.
import input_equivalence as INPUT_EQUIVALENCE

FAILURES: list = []

PHILOX_DERIVATION_WRAPPING_ADD_KEY0_V1 = "wrapping_add_key0_v1"
PHILOX_DERIVATION_REUSE_BASE_IDENTITY_V1 = "reuse_base_identity_v1"
SUPPORTED_PHILOX_DERIVATIONS = {
    PHILOX_DERIVATION_WRAPPING_ADD_KEY0_V1,
    PHILOX_DERIVATION_REUSE_BASE_IDENTITY_V1,
}


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("PASS " if ok else "FAIL ") + name + (f" ({detail})" if detail and not ok else ""))
    if not ok:
        FAILURES.append(name + (f": {detail}" if detail else ""))


def _case_schema_valid(case_id: str, case: dict) -> bool:
    try:
        validate_case_document(case, source=f"{case_id}.json")
    except ValidationCaseSchemaError as exc:
        check(f"{case_id} validation-case-v2 schema", False, str(exc))
        return False
    declared_case_id = case.get("case_id")
    if declared_case_id != case_id:
        check(
            f"{case_id} manifest identity",
            False,
            f"case_id {declared_case_id!r} does not match corpus id {case_id!r}",
        )
        return False
    check(f"{case_id} validation-case-v2 schema", True)
    return True


def audit_fixture_case(case_id: str, case: dict, fort_dir: Path, fixture_case: str, *,
                       verified_report=None, oracle_input_dir=None) -> None:
    if not _case_schema_valid(case_id, case):
        return
    outdir = Path(oracle_input_dir) if oracle_input_dir else fort_dir / fixture_case
    if not outdir.is_dir():
        check(f"{case_id} fortran fixture present", False, f"missing {outdir}")
        return
    # Route the COMMAND/RELEASES/OUTGRID/SPECIES/METEO equivalence through
    # the canonical #52 implementation so field semantics live in one place.
    # The legacy per-artifact checks below are thin translations of the
    # canonical field evidence, not a second audit implementation.
    try:
        report = verified_report if verified_report is not None else (
            INPUT_EQUIVALENCE.build_report(case_id, case, outdir)
            if fixture_case == case_id else INPUT_EQUIVALENCE.evaluate_reference_successor(case_id))
    except Exception as exc:  # fail closed: canonical crash is an audit failure
        check(f"{case_id} fixture equals case JSON", False, f"canonical gate crashed: {exc}")
        return
    by_field = {f["field_id"]: f for f in report.get("fields", [])}
    verdict = report.get("verdict")

    def field_detail(*field_ids):
        problems = [
            f"{fid}={by_field.get(fid, {}).get('status')}: {by_field.get(fid, {}).get('detail')}"
            for fid in field_ids
            if by_field.get(fid, {}).get("status") != "equivalent"
        ]
        return "; ".join(problems)

    fixture_ok = verdict == INPUT_EQUIVALENCE.VERDICT_EQUIVALENT
    # NOT_DEMONSTRATED fixtures (e.g. unresolved representation evidence) are
    # never promoted to an input-equality PASS by this audit.
    check(
        f"{case_id} fixture equals case JSON",
        fixture_ok,
        "" if fixture_ok else f"canonical verdict {verdict}: {field_detail(*INPUT_EQUIVALENCE.REQUIRED_FIELD_IDS)}",
    )
    if not fixture_ok:
        # Emit per-field evidence so failures name the offending field.
        for fid in INPUT_EQUIVALENCE.REQUIRED_FIELD_IDS:
            entry = by_field.get(fid)
            if entry is None or entry.get("status") == "equivalent":
                continue
            check(
                f"{case_id} input-equivalence {fid}",
                False,
                f"{entry.get('status')}: {entry.get('detail')}",
            )
        return
    try:
        specnum = GEN.species_number_for_case(case_id, case)
    except SystemExit as exc:
        check(f"{case_id} fixture equals case JSON", False, str(exc))
        return
    species = outdir / "SPECIES" / f"SPECIES_{specnum:03d}"
    check(f"{case_id} SPECIES_{specnum:03d} present", species.is_file())
    if specnum == 40:
        check(
            f"{case_id} SPECIES_040.PROVENANCE.txt present",
            (outdir / "SPECIES" / "SPECIES_040.PROVENANCE.txt").is_file(),
        )
    check(f"{case_id} METEO_ARGS.txt present", (outdir / "METEO_ARGS.txt").is_file())
    check(f"{case_id} INPUT_DERIVATION.json present", (outdir / "INPUT_DERIVATION.json").is_file())


def _as_u32_list(value, length: int):
    if not isinstance(value, list) or len(value) != length:
        return None
    out = []
    for item in value:
        if not isinstance(item, int) or item < 0 or item >= 2**32:
            return None
        out.append(item)
    return out


def candidate_philox_identity(case_id: str, case: dict):
    """Canonical v2 Philox identity reader (no silent fallback, no v1).

    Returns (base_key, base_counter, count, deterministic, derivation, error).
    derivation is one of the versioned executable contract values.
    Unknown or missing derivations fail closed.
    """
    if case.get("schema_version") != 2 or "version" in case:
        return None, None, None, False, None, (
            f"case {case_id}: unsupported schema version; only schema_version 2 "
            "is accepted (v1 is frozen, see MIGRATION_NOTES.md)"
        )
    stochastic = case.get("stochastic")
    if not isinstance(stochastic, dict):
        return None, None, None, False, None, (
            f"case {case_id}: stochastic must be an object"
        )
    for field in ("candidate_philox", "oracle_seed"):
        if field not in stochastic:
            return None, None, None, False, None, (
                f"case {case_id}: stochastic.{field} is required explicitly; "
                "use null when that model has no stochastic identity"
            )
    cand = stochastic["candidate_philox"]
    if cand is None:
        physics = case.get("physics_switches")
        if not isinstance(physics, dict) or not isinstance(physics.get("turbulence"), bool):
            return None, None, None, False, None, (
                f"case {case_id}: physics_switches.turbulence must be an explicit boolean"
            )
        if physics["turbulence"]:
            return None, None, None, False, None, (
                f"case {case_id}: turbulence requires stochastic.candidate_philox; "
                "no default key substituted"
            )
        return None, None, 1, True, None, None
    base_key = _as_u32_list(cand.get("base_key"), 2)
    base_counter = _as_u32_list(cand.get("base_counter"), 4)
    count = cand.get("count")
    derivation = cand.get("derivation")
    if base_key is None:
        return None, None, None, False, None, (
            f"case {case_id}: stochastic.candidate_philox.base_key malformed"
        )
    if base_counter is None:
        return None, None, None, False, None, (
            f"case {case_id}: stochastic.candidate_philox.base_counter malformed"
        )
    if not isinstance(count, int) or isinstance(count, bool) or count <= 0:
        return None, None, None, False, None, (
            f"case {case_id}: stochastic.candidate_philox.count must be > 0"
        )
    if derivation not in SUPPORTED_PHILOX_DERIVATIONS:
        return None, None, None, False, None, (
            f"case {case_id}: unsupported stochastic.candidate_philox.derivation "
            f"{derivation!r}; supported={sorted(SUPPORTED_PHILOX_DERIVATIONS)}"
        )
    if "identical_repeats" in cand:
        return None, None, None, False, None, (
            f"case {case_id}: legacy stochastic.candidate_philox.identical_repeats "
            "is forbidden; encode semantics in derivation"
        )
    return base_key, base_counter, count, False, derivation, None


def expected_philox_for_seed(case_id: str, base_key, base_counter, seed_index: int,
                             derivation: str):
    """Derive one key/counter exactly from the declared versioned policy."""
    if derivation == PHILOX_DERIVATION_REUSE_BASE_IDENTITY_V1:
        return list(base_key), list(base_counter)
    if derivation == PHILOX_DERIVATION_WRAPPING_ADD_KEY0_V1:
        return [(base_key[0] + seed_index) % 2**32, base_key[1]], list(base_counter)
    raise ValueError(
        f"case {case_id}: unsupported Philox derivation {derivation!r}"
    )


def audit_candidate_case(case_id: str, case: dict, case_dir: Path) -> None:
    if not _case_schema_valid(case_id, case):
        return
    seeds = sorted(case_dir.glob("seed_*.json"))
    release = case["release"]
    expected_count = int(release["particle_count"])
    expected_mass = GEN.case_total_mass_kg(case_id, case)
    base_key, base_counter, ensemble_count, deterministic, derivation, identity_error = (
        candidate_philox_identity(case_id, case)
    )
    if identity_error is not None:
        check(f"{case_id} Philox identity declared", False, identity_error)
    else:
        check(f"{case_id} Philox identity declared", True)
    if identity_error is None:
        expected_seed_files = 1 if deterministic else ensemble_count
        check(
            f"{case_id} candidate artifact count matches manifest",
            len(seeds) == expected_seed_files,
            f"found {len(seeds)}, expected {expected_seed_files}",
        )
    else:
        check(f"{case_id} seed files present", len(seeds) >= 1, "no seed_*.json")

    seen_indices = set()
    seen_identities = set()
    for path in seeds:
        seed = json.loads(path.read_text(encoding="utf-8"))
        stem = f"{case_id}/{path.name}"
        check(f"{stem} case identity", seed.get("case_id") == case_id,
              f"{seed.get('case_id')} vs {case_id}")
        check(f"{stem} particle_count", seed.get("particle_count") == expected_count,
              f"{seed.get('particle_count')} vs {expected_count}")
        initial = seed.get("metrics", {}).get("initial_mass_kg")
        check(f"{stem} initial mass", initial is not None and math.isclose(initial, expected_mass, rel_tol=1e-12),
              f"{initial} vs {expected_mass}")
        check(f"{stem} adapter recorded", bool(seed.get("adapter")))
        if deterministic:
            pass
        elif identity_error is not None:
            check(f"{stem} Philox derivation", False, identity_error)
        else:
            idx = seed.get("seed_index")
            if not isinstance(idx, int) or isinstance(idx, bool) or idx < 0 or idx >= ensemble_count:
                check(f"{stem} seed_index in declared ensemble", False,
                      f"seed_index {seed.get('seed_index')} outside [0, {ensemble_count})")
            elif idx in seen_indices:
                check(f"{stem} seed_index unique", False, f"duplicate seed_index {idx}")
            else:
                seen_indices.add(idx)
                expected_key, expected_counter = expected_philox_for_seed(
                    case_id, base_key, base_counter, idx, derivation
                )
                check(f"{stem} Philox derivation", seed.get("philox_key") == expected_key,
                      f"{seed.get('philox_key')} vs {expected_key}")
                check(f"{stem} Philox counter", seed.get("philox_counter") == expected_counter,
                      f"{seed.get('philox_counter')} vs {expected_counter}")
                identity = (
                    tuple(seed.get("philox_key") or ()),
                    tuple(seed.get("philox_counter") or ()),
                )
                seen_identities.add(identity)

    if identity_error is None and not deterministic:
        check(
            f"{case_id} seed indices cover declared ensemble",
            seen_indices == set(range(ensemble_count)),
            f"found {sorted(seen_indices)}, expected {list(range(ensemble_count))}",
        )
        if derivation == PHILOX_DERIVATION_REUSE_BASE_IDENTITY_V1:
            check(
                f"{case_id} reuse derivation shares one Philox identity",
                len(seen_identities) == 1,
                f"found {len(seen_identities)} identities",
            )
        elif derivation == PHILOX_DERIVATION_WRAPPING_ADD_KEY0_V1:
            check(
                f"{case_id} wrapping derivation uses distinct Philox identities",
                len(seen_identities) == ensemble_count,
                f"found {len(seen_identities)}, expected {ensemble_count}",
            )
def audit_oracle_case(case_id: str, fort_dir: Path, oracle_dir: Path, require: bool,
                      fixture_case: str) -> None:
    summary = oracle_dir / case_id / "oracle_summary.json"
    if not summary.is_file():
        check(f"{case_id} oracle summary present", not require,
              "run scripts/run-corpus.sh oracle" if require else "oracle not run yet")
        return
    data = json.loads(summary.read_text(encoding="utf-8"))
    try:
        verify_release_inventory(summary.parent, fort_dir / fixture_case / "RELEASES", data)
    except (KeyError, OSError, TypeError, ValueError, struct.error) as exc:
        check(f"{case_id} oracle summary release mass", False, str(exc))
    else:
        check(f"{case_id} oracle summary release mass", True)
    # Decoder stores reservoirs under first_slice.weighted and last_slice.weighted
    # with keys: airborne, dry_deposited, wet_deposited
    for key in ("raw_files", "header", "first_slice", "last_slice"):
        check(f"{case_id} oracle summary has {key}", key in data)
    for slice_key in ("first_slice", "last_slice"):
        if slice_key in data:
            weighted = data[slice_key].get("weighted", {})
            for res_key in ("airborne", "dry_deposited", "wet_deposited"):
                check(f"{case_id} oracle {slice_key}.weighted has {res_key}", res_key in weighted)


def audit_reference_successor(root, case_id):
    """Audit the original-only successor with the exact historical fixture."""
    sys.path.insert(0, str(root / "scripts"))
    from oracle_reference import release_pin
    from write_oracle_run_manifest import ETEX_CASE, require_successor_case
    selection = release_pin(root=root)
    fixtures = root / "fixtures/corpus"
    index = json.loads((fixtures / "corpus.json").read_bytes())
    registered = [entry for entry in index["reference_successors"] if entry["id"] == case_id]
    if len(registered) != 1:
        if index.get("version") == 2:
            reject_superseded(index, case_id)
        raise ValueError(f"{case_id}: no unique registered successor")
    predecessor = registered[0]["predecessor"]
    require_successor_case(root, case_id, predecessor, selection)
    case = json.loads((fixtures / "cases" / f"{case_id}.json").read_bytes())
    validate_case_document(case, source=case_id)
    GEN._required_execution_profile(case_id, case)
    # The generator, whose bytes the M1 registration binds, knows seed contract version 1 only.
    # require_successor_case above already bound the exact version 2 strategy of the ETEX case.
    if predecessor != ETEX_CASE:
        GEN._validate_stochastic_contract(case_id, case, case["physics_switches"])
    historical = json.loads((fixtures / "cases" / f"{predecessor}.json").read_bytes())
    report = INPUT_EQUIVALENCE.build_report(predecessor, historical, root / registered[0]["fixture"])
    if report["verdict"] not in (INPUT_EQUIVALENCE.VERDICT_EQUIVALENT,
                                INPUT_EQUIVALENCE.VERDICT_NOT_DEMONSTRATED):
        raise ValueError(f"{case_id}: historical physical inputs have mismatches")
    return {"case": case_id, "predecessor": predecessor,
            "state": "ORIGINAL_INPUTS_PRESERVED",
            "paired_input_equivalence": report["verdict"],
            "unresolved_fields": [field["field_id"] for field in report["fields"]
                                  if field["status"] != "equivalent"]}



def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixtures", default=str(REPO / "fixtures" / "corpus"))
    parser.add_argument("--candidate-dir", default=None)
    parser.add_argument("--oracle-dir", default=None)
    parser.add_argument("--require-oracle", action="store_true")
    parser.add_argument(
        "--case",
        dest="case_id",
        help="Audit only this canonical case id (focused agent/review runs).",
    )
    parser.add_argument("--reference-successor", help="Audit registered original-only successor")
    parser.add_argument("--run-manifest", help="Explicit verified #53 producer manifest for one case.")
    parser.add_argument("--selection", help="Expected run/execution IDs and exact input label/key maps.")
    parser.add_argument("--oracle-input-dir", help="Exact oracle input files for the verified case.")
    parser.add_argument("--equivalence-output", help="Write the bound #52 report for the verified case.")
    parser.add_argument("--search-root", action="append", default=[], help="Root for #53 artifact resolution.")
    args = parser.parse_args()
    verified = [args.run_manifest, args.selection, args.oracle_input_dir, args.equivalence_output]
    if any(verified) and (not all(verified) or not args.case_id or args.reference_successor):
        parser.error("verified audit requires --case, --run-manifest, --selection, --oracle-input-dir and --equivalence-output")
    if args.reference_successor:
        if args.case_id or args.candidate_dir or args.oracle_dir or args.require_oracle:
            parser.error("--reference-successor is an original-only audit")
        print(json.dumps(audit_reference_successor(REPO, args.reference_successor), sort_keys=True))
        return

    fixtures = Path(args.fixtures)
    corpus_index = json.loads((fixtures / "corpus.json").read_text(encoding="utf-8"))
    if fixtures.resolve() == REPO / "fixtures/corpus":
        try:
            reject_superseded(corpus_index, args.case_id)
        except ValueError as exc:
            parser.error(str(exc))
    fort_dir = fixtures / "fortran"
    cases = {c["id"]: c for c in corpus_index["cases"]}
    # A registered successor is audited only when named explicitly. Its Fortran
    # fixture is the unchanged predecessor fixture.
    fixture_case_of = {case_id: case_id for case_id in cases}
    for successor in corpus_index.get("reference_successors", []):
        if successor["id"] == args.case_id:
            fixture_case_of[args.case_id] = successor["predecessor"]
            cases[args.case_id] = cases[successor["predecessor"]]
    if args.case_id:
        if args.case_id not in cases:
            raise SystemExit(f"unknown corpus case: {args.case_id}")
        cases = {args.case_id: cases[args.case_id]}

    verified_checked = False
    for case_id, entry in cases.items():
        if entry["status"] != "implemented" or case_id == "ETEX-MINI-013":
            continue
        case_path = fixtures / "cases" / f"{case_id}.json"
        if not case_path.is_file():
            if case_id == "RESTART-010":
                continue
            check(f"{case_id} case JSON present", False, f"missing {case_path}")
            continue
        case = json.loads(case_path.read_text(encoding="utf-8"))
        if case_id not in ("RESTART-010", "REPEAT-009"):
            # RESTART-010 is oracle-only documentation; REPEAT-009 reuses the
            # neutral case on the candidate with no oracle counterpart (no
            # oracle seed control exists).
            report = None
            if args.run_manifest:
                try:
                    selection = json.loads(Path(args.selection).read_text(encoding="utf-8"))
                    report = INPUT_EQUIVALENCE.evaluate_verified_case_file(
                        case_path, args.oracle_input_dir, args.run_manifest, selection,
                        search_roots=args.search_root)
                    INPUT_EQUIVALENCE.write_report(report, args.equivalence_output)
                    verified_checked = True
                except (OSError, ValueError) as exc:
                    check(f"{case_id} verified input equivalence", False, str(exc))
                    continue
            audit_fixture_case(case_id, case, fort_dir, fixture_case_of[case_id],
                               verified_report=report, oracle_input_dir=args.oracle_input_dir)

    if args.run_manifest and not verified_checked:
        check(f"{args.case_id} verified input equivalence", False, "no verified case report was produced")

    if args.candidate_dir:
        candidate_dir = Path(args.candidate_dir)
        for case_id, entry in cases.items():
            if entry["status"] != "implemented" or case_id in ("ETEX-MINI-013", "RESTART-010"):
                continue
            case_path = fixtures / "cases" / f"{case_id}.json"
            if not case_path.is_file():
                continue
            case = json.loads(case_path.read_text(encoding="utf-8"))
            case_dir = candidate_dir / case_id
            if not case_dir.is_dir():
                check(f"{case_id} candidate output present", False, "no seed files")
                continue
            audit_candidate_case(case_id, case, case_dir)

    if args.oracle_dir or args.require_oracle:
        oracle_dir = Path(args.oracle_dir) if args.oracle_dir else None
        if oracle_dir is not None:
            for case_id, entry in cases.items():
                if entry["status"] != "implemented" or case_id in ("ETEX-MINI-013", "RESTART-010", "REPEAT-009"):
                    continue
                audit_oracle_case(case_id, fort_dir, oracle_dir, args.require_oracle,
                                  fixture_case_of[case_id])

    if FAILURES:
        print(f"\n{len(FAILURES)} input-equality check(s) FAILED:")
        for failure in FAILURES:
            print(f"  - {failure}")
        raise SystemExit(1)
    print("\nCorpus input audit: all checks passed.")


if __name__ == "__main__":
    main()
