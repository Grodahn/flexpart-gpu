#!/usr/bin/env python3
"""Derive the status of single #52 fields from bound evidence (#673).

A record (``schemas/field-evidence-v1.schema.json``) names one case, the fields it is meant for and the
artifacts with their hashes. It cannot state a result. :func:`evaluate` checks the binding and runs one check
for each named field on the artifacts themselves. Requirements: docs/input-field-evidence.md.

* A broken binding (foreign case, other hash, other original, other checker version) is ``integrity_error``.
* Missing or insufficient evidence is ``not_demonstrated``.
* Values are compared as binary32 words. The only tolerance is the registered rule of #63, and only where
  #151 registered it: values of the original against the case. This module defines none.
* The density pair may differ by the rounding that #760 registered (``density_pair.py``), if the record names that
  rule. At the release height the record also has to name its registration for this height.
* The surface values and the wind of the candidate may differ from those of the original by the rounding that #151
  registered (``surface_wind_rule.py``), each if the record names its rule.
* A scored run needs the receipt of the canonical run that exported the inputs of the candidate. It has to be the same
  route, build, case, dataset and realization with the same result (``canonical_route.py``, #520), and a field is
  ``equivalent`` only if the documents of all steps of that run give this.
* The evidence of the original comes from the pristine program. The scored original is that program, or its registered
  seed instrument (``seeded_original.py``, #151).
* Only the initial turbulent velocities may be equal in distribution instead, by the rule of #650
  (``release_distribution.py``, #744). A scored pair also needs an ensemble from the random state of each of its two
  runs (``scored_release.py``).
* A limitation that the case names blocks a record, unless the record names the registration of #520 and holds the
  evidence that it demands (``limitation_resolutions.py``).

Covered: forward synthetic cases with uniform wind whose only weather-dependent operator is turbulence.
"""

import argparse
import hashlib
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "scripts" / name) for name in ("corpus", "provenance")] + [str(ROOT / "scripts")]

import canonical_route  # noqa: E402
import density_pair  # noqa: E402
import limitation_resolutions  # noqa: E402
import oracle_reference  # noqa: E402
import pbl_case_inputs as inputs  # noqa: E402
import release_distribution as distribution  # noqa: E402
import run_provenance as provenance  # noqa: E402
import scored_release  # noqa: E402
from corpus import seeded_original  # noqa: E402
import surface_wind_rule  # noqa: E402
import validation_case_schema as schemas  # noqa: E402

VERSION = 1
CHECKER = "scripts/corpus/field_evidence.py"
RECORD_SCHEMA = ROOT / "schemas/field-evidence-v1.schema.json"
RESOLVED_SCHEMA = ROOT / "schemas/resolved-inputs-v1.schema.json"
CONVERSION = {
    "id": "field_evidence",
    "version": f"v{VERSION}",
    "description": "Status derived by scripts/corpus/field_evidence.py from the hash-bound artifacts of a field-evidence record (#673).",
}

CANDIDATE = "meteorology.candidate_transformation"
ORACLE = "meteorology.oracle_transformation"
DOMAIN = "domain_grid"
VERTICAL = "vertical_coordinate"
REPRESENTATION = "representation_differences"
FIELDS = (CANDIDATE, ORACLE, DOMAIN, VERTICAL, REPRESENTATION)

ORIGINAL_ARTIFACTS = ("observation", "registration", "comparison_rule", "original_run")
RESOLVED_ARTIFACTS = ("original_resolved", "candidate_resolved")
# Receipt of the run that wrote candidate_resolved. It brings the documents of all other steps.
RECEIPT = "candidate_receipt"
ARTIFACTS = {
    ORACLE: ORIGINAL_ARTIFACTS,
    CANDIDATE: ORIGINAL_ARTIFACTS + RESOLVED_ARTIFACTS,
    DOMAIN: ("original_run", *RESOLVED_ARTIFACTS),
    VERTICAL: ("comparison_rule", "original_run", *RESOLVED_ARTIFACTS),
    REPRESENTATION: ORIGINAL_ARTIFACTS + RESOLVED_ARTIFACTS,
}
# Used instead of equal bits: the rounding rules (that for the density pair at the release height needs the first one
# too), and the artifacts for the initial velocities. A record that names one of the last needs all of them.
ROUNDING_RULES = {**density_pair.FIXED_PATHS, **surface_wind_rule.FIXED_PATHS}
OPTIONAL = {DOMAIN: (RECEIPT,), VERTICAL: (RECEIPT, density_pair.RULE, surface_wind_rule.WIND), CANDIDATE: (RECEIPT, *ROUNDING_RULES),
            REPRESENTATION: (RECEIPT, *ROUNDING_RULES, *distribution.ARTIFACTS, *scored_release.ARTIFACTS,
                             limitation_resolutions.RULE)}
