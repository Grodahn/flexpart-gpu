#!/usr/bin/env python3
"""Offline lock for the #244 dapoly point-reconstruction decision and oracle evidence.

No download, no GRIB decoding and no container: the tests read the committed
decision, evidence and manifests. They check hash bindings, re-derive the
temporal classes from the octet-verified schedule, compare every pinned
``dapoly`` output with its analytical expectation, check the pinned
``deacc_fluxes`` edge records and the message-level error bound, and replay
the frozen cell transcript. With ``FLEX_EXTRACT_GIT`` pointing at a flex_extract
clone, the frozen cell means are re-run through the unmodified pinned
``dapoly`` and must reproduce the recorded outputs bitwise.

Run: ``python -I scripts/provider/test_icon_eu_flux_points_244.py``.
"""

import hashlib
import json
import math
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)

FIXTURE = os.path.join(ROOT, "fixtures", "meteorology", "icon-eu-flux-points-244-v1")
DECISION = os.path.join(FIXTURE, "decision.json")
EVIDENCE = os.path.join(FIXTURE, "evidence.json")
FLUX_233_DECISION = os.path.join(ROOT, "fixtures", "meteorology", "icon-eu-flux-233-v1", "decision.json")
FIELDS = ("ASHFL_S", "ASOB_S", "AUMFL_S", "AVMFL_S")
SIGN = {"ASHFL_S": -1.0, "ASOB_S": 1.0, "AUMFL_S": 1.0, "AVMFL_S": 1.0}
FLEX_EXTRACT_PIN = "e0005c99ac81d12faa45a8ff799debbd592b0dc0"
DISAGGREGATION_BLOB = "12ec74a7ee4cc0d0fe4555406160fcd7b4b9945e"
# Relative float64 evaluation slack for comparing exact-arithmetic expectations.
ANALYTICAL_RELATIVE_SLACK = 64 * 2.0 ** -52
# Five-point coefficients of t_j * A_j (independent derivation, see the note).
AVERAGE_COEFFICIENTS = (1.0 / 12.0, -8.0 / 12.0, 0.0, 8.0 / 12.0, -1.0 / 12.0)


def canonical_sha256(path):
    with open(path, "rb") as handle:
        return hashlib.sha256(handle.read().replace(b"\r\n", b"\n")).hexdigest()


def load(path):
    with open(path, "rb") as handle:
        return json.loads(handle.read())


def expected_class(steps, boundary, complete_cycle=True):
    """Independent restatement of the #244 boundary rule over a published schedule."""
    index = steps.index(boundary)
    if not complete_cycle and (index < 2 or index >= len(steps) - 2):
        return "outside_sample_window"
    if boundary == 0:
        return "run_start"
    if index == 1:
        return "first_boundary"
    if index >= len(steps) - 2:
        return "last_boundaries"
    window = steps[index - 2:index + 3]
    if len({b - a for a, b in zip(window, window[1:])}) != 1:
        return "cadence_change"
    return "interior_uniform"


