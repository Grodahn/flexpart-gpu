#!/usr/bin/env python3
"""Evidence for single fields of the #52 gate (#673). Offline: no device, no original run.

The sufficient records of these tests hold constructed program outputs in a temporary folder. They show what
the checker accepts and refuses. They say nothing about the real cases; the committed records do.
"""

import copy
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import canonical_route  # noqa: E402
import field_evidence as checker  # noqa: E402
import input_equivalence as gate  # noqa: E402
from test_input_equivalence import verified_fixture  # noqa: E402

ROOT = checker.ROOT
RECORDS = ROOT / "fixtures/corpus/field-evidence-673-v1"
CASE = "PBL-STABLE-004-R2"
f32 = checker.inputs.pbl.f32
provenance = checker.provenance


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def store(path, document):
    path.write_text(json.dumps(document, indent=1) + "\n", encoding="utf-8", newline="\n")


def density(z):
    return f32(1.2 - 1e-4 * z)


def resolved(side, case, case_sha256, execution):
    """What a program would export that resolves every input of the enabled operators as the original does."""
    heights = ([0.0, 40.0, 130.0, 300.0, 700.0] if side == "original" else [50.0, 100.0, 500.0, 1000.0])
    grid = ({"nx": 33, "ny": 32, "dx_deg": 11.25, "dy_deg": f32(180 / 31), "xlon0_deg": 0.0, "ylat0_deg": -90.0}
            if side == "original" else {key: case["domain"][key] for key in ("nx", "ny", "dx_deg", "dy_deg", "xlon0_deg", "ylat0_deg")})
    cells = grid["nx"] * grid["ny"] * 2
    column = lambda values: {"cells": cells, "min": list(values), "max": list(values)}  # noqa: E731
    wind = {name: case["wind"][name] for name in checker.WIND}
    # The original interpolates the constant wind and rounds, as in the #151 observation.
    sampled = dict(wind, u_m_s=f32(4.99999857)) if side == "original" else wind
    knots = sorted({0.0, 40.0, 50.0, 100.0, 130.0, 300.0, 450.0})
    required = sorted({*knots, *(f32((a + b) / 2) for a, b in zip(knots, knots[1:]))})
    return {
        "schema": "flexpart-gpu.resolved-inputs.v1", "side": side, "case_id": case["case_id"], "case_sha256": case_sha256,
        "execution": execution, "grid": dict(grid, horizontal_ref="geographic_lon_lat_degrees"),
        "model_heights_m": heights, "analysis_times_s": [0, 10800],
        "surface": {name: column([f32(case["surface"][name])]) for name in checker.SURFACE},
        "levels": {name: column([value] * len(heights)) for name, value in wind.items()}
        | {"air_density_kg_m3": column([density(z) for z in heights]), "density_gradient_kg_m4": column([-1e-4] * len(heights))},
        "samples": [{"height_m": z, **sampled, "air_density_kg_m3": density(z), "density_gradient_kg_m4": -1e-4}
                    for z in required],
        "particles": {"count": case["release"]["particle_count"], "lon_deg": [9.98, 10.3], "lat_deg": [9.8, 10.02],
                      "height_m": [0.001, 450.0 if side == "original" else 440.0]},
        "release_state": {"count": case["release"]["particle_count"], "turbulent_velocity_sha256": "e" * 64}}


class Constructed:
    """A case without open limitations and a complete record for it, in one folder."""

    def __init__(self, folder):
        self.folder = Path(folder)
        self.root = self.folder / "evidence"
        self.case_path, self.options = self.folder / f"cases/{CASE}.json", self.folder / "options"
        self.record_path = self.root / "record.json"
        self.root.mkdir()
        self.case_path.parent.mkdir()
        shutil.copytree(ROOT / f"fixtures/corpus/fortran/{CASE}", self.options)
        self.case = load(ROOT / f"fixtures/corpus/cases/{CASE}.json")
        self.case["representation_differences"]["known_input_equivalence_limitations"] = []
        store(self.case_path, self.case)
        self.write()

    def write(self, fields=checker.FIELDS):
        sha = checker.text_sha256(self.case_path)
        self.run = self.original_run(sha)
        store(self.root / "original_run.json", self.run)
        run_sha = checker.text_sha256(self.root / "original_run.json")
        observation = load(checker.inputs.FIXTURE / "observation.json")
        observation["receipt"]["cases"][CASE]["archive_manifest_sha256"] = run_sha
        store(self.root / "observation.json", observation)
        profile = ROOT / self.case["candidate_physics_profile"]["manifest_path"]
        store(self.root / "candidate_resolved.json", resolved("candidate", self.case, sha, {
            "program": "corpus-run", "revision": "abc123", "executable_sha256": "a" * 64, "runtime_adapter": "test-adapter",
            "physics_profile_sha256": checker.text_sha256(profile)}))
        store(self.root / "original_resolved.json", resolved("original", self.case, sha, {
            "program": "FLEXPART", "observer_executable_sha256": "d" * 64, "run_manifest_sha256": run_sha}))
        self.bind(fields)

    @staticmethod
    def original_run(case_sha256):
        """The archived run manifest for the changed words of the constructed case."""
        run = load(RECORDS / CASE / "original-run-manifest.json")
        execution = run["executions"][0]
        key = f"{CASE}/repository/fixtures/corpus/cases/{CASE}.json"
        taken = {name: execution[name] for name in (
            "role", "realization", "candidate_revision", "candidate_build", "candidate_executable_sha256", "oracle_kind",
            "oracle_revision", "oracle_executable_sha256", "oracle_profile", "oracle_strategy", "runtime_adapter",
            "cpu_runtime", "outputs_sha256")}
        case = dict(run["cases"][0], case_manifest_sha256=case_sha256)
        execution = provenance.build_execution_record(
            case=case, inputs_sha256=dict(execution["inputs_sha256"], **{key: case_sha256}), **taken)
        manifest = provenance.create_run_manifest(cases=[case], executions=[execution], runtime=run["runtime"],
                                                  candidate=run["candidate"], oracle=run["oracle"])
        return manifest | {"execution_receipt": run["execution_receipt"]}

    def bind(self, fields=checker.FIELDS):
        """Write the record for the current artifacts."""
        used = {name for field in fields for name in checker.ARTIFACTS[field]}
        paths = {name: checker.FIXED_PATHS.get(name, self.root / f"{name}.json") for name in used}
        record = checker.make_record(CASE, fields, {})
        record["case_sha256"] = checker.text_sha256(self.case_path)
        record["artifacts"] = {name: {
            "path": (path.relative_to(self.root) if path.is_relative_to(self.root) else path.relative_to(ROOT)).as_posix(),
            "sha256": checker.text_sha256(path)} for name, path in sorted(paths.items())}
        store(self.record_path, record)

    def edit(self, name, change, fields=checker.FIELDS):
        """Change one artifact and bind the changed bytes, so only its content can be refused."""
        path = self.root / f"{name}.json"
        document = load(path)
        change(document)
        store(path, document)
        if name != "record":
            self.bind(fields)

    def report(self, record=True):
        return gate.evaluate_case_file(self.case_path, self.options, self.record_path if record else None)


