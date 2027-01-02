#!/usr/bin/env python3
"""Audit required #112 production-driver coverage and content-bound evidence.

The caller states the scenario scope and the configuration. The report never decides
whether it is complete.
"""
import argparse
import hashlib
import itertools
import json
import math
from pathlib import Path
import subprocess

import meteorology_identity


# (backward, varying wind, active particles, failed (component, stage)) of the complete product.
EXHAUSTIVE_SCENARIOS = frozenset(itertools.product(
    (False, True), (False, True), (1, 3, 130), (None, (0, 0), (1, 1), (2, 1))))
# Regular scope: each success per direction and count, each failure per direction across
# workgroups, and each pair of values of two dimensions. The backward driver does not read the
# configuration, so its scenarios are required in the normal configuration only.
REGULAR_SCENARIOS = frozenset({
    (False, True, 1, None), (False, False, 3, None), (False, True, 130, None),
    (True, False, 1, None), (True, True, 3, None), (True, False, 130, None),
    (False, True, 130, (0, 0)), (False, False, 130, (1, 1)), (False, True, 130, (2, 1)),
    (True, False, 130, (0, 0)), (True, True, 130, (1, 1)), (True, False, 130, (2, 1)),
    (False, False, 1, (0, 0)), (False, True, 3, (1, 1)), (False, False, 1, (2, 1)),
    (True, True, 3, (0, 0)), (True, False, 1, (1, 1)), (True, True, 3, (2, 1)),
})
GATE_REFUSAL = 1  # The gate of the turbulence raises this bit in the last word when it refuses a step (#757).
LEDGER_REFUSAL = 2  # The forward mass ledger raises this bit in the last word when it refuses a step (#511).


def audit_status(words, capacity, active_count, successful, ledger_refused=False):
    """Reject incomplete/invalid lane ABI and inactive-tail writes in retained status."""
    assert len(words) == 6 * (capacity + 1) + 1
    assert type(words[-1]) is int and words[-1] == (LEDGER_REFUSAL if ledger_refused else 0)
    for stage in range(6):
        region = words[stage * (capacity + 1):(stage + 1) * (capacity + 1)]
        fatal, lanes = region[0], region[1:]
        assert type(fatal) is int and fatal in (0, 1)
        assert all(type(reason) is int and reason in (0, 2, 3, 4, 5, 6, 7, 8, 9) for reason in lanes)
        assert all(reason == 0 for reason in lanes[active_count:])
        assert bool(fatal) == any(reason >= 3 for reason in lanes)
        if successful:
            assert fatal == 0 and lanes[:active_count] == [2] * active_count


