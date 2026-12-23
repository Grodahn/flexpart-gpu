"""Negative controls of the #292 registration: every change of the contract must fail."""
import copy
import math
import sys
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import m1_registration as registration  # noqa: E402
import m1_registration_budget as budget  # noqa: E402

ACCEPTED = registration.load(registration.FIXTURE / "registration.json")
# The accepted text. Changes to it must fail on their own, not only through the acceptance hash.
DOCUMENT = ACCEPTED | {"status": registration.STATUS, "acceptance": None, "execution_authorized": False}

ACCEPTED_LOAD = registration.load


class RegistrationTest(unittest.TestCase):
    def rejected(self, change, reason):
        document = copy.deepcopy(DOCUMENT)
        change(document)
        with self.assertRaisesRegex(ValueError, reason):
            registration.validate(document)

    def test_committed_registration_is_derived_from_its_evidence(self):
        self.assertEqual(registration.verify(for_execution=True), ACCEPTED)
        registration.validate(DOCUMENT)

    def test_execution_needs_maintainer_acceptance(self):
        with unittest.mock.patch.object(registration, "load", side_effect=lambda path: DOCUMENT
                                        if path.name == "registration.json" else ACCEPTED_LOAD(path)):
            with self.assertRaisesRegex(ValueError, "BLOCKED: no maintainer acceptance"):
                registration.verify(for_execution=True)
        with unittest.mock.patch.object(registration, "source_hash", return_value="0" * 64):
            with self.assertRaisesRegex(ValueError, "changed bound sources"):
                registration.verify(for_execution=True)
        changed = copy.deepcopy(ACCEPTED)
        changed["cases"][0]["stages"][1]["corrector"]["budget"]["east_m"] *= 1.01
        with self.assertRaisesRegex(ValueError, "acceptance of another registration"):
            registration.validate(changed)
        self.rejected(lambda d: d.update(execution_authorized=True), "without maintainer acceptance")
        self.rejected(lambda d: d.update(status="ACCEPTED", execution_authorized=True,
                                         acceptance={"maintainer": "x", "url": "x", "registration_sha256": "0" * 64}),
                      "acceptance of another registration")

    def test_case_inventory(self):
        self.rejected(lambda d: d["cases"].append(copy.deepcopy(d["cases"][0])), "duplicate case id")
        self.rejected(lambda d: d["cases"].pop(0), "wrong length")
        self.rejected(lambda d: d["cases"].pop(3), "crossing and noncrossing controls")
        self.rejected(lambda d: d["scope"].update(lanes=17), "wrong lane inventory")
        self.rejected(lambda d: d["cases"][0]["release"].update(lon_deg=-1.5), "release.lon_deg: changed value")
        self.rejected(lambda d: d["cases"][0]["manifest"].update(sha256="0" * 64), "manifest.sha256: changed value")

    def test_inputs(self):
        self.rejected(lambda d: d["cases"][1]["input_equivalence"].update(verdict="INPUT_EQUIVALENCE_NOT_DEMONSTRATED"),
                      "inputs are not equivalent")
        self.rejected(lambda d: d["cases"][1]["stages"][0].update(members=["1994102321", "1994102403"]), "changed value")
        self.rejected(lambda d: d["cases"][1]["support"].update(sha256="0" * 64), "support.sha256: changed value")
        self.rejected(lambda d: d["evidence"].pop("samples/candidate.f32"), "missing, extra or reordered fields")

    def test_stages(self):
        self.rejected(lambda d: d["cases"][2]["stages"].pop(3), "missing or duplicate step")
        self.rejected(lambda d: d["cases"][2]["stages"].pop(), "missing step")
        self.rejected(lambda d: d["cases"][2]["stages"][3].pop("predictor"), "missing predictor")
        self.rejected(lambda d: d["cases"][2]["stages"][3].update(epoch_s=0), "changed value")

    def test_budgets(self):
        def corrector(document):
            return document["cases"][0]["stages"][1]["corrector"]
        for value in (math.nan, math.inf, 0.0, -1.0, None):
            self.rejected(lambda d, v=value: corrector(d)["budget"].update(east_m=v), "not finite and positive")
        self.rejected(lambda d: corrector(d)["budget"].pop("east_m"), "wrong budget units")
        self.rejected(lambda d: corrector(d)["budget"].update(east_km=corrector(d)["budget"].pop("east_m")), "wrong budget units")
        self.rejected(lambda d: corrector(d)["budget"].update(east_m=100.0), "exceeds the scientific ceiling")
        self.rejected(lambda d: corrector(d)["budget"].update(east_m=corrector(d)["budget"]["east_m"] * 1.001),
                      "budget.east_m: changed value")
        self.rejected(lambda d: d["cases"][0]["scientific_ceiling"].update(east_m=1e9), "scientific_ceiling.east_m: changed value")

    def test_fate(self):
        self.rejected(lambda d: d["cases"][3]["fate"].update(exit=None), "crossing and noncrossing controls")
        self.rejected(lambda d: d["cases"][3]["fate"]["exit"].update(step=9), "unproven fate")
        self.rejected(lambda d: d["cases"][4]["fate"].update(exit={"step": 12, "stage": "corrector", "edge": "east"}),
                      "unproven fate")
        self.rejected(lambda d: d["cases"][3]["fate"]["final_mass_kg"].update(airborne=16), "changed value")

    def test_handoff_and_exclusions(self):
        self.rejected(lambda d: d["handoff"]["candidate"].pop("backend"), "missing, extra or reordered fields")
        self.rejected(lambda d: d["excluded_envelope"].pop(), "wrong length")
        self.rejected(lambda d: d["scope"]["grid_scales_per_m"].update(y_binary32="0x3816b62c"), "changed value")
        self.rejected(lambda d: d["bound_sources"].update({registration.BOUND_SOURCES[0]: "0" * 64}), "changed value")

    def test_missing_or_changed_evidence(self):
        files = registration.fixture_files()
        with self.assertRaisesRegex(ValueError, "missing evidence"):
            registration.fixture_files(registration.FIXTURE / "absent")
        short = files | {"fields/A.f32": files["fields/A.f32"][:-4]}
        with self.assertRaisesRegex(ValueError, "incomplete field extract"):
            registration.derive(short)
        values = registration.floats(files["samples/candidate.f32"])
        values[0] += 1.0
        with self.assertRaisesRegex(ValueError, "exceeds its rounding bound"):
            registration.derive(files | {"samples/candidate.f32": values.tobytes()})
        points = files["samples/points.bin"]
        with self.assertRaisesRegex(ValueError, "incomplete point list"):
            registration.derive(files | {"samples/points.bin": points[:-32]})