class DecisionBindings(unittest.TestCase):
    def setUp(self):
        self.decision = load(DECISION)
        self.evidence = load(EVIDENCE)

    def test_hashes_bind_evidence_inputs_and_233(self):
        bindings = self.decision["evidence"]
        self.assertEqual(canonical_sha256(EVIDENCE), bindings["evidence_sha256"])
        for key, name in (("flux_manifest_sha256", "retrieval-manifest.json"),
                          ("coordinates_manifest_sha256", "coordinates-manifest.json"),
                          ("flux_request_sha256", "sample-request.json"),
                          ("coordinates_request_sha256", "coordinates-request.json")):
            self.assertEqual(canonical_sha256(os.path.join(FIXTURE, name)), bindings[key], key)
        self.assertEqual(canonical_sha256(FLUX_233_DECISION), self.decision["inputs_from_233"]["decision_sha256"])
        real = self.evidence["real"]["inputs"]
        self.assertEqual(real["flux_manifest_sha256"], bindings["flux_manifest_sha256"])
        self.assertEqual(real["flux_request_sha256"], bindings["flux_request_sha256"])
        self.assertEqual(real["coordinates"]["manifest_sha256"], bindings["coordinates_manifest_sha256"])
        self.assertEqual(real["coordinates"]["request_sha256"], bindings["coordinates_request_sha256"])
        self.assertEqual(canonical_sha256(os.path.join(HERE, "icon_eu_flux_points_244.py")),
                         self.evidence["script_sha256"])

    def test_pinned_routine_identity(self):
        flex = self.evidence["flex_extract"]
        self.assertEqual(flex["pinned_commit"], FLEX_EXTRACT_PIN)
        self.assertEqual(flex["blobs"]["Source/Python/Mods/disaggregation.py"], DISAGGREGATION_BLOB)
        self.assertEqual(self.decision["oracle"]["disaggregation_source_sha256"],
                         flex["disaggregation_source_sha256"])
        self.assertEqual(self.decision["oracle"]["image_id"], self.evidence["environment"]["image_id"])

    def test_every_message_matches_manifest_and_both_decoders(self):
        manifest = {item["path"]: item["grib2_sha256"]
                    for item in load(os.path.join(FIXTURE, "retrieval-manifest.json"))["files"]}
        messages = self.evidence["real"]["messages"]
        self.assertEqual(len(messages), len(manifest))
        for message in messages:
            path = f"{message['cycle']}/{message['variable']}/PT{message['step_h']:03d}H00M.grib2"
            self.assertEqual(message["grib2_sha256"], manifest[path], path)
            self.assertEqual(message["decoder_max_abs_difference"], 0.0, path)

    def test_schedules_are_the_published_octet_steps(self):
        schedules = self.evidence["real"]["schedules"]
        self.assertEqual(schedules["2026121500"], list(range(0, 79)) + list(range(81, 121, 3)))
        self.assertEqual(schedules["2026121503"], list(range(28, 37)))
        self.assertEqual(self.decision["observed_schedules"]["2026121500"], schedules["2026121500"])

    def test_schedules_match_frozen_dwd_listings(self):
        """Absent leads (79, 80, 82, 83 h ...) come from listings, not from the request."""
        path = os.path.join(FIXTURE, "schedule-listings.json")
        self.assertEqual(self.decision["evidence"]["schedule_listings_sha256"], canonical_sha256(path))
        listings = load(path)["listings"]
        main = self.evidence["real"]["schedules"]["2026121500"]
        intermediate = self.evidence["real"]["schedules"]["2026121503"]
        seen = {"main": set(), "intermediate": set()}
        for listing in listings:
            self.assertEqual({listing["field"]}, {listing["field"]} & set(FIELDS))
            hour = int(listing["cycle"][8:10])
            if hour % 6 == 0:
                self.assertEqual(listing["steps_h"], main, listing["url"])
                seen["main"].add((listing["cycle"], listing["field"]))
            else:
                self.assertEqual(listing["steps_h"], list(range(0, 52)), listing["url"])
                self.assertTrue(set(intermediate) <= set(listing["steps_h"]))
                seen["intermediate"].add((listing["cycle"], listing["field"]))
        for kind, pairs in seen.items():
            self.assertEqual({field for _, field in pairs}, set(FIELDS), kind)
            self.assertGreaterEqual(len({cycle for cycle, _ in pairs}), 2, kind)