def statuses(report):
    return {field["field_id"]: field["status"] for field in report["fields"]}


class FieldEvidenceTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.world = Constructed(folder.name)

    def results(self):
        return checker.evaluate(self.world.record_path, self.world.case_path, self.world.options)

    def refused(self, field, status, reason):
        """The named field has this status for this reason, in the checker and in the gate."""
        actual, detail = self.results()[field]
        self.assertEqual(actual, status, detail)
        self.assertRegex(detail, reason)
        report = self.world.report()
        self.assertEqual(statuses(report)[field], status)
        self.assertNotEqual(report["verdict"], gate.VERDICT_EQUIVALENT)
        with self.assertRaises(gate.InputEquivalenceError):
            gate.require_input_equivalent(report)


class SufficientTest(FieldEvidenceTest):
    def test_record_makes_exactly_its_field_equivalent(self):
        before = self.world.report(record=False)
        self.assertEqual({k for k, v in statuses(before).items() if v != "equivalent"}, set(checker.FIELDS))
        for field in checker.FIELDS:
            with self.subTest(field=field):
                self.world.bind([field])
                after = self.world.report()
                self.assertEqual(statuses(after), statuses(before) | {field: "equivalent"},
                                 [f["detail"] for f in after["fields"] if f["field_id"] == field])
                for old, new in zip(before["fields"], after["fields"], strict=True):
                    if old["field_id"] != field:
                        self.assertEqual(old, new)
                self.assertEqual(after["verdict"], gate.VERDICT_NOT_DEMONSTRATED)
                gate._validate_report(after, CASE)

    def test_complete_record_needs_a_53_binding_for_scoring(self):
        report = self.world.report()
        self.assertEqual(report["verdict"], gate.VERDICT_EQUIVALENT)
        with self.assertRaisesRegex(gate.InputEquivalenceError, "without a #53 binding"):
            gate.require_input_equivalent(report)

    def test_open_limitation_blocks_a_complete_record(self):
        self.world.case["representation_differences"]["known_input_equivalence_limitations"] = [
            {"code": "CONVECTIVE_VELOCITY_SCALE", "description": "Open."}]
        store(self.world.case_path, self.world.case)
        self.world.write()
        self.refused(checker.REPRESENTATION, "not_demonstrated", "open limitations: CONVECTIVE_VELOCITY_SCALE")
        report = self.world.report()
        self.assertEqual(report["verdict"], gate.VERDICT_NOT_DEMONSTRATED)
        self.assertEqual({k for k, v in statuses(report).items() if v != "equivalent"}, {checker.REPRESENTATION})


