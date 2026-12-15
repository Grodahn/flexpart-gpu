"""Fail-closed reporting, provenance and input derivation regressions for #199/#225."""
import copy
import hashlib
import json
import shutil
import struct
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import benchmark_early as bench

V1_MANIFEST = bench.REPO / "fixtures/benchmarks/early-11.1-v1.json"
BINARY_SOURCE = bench.REPO / "src/bin/bench-canonical.rs"
PHASES = dict.fromkeys(bench.PHASES, 0.0)


def candidate_sample(manifest, manifest_hash="abc", count=100000):
    """A structurally complete v2 run record derived from the frozen manifest."""
    scenario = manifest["candidate"]
    columns = scenario["grid"]["nx"] * scenario["grid"]["ny"]
    heights = [0.0, 904.052978515625, 3011.30322265625, 5723.6904296875]
    margin = bench._f32(100.0 * bench._f32(scenario["grid"]["nx"] / 3.0e5))
    motion = {**bench.NATIVE_MOTION, "source_id": "early-11.1-v2:candidate.meteorology.native_omega_pa_s",
              "source_native_motion_sha256": "b" * 64, "conversion": "pinmconv"}
    snapshots = list(bench.EXPECTED_NORMALIZED_SNAPSHOTS)
    members = [{"uv_source": {"snapshot_sha256": snapshot}, "uv_status": "all columns 2",
                "w_status": "all columns 2", "w_source": {"normalization": motion},
                "w_correction_algorithm": "flexpart11_regional_interior_w_slope_v1"}
               for snapshot in snapshots]
    start = 1704067200
    dt = scenario["dt_seconds"]
    return {"schema": bench.RUN_SCHEMA, "series": bench.SERIES,
            "regime": "canonical-production", "calculation_path": "wgsl_device",
            "adapter": {"adapter_class": "hardware_gpu"}, "particles": count,
            "transport_path": copy.deepcopy(bench.TRANSPORT_PATH),
            "physics_operators": {"mode": "DeterministicAdvectionOnly",
                                  "x_displacement_scaling": "StageLocalLatitude",
                                  "executed_operators": ["release", "resident-petterssen",
                                                         "ledger-audit", "ledger-publish"]},
            "measured_steps": scenario["steps"], "dt_seconds": dt, "manifest_sha256": manifest_hash,
            "canonical_identity": {"source_snapshot_sha256": snapshots,
                                   "motion_provenance": [motion, copy.deepcopy(motion)]},
            "shared_height": {"target_status": 2, "selected_column": 0,
                              "device_heights_m_agl": heights, "transport_top_m_agl": heights[-1],
                              "top_margin_m": margin, "target_identity_sha256": "c" * 64,
                              "target_identity": {"identity_sha256": "c" * 64,
                                                  "initial_source": {"snapshot_sha256": snapshots[0]}},
                              "members": members},
            "input_hashes": {"source_column_sha256": scenario["source_snapshot_sha256"],
                             "normalized_snapshot_sha256": snapshots,
                             "native_omega_values_f32le_sha256": hashlib.sha256(
                                 struct.pack("<f", 0.0) * (columns * len(heights))).hexdigest()},
            "configuration": copy.deepcopy(scenario), "run_start_epoch_seconds": start,
            "warmup_steps": 2, "warmup_wall_seconds": 3,
            "measured_start_epoch_seconds": start + 2 * dt,
            "measured_end_epoch_seconds": start + (2 + scenario["steps"]) * dt,
            "invariants": {"active_particles": count, "no_boundary_contact": True, "finite": True,
                           "mass_kg": count, "min_height_m": 100, "max_height_m": 100,
                           "top_m": heights[-1]},
            "steps": [{"wall_seconds": 1, "phases": dict(PHASES)} for _ in range(scenario["steps"])],
            "particle_output_sha256": "def", "particle_output_bytes": 6400000,
            "measured_wall_seconds": 12, "particle_steps_per_second": 100000,
            "scientific_verdict": "NON_COMPARABLE", "speedup": None}


def copy_provenance_tree(manifest, root):
    """Copy every cited file so a test can mutate one source without touching the checkout."""
    paths = {manifest["candidate"]["source_snapshot"]}
    for entry in manifest["provenance"]:
        paths.update(source["path"] for source in entry["sources"])
        if "replaces" in entry:
            paths.add(entry["replaces"]["path"])
        if "path" in entry["oracle"]:
            paths.add(entry["oracle"]["path"])
    for path in paths:
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(bench.REPO / path, target)