class SyntheticOracle(unittest.TestCase):
    def setUp(self):
        self.rows = {row["id"]: row for row in load(EVIDENCE)["synthetic"]}

    def test_pinned_outputs_match_analytical_expectations(self):
        for case_id, row in self.rows.items():
            if case_id.startswith("unequal"):
                continue
            scale = max([abs(v) for v in row["means"]] + [abs(row["analytical_expectation"]), 1.0])
            self.assertLessEqual(abs(row["pinned_output"] - row["analytical_expectation"]),
                                 ANALYTICAL_RELATIVE_SLACK * scale, case_id)

    def test_quartic_truncation_and_sinusoid_gain(self):
        for delta in (1, 3):
            self.assertAlmostEqual(self.rows[f"quartic_dt{delta}h"]["analytical_expectation"],
                                   -0.8 * delta ** 4, places=12)
        for delta in (1, 3, 6):
            x = 2 * math.pi * delta / 24.0
            gain = (8 * math.sin(x) - math.sin(2 * x)) / (6 * x)
            self.assertLess(abs(gain - (1 - x ** 4 / 30)), x ** 6 / 100)

    def test_unequal_intervals_break_linear_exactness(self):
        row = self.rows["unequal_1_1_3_3h_linear_control"]
        self.assertAlmostEqual(row["pinned_output"] - row["analytical_expectation"], 1.0 / 3.0, places=12)

    def test_overshoot_extremes(self):
        self.assertAlmostEqual(self.rows["plateau"]["pinned_output"], 400.0 * 7 / 6, places=9)
        self.assertAlmostEqual(self.rows["valley"]["pinned_output"], -400.0 / 6, places=9)
        self.assertAlmostEqual(self.rows["step_up_late"]["pinned_output"], -400.0 / 12, places=9)


class DeaccFluxesEdges(unittest.TestCase):
    def setUp(self):
        self.trace = load(EVIDENCE)["deacc_fluxes"]

    def check_uniform(self, name, delta, last):
        records = self.trace[name]["edge_records"]
        for param in (146, 176, 180, 181):
            rows = {r["label_h"]: r for r in records if r["paramId"] == param}
            self.assertEqual(sorted(rows), list(range(0, last + 1, delta)), name)
            self.assertEqual((rows[0]["identity"], rows[0]["interval_h"]), ("interval_mean", [0, delta]))
            first = rows[delta]
            self.assertEqual((first["identity"], first["dapoly_centre_h"]), ("dapoly_result", delta))
            self.assertIsNone(first["dapoly_input_intervals_h"][0], "fabricated zero before run start")
            for label in range(2 * delta, last - delta, delta):
                self.assertEqual((rows[label]["identity"], rows[label]["dapoly_centre_h"]),
                                 ("dapoly_result", label))
                self.assertNotIn(None, rows[label]["dapoly_input_intervals_h"])
            self.assertEqual((rows[last - delta]["identity"], rows[last - delta]["dapoly_centre_h"]),
                             ("dapoly_result", last - 2 * delta), "second-to-last is a shifted duplicate")
            self.assertEqual((rows[last]["identity"], rows[last]["interval_h"]),
                             ("interval_mean", [last - delta, last]))

    def test_hourly_edges(self):
        self.check_uniform("hourly", 1, 12)

    def test_three_hourly_edges(self):
        self.check_uniform("three_hourly", 3, 24)

    def test_mixed_cadence_is_mislabelled_and_misscaled(self):
        variant = self.trace["mixed_cadence_control"]
        rows = {r["label_h"]: r for r in variant["edge_records"] if r["paramId"] == 146}
        self.assertEqual(rows[7]["dapoly_centre_h"], 5)
        self.assertEqual(rows[10]["dapoly_centre_h"], 6)
        true_mean = variant["interval_means"]["SSHF"]["0"][6]
        calls = [c for c in variant["dapoly_calls"] if c["caller"]["paramId"] == 146
                 and c["caller"]["read_step_h"] == 9]
        self.assertAlmostEqual(calls[0]["inputs"][3][0] / true_mean, 3.0, places=5)