class BindingTest(FieldEvidenceTest):
    def all_refused(self, reason):
        for field in checker.FIELDS:
            self.refused(field, "integrity_error", reason)

    def test_record_of_another_case_version_original_or_checker(self):
        for reason, change in (
            ("belongs to case PBL-NEUTRAL-005-R2", lambda r: r.update(case_id="PBL-NEUTRAL-005-R2")),
            ("another version of the case", lambda r: r.update(case_sha256="0" * 64)),
            ("another original", lambda r: r["reference"].update(revision="0" * 40)),
            ("another original", lambda r: r["reference"].update(environment="another-environment")),
            ("another version of the checker", lambda r: r["checker"].update(version=checker.VERSION + 1)),
            ("unknown property", lambda r: r.update(status="equivalent")),
            ("unknown property", lambda r: r["artifacts"]["observation"].update(verdict="INPUT_EQUIVALENT")),
            ("repeats a field", lambda r: r["fields"].append(checker.DOMAIN)),
            ("is not one of", lambda r: r["fields"].append("physics_switches")),
        ):
            with self.subTest(reason=reason):
                self.world.bind()
                self.world.edit("record", change)
                self.all_refused(reason)

    def test_missing_or_malformed_record(self):
        self.world.record_path.write_text("{", encoding="utf-8")
        self.all_refused("record unreadable")
        self.world.record_path.unlink()
        self.all_refused("record unreadable")

    def test_broken_record_also_breaks_an_equivalent_case(self):
        case = ROOT / "fixtures/corpus/cases/ADV-ANA-001.json"
        self.assertEqual(gate.evaluate_case_file(case)["verdict"], gate.VERDICT_EQUIVALENT)
        report = gate.evaluate_case_file(case, field_evidence=self.world.record_path)
        self.assertEqual(report["verdict"], gate.VERDICT_INTEGRITY_ERROR)

    def test_record_cannot_hide_a_mismatch(self):
        self.world.case["release"]["vertical_ref"] = "agl"
        command = self.world.options / "RELEASES"
        text, _ = gate.GEN.set_namelist_key(command.read_text(encoding="utf-8"), "ZKIND", "2")
        command.write_text(text, encoding="utf-8", newline="\n")
        self.assertEqual(statuses(self.world.report())[checker.VERTICAL], "mismatch")

    def test_artifact_with_another_hash(self):
        for name in ("observation", "original_run", "original_resolved", "candidate_resolved"):
            with self.subTest(name=name):
                self.world.bind()
                path = self.world.root / f"{name}.json"
                text = path.read_text(encoding="utf-8")
                path.write_text(text + " ", encoding="utf-8", newline="\n")
                affected = [field for field in checker.FIELDS if name in checker.ARTIFACTS[field]]
                for field in affected:
                    self.refused(field, "integrity_error", f"{name} has another hash")
                path.write_text(text, encoding="utf-8", newline="\n")

    def test_artifact_paths_stay_inside_and_rules_are_the_registered_ones(self):
        outside = lambda r: r["artifacts"]["observation"].update(path="../observation.json")  # noqa: E731
        self.world.edit("record", outside)
        self.refused(checker.ORACLE, "integrity_error", "is not relative")
        shutil.copyfile(checker.FIXED_PATHS["registration"], self.world.root / "own-rule.json")
        self.world.bind()
        self.world.edit("record", lambda r: r["artifacts"]["registration"].update(path="own-rule.json"))
        self.refused(checker.ORACLE, "integrity_error", "not the registered file")

    def test_original_run_of_other_inputs_environment_or_case(self):
        key = f"{CASE}/options/COMMAND"
        self.world.edit("original_run", lambda run: run["execution_receipt"].update(environment="another-environment"))
        self.refused(checker.ORACLE, "integrity_error", "not bound to the selected environment")
        self.world.write()
        self.world.edit("original_run", lambda run: run["executions"][0]["inputs_sha256"].update({key: "0" * 64}))
        self.refused(checker.DOMAIN, "integrity_error", "original run: ")
        # The options of the case changed after the run: the evidence is stale.
        self.world.write()
        command = self.world.options / "COMMAND"
        command.write_text(command.read_text(encoding="utf-8") + "\n", encoding="utf-8", newline="\n")
        self.refused(checker.ORACLE, "integrity_error", "read another .*COMMAND")

    def test_resolved_inputs_of_another_case_run_or_profile(self):
        for name, reason, change in (
            ("candidate_resolved", "belongs to another case", lambda d: d.update(case_id="PBL-NEUTRAL-005-R2")),
            ("candidate_resolved", "belongs to another case", lambda d: d.update(case_sha256="0" * 64)),
            ("candidate_resolved", "another physics profile", lambda d: d["execution"].update(physics_profile_sha256="0" * 64)),
            ("candidate_resolved", "the other side", lambda d: d.update(side="original")),
            ("original_resolved", "another original run", lambda d: d["execution"].update(run_manifest_sha256="0" * 64)),
        ):
            with self.subTest(reason=reason):
                self.world.write()
                self.world.edit(name, change)
                self.refused(checker.DOMAIN, "integrity_error", reason)

    def test_observation_of_another_original_or_run(self):
        for reason, change in (
            ("another original", lambda d: d["receipt"].update(reference_revision="0" * 40)),
            ("another original", lambda d: d["receipt"].update(environment="another-environment")),
            ("another original run", lambda d: d["receipt"]["cases"][CASE].update(archive_manifest_sha256="0" * 64)),
        ):
            with self.subTest(reason=reason):
                self.world.write()
                self.world.edit("observation", change)
                self.refused(checker.ORACLE, "integrity_error", reason)


