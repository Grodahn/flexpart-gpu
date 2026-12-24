"""Offline controls of the paired early benchmark (#199): each defect must stop a comparison."""
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import early_paired as paired  # noqa: E402

WORKLOAD = paired.load_workload()
WEATHER = paired.load(paired.ROOT / WORKLOAD["weather"]["decoded"])
HEIGHTS = np.arange(13, dtype="<f4") * 250


def probe():
    nodes = np.ones(72 * 32 * 13, dtype="<f4")
    winds = {"u": 10 * nodes, "v": 0 * nodes, "w": 0 * nodes}
    return {"grid": [72, 32, 6.0, 47.0, 0.25, 0.25], "heights": [HEIGHTS, HEIGHTS],
            "winds": [dict(winds), {name: field.copy() for name, field in winds.items()}]}


def candidate():
    return {"shared_height": {"device_heights_m_agl": HEIGHTS.tolist()}, "prepared_winds": probe()["winds"]}


def verdict(weather=WEATHER, original=None, ours=None):
    case = paired.case_document(WORKLOAD, 1000, HEIGHTS)
    return paired.input_audit(WORKLOAD, weather, original or probe(), ours or candidate(), case)["verdict"]


class Workload(unittest.TestCase):
    def test_paired_column_equals_decoded_weather(self):
        column = paired.load(paired.ROOT / WORKLOAD["candidate"]["source_snapshot"])
        fields = {field["id"]: field["values"] for field in column["fields"]}
        met = WORKLOAD["candidate"]["meteorology"]
        for member in WEATHER["members"]:
            surface = member["surface"]
            self.assertEqual(member["grid"], WORKLOAD["candidate"]["grid"])
            for name in ("temperature", "specific_humidity"):
                self.assertEqual(fields[name], member["upper_air"][name])
            for name in ("surface_pressure", "orography", "temperature2m", "dewpoint2m"):
                self.assertEqual(fields[name], [surface[name]])
            for name, key in (("wind_u", "wind_u_m_s"), ("wind_v", "wind_v_m_s"), ("omega", "native_omega_pa_s")):
                self.assertEqual(set(member["upper_air"][name]), {met[key]})
            for name in ("wind_u10m", "wind_v10m"):
                self.assertEqual(surface[name], met[name + "_m_s"])
            vertical = column["vertical_coordinate"]
            self.assertEqual(vertical["hybrid_a_interface_pa"], member["hybrid_a_interface_pa"])
            self.assertEqual(vertical["hybrid_b_interface"], member["hybrid_b_interface"])

    def test_paired_workload_keeps_the_predecessor_physics_and_release(self):
        old = paired.load(paired.ROOT / "fixtures/benchmarks/early-11.1-v2.json")["candidate"]
        changed = {key for key in old if old[key] != WORKLOAD["candidate"].get(key)}
        self.assertEqual(changed, {"max_warmup_steps", "end_timestamp", "coverage_seconds", "source_snapshot",
                                   "source_snapshot_sha256"})

    def test_paired_deck_differs_between_sizes_in_release_only(self):
        small, large = (paired.render_case(paired.case_document(WORKLOAD, count, HEIGHTS))
                        for count in WORKLOAD["particle_counts"])
        self.assertEqual({name for name in small if small[name] != large[name]}, {"RELEASES"})

    def test_paired_particle_output_selects_exactly_four_fields(self):
        text = "&PARTOPTIONS\n  LONGITUDE= .true., !\n  PV= .true., !\n  MASS= .false.,\n  /\n"
        self.assertEqual(paired.set_particle_output(text, ["LONGITUDE", "MASS"]),
                         "&PARTOPTIONS\n  LONGITUDE=.true.,\n  PV=.false.,\n  MASS=.true.,\n  /\n")
        with self.assertRaises(paired.PairedError):
            paired.set_particle_output(text, ["HEIGHT"])