class RealDataPoints(unittest.TestCase):
    def setUp(self):
        self.decision = load(DECISION)
        self.evidence = load(EVIDENCE)
        self.real = self.evidence["real"]
        self.errors = {(m["cycle"], m["variable"], m["step_h"]): m["packing_error_bound"]
                       for m in self.real["messages"]}

    def test_classes_are_rederived_from_the_schedule(self):
        schedules = self.real["schedules"]
        for row in self.real["points"]:
            steps = schedules[row["cycle"]]
            self.assertEqual(row["class"], expected_class(steps, row["boundary_h"], row["cycle"] == "2026121500"),
                             (row["cycle"], row["boundary_h"]))
        main = schedules["2026121500"]
        admitted = [t for t in main if expected_class(main, t) == "interior_uniform"]
        self.assertEqual(admitted, list(range(2, 77)) + list(range(84, 115, 3)))
        self.assertEqual(self.decision["main_cycle_admitted_boundaries_h"], admitted)

    def test_point_bound_is_message_level_and_below_naive(self):
        for row in self.real["points"]:
            if row["class"] != "interior_uniform":
                continue
            stencil = row["stencil_steps_h"]
            errors = [self.errors[(row["cycle"], row["field"], s)] for s in stencil]
            bound = sum(abs(c) * t * e for c, t, e in zip(AVERAGE_COEFFICIENTS, stencil, errors)) / (
                stencil[1] - stencil[0])
            self.assertAlmostEqual(row["point_bound"], bound, delta=1e-12 * max(bound, 1.0))
            self.assertLessEqual(row["point_bound"], row["naive_interval_weight_bound"] * (1 + 1e-12))
            self.assertLessEqual(row["point_bound"], max(row["interval_bounds"]) * (1 + 1e-12))

    def test_sign_and_stress_order(self):
        for row in self.real["points"]:
            if row["class"] != "interior_uniform":
                continue
            if row["field"] == "ASHFL_S":
                self.assertTrue(row["negation_commutes_bitwise"])
            if row["field"] == "AVMFL_S":
                self.assertIn("stress_magnitude", row)

    def test_point_rows_are_complete(self):
        common = {"output_sha256_f8le", "point_bound", "interval_bounds", "naive_interval_weight_bound",
                  "stencil_steps_h", "fraction_correction_within_point_bound"}
        extra = {"ASHFL_S": {"negation_commutes_bitwise"}, "AUMFL_S": set(), "AVMFL_S": {"stress_magnitude"},
                 "ASOB_S": {"night_stencil_cells", "night_stencil_beyond_point_bound_cells",
                            "night_stencil_max_abs_over_point_bound", "max_abs_difference_clip_before_dapoly",
                            "below_minus_point_bound_outside_night_stencil"}}
        expected_counts = {"2026121500": 86, "2026121503": 5}
        for field in FIELDS:
            for cycle, count in expected_counts.items():
                rows = [r for r in self.real["points"] if r["field"] == field and r["cycle"] == cycle
                        and r["class"] == "interior_uniform"]
                self.assertEqual(len(rows), count, (field, cycle))
                for row in rows:
                    self.assertLessEqual(common | extra[field], set(row), (field, cycle, row["boundary_h"]))
            classes = {r["class"] for r in self.real["points"] if r["field"] == field and r["cycle"] == "2026121500"}
            self.assertEqual(classes, {"run_start", "first_boundary", "interior_uniform", "cadence_change",
                                       "last_boundaries"}, field)

    def test_asob_night_points_within_propagated_bound(self):
        summary = self.decision["real_data_findings"]["asob_night_stencil_points_beyond_point_bound"]
        rows = [r for r in self.real["points"] if r["field"] == "ASOB_S" and r["class"] == "interior_uniform"]
        self.assertEqual(len(rows), 91)
        for row in rows:
            self.assertGreater(row["night_stencil_cells"], 0, row["boundary_h"])
            self.assertLessEqual(row["night_stencil_max_abs_over_point_bound"], 1.0, row["boundary_h"])
            self.assertEqual(row["night_stencil_beyond_point_bound_cells"], 0, row["boundary_h"])
        self.assertEqual(summary, 0)

    def test_frozen_cells_replay_through_pinned_dapoly(self):
        """The only re-execution of the original routine, incl. frozen cadence-change points."""
        if not os.environ.get("FLEX_EXTRACT_GIT"):
            self.skipTest("FLEX_EXTRACT_GIT is unset: pinned dapoly replay NOT run")
        import numpy  # noqa: PLC0415
        from icon_eu_flux_points_244 import load_pinned_dapoly  # noqa: PLC0415
        pinned, _ = load_pinned_dapoly(os.environ["FLEX_EXTRACT_GIT"])
        self._replay_cells(lambda window: float(pinned([numpy.array([m]) for m in window])[0]))

    def test_frozen_cells_replay(self):
        self._replay_cells(None)

    def _replay_cells(self, pinned):
        replayed = 0
        for name, cell in self.real["cells"].items():
            for cycle, fields in cell["series"].items():
                for field in FIELDS:
                    series = fields[field]
                    steps, averages = series["steps_h"], series["averages"]
                    means = [SIGN[field] * (b * ab - a * aa) / (b - a)
                             for a, b, aa, ab in zip(steps, steps[1:], averages, averages[1:])]
                    self.assertEqual(means, series["canonical_interval_means"], (name, cycle, field))
                    for boundary, value in series["pinned_points"].items():
                        index = steps.index(int(boundary))
                        window = means[index - 2:index + 2]
                        if pinned is not None:
                            self.assertEqual(pinned(window), value, (name, cycle, field, boundary))
                            replayed += 1
                        if len({b - a for a, b in zip(steps[index - 2:index + 3], steps[index - 1:index + 3])}) == 1:
                            # Consistency with the five-point form; not an oracle.
                            delta = steps[index] - steps[index - 1]
                            five = SIGN[field] * sum(
                                c * t * a for c, t, a in zip(AVERAGE_COEFFICIENTS, steps[index - 2:index + 3],
                                                             averages[index - 2:index + 3])) / delta
                            self.assertAlmostEqual(value, five, delta=1e-9 * max(1.0, abs(five)))
        if pinned is not None:
            self.assertGreater(replayed, 0)


