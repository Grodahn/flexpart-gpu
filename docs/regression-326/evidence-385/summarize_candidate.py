"""Check the declared candidate realizations of the CORPUS-STOCH package (#385).

Reads corpus-run output and applies only existing declarations: the case JSON
(Philox identities, count, mixing height, physics switches) and
fixtures/corpus/thresholds.json. It never reads an original FLEXPART output, so
it cannot produce an agreement or parity statement.
"""
import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
CASES = ("WIND-UNI-002", "WIND-SHEAR-003", "PBL-STABLE-004", "PBL-NEUTRAL-005",
         "PBL-UNSTABLE-006", "DRY-007", "WET-008", "REPEAT-009")


def main():
    candidate, output = Path(sys.argv[1]), Path(sys.argv[2])
    limits = {key: entry["value"] for key, entry in json.loads(
        (ROOT / "fixtures/corpus/thresholds.json").read_text(encoding="utf-8"))["thresholds"].items()}
    report = {"schema": "flexpart-gpu.corpus-stoch-candidate-summary.v1", "issue": 385,
              "claim": "candidate-only checks; no comparison with an original", "cases": {}}
    adapters, revisions, failures = set(), set(), []
    for name in CASES:
        case = json.loads((ROOT / f"fixtures/corpus/cases/{name}.json").read_text(encoding="utf-8"))
        philox = case["stochastic"]["candidate_philox"]
        files = sorted((candidate / name).glob("seed_*.json"))
        seeds = [json.loads(path.read_text(encoding="utf-8")) for path in files]
        step = 1 if philox["derivation"] == "wrapping_add_key0_v1" else 0
        keys = [[(philox["base_key"][0] + step * index) % 2**32, philox["base_key"][1]]
                for index in range(philox["count"])]
        states = {hashlib.sha256(json.dumps(seed["particles"]).encode()).hexdigest() for seed in seeds}
        deposits = case["physics_switches"]["dry_deposition"] or case["physics_switches"]["wet_deposition"]
        top = case["surface"]["mixing_height_m"] + limits["pbl_confinement_margin_m"]
        metrics = [seed["metrics"] for seed in seeds]
        checks = {
            "declared_member_count": len(seeds) == philox["count"],
            "declared_philox_identities": [seed["philox_key"] for seed in seeds] == keys
            and all(seed["philox_counter"] == philox["base_counter"] for seed in seeds),
            "all_particles_present": all(
                seed["active_particles"] == case["release"]["particle_count"] for seed in seeds),
            "budget_closure": all(
                seed["budget_closure_rel_error"] <= limits["budget_closure_rel"] for seed in seeds),
            "mass_conservation": deposits or all(
                m["mass_conservation_rel_error"] <= limits["mass_conservation_rel"] for m in metrics),
            "pbl_confinement": all(m["z_min_m"] >= 0 and m["z_max_m"] <= top for m in metrics),
            "deposition_switches": all(
                (seed["deposited_dry_kg"] > 0) == case["physics_switches"]["dry_deposition"]
                and (seed["deposited_wet_kg"] > 0) == case["physics_switches"]["wet_deposition"]
                for seed in seeds),
            # REPEAT-009 reuses one identity; every other case declares distinct ones.
            "particle_state_identity": len(states) == (len(seeds) if step else 1),
        }
        failures += [f"{name}: {key}" for key, passed in checks.items() if not passed]
        adapters |= {(seed["adapter"], seed["is_software_adapter"]) for seed in seeds}
        revisions |= {seed["candidate_revision"] for seed in seeds}
        report["cases"][name] = {
            "members": len(seeds), "distinct_particle_states": len(states), "checks": checks,
            "max_budget_closure_rel_error": max(seed["budget_closure_rel_error"] for seed in seeds),
            "z_range_m": [min(m["z_min_m"] for m in metrics), max(m["z_max_m"] for m in metrics)],
            "deposited_dry_kg": [min(s["deposited_dry_kg"] for s in seeds), max(s["deposited_dry_kg"] for s in seeds)],
            "deposited_wet_kg": [min(s["deposited_wet_kg"] for s in seeds), max(s["deposited_wet_kg"] for s in seeds)],
            "outputs_sha256": {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in files}}
    if len(adapters) != 1 or len(revisions) != 1:
        failures.append("mixed adapters or candidate revisions")
    report.update(adapters=sorted(map(list, adapters)), candidate_revisions=sorted(revisions),
                  failures=failures, status="FAIL" if failures else "PASS")
    output.write_bytes((json.dumps(report, indent=2) + "\n").encode())
    print(json.dumps({"status": report["status"], "failures": failures,
                      "members": sum(c["members"] for c in report["cases"].values())}))
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
