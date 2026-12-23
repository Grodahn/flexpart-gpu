"""Negative controls of the #446 comparison. All evidence here is synthetic (analytical level)."""
import copy
import json
import math
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import m1_registered_score as scoring  # noqa: E402
import m1_registered_synthetic as synthetic  # noqa: E402
from m1_execution_permit import REGISTRATION, Blocked  # noqa: E402

DOCUMENT = json.loads(REGISTRATION.read_bytes())
LANES = DOCUMENT["scope"]["lanes"]
RECORDS = {record["id"][-1]: record | {"lanes": LANES} for record in DOCUMENT["cases"]}
CANDIDATE_UNITS = {**scoring.UNITS, "time": "epoch_s"}


class Pair:
    """Mutable raw evidence of both programs for one case."""

    def __init__(self, name):
        self.record = RECORDS[name]
        # One deep copy per object: the generator shares lists between lanes and modes.
        self.modes = json.loads(json.dumps(synthetic.original_modes(self.record, LANES)))
        self.device = json.loads(json.dumps(synthetic.observation(self.record, LANES)))
        self.original_units, self.candidate_units = dict(synthetic.UNITS), dict(CANDIDATE_UNITS)

    def score(self):
        old = scoring.normalize_original(self.record, self.modes, self.original_units)
        new = scoring.normalize_candidate(self.record, self.device, self.candidate_units)
        return scoring.score_case(self.record, DOCUMENT["projection_bounds"], old, new)

    @property
    def trace(self):
        return self.modes["trace"]["trace"]

    def rows(self, step, stage):
        return [row for row in self.trace if row["itime"] == (step - 1) * 900 and row["stage"] == stage]

    def shift(self, step, axis, delta):
        """Move the corrector of all device lanes and the state and export that follow from it."""
        for lane, row in enumerate(self.device["steps"][step - 1]["lanes"]):
            position = [value + delta * (n == axis) for n, value in enumerate(row["final_grid_xyz"])]
            row["final_grid_xyz"] = row["corrector_grid_xyz"] = position
            if step < self.record["steps"]:
                follower = self.device["steps"][step]["lanes"][lane]
                follower["current_grid_xyz"] = position
                follower["predictor_state_words"][6:9] = synthetic.scale_words(position[1])
            for export in self.device["exports"]:
                if export["epoch_s"] == self.record["release"]["epoch_s"] + step * 900:
                    export["lanes"][lane].update(zip(("lon_deg", "lat_deg", "z_m_agl"), synthetic.geographic(position)))