class InsufficientTest(FieldEvidenceTest):
    def test_missing_artifact(self):
        for field in checker.FIELDS:
            for name in checker.ARTIFACTS[field]:
                with self.subTest(field=field, name=name):
                    self.world.bind([field])
                    self.world.edit("record", lambda r, n=name: r["artifacts"].pop(n))
                    self.refused(field, "not_demonstrated", f"has no {name}")

    def test_evidence_of_one_field_does_not_serve_another(self):
        """The artifacts that prove the original transformation are offered for each other field."""
        for field in (checker.CANDIDATE, checker.DOMAIN, checker.VERTICAL, checker.REPRESENTATION):
            with self.subTest(field=field):
                self.world.bind([checker.ORACLE])
                self.assertEqual(self.results()[checker.ORACLE][0], "equivalent")
                usable = set(checker.ARTIFACTS[field])
                self.world.edit("record", lambda r: r.update(
                    fields=[field], artifacts={k: v for k, v in r["artifacts"].items() if k in usable}))
                self.refused(field, "not_demonstrated", "has no (original|candidate)_resolved")
        self.world.bind([checker.ORACLE])
        self.world.edit("record", lambda r: r.update(fields=[checker.DOMAIN]))
        self.refused(checker.DOMAIN, "integrity_error", "no named field uses")

    def test_failed_check_of_the_original(self):
        for reason, change in (
            ("message 146/0", lambda d: d["cases"][CASE]["weather"].update({"146/0": -20.0})),
            ("local_step_regimes", lambda d: d["cases"][CASE]["local_step_regimes"].update(unstable=1)),
            ("different values", lambda d: d["cases"][CASE]["cells"].append([0.3, 0.01, 0.0, 500.0, 20.0, 0.08, 1])),
        ):
            with self.subTest(reason=reason):
                self.world.write()
                self.world.edit("observation", change)
                for field in (checker.ORACLE, checker.CANDIDATE, checker.REPRESENTATION):
                    self.refused(field, "not_demonstrated", reason)

    def test_malformed_observation_is_an_integrity_error(self):
        self.world.edit("observation", lambda d: d["cases"].pop(CASE))
        self.refused(checker.ORACLE, "not_demonstrated", "other cases")
        self.world.write()
        self.world.edit("observation", lambda d: d.pop("receipt"))
        self.refused(checker.ORACLE, "integrity_error", "KeyError")

    def candidate(self, reason, change, field=checker.CANDIDATE, name="candidate_resolved"):
        with self.subTest(reason=reason):
            self.world.write()
            self.world.edit(name, change)
            self.refused(field, "not_demonstrated", reason)

    def test_candidate_values_differ_by_one_word(self):
        def next_word(value):
            return f32(value * (1 + 1.2e-7))

        def surface(d):
            field = d["surface"]["friction_velocity_m_s"]
            field["min"] = field["max"] = [next_word(field["min"][0])]

        def constant_density(d):
            for sample in d["samples"]:
                sample["density_gradient_kg_m4"] = 0.0

        self.candidate("resolves friction_velocity_m_s", surface)
        self.candidate("another u_m_s than the case", lambda d: d["levels"]["u_m_s"]["max"].__setitem__(0, next_word(5.0)))
        self.candidate("reads density_gradient_kg_m4 0.0", constant_density)
        self.candidate("lacks convective_velocity_scale_m_s", lambda d: d["surface"].pop("convective_velocity_scale_m_s"))

    def test_uniform_fields_alone_do_not_prove_the_grid(self):
        """The recorded fields stay uniform in every example."""
        for name in ("original_resolved", "candidate_resolved"):
            for reason, change in (
                ("leave the candidate grid in lon_deg", lambda d: d["particles"].update(lon_deg=[9.4, 10.3])),
                ("leave the candidate grid in lat_deg", lambda d: d["particles"].update(lat_deg=[9.8, 11.7])),
                ("polar grid", lambda d: d["particles"].update(lat_deg=[9.8, 80.0])),
                ("do not contain the release", lambda d: d["particles"].update(lon_deg=[10.1, 10.3])),
                ("not all particles", lambda d: d["particles"].update(count=999)),
                ("grid has another ylat0_deg", lambda d: d["grid"].update(ylat0_deg=-80.0)),
                ("grid has another dx_deg", lambda d: d["grid"].update(dx_deg=0.2)),
            ):
                self.candidate(reason, change, checker.DOMAIN, name)

        def without_positions(record):
            for name in ("original_resolved", "candidate_resolved"):
                del record["artifacts"][name]

        self.world.write([checker.DOMAIN])
        self.world.edit("record", without_positions)
        self.refused(checker.DOMAIN, "not_demonstrated", "has no original_resolved")

    def test_grid_needs_every_quantity_in_every_cell(self):
        for name in ("original_resolved", "candidate_resolved"):
            self.candidate("is not uniform", lambda d: d["levels"]["v_m_s"]["max"].__setitem__(1, -2.9), checker.DOMAIN, name)
            self.candidate("covers 1056 of|covers 1024 of", lambda d: d["surface"]["mixing_height_m"].update(
                cells=d["grid"]["nx"] * d["grid"]["ny"]), checker.DOMAIN, name)
            self.candidate("lacks air_density_kg_m3", lambda d: d["levels"].pop("air_density_kg_m3"), checker.DOMAIN, name)

    def test_vertical_coordinate_needs_equal_values_over_the_whole_range(self):
        def shift(name):
            return lambda d: d["samples"][3].update({name: d["samples"][3][name] + 1e-3})

        for name in ("original_resolved", "candidate_resolved"):
            self.candidate("no sample at 1 of", lambda d: d["samples"].pop(4), checker.VERTICAL, name)
            self.candidate("rise above the stored heights", lambda d: d.update(
                model_heights_m=d["model_heights_m"][:-2], levels={k: {**v, "min": v["min"][:-2], "max": v["max"][:-2]}
                                                                 for k, v in d["levels"].items()}), checker.VERTICAL, name)
            for quantity in (*checker.WIND, *checker.DENSITY):
                self.candidate(quantity, shift(quantity), checker.VERTICAL, name)
        self.candidate("no sample at", lambda d: d["particles"].update(height_m=[0.001, 600.0]), checker.VERTICAL)

    def test_absent_limitation_alone_does_not_prove_the_representation(self):
        self.assertFalse(self.world.case["representation_differences"]["known_input_equivalence_limitations"])
        self.world.bind([checker.REPRESENTATION])
        self.world.edit("record", lambda r: r.update(artifacts={}))
        self.refused(checker.REPRESENTATION, "not_demonstrated", "has no observation")
        self.candidate("other turbulent velocities", lambda d: d["release_state"].update(turbulent_velocity_sha256="f" * 64),
                       checker.REPRESENTATION)
        self.candidate("incomplete release state", lambda d: d["release_state"].update(count=1), checker.REPRESENTATION)
        self.candidate("do not cover the run", lambda d: d.update(analysis_times_s=[0, 1800]), checker.REPRESENTATION)
        self.candidate("domain_grid is not demonstrated", lambda d: d["particles"].update(lon_deg=[9.4, 10.3]),
                       checker.REPRESENTATION)

    def test_declared_difference_without_a_check(self):
        differences = checker.DECLARED_DIFFERENCES
        with unittest.mock.patch.dict(differences):
            del differences["temporal_resolution"]
            self.refused(checker.REPRESENTATION, "not_demonstrated", "no check covers the declared difference temporal_resolution")

    def test_operators_without_a_contract(self):
        self.world.case["physics_switches"]["convection"] = True
        evidence = checker.Evidence(self.world.record_path, self.world.case_path, self.world.options)
        evidence.case = self.world.case
        for field in checker.FIELDS:
            with self.assertRaisesRegex(checker.Insufficient, "no evidence contract"):
                evidence.check(field)


