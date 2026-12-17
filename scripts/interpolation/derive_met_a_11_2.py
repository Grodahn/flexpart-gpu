#!/usr/bin/env python3
"""Derive the #332 (321-A) FLEXPART 11.2 temporal scenario and accumulation contract.

Neither fixture has its own oracle executable: both copy goldens of the
regenerated 11.2 contract-v2 (#71 ``temporal-bilinear`` and
``rain-layer-fields`` cases) into the schema their consumers read. The v1
files are templates for everything that is not an oracle value (tolerances,
analytical interval/reset cases, snapshot inputs), so the v2 successors keep
the consumer schemas unchanged and differ from v1 only where the 11.2
evidence says so.

``derive`` is pure and is re-run by ``check_met_a_11_2.py``; ``main`` writes
new files only and records, in a provenance sidecar, the source receipts and
the exact JSON paths that differ from the v1 template.
"""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts"))

import oracle_routine_probe as probe  # noqa: E402

PROVENANCE_SCHEMA = {"id": "flexpart-gpu.derived-oracle-fixture", "version": 1}
CONTRACT = "fixtures/interpolation/contract-v2.json"
CONTRACT_RECEIPT = "fixtures/interpolation/contract-v2/run_manifest.json"
SCENARIO_V1 = "fixtures/temporal/oracle-temporal-bilinear-scenario.json"
SCENARIO_V2 = "fixtures/temporal/oracle-temporal-bilinear-v2-scenario.json"
ACCUMULATION_V1 = "fixtures/accumulation/contract-v1.json"
ACCUMULATION_V2 = "fixtures/accumulation/contract-v2.json"
RATE_CASE = "rain-layer-fields-bilinear-rates"
require = probe.require


def load(relative: str) -> dict:
    return json.loads((ROOT / relative).read_text(encoding="utf-8"))


def sha256(relative: str) -> str:
    return hashlib.sha256((ROOT / relative).read_bytes()).hexdigest()


def goldens(contract: dict) -> dict:
    require(contract["pinned_flexpart"]["version"] == "11.2", "contract is not the 11.2 contract")
    return {case["id"]: case["golden"] for case in contract["cases"]}


def derive_scenario(contract: dict, template: dict) -> dict:
    """Temporal scenario whose oracle values and dts are the 11.2 #71 temporal goldens."""
    queries = goldens(contract)["temporal-bilinear"]["queries"]
    scenario = copy.deepcopy(template)
    require(len(queries) == len(scenario["queries"]), "temporal query count differs from the template")
    for golden, query in zip(queries, scenario["queries"]):
        require(golden["ITIME"][0] == query["requested_time_epoch_seconds"],
                "temporal query time differs from the template")
        dt1, dt2, inverse_span = golden["DTS"]
        query["oracle_value"] = golden["VALUE"][0]
        query["oracle_dts"] = {"dt1_seconds": dt1, "dt2_seconds": dt2,
                               "inverse_span_per_second": inverse_span}
    return scenario


def derive_accumulation(contract: dict, template: dict) -> dict:
    """Accumulation contract whose rate golden is the 11.2 #71 rain-layer golden."""
    rain = goldens(contract)["rain-layer-fields"]["queries"]
    require(len(rain) == 1, "rain-layer-fields must have one query")
    accumulation = copy.deepcopy(template)
    accumulation["oracle_source"]["fixture"] = CONTRACT
    cases = [case for case in accumulation["cases"] if case["id"] == RATE_CASE]
    require(len(cases) == 1, f"template must contain exactly one {RATE_CASE} case")
    sample, golden = cases[0]["sample"], cases[0]["golden"]
    xt, yt, itime = rain[0]["XY_ITIME_KZ"][:3]
    require([xt, yt, itime] == [sample["xt"], sample["yt"], sample["itime_epoch_seconds"]],
            "rain-layer sample point differs from the template")
    golden["large_scale_precipitation_mm_per_hour"] = rain[0]["LSP"][0]
    golden["convective_precipitation_mm_per_hour"] = rain[0]["CP"][0]
    return accumulation


def differences(old, new, path: str = "") -> list[str]:
    """JSON-pointer paths whose values differ between two documents."""
    if isinstance(old, dict) and isinstance(new, dict) and old.keys() == new.keys():
        return [p for key in old for p in differences(old[key], new[key], f"{path}/{key}")]
    if isinstance(old, list) and isinstance(new, list) and len(old) == len(new):
        return [p for index, (a, b) in enumerate(zip(old, new))
                for p in differences(a, b, f"{path}/{index}")]
    return [] if old == new and type(old) is type(new) else [path or "/"]


def derive() -> dict:
    contract = load(CONTRACT)
    return {
        SCENARIO_V2: (SCENARIO_V1, derive_scenario(contract, load(SCENARIO_V1))),
        ACCUMULATION_V2: (ACCUMULATION_V1, derive_accumulation(contract, load(ACCUMULATION_V1))),
    }


def provenance(target: str, template: str, document: dict) -> dict:
    pinned = load(CONTRACT)["pinned_flexpart"]
    require(load(CONTRACT_RECEIPT)["oracle"]["pinned_commit"] == pinned["pinned_commit"],
            "contract and its run manifest name different FLEXPART commits")
    return {
        "schema": PROVENANCE_SCHEMA,
        "fixture": target,
        "reference": {"flexpart": pinned["version"], "pinned_commit": pinned["pinned_commit"]},
        "derived_from": {
            "fixture": CONTRACT, "fixture_sha256": sha256(CONTRACT),
            "run_manifest": CONTRACT_RECEIPT, "run_manifest_sha256": sha256(CONTRACT_RECEIPT),
        },
        "template": {"fixture": template, "sha256": sha256(template)},
        "producer": "scripts/interpolation/derive_met_a_11_2.py",
        "differences_from_template": differences(load(template), document),
        "fixture_sha256": None,
    }


def serialise(document: dict) -> bytes:
    return (json.dumps(document, indent=2) + "\n").encode("utf-8")


def main() -> int:
    for target, (template, document) in derive().items():
        path = ROOT / target
        sidecar = path.with_name(path.name.replace(".json", ".provenance.json"))
        require(not path.exists() and not sidecar.exists(), f"refusing to overwrite {target}")
        path.write_bytes(serialise(document))
        record = provenance(target, template, document)
        record["fixture_sha256"] = sha256(target)
        sidecar.write_bytes(serialise(record))
        print(f"derived {target}: differs from {template} at {record['differences_from_template']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