# The checks of #151 read their rules from these files, so a record cannot bring other ones.
FIXED_PATHS = {"registration": inputs.FIXTURE / "registration.json",
               "comparison_rule": inputs.pbl.FIXTURE / "registration.json",
               **ROUNDING_RULES, **distribution.FIXED_PATHS, **scored_release.FIXED_PATHS,
               **limitation_resolutions.FIXED_PATHS}

# What advection and turbulence read. SURFACE maps the case name to the name in the #151 observation.
SURFACE = {name: key for key, name in inputs.DERIVED.items()}
WIND = ("u_m_s", "v_m_s", "w_m_s")
DENSITY = ("air_density_kg_m3", "density_gradient_kg_m4")
UNCOVERED_OPERATORS = ("convection", "dry_deposition", "wet_deposition", "decay")
# par_mod.f90:135. Beyond this latitude the original moves particles on a polar stereographic grid.
POLAR_SWITCH_DEG = 75.0
# Which field proves each difference that a case declares in words.
DECLARED_DIFFERENCES = {"horizontal_grid": DOMAIN, "vertical_coordinate": VERTICAL, "wind_components": VERTICAL,
                        "pbl_diagnostics": CANDIDATE, "temporal_resolution": REPRESENTATION}


class BindingError(ValueError):
    """The record or an artifact is not what it has to be. Never a statement about the inputs."""


class Insufficient(ValueError):
    """The evidence is bound, but does not demonstrate the field."""


def bind(condition, message):
    if not condition:
        raise BindingError(message)


def show(condition, message):
    if not condition:
        raise Insufficient(message)


def text_sha256(path):
    """Hash of the LF text, independent of the line ends of the checkout."""
    return inputs.text_sha256(Path(path))


def same(a, b):
    return inputs.pbl.f32(a) == inputs.pbl.f32(b)


def required_heights(stored, release, top):
    """Heights [m] at which both programs have to sample. ``stored`` holds the stored heights of both programs.

    Both samplers are linear between their stored heights. The midpoints test that.
    """
    f32 = inputs.pbl.f32
    knots = sorted({f32(z) for z in stored if z <= top} | {0.0, f32(release), f32(top)})
    return {*knots, *(f32((a + b) / 2) for a, b in zip(knots, knots[1:]))}


def comparison_heights(original, candidate, release):
    """Highest particle of both documents, and the heights at which both need a sample. #151 plans further runs with it."""
    top = max(document["particles"]["height_m"][1] for document in (original, candidate))
    return top, required_heights([z for document in (original, candidate) for z in document["model_heights_m"]], release, top)


def validate(document, schema_path, label):
    schema = json.loads(schema_path.read_text(encoding="utf-8"))
    try:
        schemas._validate_node(schema, schema, document, label)
    except schemas.ValidationCaseSchemaError as error:
        raise BindingError(str(error)) from None
    return document


def resolve(record_path, relative):
    """One existing file below the folder of the record or below the repository."""
    bind(not Path(relative).is_absolute() and ".." not in Path(relative).parts, f"artifact path {relative} is not relative")
    found = {(base / relative).resolve() for base in (Path(record_path).resolve().parent, ROOT) if (base / relative).is_file()}
    bind(len(found) == 1, f"artifact {relative} is missing or ambiguous")
    return found.pop()


