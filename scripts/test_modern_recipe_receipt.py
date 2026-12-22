#!/usr/bin/env python3
"""Offline checks and negative controls of the #415 recipe receipt."""

import copy
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent / "corpus"))
sys.path.insert(0, str(Path(__file__).resolve().parent / "precipitation"))

import check_met_c_11_2 as met_c  # noqa: E402
import m1_reference_11_2 as m1  # noqa: E402
import modern_recipe_receipt as recipes  # noqa: E402
import oracle_eccodes_identity as eccodes  # noqa: E402

LIBRARY = "/opt/eccodes/2.34.1/lib/libeccodes.so"


class ModernRecipeReceiptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.committed = recipes.check()
        cls.manifest = recipes.environment_manifest(
            recipes.resolve_reference("target", environment=recipes.ENVIRONMENT))

    def setUp(self):
        self.receipt = copy.deepcopy(self.committed)

    def rejects(self, message):
        with self.assertRaisesRegex(ValueError, message):
            recipes.check(self.receipt)

    def test_missing_or_mixed_eccodes_is_rejected(self):
        def rejected(message, change):
            record = copy.deepcopy(self.committed["m1"]["eccodes"])
            change(record, next(iter(record["executables"].values())))
            with self.assertRaisesRegex(ValueError, message):
                eccodes.verify(record, self.manifest)

        rejected("reports ecCodes 'nothing'", lambda record, _: record.update(version=""))
        rejected("reports ecCodes '2.24.2'", lambda record, _: record.update(version="2.24.2"))
        rejected("resolves another", lambda _, libraries: libraries.clear())
        rejected("resolves another", lambda _, libraries: libraries.update({LIBRARY: "0" * 64}))
        rejected("resolves another", lambda _, libraries: libraries.update({"libeccodes.so.0": None}))
        rejected("resolves another", lambda _, libraries: libraries.update(
            {"/usr/lib/x86_64-linux-gnu/libeccodes.so.0": "0" * 64}))
        rejected("Python loads another", lambda record, _: record.update(python={}))
        rejected("second ecCodes", lambda record, _: record.update(distribution_packages=["libeccodes0"]))
        rejected("no executable", lambda record, _: record.update(executables={}))

    def test_absent_tools_are_measured_as_missing(self):
        with mock.patch.object(eccodes.subprocess, "run", side_effect=FileNotFoundError), \
                mock.patch.object(eccodes.shutil, "which", return_value=None):
            record = eccodes.measure(["/cache/artifacts/FLEXPART"], ["libeccodes0"])
        self.assertEqual((record["version"], record["python"]), ("", {}))
        with self.assertRaises(ValueError):
            eccodes.verify(record, self.manifest)

    def test_changed_output_or_foreign_run_is_rejected(self):
        path = next(iter(self.receipt["met_c"]["files"]))
        self.receipt["met_c"]["files"][path] = "0" * 64
        self.rejects("MET-C evidence differs")
        self.receipt = copy.deepcopy(self.committed)
        self.receipt["m1"]["set_sha256"] = "0" * 64
        self.rejects("M1 evidence differs")
        self.receipt = copy.deepcopy(self.committed)
        self.receipt["m1"]["build_cache_key"] = "0" * 64
        self.rejects("another build")
        self.receipt = copy.deepcopy(self.committed)
        self.receipt["met_c"]["stored_over_prepared_powers_of_1000"]["CP"] = [1]
        self.rejects("#357 matrix")

    def test_observer_needs_no_jammy_stage(self):
        text = (recipes.ROOT / recipes.OBSERVER).read_text(encoding="utf-8")
        for changed in ("FROM flexpart-320-observer:11.2 AS gdb\n" + text,
                        text + "COPY --from=flexpart-320-observer:11.2 /usr/bin/gdb /usr/bin/gdb\n"):
            with mock.patch.object(Path, "read_text", return_value=changed), self.assertRaises(ValueError):
                recipes.observer_pins()

    def test_frozen_met_c_accepts_only_the_proven_recipe(self):
        recipe = met_c.load(met_c.V2["cp_dir"] / "recipe.json")
        met_c.check_bound_sources(recipe)
        with mock.patch.object(recipes, "read", return_value={"recipes": {recipes.MET_C: {
                "blob": "0" * 40, "replaces_frozen_blob": recipe["sources"][recipes.MET_C]}}}):
            with self.assertRaises(ValueError):
                met_c.check_bound_sources(recipe)

    def test_retained_m1_inputs_are_bound_to_the_published_manifest(self):
        import tempfile
        with tempfile.TemporaryDirectory() as scratch:
            retained = Path(scratch) / "inputs"
            for group in ("columns", "initializer", "trajectory"):
                (retained / group).mkdir(parents=True)
            (retained / "columns/names.txt").write_text("changed\n")
            with self.assertRaisesRegex(ValueError, "retained inputs differ"):
                m1.reuse_inputs(retained, Path(scratch) / "run")


if __name__ == "__main__":
    unittest.main()