class BudgetTest(unittest.TestCase):
    """The recurrence on analytical fields with known behaviour."""

    HEIGHTS = [0.0, 100.0, 200.0, 300.0]
    SCALE = [180.0 / (0.25 * budget.EARTH_RADIUS_M * math.pi)] * 2
    COSINE = {"candidate_relative": 6e-7, "original_relative": 1e-7}
    PAD = (5e-5, 5e-5, 0.02)

    def fields(self, wind, shift=0.0, east=0):
        shape, origin = (8, 8, 4), (east, 10, 0)
        nodes = [(i, j, k) for k in range(4) for j in range(8) for i in range(8)]
        def table(offset):
            return {(m, c): [wind(*node)[c] + offset for node in nodes] for m in range(3) for c in range(3)}
        return budget.Fields(self.HEIGHTS, origin, shape, table(0.0), table(shift), self.SCALE)

    def rows(self, fields, release=(3.5, 13.5, 150.0), steps=3):
        return budget.case_budget(fields, release, steps, 900, 0, self.PAD, self.COSINE)

    def test_uniform_wind_accumulates_only_local_defects(self):
        rows = self.rows(self.fields(lambda i, j, k: (0.0, 5.0, 0.0)))
        last = rows[-1]["corrector"][1]
        self.assertAlmostEqual(last, sum(row["local_corrector"][1] for row in rows), delta=1e-6 * last)
        middle = sum(rows[-1]["corrector_box"][1]) / 2
        self.assertAlmostEqual(middle, 13.5 + 3 * 900 * 5.0 * self.SCALE[1], places=9)

    def test_error_grows_with_the_wind_gradient(self):
        calm = self.rows(self.fields(lambda i, j, k: (0.0, 5.0, 0.0)))
        shear = self.rows(self.fields(lambda i, j, k: (0.0, 5.0 + 0.8 * (j - 3), 0.0)))
        self.assertEqual([round(v, 9) for v in shear[0]["current_sampling"][1]["gradient"]], [0.0, 0.8, 0.0])
        self.assertGreater(shear[-1]["corrector"][1], calm[-1]["corrector"][1])

    def test_bound_contains_a_perturbed_candidate(self):
        """Integrate both fields in real arithmetic: the budget must contain their distance."""
        shift = 1e-3
        fields = self.fields(lambda i, j, k: (4.0 + 0.3 * j, 5.0 + 0.2 * i - 0.1 * j, 0.01 * k), shift)
        pad = (1e-3, 1e-3, 1.0)
        rows = budget.case_budget(fields, (3.5, 13.5, 150.0), 3, 900, 0, pad, self.COSINE)

        def step(table, q):
            def wind(p):
                return [budget.ideal(fields, table, 0, 0, p, c) for c in range(3)]
            def scale(y):
                return self.SCALE[0] / math.cos((y * 0.25 + 43.0) * budget.PI180)
            w0 = wind(q)
            p = [q[0] + 900 * w0[0] * scale(q[1]), q[1] + 900 * w0[1] * self.SCALE[1], q[2] + 900 * w0[2]]
            w1 = wind(p)
            return [p[0] + 450 * (w1[0] - w0[0]) * scale(p[1]), p[1] + 450 * (w1[1] - w0[1]) * self.SCALE[1],
                    p[2] + 450 * (w1[2] - w0[2])]
        a = b = (3.5, 13.5, 150.0)
        for row in rows:
            a, b = step(fields.original, a), step(fields.candidate, b)
            for axis in range(3):
                self.assertLessEqual(abs(a[axis] - b[axis]), row["corrector"][axis])
                self.assertGreater(abs(a[axis] - b[axis]), 0.2 * row["corrector"][axis])

    def test_boundaries_fail_closed(self):
        still = self.fields(lambda i, j, k: (0.0, 0.0, 0.0), east=57)
        with self.assertRaisesRegex(ValueError, "leaves the horizontal grid"):
            self.rows(still, (63.99998, 13.5, 150.0))
        with self.assertRaisesRegex(ValueError, "ground"):
            self.rows(self.fields(lambda i, j, k: (0.0, 0.0, -0.2)))
        with self.assertRaisesRegex(ValueError, "outside the support"):
            self.rows(self.fields(lambda i, j, k: (0.0, 60.0, 0.0)))
        fast = self.fields(lambda i, j, k: (20.0, 0.0, 0.0), east=57)
        self.assertEqual(self.rows(fast, (63.5, 13.5, 150.0))[-1]["exit"], "east_predictor")

    def test_analysis_time_ends_the_pair(self):
        with self.assertRaisesRegex(ValueError, "across a member time"):
            budget.case_budget(self.fields(lambda i, j, k: (0.0, 0.0, 0.0)), (3.5, 13.5, 150.0), 1, 900, 10200, self.PAD, self.COSINE)


if __name__ == "__main__":
    unittest.main()
