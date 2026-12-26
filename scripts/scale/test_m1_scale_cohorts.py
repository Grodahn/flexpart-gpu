#!/usr/bin/env python3
"""Offline checks of the cohort campaign (#577) with synthetic reports."""
import copy
import unittest

import m1_scale_cohorts as cohorts

PARTITIONS = {"one": [[(0, 1000)]], "resident": [[(0, 400), (400, 800), (800, 1000)]],
              "sequential": [[(0, 400)], [(400, 800)], [(800, 1000)]]}
CACHE_ARMS = ("sequential", "cached-part", "cached-all")


def report(arm):
    batches = [{"cohorts": [{"start": a, "end": b} for a, b in batch]}
               for batch in PARTITIONS.get(arm, PARTITIONS["sequential"])]
    entries = cohorts.CACHED.get(arm, 0)
    hits = [entries if index else 0 for index in range(len(batches))]
    memory = {"host_bytes": 7 * entries, "gpu_bytes": 5 * entries}
    return {"state": "COMPLETE", "mode": "cohorts", "adapter": "a", "executable_sha256": "e", "preparation_sha256": "p",
            "workload": "w", "particles": 1000, "source": "spread", "last_checkpoint": {"sha256": "state"},
            "mass_ledger": {"sha256": "ledger"}, "completed_batches": batches,
            "weather_preparations": cohorts.ANALYSES * len(batches) - sum(hits), "confirmed_wall_ms": 2000.0, "process_wall_ms": 2500.0,
            "weather_cache": {"entries": entries, "peak": memory, "budget": dict(memory)},
            "allocator": {"samples": 1, "allocated_bytes": 90, "reserved_bytes": 120},
            "plan": {"gpu": {"batch_peak_bytes": 100}, "host": {"batch_peak_bytes": 50}},
            "batches": [dict.fromkeys(cohorts.TIMES, 500.0) | {"weather_cache": {"hits": n}} for n in hits]}


def campaign(arms=cohorts.DEFAULT_ARMS):
    records = [{"repetition": kind, "arm": arm, "folder": f"{kind}-{arm}",
                "memory_bytes": {"both": 80} if kind == "memory" else None} for kind in (1, 2, 3, "memory") for arm in arms]
    return ({"source": "spread", "particles": 1000, "cohort": 400, "arms": list(arms), "repetitions": 3, "revision": "r",
             "executable_sha256": "e", "stage_sha256": "s", "records": records},
            {record["folder"]: report(record["arm"]) for record in records})


class CohortCampaignTest(unittest.TestCase):
    def test_complete_campaign_passes(self):
        result = cohorts.summarize(*campaign(), "state")
        self.assertEqual(result["state"], "PASS")
        self.assertEqual(result["arms"]["sequential"]["parts_s"]["weather"]["median"], 1.5)
        self.assertEqual(result["arms"]["resident"]["sampled_share_of_plan"], 0.8)

    def test_campaign_of_577_without_cache_records_passes(self):
        case, reports = campaign()
        del case["arms"]
        for value in reports.values():
            del value["weather_cache"], value["allocator"]
        self.assertEqual(cohorts.summarize(case, reports, "state")["state"], "PASS")

    def test_cached_arms_need_their_hits_and_preparations(self):
        result = cohorts.summarize(*campaign(CACHE_ARMS), "state")["arms"]
        self.assertEqual([result[arm]["weather_preparations"] for arm in CACHE_ARMS], [27, 19, 9])
        changes = {
            "no hits": lambda c, r: r["1-cached-part"].update(weather_preparations=27),
            "too few hits": lambda c, r: r["2-cached-all"]["batches"][2]["weather_cache"].update(hits=8),
            "over the budget": lambda c, r: r["3-cached-all"]["weather_cache"]["peak"].update(gpu_bytes=46),
            "no record": lambda c, r: r["memory-cached-part"].pop("weather_cache"),
            "hits without a cache": lambda c, r: r["1-sequential"]["batches"][1]["weather_cache"].update(hits=1),
            "other particles": lambda c, r: r["1-cached-all"]["last_checkpoint"].update(sha256="x"),
            "undeclared arm": lambda c, r: c["arms"].pop(),
        }
        for name, change in changes.items():
            with self.subTest(name):
                case = copy.deepcopy(campaign(CACHE_ARMS))
                change(*case)
                with self.assertRaises(ValueError):
                    cohorts.summarize(*case)

    def test_arguments_follow_the_arm(self):
        self.assertEqual(cohorts.options("sequential"), [])
        self.assertEqual(cohorts.options("cached-part"), ["--weather-cache", "240000000", "65600000"])
        self.assertEqual(cohorts.cohort_arguments("one", 1000, 400), (1000, 1))
        self.assertEqual(cohorts.cohort_arguments("resident", 1000, 400), (400, 3))
        self.assertEqual(cohorts.cohort_arguments("sequential", 1000, 400), (400, 1))

    def test_every_difference_is_an_error(self):
        changes = {
            "particles": lambda c, r: r["2-resident"]["last_checkpoint"].update(sha256="x"),
            "ledger": lambda c, r: r["3-sequential"]["mass_ledger"].update(sha256="x"),
            "state": lambda c, r: r["memory-one"].update(state="RUNNING"),
            "program": lambda c, r: [v.update(executable_sha256="x") for v in r.values()],
            "missing cohort": lambda c, r: r["1-sequential"]["completed_batches"].pop(),
            "gap": lambda c, r: r["1-resident"]["completed_batches"][0]["cohorts"][1].update(start=401),
            "other partition": lambda c, r: r.update({"1-resident": report("sequential")}),
            "preparations": lambda c, r: r["1-resident"].update(weather_preparations=27),
            "missing process": lambda c, r: c["records"].pop(4),
            "missing memory": lambda c, r: c["records"].pop(),
        }
        for name, change in changes.items():
            with self.subTest(name):
                case = copy.deepcopy(campaign())
                change(*case)
                with self.assertRaises(ValueError):
                    cohorts.summarize(*case)
        with self.assertRaises(ValueError):
            cohorts.summarize(*campaign(), "other reference")


if __name__ == "__main__":
    unittest.main()