class NamedRuleTest(FieldEvidenceTest):
    """Both programs with the same stored heights and other bits, so that the record has to name a rounding rule."""

    def setUp(self):
        super().setUp()
        self.prepare()

    def prepare(self):
        """Common stored heights need a sample at another midpoint, 90 m between the release and 130 m."""
        self.world.edit("original_resolved", self.add_sample)
        original = load(self.world.root / "original_resolved.json")

        def same_levels_other_bits(document):
            self.add_sample(document)
            document["model_heights_m"] = original["model_heights_m"][:]
            count = len(original["model_heights_m"])
            for name in checker.WIND:
                document["levels"][name].update({key: document["levels"][name][key][:1] * count for key in ("min", "max")})
            for name in checker.DENSITY:
                document["levels"][name].update({key: original["levels"][name][key] for key in ("min", "max")})
            for sample in document["samples"]:
                sample["air_density_kg_m3"] = f32(sample["air_density_kg_m3"] * (1 + 2.4e-7))

        self.world.edit("candidate_resolved", same_levels_other_bits)

    @staticmethod
    def add_sample(document):
        document["samples"].append(dict(document["samples"][0], height_m=90.0, air_density_kg_m3=density(90.0)))

    def name_rule(self, path=None, name=checker.density_pair.RULE):
        path = path or checker.FIXED_PATHS[name]
        self.world.edit("record", lambda record: record["artifacts"].update({name: {
            "path": path.relative_to(ROOT if path.is_relative_to(ROOT) else self.world.root).as_posix(),
            "sha256": checker.text_sha256(path)}}))


class DensityPairRuleTest(NamedRuleTest):
    """The rounding rule of #760 counts only if the record names it. test_density_pair.py judges the rule itself."""

    FIELDS = (checker.VERTICAL, checker.REPRESENTATION)

    def test_other_bits_need_the_named_rule(self):
        self.refused(checker.VERTICAL, "not_demonstrated", "air_density_kg_m3 at .* m: original")
        self.name_rule()
        status, detail = self.results()[checker.VERTICAL]
        self.assertEqual(status, "equivalent", detail)
        self.assertRegex(detail, "registered rounding only, NOT by equal bits")
        # The pair at the release height needs equal bits until the record also names the rule for this height.
        self.refused(checker.CANDIDATE, "not_demonstrated", "at the release height")
        self.refused(checker.REPRESENTATION, "not_demonstrated", "candidate_transformation is not demonstrated")

    def test_release_height_needs_both_named_rules(self):
        self.name_rule(name=checker.density_pair.RELEASE)
        self.refused(checker.CANDIDATE, "not_demonstrated", "the record has no density_pair_rule")
        self.refused(checker.VERTICAL, "not_demonstrated", "air_density_kg_m3 at .* m: original")
        self.name_rule()
        results = self.results()
        self.assertEqual({status for status, _ in results.values()}, {"equivalent"}, results)
        self.assertRegex(results[checker.CANDIDATE][1], "at the release height .* registered rounding only, NOT by equal bits")

    def test_release_sample_is_judged_by_the_levels_of_its_own_program(self):
        """All densities of the candidate 20 epsilon higher: inside the level bound, but outside both sample bounds."""
        def higher(document):
            field, factor = document["levels"]["air_density_kg_m3"], 1 + 20 * 2**-23
            field.update({key: [f32(value * factor) for value in field[key]] for key in ("min", "max")})
            for sample in document["samples"]:
                sample["air_density_kg_m3"] = f32(density(sample["height_m"]) * factor)

        self.world.edit("candidate_resolved", higher)
        self.name_rule()
        self.name_rule(name=checker.density_pair.RELEASE)
        results = self.results()
        self.assertEqual({status for status, _ in results.values()}, {"equivalent"}, results)

    def test_release_rule_changes_no_other_check(self):
        release = lambda document: next(s for s in document["samples"] if s["height_m"] == 50.0)  # noqa: E731
        surface = lambda document, name: document["surface"][name]  # noqa: E731
        for reason, change in (
            ("no sample at the release height", lambda d: d["samples"].remove(release(d))),
            ("resolves mixing_height_m", lambda d: surface(d, "mixing_height_m").update(
                min=[f32(surface(d, "mixing_height_m")["min"][0] * (1 + 1.2e-7))])),
            ("another v_m_s than the case", lambda d: d["levels"]["v_m_s"]["min"].__setitem__(0, f32(-3.000001))),
            ("same stored heights", lambda d: d["model_heights_m"].__setitem__(-1, 701.0)),
            ("air_density_kg_m3 of the stored level 130.0 m", lambda d: d["levels"]["air_density_kg_m3"].update(
                {key: [*values[:2], f32(values[2] * (1 + 4e-6)), *values[3:]]
                 for key, values in d["levels"]["air_density_kg_m3"].items() if key != "cells"})),
            ("its own levels give", lambda d: release(d).update(density_gradient_kg_m4=0.0)),
        ):
            with self.subTest(reason=reason):
                self.world.write()
                self.prepare()
                self.world.edit("candidate_resolved", change)
                self.name_rule()
                self.name_rule(name=checker.density_pair.RELEASE)
                self.refused(checker.CANDIDATE, "not_demonstrated", reason)
                self.refused(checker.REPRESENTATION, "not_demonstrated", "is not demonstrated by this record")

    def test_rule_changes_no_other_check(self):
        for reason, change in (
            ("no sample at 1 of", lambda d: d["samples"].pop(4)),
            ("another u_m_s", lambda d: d["samples"][3].update(u_m_s=f32(5 + 1e-6))),
            ("same stored heights", lambda d: d["model_heights_m"].__setitem__(-1, 701.0)),
            ("its own levels give", lambda d: d["samples"][3].update(density_gradient_kg_m4=0.0)),
        ):
            with self.subTest(reason=reason):
                self.world.write()
                self.prepare()
                self.world.edit("candidate_resolved", change)
                self.name_rule()
                self.refused(checker.VERTICAL, "not_demonstrated", reason)

    def test_only_the_registered_rule_for_a_field_that_uses_it(self):
        own = self.world.root / "own-rule.json"
        shutil.copyfile(checker.FIXED_PATHS[checker.density_pair.RULE], own)
        self.name_rule(own)
        self.refused(checker.VERTICAL, "integrity_error", "not the registered file")
        self.world.bind([checker.DOMAIN])
        self.name_rule()
        self.refused(checker.DOMAIN, "integrity_error", "no named field uses")
        # The vertical check takes no scope from the registration for the release height, and the file is fixed too.
        self.world.bind([checker.VERTICAL])
        self.name_rule(name=checker.density_pair.RELEASE)
        self.refused(checker.VERTICAL, "integrity_error", "no named field uses")
        self.world.bind([checker.CANDIDATE])
        self.name_rule(own, checker.density_pair.RELEASE)
        self.refused(checker.CANDIDATE, "integrity_error", "not the registered file")

    def test_named_rule_is_verified_although_equal_bits_do_not_need_it(self):
        rule = checker.density_pair.RULE
        shutil.copyfile(checker.FIXED_PATHS[rule], self.world.root / "own-rule.json")
        self.world.write([checker.CANDIDATE])
        self.name_rule()
        status, detail = self.results()[checker.CANDIDATE]
        self.assertEqual(status, "equivalent", detail)
        self.assertNotIn("rounding", detail)
        for reason, change in (("has another hash", {"sha256": "0" * 64}), ("not the registered file", {"path": "own-rule.json"}),
                               ("is missing or ambiguous", {"path": "absent.json"})):
            with self.subTest(reason=reason):
                self.world.bind([checker.CANDIDATE])
                self.name_rule()
                self.world.edit("record", lambda record: record["artifacts"][rule].update(change))
                self.refused(checker.CANDIDATE, "integrity_error", reason)


