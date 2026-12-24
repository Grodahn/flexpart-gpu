#!/usr/bin/env python3
"""Offline checks of the #472 attribution with synthetic probe events."""
import unittest

import m1_step_cost as cost

MS = 1_000_000
PLANE = 121 * 81 * 4


def step(ticks, *extra):
    """One step: 1 ms pipeline, one scan pass, one plane copy, one adapter pass, submit, wait."""
    rows = [("command_encoder", 1, 0, cost.STEP_ENCODER), ("compute_pipeline", 1, 0, cost.SCANS[0]),
            ("pass_end", 1, 0, cost.SCANS[0]), ("copy", 1, PLANE, ""), *extra, ("pass_end", 1, 0, "resident #87 adapter"),
            ("finish", 1, 0, cost.STEP_ENCODER), ("submit", 1, 0, ""), ("poll", 0, 1, ""),
            ("finish", 1, 0, cost.READBACK_ENCODER), ("poll", 5, 1, "")]
    return rows, ticks


def events(*steps):
    """Lay the rows out one after another with a gap of 1 ms of other host code."""
    now, result = 0, [("finish", 0, MS, 0.0, cost.READBACK_ENCODER), ("poll", MS, MS, 1.0, "")]
    now = 2 * MS
    for rows, ticks in steps:
        for kind, ms, value, label in rows:
            now += MS
            result.append((kind, now, ms * MS, float(value), label))
            now += ms * MS
        result.append(("timestamps", now + 5 * MS, 0, 1.0, " ".join(map(str, ticks))))
        result.append(("probe", now, 7 * MS, 0.0, ""))
        now += 7 * MS
    return result


GOOD = [0, MS, 3 * MS, 6 * MS, 10 * MS, 15 * MS]


class Attribution(unittest.TestCase):
    def test_host_parts_and_remainder_give_the_step_without_the_probe(self):
        first, second = cost.split_steps(events(step(GOOD), step(GOOD)))
        host, count, _ = cost.host_costs(second)
        self.assertAlmostEqual(host["step"], 13 + 10)
        self.assertAlmostEqual(host["other_host_code"], 10)
        self.assertAlmostEqual(host["pipeline_construction"], 1)
        self.assertAlmostEqual(host["device_wait"], 5)
        self.assertAlmostEqual(sum(v for k, v in host.items() if k != "step"), host["step"])
        self.assertEqual(count["copy"], 1)
        self.assertEqual(first["ticks"][1], GOOD)

    def test_gpu_intervals_cover_the_command_buffer_once(self):
        (only,) = cost.split_steps(events(step(GOOD)))
        gpu, _ = cost.gpu_costs(only, PLANE)
        self.assertAlmostEqual(gpu["preparation_scan"], 2)
        self.assertAlmostEqual(gpu["plane_copies"], 3)
        self.assertAlmostEqual(gpu["sampling_other_passes"], 4)
        self.assertAlmostEqual(gpu["other_copies_and_barriers"], 1 + 5)
        self.assertAlmostEqual(sum(v for k, v in gpu.items() if k != "command_buffer"), gpu["command_buffer"])

    def test_three_shares_give_the_step(self):
        (only,) = cost.split_steps(events(step(GOOD)))
        host, _, detail = cost.host_costs(only)
        shares = cost.attribution(host, detail, cost.gpu_costs(only, PLANE)[0])
        self.assertAlmostEqual(shares["preparation_scan"], 2 + 1)  # device pass and its encoding
        self.assertAlmostEqual(shares["pipeline_construction"], 1)
        self.assertAlmostEqual(shares["rest"], host["step"] - 4)
        self.assertAlmostEqual(shares["wait_beyond_command_buffer"], 5 - 15)

    def test_step_without_scan_and_pipeline_has_zero_shares(self):
        rows, _ = step(GOOD)
        rows = [row for row in rows if row[3] != cost.SCANS[0]]
        (only,) = cost.split_steps(events((rows, [0, 3 * MS, 6 * MS, 10 * MS])))
        host, _, detail = cost.host_costs(only)
        shares = cost.attribution(host, detail, cost.gpu_costs(only, PLANE)[0])
        self.assertEqual((shares["preparation_scan"], shares["pipeline_construction"]), (0, 0))
        self.assertAlmostEqual(shares["rest"], host["step"])

    def test_step_without_pipelines_has_no_pipeline_share(self):
        rows, ticks = step(GOOD)
        (only,) = cost.split_steps(events(([row for row in rows if row[0] != "compute_pipeline"], ticks)))
        host, _, detail = cost.host_costs(only)
        shares = cost.attribution(host, detail, cost.gpu_costs(only, PLANE)[0])
        self.assertEqual(shares["pipeline_construction"], 0)
        self.assertAlmostEqual(shares["rest"], host["step"] - 3)

    def test_missing_timestamp_backward_clock_mixed_copies_and_unknown_pass_fail(self):
        for bad in (step(GOOD[:-1]), step([0, 3, 2, 4, 5, 6]), step(GOOD, ("copy", 1, 4, "")),
                    step(GOOD + [16 * MS, 17 * MS], ("pass_end", 1, 0, "unknown"))):
            (only,) = cost.split_steps(events(bad))
            with self.assertRaises((ValueError, KeyError, IndexError)):
                cost.gpu_costs(only, PLANE)

    def test_overlapping_host_events_fail(self):
        (only,) = cost.split_steps(events(step(GOOD)))
        only["start"] = 0
        only["events"].append(("buffer", 3 * MS, 100 * MS, 4.0, ""))
        with self.assertRaises(ValueError):
            cost.host_costs(only)

    def test_long_host_gap_is_listed_apart(self):
        first, second = cost.split_steps(events(step(GOOD), step(GOOD)))
        late = [(k, s + (2 * MS if s > second["start"] + 8 * MS else 0), d, v, l) for k, s, d, v, l in second["events"]]
        host, count, _ = cost.host_costs(second | {"events": late, "end": second["end"] + 2 * MS})
        self.assertEqual(count["long_host_gaps"], 1)
        self.assertAlmostEqual(host["long_host_gaps"], 3)
        self.assertAlmostEqual(host["other_host_code"], 9)


if __name__ == "__main__":
    unittest.main()
