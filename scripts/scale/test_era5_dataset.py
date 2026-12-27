#!/usr/bin/env python3
"""Check planning, retrieval and the manifest of ERA5 datasets without network or ecCodes (#578)."""
from contextlib import redirect_stderr, redirect_stdout
import copy
from datetime import datetime, timedelta
from io import StringIO
import json
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import era5_dataset as tool
import retrieve_m1_scale as historical

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = ROOT / "fixtures/meteorology/era5-dataset-v1"
RECEIPT = ROOT / "fixtures/scale/m1-scale-b-466-v1/preparation.json"
SECRET = "0123456789-secret-token"
HOUR = timedelta(hours=1)


def declaration(name="m1-scale-b", **changes):
    return tool.load_json(FIXTURE / f"{name}.json") | changes


def period(start, end):
    return tool.Dataset(declaration(id="period", start_utc=start, end_utc=end))


def rain_ends(dataset):
    return [datetime.fromisoformat(f"{date}T{hour}:00") + step * HOUR
            for date, hour, steps in dataset.forecasts for step in steps]


def grib(count, edition=2):
    """Frames with an empty body. Only the framing is real."""
    length = 24
    head = b"GRIB" + (length.to_bytes(3, "big") + b"\1" + bytes(8) if edition == 1
                      else b"\0\0\0\2" + length.to_bytes(8, "big"))
    return (head + bytes(4) + b"7777") * count


class DeclarationTest(unittest.TestCase):
    def test_unsupported_or_misaligned_declarations_are_rejected(self):
        region = declaration()["region"]
        for name, changes in {
            "spacing without evidence": {"grid_spacing_deg": 0.1},
            "cadence without evidence": {"analysis_interval_hours": 1},
            "levels": {"model_levels": 60}, "product": {"product": "reanalysis-era5-pressure-levels"},
            "schema": {"schema": "flexpart-gpu.era5-dataset.v2"}, "extra key": {"smoothing": 1},
            "west off the grid": {"region": region | {"west": -10.1}},
            "north off the grid": {"region": region | {"north": 60.125}},
            "empty region": {"region": region | {"east": -10}}, "reversed region": {"region": region | {"south": 61}},
            "pole": {"region": region | {"north": 90}}, "seam": {"region": region | {"east": 180}},
            "over the seam": {"region": region | {"west": 170, "east": 190}},
            "text edge": {"region": region | {"west": "-10"}}, "nan": {"region": region | {"west": float("nan")}},
            "no zone": {"start_utc": "1994-10-23T18:00:00"}, "offset": {"start_utc": "1994-10-23T18:00:00+01:00"},
            "no such day": {"start_utc": "1994-02-29T00:00:00Z"}, "empty period": {"end_utc": "1994-10-23T18:00:00Z"},
            "before ERA5": {"start_utc": "1940-01-01T09:00:00Z"},
            "absolute path": {"raw_directory": "/ERA5/x"}, "leaves the root": {"raw_directory": "ERA5/../x"},
            "other provider": {"raw_directory": "IFS/x"}, "root itself": {"prepared_directory": "ERA5"},
            "prepared in raw": {"prepared_directory": "ERA5/ETEX-1994/complete-m1-scale-b/prepared"},
        }.items():
            with self.subTest(name), self.assertRaises(ValueError):
                tool.Dataset(declaration(**changes))
        with self.assertRaises(ValueError):
            tool.Dataset({key: value for key, value in declaration().items() if key != "product"})

    def test_repeated_json_key_is_rejected(self):
        with TemporaryDirectory() as scratch:
            path = Path(scratch) / "twice.json"
            path.write_text('{"id": "a", "id": "b"}', encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "repeated key"):
                tool.load_json(path)