def audit(root=Path("target/ci-gate/resident-advection-production"), exhaustive=False, validation="0", compaction="0"):
    """Require exactly the scenarios of the scope that the caller expects."""
    report = json.loads((root / "report.json").read_text(encoding="utf-8"))
    assert report["schema"] == "flexpart-gpu.resident-advection-production.v1"
    assert report["status"] == "passed"
    assert report["scenario_scope"] == ("exhaustive" if exhaustive else "regular")
    assert (report["validation_configuration"], report["compaction_configuration"]) == (validation, compaction)
    revision = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    assert report["candidate_revision"] == revision
    assert report["scientific_verdict"] == "NO_FULL_FLEXPART_PARITY_CLAIM"
    shaders = {"advection_predictor_query", "advection_corrector", "mean_wind_height", "advection_step_guard", "advection_step_commit",
               "pass_completion", "transport_particle_query", "shared_height_wind_qualification", "shared_height_wind_sample"}
    assert set(report["shader_sha256"]) == shaders
    for shader, digest in report["shader_sha256"].items():
        assert hashlib.sha256(Path(f"src/shaders/{shader}.wgsl").read_bytes()).hexdigest() == digest
    normal = (validation, compaction) == ("0", "0")
    expected = EXHAUSTIVE_SCENARIOS if exhaustive else {s for s in REGULAR_SCENARIOS if normal or not s[0]}
    observed = set()
    for row in report["rows"]:
        failure = tuple(row["failure"]) if row["failure"] is not None else None
        identity = (row["backward"], row["varying"], row["active_count"], failure)
        assert identity not in observed
        observed.add(identity)
        assert row["capacity"] == 130 and row["owning_submissions"] == 1 and row["query_roundtrip"] is False
        assert row["adapter"]["adapter_class"] in ("hardware_gpu", "software_wgsl")
        assert row["adapter"]["name"] and row["adapter"]["backend"]
        input_bytes = (root / row["input_file"]).read_bytes()
        assert hashlib.sha256(input_bytes).hexdigest() == row["input_sha256"]
        inputs = json.loads(input_bytes)
        assert row["source_identity_scheme"] == meteorology_identity.CURRENT
        assert [meteorology_identity.snapshot_sha256(s) for s in inputs["snapshot_json"]] == row["source_snapshot_sha256"]
        assert len(inputs["runtimes"]) == len(inputs["native_motion_json"]) == 2
        audit_status(row["status"], 130, row["active_count"], failure is None,
                     ledger_refused=failure is not None and not row["backward"])
        assert len(row["sampled_values"]) == 6 * 130 and len(row["queries"]) == 2 * 130
        assert [m["field_id"] for m in row["metadata"]] == ["wind_u", "wind_v", "vertical_velocity"] * 2
        assert all(m["active_count"] == row["active_count"] and m["geometry_identity"] and m["geometry_provenance"] for m in row["metadata"])
        assert all(m['shared_height']['preparation'] == 'shared_height_uvw_190'
                   and len(m['shared_height']['corrected_w']) == 2 for m in row['metadata'])
        for stage in range(6):
            for lane in range(row["active_count"]):
                if row["status"][stage * 131 + 1 + lane] == 2:
                    value = row["sampled_values"][stage * 130 + lane]
                    assert type(value) in (int, float) and math.isfinite(value)
        if failure is None:
            assert row["metadata"][0]["time"] != row["metadata"][3]["time"]
            for lane in range(row["active_count"]):
                current, predicted = row["queries"][lane], row["queries"][130 + lane]
                assert current["cell_x"] != predicted["cell_x"] or current["fraction_x"] != predicted["fraction_x"]
        else:
            component, stage = failure
            region = (stage * 3 + component) * 131
            assert row["status"][region] == 1
            # A failed backward step changes nothing. A failed forward run keeps no live particle (#511).
            assert row["atomic_preservation"] is row["backward"]
            assert row["live_particles_after_failure"] == (row["active_count"] if row["backward"] else 0)
            assert row["status"][region + 1] >= 3
            assert row["mixed_lane_failure"] == (row["active_count"] > 1)
            if row["active_count"] > 1:
                assert row["status"][region + 2:region + 1 + row["active_count"]] == [2] * (row["active_count"] - 1)
    assert observed == expected
    supplemental = json.loads((root / "interior-deferred-boundary.json").read_text(encoding="utf-8"))
    assert supplemental["candidate_revision"] == revision
    variants = {r["variant"]: r for r in supplemental["rows"]}
    assert set(variants) == {"interior", "deferred-fatal", "changing-top"}
    for row in variants.values():
        assert row["adapter"]["adapter_class"] in ("hardware_gpu", "software_wgsl")
        assert hashlib.sha256((root / row["input_file"]).read_bytes()).hexdigest() == row["input_sha256"]
    interior = variants["interior"]
    assert interior["metadata"][0]["time"]["instantaneous"]["epoch_seconds"] == 1704067201
    assert interior["metadata"][3]["time"]["instantaneous"]["epoch_seconds"] == 1704067202
    audit_status(interior["status"], 3, 1, True)
    failed = variants["deferred-fatal"]
    # The gate of the turbulence reads the prepared vector before the transport and refuses the step (#757).
    # It clears the active flags, so no lane has a reason. The transport still rejects every component when
    # any source preparation fails (#190), also finite peers and the predictor.
    assert failed["status"] == [1, 0, 0, 0] * 6 + [GATE_REFUSAL | LEDGER_REFUSAL]
    assert all(m["shared_height"]["preparation"] == "shared_height_uvw_190"
               and len(m["shared_height"]["corrected_w"]) == 2 for m in failed["metadata"])
    assert variants["deferred-fatal"]["live_particles_after_failure"] == 0
    assert variants["changing-top"]["rejected"] is False
    audit_status(variants["changing-top"]["status"], 3, 1, True)
    print(f"RESIDENT-ADVECTION-112 evidence audit passed: {len(expected)} required real-driver cases")


def main():
    """Audit the evidence of one test run; every deviation is a nonzero exit."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exhaustive", action="store_true",
                        help="require the complete product of FLEXPART_GPU_EXHAUSTIVE_TESTS=1")
    parser.add_argument("--validation", choices=("0", "1"), default="0")
    parser.add_argument("--compaction", choices=("0", "1"), default="0")
    args = parser.parse_args()
    audit(exhaustive=args.exhaustive, validation=args.validation, compaction=args.compaction)


if __name__ == "__main__":
    main()