class SurfaceWindRuleTest(NamedRuleTest):
    """The rules of #151 in the constructed case, where no limitation is open. test_surface_wind_rule.py judges the rules."""

    def prepare(self):
        super().prepare()

        def other_bits(document):
            height, level = document["surface"]["mixing_height_m"], document["levels"]["v_m_s"]
            height.update(min=[f32(height["min"][0] + 3e-4)], max=[f32(height["max"][0] + 3e-4)])
            for key in ("min", "max"):
                level[key] = [level[key][0], *(f32(value * (1 + 1.2e-7)) for value in level[key][1:-1]), level[key][-1]]

        self.world.edit("candidate_resolved", other_bits)

    def test_each_difference_needs_its_own_named_rule(self):
        surface, wind = checker.surface_wind_rule.RULES
        for name in checker.density_pair.FIXED_PATHS:
            self.name_rule(name=name)
        self.refused(checker.CANDIDATE, "not_demonstrated", "the candidate resolves mixing_height_m")
        self.name_rule(name=surface)
        self.refused(checker.CANDIDATE, "not_demonstrated", "the record has no surface_limit_rule")
        self.name_rule(name=checker.surface_wind_rule.LIMIT)
        self.refused(checker.CANDIDATE, "not_demonstrated", "another v_m_s than the case")
        self.name_rule(name=wind)
        results = self.results()
        self.assertEqual({status for status, _ in results.values()}, {"equivalent"}, results)
        for field in (checker.CANDIDATE, checker.VERTICAL):
            self.assertRegex(results[field][1], "registered rounding only, NOT by equal bits")

    def test_original_keeps_its_rule_against_the_case(self):
        """Both programs with the same wrong wind agree with each other, and the field is still refused."""
        for name in checker.ROUNDING_RULES:
            self.name_rule(name=name)
        record = load(self.world.record_path)

        def wrong(document):
            for key in ("min", "max"):
                document["levels"]["u_m_s"][key] = [6.0] * len(document["model_heights_m"])
            for sample in document["samples"]:
                sample["u_m_s"] = 6.0

        for name in ("original_resolved", "candidate_resolved"):
            self.world.edit(name, wrong)
        self.world.edit("record", lambda new: new["artifacts"].update(
            {name: record["artifacts"][name] for name in checker.ROUNDING_RULES}))
        self.refused(checker.CANDIDATE, "not_demonstrated", "the original stores another u_m_s than the case")
        self.refused(checker.VERTICAL, "not_demonstrated", "the original samples another u_m_s")


