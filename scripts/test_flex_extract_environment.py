#!/usr/bin/env python3
"""Committed evidence and fail-closed controls of the modern flex_extract producer (#359)."""

import copy
import json
from pathlib import Path
import shutil
import tempfile
import unittest

import flex_extract_environment as producer
from oracle_reference import resolve_reference

ID = "resolute-eccodes-2.34.1"
EVIDENCE = producer.ROOT / f"fixtures/corpus/proofs/flex-extract-7.1.2-{ID}-v1"
SELECTION = resolve_reference("target", environment=ID, root=producer.ROOT)


def status(run, identifier):
    [route] = [item for item in producer.derive_routes(run)["routes"] if item["id"] == identifier]
    return route["status"], route["failed_checks"]


class FlexExtractEvidenceTests(unittest.TestCase):
    def test_committed_evidence_qualifies_every_executed_route(self):
        routes = producer.verify(SELECTION, EVIDENCE)
        self.assertEqual(sum(value == "QUALIFIED" for value in routes.values()), 8)
        self.assertEqual(routes["calc_etadot.link-without-discard-sframe"], "BLOCKED")
        self.assertEqual(routes["process_output.grib1-grib2-matrix"], "OWNED_ELSEWHERE")

    def test_changed_missing_or_added_files_reject(self):
        with tempfile.TemporaryDirectory() as directory:
            copy_ = Path(directory) / "evidence"
            shutil.copytree(EVIDENCE, copy_)
            native = copy_ / "native/installation-example.fort.15"
            original = native.read_bytes()
            for change in (lambda: native.write_bytes(original[:-1] + b"\x01"), native.unlink):
                change()
                with self.assertRaisesRegex(ValueError, "retained files changed"):
                    producer.verify(SELECTION, copy_)
            native.write_bytes(original)
            (copy_ / "extra.json").write_text("{}")
            with self.assertRaisesRegex(ValueError, "extra.json"):
                producer.verify(SELECTION, copy_)

    def test_edited_route_list_or_foreign_native_output_rejects(self):
        def rewrite(directory, name, content):
            (directory / name).write_bytes(content)
            files = producer.load(directory / "files.json")
            files[name] = producer.sha256(directory / name)
            producer.write_json(directory / "files.json", files)

        routes = producer.load(EVIDENCE / "routes.json")
        routes["routes"][-1]["status"] = "QUALIFIED"
        for name, content, message in (
                ("routes.json", json.dumps(routes).encode(), "does not follow from the run"),
                ("native/grib2-rrint1.EA18120112", b"GRIB", "is not the output of the run")):
            with self.subTest(name), tempfile.TemporaryDirectory() as directory:
                copy_ = Path(directory) / "evidence"
                shutil.copytree(EVIDENCE, copy_)
                rewrite(copy_, name, content)
                with self.assertRaisesRegex(ValueError, message):
                    producer.verify(SELECTION, copy_)