class ScoreTest(unittest.TestCase):
    def assert_blocked(self, pair, reason):
        with self.assertRaisesRegex(Blocked, reason):
            pair.score()

    def test_centred_programs_pass_every_registered_case(self):
        for name in "ABCDE":
            result = Pair(name).score()
            self.assertEqual((result["outcome"], result["failures"]), ("PASS", []), name)
            scored = sum(2 for stage in RECORDS[name]["stages"] if "exit" not in stage)
            self.assertEqual(result["scored_stage_lanes"], scored * LANES)
            left = 16 if name == "D" else 0
            self.assertEqual((result["final_mass_kg"]["airborne_kg"], result["final_mass_kg"]["horizontal_exit_kg"]), (16 - left, left))
            self.assertEqual([row["state"] for row in result["projection"].values()], ["PASS", "PASS"])

    def test_case_d_leaves_in_the_predictor_of_step_10_without_a_second_query(self):
        pair = Pair("D")
        result = pair.score()
        self.assertEqual(result["fate"]["original"], [(10, "predictor", "east")])
        self.assertEqual(result["fate"]["candidate"], [(10, "predictor", "east")])
        self.assertEqual(result["projection"]["original"]["exports_after_exit"], LANES)
        path = scoring.normalize_candidate(pair.record, pair.device, CANDIDATE_UNITS)
        self.assertFalse([row for row in path["queries"] if (row["step"], row["stage"]) == (10, "endpoint")])
        self.assertFalse([row for row in path["samples"] if row["step"] > 10 or (row["step"] == 10 and row["stage"] != "current")])

    def test_numerical_budget_applies_per_axis_and_stage(self):
        for axis in range(3):
            limit = RECORDS["A"]["stages"][1]["corrector"]["budget_native"][axis]
            for sign in (-1, 1):
                pair = Pair("A")
                pair.shift(2, axis, sign * limit * 1.01)
                result = pair.score()
                self.assertEqual(result["outcome"], "NUMERICAL_BUDGET_EXCEEDED")
                first = next(row for row in result["failures"] if row["check"] == "position")
                self.assertEqual((first["step"], first["stage"], first["axis"], len(first["particles"])),
                                 (2, "corrector", scoring.AXES[axis], LANES))
                self.assertEqual(math.copysign(1, first["signed_error"]), sign)
                pair = Pair("A")
                pair.shift(2, axis, sign * limit * 0.9)
                self.assertFalse([row for row in pair.score()["failures"] if row["check"] == "position"])

    def test_scientific_ceiling_is_a_separate_worse_outcome(self):
        pair = Pair("A")
        pair.shift(2, 0, 1.5 * RECORDS["A"]["scientific_ceiling"]["native"][0])
        result = pair.score()
        self.assertEqual(result["outcome"], "SCIENTIFIC_CEILING_EXCEEDED")
        self.assertIn("NUMERICAL_BUDGET_EXCEEDED", {row["outcome"] for row in result["failures"]})

    def test_equal_programs_outside_the_tube_fail(self):
        pair = Pair("A")
        box = RECORDS["A"]["stages"][-1]["corrector"]["box"]
        shift = box[2][1] - box[2][0]
        pair.shift(4, 2, shift)
        for row in pair.rows(4, "final"):
            row["position"]["z"] += shift
        for row in pair.modes["pristine"]["native"]["rows"]:
            if row["time_s"] == 3600:
                row["lon_lat_z_mass"][2] += shift
        result = pair.score()
        self.assertEqual(result["outcome"], "NUMERICAL_BUDGET_EXCEEDED")
        self.assertEqual({row["check"] for row in result["failures"]}, {"original outside its tube", "candidate outside its tube"})

    def test_initial_encoding_has_no_budget(self):
        for program in ("original", "candidate"):
            pair = Pair("A")
            if program == "candidate":
                for row in pair.device["steps"][0]["lanes"]:
                    row["current_grid_xyz"][2] += 1e-6
            else:
                for row in pair.rows(1, "current_above"):
                    row["position"]["z"] += 1e-6
            first = pair.score()["first_failure"]
            self.assertEqual((first["outcome"], first["check"]), ("NUMERICAL_BUDGET_EXCEEDED", f"{program} initial encoding"))

    def test_missing_and_duplicate_original_rows_are_blocked(self):
        for stage in ("current_above", "predictor_raw_above", "predictor_placed", "endpoint", "corrector_raw", "final"):
            pair = Pair("A")
            pair.trace.remove(pair.rows(2, stage)[3])
            self.assert_blocked(pair, "missing")
            pair = Pair("A")
            pair.trace.append(copy.deepcopy(pair.rows(2, stage)[3]))
            self.assert_blocked(pair, "duplicate original row")
        pair = Pair("A")
        pair.modes["trace"]["trace"] = [row for row in pair.trace if row["ipart"] != 7]
        self.assert_blocked(pair, "missing stage")
        pair = Pair("A")
        pair.modes["trace"]["trace"] = [row for row in pair.trace if row["itime"] != 900]
        self.assert_blocked(pair, "missing stage")

    def test_missing_duplicate_and_reordered_lanes_are_blocked(self):
        def drop(rows):
            rows.pop()

        def repeat(rows):
            rows[5] = copy.deepcopy(rows[4])

        def swap(rows):
            rows[4], rows[5] = rows[5], rows[4]

        for change in (drop, repeat, swap):
            pair = Pair("A")
            change(pair.device["steps"][1]["lanes"])
            self.assert_blocked(pair, "missing, duplicate or reordered candidate lane")
        for change in (drop, repeat, swap):
            pair = Pair("B")
            change(pair.device["steps"])
            self.assert_blocked(pair, "missing, duplicate or extra candidate step")

    def test_missing_stage_or_nonfinite_value_is_never_filled(self):
        for key in ("current_grid_xyz", "predictor_grid_xyz", "final_grid_xyz", "current_wind_m_s", "endpoint_wind_m_s"):
            for value in (None, [math.nan, 0.0, 0.0]):
                pair = Pair("A")
                pair.device["steps"][1]["lanes"][2][key] = value
                with self.assertRaises((Blocked, TypeError)):
                    pair.score()

    def test_one_different_lane_is_blocked(self):
        pair = Pair("A")
        row = pair.device["steps"][3]["lanes"][9]
        row["final_grid_xyz"] = row["corrector_grid_xyz"] = [row["final_grid_xyz"][0], row["final_grid_xyz"][1], row["final_grid_xyz"][2] + 1e-5]
        self.assert_blocked(pair, "particle 10 differs from particle 1")

    def test_broken_state_between_steps_is_blocked(self):
        pair = Pair("A")
        for row in pair.device["steps"][2]["lanes"]:
            row["current_grid_xyz"] = [row["current_grid_xyz"][0], row["current_grid_xyz"][1], row["current_grid_xyz"][2] + 1e-5]
        self.assert_blocked(pair, "broken state between steps 2 and 3")

    def test_wrong_units_are_blocked(self):
        for key in ("horizontal", "vertical", "wind", "mass", "time"):
            for side in ("original_units", "candidate_units"):
                pair = Pair("A")
                getattr(pair, side)[key] = "km"
                self.assert_blocked(pair, "wrong units")
        for key in ("time", "z", "m001"):
            pair = Pair("A")
            pair.modes["pristine"]["native"]["units"][key] = "hours"
            self.assert_blocked(pair, "wrong units of the native output")

    def test_wrong_time_bracket_status_or_dispatch_is_blocked(self):
        def bracket(step):
            step["sampling"][4]["bracket"]["weights"]["dt1_seconds"] += 900

        def status(step):
            step["sampling"][0]["status"][3] = 1

        def error_word(step):
            step["device_status"][-1] = 1

        def dispatch(step):
            step["operators"].remove("resident-petterssen")

        for change, reason in ((bracket, "time bracket"), (status, "sample status"), (error_word, "device status"), (dispatch, "device dispatch")):
            pair = Pair("C")
            change(pair.device["steps"][2])
            self.assert_blocked(pair, reason)

    def test_x_scale_of_the_device_must_be_the_registered_one(self):
        pair = Pair("A")
        for row in pair.device["steps"][1]["lanes"]:
            row["predictor_state_words"][8] += 100
        self.assert_blocked(pair, "another device X scale")

    def test_original_exit_at_another_step_or_edge_is_a_fate_mismatch(self):
        pair = Pair("E")
        for row in pair.rows(12, "predictor_placed"):
            row["nstop"] = True
            row["position"]["xlon"] = 64.1
        pair.modes["trace"]["trace"] = [row for row in pair.trace if row["itime"] != 11 * 900 or row["stage"] in (
            "current_above", "predictor_raw_above", "predictor_placed")]
        result = pair.score()
        self.assertEqual(result["outcome"], "FATE_MISMATCH")
        self.assertEqual(result["fate"]["original"], [(12, "predictor", "east")])
        pair = Pair("D")
        for row in pair.rows(10, "predictor_placed"):
            row["position"].update(xlon=60.0, ylat=40.1)
        self.assertEqual(pair.score()["fate"]["original"], [(10, "predictor", "north")])
        self.assertEqual(pair.score()["outcome"], "FATE_MISMATCH")

    def test_one_program_that_stays_inside_is_a_fate_mismatch(self):
        # Another case under the record of D: the candidate never leaves, the original does.
        pair = Pair("D")
        stay = synthetic.observation(RECORDS["D"] | {"stages": [
            row if "exit" not in row else {k: v for k, v in RECORDS["D"]["stages"][-2].items()} for row in RECORDS["D"]["stages"]]
            + [RECORDS["D"]["stages"][-2]] * 2}, LANES)
        pair.device = json.loads(json.dumps(stay))
        result = pair.score()
        self.assertEqual(result["outcome"], "FATE_MISMATCH")
        self.assertEqual(result["fate"]["candidate"], [])
        self.assertIn("MASS_MISMATCH", {row["outcome"] for row in result["failures"]})

    def test_second_wind_query_after_the_exit_is_forbidden(self):
        pair = Pair("D")
        for row in list(pair.rows(10, "predictor_placed")):
            pair.trace.append({"itime": row["itime"], "ipart": row["ipart"], "stage": "endpoint", "position": dict(row["position"]),
                               "grid": 0, "applied_wind_m_s": synthetic.WIND, "sampled_wind_m_s": synthetic.WIND,
                               "sample_time_s": row["itime"] + 900,
                               "member_times_s": [epoch - pair.record["release"]["epoch_s"] for epoch in synthetic.members(pair.record, 10)]})
        result = pair.score()
        self.assertEqual(result["outcome"], "FATE_MISMATCH")
        self.assertIn("original wind query after its exit", {row["check"] for row in result["failures"]})
        # The candidate records a query status, so a second query appears there as a corrector exit.
        pair = Pair("D")
        step = pair.device["steps"][9]
        for lane in step["lanes"]:
            lane["endpoint_query"]["active"] = 1
            lane["predictor_grid_xyz"], lane["endpoint_wind_m_s"] = [63.9, 30.0, 8400.0], synthetic.WIND
            lane["predictor_state_words"][9:12] = synthetic.scale_words(30.0)
        for sample in step["sampling"][3:]:
            sample["status"] = [0] + [2] * LANES
        step["device_status"] = [word for sample in step["sampling"] for word in sample["status"]] + [0]
        result = pair.score()
        self.assertEqual(result["outcome"], "FATE_MISMATCH")
        self.assertEqual(result["fate"]["candidate"], [(10, "corrector", None)])

    def test_position_after_the_exit_is_rejected(self):
        pair = Pair("D")
        pair.device["steps"][10]["lanes"][0]["current_grid_xyz"] = [64.0, 30.0, 8400.0]
        self.assert_blocked(pair, "position of a stopped lane")
        pair = Pair("D")
        pair.device["exports"][-1]["lanes"][0] = pair.device["exports"][0]["lanes"][0]
        self.assert_blocked(pair, "extra output checkpoint")

    def test_original_must_leave_inside_the_registered_exit_box(self):
        pair = Pair("D")
        for row in pair.rows(10, "predictor_placed"):
            row["position"]["xlon"] += 0.01
        self.assertEqual(pair.score()["first_failure"]["check"], "original outside its exit box")

    def test_wrong_mass_balance_fails(self):
        def lost(device):
            device["steps"][9]["device_ledger"]["total"]["horizontal_exit_kg"] = 15.0

        def kept(device):
            device["terminal_device_ledger"]["total"].update(airborne_kg=16.0, horizontal_exit_kg=0.0)

        def other(device):
            device["steps"][2]["device_ledger"]["total"].update(airborne_kg=15.0, dry_kg=1.0)

        for change in (lost, kept, other):
            pair = Pair("D")
            change(pair.device)
            for row in [*(step["device_ledger"] for step in pair.device["steps"]), pair.device["terminal_device_ledger"]]:
                row["species"] = [dict(row["total"])]
            self.assertEqual(pair.score()["outcome"], "MASS_MISMATCH")
        pair = Pair("A")
        pair.modes["pristine"]["native"]["rows"][0]["lon_lat_z_mass"][3] = 0.5
        self.assertEqual(pair.score()["outcome"], "MASS_MISMATCH")
        pair = Pair("A")
        pair.device["steps"][1]["device_ledger"]["species"] = []
        self.assert_blocked(pair, "device ledger species")

    def test_missing_output_checkpoint_is_blocked(self):
        pair = Pair("A")
        del pair.device["exports"][1]
        self.assert_blocked(pair, "missing output checkpoint")
        pair = Pair("A")
        native = pair.modes["pristine"]["native"]
        native["times_s"].remove(1800)
        native["rows"] = [row for row in native["rows"] if row["time_s"] != 1800]
        self.assert_blocked(pair, "missing")
        pair = Pair("A")
        pair.modes["pristine"]["native"]["rows"][4]["lon_lat_z_mass"] = None
        self.assert_blocked(pair, "native output misses particle 5")

    def test_projection_error_is_reported_apart_from_the_positions(self):
        pair = Pair("A")
        for row in pair.device["exports"][1]["lanes"]:
            row["lon_deg"] += 1e-5
        case = pair.score()
        self.assertEqual((case["outcome"], case["projection"]["candidate"]["state"]), ("PASS", "FAIL"))


