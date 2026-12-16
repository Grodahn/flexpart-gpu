#!/usr/bin/env python3
"""Offline lock for the #302 external CDO qualification of native ICON-EU.

No download, no CDO, no GRIB or NetCDF decoding: the tests read the committed
decision, evidence, matrix, contract and handoff manifest. They check the
hash bindings, the v3 request expansion and fetch retry behaviour, the target
grid against the withdrawn export geometry of #230, the pre-registered
evidence invariants, the carry-over coverage and the fail-closed handoff
validator.

Run: ``python -I scripts/provider/test_icon_eu_cdo_302.py``.
"""

import copy
import hashlib
import json
import os
import sys
import unittest
import urllib.error
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)

import icon_eu_cdo_302_handoff as handoff  # noqa: E402
import icon_eu_fetch as fetch  # noqa: E402

FIXTURE = os.path.join(ROOT, "fixtures", "meteorology", "icon-eu-cdo-302-v1")
CARRY_OVER_ISSUES = (230, 231, 232, 233, 234, 235, 240, 242, 243, 244, 303)
VERDICTS = ("CARRIES_OVER", "REQUIRES_RE_EVIDENCE", "SUPERSEDED")
LAYERS = ("general_semantics", "native_icon_product", "withdrawn_lat_lon_product", "cdo_transformed_product")
LEGACY_230_GEOMETRY = {"nx": 1377, "ny": 657, "xlon0": -23.5, "ylat0": 29.5, "dx": 0.0625, "dy": 0.0625}
LEGACY_230_GEOMETRY_KEYS = ("nx", "ny", "xlon0_deg", "ylat0_deg", "dx_deg", "dy_deg")


def load(name):
    with open(os.path.join(FIXTURE, name), encoding="utf-8") as handle:
        return json.load(handle)


def sha256_lf(relative):
    with open(os.path.join(ROOT, relative), "rb") as handle:
        return hashlib.sha256(handle.read().replace(b"\r\n", b"\n")).hexdigest()


def target_definition():
    values = {}
    with open(os.path.join(FIXTURE, "target-grid-legacy-0p0625.txt"), encoding="utf-8") as handle:
        for line in handle:
            line = line.split("#", 1)[0].strip()
            if "=" in line:
                key, value = (part.strip() for part in line.split("=", 1))
                values[key] = value
    return values


class HashBindings(unittest.TestCase):
    """The decision binds every committed artifact by its LF hash."""

    def test_decision_binds_artifacts(self):
        decision = load("decision.json")
        self.assertEqual(decision["schema"], "flexpart-gpu.icon-eu-cdo-302-decision")
        self.assertTrue(decision["bindings"])
        for relative, digest in decision["bindings"].items():
            self.assertEqual(sha256_lf(relative), digest, relative)

    def test_manifest_binds_contract_matrix_and_evidence(self):
        manifest = load("handoff-manifest.json")
        prefix = "fixtures/meteorology/icon-eu-cdo-302-v1/"
        self.assertEqual(manifest["contract_sha256_lf"], sha256_lf(prefix + "handoff-manifest-contract.json"))
        self.assertEqual(manifest["field_operator_matrix_sha256_lf"], sha256_lf(prefix + "field-operator-matrix.json"))
        self.assertEqual(manifest["evidence_sha256_lf"], sha256_lf(prefix + "evidence.json"))
        self.assertEqual(manifest["tool"]["dockerfile_sha256_lf"], sha256_lf("docker/Dockerfile.cdo"))
        self.assertEqual(manifest["tool"]["conda_lock_sha256_lf"], sha256_lf("docker/cdo/conda-linux-64.lock"))