class Admission(unittest.TestCase):
    def test_paired_admission_accepts_only_exact_inputs_and_heights(self):
        self.assertEqual(verdict(), "INPUT_EQUIVALENT")
        weather = copy.deepcopy(WEATHER)
        weather["members"][1]["surface"]["temperature2m"] += 1
        self.assertEqual(verdict(weather=weather), "INPUT_MISMATCH")
        original = probe()
        original["heights"][1] = np.nextafter(HEIGHTS, np.float32(np.inf))
        self.assertEqual(verdict(original=original), "INPUT_MISMATCH")
        original = probe()
        original["grid"][0] = 71
        self.assertEqual(verdict(original=original), "INPUT_MISMATCH")

    def test_paired_prepared_wind_follows_the_registered_policy_at_every_node(self):
        # The #80 limit is 1.01e-4 m/s at 10 m/s and 1e-6 m/s at rest.
        for name, shift, expected in (("u", 9e-5, "INPUT_EQUIVALENT"), ("u", 1.2e-4, "INPUT_MISMATCH"),
                                      ("w", 9e-7, "INPUT_EQUIVALENT"), ("w", 2e-6, "INPUT_MISMATCH"),
                                      ("v", np.nan, "INPUT_MISMATCH")):
            for side in ("original", "ours"):
                document = {"original": probe, "ours": candidate}[side]()
                document["winds" if side == "original" else "prepared_winds"][1][name][3] += shift
                with self.subTest(name=name, shift=shift, side=side):
                    self.assertEqual(verdict(**{side: document}), expected)
        # Equal ranges do not hide a node at the wrong place.
        ours, original = candidate(), probe()
        ours["prepared_winds"][0]["u"][3] = original["winds"][0]["u"][4] = 11
        self.assertEqual(verdict(original=original, ours=ours), "INPUT_MISMATCH")

    def test_paired_wind_file_must_be_complete(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "winds"
            np.arange(12, dtype="<f4").tofile(path)
            self.assertEqual(paired.read_candidate_winds(path, 2)[1]["v"].tolist(), [8, 9])
            with self.assertRaises(paired.PairedError):
                paired.read_candidate_winds(path, 3)

    def test_paired_campaign_refuses_without_admission(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "admission").mkdir()
            executable = root / "bench"
            executable.write_bytes(b"x")
            report = root / "admission/input-equivalence.json"
            report.write_text("{}")
            session = mock.Mock(output=root, workload=WORKLOAD)
            valid = {"verdict": "INPUT_EQUIVALENT", "report_sha256": paired.digest(report),
                     "candidate_executable_sha256": paired.digest(executable), "manifest_sha256": paired.digest(paired.MANIFEST)}
            for key in valid:
                (root / "admission/admission.json").write_text(json.dumps(valid | {key: "INPUT_MISMATCH"}))
                with self.assertRaisesRegex(paired.PairedError, "no valid admission"):
                    paired.campaign(session, executable, 3, 1)
            (root / "admission/admission.json").write_text(json.dumps(valid))
            with self.assertRaisesRegex(paired.PairedError, "too few repetitions"):
                paired.campaign(session, executable, 2, 1)
            with self.assertRaisesRegex(paired.PairedError, "only registered"):
                paired.campaign(session, executable, 3, 1, [100000, 500000])
            self.assertFalse((root / "runs").exists())


class Results(unittest.TestCase):
    def test_paired_final_state_reads_both_layouts(self):
        rows = np.zeros(2, paired.PARTICLE)
        rows["cell"], rows["fraction"], rows["z"], rows["flags"] = [16, 12], [0.5, 0.0], 100, 1
        rows["mass"][:, 0] = 1
        with tempfile.TemporaryDirectory() as folder:
            gpu, raw = Path(folder) / "gpu", Path(folder) / "raw"
            rows.tofile(gpu)
            np.repeat(np.array([10.125, 50, 100, 1], "<f4"), 2).tofile(raw)
            ours, original = paired.candidate_state(gpu, WORKLOAD["candidate"]), paired.original_state(raw, 2)
            result = paired.state_difference(ours, original, 2)
            self.assertEqual(set(result["largest_absolute_difference"].values()), {0.0})
            self.assertEqual(result["mass_sum_kg"], {"candidate": 2.0, "original": 2.0})
            np.repeat(np.array([10.125, 50, 100, -1], "<f4"), 2).tofile(raw)
            for count in (2, 3):
                with self.assertRaises(paired.PairedError):
                    paired.original_state(raw, count)

    def test_paired_order_alternates_and_summary_excludes_warmup(self):
        order = list(paired.attempt_order(["gpu", "original-1"], 3))
        self.assertEqual([arm for _, arm in order[::2]], ["gpu", "original-1", "gpu", "original-1"])
        seconds = {"gpu": 2.0, "original-1": 8.0, "original-4": 4.0}
        rows = [{"arm": arm, "particles": 5, "warmup": index == 0, "model_wall_seconds": 99.0 if index == 0 else seconds[arm],
                 "final_state_sha256": "a" if arm != "original-4" else "b"}
                for index, arm in paired.attempt_order(list(seconds), 3)]
        ratios = paired.summarize(rows)["ratios"]
        self.assertEqual(ratios["original-1/5"], {"final_state_equals_single_thread": True, "original_over_gpu": 4.0})
        self.assertIsNone(ratios["original-4/5"]["original_over_gpu"])

    def test_paired_manifest_binds_files_per_profile_and_rejects_a_change(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            for name in ("weather", "admission", "runs"):
                (root / name).mkdir()
            (root / "weather/EN2024010100").write_bytes(b"grib")
            (root / "admission/input-equivalence.json").write_text("{}")
            executable = root / "bench"
            executable.write_bytes(b"x")
            rows = []
            for count in WORKLOAD["particle_counts"]:
                for index, arm in paired.attempt_order(["gpu", "original-1"], 3):
                    directory = root / "runs" / f"{arm}-{count}-{index}"
                    (directory / "output").mkdir(parents=True)
                    (directory / "output/state").write_text(directory.name)
                    if arm != "gpu":
                        paired.save(directory / "case.json", paired.case_document(WORKLOAD, count, HEIGHTS))
                    rows.append({"arm": arm, "particles": count, "repetition": index, "warmup": index == 0,
                                 "directory": directory.name, "profile": {"id": arm, "version": 1},
                                 "adapter": {"name": "a", "backend": "b", "driver_info": "c"}})
            session = mock.Mock(output=root, workload=WORKLOAD, image="sha256:image", executable_sha256="a" * 64)
            session.selection.pinned_commit = "c" * 40
            paired.write_manifest(session, executable, "b" * 40, rows, "original-1")
            path = root / "run-manifest-original-1.json"
            document = paired.load(path)
            self.assertEqual((document["attribution"]["state"], len(document["executions"])), ("VERIFIED", 16))
            changed = root / "runs/gpu-100000-1/output/state"
            changed.write_text("changed")
            with self.assertRaises(paired.provenance.ProvenanceError):
                paired.provenance.verify_artifact_set(
                    path, [("gpu-100000-1/output/state", changed, "candidate")], search_roots=[root / "runs"])


if __name__ == "__main__":
    unittest.main()
