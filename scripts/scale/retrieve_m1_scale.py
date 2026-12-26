#!/usr/bin/env python3
"""Retrieve the source-matched ERA5 Complete inputs of one M1-SCALE domain (#466).

Same archive, fields and encoding as the accepted M1 inputs (#264, #266), on a larger area
and more analyses. Parameter 135 is absent on purpose: the prepared interface motion comes
from raw eta-dot (77) and spectral ``lnsp`` through the pinned flex_extract routine.

Raw bytes and receipts go to ``ERA5/ETEX-1994/complete-m1-scale-<domain>`` below
``FLEXPART_DATA_ROOT``. Every file is staged below ``.staging`` and becomes visible together
with its receipt only after the response is complete. ``--verify`` needs no network.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "etex"))
from retrieve_reader_precipitation import CDS_URL, DATASET, digest  # noqa: E402

GRID = "0.25/0.25"
# Analyses every 3 h. The rain members of an analysis need the hours -1 to +2 around it.
DOMAINS = {
    "b": {"area": "60/-10/40/20", "analyses": {"1994-10-23": "15/18/21",
                                               "1994-10-24": "00/03/06/09/12/15/18/21"},
          "rain": (("1994-10-23", "06", range(8, 13)), ("1994-10-23", "18", range(1, 13)),
                   ("1994-10-24", "06", range(1, 13)), ("1994-10-24", "18", range(1, 6)))},
    "c": {"area": "70/-15/35/35", "analyses": {"1994-10-23": "15/18/21",
                                               "1994-10-24": "00/03/06/09/12/15/18/21",
                                               "1994-10-25": "00/03/06/09/12/15/18/21"},
          "rain": (("1994-10-23", "06", range(8, 13)), ("1994-10-23", "18", range(1, 13)),
                   ("1994-10-24", "06", range(1, 13)), ("1994-10-24", "18", range(1, 13)),
                   ("1994-10-25", "06", range(1, 13)), ("1994-10-25", "18", range(1, 6)))},
}


def requests(domain):
    """File name and exact MARS request of every raw file of a domain."""
    return requests_of(DOMAINS[domain])


def requests_of(spec):
    """The same for any area, analyses and forecast steps in the form of ``DOMAINS`` (#578)."""
    regional = regional_grid(spec)
    plan = {}
    for date, times in spec["analyses"].items():
        analysis = {"date": date, "time": times, "stream": "oper", "type": "an", "format": "grib"}
        plan[f"era5-{date}-surface.grib"] = analysis | regional | {"levtype": "sfc", "param": "129/165/166/167/168"}
        plan[f"era5-{date}-spectral-lnsp.grib"] = analysis | {"levtype": "ml", "levelist": "1", "param": "152"}
        plan[f"era5-{date}-ml.grib"] = analysis | regional | {
            "levtype": "ml", "levelist": "1/to/137", "param": "77/130/131/132/133"}
    for date, hour, steps in spec["rain"]:
        plan[f"era5-{date}-{hour}-rain.grib"] = forecast_request(spec, date, hour, steps, "142/143")
    return plan


def regional_grid(spec):
    return {"area": spec["area"], "grid": GRID}


def forecast_request(spec, date, hour, steps, parameters):
    """The accepted request family of hourly accumulated surface fields of one forecast run."""
    return regional_grid(spec) | {
        "date": date, "time": hour, "step": "/".join(map(str, steps)), "class": "ea", "expver": "1",
        "stream": "oper", "type": "fc", "levtype": "sfc", "param": parameters, "format": "grib"}


def directory(domain):
    root = Path(os.environ["FLEXPART_DATA_ROOT"])
    if not root.is_absolute():
        raise ValueError("FLEXPART_DATA_ROOT must be absolute")
    return root / f"ERA5/ETEX-1994/complete-m1-scale-{domain}"


def verify(output, request):
    """The receipt of a published file, if it is for this request and these bytes."""
    record = json.loads(output.with_suffix(".request.json").read_text(encoding="utf-8"))
    actual = {"dataset": DATASET, "provider": CDS_URL, "request": request, "bytes": output.stat().st_size,
              "sha256": digest(output)}
    if any(record.get(key) != value for key, value in actual.items()):
        raise ValueError(f"archive or request differs from its receipt: {output}")
    return record


def redact(error, *secrets):
    """Text of an error without the credentials that clients and transports can put into it."""
    text = str(error)
    for secret in filter(None, secrets):
        # Old CDS keys are "user:key"; the parts can appear alone.
        for part in {secret, *secret.split(":")}:
            if len(part) >= 8 or part == secret:
                text = text.replace(part, "[redacted]")
    return text[:300]


def retrieve(target, name, request, check=None):
    """Publish one file with its receipt. ``check`` sees the complete staged file first."""
    import cdsapi

    output, staging = target / name, target / ".staging"
    if output.exists():
        return verify(output, request)
    pending = staging / name
    pending.touch(exist_ok=False)  # One writer. A leftover file needs its owner first.
    key, client = os.environ.get("CDS_API") or None, None
    try:
        client = cdsapi.Client(url=CDS_URL, key=key, timeout=60, retry_max=20, sleep_max=60, quiet=True, progress=False)
        print(f"{datetime.now(timezone.utc):%H:%M:%S} submit {name}", flush=True)
        client.retrieve(DATASET, request, str(pending))
    except Exception as error:
        pending.unlink()
        # Without CDS_API the client takes its key from another variable or from its file.
        stored = getattr(client, "key", None)
        text = redact(error, key, os.environ.get("CDSAPI_KEY"), stored if isinstance(stored, str) else None)
        raise RuntimeError(f"{name}: {type(error).__name__}: {text}") from None
    if pending.stat().st_size == 0:
        raise ValueError(f"empty response: {name}")
    if check:
        check(pending)
    record = {"dataset": DATASET, "provider": CDS_URL, "request": request, "bytes": pending.stat().st_size,
              "sha256": digest(pending), "retrieved_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
              "licence": "Contains modified Copernicus Climate Change Service information; doi:10.24381/cds.143582cf"}
    output.with_suffix(".request.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8", newline="\n")
    pending.replace(output)
    print(f"{datetime.now(timezone.utc):%H:%M:%S} stored {name} {record['bytes']} {record['sha256']}", flush=True)
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("domain", choices=DOMAINS)
    parser.add_argument("--verify", action="store_true", help="only check the stored files against their receipts")
    args = parser.parse_args()
    target, plan = directory(args.domain), requests(args.domain)
    if args.verify:
        records = {name: verify(target / name, request) for name, request in plan.items()}
    else:
        (target / ".staging").mkdir(parents=True, exist_ok=True)
        records, failures = {}, []
        with ThreadPoolExecutor(max_workers=6) as pool:
            jobs = {pool.submit(retrieve, target, name, request): name for name, request in plan.items()}
            for job in as_completed(jobs):
                try:
                    records[jobs[job]] = job.result()
                except Exception as error:  # Report every failed file, not only the first.
                    failures.append(str(error))
                    print(f"FAILED {error}", flush=True)
        if failures:
            raise SystemExit(1)
    print(json.dumps({"state": "COMPLETE", "domain": args.domain, "files": len(records),
                      "bytes": sum(record["bytes"] for record in records.values())}))


if __name__ == "__main__":
    main()