class ScoredRunTest(FieldEvidenceTest):
    """A scored pair whose record holds the receipt and the documents of all steps (#520)."""

    STEPS = 12

    def prepare_case(self):
        """Another case than the constructed one, before anything is bound to it."""

    def setUp(self):
        super().setUp()
        self.prepare_case()
        # The constructed case differs from the registered one in its words, so the registration names this one here.
        registered = canonical_route.registration()
        registered["cases"][CASE]["case_sha256"] = checker.text_sha256(self.world.case_path)
        patch = unittest.mock.patch.object(canonical_route, "registration", lambda root=ROOT: copy.deepcopy(registered))
        patch.start()
        self.addCleanup(patch.stop)
        self.run_folder = self.world.root / f"run/{CASE}"
        (self.run_folder / "resolved_inputs").mkdir(parents=True)
        self.outputs = [self.world.root / f"scored/{CASE}/seed_000.json", self.world.root / "header"]
        self.outputs[0].parent.mkdir(parents=True)
        for path in self.outputs:
            path.write_bytes(path.name.encode())
        self.write_evidence()
        self.prepare()

    def write_evidence(self, change_receipt=lambda receipt: None, change_step=lambda step, document: None):
        """The canonical run that exported the inputs: one document for each step, the seed file and the receipt."""
        entry = canonical_route.registration()["cases"][CASE]
        document = load(self.world.root / "candidate_resolved.json")
        files = {"seed_000.json": hashlib.sha256(b"seed_000.json").hexdigest()}
        for step in range(self.STEPS):
            current = copy.deepcopy(document)
            change_step(step, current)
            path = self.run_folder / f"resolved_inputs/step_{step:03}.json"
            store(path, current)
            files[path.relative_to(self.run_folder).as_posix()] = checker.text_sha256(path)
        receipt = dict.fromkeys(canonical_route.RECEIPT_FIELDS) | {
            "schema": "flexpart-gpu.corpus-canonical-run.v2", "case_id": CASE, "case_sha256": entry["case_sha256"], "seed_index": 0,
            "execution_path": "canonical-forward-timestep", "execution": document["execution"],
            "adapter": {"name": "test-adapter"},
            "build": {"sources_sha256": "c" * 64, "profile": "release", "opt_level": "3", "target": "test", "features": ["eccodes"],
                      "rustflags": "", "rustc": "rustc test"},
            "route_registration_sha256": checker.text_sha256(canonical_route.REGISTRATION),
            "dataset": {name: entry["dataset"][name] for name in ("id", "dataset_sha256")},
            "integration": {"timestep_s": 300, "steps": self.STEPS, "vertical_substeps": 4}, "files": files}
        change_receipt(receipt)
        store(self.run_folder / "run.json", receipt)
        self.receipt = receipt
        record = load(self.world.record_path)
        for name, path in (("candidate_resolved", self.run_folder / "resolved_inputs/step_000.json"),
                           ("candidate_receipt", self.run_folder / "run.json")):
            record["artifacts"][name] = {"path": path.relative_to(self.world.root).as_posix(), "sha256": checker.text_sha256(path)}
        store(self.world.record_path, record)

    def prepare(self, **changes):
        """An execution pair whose inputs include the record; the executables are those of the evidence."""
        oracle = self.world.run["oracle"]
        self.manifest, self.selection = verified_fixture(
            self.world.folder, self.world.case_path, self.world.options, self.outputs[:1], self.outputs[1:],
            oracle_revision=oracle["pinned_commit"], field_evidence=self.world.record_path,
            **{"oracle_executable": oracle["executable_sha256"], "candidate_route": canonical_route.route_record(self.receipt), **changes})

    def evaluate(self, selection=None):
        return gate.evaluate_verified_case_file(self.world.case_path, self.world.options, self.manifest,
                                                selection or self.selection, search_roots=[self.world.folder])

    def require(self, report, selection=None):
        selection = selection or self.selection
        return gate.require_input_equivalent(
            report, manifest_path=self.manifest, case_path=self.world.case_path, oracle_dir=self.world.options,
            selection=selection, expected_run_id=selection["run_id"],
            candidate_execution_id=selection["candidate_execution_id"],
            oracle_execution_id=selection["oracle_execution_id"], search_roots=[self.world.folder])

    def details(self, report):
        return {field["field_id"]: field["detail"] for field in report["fields"]}

    def refuse(self, reason, field=checker.CANDIDATE):
        """The scored pair gets no equivalence, and the named field says why."""
        report = self.evaluate()
        self.assertEqual(report["verdict"], gate.VERDICT_INTEGRITY_ERROR)
        self.assertEqual(statuses(report)[field], "integrity_error")
        self.assertIn(reason, self.details(report)[field])


