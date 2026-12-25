#!/usr/bin/env python3
"""Prepare a small synthetic dataset over New Year with the original programs (#578).

The values are invented, the routines are not: ``CALC_ETADOT`` is a build of the pinned source
and ``FLEX_EXTRACT`` a checkout of the pinned release. Both are required. The build need not be
the qualified one, so the tests replace its expected hash where they say so. With
``ERA5_DATASET_OUTPUT`` the finished dataset is copied there for the test of the Rust decoder.
"""
from contextlib import redirect_stdout
from io import StringIO
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import eccodes as ec

import era5_dataset as contract
import prepare_era5_dataset as tool
import synthetic_era5_raw as synthetic

original = tool.original
BINARY, CHECKOUT = Path(os.environ["CALC_ETADOT"]).resolve(), Path(os.environ["FLEX_EXTRACT"]).resolve()
DECLARATION = {
    "schema": contract.DECLARATION_SCHEMA, "id": "synthetic-new-year", "product": contract.PRODUCT,
    "region": {"west": -0.5, "east": 0.5, "south": 50, "north": 50.75}, "grid_spacing_deg": 0.25, "model_levels": 137,
    "start_utc": "2019-12-31T22:30:00Z", "end_utc": "2020-01-01T02:00:00Z", "analysis_interval_hours": 3,
    "raw_directory": "ERA5/synthetic/raw", "prepared_directory": "Prepared/synthetic"}
JOBS = min(4, os.cpu_count() or 1)


def messages(path):
    with path.open("rb") as stream:
        while (handle := ec.codes_grib_new_from_file(stream)) is not None:
            yield handle


class PreparationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        scratch = TemporaryDirectory()
        cls.addClassCleanup(scratch.cleanup)
        cls.root = Path(scratch.name)
        cls.dataset = contract.Dataset(DECLARATION)
        synthetic.write(cls.dataset, cls.root / cls.dataset.raw)
        # One process prepares several times here, but Python loads the original classes only once.
        cls.producer = original.load_deacc_fluxes(CHECKOUT, cls.root / "source")

    def setUp(self):
        for change in (patch.dict(os.environ, {"FLEXPART_DATA_ROOT": str(self.root)}),
                       patch.object(original, "load_deacc_fluxes", lambda *_: self.producer)):
            change.start()
            self.addCleanup(change.stop)
        self.target = self.root / self.dataset.prepared
        self.staging = self.target.with_name(self.target.name + ".staging")
        for folder in (self.target, self.staging):
            shutil.rmtree(folder, ignore_errors=True)

    def prepare(self, broken=(), **options):
        """Run with this build as the expected one. ``broken`` analyses fail in calc_etadot."""
        self.calculated, genuine = [], original.run_calc_etadot

        def calculate(domain, binary, work, fields):
            if work.name in broken:
                raise ValueError(f"simulated failure of {work.name}")
            self.calculated.append(work.name)
            genuine(domain, binary, work, fields)

        with patch.object(contract, "CALC_ETADOT_SHA256", original.digest(BINARY)), \
                patch.object(original, "run_calc_etadot", calculate):
            return tool.prepare(self.dataset, BINARY, CHECKOUT, jobs=JOBS, **options)

    def verify(self):
        with patch.object(contract, "CALC_ETADOT_SHA256", original.digest(BINARY)):
            return contract.verify_manifest(self.target / "dataset.json", self.dataset)

    def test_interrupted_preparation_continues_and_equals_an_uninterrupted_one(self):
        with self.assertRaisesRegex(ValueError, "simulated failure"):
            self.prepare(broken=("2020010103",))
        self.assertFalse(self.target.exists())
        self.assertFalse((self.staging / ".lock").exists())
        self.assertEqual(sorted(path.stem for path in (self.staging / "receipts").iterdir()), ["2019123118", "2019123121"])
        with (self.staging / "members/2019123121/complete.grib").open("r+b") as stream:
            stream.truncate(1000)
        manifest = self.prepare()
        self.assertEqual(sorted(self.calculated), ["2019123121", "2020010100", "2020010103", "2020010106"])
        self.assertEqual(self.verify(), manifest)
        self.assertFalse(self.staging.exists())
        self.assertEqual(sorted(path.name for path in self.target.iterdir()), ["dataset.json", "members"])
        self.assertEqual({path.name for path in self.target.glob("members/*/*")}, {"complete.grib"})
        # A finished dataset is checked and kept.
        self.assertEqual((self.prepare(), self.calculated), (manifest, []))
        shutil.rmtree(self.target)

        fresh = self.prepare(bundle=True)
        self.assertEqual(len(self.calculated), 5)
        self.assertEqual(fresh["dataset_sha256"], manifest["dataset_sha256"])
        for name, evidence in fresh["evidence"]["analyses"].items():
            self.assertEqual(original.digest(self.target / f"members/{name}/member.f32"), evidence["member_f32_sha256"])
        self.check_rain_of_the_complete_period()
        if output := os.environ.get("ERA5_DATASET_OUTPUT"):
            shutil.copytree(self.target, output)

    def check_rain_of_the_complete_period(self):
        """Work by day gives the bytes that one deacc_fluxes run over all files gives (#466)."""
        out = self.root / "all-rain"
        out.mkdir()
        domain = original.Domain(self.dataset.id, self.dataset.spec)
        with redirect_stdout(StringIO()):
            original.run_deacc_fluxes(domain, self.root / self.dataset.raw, self.producer[1], out,
                                      self.dataset.analyses, self.dataset.forecasts)
        for time in self.dataset.analyses:
            name = contract.stamp(time)
            rain = [ec.codes_get_message(handle) for handle in messages(self.target / f"members/{name}/complete.grib")
                    if ec.codes_get(handle, "paramId") in (142, 143)]
            self.assertEqual(b"".join(rain), (out / f"flux{name}").read_bytes(), name)

    def test_unqualified_tools_are_rejected_before_any_output(self):
        with patch.object(contract, "CALC_ETADOT_SHA256", "0" * 64), self.assertRaisesRegex(ValueError, "unqualified"):
            tool.prepare(self.dataset, BINARY, CHECKOUT)
        with patch.object(ec, "codes_get_api_version", lambda: "2.41.0"), self.assertRaisesRegex(ValueError, "ecCodes"):
            self.prepare()
        self.assertFalse(self.target.exists() or self.staging.exists())

    def test_abandoned_lock_and_missing_space_stop_the_preparation(self):
        self.staging.mkdir(parents=True)
        (self.staging / ".lock").write_text("{}", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "another writer"):
            self.prepare()
        with patch.object(contract.shutil, "disk_usage", lambda _: type("Usage", (), {"free": 1})), \
                self.assertRaisesRegex(ValueError, "free bytes"):
            self.prepare()

    def with_raw(self, name, change):
        """Run the preparation with a changed raw file that has a matching receipt."""
        path = self.root / self.dataset.raw / name
        before = path.read_bytes(), path.with_suffix(".request.json").read_bytes()
        handles = list(messages(path))
        path.write_bytes(b"".join(ec.codes_get_message(handle) for handle in change(handles)))
        synthetic.receipt(path, self.dataset.requests[name])
        try:
            # Only the first analysis, which holds every changed record, may reach calc_etadot.
            self.prepare(broken=[contract.stamp(time) for time in self.dataset.analyses[1:]])
        finally:
            path.write_bytes(before[0])
            path.with_suffix(".request.json").write_bytes(before[1])

    def test_wrong_records_in_a_complete_file_are_rejected(self):
        def edited(index, **keys):
            def change(handles):
                for key, value in keys.items():
                    ec.codes_set(handles[index], key, value)
                return handles
            return change

        model, rain = "era5-2019-12-31-ml.grib", "era5-2019-12-31-18-rain.grib"
        surface = "era5-2019-12-31-surface.grib"
        for label, name, change, error in (
            ("repeated level", model, lambda h: [*h[:-1], h[0]], "Duplicate field"),
            ("missing level", model, lambda h: h[:-1], "messages, the request has"),
            ("raw omega", model, edited(0, paramId=135), "Incomplete inputs"),
            ("other analysis", surface, edited(0, dataTime=1500), "other analyses|Incomplete"),
            ("preliminary ERA5T", surface, edited(0, experimentVersionNumber="0005"), "Incompatible ERA5"),
            ("other grid", surface, edited(0, longitudeOfFirstGridPointInDegrees=-0.75), "Wrong .* grid"),
            ("repeated rain hour", rain, lambda h: [*h[:-2], *h[:2]], "Wrong hourly accumulation"),
            ("two-hour rain", rain, edited(4, P1=1), "Wrong hourly accumulation"),
        ):
            with self.subTest(label), self.assertRaisesRegex(ValueError, error):
                self.with_raw(name, change)
            self.assertFalse(self.target.exists())


if __name__ == "__main__":
    unittest.main()