class BenchmarkTests(unittest.TestCase):
    def setUp(self):
        self.manifest = json.loads(bench.MANIFEST.read_text())

    def test_historical_v1_records_immutable(self):
        bench.historical_series_intact()
        with tempfile.TemporaryDirectory() as temporary:
            for path in bench.HISTORICAL_BLOBS:
                changed = Path(temporary) / path
                changed.parent.mkdir(parents=True, exist_ok=True)
                changed.write_bytes((bench.REPO / path).read_bytes() + b" ")
            with patch.object(bench, "git_blob", side_effect=lambda path, root: bench.subprocess.check_output(
                    ["git", "hash-object", "--", str(Path(temporary) / path)], text=True).strip()):
                with self.assertRaisesRegex(ValueError, "historical early-11.1-v1 records changed"):
                    bench.historical_series_intact()

    def test_v2_series_identity_pins_manifest_and_binary_source(self):
        bench.series_identity_intact(bench.MANIFEST)
        with tempfile.TemporaryDirectory() as temporary:
            copy_path = Path(temporary) / "early-11.1-v2.json"
            copy_path.write_bytes(bench.MANIFEST.read_bytes())
            with self.assertRaisesRegex(ValueError, "tracked series manifest"):
                bench.series_identity_intact(copy_path)
        for path in bench.SERIES_BLOBS:
            def changed_blob(candidate, root, path=path):
                return "0" * 40 if candidate == path else bench.SERIES_BLOBS[candidate]
            with patch.object(bench, "git_blob", side_effect=changed_blob):
                with self.assertRaisesRegex(ValueError, "use a new versioned series"):
                    bench.series_identity_intact(bench.MANIFEST)

    def test_stale_normalized_inputs_and_unpinned_oracle_citations_rejected(self):
        data = candidate_sample(self.manifest)
        stale = list(reversed(bench.EXPECTED_NORMALIZED_SNAPSHOTS))
        data["canonical_identity"]["source_snapshot_sha256"] = stale
        data["input_hashes"]["normalized_snapshot_sha256"] = stale
        for member, snapshot in zip(data["shared_height"]["members"], stale):
            member["uv_source"]["snapshot_sha256"] = snapshot
        data["shared_height"]["target_identity"]["initial_source"]["snapshot_sha256"] = stale[0]
        with self.assertRaisesRegex(ValueError, "normalized input identities"):
            bench.validate_candidate(data, 100000, "abc", self.manifest)
        changed = copy.deepcopy(self.manifest)
        changed["provenance"][0]["oracle"]["path"] = "fixtures/corpus/cases/ADV-ANA-001.json"
        with self.assertRaisesRegex(ValueError, "not hash-bound"):
            bench.audit_provenance(changed)
        with patch.dict(bench.ORACLE_CITATIONS, {"reference/oracle-meteorology/synthetic-grib-v1.json": "0" * 64}):
            with self.assertRaisesRegex(ValueError, "stale provenance hash"):
                bench.audit_provenance(self.manifest)

    def test_v1_series_cannot_receive_v2_runs(self):
        v1 = json.loads(V1_MANIFEST.read_text())
        with self.assertRaisesRegex(ValueError, "immutable historical"):
            bench.validate_manifest(v1)
        for field, value in [("series", bench.HISTORICAL_SERIES),
                             ("schema", "flexpart-gpu.early-benchmark.v1")]:
            relabelled = copy.deepcopy(self.manifest)
            relabelled[field] = value
            with self.assertRaisesRegex(ValueError, "immutable historical"):
                bench.validate_manifest(relabelled)
        data = candidate_sample(self.manifest)
        bench.validate_candidate(data, 100000, "abc", self.manifest)
        for field, value in [("series", bench.HISTORICAL_SERIES),
                             ("schema", "flexpart-gpu.canonical-benchmark-run.v1")]:
            mixed = copy.deepcopy(data)
            mixed[field] = value
            with self.assertRaisesRegex(ValueError, "another series"):
                bench.validate_candidate(mixed, 100000, "abc", self.manifest)
        with self.assertRaises(ValueError):
            bench.validate_candidate(data, 100000, bench.sha(V1_MANIFEST), self.manifest)
        for location in [bench.REPO / "fixtures/benchmarks/results/v2", bench.REPO / "docs/benchmarks"]:
            with self.assertRaises(ValueError):
                bench.output_directory(location)
        self.assertTrue(str(bench.output_directory(None)).startswith(str(bench.REPO / "target")))

    def test_empty_scaled_unwarmed_and_claiming_campaigns_rejected(self):
        bench.validate_manifest(self.manifest)
        for field, invalid in [("particle_counts", []), ("particle_counts", [1000]),
                               ("repetitions", 0), ("warmup_seconds", 0),
                               ("warmup_seconds", float("nan")), ("scientific_verdict", "COMPARABLE"),
                               ("speedup", 8.0)]:
            changed = copy.deepcopy(self.manifest)
            changed[field] = invalid
            with self.assertRaises(ValueError):
                bench.validate_manifest(changed)
        without = copy.deepcopy(self.manifest)
        without.pop("speedup")
        with self.assertRaises(ValueError):
            bench.validate_manifest(without)

    def test_provenance_audit_records_every_required_input(self):
        audit = bench.audit_provenance(self.manifest)
        self.assertEqual({row["quantity"] for row in audit}, bench.REQUIRED_PROVENANCE)
        by_quantity = {row["quantity"]: row for row in audit}
        self.assertEqual(by_quantity["surface_pressure"]["value"], 101325.0)
        self.assertEqual(by_quantity["surface_pressure"]["oracle_relation"], "same_value")
        self.assertEqual(by_quantity["wind_u_10m"]["unit"], "m/s")
        self.assertEqual(by_quantity["vertical_coordinate"]["oracle_relation"], "different")
        self.assertEqual(by_quantity["horizontal_grid"]["oracle_relation"], "different")
        for row in audit:
            self.assertTrue(row["sources"] and row["consumer"])
            self.assertTrue(all(len(source["sha256"]) == 64 for source in row["sources"]))
        for quantity in bench.REQUIRED_PROVENANCE:
            missing = copy.deepcopy(self.manifest)
            missing["provenance"] = [e for e in missing["provenance"] if e["quantity"] != quantity]
            with self.assertRaisesRegex(ValueError, "exactly once"):
                bench.audit_provenance(missing)
        duplicate = copy.deepcopy(self.manifest)
        duplicate["provenance"].append(copy.deepcopy(duplicate["provenance"][0]))
        with self.assertRaisesRegex(ValueError, "exactly once"):
            bench.audit_provenance(duplicate)

    def test_provenance_rejects_manipulated_values_hashes_and_relations(self):
        def entry(manifest, quantity):
            return next(e for e in manifest["provenance"] if e["quantity"] == quantity)

        mutations = [
            # A value chosen without its source (v1's 100000 Pa) is rejected.
            lambda m: m["candidate"]["meteorology"].update(surface_pressure_pa=100000.0),
            lambda m: entry(m, "surface_pressure").update(value=100000.0),
            lambda m: m["candidate"]["meteorology"].update(wind_u10m_m_s=0.0),
            lambda m: entry(m, "wind_u_10m")["sources"][0].update(sha256="0" * 64),
            lambda m: entry(m, "native_vertical_motion")["sources"][1].update(anchor="PARAM_W = 136"),
            lambda m: entry(m, "vertical_coordinate")["oracle"].update(relation="same_value"),
            lambda m: entry(m, "surface_pressure")["oracle"].update(relation="different"),
            lambda m: entry(m, "transport_top").pop("runtime"),
            lambda m: entry(m, "transport_top").update(consumer=""),
            lambda m: entry(m, "orography")["oracle"].update(relation="equivalent"),
            lambda m: entry(m, "surface_pressure")["replaces"].update(value=101325.0),
            lambda m: entry(m, "species_carrier").update(value="-1"),
            lambda m: m["candidate"].update(source_snapshot_sha256="0" * 64),
        ]
        for index, mutate in enumerate(mutations):
            changed = copy.deepcopy(self.manifest)
            mutate(changed)
            with self.assertRaises((ValueError, KeyError), msg=str(index)):
                bench.validate_manifest(changed)

    def test_provenance_rejects_changed_source_files(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            copy_provenance_tree(self.manifest, root)
            bench.validate_manifest(self.manifest, root)
            profile = root / "reference/oracle-meteorology/synthetic-grib-v1.json"
            profile.write_text(profile.read_text().replace("101325", "100000"))
            with self.assertRaisesRegex(ValueError, "stale"):
                bench.validate_manifest(self.manifest, root)
            copy_provenance_tree(self.manifest, root)
            crlf = root / "scripts/generate_synthetic_grib.py"
            crlf.write_bytes(crlf.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
            bench.validate_manifest(self.manifest, root)

    def test_hardware_identity_and_complete_evidence_required(self):
        data = candidate_sample(self.manifest)
        bench.validate_candidate(data, 100000, "abc", self.manifest)
        for field in list(data):
            changed = copy.deepcopy(data)
            changed.pop(field)
            with self.assertRaises((ValueError, KeyError), msg=field):
                bench.validate_candidate(changed, 100000, "abc", self.manifest)
        for field, value in [("warmup_wall_seconds", 0), ("warmup_steps", 0),
                             ("warmup_steps", self.manifest["candidate"]["max_warmup_steps"] + 1),
                             ("measured_end_epoch_seconds", 1704067800), ("dt_seconds", 1),
                             ("particle_output_bytes", 0), ("configuration", {}),
                             ("calculation_path", "cpu_replacement")]:
            changed = copy.deepcopy(data)
            changed[field] = value
            with self.assertRaises(ValueError, msg=field):
                bench.validate_candidate(changed, 100000, "abc", self.manifest)
        for section, field, value in [("invariants", "mass_kg", 0), ("invariants", "finite", False),
                                       ("invariants", "min_height_m", float("nan")),
                                       ("invariants", "top_m", 100)]:
            changed = copy.deepcopy(data)
            changed[section][field] = value
            with self.assertRaises(ValueError):
                bench.validate_candidate(changed, 100000, "abc", self.manifest)
        for value in [None, {}, {**PHASES, "submit_to_poll_ms": float("nan")},
                      {k: v for k, v in PHASES.items() if k != "post_submit_sync_ms"}]:
            changed = copy.deepcopy(data)
            changed["steps"][0]["phases"] = value
            with self.assertRaises((ValueError, KeyError, TypeError)):
                bench.validate_candidate(changed, 100000, "abc", self.manifest)
        for adapter in ["software_wgsl", None]:
            changed = copy.deepcopy(data)
            changed["adapter"]["adapter_class"] = adapter
            with self.assertRaises(ValueError):
                bench.validate_candidate(changed, 100000, "abc", self.manifest)

    def test_legacy_transport_path_rejected(self):
        data = candidate_sample(self.manifest)
        for field, value in [("bracket_constructor", "CanonicalMeteorologyBracket::new"),
                             ("driver", "ForwardTimeLoopDriver::run_legacy_diagnostic_timestep"),
                             ("legacy_bracket", True), ("legacy_diagnostic_timestep", True),
                             ("cpu_fallback", True)]:
            changed = copy.deepcopy(data)
            changed["transport_path"][field] = value
            with self.assertRaisesRegex(ValueError, "shared-height production path"):
                bench.validate_candidate(changed, 100000, "abc", self.manifest)
        for field, value in [("mode", "Standard"), ("x_displacement_scaling", "FixedRunScale"),
                             ("executed_operators", ["release", "resident-petterssen", "hanna",
                                                     "langevin", "ledger-audit", "ledger-publish"])]:
            changed = copy.deepcopy(data)
            changed["physics_operators"][field] = value
            with self.assertRaisesRegex(ValueError, "operator"):
                bench.validate_candidate(changed, 100000, "abc", self.manifest)
        source = BINARY_SOURCE.read_text(encoding="utf-8").split("#[cfg(test)]")[0]
        for route in bench.FORBIDDEN_BINARY_ROUTES:
            self.assertNotIn(route, source)
        for route in bench.REQUIRED_BINARY_ROUTES:
            self.assertIn(route, source)

    def test_native_w_and_prepared_vector_provenance_required(self):
        data = candidate_sample(self.manifest)

        def motion(d, index=0):
            return d["canonical_identity"]["motion_provenance"][index]

        mutations = [
            lambda d: d["canonical_identity"].update(motion_provenance=[]),
            lambda d: motion(d).update(source_kind="geometric_velocity"),
            lambda d: motion(d).update(source_vertical_staggering="level_center"),
            lambda d: motion(d, 1).update(algorithm_id="hand_filled"),
            lambda d: motion(d).update(source_id="BENCH-EARLY-11.1-v1"),
            lambda d: motion(d).update(source_native_motion_sha256=""),
            lambda d: d["shared_height"]["members"][0]["w_source"].update(normalization={}),
            lambda d: d["input_hashes"].update(native_omega_values_f32le_sha256="0" * 64),
            lambda d: d["input_hashes"].update(source_column_sha256="0" * 64),
            lambda d: d["input_hashes"].update(normalized_snapshot_sha256=["1" * 64, "1" * 64]),
            lambda d: d["shared_height"]["members"][1]["uv_source"].update(snapshot_sha256="9" * 64),
            lambda d: d["shared_height"]["target_identity"]["initial_source"].update(snapshot_sha256="2" * 64),
            lambda d: d["shared_height"].update(target_status=3),
            lambda d: d["shared_height"]["members"][1].update(w_status="pending"),
            lambda d: d["shared_height"].update(top_margin_m=0.0),
            lambda d: d["shared_height"].update(transport_top_m_agl=9000.0),
            lambda d: d["shared_height"].update(device_heights_m_agl=[0.0, 3000.0, 900.0, 5723.6904296875]),
            lambda d: d["shared_height"].update(selected_column=10 ** 9),
            lambda d: d["shared_height"]["target_identity"].update(identity_sha256="d" * 64),
        ]
        for index, mutate in enumerate(mutations):
            changed = copy.deepcopy(data)
            mutate(changed)
            with self.assertRaises((ValueError, KeyError, IndexError), msg=str(index)):
                bench.validate_candidate(changed, 100000, "abc", self.manifest)

    def test_speedup_and_parity_claims_rejected(self):
        data = candidate_sample(self.manifest)
        for mutate in [lambda d: d.update(speedup=8.1), lambda d: d.update(scientific_verdict="PASS"),
                       lambda d: d["invariants"].update(parity=True),
                       lambda d: d["shared_height"].update(gpu_speedup_vs_fortran=3.0),
                       lambda d: d.update(comparable=True)]:
            changed = copy.deepcopy(data)
            mutate(changed)
            with self.assertRaises(ValueError):
                bench.validate_candidate(changed, 100000, "abc", self.manifest)
        bench.reject_claims({"speedup": None, "scientific_verdict": "NON_COMPARABLE",
                             "runs": [{"speedup": None}]})
        # Per-count records use integer keys; the scan must still reach their claims.
        bench.reject_claims({"input_equivalence": {100000: {"verdict": "INPUT_EQUIVALENT"}}})
        with self.assertRaises(ValueError):
            bench.reject_claims({"input_equivalence": {100000: {"speedup": 2.0}}})
        with self.assertRaises(ValueError):
            bench.reject_claims({"runs": [{"result": {"speedup": 2.0}}]})
        rows = bench.aggregate([], [100000])
        self.assertFalse(any("speedup" in row for row in rows))

    def test_missing_hardware_is_blocked_never_pass(self):
        self.assertEqual(bench.hardware_evidence([]), "FAIL")
        blocked = [{"regime": "canonical-production", "state": "FAIL", "hardware_evidence": "BLOCKED"},
                   {"regime": "pinned-11.1-fortran", "state": "PASS"}]
        self.assertEqual(bench.hardware_evidence(blocked), "BLOCKED")
        self.assertEqual(bench.hardware_evidence([{"regime": "canonical-production", "state": "PASS"}]), "PASS")
        with tempfile.TemporaryDirectory() as temporary:
            folder = Path(temporary)
            log = folder / "candidate.log"

            for message in ["Error: performance requires hardware GPU: software_wgsl\n",
                            "Error: no suitable GPU adapter found (try setting WGPU_BACKEND)\n"]:
                def no_adapter(args, log_path, env, message=message):
                    Path(log_path).write_text(message)
                    return {"returncode": 1, "log": str(log_path)}

                with patch.object(bench, "command", side_effect=no_adapter):
                    record = bench.candidate_run(Path("bench"), folder / "scenario.json", "abc",
                                                 self.manifest, 100000, folder, {})
                self.assertEqual((record["state"], record["hardware_evidence"]), ("FAIL", "BLOCKED"))
            self.assertTrue(log.is_file())

    def test_input_equivalence_uses_existing_rules_and_keeps_pair_unclaimed(self):
        case = json.loads((bench.REPO / self.manifest["fortran"]["case"]).read_text())
        tracer = bench.REPO / "fixtures/corpus/fortran/ADV-ANA-001/SPECIES/SPECIES_024"
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            case["release"]["particle_count"] = 100000
            case["release"]["inventory"]["quantity_kg"] = 100000
            normalized = bench.fixtures.validate_and_normalize_case_for_generation(
                case["case_id"], case, case_file="benchmark-test", tracer=tracer, aerosol=None)
            bench.fixtures.write_case_fixtures(normalized, root)
            record = bench.oracle_input_equivalence(case, root / case["case_id"], root / "ie.json")
        self.assertIn(record["case_verdict"], bench.equivalence.VERDICTS)
        pair = bench.benchmark_pair_equivalence({100000: record})
        self.assertEqual(pair["benchmark_pair_verdict"], bench.equivalence.VERDICT_NOT_DEMONSTRATED)
        self.assertEqual(bench.benchmark_pair_equivalence(None)["benchmark_pair_verdict"],
                         bench.equivalence.VERDICT_NOT_DEMONSTRATED)

    def test_cargo_receipt_selects_configured_binary_and_rejects_missing_artifacts(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            binary = root / "custom-target" / "bench-canonical.exe"
            binary.parent.mkdir()
            binary.write_bytes(b"current binary")
            log = root / "build.log"
            artifact = {"reason":"compiler-artifact", "target":{"name":"bench-canonical"},
                        "executable":str(binary)}
            log.write_text(json.dumps(artifact) + "\nFinished release build\n")
            record = {"returncode":0,"log":str(log)}
            self.assertEqual(bench.build_binary(record), binary.resolve())
            for payload in ["", json.dumps({**artifact, "executable":None}),
                            json.dumps({**artifact, "executable":str(root / "missing")})]:
                log.write_text(payload)
                with self.assertRaises(ValueError):
                    bench.build_binary(record)

    def test_manifest_snapshot_survives_external_source_changes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source, frozen = root / "external.json", root / "scenario.json"
            source.write_text(json.dumps(self.manifest))
            manifest, identity, audit = bench.freeze_manifest(source, frozen)
            source.write_text("{}")
            self.assertEqual(manifest, self.manifest)
            self.assertEqual(json.loads(frozen.read_text()), self.manifest)
            self.assertEqual(bench.sha(frozen), identity)
            self.assertEqual(len(audit), len(bench.REQUIRED_PROVENANCE))

    def test_reference_meteorology_mutation_before_or_during_execution_fails(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            fixture, meteo = root / "inputs/options", root / "inputs/meteo"
            fixture.mkdir(parents=True)
            meteo.mkdir()
            weather = meteo / "GRIB"
            weather.write_text("original")
            executable = root / "src/FLEXPART"
            executable.parent.mkdir()
            executable.write_bytes(b"oracle")
            inputs = {"fixture":fixture,"meteo":meteo,"input_sha256":bench.tree_hashes(fixture.parent),
                      "case":{"integration":{"total_s":300}}}
            prepared = {"inputs":{100000:inputs},"build":{"oracle_executable_sha256":bench.sha(executable)},"docker":[]}

            def mutate(args, log):
                weather.write_text("changed")
                Path(log).write_text("CONGRATULATIONS\nTime: 300 seconds. Total spawned: 100000 alive: 100000 terminated: 0\n")
                return {"returncode":0,"log":str(log)}

            for during in [False, True]:
                weather.write_text("original" if during else "changed")
                folder = root / str(during)
                folder.mkdir()
                with patch.object(bench.oracle, "require_pristine"), \
                     patch.object(bench, "container_path", return_value="/inputs"), \
                     patch.object(bench, "command", side_effect=mutate) as command:
                    record = bench.fortran_run(prepared, root, 100000, folder)
                self.assertEqual(record["state"], "FAIL")
                self.assertIn("inputs changed", record["error"])
                self.assertEqual(command.call_count, int(during))

    def test_missing_and_failed_samples_never_pass_aggregate(self):
        rows = bench.aggregate([], [100000])
        self.assertTrue(all(row["state"] == "FAIL" for row in rows))
        records = [{"regime":"canonical-production","particles":100000,"state":"PASS",
                    "result":{"measured_wall_seconds":2,"particle_steps_per_second":600000}},
                   {"regime":"canonical-production","particles":100000,"state":"FAIL"}]
        rows = bench.aggregate(records, [100000])
        self.assertEqual(rows[0]["state"], "FAIL")
        self.assertEqual(rows[0]["passed"], 1)
        self.assertEqual(rows[0]["wall_seconds"]["mean"], 2)
        self.assertEqual(rows[0]["particle_steps_per_second"]["mean"], 600000)
        self.assertIsNone(rows[1]["particle_steps_per_second"])

    def test_invalid_elapsed_values_rejected(self):
        for value in [0, -1, float("inf"), float("nan")]:
            with self.assertRaises(ValueError):
                bench.distribution([value])

    def test_fortran_actual_count_and_full_duration_required(self):
        text = "Time: 300 seconds. Total spawned: 100000 alive: 100000 terminated: 0\n"
        self.assertEqual(bench.fortran_counts(text, 100000, 300)[0]["alive"], 100000)
        for invalid, count, duration in [("", 100000, 300), (text, 1000000, 300),
                                         (text, 100000, 3600),
                                         (text.replace("terminated: 0", "terminated: 1"), 100000, 300)]:
            with self.assertRaises(ValueError):
                bench.fortran_counts(invalid, count, duration)

    def test_future_production_changes_rejected(self):
        with patch.object(bench.subprocess, "check_output", side_effect=["a"*40, "", "src/shaders/advection_corrector.wgsl"]), \
             patch.object(bench.subprocess, "run"):
            with self.assertRaisesRegex(ValueError, "early-11.1-v2 production sources changed"):
                bench.require_candidate(self.manifest)

    def test_production_path_hash_is_recorded_and_changes_with_sources(self):
        baseline = bench.production_tree(self.manifest["baseline_commit"])
        self.assertRegex(baseline, r"^[0-9a-f]{64}$")
        self.assertEqual(baseline, bench.production_tree(self.manifest["baseline_commit"]))
        # The v1 Stage A baseline predates #197/#198, so its production paths differ.
        v1_baseline = json.loads(V1_MANIFEST.read_text())["baseline_commit"]
        self.assertNotEqual(baseline, bench.production_tree(v1_baseline))

    def test_reference_timer_diagnostics_require_finite_complete_fields(self):
        text = "\n".join(label + ": 1.25D+00 seconds" for label in
            ["Read wind fields", "Timemanager", "first timestep", "Write particle files", "Total running time"])
        self.assertEqual(bench.reference_timers(text)["seconds"]["Timemanager"], 1.25)
        for invalid in ["", text.replace("Timemanager: 1.25D+00", "Timemanager: -1")]:
            with self.assertRaises(ValueError):
                bench.reference_timers(invalid)

    def test_existing_generator_preserves_count_mass_and_physics(self):
        case = json.loads((bench.REPO / self.manifest["fortran"]["case"]).read_text())
        tracer = bench.REPO / "fixtures/corpus/fortran/ADV-ANA-001/SPECIES/SPECIES_024"
        for count in self.manifest["particle_counts"]:
            case["release"]["particle_count"] = count
            case["release"]["inventory"]["quantity_kg"] = count
            case["release"]["mass_kg_per_particle"] = 1
            result = bench.fixtures.validate_and_normalize_case_for_generation(
                case["case_id"], case, case_file="benchmark-test", tracer=tracer, aerosol=None)
            self.assertRegex(result["files"]["RELEASES"], rf"PARTS\s*=\s*{count}")
            self.assertRegex(result["files"]["COMMAND"], r"LTURBULENCE\s*=\s*0")
            self.assertEqual(result["case"]["release"]["particle_count"], count)
            self.assertEqual(json.loads(result["files"]["INPUT_DERIVATION.json"])["oracle_mass_kg"], count)


if __name__ == "__main__":
    unittest.main()
