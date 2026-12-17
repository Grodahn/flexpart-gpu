#!/usr/bin/env python3
"""Fail-closed integrity check of the #332 (321-A) FLEXPART 11.2 references.

Checks, without Docker or a FLEXPART checkout:

- every frozen probe directory is complete, bound to the 11.2 pin and the
  qualified #318 objects, and unchanged since its #53 manifest;
- decoded fixtures equal the raw routine outputs they were packed from;
- the derived v2 temporal scenario and accumulation contract are exactly
  what ``derive_met_a_11_2.py`` derives from the regenerated contract, their
  sidecars name the hashed sources, and they differ from the v1 templates only
  at the recorded paths;
- the omega decision equals the executed 11.2 dispatch observations;
- the historical 11.1 artifacts are byte-identical to the #319 scan base.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "scripts" / "interpolation"))

import derive_met_a_11_2 as derive  # noqa: E402
import oracle_routine_probe as probe  # noqa: E402
from prepare_interpolation_fixtures import parse_output  # noqa: E402
from prepare_w_production_oracle import parse_oracle_output  # noqa: E402

INTERP = ROOT / "fixtures/interpolation"
CONTRACT = INTERP / "contract-v2.json"
CONTRACT_PROVENANCE = INTERP / "contract-v2.provenance.json"
W_REPORT = INTERP / "w-production-oracle-v2.json"
OMEGA = ROOT / "fixtures/meteorology/era5-etex-native-omega-v2.decision.json"
FAMILY_DIRS = (
    INTERP / "contract-v2", INTERP / "contract-v2/vertical-column",
    INTERP / "w-production-oracle-v2", ROOT / "fixtures/meteorology/era5-etex-native-omega-v2",
)
HISTORICAL = (
    "fixtures/interpolation/contract-v1.json", "fixtures/interpolation/contract-v1.provenance.json",
    "fixtures/temporal/oracle-temporal-bilinear-scenario.json",
    "fixtures/accumulation/contract-v1.json", "fixtures/interpolation/w-production-oracle-v1.json",
    "fixtures/meteorology/era5-etex-native-omega-v1.decision.json",
)
require = probe.require


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_contract(contract: dict, provenance: dict, raw: Path) -> None:
    """Goldens and inputs are the raw oracle outputs and inputs of each case."""
    require(contract["pinned_flexpart"]["version"] == "11.2", "contract-v2 is not an 11.2 contract")
    require(provenance["pinned_commit"] == contract["pinned_flexpart"]["pinned_commit"],
            "contract and provenance name different commits")
    require(provenance["fixture_artifact"]["path"] == "fixtures/interpolation/contract-v2.json",
            "provenance names another fixture")
    packer = ROOT / provenance["generator_source"]["path"]
    require(hashlib.sha256(packer.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
            == provenance["generator_source"]["sha256"],
            "contract-v2 was packed by another generator than the committed, hash-bound one")
    for case in contract["cases"]:
        name = case["id"]
        output = raw / "oracle-output" / f"{name}.out"
        require(provenance["cases"][name] == sha256(output), f"{name}: raw output hash differs")
        require(parse_output(output.read_text(encoding="utf-8")) == case["golden"],
                f"{name}: golden differs from the raw oracle output")
        require((raw / "oracle-input" / f"{name}.txt").read_text(encoding="utf-8").splitlines()
                == case["input"], f"{name}: input differs from the executed input")
    vertical = raw / "vertical-column"
    require(sha256(vertical / "routine-oracle-output.txt")
            == provenance["interface_vertical_source"]["oracle_output_sha256"],
            "#30 synthetic routine output is not the one the contract used")
    require(sha256(vertical / "real-routine-oracle-output.txt")
            == provenance["real_vertical_source"]["oracle_output_sha256"],
            "#30 real-column routine output is not the one the contract used")


def check_derived(derived: dict) -> None:
    """Committed derived fixtures and sidecars equal a fresh derivation from contract-v2.

    ``derived`` maps each target to its (template, document) pair; tests pass
    a tampered document to prove the comparison fails closed.
    """
    for target, (template, document) in derived.items():
        path = ROOT / target
        require(load(path) == document, f"{target} differs from its derivation")
        sidecar = load(path.with_name(path.name.replace(".json", ".provenance.json")))
        expected = derive.provenance(target, template, document)
        expected["fixture_sha256"] = sha256(path)
        require(sidecar == expected, f"{target}: provenance sidecar is stale")


def check_w(report: dict, raw: Path) -> None:
    require(report["provenance"]["oracle"]["version"] == "11.2", "W report is not an 11.2 report")
    require(report["provenance"]["build"]["oracle_output_sha256"] == sha256(raw / "oracle-output.txt"),
            "W report was packed from another output")
    packer = ROOT / "scripts/interpolation/prepare_w_production_oracle.py"
    require(hashlib.sha256(packer.read_bytes().replace(b"\r\n", b"\n")).hexdigest()
            == report["provenance"]["build"]["packer_sha256"],
            "W report was packed by another packer than the committed, hash-bound one")
    parsed = parse_oracle_output(raw / "oracle-output.txt")
    for key, value in parsed.items():
        require(report["synthetic_case"][key] == value, f"W report field {key} differs from the raw output")


def check_omega(decision: dict, raw: Path) -> None:
    lines = (raw / "dispatch-output.txt").read_text(encoding="utf-8").splitlines()
    require(lines[0] == "FLEXPART_GRIB2_PARAM_DISPATCH_V1", "bad dispatch output")
    executed = {}
    for line in lines[2:]:
        label, *numbers = line.split()
        executed[label] = {"keys": [int(v) for v in numbers[:5]], "is6": int(numbers[5])}
    require(decision["executed_dispatch"]["observations"] == executed,
            "decision differs from the executed dispatch")
    native = decision["native_source"]
    era5 = executed["era5_native_omega"]
    require(era5["keys"][:3] == native["discipline_category_number"]
            and era5["keys"][4] == native["param_id"], "dispatch did not probe the ERA5 keys")
    require(era5["is6"] == -1 and decision["status"] == "REQUIRES_PREPROCESSING",
            "11.2 dispatch and decision status disagree")
    require(decision["reference_crosswalk"]["flexpart"]["version"] == "11.2", "decision is not 11.2")


def check_historical(base_commit: str) -> None:
    for path in HISTORICAL:
        base = subprocess.run(["git", "-C", str(ROOT), "rev-parse", f"{base_commit}:{path}"],
                              check=True, capture_output=True, text=True).stdout.strip()
        current = subprocess.run(["git", "-C", str(ROOT), "hash-object", path],
                                 check=True, capture_output=True, text=True).stdout.strip()
        require(base == current, f"historical artifact changed: {path}")


def check_all() -> None:
    for directory in FAMILY_DIRS:
        probe.verify_family(directory)
    contract = load(CONTRACT)
    check_contract(contract, load(CONTRACT_PROVENANCE), INTERP / "contract-v2")
    check_derived(derive.derive())
    check_w(load(W_REPORT), INTERP / "w-production-oracle-v2")
    check_omega(load(OMEGA), ROOT / "fixtures/meteorology/era5-etex-native-omega-v2")
    check_historical(load(ROOT / "docs/reference-inventory-v1.json")["scan"]["base_commit"])


def main() -> int:
    try:
        check_all()
    except (probe.ProbeError, ValueError, KeyError, OSError, subprocess.CalledProcessError) as exc:
        print(f"321-A 11.2 reference check failed: {exc}", file=sys.stderr)
        return 1
    print("321-A 11.2 references: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