class RetrievalTooling(unittest.TestCase):
    """Version 3 adds model levels; version 2 stays single-level; transport retries are bounded."""

    def test_v3_request_expands_to_the_manifest(self):
        expanded = {(url, path.replace(os.sep, "/")) for url, path in fetch.expand_request(load("sample-request.json"))}
        listed = {(item["url"], item["path"]) for item in load("retrieval-manifest.json")["files"]}
        self.assertEqual(len(expanded), 753)
        self.assertEqual(expanded, listed)

    def test_v3_model_level_url_layout(self):
        request = load("sample-request.json")
        url, path = next(entry for entry in fetch.expand_request(request) if "/lvt1/150/lv1/74/" in entry[0]
                         and "/T/" in entry[0])
        self.assertTrue(url.endswith("/T/lvt1/150/lv1/74/r/2026-12-16T00%3A00/s/PT006H00M.grib2"), url)
        self.assertEqual(path.replace(os.sep, "/"), "2026121600/T/L074/PT006H00M.grib2")

    def test_v3_rejects_malformed_model_level_groups(self):
        request = load("sample-request.json")
        group = next(g for g in request["groups"] if g["kind"] == "model-level")
        for mutation in ({"level_type": 100}, {"levels": None}, {"levels": [0]}):
            bad = dict(request, groups=[dict(group, **mutation)])
            with self.assertRaises(fetch.FetchError, msg=mutation):
                fetch.expand_request(bad)

    def test_v2_still_rejects_model_level_groups(self):
        request = load("sample-request.json")
        group = next(g for g in request["groups"] if g["kind"] == "model-level")
        with self.assertRaises(fetch.FetchError):
            fetch.expand_request(dict(request, version=2, groups=[group]))

    def test_transport_errors_retry_and_http_errors_do_not(self):
        class Response:
            status = 200
            headers = {"Content-Length": "2", "Last-Modified": "x"}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self):
                return b"ok"

        calls = []

        def flaky(url, timeout):
            calls.append(url)
            if len(calls) < 3:
                raise urllib.error.URLError(ConnectionResetError(10054, "reset"))
            return Response()

        with mock.patch.object(fetch.urllib.request, "urlopen", flaky), mock.patch.object(fetch.time, "sleep"):
            self.assertEqual(fetch.download("u", attempts=4), (b"ok", "x"))
        self.assertEqual(len(calls), 3)

        def always_reset(url, timeout):
            raise urllib.error.URLError(TimeoutError("timed out"))

        with mock.patch.object(fetch.urllib.request, "urlopen", always_reset), \
                mock.patch.object(fetch.time, "sleep"), self.assertRaises(fetch.FetchError):
            fetch.download("u", attempts=2)

        http_calls = []

        def not_found(url, timeout):
            http_calls.append(url)
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)

        with mock.patch.object(fetch.urllib.request, "urlopen", not_found), \
                mock.patch.object(fetch.time, "sleep"), self.assertRaises(fetch.FetchError):
            fetch.download("u", attempts=4)
        self.assertEqual(len(http_calls), 1)


class TargetGrid(unittest.TestCase):
    """The pinned target reproduces the withdrawn export geometry of #230."""

    def test_definition_equals_the_230_geometry(self):
        grid = target_definition()
        self.assertEqual(grid["gridtype"], "lonlat")
        self.assertEqual(int(grid["xsize"]), LEGACY_230_GEOMETRY["nx"])
        self.assertEqual(int(grid["ysize"]), LEGACY_230_GEOMETRY["ny"])
        self.assertEqual(float(grid["xfirst"]), LEGACY_230_GEOMETRY["xlon0"])
        self.assertEqual(float(grid["yfirst"]), LEGACY_230_GEOMETRY["ylat0"])
        self.assertEqual(float(grid["xinc"]), LEGACY_230_GEOMETRY["dx"])
        self.assertEqual(float(grid["yinc"]), LEGACY_230_GEOMETRY["dy"])
        contract = load("handoff-manifest-contract.json")["target_grid"]
        self.assertEqual((contract["nx"], contract["ny"], contract["xfirst_deg"], contract["yfirst_deg"],
                          contract["increment_deg"]), (1377, 657, -23.5, 29.5, 0.0625))
        with open(os.path.join(ROOT, "fixtures", "meteorology", "icon-eu-audit-v1", "provider-contract.json"),
                  encoding="utf-8") as handle:
            canonical = json.load(handle)["grid"]["canonical_horizontal_grid"]
        self.assertEqual({key: canonical[key] for key in LEGACY_230_GEOMETRY_KEYS},
                         {key: LEGACY_230_GEOMETRY[key.replace("_deg", "")] for key in LEGACY_230_GEOMETRY_KEYS})
        self.assertEqual(load("decision.json")["target_grid"]["canonical_horizontal_grid"],
                         {key: canonical[key] for key in canonical if key != "periodic_x"})

    def test_cdo_output_axes_equal_the_definition(self):
        target = load("evidence.json")["target"]
        self.assertTrue(target["lon_bitwise_definition"])
        self.assertTrue(target["lat_bitwise_definition"])
        self.assertTrue(target["lat_ascending"])
        self.assertEqual((target["lon_count"], target["lat_count"]), (1377, 657))