class RetrievalTooling(unittest.TestCase):
    """The v2 request expands to exactly the manifested URLs; the octet reader knows 3.101."""

    def test_v2_requests_expand_to_the_manifest(self):
        import icon_eu_fetch as fetch  # noqa: PLC0415
        for request, manifest in (("sample-request.json", "retrieval-manifest.json"),
                                  ("coordinates-request.json", "coordinates-manifest.json")):
            expanded = {(url, path.replace(os.sep, "/"))
                        for url, path in fetch.expand_request(load(os.path.join(FIXTURE, request)))}
            listed = {(f["url"], f["path"]) for f in load(os.path.join(FIXTURE, manifest))["files"]}
            self.assertEqual(expanded, listed, request)

    def test_layout_and_version_must_agree(self):
        import icon_eu_fetch as fetch  # noqa: PLC0415
        request = load(os.path.join(FIXTURE, "sample-request.json"))
        for mutation in ({"layout": "legacy"}, {"version": 1}):
            with self.assertRaises(fetch.FetchError):
                fetch.expand_request(dict(request, **mutation))
        with self.assertRaises(fetch.FetchError):
            fetch.expand_request(dict(request, groups=[dict(request["groups"][0], kind="model-level")]))

    def test_unstructured_grid_identity_is_read_from_octets(self):
        import icon_eu_grib2_sections as sections  # noqa: PLC0415
        uuid = bytes.fromhex("832c1507fbc73eb384139890094d2c60")
        section = (35).to_bytes(4, "big") + bytes([3, 0]) + (768608).to_bytes(4, "big") + bytes([0, 0]) \
            + (101).to_bytes(2, "big") + bytes([6]) + (62).to_bytes(3, "big") + bytes([1]) + uuid
        grid = sections.parse_grid(section)
        self.assertEqual(grid, {"number_of_points": 768608, "template": 101, "shape_of_earth": 6,
                                "number_of_grid_used": 62, "number_of_grid_in_reference": 1,
                                "uuid_of_horizontal_grid": uuid.hex()})
        with self.assertRaises(sections.SectionError):
            sections.parse_grid(section[:12] + (102).to_bytes(2, "big") + section[14:])


class VerdictMatrix(unittest.TestCase):
    def test_only_interior_uniform_boundaries_are_admitted(self):
        decision = load(DECISION)
        for field in decision["fields"]:
            verdicts = field["instantaneous_by_class"]
            self.assertEqual({k for k, v in verdicts.items() if v.startswith("ADMISSIBLE")}, {"interior_uniform"},
                             field["source"])
            self.assertEqual(field["interval_mean_verdict"], "ADMISSIBLE_WITH_PROVEN_TRANSFORMATION")
        self.assertTrue(decision["follow_up_issues"])


if __name__ == "__main__":
    unittest.main()
