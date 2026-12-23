#!/usr/bin/env python3
"""Retrieve the hourly ERA5 Complete rain halo for the six L137 ETEX analyses."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import os
from pathlib import Path

DATASET = "reanalysis-era5-complete"
CDS_URL = "https://cds.climate.copernicus.eu/api"
ETEX = Path(__file__).resolve().parents[2] / "fixtures/etex"
VERTICAL_RECEIPTS = ETEX / "reader-envelope-v1/vertical-inputs.json"
READER_REPORT = ETEX / "m1-reference-11.2-v1/reader/comparison.json"
FORECASTS = (
    ("1994-10-23", "06", range(8, 13)),
    ("1994-10-23", "18", range(1, 13)),
    ("1994-10-24", "06", range(1, 3)),
)


def request(date, hour, steps):
    return {
        "date": date, "time": hour, "step": "/".join(map(str, steps)),
        "class": "ea", "expver": "1", "stream": "oper", "type": "fc",
        "levtype": "sfc", "param": "142/143", "area": "53/-8/43/8",
        "grid": "0.25/0.25", "format": "grib",
    }


def digest(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def check_frozen_response(record):
    frozen = json.loads(READER_REPORT.read_text(encoding="utf-8"))
    for response in frozen["cds_responses"]:
        if response["request"] == record["request"] and response != record:
            raise ValueError(f"CDS response differs from the frozen #266 archive: {record['request']}")


def rain_directory():
    root = Path(os.environ["FLEXPART_DATA_ROOT"])
    if not root.is_absolute():
        raise ValueError("FLEXPART_DATA_ROOT must be absolute")
    return root / "ERA5/ETEX-1994/cds-complete-reader-precipitation"


def fetch(output, request_payload):
    import cdsapi

    key = os.environ.get("CDS_API")
    client = cdsapi.Client(url=CDS_URL, key=key, timeout=60, retry_max=3, quiet=True, progress=False)
    pending = output.with_suffix(".pending")
    print(f"CDS request {output.name}: {json.dumps(request_payload)}", flush=True)
    client.retrieve(DATASET, request_payload, str(pending))
    if pending.stat().st_size == 0:
        raise ValueError(f"Empty response: {output.name}")
    return pending


def retrieve(directory, date, hour, steps):
    output = directory / f"era5-{date}-{hour}-rain.grib"
    receipt = output.with_suffix(".request.json")
    record = {"dataset": DATASET, "provider": CDS_URL, "request": request(date, hour, steps)}
    if output.exists():
        expected = json.loads(receipt.read_text(encoding="utf-8"))
        actual = dict(record, bytes=output.stat().st_size, sha256=digest(output))
        if actual != expected:
            raise ValueError(f"Existing archive or request differs from its receipt: {output}")
        check_frozen_response(actual)
        return
    pending = fetch(output, record["request"])
    record.update(bytes=pending.stat().st_size, sha256=digest(pending))
    check_frozen_response(record)
    receipt.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    pending.replace(output)
    print(f"{output.name} {record['bytes']} {record['sha256']}", flush=True)


def retrieve_ancillary(root):
    directory = root / "ERA5/ETEX-1994/cds-complete-reader-ancillary"
    directory.mkdir(parents=True, exist_ok=True)
    for receipt in json.loads(VERTICAL_RECEIPTS.read_text())["ancillary"]:
        output = directory / receipt["file"]
        candidate = output if output.exists() else fetch(output, receipt["request"])
        if candidate.stat().st_size != receipt["bytes"] or digest(candidate) != receipt["sha256"]:
            raise ValueError(f"CDS response differs from the original #264 archive: {candidate}")
        if candidate != output:
            candidate.replace(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ancillary", action="store_true", help="retrieve the #264 ancillary archives instead")
    args = parser.parse_args()
    root = Path(os.environ["FLEXPART_DATA_ROOT"])
    if not root.is_absolute():
        parser.error("FLEXPART_DATA_ROOT must be absolute")
    if args.ancillary:
        retrieve_ancillary(root)
        return
    directory = rain_directory()
    directory.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=len(FORECASTS)) as executor:
        jobs = [executor.submit(retrieve, directory, *forecast) for forecast in FORECASTS]
        for job in as_completed(jobs):
            job.result()


if __name__ == "__main__":
    main()