class PlanTest(unittest.TestCase):
    def test_accepted_workloads_give_the_historical_requests(self):
        for stage in "bc":
            dataset = tool.Dataset(declaration(f"m1-scale-{stage}"))
            workload = tool.load_json(ROOT / f"fixtures/scale/m1-scale-{stage}-v1.json")
            self.assertEqual((f"{dataset.start:%Y%m%d%H%M%S}", f"{dataset.end:%Y%m%d%H%M%S}"),
                             (workload["start"], workload["end"]))
            self.assertEqual(list(dataset.requests.items()), list(historical.requests(stage).items()))
            self.assertEqual(dataset.spec, historical.DOMAINS[stage])
            self.assertEqual({key: dataset.grid[key] for key in workload["grid"]}, workload["grid"])

    def test_every_transition_is_covered_without_gap_or_repetition(self):
        for start, end, first, last in (
            ("1994-10-23T18:00:00Z", "1994-10-24T18:00:00Z", "1994102315", "1994102421"),  # aligned
            ("1994-10-23T18:00:01Z", "1994-10-24T18:00:01Z", "1994102315", "1994102500"),  # one second later
            ("2001-04-30T23:15:00Z", "2001-05-01T00:45:00Z", "2001043018", "2001050106"),  # month
            ("2019-12-31T22:30:00Z", "2020-01-01T02:00:00Z", "2019123118", "2020010106"),  # year
            ("2020-02-28T21:00:00Z", "2020-03-01T00:00:00Z", "2020022818", "2020030103"),  # leap day
            ("1900-01-01T00:00:00Z", "1900-01-01T01:00:00Z", None, None),
            ("2000-02-29T01:00:00Z", "2000-02-29T02:00:00Z", "2000022821", "2000022906"),  # leap century
            ("2021-02-28T21:00:00Z", "2021-03-01T00:00:00Z", "2021022818", "2021030103"),  # no leap day
        ):
            with self.subTest(start):
                if first is None:
                    self.assertRaises(ValueError, period, start, end)
                    continue
                dataset = period(start, end)
                analyses, ends = dataset.analyses, rain_ends(dataset)
                self.assertEqual((tool.stamp(analyses[0]), tool.stamp(analyses[-1])), (first, last))
                self.assertEqual({b - a for a, b in zip(analyses, analyses[1:])}, {3 * HOUR})
                self.assertTrue(all(time.hour % 3 == 0 for time in analyses))
                # One analysis beyond each bracket, and rain from one hour before to two after.
                self.assertLessEqual(analyses[1], dataset.start)
                self.assertGreaterEqual(analyses[-2], dataset.end)
                self.assertEqual(ends, list(tool.expand(analyses[0] - HOUR, analyses[-1] + 2 * HOUR, HOUR)))
                requested = [f"{request['date'].replace('-', '')}{hour}" for name, request in dataset.requests.items()
                             if name.endswith("-ml.grib") for hour in request["time"].split("/")]
                self.assertEqual(requested, [tool.stamp(time) for time in analyses])

    def test_forecast_cycle_and_steps_follow_the_reset(self):
        plan = {(date, hour): (steps[0], steps[-1]) for date, hour, steps in
                period("1994-10-23T18:00:00Z", "1994-10-26T18:00:00Z").forecasts}
        self.assertEqual(plan["1994-10-23", "06"], (8, 12))
        self.assertEqual({steps for steps in list(plan.values())[1:-1]}, {(1, 12)})
        self.assertEqual({hour for _, hour in plan}, {"06", "18"})

    def test_europe_dry_runs_need_no_root_network_or_files(self):
        for name, analyses, requests in (("europe-14d", 115, 77), ("europe-21d", 171, 112)):
            with self.subTest(name), patch.dict(os.environ, {}, clear=True), patch.dict(sys.modules, {"cdsapi": None}):
                output = StringIO()
                with redirect_stdout(output):
                    tool.main(["plan", str(FIXTURE / f"{name}.json")])
                plan = json.loads(output.getvalue())
                self.assertEqual((plan["analysis_count"], plan["request_count"], len(plan["requests"])),
                                 (analyses, requests, requests))
                self.assertEqual((plan["grid"]["nx"], plan["grid"]["ny"]), (281, 169))
                self.assertEqual(sum(item["estimated_bytes"] for item in plan["requests"]),
                                 plan["estimate"]["raw_bytes"])
        self.assertIn("2020-02-29", {date for date in tool.Dataset(declaration("europe-14d")).spec["analyses"]})

    def test_estimate_equals_accepted_files(self):
        dataset = tool.Dataset(declaration())
        sizes = {member["bytes"]["complete.grib"] for member in tool.load_json(RECEIPT)["members"].values()}
        self.assertEqual(sizes, {tool.estimate(dataset)[0]["prepared_analysis_bytes"]})
        with_bundle = tool.estimate(dataset, bundle=True)[0]["prepared_bytes"]
        self.assertEqual(with_bundle, 11 * (14_486_542 + 27_129_168))
        # Accepted M1 archives on 65 x 41 columns.
        ancillary = tool.load_json(ROOT / "fixtures/etex/reader-envelope-v1/vertical-inputs.json")["ancillary"]
        rain = tool.load_json(ROOT / "fixtures/etex/reader-envelope-v1/precipitation-audit.json")["cds_responses"]
        for record in ancillary + rain:
            self.assertEqual(tool.expected_bytes(record["request"], 65 * 41), record["bytes"])