class EvidenceInvariants(unittest.TestCase):
    """Pre-registered policies of the research note hold in the committed evidence."""

    @classmethod
    def setUpClass(cls):
        cls.evidence = load("evidence.json")

    def test_no_problems_and_all_messages_verified(self):
        evidence = self.evidence
        self.assertEqual(evidence["problems"], [])
        rows = evidence["messages"]
        self.assertEqual(len(rows), 753)
        for row in rows:
            self.assertTrue(row["decoders_identical"], row["path"])
            grid = row["identity"]["grid"]
            if row["field"] in ("ELAT", "ELON"):
                self.assertEqual(grid[:4], [101, 1154162, 62, 3])
                self.assertNotIn("nn_output_sha256", row)
                continue
            self.assertEqual(grid, [101, 768608, 62, 1, "832c1507fbc73eb384139890094d2c60"], row["path"])
            self.assertTrue(row["nn_bitwise_native"], row["path"])
            self.assertEqual(row["nn_missing"], 0, row["path"])

    def test_admitted_weights_and_coverage(self):
        weights = self.evidence["weights_coverage"]
        self.assertEqual(weights["target_points"], 1377 * 657)
        self.assertEqual(weights["target_points_outside_native_cells"], 0)
        self.assertEqual(weights["nn"]["links"], 1377 * 657)
        self.assertEqual(weights["nn"]["independent_nearest_mismatches_not_ties"], 0)
        self.assertEqual(weights["nn"]["targets_with_one_link"], 1377 * 657)
        self.assertTrue(weights["nn"]["weights_exactly_one"])
        probe = weights["probe"]
        self.assertGreater(probe["nn_dwd_gennn"]["filled_outside_domain"], 0)  # DWD gennn extrapolates
        self.assertGreater(probe["nn"]["filled_outside_domain"], 0)  # extrapolate=false is no guard
        self.assertTrue(weights["legacy_target_dwd_gennn_bitwise_nn"])

    def test_repeat_is_bitwise(self):
        repeat = self.evidence["repeat"]
        self.assertTrue(repeat["same_output_set"])
        self.assertTrue(repeat["same_cdo_version"] and repeat["same_image"])
        self.assertEqual(repeat["differing_outputs"] - repeat["differing_but_values_bitwise_identical"], 0)
        for name, item in repeat["weights_content"].items():
            self.assertTrue(item["repeat_content_identical"], name)

    def test_target_never_selects_nest_boundary_rows(self):
        self.assertEqual(self.evidence["boundary_zone"]["target_points_in_boundary_rows_1_4"], 0)


class CarryOver(unittest.TestCase):
    """Every named issue has one verdict and the four layers."""

    def test_carry_over_matrix_is_complete(self):
        decision = load("decision.json")
        rows = {row["issue"]: row for row in decision["carry_over"]}
        self.assertEqual(sorted(rows), sorted(CARRY_OVER_ISSUES))
        for issue, row in rows.items():
            self.assertIn(row["verdict"], VERDICTS, issue)
            for layer in LAYERS:
                self.assertTrue(row["layers"].get(layer), (issue, layer))
                self.assertIn(row["layers"][layer]["verdict"], VERDICTS + ("NOT_APPLICABLE",), (issue, layer))
            self.assertTrue(row["evidence"], issue)

    def test_open_issues_stay_open(self):
        decision = load("decision.json")
        self.assertEqual(decision["closes"], [302])
        for issue in (240, 243, 303, 32, 12):
            self.assertIn(issue, decision["remain_open"])