def paths():
    pairs = {RECORDS[name]["id"]: Pair(name) for name in "ABCDE"}
    return ({name: scoring.normalize_original(p.record, p.modes, p.original_units) for name, p in pairs.items()},
            {name: scoring.normalize_candidate(p.record, p.device, p.candidate_units) for name, p in pairs.items()})


class VerdictTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.original, cls.candidate = paths()
        cls.first = next(iter(cls.original))

    def score(self, original=None, candidate=None, repeats=None):
        return scoring.score(DOCUMENT, original or self.original, candidate or self.candidate,
                             repeats or {"original": True, "candidate": True}, scoring.SYNTHETIC, "synthetic")

    def test_one_verdict_covers_all_cases(self):
        verdict = self.score()
        self.assertEqual((verdict["gate"], verdict["outcome"], verdict["projection"], verdict["reasons"]), ("PASS", "PASS", "PASS", []))
        self.assertEqual(verdict["evidence_level"], "SYNTHETIC_CONTROL")
        self.assertEqual([case["id"] for case in verdict["cases"]], [record["id"] for record in DOCUMENT["cases"]])

    def test_absent_unknown_or_blocked_case_blocks_the_verdict(self):
        fewer = {name: path for name, path in self.candidate.items() if name != self.first}
        stopped = self.candidate | {self.first: Blocked("incomplete execution: GPU_TIMEOUT")}
        for candidate in (fewer, stopped, self.candidate | {"M1-ERA5-PREC-292-F": self.candidate[self.first]},
                          self.candidate | {self.first: {}}):
            verdict = self.score(candidate=candidate)
            self.assertEqual((verdict["gate"], verdict["outcome"]), ("BLOCKED", "BLOCKED"))
        self.assertIn("GPU_TIMEOUT", self.score(candidate=stopped)["cases"][0]["reason"])

    def test_missing_or_different_repeat_blocks_the_verdict(self):
        for repeats in ({"original": True}, {"original": True, "candidate": False}, {"original": False, "candidate": True}):
            self.assertEqual(self.score(repeats=repeats)["gate"], "BLOCKED")

    def test_repeats_compare_every_native_value_and_device_word(self):
        pair = Pair("A")
        self.assertTrue(scoring.original_repeats(pair.modes))
        for mode in scoring.REPEAT_MODES:
            changed = copy.deepcopy(pair.modes)
            changed[mode]["native"]["rows"][0]["lon_lat_z_mass"][2] += 1e-6
            self.assertFalse(scoring.original_repeats(changed))
        changed = copy.deepcopy(pair.modes)
        changed["trace-repeat"]["trace"][0]["position"]["z"] += 1e-9
        self.assertFalse(scoring.original_repeats(changed))


if __name__ == "__main__":
    unittest.main()