class ArchiveTestCase(unittest.TestCase):
    """A data root and a client that answers every request with the right number of messages."""

    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.dataset = tool.Dataset(declaration())
        self.folder = Path(scratch.name) / self.dataset.raw
        self.calls, self.broken, self.client_key = [], {}, None
        environment = patch.dict(os.environ, {"FLEXPART_DATA_ROOT": scratch.name, "CDS_API": SECRET}, clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        module = patch.dict(sys.modules, {"cdsapi": SimpleNamespace(Client=self.client)})
        module.start()
        self.addCleanup(module.stop)

    def client(self, **options):
        self.assertEqual(options["url"], historical.CDS_URL)
        return SimpleNamespace(retrieve=self.respond, key=self.client_key)

    def respond(self, product, request, path):
        name = Path(path).name
        self.calls.append(name)
        answer = self.broken.get(name, grib(tool.expected_messages(request)))
        if isinstance(answer, Exception):
            Path(path).write_bytes(b"GRIB part")
            raise answer
        Path(path).write_bytes(answer)

    def run_quietly(self, **options):
        output = StringIO()
        try:
            with redirect_stdout(output), redirect_stderr(output):
                return tool.retrieve(self.dataset, 3, **options), output.getvalue()
        except ValueError as error:
            return error, output.getvalue()

    def assert_clean_staging(self):
        self.assertEqual(list((self.folder / ".staging").iterdir()), [])


class RetrievalTest(ArchiveTestCase):
    def test_complete_retrieval_is_reused_without_a_request(self):
        found, _ = self.run_quietly()
        self.assertEqual(sorted(self.calls), sorted(self.dataset.requests))
        self.calls.clear()
        again, _ = self.run_quietly()
        self.assertEqual((again, self.calls), (found, []))
        self.assertEqual(tool.verify_raw(self.dataset), found)
        self.assert_clean_staging()

    def test_failures_publish_nothing_and_only_they_are_repeated(self):
        bad = {"era5-1994-10-23-ml.grib": grib(10), "era5-1994-10-24-ml.grib": grib(5480)[:-1],
               "era5-1994-10-24-surface.grib": b"", "era5-1994-10-23-surface.grib": b"<html>busy</html>",
               "era5-1994-10-24-06-rain.grib": ConnectionError(f"lost, key={SECRET}")}
        self.broken = dict(bad)
        error, output = self.run_quietly()
        self.assertRegex(str(error), "5 of 10 files failed")
        self.assertNotIn(SECRET, output + str(error))
        for name in bad:
            self.assertFalse((self.folder / name).exists())
            self.assertFalse((self.folder / name).with_suffix(".request.json").exists())
        self.assertRaisesRegex(ValueError, "raw data incomplete", tool.verify_raw, self.dataset)
        self.assert_clean_staging()
        self.broken.clear()
        self.calls.clear()
        found, _ = self.run_quietly()
        self.assertEqual(len(found), 10)
        self.assertEqual(sorted(self.calls), sorted(bad))

    def test_a_key_from_the_client_file_is_not_shown(self):
        os.environ.pop("CDS_API")
        self.client_key = f"12345:{SECRET}"
        self.broken = {"era5-1994-10-24-ml.grib": RuntimeError(f"401 for {SECRET}")}
        error, output = self.run_quietly()
        self.assertIn("[redacted]", output)
        self.assertNotIn(SECRET, output + str(error))

    def test_changed_bytes_receipt_or_request_are_not_reused(self):
        self.run_quietly()
        name = "era5-1994-10-24-ml.grib"
        original = (self.folder / name).read_bytes()
        (self.folder / name).write_bytes(original[:-5] + b"\1" + original[-4:])
        self.assertRaisesRegex(ValueError, "differs from its receipt", tool.verify_raw, self.dataset)
        error, _ = self.run_quietly()
        self.assertIsInstance(error, ValueError)
        self.assertNotEqual((self.folder / name).read_bytes(), original)  # Left for inspection.
        (self.folder / name).write_bytes(original)
        wider = tool.Dataset(declaration(region={"west": -10, "east": 21, "south": 40, "north": 60}))
        self.assertRaisesRegex(ValueError, "differs from its receipt", tool.verify_raw, wider)
        (self.folder / name).unlink()
        self.assertRaisesRegex(ValueError, "missing", tool.verify_raw, self.dataset)

    def test_a_second_writer_needs_an_explicit_take_over(self):
        staging = self.folder / ".staging"
        staging.mkdir(parents=True)
        (staging / "era5-1994-10-24-ml.grib").write_bytes(b"GRIB part")
        error, _ = self.run_quietly()
        self.assertRegex(str(error), "unfinished files")
        (staging / ".lock").write_text("{}", encoding="utf-8")
        error, _ = self.run_quietly()
        self.assertRegex(str(error), "another writer")
        self.assertEqual(self.calls, [])
        found, _ = self.run_quietly(take_over=True)
        self.assertEqual(len(found), 10)
        self.assert_clean_staging()

    def test_limits_are_checked_before_a_request(self):
        with self.assertRaisesRegex(ValueError, "--jobs"):
            tool.retrieve(self.dataset, 7)
        with patch.object(tool.shutil, "disk_usage", return_value=SimpleNamespace(free=10)):
            self.assertRegex(str(self.run_quietly()[0]), "free bytes")
        soon = (datetime.now() - timedelta(days=10)).strftime("%Y-%m-%dT00:00:00Z")
        later = (datetime.now() - timedelta(days=9)).strftime("%Y-%m-%dT00:00:00Z")
        self.dataset = tool.Dataset(declaration(start_utc=soon, end_utc=later))
        self.assertRegex(str(self.run_quietly()[0]), "too recent")
        for root in ("", "relative/path"):
            with patch.dict(os.environ, {"FLEXPART_DATA_ROOT": root}):
                self.assertRaisesRegex(ValueError, "absolute", tool.verify_raw, self.dataset)
        self.assertEqual(self.calls, [])

    def test_historical_command_keeps_its_receipts(self):
        with redirect_stdout(StringIO()), patch.object(sys, "argv", ["retrieve_m1_scale.py", "b"]):
            historical.main()
        self.assertEqual(len(tool.verify_raw(self.dataset)), 10)


# Sections 0 to 2 of the first message of era5-1994-10-23-06-rain.grib of stage B, as CDS sent it:
# parameter 142, step 8, 121 x 81 points. The other test messages are changed copies of it.
GENUINE_RAIN_HEADER = bytes.fromhex(
    "47524942004cfe01" "000034806291ff808e0100005e0a170600010708040000001400000000000000000000000000000001170904013030303100"
    "00000000" "2000ff000079005100ea6080271080009c40004e2000fa00fa0000000000".replace(" ", ""))
SUPPLEMENTS = {"m1-scale-b": (4, 136, 2_680_560), "europe-21d": (43, 2056, 195_496_816)}


def supplement(base="m1-scale-b", **changes):
    return tool.Supplement(tool.load_json(FIXTURE / f"{base}-pbl-fluxes.json") | changes, declaration(base))


def flux_file(request, change=None):
    """A complete answer to a forecast request without values. ``change`` edits the list of headers."""
    date = datetime.fromisoformat(request["date"])
    headers = []
    for step in map(int, request["step"].split("/")):
        for parameter in request["param"].split("/"):
            head = bytearray(GENUINE_RAIN_HEADER)
            head[16] = int(parameter.split(".")[0])
            head[20:24] = date.year - 1900, date.month, date.day, int(request["time"])
            head[26:28] = step - 1, step
            headers.append(head)
    if change:
        change(headers)
    length = (len(GENUINE_RAIN_HEADER) + 4).to_bytes(3, "big")
    return b"".join(bytes(head[:4]) + length + bytes(head[7:]) + b"7777" for head in headers)


class SupplementPlanTest(unittest.TestCase):
    def test_existing_declarations_and_requests_are_unchanged(self):
        for name, declared, requested in (
            ("m1-scale-b", "efc6b15bdd98f1f7841d3c357cc1dcd0d119d1b8a6918f67f39ccaf9ce2551e7",
             "9ccf24c286ebb80c4dbcd909050136b47499248391f12bf7992e4ca41f675182"),
            ("m1-scale-c", "51d69d1d0f9e0e1260e4295704c7abd5911c905fcb0353f9621f9b28af9e711d",
             "6ae0a7c6b837384f552b5c166bb738d005dede10a0f6bdc8446336a644dc910f"),
            ("europe-14d", "72916bf19ddada038fff7fb3c795252bfe6a87d4ac8f30d2b98429f6c082cfde",
             "48587d88c710c5c89fbb3f984f2ece2259cc47d8f0c823173b2abf9979983eaf"),
            ("europe-21d", "bb11df4bb6668edd58ffcd2dd11d4334bcd74a47661d7ea1b673c35cb29b340d",
             "6798322b7e886a9f7f611e3240e8362ff67e5aed11da14c78be02b94cf442363")):
            with self.subTest(name):
                self.assertEqual(tool.canonical_sha256(declaration(name)), declared)
                self.assertEqual(tool.plan(tool.Dataset(declaration(name)))["request_sha256"], requested)

    def test_every_forecast_run_is_requested_with_the_flux_parameters_only(self):
        for base, (count, messages, size) in SUPPLEMENTS.items():
            with self.subTest(base):
                extra = supplement(base)
                rain = [request for name, request in extra.base.requests.items() if name.endswith("-rain.grib")]
                # Same area, grid, date, base time, steps and provider keys as the rain; only the fields differ.
                self.assertEqual(list(extra.requests.values()),
                                 [request | {"param": "146.128/180.128/181.128/176.128"} for request in rain])
                self.assertEqual({key: rain[0][key] for key in ("class", "expver", "stream", "type", "levtype", "format")},
                                 {"class": "ea", "expver": "1", "stream": "oper", "type": "fc", "levtype": "sfc",
                                  "format": "grib"})
                self.assertFalse(extra.requests.keys() & extra.base.requests.keys())
                plan = tool.plan_supplement(extra)
                self.assertEqual((plan["request_count"], plan["message_count"], plan["estimate"]["raw_bytes"]),
                                 (count, messages, size))
                self.assertEqual(plan["message_count"], 4 * len(rain_ends(extra.base)))
                self.assertEqual(plan["estimate"]["extended_raw_bytes"],
                                 size + tool.plan(extra.base)["estimate"]["raw_bytes"])
                identities = {item["request_sha256"] for item in plan["requests"]}
                self.assertEqual(len(identities), count)
                self.assertEqual(len({plan["request_sha256"], plan["base"]["request_sha256"],
                                      plan["extended_request_sha256"]}), 3)

    def test_committed_europe_plan_is_the_dry_run(self):
        output = StringIO()
        with patch.dict(os.environ, {}, clear=True), patch.dict(sys.modules, {"cdsapi": None}), redirect_stdout(output):
            tool.main(["plan", str(FIXTURE / "europe-21d-pbl-fluxes.json")])
        self.assertEqual(json.loads(output.getvalue()), tool.load_json(FIXTURE / "europe-21d-pbl-fluxes.plan.json"))

    def test_other_bases_parameters_and_directories_are_rejected(self):
        own = tool.load_json(FIXTURE / "m1-scale-b-pbl-fluxes.json")
        for name, base in {
            "other dataset": declaration("m1-scale-c"),
            "other region": declaration(region={"west": -10, "east": 21, "south": 40, "north": 60}),
            "other period": declaration(end_utc="1994-10-24T21:00:00Z"),
            "same requests, other period": declaration(end_utc="1994-10-24T17:00:00Z"),
            "other raw files": declaration(raw_directory="ERA5/other/complete"),
        }.items():
            with self.subTest(name), self.assertRaisesRegex(ValueError, "not the dataset"):
                tool.Supplement(own, base)
        for name, changes in {
            "fewer parameters": {"parameters": tool.FLUX_PARAMETERS[:3]},
            "other parameter": {"parameters": ["146.128", "180.128", "181.128", "177.128"]},
            "schema": {"schema": tool.DECLARATION_SCHEMA}, "extra key": {"region": {}}, "id of the base": {"id": "m1-scale-b"},
            "raw files of the base": {"raw_directory": "ERA5/ETEX-1994/complete-m1-scale-b"},
            "base in other case": {"raw_directory": "ERA5/etex-1994/Complete-m1-scale-b"},
            "inside the base": {"raw_directory": "ERA5/ETEX-1994/complete-m1-scale-b/fluxes"},
            "prepared base": {"prepared_directory": "Prepared/ERA5/m1-scale-b"},
            "outside ERA5": {"raw_directory": "Prepared/fluxes"},
        }.items():
            with self.subTest(name), self.assertRaises(ValueError):
                supplement(**changes)
        # The current preparation knows no fluxes, so it must not take a supplement for a dataset.
        self.assertRaises(ValueError, tool.Dataset, own)

    def test_the_base_must_lie_next_to_the_supplement(self):
        own = tool.load_json(FIXTURE / "m1-scale-b-pbl-fluxes.json")
        with TemporaryDirectory() as scratch:
            path = Path(scratch) / "supplement.json"
            path.write_text(json.dumps(own), encoding="utf-8")
            self.assertRaises(FileNotFoundError, tool.load_declaration, path)
            for base in (None, {}, own["base"] | {"declaration": "../m1-scale-b.json"}):
                path.write_text(json.dumps(own | {"base": base}), encoding="utf-8")
                self.assertRaisesRegex(ValueError, "base", tool.load_declaration, path)


class SupplementRetrievalTest(ArchiveTestCase):
    """A supplement next to a complete base. No test may change a file of the base."""

    def setUp(self):
        super().setUp()
        self.run_quietly()  # The base.
        self.base, self.base_folder = self.dataset, self.folder
        self.base_state = self.files(self.base_folder)
        self.calls.clear()
        self.dataset = supplement()
        self.folder = Path(os.environ["FLEXPART_DATA_ROOT"]) / self.dataset.raw
        self.name = "era5-1994-10-24-06-pbl-fluxes.grib"

    @staticmethod
    def files(folder):
        return {path.relative_to(folder): (path.read_bytes(), path.stat().st_mtime_ns)
                for path in folder.rglob("*") if path.is_file()}

    def respond(self, product, request, path):
        if request["param"].startswith("146"):
            self.broken.setdefault(Path(path).name, flux_file(request))
        super().respond(product, request, path)

    def tearDown(self):
        self.assertEqual(self.files(self.base_folder), self.base_state)

    def test_complete_supplement_is_reused_without_a_request(self):
        found, _ = self.run_quietly()
        self.assertEqual(sorted(self.calls), sorted(self.dataset.requests))
        self.calls.clear()
        self.assertEqual((self.run_quietly()[0], self.calls), (found, []))
        self.assert_clean_staging()

    def test_base_lock_and_unfinished_base_do_not_matter_and_stay(self):
        staging = self.base_folder / ".staging"
        (staging / ".lock").write_text("running", encoding="utf-8")
        (staging / "era5-1994-10-24-ml.grib").write_bytes(b"")
        self.base_state = self.files(self.base_folder)
        found, _ = self.run_quietly(take_over=True)  # Clears only the staging of the supplement.
        self.assertEqual(found.keys(), self.dataset.requests.keys())

    def test_interrupted_retrieval_repeats_only_the_missing_file(self):
        self.broken[self.name] = ConnectionError("lost")
        error, _ = self.run_quietly()
        self.assertRegex(str(error), "1 of 4 files failed")
        self.assertRaisesRegex(ValueError, "supplement m1-scale-b-pbl-fluxes: .*\n.*missing", tool.verify_extended, self.dataset)
        self.broken.clear()
        self.calls.clear()
        self.assertEqual(len(self.run_quietly()[0]), 4)
        self.assertEqual(self.calls, [self.name])

    def test_answers_with_other_fields_are_not_published(self):
        def set_byte(place, value):
            return lambda headers: headers[5].__setitem__(place, value)

        for name, change in {
            "one message less": lambda h: h.pop(), "one more": lambda h: h.append(h[0]),
            "repeated instead of complete": lambda h: h.__setitem__(1, h[0]),
            "other parameter": set_byte(16, 142), "other table": set_byte(11, 228), "other centre": set_byte(12, 7),
            "other day": set_byte(22, 25), "other century": set_byte(32, 21), "other base time": set_byte(23, 18),
            "accumulated from the start": set_byte(26, 0), "instantaneous": set_byte(28, 0),
            "analysis": set_byte(50, 2), "ERA5T": set_byte(56, ord("5")), "other width": set_byte(67, 120),
            "other north edge": set_byte(72, 0x61), "other west edge": set_byte(73, 0), "other spacing": set_byte(84, 0xFB),
            "GRIB 2": set_byte(7, 2), "cut header": lambda h: h.__setitem__(5, h[5][:40]),
        }.items():
            with self.subTest(name):
                self.broken[self.name] = flux_file(self.dataset.requests[self.name], change)
                error, _ = self.run_quietly()
                self.assertRegex(str(error), "1 of 4 files failed")
                self.assertFalse((self.folder / self.name).exists())
                self.assertFalse((self.folder / self.name).with_suffix(".request.json").exists())
                self.assert_clean_staging()

    def test_damaged_or_foreign_files_are_rejected_and_kept(self):
        self.run_quietly()
        self.calls.clear()
        file, receipt = self.folder / self.name, (self.folder / self.name).with_suffix(".request.json")
        good, record = file.read_bytes(), json.loads(receipt.read_text(encoding="utf-8"))
        other_day = flux_file(self.dataset.requests[self.name] | {"date": "1994-10-25"})
        for name, content, text in (
            ("cut", good[:-1], "differs from its receipt"), ("changed byte", good[:-5] + b"\1" + good[-4:], "receipt"),
            ("other day with the right receipt", other_day, "another forecast start")):
            with self.subTest(name):
                file.write_bytes(content)
                if content is other_day:
                    receipt.write_text(json.dumps(record | {"sha256": historical.digest(file)}), encoding="utf-8")
                self.assertRaisesRegex(ValueError, text, tool.verify_raw, self.dataset)
                self.assertRaisesRegex(ValueError, text, tool.verify_extended, self.dataset)
                self.assertIsInstance(self.run_quietly()[0], ValueError)
                self.assertEqual((file.read_bytes(), self.calls), (content, []))
        file.write_bytes(good)
        receipt.unlink()
        self.assertRaisesRegex(ValueError, "missing", tool.verify_raw, self.dataset)

    def test_extended_identity_binds_all_files_and_no_directory(self):
        self.run_quietly()
        found = tool.verify_extended(self.dataset)
        self.assertEqual(found["base"]["raw_sha256"], tool.verify_raw(self.base))
        self.assertEqual(found["supplement"]["raw_sha256"], tool.verify_raw(self.dataset))
        self.assertEqual(found["extended_request_sha256"], tool.plan_supplement(self.dataset)["extended_request_sha256"])
        moved = supplement(raw_directory="ERA5/ETEX-1994/moved")
        self.folder.rename(self.folder.with_name("moved"))
        self.assertEqual(tool.verify_extended(moved), found)
        # The same requests with other values are another dataset.
        file = self.folder.with_name("moved") / self.name
        file.write_bytes(flux_file(moved.requests[self.name], lambda headers: headers.reverse()))
        receipt = file.with_suffix(".request.json")
        receipt.write_text(json.dumps(json.loads(receipt.read_text(encoding="utf-8"))
                                      | {"sha256": historical.digest(file)}), encoding="utf-8")
        self.assertNotEqual(tool.verify_extended(moved)["extended_raw_sha256"], found["extended_raw_sha256"])

    def test_commands_tell_the_supplement_from_the_whole(self):
        def command(*arguments):
            output = StringIO()
            with redirect_stdout(output), redirect_stderr(output):
                try:
                    tool.main([str(argument) for argument in arguments])
                except SystemExit as stop:
                    return stop.code, output.getvalue()
            return json.loads(output.getvalue()[output.getvalue().index("{\n"):])

        path = FIXTURE / "m1-scale-b-pbl-fluxes.json"
        self.assertEqual(command("retrieve", path)["state"], "SUPPLEMENT_COMPLETE")
        self.assertEqual(command("verify-raw", path)["state"], "COMPLETE")
        damaged = self.base_folder / "era5-1994-10-24-ml.grib"
        content, time = self.base_state[damaged.relative_to(self.base_folder)]
        damaged.unlink()
        code, text = command("verify-raw", path)
        self.assertEqual(code, 1)
        self.assertRegex(text, "base m1-scale-b: .*\n.*missing")
        partial = command("verify-raw", "--supplement-only", path)
        self.assertEqual((partial["state"], partial["files"]), ("SUPPLEMENT_COMPLETE", 4))
        self.assertNotIn("extended_raw_sha256", partial)
        damaged.write_bytes(content)
        os.utime(damaged, ns=(time, time))
        self.assertEqual(command("verify-raw", "--supplement-only", FIXTURE / "m1-scale-b.json")[0], 1)
        self.assertEqual(command("verify", "--declaration", path, FIXTURE / "m1-scale-b.dataset.json")[0], 1)
        self.assertEqual(command("adopt", path, self.folder)[0], 1)
        self.assertEqual(command("plan", "--bundle", path)[0], 1)


class ManifestTest(unittest.TestCase):
    def setUp(self):
        self.dataset = tool.Dataset(declaration())
        self.manifest = tool.load_json(FIXTURE / "m1-scale-b.dataset.json")

    def changed(self, change):
        """A changed manifest whose own identity is right again."""
        manifest = copy.deepcopy(self.manifest)
        change(manifest)
        content = {key: value for key, value in manifest.items() if key not in ("dataset_sha256", "evidence")}
        return manifest | {"dataset_sha256": tool.canonical_sha256(content)}

    def test_committed_manifest_is_the_accepted_preparation(self):
        receipt = tool.load_json(RECEIPT)
        self.assertEqual(tool.manifest_of_receipt(self.dataset, receipt), self.manifest)
        self.assertEqual([entry["sha256"] for entry in self.manifest["analyses"]],
                         [member["sha256"]["complete.grib"] for member in receipt["members"].values()])
        self.assertEqual([entry["valid_time_epoch_seconds"] for entry in self.manifest["analyses"]],
                         [member["epoch_s"] for member in receipt["members"].values()])

    def test_wrong_manifests_are_rejected(self):
        edited = copy.deepcopy(self.manifest)
        edited["analyses"][0]["sha256"] = "0" * 64
        self.assertRaisesRegex(ValueError, "changed after", tool.check_manifest, edited)
        for name, change in {
            "missing analysis": lambda m: m["analyses"].pop(4),
            "missing halo": lambda m: m["analyses"].pop(),
            "repeated analysis": lambda m: m["analyses"].insert(3, m["analyses"][3]),
            "order": lambda m: m["analyses"].reverse(),
            "time": lambda m: m["analyses"][2].update(valid_time_epoch_seconds=782_946_001),
            "path": lambda m: m["analyses"][2].update(file="../complete.grib"),
            "hash": lambda m: m["analyses"][2].update(sha256="abc"),
            "size": lambda m: m["analyses"][2].update(bytes=0),
            "grid": lambda m: m["grid"].update(nx=120), "spacing": lambda m: m["grid"].update(dx_deg=0.1),
            "raw file": lambda m: m["raw"].pop(), "request": lambda m: m["raw"][2]["request"].update(param="135"),
            "request identity": lambda m: m.update(request_sha256="0" * 64),
            "flex_extract": lambda m: m["preprocessor"].update(flex_extract_commit="0" * 40),
            "calc_etadot": lambda m: m["preprocessor"].update(calc_etadot_sha256="0" * 64),
            "ecCodes": lambda m: m["preparation"].update(eccodes="2.41.0"),
            "rrint": lambda m: m["preparation"].update(rrint=1),
            "levels": lambda m: m["hybrid_a_interface_pa"].pop(),
            "hybrid order": lambda m: m["hybrid_b_interface"].reverse(),
            "no provider": lambda m: m.pop("provider"), "unknown key": lambda m: m.update(note="x"),
            "schema": lambda m: m.update(schema="flexpart-gpu.prepared-dataset.v2"),
        }.items():
            with self.subTest(name), self.assertRaises(ValueError):
                tool.check_manifest(self.changed(change))

    def test_committed_extended_manifest_is_the_base_with_fluxes(self):
        """Receipt of the real preparation: without the four records each file is that of the base."""
        extended = tool.load_json(FIXTURE / "m1-scale-b-pbl-fluxes.dataset.json")
        found, declared = tool.check_manifest(extended), supplement()
        self.assertEqual((found.id, found.extended_requests), (declared.id, declared.extended_requests))
        evidence = extended["evidence"]["analyses"]
        self.assertEqual([record["without_fluxes_sha256"] for record in evidence.values()],
                         [entry["sha256"] for entry in self.manifest["analyses"]])
        self.assertEqual(extended["raw"][:len(self.manifest["raw"])], self.manifest["raw"])
        for name in evidence:
            self.assertEqual(set(evidence[name]["fluxes"]), {"146", "176", "180", "181"}, name)

    def test_extended_manifest_names_base_and_all_raw_data(self):
        """The key ``supplement`` is additive: the manifest of the base stays as it is (#623)."""
        dataset = supplement()
        raw = {entry["file"]: entry["sha256"] for entry in self.manifest["raw"]}
        raw |= {name: f"{index:064x}" for index, name in enumerate(dataset.requests)}
        preparation = self.manifest["preparation"] | {"surface_fluxes": tool.FLUX_PREPARATION}
        members = {Path(entry["file"]).parent.name: entry for entry in self.manifest["analyses"]}
        hybrid = self.manifest["hybrid_a_interface_pa"], self.manifest["hybrid_b_interface"]
        base, self.manifest = self.manifest, tool.build_manifest(dataset, raw, hybrid, preparation, members, {})
        found = tool.check_manifest(self.manifest)
        self.assertEqual((found.id, found.base.id, found.requests), (dataset.id, "m1-scale-b", dataset.requests))
        self.assertEqual(self.manifest["raw"][:len(base["raw"])], base["raw"])
        self.assertEqual({key for key in self.manifest if self.manifest[key] != base.get(key)},
                         {"dataset_sha256", "id", "preparation", "request_sha256", "raw", "supplement", "evidence"})
        other = "0" * 64
        for name, change in {
            "no supplement": lambda m: m.pop("supplement"),
            "no flux preparation": lambda m: m["preparation"].pop("surface_fluxes"),
            "other flux preparation": lambda m: m["preparation"]["surface_fluxes"].update(sign="upward"),
            "base": lambda m: m["supplement"]["base"].update(id=dataset.id),
            "base requests": lambda m: m["supplement"]["base"].update(request_sha256=other),
            "requests": lambda m: m["supplement"].update(request_sha256=other),
            "parameters": lambda m: m["supplement"]["parameters"].pop(),
            "raw identity": lambda m: m["supplement"].update(extended_raw_sha256=other),
            "raw file": lambda m: m["raw"].pop(), "raw hash": lambda m: m["raw"][-1].update(sha256=other[:-1] + "9"),
            "unknown key": lambda m: m["supplement"].update(note="x"),
        }.items():
            with self.subTest(name), self.assertRaises(ValueError):
                tool.check_manifest(self.changed(change))
        self.manifest = base
        with self.assertRaisesRegex(ValueError, "surface fluxes"):
            tool.check_manifest(self.changed(lambda m: m["preparation"].update(surface_fluxes=tool.FLUX_PREPARATION)))

    def test_adoption_needs_the_accepted_files_and_keeps_the_receipt(self):
        receipt = tool.load_json(RECEIPT)
        with TemporaryDirectory() as scratch:
            prepared = Path(scratch)
            for index, (name, member) in enumerate(receipt["members"].items()):
                file = prepared / "members" / name / "complete.grib"
                file.parent.mkdir(parents=True)
                file.write_bytes(bytes([index]) * 100)
                member["bytes"]["complete.grib"], member["sha256"]["complete.grib"] = 100, historical.digest(file)
            (prepared / "preparation.json").write_text(json.dumps(receipt), encoding="utf-8")
            before = (prepared / "preparation.json").read_bytes()
            damaged = prepared / "members/1994102400/complete.grib"
            content = damaged.read_bytes()
            damaged.write_bytes(content[:-1])
            self.assertRaisesRegex(ValueError, "changed", tool.adopt, self.dataset, prepared)
            self.assertEqual(sorted(path.name for path in prepared.iterdir()), ["members", "preparation.json"])
            damaged.write_bytes(content)
            manifest = tool.adopt(self.dataset, prepared)
            self.assertEqual(tool.verify_manifest(prepared / "dataset.json", self.dataset), manifest)
            self.assertEqual((prepared / "preparation.json").read_bytes(), before)
            self.assertRaisesRegex(ValueError, "exists", tool.adopt, self.dataset, prepared)
            other = tool.Dataset(declaration("m1-scale-c"))
            self.assertRaisesRegex(ValueError, "another declaration", tool.verify_manifest, prepared / "dataset.json", other)
            damaged.unlink()
            self.assertRaisesRegex(ValueError, "missing", tool.verify_manifest, prepared / "dataset.json")

    def test_foreign_preparations_are_not_adopted(self):
        for name, change in {
            "state": lambda r: r.update(state="FAIL"), "grid": lambda r: r["grid"].update(nx=120),
            "calc_etadot": lambda r: r["preparation"].update(calc_etadot_sha256="0" * 64),
            "ecCodes": lambda r: r["preparation"].update(eccodes="2.41.0"),
            "member": lambda r: r["members"].pop("1994102400"), "raw": lambda r: r["raw_sha256"].popitem(),
        }.items():
            receipt = tool.load_json(RECEIPT)
            change(receipt)
            with self.subTest(name), self.assertRaises(ValueError):
                tool.manifest_of_receipt(self.dataset, receipt)

    def test_preprocessor_constants_equal_the_decoder(self):
        source = (ROOT / "src/io/prepared_flex_extract.rs").read_text(encoding="utf-8")
        self.assertIn(f'"{tool.CALC_ETADOT_SHA256}"', source)
        self.assertIn(f'"{tool.FLEX_EXTRACT_COMMIT}"', source)


if __name__ == "__main__":
    unittest.main()