class Handoff(unittest.TestCase):
    """The committed manifest is valid and every contract violation is rejected."""

    @classmethod
    def setUpClass(cls):
        cls.manifest = load("handoff-manifest.json")

    def mutated(self, change):
        manifest = copy.deepcopy(self.manifest)
        change(manifest)
        return handoff.validate(manifest)

    def test_committed_manifest_is_valid_and_rebuilds(self):
        self.assertEqual(handoff.validate(self.manifest), [])
        rebuilt = handoff.build(load("evidence.json"), load("handoff-manifest-contract.json"),
                                load("field-operator-matrix.json"))
        self.assertEqual(rebuilt, self.manifest)

    def test_rejects_mixed_cycles(self):
        def change(manifest):
            manifest["outputs"][0]["reference_time"] = "2026-12-15T18:00:00Z"
        self.assertTrue(any("mixed runs" in error for error in self.mutated(change)))

    def test_rejects_wrong_grid_identity(self):
        def change(manifest):
            manifest["outputs"][0]["grid"][4] = "0" * 32
        self.assertTrue(any("native grid" in error for error in self.mutated(change)))

    def test_rejects_weights_mismatch(self):
        def change(manifest):
            manifest["outputs"][0]["weights_content_sha256"] = "0" * 64
        self.assertTrue(any("weights hash" in error for error in self.mutated(change)))

    def test_rejects_non_admitted_method(self):
        for method in ("con", "nn_dwd_gennn"):
            def change(manifest, method=method):
                manifest["outputs"][0]["method"] = method
            self.assertTrue(any("non-admitted method" in error for error in self.mutated(change)), method)

    def test_rejects_non_admitted_operator(self):
        def change(manifest):
            manifest["weights"][0]["operator"] = "gennn,<target>"
        self.assertTrue(any("admitted NN set" in error for error in self.mutated(change)))

    def test_rejects_missing_values_and_non_native_values(self):
        def missing(manifest):
            manifest["outputs"][0]["output_missing"] = 3
        def altered(manifest):
            manifest["outputs"][0]["output_values_nn_identical"] = False
        self.assertTrue(any("missing values" in error for error in self.mutated(missing)))
        self.assertTrue(any("source-cell values" in error for error in self.mutated(altered)))

    def test_rejects_edge_located_sources(self):
        def change(manifest):
            entry = copy.deepcopy(manifest["outputs"][0])
            entry.update(field="ELAT", level=None, step_h=0)
            manifest["outputs"].append(entry)
        errors = self.mutated(change)
        self.assertTrue(any("forbids transformation" in error for error in errors))

    def test_rejects_duplicates_other_targets_and_tools(self):
        def duplicate(manifest):
            manifest["outputs"].append(copy.deepcopy(manifest["outputs"][0]))
        def target(manifest):
            manifest["target_grid"]["definition_sha256_lf"] = "0" * 64
        def tool(manifest):
            manifest["tool"]["cdo_version"] = "Climate Data Operators version 2.5.0"
        def contract(manifest):
            manifest["contract_sha256_lf"] = "0" * 64
        self.assertTrue(any("duplicate" in error for error in self.mutated(duplicate)))
        self.assertTrue(any("containment" in error for error in self.mutated(target)))
        self.assertTrue(any("CDO version" in error for error in self.mutated(tool)))
        self.assertTrue(any("contract hash" in error for error in self.mutated(contract)))

    def test_rejects_changed_processing_order(self):
        def change(manifest):
            manifest["processing_order"]["accumulated_precipitation"] = ["#232 closure", "nn remap"]
        self.assertTrue(any("processing_order" in error for error in self.mutated(change)))

    def test_rejects_empty_manifest(self):
        self.assertTrue(handoff.validate({}))


if __name__ == "__main__":
    unittest.main()