def load_record(record_path):
    try:
        document = json.loads(Path(record_path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise BindingError(f"record unreadable: {error}") from None
    validate(document, RECORD_SCHEMA, "record")
    bind(len(set(document["fields"])) == len(document["fields"]), "the record repeats a field")
    used = {name for field in document["fields"] for name in (*ARTIFACTS[field], *OPTIONAL.get(field, ()))}
    bind(set(document["artifacts"]) <= used, "the record holds artifacts that no named field uses")
    return document


def step_documents(receipt_path, receipt):
    """Path of the exported document of each step, in order. They lie beside the receipt, as the program wrote them."""
    names = [f"resolved_inputs/step_{step:03}.json" for step in range(receipt["integration"]["steps"])]
    bind(set(receipt["files"]) == {canonical_route.seed_file(receipt), *names}, "the receipt does not name one document for each step")
    paths = [Path(receipt_path).parent / name for name in names]
    for path, name in zip(paths, names):
        # The program writes LF, and a checkout may not.
        bind(path.is_file() and text_sha256(path) == receipt["files"][name], f"{name} is missing or has another hash than in the receipt")
    return paths


def read_receipt(path):
    try:
        return canonical_route.check_receipt(json.loads(Path(path).read_text(encoding="utf-8")))
    except (OSError, ValueError) as error:
        raise BindingError(f"{RECEIPT}: {error}") from None


def bound_paths(record_path):
    """All files that a verdict with this record depends on, by label. #53 has to cover them."""
    document = load_record(record_path)
    paths = {"field_evidence": Path(record_path).resolve()} | {
        f"field_evidence.{name}": resolve(record_path, item["path"]) for name, item in document["artifacts"].items()}
    receipt = paths.get(f"field_evidence.{RECEIPT}")
    if receipt is not None:
        steps = step_documents(receipt, read_receipt(receipt))
        # One of them is candidate_resolved, and #53 takes every file once.
        paths |= {f"field_evidence.{path.stem}": path for path in steps if path.resolve() not in paths.values()}
    return paths


class Evidence:
    """One record, evaluated for one case. The hash of every artifact is checked before it is read."""

    def __init__(self, record_path, case_path, oracle_dir, producers=None):
        self.path, self.oracle_dir, self.producers = Path(record_path), Path(oracle_dir), producers
        self.record = load_record(record_path)
        self.case_path, self.case_sha256 = Path(case_path), text_sha256(case_path)
        self.case = json.loads(self.case_path.read_text(encoding="utf-8"))
        self.case_id = self.case["case_id"]
        bind(self.record["case_id"] == self.case_id, f"the record belongs to case {self.record['case_id']}")
        bind(self.record["case_sha256"] == self.case_sha256, "the record belongs to another version of the case")
        bind(self.record["checker"]["version"] == VERSION, "the record was made for another version of the checker")
        self.reference = oracle_reference.resolve_reference(root=ROOT)
        bind(self.record["reference"] == {"revision": self.reference.pinned_commit,
                                          "environment": self.reference.environment}, "the record names another original")
        self.documents, self.starts, self.receipt, self.step_list = {}, {}, None, None
        self.relation = None  # In words, if the scored original is the seed instrument.

    def file(self, name):
        """Path of an artifact whose bytes have the bound hash."""
        show(name in self.record["artifacts"], f"the record has no {name}")
        item = self.record["artifacts"][name]
        path = resolve(self.path, item["path"])
        bind(name not in FIXED_PATHS or path == FIXED_PATHS[name].resolve(), f"{name} is not the registered file")
        bind(text_sha256(path) == item["sha256"], f"{name} has another hash than the record")
        return path

    def artifact(self, name):
        if name not in self.documents:
            document = json.loads(self.file(name).read_text(encoding="utf-8"))
            self.documents[name] = validate(document, distribution.SCHEMA, name) if name == distribution.RECORD else document
        return self.documents[name]

    # ------------------------------------------------------------ binding of the artifacts

    def original_run(self):
        """The #53 manifest of the pristine run, proven to have read the current inputs of this case."""
        run = self.artifact("original_run")
        try:
            provenance.verify_manifest_integrity(run)
            oracle_reference.require_run_reference(self.reference, run)
        except ValueError as error:
            raise BindingError(f"original run: {error}") from None
        bind(run["oracle"]["kind"] == "pristine-oracle" and run["oracle"]["worktree_dirty"] is False,
             "the original run is not pristine")
        bind([case["case_id"] for case in run["cases"]] == [self.case_id], "the original run belongs to another case")
        species = [path.relative_to(self.oracle_dir).as_posix() for path in sorted((self.oracle_dir / "SPECIES").iterdir())]
        profile = self.case["oracle_meteorology_profile"]["manifest_path"]
        repository, fixture = f"{self.case_id}/repository", f"fixtures/corpus/fortran/{self.case_id}"
        consumed = {f"{repository}/fixtures/corpus/cases/{self.case_id}.json": self.case_path,
                    f"{repository}/{profile}": ROOT / profile}
        consumed |= {f"{self.case_id}/options/{name}": self.oracle_dir / name
                     for name in ("COMMAND", "RELEASES", "OUTGRID", *species)}
        consumed |= {f"{repository}/{fixture}/{name}": self.oracle_dir / name
                     for name in ("METEO_ARGS.txt", "INPUT_DERIVATION.json")}
        for key, path in consumed.items():
            bind(run["artifacts"]["inputs"].get(key) == text_sha256(path), f"the original run read another {key}")
        scored = None if self.producers is None else self.producers["oracle"]
        if scored is not None and scored["oracle_kind"] == provenance.ORACLE_SEEDABLE:
            if self.relation is None:
                try:
                    execution, = run["executions"]
                    self.relation = seeded_original.relate(self.case_id, scored, execution, self.reference, text_sha256)
                except (KeyError, TypeError, ValueError) as error:
                    raise BindingError(f"seeded original: {error}") from None
        elif scored is not None:
            bind(scored["oracle_executable_sha256"] == run["oracle"]["executable_sha256"]
                 and scored["oracle_revision"] == self.reference.pinned_commit,
                 "the evidence belongs to another original executable than the scored run")
        return run

    def resolved(self, side):
        """The inputs that one program resolved, bound to the case and to its execution."""
        name = f"{side}_resolved"
        document = validate(self.artifact(name), RESOLVED_SCHEMA, name)
        bind(document["side"] == side, f"{name} holds the other side")
        bind((document["case_id"], document["case_sha256"]) == (self.case_id, self.case_sha256), f"{name} belongs to another case")
        execution = document["execution"]
        if side == "original":
            self.original_run()
            bind(execution.get("run_manifest_sha256") == self.record["artifacts"]["original_run"]["sha256"],
                 f"{name} belongs to another original run")
        else:
            profile = ROOT / self.case["candidate_physics_profile"]["manifest_path"]
            bind(execution.get("physics_profile_sha256") == text_sha256(profile), f"{name} used another physics profile")
            if self.steps() is not None:
                bind(execution == self.receipt["execution"], f"{name} belongs to another execution than its receipt")
        for group, names, entries in (("surface", SURFACE, 1), ("levels", (*WIND, *DENSITY), len(document["model_heights_m"]))):
            missing = sorted(set(names) - set(document[group]))
            show(not missing, f"{name} lacks {', '.join(missing)}, which the enabled operators read")
            for key in names:
                field = document[group][key]
                bind(len(field["min"]) == len(field["max"]) == entries, f"{name}: {key} has another number of levels")
        for key in ("model_heights_m", "analysis_times_s"):
            values = document[key]
            bind(all(a < b for a, b in zip(values, values[1:])), f"{name}: {key} do not increase")
        return document

    def steps(self):
        """Documents of all steps of the run that exported the inputs, or None for a record without receipt.

        A scored run needs the receipt, and has to be the same run.
        """
        if RECEIPT not in self.record["artifacts"]:
            bind(self.producers is None, f"a scored run needs the {RECEIPT} of its input evidence")
            return None
        if self.receipt is None:
            path = self.file(RECEIPT)
            receipt = read_receipt(path)
            bind((receipt["case_id"], receipt["case_sha256"]) == (self.case_id, self.case_sha256), f"{RECEIPT} belongs to another case")
            steps = step_documents(path, receipt)
            bind(self.file("candidate_resolved").resolve() in [step.resolve() for step in steps],
                 f"candidate_resolved is no document of the run in {RECEIPT}")
            if self.producers is not None:
                try:
                    canonical_route.require_same_run(receipt, self.producers["candidate"])
                except canonical_route.RouteError as error:
                    raise BindingError(str(error)) from None
            self.receipt, self.step_list = receipt, [json.loads(step.read_text(encoding="utf-8")) for step in steps]
        return self.step_list

    # ------------------------------------------------------------ one check for each field

    def check_run(self, field):
        """:meth:`check` with the document of every step. Without receipt the record speaks for its one document."""
        if field == ORACLE or self.steps() is None:
            return self.check(field)
        named, found = self.artifact("candidate_resolved"), []
        try:
            for step, document in enumerate(self.steps()):
                self.documents["candidate_resolved"] = document
                try:
                    found.append(self.check(field))
                except Insufficient as error:
                    raise Insufficient(f"step {step}: {error}") from None
        finally:
            self.documents["candidate_resolved"] = named
        return f"{found[0]}; so do the documents of all {len(found)} steps"

    def check(self, field):
        """Return what the artifacts show for one field, or raise."""
        case = self.case
        show(case["wind"]["profile"] == "uniform" and case["simulation_direction"] == "forward"
             and case["physics_switches"]["turbulence"]
             and not any(case["physics_switches"][name] for name in UNCOVERED_OPERATORS),
             "no evidence contract covers the operators of this case")
        for name in ARTIFACTS[field]:
            self.artifact(name)
        for name in OPTIONAL.get(field, ()):  # A named rule is verified, even if the values do not need it.
            if name in ROUNDING_RULES and name in self.record["artifacts"]:
                self.artifact(name)
        return {ORACLE: self.oracle_transformation, CANDIDATE: self.candidate_transformation, DOMAIN: self.domain_grid,
                VERTICAL: self.vertical_coordinate, REPRESENTATION: self.representation}[field]()

    def original_values(self):
        """Surface values that calcpar derived, after the complete offline check of #151."""
        observation, run = self.artifact("observation"), self.original_run()
        self.artifact("registration"), self.artifact("comparison_rule")
        show(self.case_id in inputs.CASES, "the observation of #151 does not cover this case")
        receipt = observation["receipt"]
        bind((receipt["reference_revision"], receipt["environment"])
             == (self.reference.pinned_commit, self.reference.environment), "the observation belongs to another original")
        bind(receipt["cases"][self.case_id]["archive_manifest_sha256"] == self.record["artifacts"]["original_run"]["sha256"]
             and receipt["pristine_executable_sha256"] == run["oracle"]["executable_sha256"],
             "the observation belongs to another original run")
        # The #151 check reads the committed case. Words about differences are the only part that may deviate.
        committed, words = inputs.case_document(self.case_id), ("description", "notes", "representation_differences")
        bind({k: v for k, v in committed.items() if k not in words} == {k: v for k, v in self.case.items() if k not in words},
             "the case differs from the committed case that the #151 check reads")
        try:
            return inputs.check(observation)[self.case_id]
        except ValueError as error:
            raise Insufficient(f"the #151 check fails: {error}") from None

    def oracle_transformation(self):
        values = self.original_values()
        return ("the decoded weather holds the case values in every cell and both analyses, and calcpar and the particles have "
                f"the declared u* {values['ustar']}, 1/L {values['oli']}, w* {values['wstar']} and mixing height {values['h']}; density is judged by vertical_coordinate")

    def candidate_transformation(self):
        original, candidate, named = self.original_values(), self.resolved("candidate"), self.record["artifacts"]
        details = []
        if surface_wind_rule.SURFACE in named:
            stored = self.resolved("original")
            self.equal_surface(stored, original)
            details.append(surface_wind_rule.check_surface(
                self.artifact(surface_wind_rule.SURFACE), self.artifact(surface_wind_rule.LIMIT), self.case_id, stored, candidate, show))
        else:
            self.equal_surface(candidate, original)
        if surface_wind_rule.WIND not in named:
            for name in WIND:
                field = candidate["levels"][name]
                show(all(same(value, self.case["wind"][name]) for value in field["min"] + field["max"]),
                     f"the candidate resolves another {name} than the case")
        height = inputs.pbl.f32(self.case["release"]["geometry"]["z_m"])
        pair = [self.samples(document).get(height) for document in (candidate, self.resolved("original"))]
        show(None not in pair, "no sample at the release height")
        if surface_wind_rule.WIND in named:
            details.append(self.wind_by_rounding())
        equal = [text for rule, text in ((surface_wind_rule.SURFACE, "u*, 1/L, w*, mixing height"), (surface_wind_rule.WIND, "wind"))
                 if rule not in named]
        if density_pair.RELEASE in named:
            detail = density_pair.check(self.artifact(density_pair.RULE), self.resolved("original"), candidate,
                                        [{height: sample} for sample in reversed(pair)], height, show)
            details.append(f"at the release height {detail}")
            equal = " and ".join(equal)
        else:
            for name in DENSITY:
                show(same(pair[0][name], pair[1][name]),
                     f"at the release height the candidate reads {name} {pair[0][name]}, the original {pair[1][name]}")
            equal = " and ".join([", ".join(equal), "the density pair at the release height"] if equal
                                 else ["the density pair at the release height"])
        return "; ".join(([f"the device resolves {equal} as the original does"] if equal else []) + details)

    @staticmethod
    def equal_surface(document, original):
        """Equal words of the values that ``calcpar`` gave in the #151 observation."""
        for name, key in SURFACE.items():
            field = document["surface"][name]
            show(same(field["min"][0], original[key]) and same(field["max"][0], original[key]),
                 f"the {document['side']} resolves {name} {field['min'][0]} to {field['max'][0]}, the original {original[key]}")

    def wind_by_rounding(self):
        """The registered rule for all levels and all samples. The original itself keeps the rule of #63 against the case."""
        original, candidate, rule = self.resolved("original"), self.resolved("candidate"), self.artifact("comparison_rule")
        samples = [self.samples(document) for document in (original, candidate)]
        for name in WIND:
            field = original["levels"][name]
            show(all(inputs.equal(rule, name[0], value, self.case["wind"][name]) for value in field["min"] + field["max"]),
                 f"the original stores another {name} than the case")
            show(all(inputs.equal(rule, name[0], sample[name], self.case["wind"][name]) for sample in samples[0].values()),
                 f"the original samples another {name} than the case")
        return surface_wind_rule.check_wind(self.artifact(surface_wind_rule.WIND), original, candidate, samples, show)

    def domain_grid(self):
        original, candidate, case = self.resolved("original"), self.resolved("candidate"), self.case
        domain = case["domain"]
        for key, value in candidate["grid"].items():
            show(value == domain[key] if isinstance(value, (int, str)) else same(value, domain[key]),
                 f"the candidate grid has another {key} than the case")
        weather = json.loads((ROOT / case["oracle_meteorology_profile"]["manifest_path"]).read_text(encoding="utf-8"))["grid"]
        # windfields_mod.f90:gridcheck repeats the first column at the end of a global grid.
        expected = {"nx": weather["nx"] + 1, "ny": weather["ny"], "dx_deg": 360 / weather["nx"],
                    "dy_deg": 180 / (weather["ny"] - 1), "ylat0_deg": weather["latitude_last_deg"]}
        for key, value in expected.items():
            show(same(original["grid"][key], value), f"the original grid has another {key} than its weather profile")
        self.uniform(original), self.uniform(candidate)
        release = case["release"]["geometry"]
        for side, document in (("original", original), ("candidate", candidate)):
            particles, grid = document["particles"], document["grid"]
            show(particles["count"] == case["release"]["particle_count"], f"{side}: not all particles are covered")
            show(particles["lon_deg"][0] <= release["lon_deg"] <= particles["lon_deg"][1]
                 and particles["lat_deg"][0] <= release["lat_deg"] <= particles["lat_deg"][1],
                 f"{side}: the positions do not contain the release")
            show(max(map(abs, particles["lat_deg"])) < POLAR_SWITCH_DEG, f"{side}: particles reach the polar grid of the original")
            for other, limits in (("original", original["grid"]), ("candidate", candidate["grid"])):
                for axis, start, step, count in (("lon_deg", "xlon0_deg", "dx_deg", "nx"), ("lat_deg", "ylat0_deg", "dy_deg", "ny")):
                    low, high = particles[axis]
                    show(limits[start] <= low <= high <= limits[start] + limits[step] * (limits[count] - 1),
                         f"{side}: particles leave the {other} grid in {axis}")
        return ("both grids are the declared ones in the same coordinates, all particles of both programs stay inside both, and "
                "every quantity of the enabled operators has one value in all cells of a level")

    def vertical_coordinate(self):
        original, candidate, rule = self.resolved("original"), self.resolved("candidate"), self.artifact("comparison_rule")
        case = self.case
        references = {case["domain"]["wind_heights_ref"], case["release"]["vertical_ref"], case["output_grid"]["heights_ref"]}
        show(references == {"agl"}, "the heights of the case are not all above ground")
        release = case["release"]["geometry"]["z_m"]
        top, heights = comparison_heights(original, candidate, release)
        show(top >= release, "the particle heights do not contain the release")
        for side, document in (("original", original), ("candidate", candidate)):
            show(document["model_heights_m"][-1] >= top, f"{side}: particles rise above the stored heights")
        sampled = [self.samples(document) for document in (original, candidate)]
        for side, values in zip(("original", "candidate"), sampled):
            show(heights <= set(values), f"{side}: no sample at {len(heights - set(values))} of {len(heights)} required heights")
        by_rounding, wind_rounding = (name in self.record["artifacts"] for name in (density_pair.RULE, surface_wind_rule.WIND))
        for z in sorted(heights):
            a, b = (values[z] for values in sampled)
            for name in WIND:
                show(inputs.equal(rule, name[0], a[name], case["wind"][name]), f"the original samples another {name} at {z} m")
                show(wind_rounding or same(b[name], case["wind"][name]), f"the candidate samples another {name} at {z} m")
            for name in DENSITY if not by_rounding else ():
                show(same(a[name], b[name]), f"{name} at {z} m: original {a[name]}, candidate {b[name]}")
        required = [{z: values[z] for z in heights} for values in sampled]
        details = [self.wind_by_rounding()] if wind_rounding else []
        if by_rounding:
            details.append(density_pair.check(self.artifact(density_pair.RULE), original, candidate, required, top, show))
        equal = [] if wind_rounding else ["wind"]
        equal += [] if by_rounding else ["density", "density gradient"]
        place = f"at {len(heights)} heights from the ground to {top} m above ground"
        if not equal:
            return "; ".join([f"both programs have samples {place}", *details])
        words = equal[0] + " agrees" if len(equal) == 1 else ", ".join(equal[:-1]) + f" and {equal[-1]} agree"
        return "; ".join([f"{words} {place}", *details])

    def representation(self):
        case = self.case
        differences = case["representation_differences"]
        limitations = [item["code"] for item in differences.get("known_input_equivalence_limitations") or []]
        resolved = "no limitation is open"
        if limitation_resolutions.RULE in self.record["artifacts"]:
            resolved = limitation_resolutions.check(self, limitations, text_sha256, bind, show) if limitations else resolved
        else:
            show(not limitations, f"the case names open limitations: {', '.join(limitations)}")
        unknown = sorted(set(differences) - set(DECLARED_DIFFERENCES) - {"known_input_equivalence_limitations", "notes"})
        show(not unknown, f"no check covers the declared difference {', '.join(unknown)}")
        # No limitation in the text is no proof. Every other field has to follow from this record.
        for field in FIELDS[:-1]:
            try:
                self.check(field)
            except Insufficient as error:
                raise Insufficient(f"{field} is not demonstrated by this record: {error}") from None
        states = []
        for side in ("original", "candidate"):
            document = self.resolved(side)
            times = document["analysis_times_s"]
            show(times[0] <= 0 and times[-1] >= case["integration"]["total_s"], f"{side}: the analyses do not cover the run")
            self.uniform(document)
            show(document["release_state"]["count"] == case["release"]["particle_count"], f"{side}: incomplete release state")
            states.append(document["release_state"]["turbulent_velocity_sha256"])
        if {*distribution.ARTIFACTS, *scored_release.ARTIFACTS} & set(self.record["artifacts"]):
            # The steps of one run have one release state, and the ensembles do not depend on the step.
            state = self.resolved("candidate")["release_state"]["turbulent_velocity_sha256"]
            if state not in self.starts:
                self.starts[state] = distribution.check(self, bind, show)
                if self.producers is not None:
                    self.starts[state] += f"; {scored_release.check(self, bind, show)}"
            start = self.starts[state]
        else:
            show(states[0] == states[1], "the particles start with other turbulent velocities")
            start = "all particles start in the same turbulent state"
        return (f"{resolved}, the four other fields follow from this record, all fields are constant between analyses "
                f"that cover the run, and {start}")

    # ------------------------------------------------------------ helpers

    @staticmethod
    def samples(document):
        values = {inputs.pbl.f32(sample["height_m"]): sample for sample in document["samples"]}
        bind(len(values) == len(document["samples"]), "a height is sampled twice")
        return values

    @staticmethod
    def uniform(document):
        """One value of each quantity in all cells of a level and in all analyses."""
        cells = document["grid"]["nx"] * document["grid"]["ny"] * len(document["analysis_times_s"])
        for name, field in {**document["surface"], **document["levels"]}.items():
            show(field["cells"] == cells, f"{document['side']}: {name} covers {field['cells']} of {cells} cells")
            show(field["min"] == field["max"], f"{document['side']}: {name} is not uniform")


def evaluate(record_path, case_path, oracle_dir, producers=None):
    """Status and reason of each field that the record concerns: ``{field: (status, detail)}``.

    ``producers`` holds the #53 execution records of the scored pair by role, if there is one. A record that
    cannot be bound makes all five fields an ``integrity_error``, because its claims are unknown.
    """
    broken = (BindingError, KeyError, IndexError, TypeError, AttributeError, ArithmeticError, OSError, ValueError)
    try:
        evidence = Evidence(record_path, case_path, oracle_dir, producers)
        label = f"Evidence record {text_sha256(record_path)}"
    except broken as error:
        return {field: ("integrity_error", f"Evidence record refused: {error}") for field in FIELDS}
    results = {}
    for field in evidence.record["fields"]:
        try:
            found = evidence.check_run(field)
            relation = f"; {evidence.relation}" if evidence.relation else ""
            results[field] = ("equivalent", f"{label}: {found}{relation}.")
        except Insufficient as error:
            results[field] = ("not_demonstrated", f"{label} is not sufficient: {error}.")
        except broken as error:
            results[field] = ("integrity_error", f"{label} refused: {type(error).__name__}: {error}")
    return results


def make_record(case_id, fields, artifacts):
    """Bind existing artifacts to the current case. The result states nothing about them."""
    reference = oracle_reference.resolve_reference(root=ROOT)
    return {"schema": "flexpart-gpu.field-evidence.v1", "case_id": case_id,
            "case_sha256": text_sha256(ROOT / f"fixtures/corpus/cases/{case_id}.json"),
            "reference": {"revision": reference.pinned_commit, "environment": reference.environment},
            "checker": {"path": CHECKER, "version": VERSION}, "fields": list(fields),
            "artifacts": {name: {"path": path, "sha256": text_sha256(ROOT / path)} for name, path in artifacts.items()}}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("record", type=Path)
    parser.add_argument("--case-file", type=Path, required=True)
    parser.add_argument("--oracle-dir", type=Path, required=True)
    args = parser.parse_args()
    results = evaluate(args.record, args.case_file, args.oracle_dir)
    for field, (status, detail) in results.items():
        print(f"[{status}] {field}: {detail}")
    return 0 if all(status == "equivalent" for status, _ in results.values()) else 2


if __name__ == "__main__":
    raise SystemExit(main())
