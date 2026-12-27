#!/usr/bin/env python3
"""Prepare a small synthetic dataset over New Year with the original programs (#578).

The values are invented, the routines are not: ``CALC_ETADOT`` is a build of the pinned source
and ``FLEX_EXTRACT`` a checkout of the pinned release. Both are required. The build need not be
the qualified one, so the tests replace its expected hash where they say so. With
``ERA5_DATASET_OUTPUT`` the finished dataset is copied there for the test of the Rust decoder.
The dataset extended by the surface fluxes (#623) goes to the same path with ``-pbl-fluxes``.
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
SUPPLEMENT = {
    "schema": contract.SUPPLEMENT_SCHEMA, "id": "synthetic-new-year-pbl-fluxes",
    "base": {"declaration": "synthetic-new-year.json", "declaration_sha256": contract.canonical_sha256(DECLARATION),
             "request_sha256": contract.canonical_sha256(contract.Dataset(DECLARATION).requests)},
    "parameters": contract.FLUX_PARAMETERS,
    "raw_directory": "ERA5/synthetic/pbl-fluxes", "prepared_directory": "Prepared/synthetic-pbl-fluxes"}
JOBS = min(4, os.cpu_count() or 1)


def messages(path):
    with path.open("rb") as stream:
        while (handle := ec.codes_grib_new_from_file(stream)) is not None:
            yield handle


SHARED = {}


def setUpModule():
    # One process prepares several times here, but Python loads the original classes only once.
    scratch = TemporaryDirectory()
    unittest.addModuleCleanup(scratch.cleanup)
    SHARED["producer"] = original.load_deacc_fluxes(CHECKOUT, Path(scratch.name) / "source")


class PreparationCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        scratch = TemporaryDirectory()
        cls.addClassCleanup(scratch.cleanup)
        cls.root = Path(scratch.name)
        cls.dataset = contract.Dataset(DECLARATION)
        synthetic.write(cls.dataset, cls.root / cls.dataset.raw)
        cls.producer = SHARED["producer"]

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


class PreparationTest(PreparationCase):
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


class SurfaceFluxTest(PreparationCase):
    """The dataset extended by the surface fluxes (#623)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.base = cls.dataset
        cls.dataset = contract.Supplement(SUPPLEMENT, DECLARATION)
        synthetic.write(cls.dataset, cls.root / cls.dataset.raw)

    def tree(self, folder):
        return {path.relative_to(folder): path.read_bytes() for path in folder.rglob("*") if path.is_file()}

    def test_every_analysis_is_the_base_analysis_with_four_fluxes(self):
        self.dataset, extended = self.base, self.dataset
        base_target, self.target = self.root / self.base.prepared, self.root / self.base.prepared
        self.addCleanup(shutil.rmtree, base_target)
        base_manifest = self.prepare()
        before = self.tree(base_target), self.tree(self.root / self.base.raw)
        self.dataset, self.target = extended, self.root / extended.prepared
        manifest = self.prepare()
        self.assertEqual(self.verify(), manifest)
        self.assertEqual((self.tree(base_target), self.tree(self.root / self.base.raw)), before)
        self.assertNotIn("supplement", base_manifest)
        self.assertNotIn("surface_fluxes", base_manifest["preparation"])
        self.assertEqual(manifest["id"], extended.id)
        with patch.dict(os.environ, {"FLEXPART_DATA_ROOT": str(self.root)}):
            raw = contract.verify_extended(extended)
        self.assertEqual(manifest["supplement"]["extended_raw_sha256"], raw["extended_raw_sha256"])
        self.assertEqual(manifest["request_sha256"], raw["extended_request_sha256"])
        for one, other in zip(manifest["analyses"], base_manifest["analyses"], strict=True):
            records = [(ec.codes_get(handle, "paramId"), ec.codes_get_message(handle))
                       for handle in messages(self.target / one["file"])]
            self.assertEqual([parameter for parameter, _ in records[-11:]],
                             [142, 143, 146, 180, 181, 176, 165, 166, 167, 168, 129])
            rest = b"".join(message for parameter, message in records if parameter not in original.FLUX_UNITS)
            self.assertEqual(rest, (base_target / other["file"]).read_bytes())
            evidence = manifest["evidence"]["analyses"][Path(one["file"]).parent.name]
            self.assertEqual(evidence["without_fluxes_sha256"], other["sha256"])
            self.assertEqual(set(evidence["fluxes"]), {"146", "180", "181", "176"})
        if output := os.environ.get("ERA5_DATASET_OUTPUT"):
            shutil.copytree(self.target, f"{output}-pbl-fluxes")

    def test_missing_damaged_and_foreign_flux_data_are_rejected(self):
        name = "era5-2019-12-31-18-pbl-fluxes.grib"
        path = self.root / self.dataset.raw / name
        content = path.read_bytes()
        for label, broken in (("missing", None), ("changed", content[:-9] + b"\0" + content[-8:]), ("cut", content[:-1])):
            path.unlink() if broken is None else path.write_bytes(broken)
            with self.subTest(label), self.assertRaisesRegex(ValueError, name):
                self.prepare()
            path.write_bytes(content)

        def edited(**keys):
            def change(handles):
                for key, value in keys.items():
                    ec.codes_set(handles[4], key, value)
                return handles
            return change

        for label, change in (
            ("missing step", lambda handles: handles[:-4]), ("repeated field", lambda handles: [*handles[:-1], handles[0]]),
            ("other parameter", edited(indicatorOfParameter=147)), ("two-hour amount", edited(P1=0)),
            ("other start", edited(dataTime=600)), ("ERA5T", edited(experimentVersionNumber="0005")),
            ("other grid", edited(longitudeOfFirstGridPointInDegrees=-0.75)),
        ):
            with self.subTest(label), self.assertRaisesRegex(ValueError, name):
                self.with_raw(name, change)
        self.assertFalse(self.target.exists() or self.staging.exists())
        with self.assertRaisesRegex(ValueError, "no prepared bundle"):
            self.prepare(bundle=True)

    def test_prepared_fluxes_that_are_not_the_original_result_are_rejected(self):
        """The check after deacc_fluxes sees another value, header or edge mean."""
        domain = original.Domain(self.dataset.id, self.base.spec)
        out = self.root / "all-fluxes"
        out.mkdir()
        self.addCleanup(shutil.rmtree, out)
        raw, flux_raw = self.root / self.base.raw, self.root / self.dataset.raw
        with redirect_stdout(StringIO()):
            original.run_deacc_fluxes(domain, raw, self.producer[1], out, self.dataset.analyses,
                                      self.base.forecasts, flux_raw)
        observations = original.hourly_amounts(domain, flux_raw, self.base.forecasts, "pbl-fluxes", original.FLUX_UNITS)
        time = self.dataset.analyses[1]
        genuine = out / f"flux{contract.stamp(time)}.fluxes"

        def check(change):
            handles = list(messages(genuine))
            changed = out / "changed"
            changed.write_bytes(b"".join(ec.codes_get_message(handle) for handle in change(handles)))
            return original.compare_fluxes(domain, changed, time, observations)

        def values(handles, change):
            ec.codes_set_values(handles[0], change(ec.codes_get_values(handles[0])))
            return handles

        def header(handles, key, value):
            ec.codes_set(handles[0], key, value)
            return handles

        hourly_mean = observations[time, 146] / 3600
        self.assertEqual(list(check(lambda handles: handles)), [146, 180, 181, 176])
        for label, change, error in (
            ("sign", lambda h: values(h, lambda v: -v), "differs from dapoly"),
            ("hourly mean", lambda h: values(h, lambda v: hourly_mean), "differs from dapoly"),
            ("time", lambda h: header(h, "dataTime", 0 if time.hour else 300), "Wrong prepared surface flux"),
            ("step", lambda h: header(h, "stepRange", "1"), "Wrong prepared surface flux"),
            ("missing", lambda h: h[1:], "Missing prepared surface flux"),
            ("repeated", lambda h: [*h, h[0]], "Wrong prepared surface flux"),
        ):
            with self.subTest(label), self.assertRaisesRegex(ValueError, error):
                check(change)


if __name__ == "__main__":
    unittest.main()