class FlexExtractControlTests(unittest.TestCase):
    def setUp(self):
        self.run_record = producer.load(EVIDENCE / "run.json")
        self.inspection = producer.load(EVIDENCE / "environment.json")

    def rejects(self, message, change):
        run, inspection = copy.deepcopy(self.run_record), copy.deepcopy(self.inspection)
        change(run, inspection)
        with self.assertRaisesRegex(ValueError, message):
            producer.require_toolchain(SELECTION, inspection, run)

    def test_wrong_identity_rejects(self):
        def linked(run, path, digest):
            run["stages"]["etadot"]["build"]["linked_libraries"][path] = digest

        eccodes = "/opt/eccodes/2.34.1/lib/libeccodes.so"
        cases = {
            "another environment": lambda r, i: i.update(environment="jammy"),
            "another modern image": lambda r, i: i["images"].update(modern=i["images"]["historical"]),
            "another historical image": lambda r, i: i["images"].update(historical=i["images"]["modern"]),
            "differs from the environment: .'gfortran'": lambda r, i: i["identity"].update(gfortran="11.4.0"),
            "forbidden_packages": lambda r, i: i["identity"].update(forbidden_packages_installed=["libemos0d"]),
            "a stage is missing": lambda r, i: r["stages"].pop("reanalysis"),
            "consumed script changed": lambda r, i: r["consumed_sha256"].update(
                {"scripts/flex_extract_probe.py": "0" * 64}),
            "not the clean release": lambda r, i: r["stages"]["build"]["checkout"]["after"].update(clean=False),
            "wrong toolchain": lambda r, i: r["stages"]["etadot"].update(toolchain="historical"),
            "linked library differs": lambda r, i: linked(r, eccodes, "0" * 64),
            "not exactly one ecCodes": lambda r, i: linked(r, "/usr/lib/libeccodes.so.0", "0" * 64),
            "different executables": lambda r, i: r["stages"]["build"]["build"].update(executable_sha256="0" * 64),
            "another EMOSLIB": lambda r, i: r["stages"]["build"]["linker"].update(emoslib_archive_sha256="0" * 64),
        }
        for message, change in cases.items():
            with self.subTest(message):
                self.rejects(message, change)

    def test_changed_result_blocks_only_its_route(self):
        def cases(run):
            return run["stages"]["etadot"]["cases"]

        def rain(run):
            return run["stages"]["precipitation"]["precipitation"]

        def reanalysis(run):
            return run["stages"]["reanalysis"]["reanalysis"]

        def first(mapping):
            return next(iter(mapping))

        def move_column(run):
            column = cases(run)["real-era5-137"]["column"]["etadot_pa_s"]
            column[100] += 1e-3

        def change_flux(name):
            def change(run):
                files = rain(run)["flux_sha256"][name]
                files[first(files)] = "0" * 64
            return change

        def historical_units(run):
            groups = reanalysis(run)["conversion"]["rrint1"]["groups"]
            groups[0]["changed"]["units"] = ["m", "kg m**-2"]

        def drop_member(run):
            schema = reanalysis(run)["cases"]["grib2-rrint1"]["schema"]
            schema.remove(next(m for m in schema if m["paramId"] == 143 and str(m["stepRange"]) == "2"))

        def lose_cloud_water(run):
            reanalysis(run)["cases"]["grib2-rrint0"]["real_fields"]["201031"]["max_abs_value"] = 0.0

        ea1, ea0 = "prepare_flexpart.ea-grib2-cwc1-rrint1", "prepare_flexpart.ea-grib2-cwc1-rrint0"
        controls = (
            ("calc_etadot.installation-example",
             lambda r: cases(r)["installation-example"].update(fort15_sha256="0" * 64)),
            ("calc_etadot.installation-example", lambda r: cases(r)["installation-example"].update(finished=False)),
            ("calc_etadot.l137-columns", move_column),
            ("calc_etadot.l137-columns", lambda r: cases(r).pop("synthetic-72000")),
            ("calc_etadot.era5-analyses", lambda r: cases(r)["run-24-00"]["inputs_sha256"].update({"fort.21": "0"})),
            ("calc_etadot.era5-analyses", lambda r: cases(r).pop("run-23-15")),
            ("deacc_fluxes.rrint0-darain", change_flux("rrint0")),
            ("deacc_fluxes.rrint0-darain", lambda r: rain(r).update(direct={})),
            ("deacc_fluxes.rrint1-ia3", change_flux("rrint1")),
            ("deacc_fluxes.era5-rain", lambda r: rain(r)["era5_rain"].update(prepared={})),
            (ea1, historical_units), (ea1, drop_member), (ea0, lose_cloud_water),
            (ea0, lambda r: reanalysis(r)["cases"]["grib2-rrint0"].update(exit_code=1)),
        )
        names = [route["id"] for route in producer.derive_routes(self.run_record)["routes"]
                 if route["status"] == "QUALIFIED"]
        for identifier, change in controls:
            with self.subTest(identifier):
                run = copy.deepcopy(self.run_record)
                change(run)
                self.assertEqual([name for name in names if status(run, name)[0] == "BLOCKED"], [identifier])

    def test_unreproduced_linker_failure_rejects(self):
        run = copy.deepcopy(self.run_record)
        run["stages"]["build"]["linker"]["default"]["exit_code"] = 0
        with self.assertRaisesRegex(ValueError, "linker reproduction"):
            producer.derive_routes(run)


if __name__ == "__main__":
    unittest.main()