class BoundReportTest(ScoredRunTest):
    """The #53 binding covers the record, its artifacts and the scored pair. The evidence is that of the scored run (#520)."""

    def test_bound_record_authorizes_and_is_checked_again(self):
        report = self.evaluate()
        self.assertEqual(report["verdict"], gate.VERDICT_EQUIVALENT, self.details(report))
        self.assertIn("so do the documents of all 12 steps", self.details(report)[checker.VERTICAL])
        for role in ("candidate", "oracle"):
            labels = set(report["provenance_binding"][role]["artifacts"])
            self.assertLessEqual({"field_evidence", "field_evidence.observation", "field_evidence.candidate_resolved",
                                  "field_evidence.candidate_receipt", "field_evidence.step_011"}, labels)
            self.assertNotIn("field_evidence.step_000", labels)
        self.assertEqual(self.require(report), report)
        for name in ("step_000", "step_007"):
            path = self.run_folder / f"resolved_inputs/{name}.json"
            before = path.read_text(encoding="utf-8")
            path.write_text(before + " ", encoding="utf-8", newline="\n")
            self.assertEqual(self.evaluate()["verdict"], gate.VERDICT_INTEGRITY_ERROR)
            with self.assertRaises(gate.InputEquivalenceError):
                self.require(report)
            path.write_text(before, encoding="utf-8", newline="\n")
        self.assertEqual(self.require(report), report)

    def test_record_outside_the_selection_is_refused(self):
        report = self.evaluate()
        without = {key: value for key, value in self.selection.items() if key != "field_evidence"}
        self.assertEqual(self.evaluate(without)["verdict"], gate.VERDICT_INTEGRITY_ERROR)
        with self.assertRaises(gate.InputEquivalenceError):
            self.require(report, without)
        for label in ("candidate_resolved", "candidate_receipt", "step_003"):
            uncovered = copy.deepcopy(self.selection)
            del uncovered["candidate_keys"][f"field_evidence.{label}"]
            self.assertEqual(self.evaluate(uncovered)["verdict"], gate.VERDICT_INTEGRITY_ERROR, label)

    def test_evidence_of_another_original_is_refused(self):
        self.prepare(oracle_executable="c" * 64)
        self.refuse("another original executable", checker.ORACLE)

    def test_evidence_of_another_scored_run_is_refused(self):
        route = canonical_route.route_record(self.receipt)
        foreign = "the evidence belongs to another "
        for changes, reason in (
                ({"adapter": "other-adapter"}, foreign + "adapter"),
                ({"revision": "def456"}, foreign + "revision"),
                ({"candidate_executable": "b" * 64}, foreign + "executable"),
                ({"seed_index": 1}, foreign + "realization"),
                ({"seed_index": None}, "the scored run names no realization"),
                ({"candidate_route": None}, "the scored run names no route"),
                ({"candidate_route": route | {"execution_path": "legacy-diagnostic-timestep"}}, foreign + "execution path"),
                ({"candidate_route": route | {"route_registration_sha256": "0"}}, foreign + "route registration sha256"),
                ({"candidate_route": route | {"dataset": {"id": "pbl-neutral-005-r2-regional", "dataset_sha256": "0"}}}, foreign + "dataset"),
                ({"candidate_route": route | {"build": route["build"] | {"sources_sha256": "0"}}}, foreign + "build"),
                ({"candidate_route": route | {"integration": route["integration"] | {"timestep_s": 150, "steps": 24}}}, foreign + "integration"),
                *(({"candidate_route": {key: value for key, value in route.items() if key != name}},
                   f"the scored run names no {name.replace('_', ' ')}") for name in canonical_route.ROUTE_FIELDS)):
            with self.subTest(reason=reason, changes=sorted(changes)):
                self.prepare(**changes)
                self.refuse(reason)

    def test_evidence_of_another_result_is_refused(self):
        self.outputs[0].write_bytes(b"another result")
        self.prepare()
        self.refuse("the evidence belongs to another result")
        # The file of another realization is no result of this one.
        self.outputs[0] = self.outputs[0].rename(self.outputs[0].with_name("seed_001.json"))
        self.prepare()
        self.refuse("the scored run names no result")

    def test_evidence_of_another_run_than_registered_is_refused(self):
        change = lambda name, value: lambda receipt: receipt.update({name: value})  # noqa: E731
        def lacks(receipt):
            del receipt["build"]
        for receipt, reason in (
                (change("schema", "flexpart-gpu.corpus-canonical-run.v1"), "names neither build nor integration"),
                (lacks, "other fields: ['build']"),
                (change("execution_path", "legacy-diagnostic-timestep"), "another route"),
                (change("case_sha256", "0"), "another version of the case"),
                (change("dataset", {"id": "pbl-stable-004-r2-regional", "dataset_sha256": "0"}), "another dataset"),
                (change("route_registration_sha256", "0"), "another registration of the route"),
                (change("integration", {"timestep_s": 150, "steps": 24, "vertical_substeps": 4}), "another integration than the case"),
                (lambda receipt: receipt["build"].update(profile="debug"), "needs a release build"),
                (change("seed_index", None), "the receipt names no realization"),
                (lambda receipt: receipt["files"].pop("resolved_inputs/step_011.json"), "one document for each step")):
            with self.subTest(reason=reason):
                self.write_evidence()
                self.prepare()
                self.write_evidence(receipt)
                found = checker.evaluate(self.world.record_path, self.world.case_path, self.world.options)
                self.assertEqual(found[checker.VERTICAL][0], "integrity_error")
                self.assertIn(reason, found[checker.VERTICAL][1])
                # The bound report ends with the same reason before any field.
                report = self.evaluate()
                self.assertEqual(report["verdict"], gate.VERDICT_INTEGRITY_ERROR)
                self.assertIn(reason, report["fields"][0]["detail"])

    def test_scored_run_without_receipt_is_refused(self):
        record = load(self.world.record_path)
        del record["artifacts"]["candidate_receipt"]
        store(self.world.record_path, record)
        self.prepare()
        self.refuse("a scored run needs the candidate_receipt")

    def test_document_outside_the_run_of_the_receipt_is_refused(self):
        record, path = load(self.world.record_path), self.world.root / "candidate_resolved.json"
        record["artifacts"]["candidate_resolved"] = {"path": path.name, "sha256": checker.text_sha256(path)}
        store(self.world.record_path, record)
        self.prepare()
        self.refuse("no document of the run")

    def test_document_of_another_execution_than_the_receipt_is_refused(self):
        self.write_evidence(lambda receipt: receipt.update(execution=receipt["execution"] | {"revision": "def456"}))
        self.prepare(revision="def456")
        self.refuse("candidate_resolved belongs to another execution than its receipt")

    def test_every_step_has_to_be_equivalent(self):
        """One step with another sample is enough, also if the record names the document of another step."""
        def change(step, document):
            if step == 7:
                document["samples"][0]["air_density_kg_m3"] += 1.0
        self.write_evidence(change_step=change)
        self.prepare()
        report = self.evaluate()
        self.assertEqual(report["verdict"], gate.VERDICT_NOT_DEMONSTRATED)
        self.assertEqual(statuses(report)[checker.VERTICAL], "not_demonstrated")
        self.assertIn("step 7: ", self.details(report)[checker.VERTICAL])
        self.assertEqual(statuses(report)[checker.DOMAIN], "equivalent")


class CommittedRecordsTest(unittest.TestCase):
    """The real cases: only the transformation of the original has sufficient evidence today."""

    def test_records_demonstrate_the_original_transformation_only(self):
        for case in checker.inputs.CASES:
            with self.subTest(case=case):
                path = ROOT / f"fixtures/corpus/cases/{case}.json"
                before = gate.evaluate_case_file(path)
                after = gate.evaluate_case_file(path, field_evidence=RECORDS / case / "record.json")
                self.assertEqual(statuses(after), statuses(before) | {checker.ORACLE: "equivalent"})
                self.assertEqual(after["verdict"], gate.VERDICT_NOT_DEMONSTRATED)

    def test_run_manifests_are_the_archived_ones(self):
        receipt = load(checker.inputs.FIXTURE / "observation.json")["receipt"]["cases"]
        for case in checker.inputs.CASES:
            data = (RECORDS / case / "original-run-manifest.json").read_bytes()
            self.assertEqual(hashlib.sha256(data).hexdigest(), receipt[case]["archive_manifest_sha256"])

    def test_record_of_one_case_is_refused_for_another(self):
        path = ROOT / "fixtures/corpus/cases/PBL-STABLE-004-R2.json"
        report = gate.evaluate_case_file(path, field_evidence=RECORDS / "PBL-NEUTRAL-005-R2/record.json")
        self.assertEqual(report["verdict"], gate.VERDICT_INTEGRITY_ERROR)


if __name__ == "__main__":
    unittest.main()
